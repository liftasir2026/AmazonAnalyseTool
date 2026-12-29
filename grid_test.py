"""Gebots-Raster auswerten: Werbekosten, Umsatz und Werbeanteil je 3-Stunden-Fenster und Zeitraum (nur lesen).

Kosten: state/hour_spend.json (Stand jeweils zur Minute 45, Fenster also um 15 Minuten versetzt; Zwischenstände, Amazon bucht Klicks teils nach).
Umsatz: Bestellbericht (alle Käufe auf Amazon.de, auch ohne Werbung).
Für den Tab „Tests“: python3 grid_test.py dash → data/grid_test.json (Test t-gebots-raster-2912).
Aufruf: python3 grid_test.py 2026-12-22,2026-12-23,2026-12-27 2026-12-28:2027-01-10   (je Argument ein Zeitraum: Liste oder von:bis)
"""
import sys, os, io, csv, gzip, json, time, datetime, zoneinfo, collections, urllib.request
import sp_sessions as S

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = '2026-12-22,2026-12-23,2026-12-27'          # Tage mit laufender Werbung, abends noch überwiegend volle Gebote
START, END = '2026-12-29', '2027-01-11'
WIN = [('18–21 Uhr', [6]), ('21–24 Uhr', [7]), ('18–24 Uhr', [6, 7]), ('0–9 Uhr', [0, 1, 2]), ('9–18 Uhr', [3, 4, 5])]

Z = zoneinfo.ZoneInfo('Europe/Berlin')


def days(arg):
    if ':' in arg:
        a, b = (datetime.date.fromisoformat(x) for x in arg.split(':'))
        return [(a + datetime.timedelta(i)).isoformat() for i in range((b - a).days + 1)]
    return arg.split(',')


def spend():
    if os.getenv('ANALYSE_SYNC_TOKEN'):
        import sync_down
        return json.loads(sync_down.get('f=state/hour_spend.json'))['days']
    import ftplib, deploy
    b = io.BytesIO()
    with ftplib.FTP(deploy.FTP_HOST) as f:
        f.login(deploy.FTP_USER, deploy.FTP_PASS); f.retrbinary('RETR ' + deploy.REMOTE_DIR + '/state/hour_spend.json', b.write)
    return json.loads(b.getvalue())['days']


def block_cost(day):
    """Kosten je Fenster aus den Tagesständen; None, wenn ein Eckwert fehlt."""
    d = dict(enumerate(day)) if isinstance(day, list) else {int(k): v for k, v in day.items()}
    at = {h: sum(v for v in r.values() if isinstance(v, (int, float))) for h, r in d.items()}
    out = []
    for b in range(8):
        lo = 0.0 if b == 0 else at.get(b * 3 - 1); hi = at.get(b * 3 + 2)
        out.append(None if lo is None or hi is None or hi < lo - 0.5 else max(0.0, hi - lo))
    return out


def orders(first, last):
    t = S.token(S.cfg()); iso = lambda d: d.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    a = datetime.datetime.combine(datetime.date.fromisoformat(first), datetime.time(), Z)
    b = min(datetime.datetime.combine(datetime.date.fromisoformat(last) + datetime.timedelta(1), datetime.time(), Z), datetime.datetime.now(Z) - datetime.timedelta(minutes=3))
    r = S.req(t, 'POST', '/reports/2021-06-30/reports', {'reportType': 'GET_FLAT_FILE_ALL_ORDERS_DATA_BY_ORDER_DATE_GENERAL', 'marketplaceIds': ['A1PA6795UKMFR9'], 'dataStartTime': iso(a), 'dataEndTime': iso(b)})
    for _ in range(90):
        time.sleep(6); x = S.req(t, 'GET', '/reports/2021-06-30/reports/' + r['reportId'])
        if x['processingStatus'] in ('DONE', 'FATAL', 'CANCELLED'): break
    if x['processingStatus'] != 'DONE': sys.exit('Bestellbericht: ' + x['processingStatus'])
    doc = S.req(t, 'GET', '/reports/2021-06-30/documents/' + x['reportDocumentId']); raw = urllib.request.urlopen(doc['url']).read()
    if doc.get('compressionAlgorithm'): raw = gzip.decompress(raw)
    out = collections.defaultdict(lambda: [0, 0.0])
    for z in csv.DictReader(io.StringIO(raw.decode('utf-8', 'replace')), delimiter='\t'):
        if z.get('sales-channel') != 'Amazon.de' or z['order-status'] == 'Cancelled': continue
        p = datetime.datetime.fromisoformat(z['purchase-date'].replace('Z', '+00:00')).astimezone(Z)
        o = out[(p.date().isoformat(), p.hour // 3)]; o[0] += int(z['quantity'] or 0); o[1] += float(z['item-price'] or 0)
    return out


def dash():
    today = datetime.datetime.now(Z).date().isoformat(); sp = spend()
    last = min(END, (datetime.date.fromisoformat(today) - datetime.timedelta(1)).isoformat())
    now = days(f'{START}:{last}') if last >= START else []
    od = orders(BASE[:10], max(last, BASE[-10:]))
    def per(p):
        p = [d for d in p if d in sp and d < today]; bc = {d: block_cost(sp[d]) for d in p}; rows = []
        for n, bs in WIN:
            ok = [d for d in p if all(bc[d][b] is not None for b in bs)]; k = len(ok) or 1
            rows.append({'win': n, 'n': len(ok), 'ads': round(sum(bc[d][b] for d in ok for b in bs) / k, 2),
                         'sales': round(sum(od[(d, b)][1] for d in ok for b in bs) / k, 2), 'units': round(sum(od[(d, b)][0] for d in ok for b in bs) / k, 1)})
        q = sum(od[(d, b)][0] for d in p for b in range(8))
        return {'days': p, 'rows': rows, 'evening_share': round(100 * sum(od[(d, b)][0] for d in p for b in (6, 7)) / q, 1) if q else None}
    h = {}
    try: h = json.load(open(os.path.join(HERE, 'data', 'hour_stats.json')))['products']
    except Exception: pass
    tot = [sum(r[b] for v in h.values() for r in v['blocks']) for b in range(8)] if h else []
    out = {'generated': datetime.datetime.now(Z).strftime('%d.%m.%Y %H:%M'), 'start': START, 'end': END, 'base': per(BASE.split(',')), 'now': per(now),
           'evening_share_12w': round(100 * (tot[6] + tot[7]) / sum(tot), 1) if tot else None}
    json.dump(out, open(os.path.join(HERE, 'data', 'grid_test.json'), 'w'), ensure_ascii=False); print('grid_test.json:', len(out['now']['days']), 'Testtage')
    return out


def main():
    if sys.argv[1:] == ['dash']: dash(); return
    per = [days(a) for a in sys.argv[1:]]; sp = spend(); alld = sorted(d for p in per for d in p)
    od = orders(alld[0], alld[-1])
    for p in per:
        p = [d for d in p if d in sp and d < datetime.datetime.now(Z).date().isoformat()]; bc = {d: block_cost(sp[d]) for d in p}
        print('\n', p[0], '–', p[-1], f'({len(p)} Tage)'); print('Fenster   Tage  Werbung/Tag  Umsatz/Tag  Stück/Tag  Werbeanteil')
        rows = [(f'{b*3:02d}–{b*3+3:02d}', [b]) for b in range(8)] + [('18–24', [6, 7]), ('00–09', [0, 1, 2]), ('09–18', [3, 4, 5])]
        for n, bs in rows:
            ok = [d for d in p if all(bc[d][b] is not None for b in bs)]
            if not ok: print(n, '    keine Messung'); continue
            c = sum(bc[d][b] for d in ok for b in bs); u = sum(od[(d, b)][1] for d in ok for b in bs); q = sum(od[(d, b)][0] for d in ok for b in bs)
            print(f'{n}   {len(ok):>4}  {c/len(ok):>11.2f}  {u/len(ok):>10.2f}  {q/len(ok):>9.1f}  {(f"{c/u*100:.0f} %" if u else "–"):>11}')


if __name__ == '__main__':
    main()
