"""Basisdaten je Artikel ohne Scale Insights zusammenführen → tmp/base.json.

Quellen (vorher ausführen):
  tmp/sessions.json   (sp_sessions.py: Sitzungen Haupt-SKU, Einheiten/Umsatz aller Varianten je Tag)
  data/ads_daily.json (ads_daily.py: Sponsored-Products-Kosten/-Umsatz je ASIN und Tag)
  tmp/catalog.json    (sp_catalog.py: Lagerbestand, Reichweite)
  data/sb_daily.json  (sb_daily.py: Sponsored Brands/Video je Artikel und Tag)
  tmp/sellerboard.json (Sellerboard-Connector; optional "bsr": {ASIN: Rang} als BSR-Quelle)

Ergebnis je Produkt-key:
  daily[14] = {date, sessions, units, cvr, sales, ppc_cost, ppc_sales}   (ppc_* = Sponsored Products aller Varianten
              + Sponsored Brands/Video der Kampagnen des Artikels aus data/sb_daily.json)
  kpis = {units_7d, units_prev_7d, sales_7d, ppc_cost_7d, acos_7d, tacos_7d, cvr_14d, cvr_prev,
          bsr_main, bsr_main_cat, bsr_sub, bsr_sub_cat}
  stock = {available, inbound, reserved, per_asin}, days_of_cover
  ppc_source = "ads_sp+sb" oder "ads_sp" (wenn sb_daily.json fehlt)
Aufruf: python3 build_base.py
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))


def load(*p):
    f = os.path.join(HERE, *p)
    return json.load(open(f)) if os.path.exists(f) else {}


def main():
    conf = load('config.json')
    prods = conf['products'] if isinstance(conf, dict) else conf
    sess, ads, cat, sb = load('tmp', 'sessions.json'), load('data', 'ads_daily.json'), load('tmp', 'catalog.json'), load('tmp', 'sellerboard.json')
    sbd = (load('data', 'sb_daily.json').get('products') or {})
    sb_fields = sb.get('fields') or []
    out = {}
    for p in prods:
        key = p['key']
        asins = [p['asin']] + list(p.get('variant_asins') or [])
        sp = (sess.get('products') or {}).get(key) or {}
        daily = []
        for d in sp.get('daily') or []:
            cost = sum(((ads.get('asins') or {}).get(a, {}).get(d['date']) or {}).get('cost', 0) for a in asins)
            psales = sum(((ads.get('asins') or {}).get(a, {}).get(d['date']) or {}).get('sales', 0) for a in asins)
            sbx = (sbd.get(key) or {}).get(d['date']) or {}
            cost += sbx.get('cost', 0); psales += sbx.get('sales', 0)  # Sponsored Brands/Video dazu (wie bisher Scale Insights)
            daily.append({'date': d['date'], 'sessions': d['sessions'], 'units': d['units'], 'cvr': d['cvr'],
                          'sales': d['sales'], 'ppc_cost': round(cost, 2), 'ppc_sales': round(psales, 2)})
        last7 = daily[-7:]
        units_7d = sum(x['units'] for x in last7)
        sales_7d = round(sum(x['sales'] for x in last7), 2)
        ppc_cost_7d = round(sum(x['ppc_cost'] for x in last7), 2)
        ppc_sales_7d = round(sum(x['ppc_sales'] for x in last7), 2)
        src = 'ads_sp+sb' if sbd else 'ads_sp'
        c = (cat.get('products') or {}).get(key) or {}
        bsr_sb = (sb.get('bsr') or {}).get(p['asin'])
        kpis = {'units_7d': units_7d, 'units_prev_7d': sum(x['units'] for x in daily[-14:-7]), 'sales_7d': sales_7d,
                'ppc_cost_7d': ppc_cost_7d,
                'acos_7d': round(ppc_cost_7d / ppc_sales_7d * 100, 1) if ppc_sales_7d else None,
                'tacos_7d': round(ppc_cost_7d / sales_7d * 100, 1) if sales_7d else None,
                'cvr_14d': sp.get('cvr_14d'), 'cvr_prev': sp.get('cvr_prev'),
                'bsr_main': c.get('bsr_main') or bsr_sb, 'bsr_main_cat': c.get('bsr_main_cat'),
                'bsr_sub': c.get('bsr_sub'), 'bsr_sub_cat': c.get('bsr_sub_cat')}
        cover = c.get('days_of_cover')
        if cover is None and c.get('stock') and daily:  # catalog.json lief vor sessions.json → Reichweite hier rechnen
            u14 = sum(x['units'] for x in daily[-14:]) / max(1, len(daily[-14:]))
            avail = (c['stock'] or {}).get('available')
            cover = round(avail / u14) if u14 and avail is not None else None
        out[key] = {'daily': daily, 'kpis': kpis, 'stock': c.get('stock'), 'days_of_cover': cover,
                    'ppc_source': src}
    json.dump({'products': out}, open(os.path.join(HERE, 'tmp', 'base.json'), 'w'), ensure_ascii=False, indent=1)
    for k, v in out.items():
        print(f"  {k:10} {json.dumps(v['kpis'], ensure_ascii=False)} | Reichweite {v['days_of_cover']} T. | Werbung: {v['ppc_source']}")


if __name__ == '__main__':
    main()
