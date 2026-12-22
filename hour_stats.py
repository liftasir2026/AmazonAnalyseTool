"""Wann wird gekauft, wann lohnt sich ein Klick? Grundlage für den Tab „Nachtregel“.

- Bestellungen je Artikel, Wochentag und Stunde (SP-API, Bestellbericht nach Bestelldatum, ohne Stornos)
- Werbeklicks und Bestellungen aus Werbung je Artikel und Tag (Ads-API spAdvertisedProduct, DAILY)

Amazon gibt Klicks rückwirkend NUR je Tag heraus (timeUnit HOURLY wird für alle SP-Berichte abgelehnt, geprüft 22.12.2026).
Conversion gibt es rückwirkend daher je Wochentag, nicht je Uhrzeit.
Schreibt tmp/hour_raw.json (nur Summen, keine Bestellnummern oder Kundendaten).
Aufruf: python3 hour_stats.py start 2026-09-28 2026-12-20   → Berichte anfordern
        python3 hour_stats.py fetch                         → abholen (wiederholen, bis alles da ist)
        python3 hour_stats.py build                         → data/hour_stats.json für das Dashboard
Kosten je Stunde misst cron/hour_snap.php seit 22.12.2026 (state/hour_spend.json, kommt per sync_down.py).
"""
import collections, csv, datetime, gzip, io, json, os, sys, urllib.request
from zoneinfo import ZoneInfo
import ads_daily as A, sp_sessions as S

HERE = os.path.dirname(os.path.abspath(__file__))
JOB, OUT = os.path.join(HERE, 'tmp', 'hour_job.json'), os.path.join(HERE, 'tmp', 'hour_raw.json')
TZ = ZoneInfo('Europe/Berlin')


def chunks(a, b, n):
    while a <= b:
        e = min(b, a + datetime.timedelta(days=n - 1))
        yield a, e
        a = e + datetime.timedelta(days=1)


def start(a, b):
    a, b = datetime.date.fromisoformat(a), datetime.date.fromisoformat(b)
    tok, job = S.token(S.cfg()), {'from': a.isoformat(), 'to': b.isoformat(), 'orders': [], 'ads': []}
    iso = lambda d: datetime.datetime(d.year, d.month, d.day, tzinfo=TZ).isoformat()
    for x, y in chunks(a, b, 28):
        job['orders'].append(S.req(tok, 'POST', '/reports/2021-06-30/reports', {
            'reportType': 'GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL', 'marketplaceIds': [S.MARKETPLACE],
            'dataStartTime': iso(x), 'dataEndTime': iso(y + datetime.timedelta(days=1))})['reportId'])
    c = A.cfg(); at = A.token(c)
    for x, y in chunks(a, b, 28):
        body = {'name': f'stunden {x}', 'startDate': x.isoformat(), 'endDate': y.isoformat(), 'configuration': {
            'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': ['advertiser'], 'reportTypeId': 'spAdvertisedProduct', 'timeUnit': 'DAILY',
            'format': 'GZIP_JSON', 'columns': ['date', 'advertisedAsin', 'clicks', 'cost', 'purchases7d', 'sales7d']}}
        job['ads'].append(A.req(c, at, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId'])
    json.dump(job, open(JOB, 'w')); print('angefordert', job)


def fetch():
    job = json.load(open(JOB)); tok = S.token(S.cfg()); c = A.cfg(); at = A.token(c)
    so = [S.req(tok, 'GET', '/reports/2021-06-30/reports/' + i) for i in job['orders']]
    sa = [A.req(c, at, 'GET', '/reporting/reports/' + i) for i in job['ads']]
    print('Bestellungen', [r['processingStatus'] for r in so], '| Werbung', [r['status'] for r in sa])
    if any(r['processingStatus'] != 'DONE' for r in so):
        return False
    ads_ok = all(r['status'] == 'COMPLETED' for r in sa)   # Werbeberichte dauern oft 20–40 Min.; Bestellungen schon vorher speichern
    orders, skipped, seen = collections.Counter(), collections.Counter(), set()
    for r in so:
        doc = S.req(tok, 'GET', '/reports/2021-06-30/documents/' + r['reportDocumentId'])
        raw = urllib.request.urlopen(doc['url'], timeout=120).read()
        raw = gzip.decompress(raw) if doc.get('compressionAlgorithm') == 'GZIP' else raw
        try: txt = raw.decode('utf-8')
        except UnicodeDecodeError: txt = raw.decode('cp1252', 'replace')
        for row in csv.DictReader(io.StringIO(txt), delimiter='\t', quoting=csv.QUOTE_NONE):
            if row.get('sales-channel') != 'Amazon.de' or row.get('order-status') == 'Cancelled':
                skipped[(row.get('sales-channel'), row.get('order-status'))] += 1; continue
            k = (row['amazon-order-id'], row['asin'])
            if k in seen: continue
            seen.add(k)
            t = datetime.datetime.fromisoformat(row['purchase-date'].replace('Z', '+00:00')).astimezone(TZ)
            orders[(row['asin'], t.date().isoformat(), t.hour)] += 1
    ads = collections.defaultdict(lambda: [0, 0.0, 0, 0.0])
    for r in sa if ads_ok else []:
        for x in json.loads(gzip.decompress(urllib.request.urlopen(r['url'], timeout=120).read())):
            v = ads[(x['advertisedAsin'], x['date'])]
            v[0] += x['clicks']; v[1] += x['cost']; v[2] += x['purchases7d']; v[3] += x['sales7d']
    json.dump({'from': job['from'], 'to': job['to'], 'orders': [[*k, n] for k, n in sorted(orders.items())],
               'ads': [[*k, *v] for k, v in sorted(ads.items())]}, open(OUT, 'w'))
    print('Werbung fertig' if ads_ok else 'Werbung fehlt noch', '| Bestellpositionen', sum(orders.values()), '| ausgelassen', dict(skipped), '| Werbeklicks', sum(v[0] for v in ads.values()))
    return ads_ok


SKIP = ('2026-11-23', '2026-11-29')   # Black-Friday-Woche verzerrt einzelne Wochentage
MIN_DAYS = 28                          # so viele gemessene Tage braucht die Auswertung je Zeitfenster (jeder Wochentag 4×)


def weekday_rec(v, tot):
    """Gebots-Empfehlung je Wochentag aus der Klick-Conversion. Wenige Klicks werden zum Durchschnitt gezogen, damit Zufall keine Empfehlung auslöst."""
    n, k = v['clicks'], v['orders']; N, K = tot['clicks'] - n, tot['orders'] - k
    if n < 60 or not N or not K: return 0, 'zu wenig Klicks'
    avg = tot['orders'] / tot['clicks']; p = min(avg, .99)
    z = (k / n - K / N) / (p * (1 - p) * (1 / n + 1 / N)) ** .5
    rel = ((k + 100 * avg) / (n + 100)) / avg - 1
    # 6 Artikel × 7 Tage = 42 Vergleiche: bei 1,65 wären rund 4 Treffer reiner Zufall, daher strenger
    if abs(z) < 2.6: return 0, 'kein klarer Unterschied'
    return max(-20, min(20, int(round(rel * 100 / 5) * 5))), 'klar besser' if z > 0 else 'klar schlechter'


def build():
    d = json.load(open(OUT)); cfg = json.load(open(os.path.join(HERE, 'config.json')))['products']
    sp = os.path.join(HERE, 'state', 'hour_spend.json'); spend = json.load(open(sp))['days'] if os.path.exists(sp) else {}
    key = {a: p['key'] for p in cfg for a in [p['asin'], *(p.get('variant_asins') or [])]}
    use = lambda day: not (SKIP[0] <= day <= SKIP[1]); wd = lambda day: datetime.date.fromisoformat(day).weekday()
    days = [x for x in (( datetime.date.fromisoformat(d['from']) + datetime.timedelta(days=i)).isoformat()
            for i in range((datetime.date.fromisoformat(d['to']) - datetime.date.fromisoformat(d['from'])).days + 1)) if use(x)]
    nd = [sum(wd(x) == w for x in days) for w in range(7)]
    zero = lambda: {'hours': [[0] * 24 for _ in range(7)], 'wd': [{'clicks': 0, 'cost': 0.0, 'orders': 0, 'sales': 0.0} for _ in range(7)]}
    P = {p['key']: zero() for p in cfg}; by = collections.Counter()
    for a, day, h, n in d['orders']:
        k = key.get(a)
        if not k: continue
        by[(k, day, h)] += n
        if use(day): P[k]['hours'][wd(day)][h] += n
    for a, day, c, cost, o, sales in d['ads']:
        k = key.get(a)
        if k and use(day):
            v = P[k]['wd'][wd(day)]; v['clicks'] += c; v['cost'] += cost; v['orders'] += o; v['sales'] += sales
    # gemessene Kosten je Zeitfenster (nur Tage, für die auch Bestellungen vorliegen und alle Stunden gemessen sind)
    meas = {k: [[[0.0, 0] for _ in range(8)] for _ in range(7)] for k in P}; mdays = 0
    for day, hs in spend.items():
        hs = {int(h): v for h, v in (hs.items() if isinstance(hs, dict) else enumerate(hs))}
        if len(hs) < 24 or not d['from'] <= day <= d['to']: continue
        mdays += 1
        for k in P:
            for h in range(24):
                m = meas[k][wd(day)][h // 3]
                m[0] += max(0, hs[h].get(k, 0) - (hs[h - 1].get(k, 0) if h else 0)); m[1] += by[(k, day, h)]
    out = {'generated': datetime.datetime.now(TZ).strftime('%d.%m.%Y %H:%M'), 'from': d['from'], 'to': d['to'], 'skip': SKIP, 'days_per_wd': nd,
           'measured_days': mdays, 'measured_need': MIN_DAYS, 'measured_since': min(spend) if spend else None, 'products': {}}
    for k, v in P.items():
        tot = {f: sum(x[f] for x in v['wd']) for f in ('clicks', 'cost', 'orders', 'sales')}; n = sum(map(sum, v['hours'])); rows = []
        for x in v['wd']:
            r, why = weekday_rec(x, tot)
            rows.append({'clicks': x['clicks'], 'orders': x['orders'], 'cost': round(x['cost'], 2), 'cvr': round(100 * x['orders'] / x['clicks'], 1) if x['clicks'] else None,
                         'acos': round(100 * x['cost'] / x['sales'], 1) if x['sales'] else None, 'rec': r, 'why': why})
        hs = [sum(v['hours'][w][h] for w in range(7)) for h in range(24)]
        out['products'][k] = {'orders': n, 'blocks': [[sum(v['hours'][w][b * 3:b * 3 + 3]) for b in range(8)] for w in range(7)], 'hours': hs, 'wd': rows,
                              'cvr': round(100 * tot['orders'] / tot['clicks'], 1) if tot['clicks'] else None, 'acos': round(100 * tot['cost'] / tot['sales'], 1) if tot['sales'] else None,
                              'per10': [[round(10 * o / c, 2) if c >= 5 else None for c, o in row] for row in meas[k]] if mdays >= MIN_DAYS else None}
    json.dump(out, open(os.path.join(HERE, 'data', 'hour_stats.json'), 'w'), ensure_ascii=False)
    for k, v in out['products'].items():
        print(k, 'Bestellungen', v['orders'], '| Conv.', v['cvr'], '|', ' '.join(f"{n}:{r['cvr']}%/{r['clicks']}{'(%+d)' % r['rec'] if r['rec'] else ''}" for n, r in zip(('Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'), v['wd'])))


if __name__ == '__main__':
    a = sys.argv[1:2]
    start(*sys.argv[2:4]) if a == ['start'] else build() if a == ['build'] else fetch()
