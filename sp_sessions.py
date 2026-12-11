"""Sitzungen, Buy Box, Einheiten und Umsatz je SKU und Tag (plus Summen je Artikel über alle Varianten) aus der Amazon Selling-Partner-API (Sales & Traffic Report).

Ersetzt das Auslesen des Seller-Central-Geschäftsberichts im Browser.
Pro Tag wird ein Bericht GET_SALES_AND_TRAFFIC_REPORT (asinGranularity SKU) angefordert, alle parallel.

Schreibt tmp/sessions.json:
  {"fetched": "...", "days": ["YYYY-MM-DD", ...],
   "skus": {"<SKU>": {"<YYYY-MM-DD>": {"sessions", "buybox", "units", "cvr"}}},
   "products": {"<key>": {"sku", "cvr_14d", "cvr_prev"}}}

Zugangsdaten: ../AmazonInventoryTool/all-inkl-cron/config.php (Mac) oder Umgebungsvariablen
AMZ_SP_CLIENT_ID, AMZ_SP_CLIENT_SECRET, AMZ_SP_REFRESH_TOKEN (Cloud). Nichts davon wird ausgegeben.
Aufruf: python3 sp_sessions.py [tage=14]
"""
import datetime, gzip, json, os, subprocess, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PHP = os.path.join(HERE, '..', 'AmazonInventoryTool', 'all-inkl-cron', 'config.php')
API = 'https://sellingpartnerapi-eu.amazon.com'
MARKETPLACE = 'A1PA6795UKMFR9'
ENV_KEYS = {'client_id': 'AMZ_SP_CLIENT_ID', 'client_secret': 'AMZ_SP_CLIENT_SECRET', 'refresh_token': 'AMZ_SP_REFRESH_TOKEN'}


def cfg():
    if not os.path.exists(CFG_PHP):
        c = {k: os.getenv(v) for k, v in ENV_KEYS.items()}
        if not all(c.values()):
            sys.exit('SP-API-Zugangsdaten fehlen: ' + ', '.join(v for k, v in ENV_KEYS.items() if not c[k]))
        return c
    out = subprocess.run(['php', '-r', f'echo json_encode(require "{CFG_PHP}");'], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def token(c):
    data = urllib.parse.urlencode({'grant_type': 'refresh_token', 'refresh_token': c['refresh_token'],
                                   'client_id': c['client_id'], 'client_secret': c['client_secret']}).encode()
    with urllib.request.urlopen('https://api.amazon.com/auth/o2/token', data, timeout=30) as r:
        return json.load(r)['access_token']


def req(tok, method, path, body=None):
    for attempt in range(6):
        rq = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body else None,
                                    headers={'x-amz-access-token': tok, 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(rq, timeout=60) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 5:
                time.sleep(30 * (attempt + 1))
                continue
            raise RuntimeError(f'SP-API {method} {path.split("?")[0]}: {e.code} {e.read()[:300]!r}')
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            if attempt < 5:
                time.sleep(10 * (attempt + 1))  # Netzwerk kurz weg → erneut versuchen
                continue
            raise


def main():
    days_n = int(sys.argv[1]) if len(sys.argv) > 1 else 14
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    skus = {p['sku']: p['key'] for p in prods if p.get('sku')}
    asin_key = {}
    for p in prods:
        for a in [p.get('asin')] + list(p.get('variant_asins') or []):
            if a:
                asin_key[a] = p['key']
    y = datetime.date.today() - datetime.timedelta(days=1)
    days = [(y - datetime.timedelta(days=i)).isoformat() for i in range(days_n - 1, -1, -1)]

    cache_p = os.path.join(HERE, 'data', 'sp_sessions_cache.json')
    cache = json.load(open(cache_p)) if os.path.exists(cache_p) else {}
    if cache.get('v') != 2:
        cache = {'v': 2, 'days': {}}
    cdays = cache['days']
    fresh = set(days[-3:])  # die letzten 3 Tage immer neu holen (Amazon trägt nach)
    todo = [d for d in days if d not in cdays or d in fresh]

    c = cfg()
    tok = token(c)
    rep_ids = {}
    for d in todo:
        r = req(tok, 'POST', '/reports/2021-06-30/reports', {
            'reportType': 'GET_SALES_AND_TRAFFIC_REPORT', 'marketplaceIds': [MARKETPLACE],
            'dataStartTime': d + 'T00:00:00Z', 'dataEndTime': d + 'T23:59:59Z',
            'reportOptions': {'dateGranularity': 'DAY', 'asinGranularity': 'SKU'}})
        rep_ids[d] = r['reportId']
        time.sleep(3)

    docs, failed, t0 = {}, {}, time.time()
    while len(docs) + len(failed) < len(todo) and time.time() - t0 < 1500:
        time.sleep(20)
        for d, rid in rep_ids.items():
            if d in docs or d in failed:
                continue
            st = req(tok, 'GET', f'/reports/2021-06-30/reports/{rid}')
            if st['processingStatus'] == 'DONE':
                docs[d] = st['reportDocumentId']
            elif st['processingStatus'] in ('CANCELLED', 'FATAL'):
                failed[d] = st['processingStatus']

    out = {d: {} for d in todo}
    for d, doc_id in docs.items():
        meta = req(tok, 'GET', f'/reports/2021-06-30/documents/{doc_id}')
        raw = urllib.request.urlopen(meta['url'], timeout=60).read()
        if meta.get('compressionAlgorithm') == 'GZIP':
            raw = gzip.decompress(raw)
        for row in json.loads(raw).get('salesAndTrafficByAsin', []):
            sku, asin = row.get('sku'), row.get('childAsin')
            if sku not in skus and asin not in asin_key:
                continue
            t, s = row.get('trafficByAsin', {}), row.get('salesByAsin', {})
            prev = out[d].get(sku)
            v = {'asin': asin, 'sessions': t.get('sessions', 0), 'buybox': t.get('buyBoxPercentage'),
                 'units': s.get('unitsOrdered', 0), 'sales': (s.get('orderedProductSales') or {}).get('amount', 0)}
            if prev:  # gleiche SKU mehrfach (sollte nicht vorkommen) → addieren
                for k in ('sessions', 'units', 'sales'):
                    v[k] += prev[k]
            out[d][sku] = v
    for d in docs:
        cdays[d] = out[d]
    cache['days'] = cdays = {d: v for d, v in cdays.items() if d >= days[0]}
    json.dump(cache, open(cache_p, 'w'), ensure_ascii=False)
    have = set(cdays)

    res = {'fetched': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), 'days': days,
           'missing_days': sorted(set(days) - have), 'skus': {}, 'products': {}}
    for sku, key in skus.items():
        per = {}
        for d in days:
            if d not in have:
                continue
            v = dict(cdays[d].get(sku, {'sessions': 0, 'buybox': None, 'units': 0, 'sales': 0}))
            if d == days[-1] and not v['sessions']:
                v['sessions'] = None  # letzter Tag oft noch ohne Sitzungen
            v['cvr'] = round(v['units'] / v['sessions'] * 100, 1) if v['sessions'] else None
            per[d] = v
        res['skus'][sku] = per

        def cvr(ds):
            se = sum(per[d]['sessions'] for d in ds if d in per and per[d]['sessions'])
            un = sum(per[d]['units'] for d in ds if d in per and per[d]['sessions'])
            return round(un / se * 100, 1) if se else None
        # alle Varianten des Artikels (wie Scale Insights get_sales_data mit parent_asin)
        allv = {d: [v for v in cdays[d].values() if asin_key.get(v.get('asin')) == key] for d in days if d in have}
        daily = [{'date': d, 'sessions': per[d]['sessions'], 'cvr': per[d]['cvr'],
                  'units': sum(v['units'] for v in allv[d]), 'sales': round(sum(v['sales'] for v in allv[d]), 2)}
                 for d in days if d in have]
        last7, prev7 = days[-7:], days[-14:-7]
        tot = lambda ds, f: round(sum(x[f] for x in daily if x['date'] in ds), 2)
        res['products'][key] = {'sku': sku, 'cvr_14d': cvr(days), 'cvr_prev': cvr(days[:7]), 'daily': daily,
                                'units_7d': tot(last7, 'units'), 'units_prev_7d': tot(prev7, 'units'),
                                'sales_7d': tot(last7, 'sales')}

    os.makedirs(os.path.join(HERE, 'tmp'), exist_ok=True)
    json.dump(res, open(os.path.join(HERE, 'tmp', 'sessions.json'), 'w'), ensure_ascii=False, indent=1)
    print(f'tmp/sessions.json: {len(have & set(days))}/{len(days)} Tage ({len(docs)} neu abgerufen), {len(skus)} SKUs'
          + (f' – fehlend: {", ".join(res["missing_days"])}' if res['missing_days'] else ''))
    for key, v in res['products'].items():
        print(f'  {key:12} {v["sku"]:10} CVR 14T {v["cvr_14d"]} %  (erste 7 T. {v["cvr_prev"]} %)  '
              f'Einheiten 7T {v["units_7d"]} (Vorwoche {v["units_prev_7d"]}), Umsatz 7T {v["sales_7d"]} €')


if __name__ == '__main__':
    main()
