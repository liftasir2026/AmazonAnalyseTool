#!/usr/bin/env python3
"""Vormonat als Vergleichsspalte in die Tagesdatei übernehmen.

Eingaben:
  tmp/month.json      vom täglichen Lauf (nur wenn der Vormonat fehlt oder wechselt):
                      {"month": "YYYY-MM", "from", "to", "fetched",
                       "sales": {key: {sales, units, ppc_cost, ppc_sales, sessions, sess_units}},   # Scale Insights, Eltern-ASIN (alle Varianten)
                       "fields": [...wie sellerboard.json...], "rows": {ASIN: [...]}}                # Sellerboard, ganzer Monat
  data/ads_month.json Amazon Ads (python3 ads_daily.py --month YYYY-MM)
  sessions = Summe der Sitzungen der Varianten, für die Amazon Sitzungen meldet; sess_units = Einheiten genau dieser Varianten
  (Conversion = sess_units / sessions).
Ausgabe: products[].month = {label, from, to, days, sales, units, ad_sales, ad_cost, ad_clicks, ad_units, sessions, sess_units}
         und products[].profit['m'] (gleiches Format wie die übrigen Gewinn-Zeiträume) in data/latest.json + Tagesdatei.
Der letzte Stand wird in data/month.json gemerkt, damit spätere Tage ihn ohne neuen Abruf übernehmen.
"""
import json, os, shutil, sys
from sellerboard_merge import metrics, summed

HERE = os.path.dirname(os.path.abspath(__file__))
MON = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni', 'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember']


def main():
    src, keep = os.path.join(HERE, 'tmp', 'month.json'), os.path.join(HERE, 'data', 'month.json')
    if os.path.exists(src):
        m = json.load(open(src))
        ads = json.load(open(os.path.join(HERE, 'data', 'ads_month.json')))
        if ads['start'] != m['from'] or ads['end'] != m['to']:
            sys.exit(f"ads_month.json ({ads['start']}–{ads['end']}) passt nicht zu {m['from']}–{m['to']}")
        m['ads'] = ads['asins']
        json.dump(m, open(keep, 'w'), ensure_ascii=False)
    elif os.path.exists(keep):
        m = json.load(open(keep))
    else:
        sys.exit('kein Vormonat vorhanden')
    conf = {p['key']: p for p in json.load(open(os.path.join(HERE, 'config.json')))['products']}
    target = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target))
    y, mo = map(int, m['month'].split('-'))
    days = int(m['to'][8:10])
    for p in data['products']:
        c, s = conf.get(p['key']), m['sales'].get(p['key'])
        if not c or not s:
            continue
        allv = [c['asin']] + c.get('variant_asins', [])
        ad = lambda k: sum(sum(v.get(k, 0) for v in m['ads'].get(a, {}).values()) for a in allv)
        p['month'] = {'label': f'{MON[mo - 1]} {y}', 'from': m['from'], 'to': m['to'], 'days': days,
                      'sales': s['sales'], 'units': s['units'], 'sessions': s.get('sessions'), 'sess_units': s.get('sess_units'),
                      'ad_sales': round(ad('sales'), 2), 'ad_cost': round(ad('cost'), 2), 'ad_clicks': ad('clicks'), 'ad_units': ad('units')}
        labels = c.get('variant_labels') or []
        variants = [(c['asin'], '1er')] + [(a, labels[i] if i < len(labels) else a) for i, a in enumerate(c.get('variant_asins') or [])]
        q = metrics(summed(m['rows'], allv, m['fields']))
        q['from'], q['to'] = m['from'], m['to']
        q['variants'] = [dict(metrics(summed(m['rows'], [a], m['fields'])), asin=a, label=l) for a, l in variants]
        p.setdefault('profit', {})['m'] = q
    json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
    for p in data['products']:
        if p.get('month'):
            x, q = p['month'], p['profit']['m']
            print(f"{p['key']}: {x['label']} Umsatz {x['sales']} € · {x['units']} St. · Werbung {x['ad_sales']} € / Kosten {x['ad_cost']} € · Gewinn {q['net']} € ({q['margin']} %)")
    print('ok')


if __name__ == '__main__':
    main()
