"""Tagesgebote statt gerade gesenkter Gebote.

Nachtregel und Raster (cron/nightrule.php) verändern Gebote nach Uhrzeit und merken sich das Tagesgebot in
state/nightrule_state.json (kommt per sync_down.py). Die Analyse soll immer mit dem Tagesgebot rechnen und es anzeigen.
fix(items) ersetzt in Listen von Amazon das Gebot, wenn es noch genau dem gesenkten Wert entspricht.
"""
import json, os

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'state', 'nightrule_state.json')
_c = None


def _load():
    global _c
    if _c is None:
        _c = {}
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
