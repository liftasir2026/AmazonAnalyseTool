"""Marken-Kampagnen (Suche nach ONELIQIT) über alle Artikel für den Tab „🏷️ Marke“.

Marken-Kampagnen = SP/SB-Kampagnen, deren Name PROTECT und ONELIQIT enthält oder auf _Marke endet
(nicht: Produktseiten-Schutz _PT_/PDP/EIGENSCHUTZ). Holt je einen Tagesbericht spCampaigns und sbCampaigns
(30 Tage) und hängt die Suchbegriffe der SP-Marken-Kampagnen aus tmp/ads_perf.json an.

Schreibt data/brand.json. Aufruf: python3 brand_report.py   (nach ads_perf.py)
"""
import datetime, gzip, json, os, re, sys, time, urllib.request

import ads_daily as A
import sb_daily as S

HERE = os.path.dirname(os.path.abspath(__file__))
BRAND = re.compile(r'one\s*li[qk]u?i[td]|oneliq|one\s*liq', re.I)
SPC = 'application/vnd.spCampaign.v3+json'


def is_brand(name):
    n = name or ''
    if re.search(r'_PT_|PDP|EIGENSCHUTZ', n, re.I):
        return False
    return n.endswith('_Marke') or ('PROTECT' in n and 'ONELIQIT' in n.upper())


def sp_campaigns(c, tok):
    res, nxt = [], None
    while True:
        b = {'stateFilter': {'include': ['ENABLED', 'PAUSED']}, 'maxResults': 100, **({'nextToken': nxt} if nxt else {})}
        r = urllib.request.Request(A.API + '/sp/campaigns/list', data=json.dumps(b).encode(), method='POST', headers={
            'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
            'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': SPC, 'Accept': SPC})
        with urllib.request.urlopen(r, timeout=60) as resp:
            j = json.load(resp)
        res += j.get('campaigns', []); nxt = j.get('nextToken')
        if not nxt:
            return res


def fetch(c, tok, rid):
    for _ in range(180):
        st = A.req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            with urllib.request.urlopen(st['url'], timeout=120) as r:
                return json.loads(gzip.decompress(r.read()))
        if st['status'] == 'FAILED':
            sys.exit('Bericht fehlgeschlagen: ' + str(st.get('failureReason')))
        time.sleep(10)
    sys.exit('Bericht nicht rechtzeitig fertig')


def main():
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    names = {p['key']: p.get('name', p['key']) for p in prods}
    c = A.cfg(); tok = A.token(c)
    end = datetime.date.today() - datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=29)
    stamp = int(time.time())
    r_sp = A.create_report(c, tok, {'name': f'analyse-brand-sp-{stamp}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
        'configuration': {'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': ['campaign'], 'reportTypeId': 'spCampaigns', 'timeUnit': 'DAILY',
                          'format': 'GZIP_JSON', 'columns': ['date', 'campaignId', 'impressions', 'clicks', 'cost', 'purchases7d', 'sales7d']}})
    r_sb = A.create_report(c, tok, {'name': f'analyse-brand-sb-{stamp}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
        'configuration': {'adProduct': 'SPONSORED_BRANDS', 'groupBy': ['campaign'], 'reportTypeId': 'sbCampaigns', 'timeUnit': 'DAILY',
                          'format': 'GZIP_JSON', 'columns': ['date', 'campaignId', 'impressions', 'clicks', 'cost', 'purchases', 'sales']}})

    camps = {}
    for x in sp_campaigns(c, tok):
        if is_brand(x['name']):
            camps[str(x['campaignId'])] = {'id': str(x['campaignId']), 'name': x['name'], 'type': 'SP', 'state': x['state'].lower(),
                                           'budget': (x.get('budget') or {}).get('budget')}
    sb_ads = {}
    for ad in S.lst(c, tok, '/sb/v4/ads/list', S.SBA, 'ads'):
        sb_ads.setdefault(str(ad.get('campaignId')), []).append(ad)
    for x in S.lst(c, tok, '/sb/v4/campaigns/list', S.SBC, 'campaigns'):
        if is_brand(x['name']) and x['state'] != 'ARCHIVED':
            ads = sb_ads.get(str(x['campaignId']), [])
            camps[str(x['campaignId'])] = {'id': str(x['campaignId']), 'name': x['name'], 'type': 'SB', 'state': x['state'].lower(),
                'budget': x.get('budget'),
                'ads': [{'name': a.get('name'), 'state': a.get('state', '').lower(), 'asins': (a.get('creative') or {}).get('asins'),
                         'status': ((a.get('extendedData') or {}).get('servingStatus') or '').replace('AD_STATUS_', '').lower()} for a in ads]}
    # Artikel je Kampagne über den Namen (Präfix vor _PROTECT)
    pref = {'Kaminscheibenreiniger': 'kamin', 'Grillpflegespray': 'grill', 'Schimmelentferner': 'schimmel', 'Imprägnierspray': 'impraeg', 'Etikettenlöser': 'etikett'}
    for v in camps.values():
        k = next((k for p, k in pref.items() if v['name'].startswith(p)), None)
        v['product'] = names.get(k, 'alle Artikel') if k else 'alle Artikel'

    rows = [(x, 'SP') for x in fetch(c, tok, r_sp)] + [(x, 'SB') for x in fetch(c, tok, r_sb)]
    days = {d: (end - datetime.timedelta(days=d - 1)).isoformat() for d in (7, 14, 30)}
    empty = lambda: {'impr': 0, 'clicks': 0, 'cost': 0.0, 'orders': 0, 'sales': 0.0}
    for v in camps.values():
        v['p'] = {str(d): empty() for d in days}
    daily = {}
    for x, t in rows:
        cid = str(x.get('campaignId'))
        if cid not in camps:
            continue
        o = x.get('purchases7d', x.get('purchases')) or 0; s = x.get('sales7d', x.get('sales')) or 0
        dd = daily.setdefault(x['date'], empty())
        for agg in [dd] + [camps[cid]['p'][str(d)] for d, since in days.items() if x['date'] >= since]:
            agg['impr'] += x.get('impressions') or 0; agg['clicks'] += x.get('clicks') or 0
            agg['cost'] += x.get('cost') or 0; agg['orders'] += o; agg['sales'] += s

    def fin(a):
        a['cost'] = round(a['cost'], 2); a['sales'] = round(a['sales'], 2)
        a['acos'] = round(a['cost'] / a['sales'] * 100, 1) if a['sales'] else None
        a['cpc'] = round(a['cost'] / a['clicks'], 2) if a['clicks'] else None
        a['ctr'] = round(a['clicks'] / a['impr'] * 100, 2) if a['impr'] else None
        a['cvr'] = round(a['orders'] / a['clicks'] * 100, 1) if a['clicks'] else None
        return a
    totals = {}
    for d in days:
        t = empty()
        for v in camps.values():
            fin(v['p'][str(d)])
            for k in ('impr', 'clicks', 'cost', 'orders', 'sales'):
                t[k] += v['p'][str(d)][k]
        totals[str(d)] = fin(t)

    # Suchbegriffe der SP-Marken-Kampagnen (aus ads_perf.py, gleicher Zeitraum wie dort)
    terms = {}
    try:
        ap = json.load(open(os.path.join(HERE, 'tmp', 'ads_perf.json')))
        st_period = ap.get('periods', {}).get('search_terms')
        seen = set()
        for p in ap['products'].values():
            for s in p.get('search_terms', []):
                if str(s.get('campaign_id')) not in camps:
                    continue
                key = (s['term'], str(s.get('campaign_id')), s.get('keyword_id'))
                if key in seen:
                    continue
                seen.add(key)
                a = terms.setdefault(s['term'], {'term': s['term'], 'brand': bool(BRAND.search(s['term'])), 'clicks': 0, 'cost': 0.0, 'orders': 0, 'sales': 0.0, 'campaigns': set()})
                a['clicks'] += s.get('clicks') or 0; a['cost'] += s.get('cost') or 0
                a['orders'] += s.get('orders') or 0; a['sales'] += s.get('sales') or 0
                a['campaigns'].add(camps[str(s['campaign_id'])]['name'])
    except FileNotFoundError:
        st_period = None
    tl = []
    for a in terms.values():
        a['cost'] = round(a['cost'], 2); a['sales'] = round(a['sales'], 2)
        a['acos'] = round(a['cost'] / a['sales'] * 100, 1) if a['sales'] else None
        a['campaigns'] = sorted(a['campaigns'])
        tl.append(a)
    tl.sort(key=lambda a: -a['cost'])

    res = {'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), 'end': end.isoformat(),
           'periods': {str(d): [since, end.isoformat()] for d, since in days.items()}, 'totals': totals,
           'daily': {k: fin(v) for k, v in sorted(daily.items())},
           'campaigns': sorted(camps.values(), key=lambda v: (v['state'] != 'enabled', -v['p']['30']['cost'])),
           'search_terms': tl[:60], 'search_terms_period': st_period}
    json.dump(res, open(os.path.join(HERE, 'data', 'brand.json'), 'w'), ensure_ascii=False)
    t = totals['30']
    print(f"Marke: {len(camps)} Kampagnen | 30 T.: Kosten {t['cost']} €, Umsatz {t['sales']} €, ACOS {t['acos']} % | {len(tl)} Suchbegriffe, ohne Marke: {sum(1 for a in tl if not a['brand'])}")


if __name__ == '__main__':
    main()
