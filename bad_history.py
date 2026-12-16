"""Merkt sich, welche Keywords/Targets schon einmal „zu teuer“ liefen (Liste „Zu teuer“, 14 Tage).

Quelle: die Tagesdateien data/YYYY-MM-DD.json (products[].targets_by_period['14']['bad']). Ergebnis:
  data/bad_history.json  {artikel: {entity_id: {name, kw_text, match, target_asin, campaign, days: {datum: kennzahlen}}}}
und in data/latest.json + Tagesdatei von heute je Artikel "bad_history" (gleiche Struktur, nur dieser Artikel).
Die Historie wird fortgeschrieben (der Cloud-Lauf hat nur die letzten ~15 Tagesdateien), nie gekürzt.
Aufruf (Tageslauf, nach targets_enrich.py): python3 bad_history.py
"""
import glob
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
OUT = os.path.join(DATA, 'bad_history.json')
KEEP = ('impr', 'clicks', 'spend', 'orders', 'sales', 'acos', 'cvr', 'cpc')


def main():
    try:
        hist = json.load(open(OUT))
    except Exception:
        hist = {}
    files = sorted(f for f in glob.glob(os.path.join(DATA, '20??-??-??.json')) if re.search(r'\d{4}-\d{2}-\d{2}\.json$', f))
    for f in files:
        day = os.path.basename(f)[:10]
        try:
            d = json.load(open(f))
        except Exception:
            continue
        for p in d.get('products') or []:
            tbp = p.get('targets_by_period') or {}
            bad = (tbp.get('14') or {}).get('bad') if tbp else p.get('targets_bad')
            for t in bad or []:
                eid = str(t.get('entity_id') or '')
                if not eid:
                    continue
                h = hist.setdefault(p['key'], {}).setdefault(eid, {'days': {}})
                for k in ('name', 'kw_text', 'match', 'target_asin', 'campaign', 'campaign_id', 'variant'):
                    if t.get(k):
                        h[k] = t[k]
                h['days'][day] = {k: t.get(k) for k in KEEP}
    json.dump(hist, open(OUT, 'w'), ensure_ascii=False, separators=(',', ':'))
    lp = os.path.join(DATA, 'latest.json')
    latest = json.load(open(lp))
    targets = [lp]
    idx = json.load(open(os.path.join(DATA, 'index.json')))
    if idx:
        targets.append(os.path.join(DATA, idx[-1] + '.json'))
    for f in dict.fromkeys(targets):
        if not os.path.exists(f):
            continue
        d = json.load(open(f))
        for p in d.get('products') or []:
            p['bad_history'] = hist.get(p['key'], {})
        json.dump(d, open(f, 'w'), ensure_ascii=False, separators=(',', ':'))
    print('Schlecht-Historie:', {k: len(v) for k, v in hist.items()}, 'Einträge')


if __name__ == '__main__':
    main()
