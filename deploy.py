"""Upload der Artikel-Analyse nach oneliqit.de/tools/amz/analyse/.

Nutzt die FTP-Zugangsdaten aus ../AmazonTransactionTool/.env (keine Kopie der
Zugangsdaten in diesem Ordner). Lädt index.html und alle JSON-Dateien aus data/
hoch. Aufruf:  python3 deploy.py            (alles)
               python3 deploy.py --data     (nur data/latest.json, data/index.json
                                             und die Tagesdatei von heute)
"""
import datetime
import ftplib
import os
import sys

from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, '..', 'AmazonTransactionTool', '.env'))

FTP_HOST = os.getenv('FTP_HOST')
FTP_USER = os.getenv('FTP_USER')
FTP_PASS = os.getenv('FTP_PASS')
# FTP_REMOTE_PATH zeigt z. B. auf …/tools/amz/transaction/dashboard.html
AMZ_DIR = os.path.dirname(os.path.dirname(os.getenv('FTP_REMOTE_PATH')))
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


def main():
    only_data = '--data' in sys.argv
    today = datetime.date.today().isoformat()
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
            for name in ('.htaccess', 'nightrule.php', 'nightrule_config.json'):
                put(ftp, os.path.join(HERE, 'cron', name), REMOTE_DIR + '/cron/' + name)
            ftp.cwd(REMOTE_DIR)
        ensure_dir(ftp, REMOTE_DIR + '/data')
        data_dir = os.path.join(HERE, 'data')
        for name in sorted(os.listdir(data_dir)):
            if not name.endswith('.json'):
                continue
            if only_data and name not in ('latest.json', 'index.json', 'history.json', 'today.json', 'unit_costs.json', 'business_rules.json', f'{today}.json'):
                continue
            put(ftp, os.path.join(data_dir, name), REMOTE_DIR + '/data/' + name)


if __name__ == '__main__':
    main()
