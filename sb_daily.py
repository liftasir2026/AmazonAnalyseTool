"""Sponsored Brands (Produktkollektion und Video) je Artikel und Tag aus der Amazon Ads API.

SB-Anzeigen zeigen mehrere Produkte, daher gibt es keinen Bericht je beworbener ASIN. Stattdessen:
Tagesbericht sbCampaigns je Kampagne + Zuordnung Kampagne → Artikel über die ASINs der Anzeigen (creative.asins).
Eine Kampagne, deren Anzeigen ASINs aus mehreren Artikeln zeigen, wird dem Artikel mit den meisten ASINs zugeordnet.

Schreibt data/sb_daily.json:
  {"generated", "start", "end", "products": {key: {"YYYY-MM-DD": {cost, sales, orders, clicks, impressions}}},
   "campaigns": {campaignId: {"name", "key", "video"}}}
Aufruf: python3 sb_daily.py [tage=15]   (Zugangsdaten wie ads_daily.py)
"""
import datetime, gzip, json, os, sys, time, urllib.error, urllib.request

import ads_daily as A

HERE = os.path.dirname(os.path.abspath(__file__))
SBC = 'application/vnd.sbcampaignresource.v4+json'
SBA = 'application/vnd.sbadresource.v4+json'


def lst(c, tok, path, media, key):
    res, nxt = [], None
    while True:
        b = {'stateFilter': {'include': ['ENABLED', 'PAUSED', 'ARCHIVED']}, 'maxResults': 100, **({'nextToken': nxt} if nxt else {})}
        for attempt in range(6):
            r = urllib.request.Request(A.API + path, data=json.dumps(b).encode(), method='POST',
                                       headers={'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
                                                'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': media, 'Accept': media})
            try:
                with urllib.request.urlopen(r, timeout=60) as resp:
                    j = json.load(resp)
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code not in (429, 500, 502, 503) or attempt == 5:
                    raise
                time.sleep(15 * (attempt + 1))
        res += j.get(key, []); nxt = j.get('nextToken')
        if not nxt:
            return res


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    asin_key = {a: p['key'] for p in prods for a in [p['asin']] + list(p.get('variant_asins') or []) if a}
    c = A.cfg()
    tok = A.token(c)
    end = datetime.date.today() - datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=days - 1)

    body = {'name': f'analyse-sbdaily-{start}-{end}-{int(time.time())}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
            'configuration': {'adProduct': 'SPONSORED_BRANDS', 'groupBy': ['campaign'], 'reportTypeId': 'sbCampaigns',
                              'timeUnit': 'DAILY', 'format': 'GZIP_JSON',
                              'columns': ['date', 'campaignId', 'impressions', 'clicks', 'cost', 'purchases', 'sales']}}
    rid = A.create_report(c, tok, body)

    camps = {str(x['campaignId']): x for x in lst(c, tok, '/sb/v4/campaigns/list', SBC, 'campaigns')}
    votes = {}
    video = {}
    for ad in lst(c, tok, '/sb/v4/ads/list', SBA, 'ads'):
        cid = str(ad.get('campaignId'))
        cr = ad.get('creative') or {}
        for a in cr.get('asins') or []:
            if a in asin_key:
                votes.setdefault(cid, {}).setdefault(asin_key[a], 0)
                votes[cid][asin_key[a]] += 1
        if 'video' in str(ad.get('adType', '') + str(cr.get('type', ''))).lower() or cr.get('videoAssetIds'):
            video[cid] = True
    camp_key = {cid: max(v, key=v.get) for cid, v in votes.items()}
    # Marken-Kampagnen über alle Artikel (z. B. ONELIQIT_PROTECT_SB_…_Marke) keinem Artikel zurechnen – eigener Tab „Marke“
    camp_key = {cid: k for cid, k in camp_key.items() if not str((camps.get(cid) or {}).get('name', '')).endswith('_Marke')}

    rows = None
    for _ in range(180):  # bis zu ~30 Minuten
        st = A.req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            with urllib.request.urlopen(st['url'], timeout=120) as r:
                rows = json.loads(gzip.decompress(r.read()))
            break
        if st['status'] == 'FAILED':
            sys.exit('SB-Bericht fehlgeschlagen: ' + str(st.get('failureReason')))
        time.sleep(10)
    if rows is None:
        sys.exit('SB-Bericht nicht rechtzeitig fertig')

    out = {p['key']: {} for p in prods}
    unassigned = 0.0
    for x in rows:
        k = camp_key.get(str(x.get('campaignId')))
        if not k:
            unassigned += x.get('cost') or 0
            continue
        d = out[k].setdefault(x['date'], {'cost': 0.0, 'sales': 0.0, 'orders': 0, 'clicks': 0, 'impressions': 0})
        d['cost'] += x.get('cost') or 0; d['sales'] += x.get('sales') or 0; d['orders'] += x.get('purchases') or 0
        d['clicks'] += x.get('clicks') or 0; d['impressions'] += x.get('impressions') or 0
    for per in out.values():
        for v in per.values():
            v['cost'] = round(v['cost'], 2); v['sales'] = round(v['sales'], 2)
    res = {'generated': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), 'start': start.isoformat(), 'end': end.isoformat(),
           'products': out, 'unassigned_cost': round(unassigned, 2),
           'campaigns': {cid: {'name': (camps.get(cid) or {}).get('name'), 'key': k, 'video': bool(video.get(cid))} for cid, k in camp_key.items()}}
    json.dump(res, open(os.path.join(HERE, 'data', 'sb_daily.json'), 'w'), ensure_ascii=False)
    for k, per in out.items():
        cost = round(sum(v['cost'] for v in per.values()), 2); sales = round(sum(v['sales'] for v in per.values()), 2)
        n = sum(1 for v in camp_key.values() if v == k)
        print(f'  {k:10} {n} SB-Kampagnen | {days} T.: Kosten {cost} €, Umsatz {sales} €')
    if unassigned:
        print(f'  ohne Artikelzuordnung: {round(unassigned, 2)} € (Kampagnen ohne eigene ASIN)')


if __name__ == '__main__':
    main()
