#!/usr/bin/env python3
"""Organisches Ranking + Anzeigenposition über DataForSEO (Ersatz für die Live-Suche im Browser
und für das Rank-Tracking in Scale Insights).

Zugangsdaten in ../AmazonTransactionTool/.env (nie in den Chat, nie in dieses Verzeichnis):
    DATAFORSEO_LOGIN=...
    DATAFORSEO_PASSWORD=...

Aufruf:
    python3 rank_dataforseo.py --test kaminscheibenreiniger   # eine Suche, Ausgabe nur auf dem Bildschirm
    python3 rank_dataforseo.py                                # alle Ranking-Keywords → tmp/var_ranks.json + tmp/dfs_ranks.json
    python3 rank_dataforseo.py --apply                        # zusätzlich Spalte „heute“ in data/latest.json setzen
    Option --live: Live-Endpunkt (sofort, 0,0033 $/Suche) statt Warteschlange (bis 45 Min, 0,0015 $/Suche)

Zählweise wie bisher im Browser: organische Position = Zähler nur über nicht-gesponserte Produkttreffer,
Anzeigenposition = Index (1-basiert) unter allen Produkttreffern. Tiefe 100 Treffer (≈ Seite 1–2, 1 abgerechnete Suche).
"""
import base64, datetime, json, os, sys, time, urllib.request


HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(HERE, '..', 'AmazonTransactionTool', '.env'))
except ImportError:
    pass
API = 'https://api.dataforseo.com/v3'
TMP = os.path.join(HERE, 'tmp')
LOC_CACHE = os.path.join(TMP, 'dfs_location.json')
DEPTH = 100


def auth():
    lo, pw = os.getenv('DATAFORSEO_LOGIN'), os.getenv('DATAFORSEO_PASSWORD')
    if not lo or not pw:
        sys.exit('DataForSEO-Zugangsdaten fehlen (DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD in ../AmazonTransactionTool/.env).')
    return 'Basic ' + base64.b64encode(f'{lo}:{pw}'.encode()).decode()


def call(method, path, body=None, tries=3):
    for i in range(tries):
        rq = urllib.request.Request(API + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                    headers={'Authorization': auth(), 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(rq, timeout=120) as r:
                d = json.loads(r.read())
            if d.get('status_code') != 20000:
                raise RuntimeError(f"{d.get('status_code')}: {d.get('status_message')}")
            return d
        except Exception as e:
            if i == tries - 1:
                raise
            print('  Wiederholung nach Fehler:', e)
            time.sleep(5 * (i + 1))


def germany():
    """Standortcode für Deutschland aus der (kostenlosen) Standortliste, zwischengespeichert."""
    if os.path.exists(LOC_CACHE):
        return json.load(open(LOC_CACHE))
    d = call('GET', '/merchant/amazon/locations')
    locs = (d['tasks'][0].get('result') or [])
    de = [l for l in locs if l.get('country_iso_code') == 'DE' and l.get('location_type') in ('Country', None)] \
        or [l for l in locs if l.get('country_iso_code') == 'DE']
    if not de:
        sys.exit('Deutschland steht nicht in der DataForSEO-Standortliste für Amazon – amazon.de wird nicht unterstützt.')
    loc = {'location_code': de[0]['location_code'], 'location_name': de[0]['location_name']}
    os.makedirs(TMP, exist_ok=True)
    json.dump(loc, open(LOC_CACHE, 'w'))
    return loc


def task(keyword, loc, tag=''):
    return {'keyword': keyword, 'location_code': loc['location_code'], 'language_code': 'de_DE',
            'se_domain': 'amazon.de', 'depth': DEPTH, 'tag': tag}


def fetch_all(jobs, live=False):
    """jobs: [(tag, keyword)] → {tag: items}"""
    loc = germany()
    out = {}
    if live:
        # parallel (DataForSEO erlaubt gleichzeitige Live-Abfragen); eine einzelne Live-Suche dauert oft 30–90 s
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def one(tag, kw):
            d = call('POST', '/merchant/amazon/products/live/advanced', [task(kw, loc, tag)])
            t = d['tasks'][0]
            return tag, ((t.get('result') or [{}])[0].get('items') or [])
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(one, tag, kw) for tag, kw in jobs]
            for n, f in enumerate(as_completed(futs), 1):
                try:
                    tag, items = f.result()
                    out[tag] = items
                except Exception as e:
                    print('  Live-Suche fehlgeschlagen:', e)
                if n % 10 == 0 or n == len(futs):
                    print(f'  {n}/{len(futs)} Suchen fertig ({int(time.time() - t0)} s)', flush=True)
        return out
    ids = {}
    for i in range(0, len(jobs), 100):
        d = call('POST', '/merchant/amazon/products/task_post', [task(kw, loc, tag) for tag, kw in jobs[i:i + 100]])
        for t in d['tasks']:
            if t.get('status_code') != 20100:
                print('  Auftrag abgelehnt:', t.get('data', {}).get('keyword'), t.get('status_message'))
                continue
            ids[t['id']] = t['data']['tag']
    print(f'{len(ids)} Suchen in der Warteschlange …')
    deadline = time.time() + 50 * 60
    while ids and time.time() < deadline:
        time.sleep(30)
        for tid in list(ids):
            try:
                d = call('GET', f'/merchant/amazon/products/task_get/advanced/{tid}', tries=1)
            except Exception:
                continue  # noch nicht fertig
            t = d['tasks'][0]
            if t.get('status_code') == 20000 and t.get('result'):
                out[ids.pop(tid)] = t['result'][0].get('items') or []
        print(f'  fertig {len(out)}, offen {len(ids)}')
    for tid, tag in ids.items():
        print('  ohne Ergebnis:', tag)
    return out


def positions(items, asins):
    """→ org {label: Position}, ad {label: Position}, Wettbewerber.
    Organisch und Anzeige werden getrennt gezählt. Organisch zählen nur Produkte im normalen Ergebnisraster:
    Amazon schiebt auf manchen Seitenversionen Karussells ein (z. B. „Top bewertet“), deren Produkte DataForSEO
    als amazon_serp liefert – die würden uns sonst um ~5 Plätze nach hinten schieben. Erkennbar am xpath:
    Rasterprodukte hängen direkt am Ergebnis-Container, Karussell-Produkte tiefer verschachtelt."""
    prods = sorted([x for x in items if x.get('type') in ('amazon_serp', 'amazon_paid')], key=lambda x: x.get('rank_absolute') or 0)
    parent = lambda x: (x.get('xpath') or '').rsplit('/', 1)[0]
    from collections import Counter
    pc = Counter(parent(x) for x in prods if x['type'] == 'amazon_serp' and x.get('xpath'))
    grid = pc.most_common(1)[0][0] if pc else None
    org, ad, comp_o, comp_a = {}, {}, [], []
    n_org = n_ad = 0
    for x in prods:
        a = x.get('data_asin')
        paid = x['type'] == 'amazon_paid'
        if not paid and grid and x.get('xpath') and parent(x) != grid:
            continue  # Karussell/Block, kein regulärer organischer Treffer
        if paid:
            n_ad += 1
        else:
            n_org += 1
        lab = asins.get(a)
        if lab:
            if paid:
                ad.setdefault(lab, n_ad)
            else:
                org.setdefault(lab, n_org)
        c = {'asin': a, 'title': x.get('title'), 'price': x.get('price_from'), 'rating': (x.get('rating') or {}).get('value'),
             'reviews': (x.get('rating') or {}).get('votes_count'), 'bought_past_month': x.get('bought_past_month'), 'ours': bool(lab)}
        if paid and len(comp_a) < 5 and a not in [y['asin'] for y in comp_a]:
            comp_a.append(c)
        if not paid and len(comp_o) < 6 and a not in [y['asin'] for y in comp_o]:
            comp_o.append(c)
    return org, ad, {'organic': comp_o, 'sponsored': comp_a}


def keywords_by_product():
    conf = json.load(open(os.path.join(HERE, 'config.json')))['products']
    try:
        latest = {p['key']: p for p in json.load(open(os.path.join(HERE, 'data', 'latest.json')))['products']}
    except Exception:
        latest = {}
    res = {}
    for c in conf:
        rows = ((latest.get(c['key']) or {}).get('ranks') or {}).get('rows') or []
        kws = [r['keyword'] for r in rows] or c.get('keywords') or []
        labels = {c['asin']: '1er'}
        labels.update(dict(zip(c.get('variant_asins') or [], c.get('variant_labels') or [])))
        res[c['key']] = (kws, labels)
    return res


def main():
    live = '--live' in sys.argv
    if '--test' in sys.argv:
        kw = sys.argv[sys.argv.index('--test') + 1]
        print('Standort:', germany())
        prods = keywords_by_product()
        labels = {}
        for _, lab in prods.values():
            labels.update(lab)
        items = fetch_all([('test', kw)], live=True)['test']
        org, ad, comp = positions(items, labels)
        print(f'{len(items)} Treffer für „{kw}“ · organisch {org} · Anzeige {ad}')
        for c in comp['organic']:
            print('  org', c['asin'], c['price'], c['rating'], c['bought_past_month'], (c['title'] or '')[:60])
        return
    prods = keywords_by_product()
    # jedes Keyword nur einmal abfragen (z. B. Kamin 1er und gelöster Kamin 2er teilen sich die Keywords)
    uniq = sorted({kw for kws, _ in prods.values() for kw in kws})
    print(f'{len(uniq)} Keywords …')
    got = fetch_all([(kw, kw) for kw in uniq], live=live)
    res = {f'{k}|{kw}': got[kw] for k, (kws, _) in prods.items() for kw in kws if got.get(kw) is not None}
    today = datetime.date.today().isoformat()
    vr = {'date': today, 'source': 'dataforseo', 'products': {}}
    full = {'date': today, 'products': {}}
    for k, (kws, labels) in prods.items():
        for kw in kws:
            items = res.get(f'{k}|{kw}')
            if items is None:
                continue
            org, ad, comp = positions(items, labels)
            vr['products'].setdefault(k, {})[kw] = {'org': org, 'ad': ad}
            full['products'].setdefault(k, {})[kw] = {'org': org, 'ad': ad, 'competitors': comp if kw == kws[0] else None, 'results': len(items)}
    os.makedirs(TMP, exist_ok=True)
    json.dump(vr, open(os.path.join(TMP, 'var_ranks.json'), 'w'), ensure_ascii=False)
    json.dump(full, open(os.path.join(TMP, 'dfs_ranks.json'), 'w'), ensure_ascii=False, indent=1)
    print('geschrieben: tmp/var_ranks.json, tmp/dfs_ranks.json')
    if '--apply' in sys.argv:
        apply(vr)


def apply(vr):
    """Spalte „heute“ in data/latest.json setzen – nur gemessene Werte.
    Ist die letzte Spalte älter als das Messdatum (Tageslauf fehlt noch), wird eine neue Spalte angehängt
    und die älteste fällt weg. Anzeigenpositionen nur übernehmen, wenn DataForSEO eine eigene Anzeige sieht
    (es erkennt nur einen Teil der gesponserten Treffer)."""
    p = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(p))
    n = 0
    for prod in data['products']:
        r = prod.get('ranks') or {}
        if not r.get('dates') or r['dates'][-1] > vr['date']:
            continue
        meas = vr['products'].get(prod['key']) or {}
        shift = r['dates'][-1] < vr['date']
        if shift:
            r['dates'] = r['dates'][1:] + [vr['date']]
            for row in r.get('rows') or []:
                row['organic'] = row['organic'][1:] + [None]
                row['ad_today'] = None
                for v in (row.get('variants') or {}).values():
                    v['organic'] = v['organic'][1:] + [None]
                    v['ad'] = v['ad'][1:] + [None]
        for row in r.get('rows') or []:
            m = meas.get(row['keyword'])
            if m is None:
                continue
            row['organic'][-1] = m['org'].get('1er')
            if m['ad'].get('1er') is not None or shift:
                row['ad_today'] = m['ad'].get('1er')
            for lab, v in (row.get('variants') or {}).items():
                v['organic'][-1] = m['org'].get(lab)
                if m['ad'].get(lab) is not None:
                    v['ad'][-1] = m['ad'].get(lab)
            n += 1
    json.dump(data, open(p, 'w'), ensure_ascii=False)
    print(f'latest.json: {n} Keyword-Zeilen mit Rang vom {vr["date"]} gesetzt')

if __name__ == '__main__':
    main()
