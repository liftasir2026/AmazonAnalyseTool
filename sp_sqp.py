"""Search Query Performance (Brand Analytics) über die Selling-Partner-API – ALLE Varianten je Artikel.

Ersatz für Scale Insights get_search_query_data. Amazon liefert SQP nur wochenweise (So–Sa) und mit
einigen Tagen Verzögerung. Je Woche ein Bericht für alle ASINs aus config.json (Haupt-ASIN + variant_asins).
Fertige Wochen ändern sich nicht mehr → Zwischenspeicher data/sqp_cache.json, täglich wird nur eine
fehlende Woche nachgeholt.

Ausgabe tmp/sqp.json:
  {"period": "YYYY-MM-DD–YYYY-MM-DD", "weeks": [...],
   "products": {key: {query: {searches, clicks, purchases, cvr, our_clicks, our_purchases, our_cvr,
                              click_share, purchase_share, by_variant: {label: {clicks, purchases}}}}}}
  searches/clicks/purchases = Markt (alle Anbieter), our_* = Summe aller Varianten des Artikels.
Aufruf: python3 sp_sqp.py [wochen=4]
"""
import datetime, gzip, json, os, sys, time, urllib.request

from sp_sessions import HERE, MARKETPLACE, cfg, req, token

CACHE = os.path.join(HERE, 'data', 'sqp_cache.json')
RT = 'GET_BRAND_ANALYTICS_SEARCH_QUERY_PERFORMANCE_REPORT'


def weeks_back(n):
    today = datetime.date.today()
    last_sat = today - datetime.timedelta(days=(today.weekday() + 2) % 7 or 7)
    return [(last_sat - datetime.timedelta(days=7 * i + 6), last_sat - datetime.timedelta(days=7 * i)) for i in range(n)][::-1]


def fetch_week(tok, start, end, asins):
    body = {'reportType': RT, 'marketplaceIds': [MARKETPLACE],
            'dataStartTime': f'{start}T00:00:00Z', 'dataEndTime': f'{end}T23:59:59Z',
            'reportOptions': {'asin': ' '.join(asins), 'reportPeriod': 'WEEK'}}
    rid = req(tok, 'POST', '/reports/2021-06-30/reports', body)['reportId']
    t0 = time.time()
    while time.time() - t0 < 2400:
        st = req(tok, 'GET', f'/reports/2021-06-30/reports/{rid}')
        if st['processingStatus'] == 'DONE':
            meta = req(tok, 'GET', f"/reports/2021-06-30/documents/{st['reportDocumentId']}")
            with urllib.request.urlopen(meta['url'], timeout=120) as r:
                raw = r.read()
            if meta.get('compressionAlgorithm') == 'GZIP':
                raw = gzip.decompress(raw)
            return json.loads(raw)
        if st['processingStatus'] in ('CANCELLED', 'FATAL'):
            # CANCELLED = Amazon hat (noch) keine Daten für diese Woche
            return None if st['processingStatus'] == 'CANCELLED' else {'_fatal': True}
        time.sleep(30)
    raise RuntimeError(f'SQP-Bericht {start} nicht rechtzeitig fertig')


def slim(rep):
    """Nur die nötigen Zahlen je ASIN und Suchbegriff: [Suchvolumen, Markt-Klicks, Markt-Käufe, ASIN-Klicks, ASIN-Käufe,
    Markt-Impressionen, ASIN-Impressionen, Markt-Warenkörbe, ASIN-Warenkörbe] (die letzten vier seit 28.12.2026)."""
    out = {}
    for e in rep.get('dataByAsin', []):
        q = (e.get('searchQueryData') or {}).get('searchQuery', '').strip().lower()
        if not q:
            continue
        cd, pd = e.get('clickData') or {}, e.get('purchaseData') or {}
        im, ca = e.get('impressionData') or {}, e.get('cartAddData') or {}
        out.setdefault(e.get('asin'), {})[q] = [(e.get('searchQueryData') or {}).get('searchQueryVolume') or 0,
                                               cd.get('totalClickCount') or 0, pd.get('totalPurchaseCount') or 0,
                                               cd.get('asinClickCount') or 0, pd.get('asinPurchaseCount') or 0,
                                               im.get('totalQueryImpressionCount') or 0, im.get('asinImpressionCount') or 0,
                                               ca.get('totalCartAddCount') or 0, ca.get('asinCartAddCount') or 0]
    return out


def dashboard(cache, prods):
    """data/sqp.json für den Untertab „SQP“: je Artikel, Größe und Woche die Zahlen je Suchbegriff.
    m = Markt [Suchvolumen, Impressionen, Klicks, Warenkörbe, Käufe], v = je Größe [Impressionen, Klicks, Warenkörbe, Käufe]."""
    full = cache['weeks']   # ältere Wochen haben nur 5 Werte: Impressionen und Warenkörbe bleiben dann leer (null)
    out = {'updated': datetime.datetime.now().strftime('%d.%m.%Y %H:%M'), 'weeks': [[k, full[k]['end']] for k in sorted(full)], 'products': {}}
    for p in prods:
        labels = list(zip([p['asin']] + list(p.get('variant_asins') or []), [p.get('label') or ('2er' if p['key'] == 'kamin2er' else '1er')] + list(p.get('variant_labels') or [])))
        wk = {}
        for k in sorted(full):
            rows = {}
            for a, lab in labels:
                for q, r9 in (full[k]['asins'].get(a) or {}).items():
                    vol, mc, mp, ac, ap, mi, ai, mb, ab = (list(r9) + [None] * 4)[:9]
                    r = rows.setdefault(q, {'m': [0] * 5, 'v': {}})
                    r['m'] = [None if y is None else max(x or 0, y) for x, y in zip(r['m'], (vol, mi, mc, mb, mp))]   # Markt ist für alle Größen gleich
                    r['v'][lab] = [ai, ac, ab, ap]
            wk[k] = rows
        out['products'][p['key']] = {'labels': [l for _, l in labels], 'keywords': [x.lower() for x in p.get('keywords') or []], 'weeks': wk}
    json.dump(out, open(os.path.join(HERE, 'data', 'sqp.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
    print(f"data/sqp.json: {len(full)} Wochen")


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    asins = [a for p in prods for a in [p['asin']] + list(p.get('variant_asins') or []) if a]
    cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {'weeks': {}}
    weeks = weeks_back(n)
    tok = token(cfg())
    for s, e in weeks:
        k = s.isoformat()
        if k in cache['weeks']:
            continue
        print(f'SQP-Woche {s}–{e} anfordern …', flush=True)
        rep = fetch_week(tok, s.isoformat(), e.isoformat(), asins)
        if rep is None:
            print('  noch keine Daten bei Amazon (später erneut)')
            continue
        if rep.get('_fatal'):
            print('  Bericht fehlgeschlagen (FATAL)')
            continue
        cache['weeks'][k] = {'end': e.isoformat(), 'asins': slim(rep)}
        json.dump(cache, open(CACHE, 'w'))
        print(f"  {sum(len(v) for v in cache['weeks'][k]['asins'].values())} Zeilen", flush=True)
    keys = [s.isoformat() for s, _ in weeks if s.isoformat() in cache['weeks']]
    if not keys:
        sys.exit('Keine SQP-Woche verfügbar.')
    # alte Wochen aus dem Zwischenspeicher entfernen (nur 12 behalten)
    for k in sorted(cache['weeks'])[:-12]:
        del cache['weeks'][k]
    json.dump(cache, open(CACHE, 'w'))
    dashboard(cache, prods)

    res = {}
    for p in prods:
        labels = dict(zip([p['asin']] + list(p.get('variant_asins') or []), ['1er'] + list(p.get('variant_labels') or [])))
        agg = {}
        for k in keys:
            wk = cache['weeks'][k]['asins']
            market = {}  # Marktwerte je Woche nur einmal (für alle ASINs gleich)
            for a, lab in labels.items():
                for q, (vol, mc, mp, ac, ap, *_) in (wk.get(a) or {}).items():
                    m = market.setdefault(q, [0, 0, 0])
                    market[q] = [max(m[0], vol), max(m[1], mc), max(m[2], mp)]
                    g = agg.setdefault(q, {'searches': 0, 'clicks': 0, 'purchases': 0, 'our_clicks': 0, 'our_purchases': 0, 'by_variant': {}})
                    g['our_clicks'] += ac; g['our_purchases'] += ap
                    bv = g['by_variant'].setdefault(lab, {'clicks': 0, 'purchases': 0})
                    bv['clicks'] += ac; bv['purchases'] += ap
            for q, (vol, mc, mp) in market.items():
                agg[q]['searches'] += vol; agg[q]['clicks'] += mc; agg[q]['purchases'] += mp
        for g in agg.values():
            g['cvr'] = round(g['purchases'] / g['clicks'] * 100, 2) if g['clicks'] else None
            g['our_cvr'] = round(g['our_purchases'] / g['our_clicks'] * 100, 2) if g['our_clicks'] else None
            g['click_share'] = round(g['our_clicks'] / g['clicks'] * 100, 2) if g['clicks'] else None
            g['purchase_share'] = round(g['our_purchases'] / g['purchases'] * 100, 2) if g['purchases'] else None
        res[p['key']] = agg
    first, last = keys[0], cache['weeks'][keys[-1]]['end']
    out = {'period': f'{first}–{last}', 'weeks': keys, 'products': res}
    json.dump(out, open(os.path.join(HERE, 'tmp', 'sqp.json'), 'w'), ensure_ascii=False)
    print(f'tmp/sqp.json: Zeitraum {first}–{last}, {len(keys)} Wochen')
    for p in prods:
        kw = (p.get('keywords') or [None])[0]
        g = res[p['key']].get((kw or '').lower())
        if g:
            print(f"  {p['key']:9} „{kw}“: Suchen {g['searches']}, Markt-CVR {g['cvr']} %, unsere Käufe {g['our_purchases']} ({g['purchase_share']} %), unsere CVR {g['our_cvr']} %, je Variante {g['by_variant']}")


if __name__ == '__main__':
    main()
