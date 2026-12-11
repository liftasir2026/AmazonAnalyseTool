#!/usr/bin/env python3
"""Organisches Ranking und Anzeigenposition je Variante in die Ranking-Tabelle übernehmen.

Eingabe tmp/var_ranks.json (täglicher Lauf, Live-Suche auf amazon.de, Seite 1+2):
  {"date": "YYYY-MM-DD", "products": {key: {keyword: {"org": {label: Position}, "ad": {label: Index}}}}}
  org = Position unter den nicht-gesponserten Treffern, ad = Index unter allen Treffern (wie ad_today).
Ausgabe je ranks.rows[]: variants = {label: {"organic": [..], "ad": [..]}} passend zu ranks.dates
  (alle Varianten inkl. 1er; frühere Tage aus der Tagesdatei des Vortags, sonst null).
  Für den 1er bleibt organic/ad_today der Hauptzeile maßgeblich; variants['1er'].ad ergänzt die Anzeigen-Historie.
Zusätzlich row['ads'] = Anzeigenposition des 1ers je Tag (für die Anzeige neben dem organischen Rang).
Nur den Anzeigen-Verlauf nachtragen: python3 var_ranks_merge.py --ads-only
"""
import json, os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def add_ad_history(data):
    """row['ads'] = Anzeigenposition des 1ers je Datum in ranks.dates (aus ad_today der jeweiligen Tagesdatei;
    heute = ad_today der Hauptzeile, sonst variants['1er'].ad). Fehlt eine Messung → null."""
    cache = {}

    def day_rows(d):
        if d not in cache:
            f = os.path.join(HERE, 'data', d + '.json')
            cache[d] = {}
            if os.path.exists(f):
                for p in json.load(open(f)).get('products', []):
                    rr = p.get('ranks') or {}
                    if (rr.get('dates') or [None])[-1] == d:
                        cache[d][p['key']] = {x['keyword']: x.get('ad_today') for x in rr.get('rows', [])}
        return cache[d]
    for p in data['products']:
        r = p.get('ranks') or {}
        dates = r.get('dates') or []
        for row in r.get('rows') or []:
            v1 = ((row.get('variants') or {}).get('1er') or {}).get('ad') or [None] * len(dates)
            ads = []
            for i, d in enumerate(dates):
                v = row.get('ad_today') if i == len(dates) - 1 else day_rows(d).get(p['key'], {}).get(row['keyword'])
                ads.append(v if v is not None else (v1[i] if i < len(v1) else None))
            row['ads'] = ads


def main():
    if '--ads-only' in sys.argv:  # nur Anzeigen-Verlauf ergänzen (ohne tmp/var_ranks.json)
        target = os.path.join(HERE, 'data', 'latest.json')
        data = json.load(open(target)); add_ad_history(data)
        json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
        idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
        if idx:
            shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
        print('ok: Anzeigen-Verlauf ergänzt'); return
    vr = json.load(open(os.path.join(HERE, 'tmp', 'var_ranks.json')))
    conf = {p['key']: p for p in json.load(open(os.path.join(HERE, 'config.json')))['products']}
    target = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target))
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    prev = {}
    for d in reversed(idx[:-1] if idx and idx[-1] == vr['date'] else idx):  # letzte Tagesdatei vor heute
        f = os.path.join(HERE, 'data', d + '.json')
        if os.path.exists(f):
            prev = {p['key']: p for p in json.load(open(f))['products']}
            break
    for p in data['products']:
        c, live = conf.get(p['key']), vr['products'].get(p['key'])
        r = p.get('ranks')
        if not c or not live or not r:
            continue
        dates = r['dates']
        labels = ['1er'] + list(c.get('variant_labels') or [])
        pr = (prev.get(p['key']) or {}).get('ranks') or {}
        prow = {x['keyword']: x for x in pr.get('rows', [])}
        for row in r['rows']:
            old = (prow.get(row['keyword']) or {}).get('variants') or {}
            odates = pr.get('dates') or []
            lv = live.get(row['keyword'], {})
            vs = {}
            for l in labels:
                o = old.get(l) or {}
                hist = lambda k: {d: v for d, v in zip(odates, o.get(k) or [])}
                ho, ha = hist('organic'), hist('ad')
                org = [ho.get(d) for d in dates]; ad = [ha.get(d) for d in dates]
                if dates[-1] == vr['date']:
                    org[-1] = (lv.get('org') or {}).get(l); ad[-1] = (lv.get('ad') or {}).get(l)
                vs[l] = {'organic': org, 'ad': ad}
            row['variants'] = vs
    add_ad_history(data)
    json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
    for p in data['products']:
        rows = (p.get('ranks') or {}).get('rows') or []
        seen = {l: sum(1 for x in rows if (x.get('variants') or {}).get(l, {}).get('organic', [None])[-1] is not None) for l in (rows[0].get('variants') or {}) } if rows else {}
        ads = {l: sum(1 for x in rows if (x.get('variants') or {}).get(l, {}).get('ad', [None])[-1] is not None) for l in seen}
        print(p['key'], 'organisch gefunden je Variante:', seen, '· Anzeige:', ads)
    print('ok')


if __name__ == '__main__':
    main()
