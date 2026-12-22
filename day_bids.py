"""Tagesgebote statt gerade gesenkter Gebote.

Nachtregel und Raster (cron/nightrule.php) verändern Gebote nach Uhrzeit und merken sich das Tagesgebot in
state/nightrule_state.json (kommt per sync_down.py). Die Analyse soll immer mit dem Tagesgebot rechnen und es anzeigen.
fix(items) ersetzt in Listen von Amazon das Gebot, wenn es noch genau dem gesenkten Wert entspricht.
"""
import json, os

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state', 'nightrule_state.json')
_c = None


def server_state(name):
    """state/<name> frisch vom Server (Cloud: HTTPS, Mac: FTP); None, wenn nicht abrufbar."""
    try:
        if os.getenv('ANALYSE_SYNC_TOKEN'):
            import sync_down
            b = sync_down.get('f=state/' + name)
        else:
            import ftplib, io, deploy
            buf = io.BytesIO()
            with ftplib.FTP(deploy.FTP_HOST, timeout=30) as f:
                f.login(deploy.FTP_USER, deploy.FTP_PASS); f.set_pasv(True)
                f.retrbinary('RETR ' + deploy.REMOTE_DIR + '/state/' + name, buf.write)
            b = buf.getvalue()
        d = json.loads(b); open(os.path.join(os.path.dirname(STATE), name), 'wb').write(b)
        return d
    except Exception as e:
        print(f'WARNUNG: state/{name} nicht abrufbar ({type(e).__name__})')
        return None


def _refresh():
    """Während eines Laufs kann ein neues Zeitfenster begonnen haben, deshalb den Stand jedes Mal holen."""
    if server_state('nightrule_state.json') is None:
        print('WARNUNG day_bids: angezeigte Gebote können gesenkt sein')


def _load():
    global _c
    if _c is None:
        _c = {}
        _refresh()
        try:
            for r in json.load(open(STATE)).values():
                if r.get('phase') == 'night' and r.get('live'):
                    _c.update({k: v for k, v in (r.get('items') or {}).items() if isinstance(v.get('night'), (int, float))})
        except (OSError, ValueError, AttributeError):
            pass
    return _c


def fix(items, sb=False):
    m = _load()
    for x in items if m else []:
        for idf, pre, f in (('keywordId', 'sb:' if sb else 'kw:', 'bid'), ('targetId', 'tg:', 'bid'), ('adGroupId', 'ag:', 'defaultBid')):
            v = m.get(pre + str(x.get(idf))) if x.get(f) is not None else None
            if v and abs(float(x[f]) - v['night']) < .005:
                x[f] = float(v['day'])
    return items
