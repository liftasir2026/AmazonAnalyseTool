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

from ads_daily import cfg, token, req

HERE = os.path.dirname(os.path.abspath(__file__))
M = {'campaign': 'application/vnd.spCampaign.v3+json', 'adgroup': 'application/vnd.spAdGroup.v3+json',
     'target': 'application/vnd.spTargetingClause.v3+json', 'keyword': 'application/vnd.spKeyword.v3+json', 'productad': 'application/vnd.spProductAd.v3+json'}


TITLES = os.path.join(HERE, 'data', 'asin_titles.json')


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
            return out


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
    for _ in range(90):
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


def titles_only():
    f = os.path.join(HERE, 'data', 'latest.json'); data = json.load(open(f))
    fill_titles(data)
    json.dump(data, open(f, 'w'), ensure_ascii=False, indent=1)
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    if idx:
        shutil.copy(f, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print('ok titles')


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
    all_pads = {}
    for pa in lst(c, tok, '/sp/productAds/list', 'productad', 'productAds', EP):
        all_pads.setdefault(str(pa['adGroupId']), set()).add(pa.get('asin'))
    all_targets = lst(c, tok, '/sp/targets/list', 'target', 'targetingClauses', EP)
    all_kws = lst(c, tok, '/sp/keywords/list', 'keyword', 'keywords', EP)
    camps = {k: v for k, v in all_camps.items() if v['state'] == 'ENABLED'}
    groups = {k: v for k, v in all_groups.items() if v['state'] == 'ENABLED'}
    pads = all_pads
    targets = [t for t in all_targets if t['state'] == 'ENABLED']
    entities = {str(t['targetId']): ('target', t) for t in all_targets}
    entities.update({str(k['keywordId']): ('keyword', k) for k in all_kws})
    rep = report(c, tok, start, end)
    json.dump(rep, open(os.path.join(HERE, 'tmp', 'sp_targeting.json'), 'w'))
    by_tid = {}
    for x in rep:
        by_tid.setdefault(str(x.get('keywordId')), []).append(x)

    for p in data['products']:
        pc = next((x for x in conf['products'] if x['key'] == p['key']), None)
        if not pc:
            continue
        labels = pc.get('variant_labels', [])
        variants = {pc['asin']: '1er'}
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
                               'bid': round(float(bid), 2), 'action_id': aid, 'p': {k: summarize(rows, v) for k, v in since.items()}})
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
            out = {}
            for nm, grp in (('good', good), ('bad', bad)):
                res = []
                for tid, ent, rows, ours, s_ in sorted(grp, key=key_)[:10]:
                    r0 = rows[0]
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

    fill_titles(data)
    json.dump(data, open(target_file, 'w'), ensure_ascii=False, indent=1)
    if idx:
        shutil.copy(target_file, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print('ok')


if __name__ == '__main__':
    main()
