#!/usr/bin/env python3
"""Kennzahlen-Historie für Vorwochen-Vergleich und Zeitstrahl der Kacheln.

Fügt die Tageszeilen (daily) aller Tagesdateien je Produkt zusammen (spätere Datei gewinnt,
weil Amazon Werbekäufe nachträglich zuordnet) und merkt sich je Datei den BSR-Schnappschuss,
wie viele der Top-10-Keywords organisch in den Top 5 stehen (beste Variante) und den operativen
7-Tage-Gewinn (Sellerboard, Schlüssel = Enddatum des Fensters).
Ältere Dateien kennen nur die Werbedaten der Haupt-ASIN (ohne *_all); dann wird der Wert
der Haupt-ASIN übernommen und der Tag mit main_only markiert.
Ergebnis: data/history.json. Läuft im Tageslauf nach rank_watch.py, vor dem Upload.
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, 'data')
ALL = ['ad_sales', 'ad_cost', 'ad_clicks', 'ad_units', 'ad_orders']


def top_pos(row):
    """Beste organische Position heute über 1er und alle Varianten."""
    vals = [(row.get('organic') or [None])[-1]] + [(v.get('organic') or [None])[-1] for v in (row.get('variants') or {}).values()]
    vals = [v for v in vals if v is not None]
    return min(vals) if vals else None


def main():
    idx = json.load(open(os.path.join(DATA, 'index.json')))
    out = {}
    for day in idx:
        f = os.path.join(DATA, day + '.json')
        if not os.path.exists(f):
            continue
        d = json.load(open(f))
        for p in d.get('products', []):
            h = out.setdefault(p['key'], {'daily': {}, 'bsr': {}, 'profit7': {}, 'top5': {}})
            for row in p.get('daily') or []:
                r = dict(row)
                if not any(r.get(k + '_all') is not None for k in ALL):
                    for k in ALL:
                        r[k + '_all'] = r.get(k) if r.get(k) is not None else (r.get('ppc_sales') if k == 'ad_sales' else r.get('ppc_cost') if k == 'ad_cost' else None)
                    r['main_only'] = True
                h['daily'][r['date']] = r
            k = p.get('kpis') or {}
            if k.get('bsr_main') is not None:
                h['bsr'][day] = k['bsr_main']
            rows = ((p.get('ranks') or {}).get('rows') or [])
            if rows:
                h.setdefault('top5', {})[day] = {'n': sum(1 for r in rows if top_pos(r) is not None and top_pos(r) <= 5), 'total': len(rows)}
            for pk in ('7', 'pw'):  # rollierende 7 Tage und volle Vorwoche Mo–So (Schlüssel = Enddatum)
                pf = (p.get('profit') or {}).get(pk) or {}
                if pf.get('to') and pf.get('net') is not None:
                    h['profit7'][pf['to']] = {'net': pf['net'], 'margin': pf.get('margin'), 'from': pf.get('from'), 'sales': pf.get('sales')}
    for h in out.values():
        h['daily'] = [h['daily'][k] for k in sorted(h['daily'])]
    json.dump({'products': out}, open(os.path.join(DATA, 'history.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
    print({k: (len(v['daily']), v['daily'][0]['date'] if v['daily'] else None) for k, v in out.items()})


if __name__ == '__main__':
    main()
