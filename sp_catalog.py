"""BSR (Bestseller-Rang) und FBA-Lagerbestand je Artikel aus der Amazon Selling-Partner-API.

Ersetzt get_bsr_data und get_inventory_data von Scale Insights.
- BSR: Catalog Items API 2022-04-01 (includedData=salesRanks) für die Haupt-ASIN:
  Hauptkategorie (displayGroupRanks) und beste Unterkategorie (classificationRanks).
- Bestand: FBA Inventory API v1 (summaries, details=true) für alle SKUs der Artikel:
  verfügbar, eingehend (unterwegs/angekündigt), reserviert. Reichweite = verfügbar / Ø Einheiten pro Tag
  (aus tmp/sessions.json, letzte 14 Tage, alle Varianten), sofern vorhanden.

Schreibt tmp/catalog.json:
  {"fetched", "products": {key: {"bsr_main", "bsr_main_cat", "bsr_sub", "bsr_sub_cat",
      "stock": {"available", "inbound", "reserved", "per_asin": {ASIN: {...}}}, "days_of_cover"}}}
Aufruf: python3 sp_catalog.py   (Zugangsdaten wie sp_sessions.py)
"""
import datetime, json, os, time, urllib.parse

from sp_sessions import HERE, MARKETPLACE, cfg, req, token


def main():
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    tok = token(cfg())
    sess_p = os.path.join(HERE, 'tmp', 'sessions.json')
    sess = json.load(open(sess_p)) if os.path.exists(sess_p) else {}

    # Bestand aller FBA-SKUs (seitenweise)
    inv, nxt = [], None
    while True:
        q = {'granularityType': 'Marketplace', 'granularityId': MARKETPLACE, 'marketplaceIds': MARKETPLACE, 'details': 'true'}
        if nxt:
            q['nextToken'] = nxt
        r = req(tok, 'GET', '/fba/inventory/v1/summaries?' + urllib.parse.urlencode(q))
        inv += r.get('payload', {}).get('inventorySummaries', [])
        nxt = (r.get('pagination') or {}).get('nextToken')
        if not nxt:
            break
        time.sleep(0.6)

    out = {}
    for p in prods:
        asins = [p['asin']] + list(p.get('variant_asins') or [])
        try:
            r = req(tok, 'GET', f'/catalog/2022-04-01/items/{p["asin"]}?' + urllib.parse.urlencode(
                {'marketplaceIds': MARKETPLACE, 'includedData': 'salesRanks'}))
        except RuntimeError as e:  # App ohne Katalog-Rolle → BSR leer lassen
            print(f'  BSR {p["key"]}: nicht abrufbar ({str(e)[:80]})')
            r = {}
        ranks = (r.get('salesRanks') or [{}])[0]
        main = (ranks.get('displayGroupRanks') or [{}])[0]
        subs = sorted(ranks.get('classificationRanks') or [], key=lambda x: x.get('rank', 1e9))
        sub = subs[0] if subs else {}
        time.sleep(0.6)

        per = {}
        for it in inv:
            if it.get('asin') not in asins:
                continue
            d = it.get('inventoryDetails') or {}
            v = per.setdefault(it['asin'], {'available': 0, 'inbound': 0, 'reserved': 0})
            v['available'] += d.get('fulfillableQuantity', 0) or 0
            v['inbound'] += sum((d.get(k) or 0) for k in ('inboundWorkingQuantity', 'inboundShippedQuantity', 'inboundReceivingQuantity'))
            v['reserved'] += ((d.get('reservedQuantity') or {}).get('totalReservedQuantity') or 0)
        stock = {k: sum(v[k] for v in per.values()) for k in ('available', 'inbound', 'reserved')}
        stock['per_asin'] = per

        daily = ((sess.get('products') or {}).get(p['key']) or {}).get('daily') or []
        units = sum(x['units'] for x in daily)
        cover = round(stock['available'] / (units / len(daily))) if daily and units else None

        out[p['key']] = {'bsr_main': main.get('rank'), 'bsr_main_cat': main.get('title'),
                         'bsr_sub': sub.get('rank'), 'bsr_sub_cat': sub.get('title'),
                         'stock': stock, 'days_of_cover': cover}

    os.makedirs(os.path.join(HERE, 'tmp'), exist_ok=True)
    json.dump({'fetched': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), 'products': out},
              open(os.path.join(HERE, 'tmp', 'catalog.json'), 'w'), ensure_ascii=False, indent=1)
    for k, v in out.items():
        st = v['stock']
        per = ' '.join(a + ':' + str(x['available']) for a, x in st['per_asin'].items())
        print(f"  {k:10} BSR {v['bsr_main']} {v['bsr_main_cat']} | {v['bsr_sub']} {v['bsr_sub_cat']} | "
              f"Bestand {st['available']} (+{st['inbound']} unterwegs) {per} | Reichweite {v['days_of_cover']} T.")

if __name__ == '__main__':
    main()
