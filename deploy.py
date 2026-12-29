"""Upload der Artikel-Analyse nach oneliqit.de/tools/amz/analyse/.

Nutzt die FTP-Zugangsdaten aus ../AmazonTransactionTool/.env (keine Kopie der
Zugangsdaten in diesem Ordner). Lädt index.html und alle JSON-Dateien aus data/
hoch. Aufruf:  python3 deploy.py            (alles)
               python3 deploy.py --data     (nur data/latest.json, data/index.json
                                             und die Tagesdatei von heute)

Ohne FTP-Zugangsdaten (Cloud) werden die Daten über HTTPS hochgeladen:
sync/index.php mit Header X-Sync-Token = $ANALYSE_SYNC_TOKEN (nur data/*.json).
"""
import datetime
import ftplib
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(HERE, '..', 'AmazonTransactionTool', '.env'))
except ImportError:
    pass
SYNC_URL = 'https://oneliqit.de/tools/amz/analyse/sync/index.php'

FTP_HOST = os.getenv('FTP_HOST')
FTP_USER = os.getenv('FTP_USER')
FTP_PASS = os.getenv('FTP_PASS')
# FTP_REMOTE_PATH zeigt z. B. auf …/tools/amz/transaction/dashboard.html
AMZ_DIR = os.path.dirname(os.path.dirname(os.getenv('FTP_REMOTE_PATH') or '/x/x/x'))
REMOTE_DIR = AMZ_DIR + '/analyse'


def ensure_dir(ftp, path):
    cur = ''
    for d in [p for p in path.split('/') if p]:
        cur += '/' + d
        try:
            ftp.cwd(cur)
        except ftplib.error_perm:
            ftp.mkd(cur)
            ftp.cwd(cur)


def put(ftp, local, remote):
    with open(local, 'rb') as f:
        ftp.storbinary(f'STOR {remote}', f)
    print('FTP Upload →', remote)


def verweise(v, out):
    """Alle action_id, auf die eine Tabelle verweist (ohne die Aktionen selbst)."""
    if isinstance(v, dict):
        if v.get('action_id'):
            out.add(str(v['action_id']))
        for k, x in v.items():
            if k != 'actions':
                verweise(x, out)
    elif isinstance(v, list):
        for x in v:
            verweise(x, out)
    return out


def heal_auto(d):
    """Fehlende Gebots-Aktionen der Auto-Kampagnen aus ihren Zeilen neu anlegen. 28.12.2026: Beim Aufräumen eigener
    Empfehlungen („…-a1“) waren auch die „…-au<Target-ID>“ verschwunden, Gebote ließen sich nicht mehr speichern."""
    n = 0
    for p in d['products']:
        acts = p.setdefault('actions', []); ids = {a.get('id') for a in acts}
        for rows in (p.get('auto_targets') or {}).values():
            for x in rows:
                if x.get('action_id') and x['action_id'] not in ids:
                    ids.add(x['action_id']); n += 1
                    acts.append({'id': x['action_id'], 'inline': True, 'type': 'target_bid', 'entity_id': x['entity_id'], 'campaign_id': x['campaign_id'],
                                 'label': x['name'], 'campaign_name': x['campaign'], 'old_value': x['bid'], 'new_value': x['bid'],
                                 'reason': 'Manuelle Gebotsanpassung aus den Auto-Kampagnen', 'priority': 'niedrig'})
    return n


def heal_files(today):
    for name in ('latest.json', f'{today}.json'):
        f = os.path.join(HERE, 'data', name)
        if os.path.exists(f):
            d = json.load(open(f)); n = heal_auto(d)
            if n:
                json.dump(d, open(f, 'w'), ensure_ascii=False)
                print(f'{name}: {n} fehlende Aktionen der Auto-Kampagnen neu angelegt')


def check_fresh():
    """Tageslauf-Sperre: Targets und Keywords müssen von heute sein (22.12.2026: frische Werte waren mit denen vom Vortag überschrieben)."""
    load = lambda f: json.load(open(os.path.join(HERE, 'data', f)))
    d = load('latest.json'); day = d.get('file_date') or ''; bad = []
    if day != (load('index.json') or [''])[-1]:
        bad.append('data/index.json endet nicht mit ' + day)
    tage = {}

    def frueher(aid):
        """Ziel, das api.php unter dieser Nummer findet: Es sucht in der Datei des Datums, mit dem die Nummer beginnt."""
        t = aid[:10]
        if t not in tage:
            try:
                tage[t] = {a['id']: str(a.get('entity_id')) for q in load(t + '.json')['products'] for a in q.get('actions') or []}
            except (FileNotFoundError, ValueError):
                tage[t] = {}
        return tage[t].get(aid)

    want = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
    for p in d['products']:
        if p.get('profit') and p.get('profit_fetched') != day:
            bad.append(f"{p['key']}: Gewinn aus Sellerboard vom {p.get('profit_fetched')} statt {day}")
        tot = [a for a in p.get('actions') or [] if not str(a.get('id', '')).startswith(day) and str(a.get('entity_id')) != frueher(str(a.get('id', '')))]
        if tot:
            bad.append(f"{p['key']}: {len(tot)} Aktionen mit alter Nummer, die ihr Ziel nicht finden (z. B. {tot[0].get('id')})")
        ids = {str(a.get('id')) for a in p.get('actions') or []}
        weg = sorted(x for x in verweise(p, set()) if x.startswith(day) and x not in ids)
        if weg:
            bad.append(f"{p['key']}: {len(weg)} Zeilen ohne ihre Aktion, Gebot und Schalter gehen dort nicht (z. B. {weg[0]}) – enrich_keywords.py/targets_enrich.py/sb_organic_enrich.py neu laufen lassen und Aktionen nicht löschen")
        to = ((p.get('product_targets') or {}).get('period') or {}).get('to')
        if to != want:
            bad.append(f"{p['key']}: Produkt-Targets bis {to} statt {want}")
        old = sum(1 for r in p['ranks']['rows'] for c in r.get('campaigns') or [] if c.get('action_id') and not c['action_id'].startswith(day))
        if old:
            bad.append(f"{p['key']}: {old} Kampagnen-Zeilen der Ranking-Tabelle vom Vortag")
    return bad


def data_names(only_data, today):
    data_dir = os.path.join(HERE, 'data')
    for name in sorted(os.listdir(data_dir)):
        if not name.endswith('.json'):
            continue
        if only_data and name not in ('latest.json', 'index.json', 'history.json', 'today.json', 'unit_costs.json', 'business_rules.json', 'keyword_flags.json', f'{today}.json',
                                         # Zwischenspeicher, damit der Cloud-Lauf sie per sync_down.py wiederbekommt
                                         'sp_sessions_cache.json', 'live_since.json', 'bad_history.json', 'ads_daily.json', 'sb_daily.json', 'brand.json', 'sqp_cache.json', 'sqp.json', 'grid_test.json', 'ads_month.json', 'asin_titles.json', 'month.json', 'hour_stats.json'):
            continue
        yield name


def https_put(name):
    body = open(os.path.join(HERE, 'data', name), 'rb').read()
    rq = urllib.request.Request(f'{SYNC_URL}?f=data/{name}', data=body, method='PUT',
                                headers={'X-Sync-Token': os.environ['ANALYSE_SYNC_TOKEN'], 'Content-Type': 'application/json'})
    for i in range(4):
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                r.read()
            print('HTTPS Upload → data/' + name)
            return
        except Exception as e:
            if i == 3:
                raise
            print('  Wiederholung', name, e)


def main():
    only_data = '--data' in sys.argv
    today = datetime.date.today().isoformat()
    if only_data:
        heal_files(today)
    if only_data and '--force' not in sys.argv:
        bad = check_fresh()
        if bad:
            sys.exit('NICHT HOCHGELADEN – latest.json ist nicht vollständig von heute (siehe CLOUD_RUN.md, „ALLE DREI, BEVOR“):\n  ' + '\n  '.join(bad))
    if not FTP_HOST:
        if not os.getenv('ANALYSE_SYNC_TOKEN'):
            sys.exit('Weder FTP-Zugangsdaten noch ANALYSE_SYNC_TOKEN vorhanden.')
        if not only_data:
            print('Hinweis: ohne FTP werden nur die Daten hochgeladen (index.html/PHP nur vom Mac).')
        for name in data_names(only_data, today):
            https_put(name)
        return
    with ftplib.FTP(FTP_HOST) as ftp:
        ftp.login(FTP_USER, FTP_PASS)
        ftp.set_pasv(True)
        ensure_dir(ftp, REMOTE_DIR)
        if not only_data:
            put(ftp, os.path.join(HERE, 'index.html'), REMOTE_DIR + '/index.html')
            put(ftp, os.path.join(HERE, 'api.php'), REMOTE_DIR + '/api.php')
            put(ftp, os.path.join(HERE, 'profit_live.php'), REMOTE_DIR + '/profit_live.php')
            ensure_dir(ftp, REMOTE_DIR + '/state')
            # nur den Zugriffsschutz hochladen, nie das Aktions-Protokoll
            put(ftp, os.path.join(HERE, 'state', '.htaccess'), REMOTE_DIR + '/state/.htaccess')
            # Nachtregel (Ersatz für Scale-Insights-Dayparting), vom All-Inkl-Cronjob aufgerufen
            ensure_dir(ftp, REMOTE_DIR + '/cron')
            # nightrule_config.json NICHT hochladen: wird auf dem Server im Tool gepflegt (Knopf „Nachtregel“) – sonst überschrieben
            for name in ('.htaccess', 'nightrule.php', 'hour_snap.php', 'usage_today.php', 'ads_report.php'):
                put(ftp, os.path.join(HERE, 'cron', name), REMOTE_DIR + '/cron/' + name)
            # HTTPS-Datenabgleich für die Cloud-Analyse
            ensure_dir(ftp, REMOTE_DIR + '/sync')
            for name in ('.htaccess', 'index.php'):
                put(ftp, os.path.join(HERE, 'sync', name), REMOTE_DIR + '/sync/' + name)
            ftp.cwd(REMOTE_DIR)
        ensure_dir(ftp, REMOTE_DIR + '/data')
        for name in data_names(only_data, today):
            put(ftp, os.path.join(HERE, 'data', name), REMOTE_DIR + '/data/' + name)


if __name__ == '__main__':
    main()
