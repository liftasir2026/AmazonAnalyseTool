"""Ergänzt in data/latest.json (und der gleichnamigen Tagesdatei) pro Ranking-Keyword:
  market    → Suchvolumen, Klicks, Käufe und Conversion im gesamten Markt + eure Käufe/Anteil/Conversion
              (Amazon Search Query Performance über Scale Insights, letzte ~30 Tage, bis zur letzten vollen SQP-Woche)
  campaigns → alle aktiven Keywords mit genau diesem Text in aktiven Kampagnen, die einen eurer Artikel (inkl. Varianten)
              bewerben: Kampagne, Match-Typ, Variante, aktuelles Gebot (live aus der Amazon Ads API), CPC/Klicks/
              Bestellungen/ACOS der letzten 7 Tage (Scale Insights)
und legt für jedes dieser Keywords eine Inline-Aktion (keyword_bid, inline=true) an, damit das Gebot im Tool direkt
angepasst werden kann (Ausführung über api.php mit denselben Schutzregeln).

Aufruf: python3 enrich_keywords.py --sqp <datei> [<datei> ...] --kw <datei> [<datei> ...]
Die Dateien sind die von Scale Insights gelieferten JSON-Antworten (Format [{"type":"text","text":"…"}] oder das
reine JSON-Objekt) von get_search_query_data (mode raw, je Artikel) und get_keyword_performance (7 Tage, mode raw).
"""
import argparse, json, os, re, shutil, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))


def load_si(path):
    raw = open(path).read().strip()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        obj = None
    if isinstance(obj, list) and obj and isinstance(obj[0], dict) and 'text' in obj[0]:
        raw = obj[0]['text']
        obj = None
    if obj is None:
        raw = re.sub(r'\}\{"account_context.*$', '}', raw, flags=re.S)
        obj = json.loads(raw)
    return obj


def ads(method, path, media, body):
    php = os.path.join(HERE, 'ads_cli.php')
    r = subprocess.run(['php', php, method, path, media, json.dumps(body, ensure_ascii=False)], capture_output=True, text=True)
    lines = r.stdout.strip().split('\n')
    return json.loads(lines[-1]) if lines and lines[-1].startswith('{') else {}


def num(v):
    if v in (None, '', '-'):
        return None
    try:
        return float(str(v).replace('$', '').replace('%', '').replace(',', ''))
    except ValueError:
        return None


ap = argparse.ArgumentParser()
ap.add_argument('--sqp', nargs='+', default=[])
ap.add_argument('--sqp-api', default=None, help='tmp/sqp.json aus sp_sqp.py (alle Varianten, ersetzt --sqp)')
ap.add_argument('--kw', nargs='+', default=[])
ap.add_argument('--ads', help='tmp/ads_perf.json (Amazon Ads API) statt --kw von Scale Insights')
ap.add_argument('--target', default=os.path.join(HERE, 'data', 'latest.json'))
a = ap.parse_args()

cfg = json.load(open(os.path.join(HERE, 'config.json')))
data = json.load(open(a.target))

# --- SQP: (asin, query) → Marktwerte
sqp, sqp_period = {}, None
sqp_api, sqp_api_period = {}, None
if a.sqp_api and os.path.exists(a.sqp_api):
    _o = json.load(open(a.sqp_api))
    sqp_api, sqp_api_period = _o.get('products', {}), _o.get('period')
for f in a.sqp:
    o = load_si(f)
    sqp_period = sqp_period or f"{o.get('StartDate')}–{o.get('Meta', {}).get('data_through') or o.get('EndDate')}"
    for q in o.get('Queries', []):
        sqp[(q['ASIN'], q['Query'].strip().lower())] = q

# --- Keyword-Performance 7 Tage: KeywordId → Metriken
perf = {}
for f in a.kw:
    o = load_si(f)
    for op in o.get('opps', []):
        m = op.get('metrics', {})
        if m.get('KeywordId'):
            perf[str(m['KeywordId'])] = m
if a.ads:
    for pk in json.load(open(a.ads))['products'].values():
        for r in pk['targets']:
            if r['kind'] != 'keyword':
                continue
            p7 = r['p']['7']
            perf[r['id']] = {'CPC': p7['cpc'], 'Clicks': p7['clicks'], 'Orders': p7['orders'], 'Spend': p7['cost'], 'ACOS': p7['acos']}

import difflib, sys, urllib.request
sys.path.insert(0, HERE)
from ads_daily import cfg as ads_cfg, token as ads_token

MEDIA = {'campaign': 'application/vnd.spCampaign.v3+json', 'adgroup': 'application/vnd.spAdGroup.v3+json',
         'keyword': 'application/vnd.spKeyword.v3+json', 'productad': 'application/vnd.spProductAd.v3+json'}


def lst_all(cc, tok, path, media, key):
    res, nxt = [], None
    while True:
        b = {'stateFilter': {'include': ['ENABLED', 'PAUSED']}, 'maxResults': 1000, **({'nextToken': nxt} if nxt else {})}
        r = urllib.request.Request('https://advertising-api-eu.amazon.com' + path, data=json.dumps(b).encode(), method='POST',
                                   headers={'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': cc['client_id'],
                                            'Amazon-Advertising-API-Scope': str(cc['profile_id']), 'Content-Type': MEDIA[media], 'Accept': MEDIA[media]})
        with urllib.request.urlopen(r, timeout=60) as resp:
            j = json.load(resp)
        res += j.get(key, []); nxt = j.get('nextToken')
        if not nxt:
            return res


def norm(t):
    t = t.lower().strip()
    for x, y in (('ä', 'ae'), ('ö', 'oe'), ('ü', 'ue'), ('ß', 'ss')):
        t = t.replace(x, y)
    return re.sub(r'[\s\-_.]+', '', t)


def similar(text, kw):
    a, b = norm(text), norm(kw)
    if a == b:
        return 'genau' if text.strip().lower() == kw.strip().lower() else 'schreibweise'
    # Tippfehler: höchstens 1–2 Zeichen Unterschied bei ähnlicher Länge
    if abs(len(a) - len(b)) <= 2 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.93:
        return 'tippfehler'
    return None


_cc = ads_cfg(); _tok = ads_token(_cc)
ALL = {'camps': {str(x['campaignId']): x for x in lst_all(_cc, _tok, '/sp/campaigns/list', 'campaign', 'campaigns')},
       'groups': {str(x['adGroupId']): x for x in lst_all(_cc, _tok, '/sp/adGroups/list', 'adgroup', 'adGroups')},
       'kws': lst_all(_cc, _tok, '/sp/keywords/list', 'keyword', 'keywords'), 'pads': {}}
for pa in lst_all(_cc, _tok, '/sp/productAds/list', 'productad', 'productAds'):
    if pa.get('state') == 'ENABLED':
        ALL['pads'].setdefault(str(pa['adGroupId']), set()).add(pa.get('asin'))

file_date = None
idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
file_date = idx[-1] if idx else data.get('generated_at', '')[:10]

for p in data['products']:
    c = next((x for x in cfg['products'] if x['key'] == p['key']), None)
    if not c or not p.get('ranks'):
        continue
    variants = {c['asin']: c.get('main_label', '1er')}
    for i, v in enumerate(c.get('variant_asins', [])):
        labels = c.get('variant_labels', [])
        variants[v] = labels[i] if i < len(labels) else f'Variante {i + 2}'
    p['actions'] = [x for x in p.get('actions', []) if not (x.get('inline') and x.get('type') == 'keyword_bid' and not x.get('list'))]
    n = 0
    for row in p['ranks'].get('rows', []):
        kw = row['keyword'].strip().lower()
        g = sqp_api.get(p['key'], {}).get(kw)
        q = None if g is not None else sqp.get((c['asin'], kw))
        if g:
            row['market'] = {'period': sqp_api_period, 'searches': g['searches'], 'clicks': g['clicks'],
                             'purchases': g['purchases'], 'cvr': g['cvr'], 'our_clicks': g['our_clicks'],
                             'our_purchases': g['our_purchases'], 'purchase_share': g['purchase_share'],
                             'our_cvr': g['our_cvr'], 'click_share': g['click_share'],
                             'by_variant': g['by_variant'], 'all_variants': True}
        elif q:
            row['market'] = {'period': sqp_period, 'searches': q.get('QueryVolume'), 'clicks': q.get('TotalClicks'),
                             'purchases': q.get('TotalPurchase'), 'cvr': q.get('MarketCVR'),
                             'our_purchases': q.get('AsinPurchase'), 'purchase_share': q.get('ConversionShare'),
                             'our_cvr': q.get('AsinCVR'), 'click_share': q.get('ClickShare')}
        else:
            row['market'] = None
        # alle Keywords (aktiv + pausiert) in Anzeigengruppen, die einen eurer Artikel bewerben – fehlertolerant verglichen
        out = []
        for k in ALL['kws']:
            asins = ALL['pads'].get(str(k['adGroupId']), set()) & set(variants)
            if not asins:
                continue
            sim = similar(k['keywordText'], row['keyword'])
            if not sim:
                continue
            cc = ALL['camps'].get(str(k['campaignId']), {}); ag = ALL['groups'].get(str(k['adGroupId']), {})
            states = [('Kampagne', cc.get('state')), ('Anzeigengruppe', ag.get('state')), ('Keyword', k.get('state'))]
            off = [f"{w} {'pausiert' if st == 'PAUSED' else 'archiviert'}" for w, st in states if st != 'ENABLED']
            m = perf.get(str(k['keywordId']), {})
            bid = k.get('bid') or ag.get('defaultBid')
            n += 1
            aid = f"{file_date}-{p['key']}-kw{n}"
            out.append({'campaign': cc.get('name', '?'), 'campaign_id': str(k['campaignId']), 'keyword_id': str(k['keywordId']),
                        'keyword_text': k['keywordText'], 'similar': sim != 'genau',
                        'match': k['matchType'].lower(), 'variant': ', '.join(sorted(variants[x] for x in asins)),
                        'on': not off, 'off_reason': ', '.join(off), 'bid': bid,
                        'cpc_7d': num(m.get('CPC')), 'clicks_7d': num(m.get('Clicks')), 'orders_7d': num(m.get('Orders')),
                        'spend_7d': num(m.get('Spend')), 'acos_7d': num(m.get('ACOS')), 'action_id': aid})
            p['actions'].append({'id': aid, 'inline': True, 'type': 'keyword_bid', 'entity_id': str(k['keywordId']),
                                 'campaign_id': str(k['campaignId']), 'label': f"{k['keywordText']} [{k['matchType'].lower()}]",
                                 'campaign_name': cc.get('name', '?'), 'old_value': round(float(bid), 2),
                                 'new_value': round(float(bid), 2),
                                 'reason': 'Manuelle Gebotsanpassung aus der Ranking-Tabelle', 'priority': 'niedrig'})
        row['campaigns'] = sorted(out, key=lambda x: (not x['on'], x['variant'], x['match'] != 'exact', -(x['spend_7d'] or 0)))

json.dump(data, open(a.target, 'w'), ensure_ascii=False, indent=1)
if os.path.basename(a.target) == 'latest.json' and idx:
    shutil.copy(a.target, os.path.join(HERE, 'data', idx[-1] + '.json'))
print('ok')
