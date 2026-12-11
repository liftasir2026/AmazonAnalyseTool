#!/usr/bin/env python3
"""Organisches Ranking und Anzeigenposition je Variante in die Ranking-Tabelle übernehmen.

Eingabe tmp/var_ranks.json (täglicher Lauf, Live-Suche auf amazon.de, Seite 1+2):
  {"date": "YYYY-MM-DD", "products": {key: {keyword: {"org": {label: Position}, "ad": {label: Index}}}}}
  org = Position unter den nicht-gesponserten Treffern, ad = Index unter allen Treffern (wie ad_today).
Ausgabe je ranks.rows[]: variants = {label: {"organic": [..], "ad": [..]}} passend zu ranks.dates
  (alle Varianten inkl. 1er; frühere Tage aus der Tagesdatei des Vortags, sonst null).
  Für den 1er bleibt organic/ad_today der Hauptzeile maßgeblich; variants['1er'].ad ergänzt die Anzeigen-Historie.
"""
import json, os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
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
