#!/usr/bin/env python3
"""Kennzahlen-Historie für Vorwochen-Vergleich und Zeitstrahl der Kacheln.

Fügt die Tageszeilen (daily) aller Tagesdateien je Produkt zusammen (spätere Datei gewinnt,
weil Amazon Werbekäufe nachträglich zuordnet) und merkt sich je Datei den BSR-Schnappschuss,
wie viele der Top-10-Keywords organisch in den Top 5 stehen (beste Variante) und den operativen
7-Tage-Gewinn (Sellerboard, Schlüssel = Enddatum des Fensters).
Ältere Dateien kennen nur die Werbedaten der Haupt-ASIN (ohne *_all); dann wird der Wert
der Haupt-ASIN übernommen und der Tag mit main_only markiert.
Für den Test-Tab zusätzlich: Einheiten/Umsatz je Variante und Tag (aus data/sp_sessions_cache.json; der Cache
hält nur 14 Tage, darum bleiben ältere Tage aus der bisherigen history.json erhalten) und der organische Rang
der Haupt-ASIN je Keyword und Tag (aus den Rangspalten der Tagesdateien, spätere Datei gewinnt).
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
    try:
        old = json.load(open(os.path.join(DATA, 'history.json')))['products']
    except Exception:
        old = {}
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
            dates = (p.get('ranks') or {}).get('dates') or []
            rk = h.setdefault('ranks', {})
            vrk = h.setdefault('vranks', {})
            for row in rows:
                for dt, v in zip(dates, row.get('organic') or []):
                    if v is not None:
                        rk.setdefault(row['keyword'], {})[dt] = v
                for lab, vv in (row.get('variants') or {}).items():
                    for dt, v in zip(dates, vv.get('organic') or []):
                        if v is not None:
                            vrk.setdefault(lab, {}).setdefault(row['keyword'], {})[dt] = v
            if rows:
                h.setdefault('top5', {})[day] = {'n': sum(1 for r in rows if top_pos(r) is not None and top_pos(r) <= 5), 'total': len(rows)}
                h.setdefault('top10', {})[day] = {'n': sum(1 for r in rows if top_pos(r) is not None and top_pos(r) <= 10), 'total': len(rows)}
            for pk in ('7', 'pw'):  # rollierende 7 Tage und volle Vorwoche Mo–So (Schlüssel = Enddatum)
                pf = (p.get('profit') or {}).get(pk) or {}
                if pf.get('to') and pf.get('net') is not None:
                    h['profit7'][pf['to']] = {'net': pf['net'], 'margin': pf.get('margin'), 'from': pf.get('from'), 'sales': pf.get('sales')}
    # nachgerechnete Wochengewinne (z. B. nach Trennung von Varianten) überschreiben die alten Tagesdatei-Werte
    try:
        fx = json.load(open(os.path.join(DATA, 'profit_weeks_fix.json')))
        for key, weeks in fx.items():
            if key in out and isinstance(weeks, dict):
                out[key]['profit7'].update(weeks)
    except FileNotFoundError:
        pass
    # Varianten je Tag: alte Werte behalten, Cache (Amazon Sales & Traffic) überschreibt
    try:
        cfg = json.load(open(os.path.join(HERE, 'config.json')))
        cache = json.load(open(os.path.join(DATA, 'sp_sessions_cache.json'))).get('days', {})
    except Exception:
        cfg, cache = {'products': []}, {}
    for c in cfg.get('products', []):
        h = out.setdefault(c['key'], {'daily': {}, 'bsr': {}, 'profit7': {}, 'top5': {}})
        lab = {c['asin']: '1er'}
        for f in c.get('family') or []:  # gelöste Varianten (eigenes Produkt) zählen für die Familie weiter mit
            lab[f['asin']] = f['label']
        for i, a in enumerate(c.get('variant_asins') or []):
            lab[a] = (c.get('variant_labels') or [])[i] if i < len(c.get('variant_labels') or []) else a
        var = dict((old.get(c['key']) or {}).get('variants') or {})
        for day, rows in cache.items():
            dv = {}
            for v in rows.values():
                l = lab.get(v.get('asin'))
                if not l:
                    continue
                x = dv.setdefault(l, {'units': 0, 'sales': 0.0, 'sessions': 0})
                x['units'] += v.get('units') or 0
                x['sales'] = round(x['sales'] + (v.get('sales') or 0), 2)
                x['sessions'] += v.get('sessions') or 0
            if dv:
                var[day] = dv
        h['variants'] = {k: var[k] for k in sorted(var)[-180:]}
        for lab, kws in ((old.get(c['key']) or {}).get('vranks') or {}).items():
            for kw, dd in kws.items():
                cur = h.setdefault('vranks', {}).setdefault(lab, {}).setdefault(kw, {})
                for dt, v in dd.items():
                    cur.setdefault(dt, v)
        # Ränge: ältere Tage aus der bisherigen Historie behalten
        for kw, dd in ((old.get(c['key']) or {}).get('ranks') or {}).items():
            cur = h.setdefault('ranks', {}).setdefault(kw, {})
            for dt, v in dd.items():
                cur.setdefault(dt, v)
    # Rang einer gelösten Variante = Rang der Haupt-ASIN ihres eigenen Produkts → als Variantenrang der Familie
    for c in cfg.get('products', []):
        for f in c.get('family') or []:
            src = (out.get(f['key']) or {}).get('ranks') or {}
            dst = out.setdefault(c['key'], {'daily': {}, 'bsr': {}, 'profit7': {}, 'top5': {}}).setdefault('vranks', {}).setdefault(f['label'], {})
            for kw, dd in src.items():
                dst.setdefault(kw, {}).update(dd)
    for h in out.values():
        h['daily'] = [h['daily'][k] for k in sorted(h['daily'])]
    json.dump({'products': out}, open(os.path.join(DATA, 'history.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
    print({k: (len(v['daily']), v['daily'][0]['date'] if v['daily'] else None) for k, v in out.items()})


if __name__ == '__main__':
    main()
