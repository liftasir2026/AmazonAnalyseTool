"""Tägliche Sponsored-Products-Werte pro beworbener ASIN (Amazon Ads API, Report spAdvertisedProduct).

Schreibt data/ads_daily.json:
  { "generated": "...", "start": "YYYY-MM-DD", "end": "YYYY-MM-DD",
    "asins": { "<ASIN>": { "<YYYY-MM-DD>": {"impressions", "clicks", "cost", "orders", "units", "sales"} } } }

Zugangsdaten kommen aus ../AmazonCampaignTool/all-inkl-cron/config.php (wird per PHP als JSON gelesen,
nichts davon wird ausgegeben oder gespeichert). Aufruf: python3 ads_daily.py [tage=15]  |  python3 ads_daily.py --month [YYYY-MM]  (Vormonat → data/ads_month.json)
Hinweis: nur Sponsored Products; Werbe-Bestellungen nach Amazon-Zuordnung (7 Tage nach Klick).
"""
import datetime, gzip, json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PHP = os.path.join(HERE, '..', 'AmazonCampaignTool', 'all-inkl-cron', 'config.php')
API = 'https://advertising-api-eu.amazon.com'


ENV_KEYS = {'client_id': 'AMZ_ADS_CLIENT_ID', 'client_secret': 'AMZ_ADS_CLIENT_SECRET',
            'refresh_token': 'AMZ_ADS_REFRESH_TOKEN', 'profile_id': 'AMZ_ADS_PROFILE_ID'}


def cfg():
    """Zugangsdaten aus config.php (Mac) oder, wenn es die Datei nicht gibt, aus Umgebungsvariablen (Cloud)."""
    if not os.path.exists(CFG_PHP):
        c = {k: os.getenv(v) for k, v in ENV_KEYS.items()}
        if not all(c.values()):
            sys.exit('Amazon-Ads-Zugangsdaten fehlen: ' + ', '.join(v for k, v in ENV_KEYS.items() if not c[k]))
        return c
    out = subprocess.run(['php', '-r', f'echo json_encode(require "{CFG_PHP}");'], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def token(c):
    data = urllib.parse.urlencode({'grant_type': 'refresh_token', 'refresh_token': c['refresh_token'],
                                   'client_id': c['client_id'], 'client_secret': c['client_secret']}).encode()
    with urllib.request.urlopen('https://api.amazon.com/auth/o2/token', data, timeout=30) as r:
        return json.load(r)['access_token']


def req(c, tok, method, path, body=None, ctype='application/json'):
    h = {'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
         'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': ctype}
    for attempt in range(6):
        r = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, headers=h, method=method)
        try:
            with urllib.request.urlopen(r, timeout=60) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt < 5:
                time.sleep(15 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if attempt < 5:
                time.sleep(15 * (attempt + 1))  # Netzwerk kurz weg → erneut versuchen
                continue
            raise


def create_report(c, tok, body):
    """Bericht anfordern; 425 = gleicher Bericht läuft schon → dessen ID nutzen statt abzubrechen."""
    import re
    try:
        return req(c, tok, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
    except urllib.error.HTTPError as e:
        m = re.search(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})', e.read().decode('utf-8', 'replace')) if e.code == 425 else None
        if not m:
            raise
        print('Bericht existiert bereits, nutze', m.group(1))
        return m.group(1)


def main():
    out_name = 'ads_daily.json'
    if len(sys.argv) > 1 and sys.argv[1] == '--month':
        # Vormonat (oder --month YYYY-MM) -> data/ads_month.json
        if len(sys.argv) > 2:
            y, m = map(int, sys.argv[2].split('-'))
            start = datetime.date(y, m, 1)
        else:
            start = (datetime.date.today().replace(day=1) - datetime.timedelta(days=1)).replace(day=1)
        end = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1) - datetime.timedelta(days=1)
        out_name = 'ads_month.json'
    else:
        days = int(sys.argv[1]) if len(sys.argv) > 1 else 15
        end = datetime.date.today() - datetime.timedelta(days=1)
        start = end - datetime.timedelta(days=days - 1)
    c = cfg(); tok = token(c)
    body = {'name': f'analyse-daily-{start}-{end}-{int(time.time())}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
            'configuration': {'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': ['advertiser'], 'reportTypeId': 'spAdvertisedProduct',
                              'timeUnit': 'DAILY', 'format': 'GZIP_JSON',
                              'columns': ['date', 'advertisedAsin', 'impressions', 'clicks', 'cost', 'purchases7d', 'unitsSoldClicks7d', 'sales7d']}}
    rid = create_report(c, tok, body)
    for _ in range(180):  # bis zu ~30 Minuten
        time.sleep(10)
        st = req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            break
        if st['status'] == 'FAILED':
            sys.exit('Report fehlgeschlagen: ' + str(st.get('failureReason')))
    else:
        sys.exit('Report nicht rechtzeitig fertig')
    with urllib.request.urlopen(st['url'], timeout=60) as r:
        rows = json.loads(gzip.decompress(r.read()))
    out = {}
    for x in rows:
        d = out.setdefault(x['advertisedAsin'], {}).setdefault(x['date'], {'impressions': 0, 'clicks': 0, 'cost': 0.0, 'orders': 0, 'units': 0, 'sales': 0.0})
        d['impressions'] += x.get('impressions') or 0; d['clicks'] += x.get('clicks') or 0
        d['cost'] = round(d['cost'] + (x.get('cost') or 0), 2); d['orders'] += x.get('purchases7d') or 0
        d['units'] += x.get('unitsSoldClicks7d') or 0; d['sales'] = round(d['sales'] + (x.get('sales7d') or 0), 2)
    res = {'generated': datetime.datetime.now().strftime('%d.%m.%Y %H:%M'), 'start': start.isoformat(), 'end': end.isoformat(), 'asins': out}
    with open(os.path.join(HERE, 'data', out_name), 'w') as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(f'ok: {len(rows)} Zeilen, {len(out)} ASINs, {start} bis {end}')


if __name__ == '__main__':
    main()
