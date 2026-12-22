#!/usr/bin/env python3
"""Ergänzt data/latest.json (und die Tagesdatei) um zwei Dinge je Ranking-Keyword:

1. Sponsored-Brands-Zeilen (SB-Produktkollektion und SB-Video) in ranks.rows[].campaigns:
   alle SB-Keywords mit diesem Text (fehlertolerant wie bei SP) in SB-Kampagnen, deren Anzeige einen eurer Artikel
   zeigt. Gebot live aus der Amazon Ads API, Impressionen/Klicks/Kosten/Käufe der Kampagnen-Woche (ranks.camp_window)
   aus dem SB-Bericht sbTargeting. Gebote der SB-Keywords sind im Tool änderbar (Aktionstyp sb_keyword_bid).

2. Organische Käufe in ranks.rows[].market:
   our_purchases (Search Query Performance, Haupt-ASIN) minus Werbekäufe auf genau diesen Suchbegriff im selben
   Zeitraum (SP-Suchbegriffbericht purchasesSameSku7d der Anzeigengruppen mit dem Haupt-ASIN + SB-Suchbegriffbericht
   purchases der SB-Anzeigen mit dem Haupt-ASIN). Dazu der Ø organische Rang des Haupt-ASINs im selben Zeitraum aus den
   Tagesdateien. Felder: ad_purchases, organic_purchases, organic_share, organic_rank_avg, organic_rank_days.
   Näherung: SQP zählt Käufe je Suchanfrage, die Werbeberichte ordnen Käufe bis 7 bzw. 14 Tage nach dem Klick zu.

Aufruf (nach enrich_keywords.py und targets_enrich.py, vor var_ranks_merge.py):
  python3 sb_organic_enrich.py [--target data/latest.json]
Dauert 5–20 Minuten (vier Amazon-Berichte). Im Vordergrund ausführen.
"""
import argparse, datetime, gzip, json, os, re, shutil, sys, time, urllib.error, urllib.request
import day_bids

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ads_daily as A  # cfg(), token(), req(), API


from kwmatch import assign  # fehlertolerant, aber jedes Keyword nur bei EINEM Ranking-Keyword


class Ads:
    def __init__(self):
        self.c = A.cfg(); self.tok = A.token(self.c); self.t0 = time.time()

    def _h(self, ctype=None, accept=None):
        if time.time() - self.t0 > 45 * 60:
            self.tok = A.token(self.c); self.t0 = time.time()
        h = {'Authorization': 'Bearer ' + self.tok, 'Amazon-Advertising-API-ClientId': self.c['client_id'],
             'Amazon-Advertising-API-Scope': str(self.c['profile_id'])}
        if ctype: h['Content-Type'] = ctype
        if accept: h['Accept'] = accept
        return h

    def call(self, method, path, body=None, ctype='application/json', accept=None):
        r = urllib.request.Request(A.API + path, data=json.dumps(body).encode() if body is not None else None,
                                   headers=self._h(ctype if body is not None else None, accept or ctype), method=method)
        with urllib.request.urlopen(r, timeout=60) as resp:
            return json.load(resp)

    def report(self, name, ad_product, rtype, group_by, cols, start, end):
        body = {'name': f'{name}-{start}-{end}-{int(time.time())}', 'startDate': start, 'endDate': end,
                'configuration': {'adProduct': ad_product, 'groupBy': group_by, 'reportTypeId': rtype,
                                  'timeUnit': 'SUMMARY', 'format': 'GZIP_JSON', 'columns': cols}}
        try:
            rid = self.call('POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
        except urllib.error.HTTPError as e:
            txt = e.read().decode('utf-8', 'replace')
            m = re.search(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})', txt) if e.code == 425 else None
            if not m:
                raise RuntimeError(f'{rtype}: HTTP {e.code} {txt[:300]}')
            rid = m.group(1)
        return rid

    def wait(self, rid, limit=40 * 60):
        t0 = time.time()
        while True:
            st = self.call('GET', f'/reporting/reports/{rid}')
            if st['status'] == 'COMPLETED':
                with urllib.request.urlopen(st['url'], timeout=120) as r:
                    return json.loads(gzip.decompress(r.read()))
            if st['status'] == 'FAILED':
                raise RuntimeError('Bericht fehlgeschlagen: ' + str(st.get('failureReason')))
            if time.time() - t0 > limit:
                raise RuntimeError('Bericht nicht rechtzeitig fertig')
            time.sleep(20)


def lst_sp(ads, path, media, key, body=None):
    res, nxt = [], None
    while True:
        b = dict(body or {}, maxResults=1000, **({'nextToken': nxt} if nxt else {}))
        j = ads.call('POST', path, b, media)
        res += j.get(key, []); nxt = j.get('nextToken')
        if not nxt:
            return day_bids.fix(res)


def lst_sb_v4(ads, path, media, key):
    res, nxt = [], None
    while True:
        b = {'stateFilter': {'include': ['ENABLED', 'PAUSED']}, 'maxResults': 100, **({'nextToken': nxt} if nxt else {})}
        j = ads.call('POST', path, b, media)
        res += j.get(key, []); nxt = j.get('nextToken')
        if not nxt:
            return res


def sb_keywords(ads):
    res, start = [], 0
    while True:
        j = ads.call('GET', f'/sb/keywords?stateFilter=enabled,paused&startIndex={start}&count=1000',
                     accept='application/vnd.sbkeyword.v3.2+json')
        res += j
        if len(j) < 1000:
            return day_bids.fix(res, sb=True)
        start += 1000


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


ap = argparse.ArgumentParser()
ap.add_argument('--target', default=os.path.join(HERE, 'data', 'latest.json'))
a = ap.parse_args()

cfg = json.load(open(os.path.join(HERE, 'config.json')))
data = json.load(open(a.target))
ads = Ads()

# ---------- Zeiträume
camp_win = next((p['ranks'].get('camp_window') for p in data['products'] if (p.get('ranks') or {}).get('camp_window')), None)
periods = set()
for p in data['products']:
    for row in (p.get('ranks') or {}).get('rows', []):
        per = (row.get('market') or {}).get('period')
        if per and '–' in per:
            periods.add(tuple(per.split('–')))
sqp_per = sorted(periods)[-1] if periods else None

# ---------- Berichte anfordern (parallel bei Amazon), dann abholen
jobs = {}
if camp_win:
    try:
        jobs['sbkw'] = ads.report('sb-kw', 'SPONSORED_BRANDS', 'sbTargeting', ['targeting'],
                                  ['keywordId', 'impressions', 'clicks', 'cost', 'purchases', 'sales', 'topOfSearchImpressionShare'], *camp_win)
    except RuntimeError as e:
        print('sbTargeting mit TOS abgelehnt, ohne TOS:', str(e)[:160])
        jobs['sbkw'] = ads.report('sb-kw', 'SPONSORED_BRANDS', 'sbTargeting', ['targeting'],
                                  ['keywordId', 'impressions', 'clicks', 'cost', 'purchases', 'sales'], *camp_win)
if sqp_per:
    jobs['spst'] = ads.report('sp-st', 'SPONSORED_PRODUCTS', 'spSearchTerm', ['searchTerm'],
                              ['searchTerm', 'adGroupId', 'purchasesSameSku7d'], *sqp_per)
    jobs['sbst'] = ads.report('sb-st', 'SPONSORED_BRANDS', 'sbSearchTerm', ['searchTerm'],
                              ['searchTerm', 'adGroupId', 'purchases'], *sqp_per)

# ---------- Stammdaten (während die Berichte laufen)
SBC = 'application/vnd.sbcampaignresource.v4+json'; SBA = 'application/vnd.sbadresource.v4+json'
sb_camps = {str(x['campaignId']): x for x in lst_sb_v4(ads, '/sb/v4/campaigns/list', SBC, 'campaigns')}
sb_ads = lst_sb_v4(ads, '/sb/v4/ads/list', SBA, 'ads')
sb_gstate = {str(x['adGroupId']): x.get('state') for x in lst_sb_v4(ads, '/sb/v4/adGroups/list', 'application/vnd.sbadgroupresource.v4+json', 'adGroups')}
sb_ag = {}  # adGroupId → {'asins' (alle Anzeigen, für Werbekäufe), 'live' (nur aktive Anzeigen, für die Größe), 'video', 'on', 'serving'}
for ad in sorted(sb_ads, key=lambda x: x.get('state') == 'ENABLED'):  # aktive zuletzt → deren Status zählt
    cr = ad.get('creative') or {}
    g = sb_ag.setdefault(str(ad['adGroupId']), {'asins': set(), 'live': set(), 'video': False, 'on': False, 'serving': ''})
    g['asins'] |= set(cr.get('asins') or [])
    if ad.get('state') == 'ENABLED':
        g['live'] |= set(cr.get('asins') or [])
    g['video'] = g['video'] or 'VIDEO' in str(cr.get('type', '')).upper()
    g['on'] = g['on'] or ad.get('state') == 'ENABLED'
    g['serving'] = (ad.get('extendedData') or {}).get('servingStatus', '')
sb_kws = sb_keywords(ads)
sp_pads = {}
for pa in lst_sp(ads, '/sp/productAds/list', 'application/vnd.spProductAd.v3+json', 'productAds',
                 {'stateFilter': {'include': ['ENABLED', 'PAUSED']}}):
    sp_pads.setdefault(str(pa['adGroupId']), set()).add(pa.get('asin'))

res = {}
for k, rid in jobs.items():
    try:
        res[k] = ads.wait(rid)
    except Exception as e:
        print(k, 'fehlt:', e); res[k] = None

sbperf = {str(x['keywordId']): x for x in (res.get('sbkw') or []) if x.get('keywordId')}

idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))


def rank_history(keyword, start, end):
    vals = []
    for d in idx:
        if not (start <= d <= end):
            continue
        f = os.path.join(HERE, 'data', d + '.json')
        if not os.path.exists(f):
            continue
        try:
            dd = json.load(open(f))
        except Exception:
            continue
        for p in dd.get('products', []):
            for row in (p.get('ranks') or {}).get('rows', []):
                if row['keyword'].strip().lower() == keyword and row.get('organic'):
                    v = row['organic'][-1]
                    if v is not None:
                        vals.append(v)
    return vals


n_sb = n_org = 0
_fd = os.path.basename(a.target)[:10]
file_date = _fd if re.match(r'\d{4}-\d{2}-\d{2}$', _fd) else str(data.get('file_date') or '')[:10]
for p in data['products']:
    c = next((x for x in cfg['products'] if x['key'] == p['key']), None)
    if not c or not p.get('ranks'):
        continue
    # SB-Gebote im Tool änderbar: je SB-Keyword eine Inline-Aktion (bei erneutem Lauf vorher entfernen)
    p['actions'] = [x for x in (p.get('actions') or []) if '-sbkw' not in str(x.get('id', ''))]
    sb_aid = {}
    variants = {c['asin']: c.get('main_label', '1er')}
    for i, v in enumerate(c.get('variant_asins', [])):
        labels = c.get('variant_labels', [])
        variants[v] = labels[i] if i < len(labels) else f'Variante {i + 2}'
    main = c['asin']
    main_sp_ags = {ag for ag, s in sp_pads.items() if main in s}
    main_sb_ags = {ag for ag, g in sb_ag.items() if main in g['asins']}
    # SQP über alle Varianten (sp_sqp.py) → Werbekäufe aller Varianten abziehen
    all_sp_ags = {ag for ag, s in sp_pads.items() if s & set(variants)}
    all_sb_ags = {ag for ag, g in sb_ag.items() if set(g['asins']) & set(variants)}
    for row in p['ranks'].get('rows', []):
        kw = row['keyword'].strip().lower()
        # --- 1. SB-Zeilen
        cs = [x for x in (row.get('campaigns') or []) if not x.get('ad_type')]
        for k in sb_kws:
            g = sb_ag.get(str(k['adGroupId']))
            if not g:
                continue
            asins = (g['live'] or g['asins']) & set(variants)   # pausierte Anzeigen (z. B. altes 2er-Video) nicht mitzählen
            if not asins:
                continue
            sim = assign(k['keywordText'], row['keyword'], [r['keyword'] for r in p['ranks']['rows']])
            if not sim:
                continue
            cc = sb_camps.get(str(k['campaignId']), {})
            off = []
            if cc.get('state') != 'ENABLED': off.append('Kampagne ' + ('pausiert' if cc.get('state') == 'PAUSED' else 'archiviert'))
            if sb_gstate.get(str(k['adGroupId'])) != 'ENABLED': off.append('Anzeigengruppe pausiert')
            if not g['on']: off.append('Anzeige pausiert')
            if str(k.get('state')).lower() != 'enabled': off.append('Keyword pausiert')
            if g['serving'] and g['serving'] not in ('AD_STATUS_LIVE',) and not off:
                off.append('Amazon: ' + g['serving'].replace('AD_STATUS_', '').replace('_', ' ').lower())
            m = sbperf.get(str(k['keywordId']), {})
            own = sim == 'genau' and cc.get('state') == 'ENABLED'  # eigenes Keyword, nur Gruppe/Anzeige aus → als pausiert zeigen
            if off and off != ['Keyword pausiert'] and not own and not num(m.get('cost')):
                continue  # Kampagne/Anzeige aus und keine Kosten in der Woche → nicht anzeigen; nur Keyword pausiert → anzeigen
            cl, imp, cost, pur, sal = num(m.get('clicks')), num(m.get('impressions')), num(m.get('cost')), num(m.get('purchases')), num(m.get('sales'))
            tos = m.get('topOfSearchImpressionShare')
            aid = ''
            if file_date and k.get('bid') is not None:
                kid = str(k['keywordId'])
                if kid not in sb_aid:
                    sb_aid[kid] = f"{file_date}-{p['key']}-sbkw{len(sb_aid) + 1}"
                    p['actions'].append({'id': sb_aid[kid], 'inline': True, 'type': 'sb_keyword_bid', 'entity_id': kid,
                                         'campaign_id': str(k['campaignId']), 'ad_group_id': str(k['adGroupId']),
                                         'label': f"{k['keywordText']} [{str(k.get('matchType', '')).lower()}] ({'SBV' if g['video'] else 'SB'})",
                                         'campaign_name': cc.get('name', '?'), 'old_value': round(float(k['bid']), 2),
                                         'new_value': round(float(k['bid']), 2),
                                         'reason': 'Manuelle Gebotsanpassung aus der Ranking-Tabelle', 'priority': 'niedrig'})
                aid = sb_aid[kid]
            cs.append({'ad_type': 'SBV' if g['video'] else 'SB', 'campaign': cc.get('name', '?'), 'campaign_id': str(k['campaignId']),
                       'keyword_id': str(k['keywordId']), 'keyword_text': k['keywordText'], 'similar': sim != 'genau',
                       'match': str(k.get('matchType', '')).lower(), 'variant': ', '.join(sorted(variants[x] for x in asins)),
                       'on': not off, 'off_reason': ', '.join(off), 'bid': k.get('bid'),
                       'impr_7d': imp, 'clicks_7d': cl, 'ctr_7d': round(cl / imp * 100, 2) if imp else None,
                       'cpc_7d': round(cost / cl, 2) if cl else None, 'orders_7d': pur, 'spend_7d': round(cost, 2),
                       'acos_7d': round(cost / sal * 100, 1) if sal else None,
                       'tos_7d': round(float(tos) * (100 if float(tos) <= 1 else 1), 1) if tos not in (None, '') else None,
                       'tos_last': None, 'action_id': aid})
            n_sb += 1
        row['campaigns'] = sorted(cs, key=lambda x: (not x['on'], x['variant'], bool(x.get('ad_type')), x['match'] != 'exact', -(x.get('spend_7d') or 0)))
        # --- 2. organische Käufe
        mk = row.get('market')
        if not mk or mk.get('our_purchases') is None or not mk.get('period') or '–' not in mk['period']:
            continue
        s, e = mk['period'].split('–')
        adp = None
        if res.get('spst') is not None and (s, e) == sqp_per:
            spa, sba = (all_sp_ags, all_sb_ags) if mk.get('all_variants') else (main_sp_ags, main_sb_ags)
            adp = sum(num(x.get('purchasesSameSku7d')) for x in res['spst']
                      if str(x.get('searchTerm', '')).strip().lower() == kw and str(x.get('adGroupId')) in spa)
            adp += sum(num(x.get('purchases')) for x in (res.get('sbst') or [])
                       if str(x.get('searchTerm', '')).strip().lower() == kw and str(x.get('adGroupId')) in sba)
        ranks = rank_history(kw, s, e)
        our = num(mk['our_purchases'])
        if adp is not None:
            mk['ad_purchases'] = int(round(adp))
            mk['organic_purchases'] = max(0, int(round(our - adp)))
            mk['organic_share'] = round(mk['organic_purchases'] / our * 100, 1) if our else None
            mk['ad_exceeds'] = adp > our  # Werbezuordnung (7/14 Tage) zählt mehr Käufe als SQP → organisch ≈ 0, unscharf
            n_org += 1
        mk['organic_rank_avg'] = round(sum(ranks) / len(ranks), 1) if ranks else None
        mk['organic_rank_days'] = len(ranks)

json.dump(data, open(a.target, 'w'), ensure_ascii=False, indent=1)
if os.path.basename(a.target) == 'latest.json' and idx:
    shutil.copy(a.target, os.path.join(HERE, 'data', idx[-1] + '.json'))
print(f'ok · SB-Zeilen {n_sb} · organische Käufe für {n_org} Keywords · SQP-Zeitraum {sqp_per} · Kampagnenwoche {camp_win}')
