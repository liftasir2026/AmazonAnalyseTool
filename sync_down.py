"""Cloud-Start: Tages- und Verlaufsdaten vom Server holen (data/ ist nicht im Repo).

Holt per HTTPS (sync/index.php, Header X-Sync-Token = $ANALYSE_SYNC_TOKEN):
  alle Nicht-Tagesdateien aus data/ (latest, index, history, month, Caches …),
  die letzten 14 Tagesdateien data/YYYY-MM-DD.json,
  state/actions_log.json und state/nightrule_log.json nach state/ (für Änderungsverlauf und Nachtregel-Prüfung).
Aufruf: python3 sync_down.py
"""
import json, os, re, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
URL = 'https://oneliqit.de/tools/amz/analyse/sync/index.php'


def get(q):
    rq = urllib.request.Request(f'{URL}?{q}', headers={'X-Sync-Token': os.environ['ANALYSE_SYNC_TOKEN']})
    for i in range(4):
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if i == 3:
                raise
        except Exception:
            if i == 3:
                raise


def main():
    if not os.getenv('ANALYSE_SYNC_TOKEN'):
        sys.exit('ANALYSE_SYNC_TOKEN fehlt.')
    for d in ('data', 'state', 'tmp'):
        os.makedirs(os.path.join(HERE, d), exist_ok=True)
    files = json.loads(get('list=data'))['files']
    days = sorted(n for n in files if re.match(r'^\d{4}-\d{2}-\d{2}\.json$', n))[-14:]
    names = [n for n in files if not re.match(r'^\d{4}-\d{2}-\d{2}\.json$', n)] + days
    for n in names:
        b = get('f=data/' + n)
        if b is not None:
            open(os.path.join(HERE, 'data', n), 'wb').write(b)
    got = len(names)
    for n in ('actions_log.json', 'nightrule_log.json', 'nightrule_state.json', 'hour_spend.json', 'usage_seen.json', 'ads_report.json'):
        b = get('f=state/' + n)
        if b is not None:
            open(os.path.join(HERE, 'state', n), 'wb').write(b); got += 1
    print(f'{got} Dateien geholt (Tagesdateien {days[0] if days else "-"} … {days[-1] if days else "-"})')


if __name__ == '__main__':
    main()
