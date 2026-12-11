"""Trägt die Werbewerte aus data/ads_daily.json in eine Tagesdatei ein (Standard: data/latest.json + gleichnamige Tagesdatei).

Pro Produkt und Tag in daily[]:
  ad_clicks, ad_units, ad_orders, ad_sales, ad_cost      → nur Haupt-ASIN (für Conversion-Vergleich mit den Sitzungen der Haupt-SKU)
  ad_sales_all, ad_cost_all, ad_clicks_all, ad_units_all, ad_orders_all → alle Varianten (asin + variant_asins aus config.json), passend zu sales/ppc_*
Aufruf: python3 merge_ads.py [data/<datum>.json]
"""
import json, os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
cfg = json.load(open(os.path.join(HERE, 'config.json')))
ads = json.load(open(os.path.join(HERE, 'data', 'ads_daily.json')))['asins']
target = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, 'data', 'latest.json')
data = json.load(open(target))
prods = {p['key']: p for p in cfg['products']}

for p in data['products']:
    c = prods.get(p['key'])
    if not c or not p.get('daily'):
        continue
    main = c['asin']; allv = [main] + c.get('variant_asins', [])
    for d in p['daily']:
        m = ads.get(main, {}).get(d['date'])
        d['ad_clicks'] = m['clicks'] if m else 0
        d['ad_units'] = m['units'] if m else 0
        d['ad_orders'] = m['orders'] if m else 0
        d['ad_sales'] = m['sales'] if m else 0.0
        d['ad_cost'] = m['cost'] if m else 0.0
        d['ad_sales_all'] = round(sum(ads.get(a, {}).get(d['date'], {}).get('sales', 0) for a in allv), 2)
        d['ad_cost_all'] = round(sum(ads.get(a, {}).get(d['date'], {}).get('cost', 0) for a in allv), 2)
        for k in ('clicks', 'units', 'orders'):
            d[f'ad_{k}_all'] = sum(ads.get(a, {}).get(d['date'], {}).get(k, 0) for a in allv)
    p.setdefault('notes', [])
    note = 'Werbewerte: Sponsored-Products-Bericht der Amazon Ads API (Klicks, Bestellungen nach 7-Tage-Zuordnung); organisch = gesamt minus Werbung.'
    if note not in p['notes']:
        p['notes'].append(note)

json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
# latest.json und die gleichnamige Tagesdatei synchron halten
if os.path.basename(target) == 'latest.json':
    day = os.path.join(HERE, 'data', data.get('file_date', '') + '.json') if data.get('file_date') else None
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
print('ok', target)
