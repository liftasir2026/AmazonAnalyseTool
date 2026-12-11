"""Sponsored-Products-Leistung je Artikel direkt aus der Amazon Ads API (ersetzt Scale Insights
get_keyword_performance, get_target_performance, get_search_term_performance und get_campaign_settings).

Je Artikel (alle Anzeigengruppen, die eine ASIN des Artikels bewerben – asin + variant_asins):
  targets:  alle Keywords und Targets (auch pausierte) mit id, kind (keyword|target), text, match, state,
            bid, campaign, campaign_id, campaign_state, ad_group_id und Leistung p["14"|"7"|"1"]
            = {impr, clicks, cost, orders, sales, cpc, ctr, acos, cvr, tos} (Bestellungen/Umsatz 7 Tage nach Klick)
  search_terms: Suchbegriffe der letzten 30 Tage: term, keyword_id, targeting, match, campaign_id, ad_group_id,
            clicks, cost, orders, sales, acos, cpc (eine Zeile je Suchbegriff und Quelle)
  campaigns: id, name, state, budget, portfolio_id, tos (Top-of-Search-Aufschlag %), strategy
Schreibt tmp/ads_perf.json. Zeiträume enden gestern: "14" = letzte 14 Tage, "7" = letzte 7, "1" = gestern.
Aufruf: python3 ads_perf.py   (Zugangsdaten wie ads_daily.py; dauert 2–10 Minuten, zwei Amazon-Berichte)
"""
import datetime, gzip, json, os, re, sys, time, urllib.error, urllib.request

import ads_daily as A
from targets_enrich import M, lst, summarize

HERE = os.path.dirname(os.path.abspath(__file__))


def report(c, tok, name, rtype, group_by, cols, start, end, unit):
    body = {'name': f'analyse-{name}-{start}-{end}-{int(time.time())}', 'startDate': start.isoformat(), 'endDate': end.isoformat(),
            'configuration': {'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': group_by, 'reportTypeId': rtype,
                              'timeUnit': unit, 'format': 'GZIP_JSON', 'columns': cols}}
    try:
        rid = A.req(c, tok, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
    except urllib.error.HTTPError as e:
        txt = e.read().decode('utf-8', 'replace')
        m = re.search(r'duplicate of\s*:?\s*([0-9a-f-]{36})', txt, re.I)
        if e.code != 425 or not m:
            raise
        rid = m.group(1)
    return rid


def wait(c, tok, rid):
    for _ in range(120):
        st = A.req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            with urllib.request.urlopen(st['url'], timeout=120) as r:
                return json.loads(gzip.decompress(r.read()))
        if st['status'] == 'FAILED':
            sys.exit('Bericht fehlgeschlagen: ' + str(st.get('failureReason')))
        time.sleep(10)
    sys.exit('Bericht nicht rechtzeitig fertig')


def main():
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    prods = conf['products'] if isinstance(conf, dict) else conf
    asin_key = {a: p['key'] for p in prods for a in [p['asin']] + list(p.get('variant_asins') or []) if a}

    c = A.cfg()
    tok = A.token(c)
    y = datetime.date.today() - datetime.timedelta(days=1)
    s14, s7, s30 = y - datetime.timedelta(days=13), y - datetime.timedelta(days=6), y - datetime.timedelta(days=29)

    # beide Berichte gleichzeitig anfordern
    r_t = report(c, tok, 'targeting', 'spTargeting', ['targeting'],
                 ['date', 'keywordId', 'targeting', 'keywordType', 'matchType', 'campaignId', 'adGroupId', 'impressions',
                  'clicks', 'cost', 'purchases7d', 'sales7d', 'topOfSearchImpressionShare'], s14, y, 'DAILY')
    r_s = report(c, tok, 'searchterm', 'spSearchTerm', ['searchTerm'],
                 ['searchTerm', 'keywordId', 'targeting', 'matchType', 'campaignId', 'adGroupId', 'clicks', 'cost',
                  'purchases7d', 'sales7d'], s30, y, 'SUMMARY')

    EP = {'stateFilter': {'include': ['ENABLED', 'PAUSED']}}
    camps = {str(x['campaignId']): x for x in lst(c, tok, '/sp/campaigns/list', 'campaign', 'campaigns', EP)}
    groups = {str(x['adGroupId']): x for x in lst(c, tok, '/sp/adGroups/list', 'adgroup', 'adGroups', EP)}
    group_key = {}
    for pa in lst(c, tok, '/sp/productAds/list', 'productad', 'productAds', EP):
        k = asin_key.get(pa.get('asin'))
        if k:
            group_key.setdefault(str(pa['adGroupId']), set()).add(k)
    kws = lst(c, tok, '/sp/keywords/list', 'keyword', 'keywords', EP)
    tgs = lst(c, tok, '/sp/targets/list', 'target', 'targetingClauses', EP)

    rows_t = wait(c, tok, r_t)
    rows_s = wait(c, tok, r_s)
    by_id = {}
    for x in rows_t:
        by_id.setdefault(str(x.get('keywordId')), []).append(x)

    def gbid(gid):
        return (groups.get(gid) or {}).get('defaultBid')

    out = {p['key']: {'targets': [], 'search_terms': [], 'campaigns': {}} for p in prods}

    def camp_info(cid):
        cp = camps.get(cid) or {}
        tos = next((a.get('percentage') for a in ((cp.get('dynamicBidding') or {}).get('placementBidding') or [])
                    if a.get('placement') == 'PLACEMENT_TOP'), 0)
        return {'id': cid, 'name': cp.get('name'), 'state': (cp.get('state') or '').lower(), 'budget': (cp.get('budget') or {}).get('budget'),
                'portfolio_id': cp.get('portfolioId'), 'tos': tos, 'strategy': (cp.get('dynamicBidding') or {}).get('strategy')}

    for kind, items in (('keyword', kws), ('target', tgs)):
        for it in items:
            gid, cid = str(it['adGroupId']), str(it['campaignId'])
            iid = str(it.get('keywordId') or it.get('targetId'))
            rows = by_id.get(iid, [])
            text = it.get('keywordText') if kind == 'keyword' else ' '.join(
                f"{e.get('type')}={e.get('value')}" if e.get('value') else e.get('type', '') for e in it.get('expression') or [])
            row = {'id': iid, 'kind': kind, 'text': text, 'match': (it.get('matchType') or ('auto' if it.get('expressionType') == 'AUTO' else 'manual')).lower(),
                   'state': (it.get('state') or '').lower(), 'bid': it.get('bid') if it.get('bid') is not None else gbid(gid),
                   'campaign': (camps.get(cid) or {}).get('name'), 'campaign_id': cid,
                   'campaign_state': (camps.get(cid) or {}).get('state', '').lower(), 'ad_group_id': gid,
                   'p': {'14': summarize(rows, s14.isoformat()), '7': summarize(rows, s7.isoformat()), '1': summarize(rows, y.isoformat())}}
            for k in group_key.get(gid, ()):
                out[k]['targets'].append(row)
                out[k]['campaigns'].setdefault(cid, camp_info(cid))

    for x in rows_s:
        gid = str(x.get('adGroupId'))
        cost, sales, clicks = x.get('cost') or 0, x.get('sales7d') or 0, x.get('clicks') or 0
        st = {'term': (x.get('searchTerm') or '').lower(), 'keyword_id': str(x.get('keywordId')), 'targeting': x.get('targeting'),
              'match': (x.get('matchType') or '').lower(), 'campaign_id': str(x.get('campaignId')), 'ad_group_id': gid,
              'campaign': (camps.get(str(x.get('campaignId'))) or {}).get('name'),
              'clicks': clicks, 'cost': round(cost, 2), 'orders': x.get('purchases7d') or 0, 'sales': round(sales, 2),
              'acos': round(cost / sales * 100, 1) if sales else None, 'cpc': round(cost / clicks, 2) if clicks else None}
        for k in group_key.get(gid, ()):
            out[k]['search_terms'].append(st)

    for v in out.values():
        v['campaigns'] = list(v['campaigns'].values())
        v['targets'].sort(key=lambda r: -(r['p']['14']['cost'] or 0))
        v['search_terms'].sort(key=lambda r: (-r['orders'], -r['cost']))
    res = {'fetched': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
           'periods': {'14': [s14.isoformat(), y.isoformat()], '7': [s7.isoformat(), y.isoformat()], '1': [y.isoformat()] * 2,
                       'search_terms': [s30.isoformat(), y.isoformat()]}, 'products': out}
    os.makedirs(os.path.join(HERE, 'tmp'), exist_ok=True)
    json.dump(res, open(os.path.join(HERE, 'tmp', 'ads_perf.json'), 'w'), ensure_ascii=False)
    for k, v in out.items():
        t14 = [r['p']['14'] for r in v['targets']]
        cost = round(sum(t['cost'] for t in t14), 2); sales = round(sum(t['sales'] for t in t14), 2)
        print(f'  {k:10} {len(v["targets"])} Keywords/Targets, {len(v["search_terms"])} Suchbegriffe, {len(v["campaigns"])} Kampagnen | '
              f'14 T.: Kosten {cost} €, Umsatz {sales} €, ACOS {round(cost / sales * 100, 1) if sales else "-"} %')


if __name__ == '__main__':
    main()
