"""Produkt-Targets (ASIN-Targeting) pro Artikel: Ausspielung, Klicks, Kosten, Bestellungen je Ziel-ASIN und Kampagne.

Quelle: Amazon Ads API (Liste der aktiven Targets + Bericht spTargeting, täglich, letzte 14 Tage bis gestern).
Schreibt in data/latest.json (und die gleichnamige Tagesdatei) pro Produkt:
  product_targets = {"period": {...}, "items": [{"asin", "title", "price", "rating", "bought",
      "rows": [{"campaign", "campaign_id", "target_id", "expr", "variant", "bid", "action_id",
                "p": {"14": {impr, clicks, cost, orders, sales, cpc, ctr, acos, cvr, tos}, "7": {...}, "1": {...}}}]}]}
und legt pro Target eine Inline-Aktion (target_bid, inline=true) für die Gebotsanpassung im Tool an.
Aufruf: python3 targets_enrich.py [tage=14]   |   nur Produktnamen nachtragen: python3 targets_enrich.py --titles
Produktnamen kommen aus data/asin_titles.json ({ASIN: {title, brand}}); fehlende ASINs werden ausgegeben und vom täglichen Lauf im Browser nachgeschlagen.
"""
import datetime, gzip, html, json, os, re, shutil, sys, time, urllib.error, urllib.request
import day_bids

from ads_daily import cfg, token, req

HERE = os.path.dirname(os.path.abspath(__file__))
M = {'campaign': 'application/vnd.spCampaign.v3+json', 'adgroup': 'application/vnd.spAdGroup.v3+json',
     'target': 'application/vnd.spTargetingClause.v3+json', 'keyword': 'application/vnd.spKeyword.v3+json', 'productad': 'application/vnd.spProductAd.v3+json'}


TITLES = os.path.join(HERE, 'data', 'asin_titles.json')



def _kw_flags():
    try:
        return json.load(open(os.path.join(HERE, 'data', 'keyword_flags.json'))).get('flags') or {}
    except (OSError, ValueError):
        return {}

def comp_of(p):
    return {x.get('asin'): x for x in p.get('competitors') or []}


def fill_titles(data):
    cache = json.load(open(TITLES)) if os.path.exists(TITLES) else {}
    missing = set()
    for p in data['products']:
        for it in (p.get('product_targets') or {}).get('items', []):
            a = it['asin']
            if a not in cache:
                missing.add(a)
            c = cache.get(a) or {}
            it['product_name'] = c.get('title') or it.get('title')
            it['brand'] = c.get('brand')
        for per in (p.get('targets_by_period') or {}).values():
            for grp in per.values():
                for it in grp:
                    a = it.get('target_asin')
                    if not a:
                        continue
                    c = cache.get(a) or {}
                    if not c:
                        missing.add(a)
                    it['target_title'] = c.get('title') or (comp_of(p).get(a) or {}).get('title')
                    it['target_brand'] = c.get('brand')
    data['titles_missing'] = sorted(missing)
    if missing:
        print('Produktnamen fehlen (im Browser von amazon.de/dp/<ASIN> in data/asin_titles.json eintragen):', ' '.join(sorted(missing)))


def lst(c, tok, path, media, key, body):
    out, nxt = [], None
    while True:
        b = dict(body, maxResults=1000, **({'nextToken': nxt} if nxt else {}))
        h_req = urllib.request.Request('https://advertising-api-eu.amazon.com' + path, data=json.dumps(b).encode(), method='POST',
                                       headers={'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
                                                'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': M[media], 'Accept': M[media]})
        for attempt in range(6):
            try:
                with urllib.request.urlopen(h_req, timeout=60) as r:
                    j = json.load(r)
                break
            except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code not in (429, 500, 502, 503) or attempt == 5:
                    raise
                time.sleep(15 * (attempt + 1))
        out += j.get(key, []); nxt = j.get('nextToken')
        if not nxt:
            return day_bids.fix(out)


def report(c, tok, start, end):
    body = {'name': f'analyse-targets-{start}-{end}-{int(time.time())}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
            'configuration': {'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': ['targeting'], 'reportTypeId': 'spTargeting',
                              'timeUnit': 'DAILY', 'format': 'GZIP_JSON',
                              'columns': ['date', 'keywordId', 'targeting', 'impressions', 'clicks', 'cost', 'purchases7d', 'sales7d',
                                          'topOfSearchImpressionShare', 'campaignId', 'adGroupId', 'keywordType', 'matchType']}}
    try:
        rid = req(c, tok, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
    except urllib.error.HTTPError as e:
        txt = e.read().decode('utf-8', 'replace')
        m = re.search(r'duplicate of\s*:?\s*([0-9a-f-]{36})', txt, re.I)
        if e.code != 425 or not m:
            raise
        rid = m.group(1)  # gleicher Bericht läuft bereits/ist fertig → diesen abholen
        print('Bericht existiert bereits, nutze', rid)
    for _ in range(180):
        time.sleep(10)
        st = req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            with urllib.request.urlopen(st['url'], timeout=60) as r:
                return json.loads(gzip.decompress(r.read()))
        if st['status'] == 'FAILED':
            sys.exit('Report fehlgeschlagen: ' + str(st.get('failureReason')))
    sys.exit('Report nicht rechtzeitig fertig')


def tos_pct(v):
    return round(float(v), 1)   # Amazon liefert bereits Prozent (0–100)


def summarize(rows, since):
    since, until = since if isinstance(since, tuple) else (since, '9999')
    s = {'impr': 0, 'clicks': 0, 'cost': 0.0, 'orders': 0, 'sales': 0.0}; tos = []; tos_w = 0.0; tos_n = 0
    for x in rows:
        if x['date'] < since or x['date'] > until:
            continue
        s['impr'] += x.get('impressions') or 0; s['clicks'] += x.get('clicks') or 0; s['cost'] += x.get('cost') or 0
        s['orders'] += x.get('purchases7d') or 0; s['sales'] += x.get('sales7d') or 0
        if x.get('topOfSearchImpressionShare') is not None:
            tos.append((x['date'], x['topOfSearchImpressionShare']))
            w = x.get('impressions') or 0
            tos_w += x['topOfSearchImpressionShare'] * w; tos_n += w
    s['cost'] = round(s['cost'], 2); s['sales'] = round(s['sales'], 2)
    s['cpc'] = round(s['cost'] / s['clicks'], 2) if s['clicks'] else None
    s['ctr'] = round(s['clicks'] / s['impr'] * 100, 2) if s['impr'] else None
    s['acos'] = round(s['cost'] / s['sales'] * 100, 1) if s['sales'] else None
    s['cvr'] = round(s['orders'] / s['clicks'] * 100, 1) if s['clicks'] else None
    # Top-of-Search-Impression-Share (Anteil an allen TOS-Impressionen der Suchbegriffe), impressionsgewichtet
    s['tos'] = tos_pct(tos_w / tos_n) if tos_n else (tos_pct(sum(v for _, v in tos) / len(tos)) if tos else None)
    s['tos_last'] = [max(tos)[0], tos_pct(max(tos)[1])] if tos else None
    return s


AUTO = {'QUERY_HIGH_REL_MATCHES': 'Auto close-match', 'QUERY_BROAD_REL_MATCHES': 'Auto loose-match',
        'ASIN_SUBSTITUTE_RELATED': 'Auto substitutes', 'ASIN_ACCESSORY_RELATED': 'Auto complements'}


def label_of(ent, r0):
    if ent and ent[0] == 'keyword':
        return f"{ent[1]['matchType'].title()} {ent[1]['keywordText']}"
    if ent:
        parts = []
        for e in ent[1].get('expression') or []:
            t, v = e.get('type'), e.get('value')
            if t in AUTO:
                parts.append(AUTO[t])
            elif t in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM'):
                parts.append(str(v).upper() + (' (erweitert)' if t == 'ASIN_EXPANDED_FROM' else ''))
            elif t == 'ASIN_CATEGORY_SAME_AS':
                parts.append('Kategorie ' + str(v))
            elif v:
                parts.append(f'{t.lower()} {v}')
        if parts:
            return ' · '.join(parts)
    return r0.get('targeting') or 'unbekannt'


AUTO_ORDER = ['QUERY_HIGH_REL_MATCHES', 'QUERY_BROAD_REL_MATCHES', 'ASIN_SUBSTITUTE_RELATED', 'ASIN_ACCESSORY_RELATED']


def pads_by_group(ads):
    """adGroupId → beworbene ASINs; pausierte Anzeigen zählen nur, wenn die Gruppe keine aktive hat."""
    on, off = {}, {}
    for pa in ads:
        (on if pa.get('state') == 'ENABLED' else off).setdefault(str(pa['adGroupId']), set()).add(pa.get('asin'))
    return {**off, **on}


def auto_section(p, variants, all_camps, all_groups, all_pads, all_targets, by_tid, since, file_date):
    """Auto-Kampagnen des Artikels (laufende Kampagnen, alle 4 Match-Typen auch wenn pausiert) → p['auto_targets'][Zeitraum]."""
    p['actions'] = [a for a in p.get('actions', []) if not re.search(r'-au\d+$', str(a.get('id', '')))]
    ent = []
    for t in all_targets:
        ty = next((e.get('type') for e in t.get('expression') or [] if e.get('type') in AUTO), None)
        cc, gg = all_camps.get(str(t['campaignId'])), all_groups.get(str(t['adGroupId']))
        ours = all_pads.get(str(t['adGroupId']), set()) & set(variants)
        if ty and cc and gg and ours and cc['state'] == 'ENABLED':
            ent.append((cc['name'], AUTO_ORDER.index(ty), t, ty, cc, gg, ours))
    # Seit 22.12.2026 je Match-Typ eine eigene Auto-Kampagne: pausierte Targets nur zeigen, wenn sie im Zeitraum noch
    # ausgespielt wurden oder der Match-Typ sonst nirgends läuft. Aktive zuerst.
    is_on = lambda x: x[2]['state'] == 'ENABLED' and x[5]['state'] == 'ENABLED'
    running = {x[3] for x in ent if is_on(x)}
    ent = [x for x in ent if is_on(x) or x[3] not in running or summarize(by_tid.get(str(x[2]['targetId']), []), since['14'])['impr']]
    ent.sort(key=lambda x: (not is_on(x), x[1], x[0]))
    out = {k: [] for k in since}
    for _, _, t, ty, cc, gg, ours in ent:
        # ID aus der Target-ID: bleibt gleich, auch wenn sich die Reihenfolge ändert
        tid = str(t['targetId']); bid = t.get('bid') or gg.get('defaultBid'); aid = f"{file_date}-{p['key']}-au{tid}"
        off = [w for w, st in (('Anzeigengruppe', gg['state']), ('Target', t['state'])) if st != 'ENABLED']
        base = {'name': AUTO[ty], 'auto_type': ty, 'campaign': cc['name'], 'campaign_id': str(t['campaignId']), 'entity_id': tid, 'kind': 'target',
                'variant': ', '.join(sorted(variants[a] for a in ours)), 'on': not off, 'off_reason': ', '.join(w + ' pausiert' for w in off),
                'bid': round(float(bid), 2), 'budget': (cc.get('budget') or {}).get('budget'), 'action_id': aid}
        for k, d in since.items():
            z = summarize(by_tid.get(tid, []), d)
            out[k].append({**base, **{f: z[f] for f in ('impr', 'clicks', 'ctr', 'cpc', 'orders', 'sales', 'acos', 'cvr')}, 'spend': z['cost']})
        p['actions'].append({'id': aid, 'inline': True, 'type': 'target_bid', 'entity_id': tid, 'campaign_id': str(t['campaignId']), 'label': AUTO[ty],
                             'campaign_name': cc['name'], 'old_value': base['bid'], 'new_value': base['bid'],
                             'reason': 'Manuelle Gebotsanpassung aus den Auto-Kampagnen', 'priority': 'niedrig'})
    p['auto_targets'] = out
    return {x['campaign_id'] for x in out['14']}


BIDREC = 'application/vnd.spthemebasedbidrecommendation.v4+json'


def bid_suggestions(c, tok, tgs):
    """Amazons Gebotsvorschlag [niedrig, mittel, hoch] je Produkt-/Kategorie-Target → {targetId: [..]}. Fehler sind nicht fatal."""
    kind = {'ASIN_SAME_AS': 'PAT_ASIN', 'ASIN_EXPANDED_FROM': 'PAT_ASIN', 'ASIN_CATEGORY_SAME_AS': 'PAT_CATEGORY'}
    grp, out = {}, {}
    for t in tgs:
        e = next((e for e in t.get('expression') or [] if e.get('type') in kind), None)
        if e:
            grp.setdefault((str(t['campaignId']), str(t['adGroupId'])), {}).setdefault((kind[e['type']], e['value'].upper()), []).append(str(t['targetId']))
    for (cid, gid), ex in grp.items():
        keys = list(ex)
        for i in range(0, len(keys), 100):
            body = {'recommendationType': 'BIDS_FOR_EXISTING_AD_GROUP', 'campaignId': cid, 'adGroupId': gid,
                    'targetingExpressions': [{'type': a, 'value': b} for a, b in keys[i:i + 100]]}
            for attempt in range(3):
                try:
                    rq = urllib.request.Request('https://advertising-api-eu.amazon.com/sp/targets/bid/recommendations', data=json.dumps(body).encode(), method='POST',
                                                headers={'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
                                                         'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': BIDREC, 'Accept': BIDREC})
                    with urllib.request.urlopen(rq, timeout=60) as r:
                        j = json.load(r)
                    for th in (j.get('bidRecommendations') or [])[:1]:
                        for x in th.get('bidRecommendationsForTargetingExpressions') or []:
                            te = x['targetingExpression']; v = [round(float(b['suggestedBid']), 2) for b in x.get('bidValues') or []]
                            if len(v) == 3:
                                for tid in ex.get((te['type'], str(te['value']).upper()), []):
                                    out[tid] = v
                    break
                except (urllib.error.URLError, ConnectionError, TimeoutError, KeyError, ValueError) as e:
                    if isinstance(e, urllib.error.HTTPError) and e.code in (429, 500, 502, 503) and attempt < 2:
                        time.sleep(5 * (attempt + 1)); continue
                    print('Gebotsvorschlag fehlt für Gruppe', gid, e); break
    return out


def delivery(rows, end):
    """Impressionen pro Tag: letzte 3 Tage und die 7 Tage davor (end = letzter Datentag, ISO)."""
    e = datetime.date.fromisoformat(end)
    day = lambda n: (e - datetime.timedelta(days=n)).isoformat()
    s = lambda a, b: sum(x.get('impressions') or 0 for x in rows if day(b) <= x['date'] <= day(a))
    return {'d3': round(s(0, 2) / 3), 'd7': round(s(3, 9) / 7)}


def category_section(p, variants, all_camps, all_groups, all_pads, all_targets, by_tid, since, file_date):
    """Kategorie-Kampagnen des Artikels → p['category_targets'] (gleiche Zeilen wie die Produkt-Targets)."""
    p['actions'] = [a for a in p.get('actions', []) if not re.search(r'-ct\d+$', str(a.get('id', '')))]
    items = {}
    for t in all_targets:
        i = next((i for i, e in enumerate(t.get('expression') or []) if e.get('type') == 'ASIN_CATEGORY_SAME_AS'), None)
        cc, gg = all_camps.get(str(t['campaignId'])), all_groups.get(str(t['adGroupId']))
        ours = all_pads.get(str(t['adGroupId']), set()) & set(variants)
        if i is None or not cc or not gg or not ours:
            continue
        tid = str(t['targetId']); rows = by_tid.get(tid, [])
        off = [w for w, st in (('Kampagne', cc['state']), ('Anzeigengruppe', gg['state']), ('Target', t['state'])) if st != 'ENABLED']
        if off and not summarize(rows, since['14'])['impr']:
            continue
        ex = t['expression']; res = t.get('resolvedExpression') or []
        cat = str(ex[i]['value'])
        name = next((str(e['value']) for e in res if e.get('type') == 'ASIN_CATEGORY_SAME_AS'), cat)
        bid = round(float(t.get('bid') or gg.get('defaultBid')), 2); aid = f"{file_date}-{p['key']}-ct{tid}"
        items.setdefault(cat, {'category': cat, 'name': name, 'rows': []})['rows'].append({
            'campaign': cc['name'], 'campaign_id': str(t['campaignId']), 'target_id': tid, 'expr': 'gefiltert' if len(ex) > 1 else 'alle',
            'variant': ', '.join(sorted(variants[a] for a in ours)), 'on': not off, 'off_reason': ', '.join(w + ' pausiert' for w in off),
            'bid': bid, 'action_id': aid, 'deliv': delivery(rows, since['14'][1]), 'p': {k: summarize(rows, v) for k, v in since.items()}})
        p['actions'].append({'id': aid, 'inline': True, 'type': 'target_bid', 'entity_id': tid, 'campaign_id': str(t['campaignId']), 'label': f'Kategorie {name}',
                             'campaign_name': cc['name'], 'old_value': bid, 'new_value': bid,
                             'reason': 'Manuelle Gebotsanpassung aus der Produkt-Target-Tabelle', 'priority': 'niedrig'})
    p['category_targets'] = {'items': list(items.values())}
    return {r['campaign_id'] for it in items.values() for r in it['rows']}


def fill_suggestions(c, tok, data, all_targets):
    """Gebotsvorschlag an alle Produkt- und Kategorie-Target-Zeilen schreiben."""
    rows = [r for p in data['products'] for sec in ('product_targets', 'category_targets') for it in (p.get(sec) or {}).get('items', []) for r in it['rows']]
    ids = {r['target_id'] for r in rows}
    sug = bid_suggestions(c, tok, [t for t in all_targets if str(t['targetId']) in ids])
    for r in rows:
        r['sug'] = sug.get(r['target_id'])
    print('Gebotsvorschläge:', sum(1 for r in rows if r['sug']), 'von', len(rows))


def titles_only():
    f = os.path.join(HERE, 'data', 'latest.json'); data = json.load(open(f))
    fill_titles(data)
    json.dump(data, open(f, 'w'), ensure_ascii=False, indent=1)
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    if idx:
        shutil.copy(f, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print('ok titles')



GR3_TOS_MAX = 10.0      # Anteil oben in der Suche (14 T.) unter 10 %
GR3_MIN_ORDERS = 3      # mindestens 3 Bestellungen in 14 T.
GR3_ACOS_GAP = 5        # ACOS 14 T. mindestens 5 Punkte unter der Gewinnschwelle
GR3_AD_SHARE = 20.0     # Werbeanteil-Grenze (Lif 16.12.) (TACOS 7 T.): darüber nur die 3 besten Targets
GR5_MAX_IMPR = 100      # GR-5: unter 100 Impressionen in 7 T. = wird kaum ausgespielt
GR5_MAX_CLICKS = 3      # … und weniger als 3 Klicks
GR5_MIN_LIVE_DAYS = 7   # erst nach 7 Tagen durchgehend aktiv bewerten
GR5_MIN_LIVE_DAYS_ZERO = 3  # bei 0 Impressionen schon nach 3 Tagen (wird gar nicht ausgespielt)
BID_MAX_GR5 = 3.00      # absolute Obergrenze wie im Tool
GR5_STEP = 0.20         # Gebot +20 %
GR5_MAX = 5             # höchstens 5 Vorschläge je Artikel (3 bei Werbeanteil > 20 %)
LIVE_SINCE = os.path.join(HERE, 'data', 'live_since.json')


def de(v, n=1):
    return f'{v:.{n}f}'.replace('.', ',')


def recently_changed(file_date, days=3):
    """entity_ids, die in den letzten `days` Tagen im Tool geändert wurden (state/actions_log.json + Tagesdateien)."""
    try:
        log = json.load(open(os.path.join(HERE, 'state', 'actions_log.json')))
    except Exception:
        return set()
    limit = (datetime.date.fromisoformat(file_date) - datetime.timedelta(days=days)).isoformat()
    want = {}
    for aid, e in log.items():
        if e.get('status') not in ('executed', 'partial') or aid[:10] < limit:
            continue
        want.setdefault(aid[:10], set()).add(aid)
    out = set()
    for d, ids in want.items():
        try:
            day = json.load(open(os.path.join(HERE, 'data', d + '.json')))
        except Exception:
            continue
        for p in day.get('products', []):
            for a in p.get('actions', []):
                if a.get('id') in ids and a.get('entity_id'):
                    out.add(str(a['entity_id']))
    return out


def price_num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace('€', '').replace('.', '').replace(',', '.').strip())
    except ValueError:
        return None


def gr4(data, conf, all_camps, all_groups, all_pads, all_targets, file_date):
    """GR-4: Konkurrent (price_watch in config.json) ist teurer als unser 1er → Produkt-Target des 1ers auf ihn einschalten."""
    for p in data['products']:
        pc = next((x for x in conf['products'] if x['key'] == p['key']), None)
        if not pc or not pc.get('price_watch'):
            continue
        p['actions'] = [a for a in p.get('actions', []) if a.get('rule') != 'GR-4']
        comp = comp_of(p)
        ours = price_num((comp.get(pc['asin']) or {}).get('price'))
        for w in pc['price_watch']:
            theirs = price_num((comp.get(w['asin']) or {}).get('price'))
            brand = w.get('brand') or w['asin']
            if ours is None or theirs is None:
                print(f"{p['key']} GR-4 {brand}: Preis fehlt (wir {ours}, {brand} {theirs})")
                continue
            if theirs <= ours:
                print(f"{p['key']} GR-4 {brand}: {de(theirs, 2)} € nicht teurer als unser 1er {de(ours, 2)} € – nichts zu tun")
                continue
            hits = [t for t in all_targets if any(e.get('value') == w['asin'] for e in t.get('expression') or [])
                    and pc['asin'] in all_pads.get(str(t['adGroupId']), set())]
            why = f"GR-4: {brand} kostet {de(theirs, 2)} €, unser 1er {de(ours, 2)} € – wir sind günstiger, Produkt-Target auf {brand} einschalten."
            if not hits:
                print(f"{p['key']} GR-4 {brand}: kein Produkt-Target des 1ers vorhanden")
                p.setdefault('recommendations', []).append({'priority': 'mittel', 'title': f'GR-4: Produkt-Target auf {brand} anlegen',
                    'detail': why.replace('einschalten', 'anlegen') + ' Es gibt noch keine Kampagne, in der der 1er auf diese ASIN zielt.'})
                continue
            t = hits[0]; cid, gid, tid = str(t['campaignId']), str(t['adGroupId']), str(t['targetId'])
            cc, gg = all_camps.get(cid, {}), all_groups.get(gid, {})
            base = {'campaign_id': cid, 'campaign_name': cc.get('name', ''), 'rule': 'GR-4', 'priority': 'hoch', 'reason': why,
                    'label': f"{brand} ({w['asin']}) · beworben: 1er"}
            n = 0
            if cc.get('state') == 'PAUSED':
                n += 1
                p['actions'].append(dict(base, id=f"{file_date}-{p['key']}-gr4{n}", type='campaign_state', entity_id=cid,
                                         old_value='paused', new_value='enabled'))
            if t.get('state') == 'PAUSED':
                n += 1
                p['actions'].append(dict(base, id=f"{file_date}-{p['key']}-gr4{n}", type='target_state', entity_id=tid,
                                         old_value='paused', new_value='enabled'))
            if gg.get('state') == 'PAUSED':
                n += 1
                p['actions'].append(dict(base, id=f"{file_date}-{p['key']}-gr4{n}", type='ad_group_state', entity_id=gid,
                                         old_value='paused', new_value='enabled'))
            print(f"{p['key']} GR-4 {brand}: {de(theirs, 2)} € > {de(ours, 2)} € → {n} Aktion(en) ({cc.get('name')})")

def main():
    if '--titles' in sys.argv:
        return titles_only()
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 14
    end = datetime.date.today() - datetime.timedelta(days=1)
    start = end - datetime.timedelta(days=days - 1)
    d_ = lambda n: (end - datetime.timedelta(days=n)).isoformat()
    # 14/7 Tage, gestern, vorgestern, vor 3 Tagen (Einzeltage)
    # 7 Tage ohne gestern (Bestellungen laufen noch nach): die 7 Tage bis einschließlich vorgestern
    since = {'14': (start.isoformat(), end.isoformat()), '7': (d_(7), d_(1)), '1': (d_(0), d_(0)), '2': (d_(1), d_(1)), '3': (d_(2), d_(2))}
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    target_file = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target_file))
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    file_date = idx[-1] if idx else end.isoformat()

    c = cfg(); tok = token(c)
    EP = {'stateFilter': {'include': ['ENABLED', 'PAUSED']}}
    all_camps = {str(x['campaignId']): x for x in lst(c, tok, '/sp/campaigns/list', 'campaign', 'campaigns', EP)}
    all_groups = {str(x['adGroupId']): x for x in lst(c, tok, '/sp/adGroups/list', 'adgroup', 'adGroups', EP)}
    all_pads = pads_by_group(lst(c, tok, '/sp/productAds/list', 'productad', 'productAds', EP))
    all_targets = lst(c, tok, '/sp/targets/list', 'target', 'targetingClauses', EP)
    all_kws = lst(c, tok, '/sp/keywords/list', 'keyword', 'keywords', EP)
    camps = {k: v for k, v in all_camps.items() if v['state'] == 'ENABLED'}
    groups = {k: v for k, v in all_groups.items() if v['state'] == 'ENABLED'}
    pads = all_pads
    targets = [t for t in all_targets if t['state'] == 'ENABLED']
    entities = {str(t['targetId']): ('target', t) for t in all_targets}
    entities.update({str(k['keywordId']): ('keyword', k) for k in all_kws})
    cached = os.path.join(HERE, 'tmp', 'sp_targeting.json')
    if '--cached' in sys.argv and os.path.exists(cached):  # nur zum Testen: Bericht vom letzten Lauf wiederverwenden
        rep = json.load(open(cached))
    else:
        rep = report(c, tok, start, end)
    json.dump(rep, open(os.path.join(HERE, 'tmp', 'sp_targeting.json'), 'w'))
    by_tid = {}
    for x in rep:
        by_tid.setdefault(str(x.get('keywordId')), []).append(x)

    changed = recently_changed(file_date)
    # Nachts stehen die Gebote abgesenkt (Nachtregel) – für GR-3 immer vom Tagesgebot ausgehen
    day_bid = {}
    try:
        for r in json.load(open(os.path.join(HERE, 'state', 'nightrule_state.json'))).values():
            if r.get('phase') == 'night':
                for k_, v_ in (r.get('items') or {}).items():
                    if v_.get('day'):
                        day_bid[k_.split(':', 1)[1]] = float(v_['day'])
    except Exception:
        pass
    # GR-5: seit wann ist jedes Keyword/Target durchgehend aktiv (Kampagne, Anzeigengruppe und Eintrag an)?
    try:
        live_old = json.load(open(LIVE_SINCE))
    except Exception:
        live_old = None
    live = {}
    for tid, (kind, e) in entities.items():
        cm_ = all_camps.get(str(e.get('campaignId'))); gp_ = all_groups.get(str(e.get('adGroupId')))
        if e.get('state') == 'ENABLED' and cm_ and cm_['state'] == 'ENABLED' and gp_ and gp_['state'] == 'ENABLED':
            # erster Lauf: alles als „schon länger aktiv“ annehmen
            live[tid] = (live_old or {}).get(tid) or ('2000-01-01' if live_old is None else file_date)
    json.dump(live, open(LIVE_SINCE, 'w'))
    live_cut = (datetime.date.fromisoformat(file_date) - datetime.timedelta(days=GR5_MIN_LIVE_DAYS)).isoformat()
    live_cut0 = (datetime.date.fromisoformat(file_date) - datetime.timedelta(days=GR5_MIN_LIVE_DAYS_ZERO)).isoformat()
    for p in data['products']:
        pc = next((x for x in conf['products'] if x['key'] == p['key']), None)
        if not pc:
            continue
        labels = pc.get('variant_labels', [])
        variants = {pc['asin']: pc.get('main_label', '1er')}
        for i, v in enumerate(pc.get('variant_asins', [])):
            variants[v] = labels[i] if i < len(labels) else f'Variante {i + 2}'
        comp = {x['asin']: x for x in p.get('competitors') or []}
        p['actions'] = [a for a in p.get('actions', []) if not (a.get('inline') and a['type'] == 'target_bid')]
        items, n = {}, 0
        for t in targets:
            expr = t.get('expression') or []
            asin_e = next((e for e in expr if e.get('type') in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM')), None)
            if not asin_e or str(t['campaignId']) not in camps or str(t['adGroupId']) not in groups:
                continue
            ours = pads.get(str(t['adGroupId']), set()) & set(variants)
            if not ours:
                continue
            tasin = asin_e['value'].upper()
            bid = t.get('bid') or groups[str(t['adGroupId'])].get('defaultBid')
            n += 1
            aid = f"{file_date}-{p['key']}-pt{n}"
            rows = by_tid.get(str(t['targetId']), [])
            it = items.setdefault(tasin, {'asin': tasin, **{k: comp.get(tasin, {}).get(k) for k in ('title', 'price', 'rating', 'bought')}, 'rows': []})
            it['rows'].append({'campaign': camps[str(t['campaignId'])]['name'], 'campaign_id': str(t['campaignId']), 'target_id': str(t['targetId']),
                               'expr': 'erweitert' if asin_e['type'] == 'ASIN_EXPANDED_FROM' else 'genau', 'variant': ', '.join(sorted(variants[a] for a in ours)),
                               'bid': round(float(bid), 2), 'action_id': aid, 'deliv': delivery(rows, since['14'][1]), 'p': {k: summarize(rows, v) for k, v in since.items()}})
            p['actions'].append({'id': aid, 'inline': True, 'type': 'target_bid', 'entity_id': str(t['targetId']), 'campaign_id': str(t['campaignId']),
                                 'label': f'ASIN {tasin}', 'campaign_name': camps[str(t['campaignId'])]['name'], 'old_value': round(float(bid), 2),
                                 'new_value': round(float(bid), 2), 'reason': 'Manuelle Gebotsanpassung aus der Produkt-Target-Tabelle', 'priority': 'niedrig'})
        lst_items = list(items.values())
        for it in lst_items:
            it['impr14'] = sum(r['p']['14']['impr'] for r in it['rows'])
        lst_items.sort(key=lambda x: -x['impr14'])
        p['product_targets'] = {'period': {'from': start.isoformat(), 'to': end.isoformat()}, 'items': lst_items}
        print(p['key'], len(lst_items), 'Ziel-ASINs,', n, 'Targets')

        # --- Keywords & Targets (alle Kampagnen inkl. pausierter): Top 10 gut / Top 10 zu teuer nach Klicks
        be = p.get('break_even_acos') or pc.get('break_even_acos') or 36
        p['actions'] = [a for a in p['actions'] if not (a.get('inline') and a.get('list'))]
        per_ent, m = {}, 0
        for tid, rows in by_tid.items():
            ent = entities.get(tid)
            r0 = rows[0]
            ag = str(r0.get('adGroupId') or (ent[1].get('adGroupId') if ent else ''))
            ours = all_pads.get(ag, set()) & set(variants)
            if not ours:
                continue
            per_ent[tid] = (ent, rows, ours)
        lists = {}
        aid_of = {}
        for k, since_d in since.items():
            cand = []
            for tid, (ent, rows, ours) in per_ent.items():
                s_ = summarize(rows, since_d)
                if not s_['clicks'] and not s_['impr']:
                    continue
                cand.append((tid, ent, rows, ours, s_))
            good = [x for x in cand if x[4]['orders'] and x[4]['acos'] is not None and x[4]['acos'] <= be]
            bad = [x for x in cand if x[4]['cost'] > 0 and (not x[4]['orders'] or (x[4]['acos'] or 0) > be)]
            key_ = lambda x: (-x[4]['clicks'], -x[4]['impr'])
            # wird nicht ausgespielt: aktiv (Kampagne, Gruppe, Eintrag an), aber kaum Impressionen/Klicks im Zeitraum
            nd = (datetime.date.fromisoformat(since_d[1]) - datetime.date.fromisoformat(since_d[0])).days + 1
            thr_i = max(15, round(GR5_MAX_IMPR * nd / 7))
            main_kw = {(r.get('keyword') or '').lower() for r in (p.get('ranks') or {}).get('rows', [])}
            idle = []
            for tid, (kind, e) in entities.items():
                cm_ = all_camps.get(str(e.get('campaignId'))); gp_ = all_groups.get(str(e.get('adGroupId')))
                if e.get('state') != 'ENABLED' or not cm_ or cm_['state'] != 'ENABLED' or not gp_ or gp_['state'] != 'ENABLED':
                    continue
                ours = all_pads.get(str(e['adGroupId']), set()) & set(variants)
                if not ours:
                    continue
                rows = by_tid.get(tid, [])
                s_ = summarize(rows, since_d)
                if s_['impr'] >= thr_i or s_['clicks'] >= GR5_MAX_CLICKS:
                    continue
                idle.append((tid, (kind, e), rows, ours, s_))
            idle_key = lambda x: (0 if (x[1][1].get('keywordText') or '').lower() in main_kw else 1, (live.get(x[0]) or '9999'), x[4]['impr'])
            out = {}
            for nm, grp in (('good', good), ('bad', bad), ('idle', idle)):
                res = []
                for tid, ent, rows, ours, s_ in (sorted(grp, key=idle_key)[:15] if nm == 'idle' else sorted(grp, key=key_)[:10]):
                    r0 = rows[0] if rows else {}
                    cid = str(ent[1]['campaignId'] if ent else (r0.get('campaignId') or ''))
                    agid = str(ent[1]['adGroupId'] if ent else (r0.get('adGroupId') or ''))
                    camp = all_camps.get(cid)
                    grp_ = all_groups.get(agid)
                    name = label_of(ent, r0)
                    states = [('Kampagne', (camp or {}).get('state')), ('Anzeigengruppe', (grp_ or {}).get('state')),
                              ('Keyword' if ent and ent[0] == 'keyword' else 'Target', ent[1]['state'] if ent else None)]
                    off = [w for w, st in states if st != 'ENABLED']
                    bid = None
                    if ent:
                        bid = ent[1].get('bid') or (grp_ or {}).get('defaultBid')
                    item = {'name': name, 'campaign': (camp or {}).get('name') or r0.get('campaignName') or '', 'campaign_id': str(cid or ''),
                            'entity_id': tid, 'kind': ent[0] if ent else None, 'variant': ', '.join(sorted(variants[a] for a in ours)),
                            'on': not off, 'off_reason': ', '.join(f'{w} {"pausiert" if (dict(states)[w] == "PAUSED") else "archiviert"}' for w in off),
                            'impr': s_['impr'], 'clicks': s_['clicks'], 'ctr': s_['ctr'], 'cpc': s_['cpc'], 'spend': s_['cost'],
                            'orders': s_['orders'], 'sales': s_['sales'], 'acos': s_['acos'], 'cvr': s_['cvr'],
                            'bid': round(float(bid), 2) if bid else None}
                    if nm == 'idle':
                        item['live_since'] = live.get(tid)
                        item['idle_total'] = len(grp)
                    # Klartext: welches Keyword bzw. welches Fremdprodukt
                    if ent and ent[0] == 'keyword':
                        item.update({'kw_text': ent[1]['keywordText'], 'match': ent[1]['matchType'].lower()})
                    elif ent:
                        ae = next((e for e in ent[1].get('expression') or [] if e.get('type') in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM')), None)
                        if ae:
                            item['target_asin'] = str(ae['value']).upper()
                    elif r0.get('keywordType') in ('BROAD', 'PHRASE', 'EXACT') and r0.get('targeting'):
                        item.update({'kw_text': r0['targeting'], 'match': r0['keywordType'].lower()})
                    if ent and bid and dict(states).get('Kampagne') in ('ENABLED', 'PAUSED'):
                        if tid not in aid_of:
                            m += 1
                            aid_of[tid] = f"{file_date}-{p['key']}-tg{m}"
                            p['actions'].append({'id': aid_of[tid], 'inline': True, 'list': True, 'type': f"{ent[0]}_bid", 'entity_id': tid,
                                                 'campaign_id': str(cid), 'label': name, 'campaign_name': item['campaign'],
                                                 'old_value': item['bid'], 'new_value': item['bid'],
                                                 'reason': 'Manuelle Gebotsanpassung aus „Keywords & Targets“', 'priority': 'niedrig'})
                        item['action_id'] = aid_of[tid]
                    res.append(item)
                out[nm] = res
            lists[k] = out
        p['targets_by_period'] = lists
        p['period_dates'] = {k: list(v) for k, v in since.items()}
        p['targets_good'], p['targets_bad'] = lists['14']['good'], lists['14']['bad']

        # --- GR-3: läuft profitabel, aber selten oben → Gebot erhöhen (Vorschlag zum Bestätigen)
        p['actions'] = [a for a in p['actions'] if a.get('rule') != 'GR-3']
        busy = {str(a.get('entity_id')) for a in p['actions'] if not a.get('inline')}
        rules_now = json.load(open(os.path.join(HERE, 'data', 'business_rules.json'))).get('current') or []
        offer = any(c.get('rule') == 'GR-1' and c.get('product') == p['key'] for c in rules_now)
        noads = {k.lower() for k in (_kw_flags().get(p['key']) or {})}
        top4 = {(r.get('keyword') or '').lower() for r in (p.get('ranks') or {}).get('rows', [])
                if isinstance(r.get('organic'), (int, float)) and r['organic'] <= 4}
        gr3 = []
        for tid, (ent, rows, ours) in ([] if offer else per_ent.items()):
            if not ent or ent[1].get('state') != 'ENABLED' or tid in busy or tid in changed:
                continue
            e = ent[1]
            cmp_ = all_camps.get(str(e.get('campaignId')))
            grp = all_groups.get(str(e.get('adGroupId')))
            if not cmp_ or cmp_['state'] != 'ENABLED' or not grp or grp['state'] != 'ENABLED' or 'PROTECT' in cmp_['name'].upper() and ent[0] == 'keyword':
                continue
            if (e.get('keywordText') or '').lower() in noads:
                continue  # bewusst nicht beworben (data/keyword_flags.json)
            s14, s7 = summarize(rows, since['14']), summarize(rows, since['7'])
            if (s14['orders'] < GR3_MIN_ORDERS or s14['acos'] is None or s14['acos'] > be - GR3_ACOS_GAP
                    or s14['tos'] is None or s14['tos'] >= GR3_TOS_MAX or not s7['orders'] or (s7['acos'] or 999) > be):
                continue
            kw = (e.get('keywordText') or '').lower()
            if ent[0] == 'keyword' and kw in top4:
                continue  # GR-2: organisch Platz 1–4 → nicht erhöhen
            bid = e.get('bid') or grp.get('defaultBid')
            if not bid:
                continue
            bid = day_bid.get(tid, float(bid))
            step = 0.20 if s14['acos'] <= be - 10 else 0.15
            cap = s14['sales'] / s14['clicks'] * be / 100 if s14['clicks'] else bid
            new = round(min(bid * (1 + step), cap), 2)
            if new < round(bid * 1.05, 2):
                continue
            if ent[0] == 'keyword':
                label = f"{e['keywordText']} [{e['matchType'].lower()}]"
            else:
                ae = next((x for x in e.get('expression') or [] if x.get('type') in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM')), None)
                label = f"ASIN {str(ae['value']).upper()}" if ae else label_of(ent, rows[0])
                cm = comp_of(p).get(str(ae['value']).upper()) if ae else None
                if cm and (cm.get('brand') or cm.get('product_name')):
                    label += f" ({cm.get('brand') or cm.get('product_name')})"
            gr3.append((s14['acos'], {'type': f"{ent[0]}_bid", 'entity_id': tid, 'campaign_id': str(e['campaignId']), 'label': label,
                        'campaign_name': cmp_['name'], 'old_value': round(bid, 2), 'new_value': new, 'rule': 'GR-3', 'priority': 'mittel',
                        'reason': (f"GR-3: läuft profitabel, aber selten oben – 14 T. {s14['orders']} Best., ACOS {de(s14['acos'])} % "
                                   f"(7 T. {de(s7['acos'])} %) bei Gewinnschwelle {be:.0f} %, Anteil oben {de(s14['tos'])} % → Gebot "
                                   f"+{round((new / bid - 1) * 100)} % (max. CPC laut Gewinnschwelle {de(cap, 2)} €)")}))
        gr3.sort(key=lambda x: x[0])
        tacos = (p.get('kpis') or {}).get('tacos_7d')
        if tacos is not None and tacos > GR3_AD_SHARE:
            gr3 = gr3[:3]
        for i, (_, a) in enumerate(gr3, 1):
            a['id'] = f"{file_date}-{p['key']}-gr3{i}"
            if tacos is not None and tacos > GR3_AD_SHARE:
                a['reason'] += f"; Werbeanteil 7 T. {de(tacos)} % über {GR3_AD_SHARE:.0f} % → nur die 3 besten"
            p['actions'].append(a)
        if gr3:
            print(p['key'], 'GR-3:', len(gr3), 'Erhöhungen vorgeschlagen')

        # --- GR-5: aktiv, aber kaum ausgespielt (zu wenig Daten) → Gebot erhöhen (Vorschlag zum Bestätigen)
        p['actions'] = [a for a in p['actions'] if a.get('rule') != 'GR-5']
        busy = {str(a.get('entity_id')) for a in p['actions'] if not a.get('inline')}
        k_ = p.get('kpis') or {}
        price = (k_.get('sales_7d') / k_['units_7d']) if k_.get('units_7d') else None
        cvr = (k_.get('cvr_14d') or 30) / 100
        cap5 = round(min(BID_MAX_GR5, price * cvr * be / 100), 2) if price else None
        # Preis und Gewinnschwelle je beworbener Variante (Sellerboard 14 T.), sonst Durchschnitt aller Varianten
        vinfo = {}
        for v_ in ((p.get('profit') or {}).get('14') or {}).get('variants') or []:
            if v_.get('units'):
                vinfo[v_.get('asin')] = (v_['sales'] / v_['units'], v_.get('be_acos') or be)
        gr5, at_cap = [], 0
        for tid, (kind, e) in entities.items():
            if e.get('state') != 'ENABLED' or tid in busy or tid in changed or offer:
                continue
            cmp_ = all_camps.get(str(e.get('campaignId'))); grp = all_groups.get(str(e.get('adGroupId')))
            if not cmp_ or cmp_['state'] != 'ENABLED' or not grp or grp['state'] != 'ENABLED':
                continue
            if not (all_pads.get(str(e['adGroupId']), set()) & set(variants)):
                continue
            if 'PROTECT' in cmp_['name'].upper():
                continue  # Marken-/Schutzkampagnen haben naturgemäß wenig Volumen
            if (e.get('keywordText') or '').lower() in {k.lower() for k in (_kw_flags().get(p['key']) or {})}:
                continue  # bewusst nicht beworben (data/keyword_flags.json)
            if kind == 'target' and not any(x.get('type') in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM') for x in e.get('expression') or []):
                continue  # Auto-/Kategorie-Targets nicht
            since_live = live.get(tid)
            s7 = summarize(by_tid.get(tid, []), since['7'])
            if not since_live or since_live > (live_cut0 if s7['impr'] == 0 else live_cut):
                continue
            if s7['impr'] >= GR5_MAX_IMPR or s7['clicks'] >= GR5_MAX_CLICKS:
                continue
            kw = (e.get('keywordText') or '').lower()
            if kind == 'keyword' and kw in top4:
                continue
            bid = e.get('bid') or grp.get('defaultBid')
            if not bid:
                continue
            bid = day_bid.get(tid, float(bid))
            adv = [vinfo[a] for a in (all_pads.get(str(e['adGroupId']), set()) & set(variants)) if a in vinfo]
            v_price, v_be = max(adv) if adv else (price, be)
            cap5 = round(min(BID_MAX_GR5, v_price * cvr * v_be / 100), 2) if v_price else None
            if not cap5 or bid >= cap5 - 0.005:
                at_cap += 1
                continue
            new = round(min(bid * (1 + GR5_STEP), cap5), 2)
            if new < round(bid * 1.05, 2):
                at_cap += 1
                continue
            if kind == 'keyword':
                label = f"{e['keywordText']} [{e['matchType'].lower()}]"
            else:
                ae = next((x for x in e.get('expression') or [] if x.get('type') in ('ASIN_SAME_AS', 'ASIN_EXPANDED_FROM')), None)
                label = f"ASIN {str(ae['value']).upper()}"
                cm = comp_of(p).get(str(ae['value']).upper())
                if cm and (cm.get('brand') or cm.get('product_name')):
                    label += f" ({cm.get('brand') or cm.get('product_name')})"
            in_top10 = kind == 'keyword' and kw in {(r.get('keyword') or '').lower() for r in (p.get('ranks') or {}).get('rows', [])}
            gr5.append(((0 if in_top10 else 1), s7['impr'], {'type': f"{kind}_bid", 'entity_id': tid, 'campaign_id': str(e['campaignId']), 'label': label,
                        'campaign_name': cmp_['name'], 'old_value': round(bid, 2), 'new_value': new, 'rule': 'GR-5',
                        'priority': 'mittel' if in_top10 else 'niedrig',
                        'reason': (f"GR-5: läuft seit {since_live[8:10]}.{since_live[5:7]}., aber kaum ausgespielt – 7 T. {s7['impr']} Impressionen, "
                                   f"{s7['clicks']} Klicks → zu wenig Daten; Gebot +{round((new / bid - 1) * 100)} % "
                                   f"(Obergrenze {de(cap5, 2)} € = Ø Preis {de(v_price, 2)} € × Conversion {de(cvr * 100)} % × Gewinnschwelle {v_be:.0f} %)")}))
        gr5.sort(key=lambda x: (x[0], x[1]))
        lim = 3 if (tacos is not None and tacos > GR3_AD_SHARE) else GR5_MAX
        for i, (_, _, a) in enumerate(gr5[:lim], 1):
            a['id'] = f"{file_date}-{p['key']}-gr5{i}"
            if len(gr5) > lim:
                a['reason'] += f"; {len(gr5)} Kandidaten, die {lim} wichtigsten"
            p['actions'].append(a)
        if gr5 or at_cap:
            print(p['key'], 'GR-5:', min(len(gr5), lim), 'von', len(gr5), 'vorgeschlagen,', at_cap, 'schon an der Obergrenze')

        # --- 7 T. für die Kampagnen in der Ranking-Tabelle: ohne gestern (Attribution unvollständig),
        #     also die 7 Tage bis einschließlich vorgestern
        win7 = (d_(7), d_(1))
        if p.get('ranks'):
            p['ranks']['camp_window'] = win7
        for row in (p.get('ranks') or {}).get('rows', []):
            for cr in row.get('campaigns') or []:
                s7 = summarize(by_tid.get(str(cr.get('keyword_id')), []), win7)
                cr.update({'impr_7d': s7['impr'], 'ctr_7d': s7['ctr'], 'clicks_7d': s7['clicks'], 'cpc_7d': s7['cpc'],
                           'orders_7d': s7['orders'], 'spend_7d': s7['cost'], 'acos_7d': s7['acos'], 'tos_7d': s7['tos'],
                           'tos_last': summarize(by_tid.get(str(cr.get('keyword_id')), []), since['14'])['tos_last']})

        # --- Kampagnennamen änderbar (eine Aktion je Kampagne, die irgendwo im Artikel vorkommt)
        p['actions'] = [a for a in p['actions'] if a.get('type') != 'campaign_name']
        cids = set()
        for row in (p.get('ranks') or {}).get('rows', []):
            cids |= {cr['campaign_id'] for cr in row.get('campaigns') or []}
        for it in p['product_targets']['items']:
            cids |= {r['campaign_id'] for r in it['rows']}
        for per in lists.values():
            for grp in per.values():
                cids |= {x['campaign_id'] for x in grp if x['campaign_id']}
        cids |= auto_section(p, variants, all_camps, all_groups, all_pads, all_targets, by_tid, since, file_date)
        cids |= category_section(p, variants, all_camps, all_groups, all_pads, all_targets, by_tid, since, file_date)
        cmap = {}
        for cid in sorted(cids):
            cc = all_camps.get(cid)
            if not cc:
                continue
            aid = f"{file_date}-{p['key']}-cn{cid}"
            cmap[cid] = {'action_id': aid, 'state': cc['state'].lower()}
            p['actions'].append({'id': aid, 'inline': True, 'type': 'campaign_name', 'entity_id': cid, 'campaign_id': cid,
                                 'label': 'Kampagnenname', 'campaign_name': cc['name'], 'old_value': cc['name'], 'new_value': cc['name'],
                                 'reason': 'Kampagnenname im Tool korrigiert', 'priority': 'niedrig'})
        p['campaign_meta'] = cmap

    gr4(data, conf, all_camps, all_groups, all_pads, all_targets, file_date)
    fill_suggestions(c, tok, data, all_targets)
    fill_titles(data)
    json.dump(data, open(target_file, 'w'), ensure_ascii=False, indent=1)
    if idx:
        shutil.copy(target_file, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print('ok')


if __name__ == '__main__':
    main()
