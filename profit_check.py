#!/usr/bin/env python3
"""Profit-Check am Nachmittag (geplante Aufgabe 14:00): heutiger Stand je Artikel.

Werbekosten kommen direkt aus der Amazon Ads API (Report spAdvertisedProduct für heute, alle beworbenen ASINs),
weil Sellerboard die Werbekosten des laufenden Tages erst mit Stunden Verzug nachzieht. Alles andere
(Umsatz, Einheiten, USt, Wareneinsatz, Rabatte, Provision, FBA-Gebühr) kommt aus Sellerboard (heute bis jetzt).

Eingabe: tmp/sellerboard_today.json – vom Lauf über den Sellerboard-Connector geschrieben, Format wie tmp/sellerboard.json:
  {"fetched": "YYYY-MM-DD", "fields": [...], "periods": {"today": {"from": D, "to": D, "rows": {ASIN: [...]}}}}
Ausgabe: data/today.json = {"generated", "date", "products": {key: {...heute..., "variants": [...], "week": {...}}}}
  Gewinn heute = Sellerboard-Gewinn ohne Sellerboard-Werbung − Werbekosten laut Amazon.
  week = Kalenderwoche Mo…gestern (profit.w aus latest.json) + heute, Prognose bis Sonntag mit Tagesschnitt 14 T.

Aufruf: python3 profit_check.py            (Ads-Report holen + zusammenführen)
        python3 profit_check.py --no-ads   (nur zusammenführen, Werbekosten aus Sellerboard)
"""
import datetime, gzip, json, os, re, sys, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ads_daily  # cfg(), token(), req()
from sellerboard_merge import summed, metrics, FIELDS


def ads_today(day):
    c = ads_daily.cfg(); tok = ads_daily.token(c)
    body = {'name': f'profit-check-{day}-{int(time.time())}', 'startDate': day, 'endDate': day,
            'configuration': {'adProduct': 'SPONSORED_PRODUCTS', 'groupBy': ['advertiser'], 'reportTypeId': 'spAdvertisedProduct',
                              'timeUnit': 'SUMMARY', 'format': 'GZIP_JSON',
                              'columns': ['advertisedAsin', 'impressions', 'clicks', 'cost', 'purchases7d', 'sales7d']}}
    # Report-ID merken: ein zweiter Lauf am selben Tag fragt denselben Report weiter ab statt neu anzufordern
    rf = os.path.join(HERE, 'tmp', 'ads_today_report.json')
    saved = json.load(open(rf)) if os.path.exists(rf) else {}
    if saved.get('day') == day and time.time() - saved.get('ts', 0) < 3 * 3600:
        rid = saved['id']
    else:
        try:
            rid = ads_daily.req(c, tok, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
        except urllib.error.HTTPError as e:
            # 425 = gleicher Report schon angefordert; Amazon nennt dessen ID ("duplicate of : <id>")
            m = re.search(r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})', e.read().decode('utf-8', 'replace')) if e.code == 425 else None
            if not m:
                raise
            rid = m.group(1)
        json.dump({'day': day, 'id': rid, 'ts': time.time()}, open(rf, 'w'))
    t0 = time.time(); refreshed = False
    while True:  # bis 20 Minuten, danach Werbekosten aus Sellerboard (sonst wartet der Lauf zu lange)
        st = ads_daily.req(c, tok, 'GET', f'/reporting/reports/{rid}')
        if st['status'] == 'COMPLETED':
            break
        if st['status'] == 'FAILED':
            raise RuntimeError('Ads-Report fehlgeschlagen: ' + str(st.get('failureReason')))
        if time.time() - t0 > 20 * 60:
            raise RuntimeError('Amazon-Werbebericht für heute nach 20 Min. nicht fertig – Werbekosten aus Sellerboard')
        if not refreshed and time.time() - t0 > 25 * 60:
            tok = ads_daily.token(c); refreshed = True  # Zugriffstoken läuft nach ~60 Min. ab
        time.sleep(15)
    with urllib.request.urlopen(st['url'], timeout=60) as r:
        rows = json.loads(gzip.decompress(r.read()))
    out = {}
    for x in rows:
        d = out.setdefault(x['advertisedAsin'], {'cost': 0.0, 'clicks': 0, 'orders': 0, 'sales': 0.0})
        d['cost'] = round(d['cost'] + (x.get('cost') or 0), 2); d['clicks'] += x.get('clicks') or 0
        d['orders'] += x.get('purchases7d') or 0; d['sales'] = round(d['sales'] + (x.get('sales7d') or 0), 2)
    return out


def sb_today(day):
    """Sponsored Brands/Video-Kosten von heute je Artikel. Kampagne→Artikel aus data/sb_daily.json (Morgenlauf)."""
    mp = json.load(open(os.path.join(HERE, 'data', 'sb_daily.json'))).get('campaigns', {})
    c = ads_daily.cfg(); tok = ads_daily.token(c)
    body = {'name': f'profit-check-sb-{day}-{int(time.time())}', 'startDate': day, 'endDate': day,
            'configuration': {'adProduct': 'SPONSORED_BRANDS', 'groupBy': ['campaign'], 'reportTypeId': 'sbCampaigns',
                              'timeUnit': 'SUMMARY', 'format': 'GZIP_JSON',
                              'columns': ['campaignId', 'clicks', 'cost', 'purchases', 'sales']}}
    rid = ads_daily.req(c, tok, 'POST', '/reporting/reports', body, 'application/vnd.createasyncreportrequest.v3+json')['reportId']
    t0 = time.time()
    while True:
        if time.time() - t0 > 15 * 60:
            raise RuntimeError('SB-Bericht nach 15 Min. nicht fertig')
        try:
            st = ads_daily.req(c, tok, 'GET', f'/reporting/reports/{rid}')
        except Exception:
            tok = ads_daily.token(c); time.sleep(20); continue
        if st['status'] == 'COMPLETED':
            break
        if st['status'] == 'FAILED':
            raise RuntimeError('SB-Bericht fehlgeschlagen: ' + str(st.get('failureReason')))
        time.sleep(20)
    with urllib.request.urlopen(st['url'], timeout=60) as r:
        rows = json.loads(gzip.decompress(r.read()))
    out, unassigned = {}, 0.0
    for x in rows:
        k = (mp.get(str(x.get('campaignId'))) or {}).get('key')
        if not k:
            unassigned += x.get('cost') or 0; continue
        d = out.setdefault(k, {'cost': 0.0, 'clicks': 0, 'sales': 0.0})
        d['cost'] = round(d['cost'] + (x.get('cost') or 0), 2); d['clicks'] += x.get('clicks') or 0
        d['sales'] = round(d['sales'] + (x.get('sales') or 0), 2)
    return out, round(unassigned, 2)


def usage_today(rows):
    """Wie cron/usage_today.php (nur lesen): Stempel direkt nach einer Kampagnenänderung zählen nur, wenn es heute schon echten Verbrauch gab."""
    import day_bids
    now = datetime.datetime.now(__import__('zoneinfo').ZoneInfo('Europe/Berlin')); t0 = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    s = day_bids.server_state('usage_seen.json') or {}
    s = s if s.get('day') == now.date().isoformat() else {}
    iso = lambda x: datetime.datetime.fromisoformat(str(x)[:19] + '+00:00').timestamp(); out = {}
    for cid, (cost, ts, lu) in rows.items():
        t = iso(ts) if ts else 0
        if t < t0:
            continue
        u = lu / 1000 if isinstance(lu, (int, float)) else iso(lu) if lu else 0
        if cid not in (s.get('seen') or {}) and ((s.get('stale') or {}).get(cid) == ts or (u and -30 <= t - u <= 90)):
            continue
        out[cid] = cost
    rep = day_bids.server_state('ads_report.json') or {}   # Amazons Kostenbericht als Untergrenze (cron/ads_report.php)
    if rep.get('day') == now.date().isoformat():
        for cid, c in {**(rep.get('sb') or {}), **(rep.get('sp') or {})}.items():
            if cid in rows:
                out[cid] = max(c, out.get(cid, 0), rows[cid][0] if (rows[cid][1] or '') and iso(rows[cid][1]) >= t0 else 0)
    return out


def live_spend(conf):
    """Werbekosten heute in Echtzeit: Tagesbudget × Budget-Auslastung je aktiver Kampagne (SP + SB).
    SP-Kampagne → Artikel über die beworbenen ASINs (Mehrheit), SB → Artikel über data/sb_daily.json."""
    c = ads_daily.cfg(); tok = ads_daily.token(c)

    def call(path, body, media):
        h = {'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
             'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Content-Type': media, 'Accept': media}
        for t in range(5):
            try:
                with urllib.request.urlopen(urllib.request.Request(ads_daily.API + path, data=json.dumps(body).encode(), headers=h, method='POST'), timeout=60) as r:
                    return json.load(r)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 500, 502, 503) or t == 4:
                    raise
                time.sleep(3 * (t + 1))

    def lst(path, media, key, body):
        out, nt = [], None
        while True:
            b = dict({'maxResults': 1000}, **body)
            if nt:
                b['nextToken'] = nt
            r = call(path, b, media); out += r.get(key, []); nt = r.get('nextToken')
            if not nt:
                return out
    asin_key = {a: p['key'] for p in conf['products'] for a in [p['asin']] + list(p.get('variant_asins') or [])}
    # auch pausierte Kampagnen (heute vor dem Pausieren ausgegeben); nur Auslastung mit Stand von heute zählt
    camps = lst('/sp/campaigns/list', 'application/vnd.spCampaign.v3+json', 'campaigns', {'stateFilter': {'include': ['ENABLED', 'PAUSED']}, 'includeExtendedDataFields': True, 'maxResults': 500})
    bud = {str(x['campaignId']): x['budget']['budget'] for x in camps}
    lu = {str(x['campaignId']): (x.get('extendedData') or {}).get('lastUpdateDateTime') for x in camps}; rows, of = {}, {}
    votes = {}
    for a in lst('/sp/productAds/list', 'application/vnd.spProductAd.v3+json', 'productAds', {'stateFilter': {'include': ['ENABLED', 'PAUSED']}}):
        k = asin_key.get(a.get('asin'))
        if k:
            v = votes.setdefault(str(a['campaignId']), {}); v[k] = v.get(k, 0) + 1
    res = {'sp': {}, 'sb': {}, 'unassigned': 0.0, 'as_of': None}

    def add(kind, k, cost, ts):
        if k:
            res[kind][k] = round(res[kind].get(k, 0) + cost, 2)
        else:
            res['unassigned'] = round(res['unassigned'] + cost, 2)
        if ts and (not res['as_of'] or ts > res['as_of']):
            res['as_of'] = ts
    ids = list(bud)
    for i in range(0, len(ids), 100):
        for x in call('/sp/campaigns/budget/usage', {'campaignIds': ids[i:i + 100]}, 'application/vnd.spcampaignbudgetusage.v1+json').get('success', []):
            cid = str(x['campaignId']); v = votes.get(cid) or {}
            rows[cid] = (bud[cid] * x['budgetUsagePercent'] / 100, x.get('usageUpdatedTimestamp'), lu.get(cid)); of[cid] = ('sp', max(v, key=v.get) if v else None)
    mp = json.load(open(os.path.join(HERE, 'data', 'sb_daily.json'))).get('campaigns', {})
    sbc = lst('/sb/v4/campaigns/list', 'application/vnd.sbcampaignresource.v4+json', 'campaigns', {'stateFilter': {'include': ['ENABLED', 'PAUSED']}, 'maxResults': 100, 'includeExtendedDataFields': True})
    sbud = {str(x['campaignId']): x['budget'] for x in sbc}
    lu.update({str(x['campaignId']): (x.get('extendedData') or {}).get('lastUpdateDate') for x in sbc})
    sids = list(sbud)
    for i in range(0, len(sids), 100):
        for x in call('/sb/campaigns/budget/usage', {'campaignIds': sids[i:i + 100]}, 'application/vnd.sbcampaignbudgetusage.v1+json').get('success', []):
            cid = str(x['campaignId'])
            rows[cid] = (sbud[cid] * x['budgetUsagePercent'] / 100, x.get('usageUpdatedTimestamp'), lu.get(cid)); of[cid] = ('sb', (mp.get(cid) or {}).get('key'))
    for cid, v in usage_today(rows).items():   # ohne alte, neu gestempelte Werte
        add(*of[cid], v, rows[cid][1])
    return res


def main():
    src = os.path.join(HERE, 'tmp', 'sellerboard_today.json')
    sb = json.load(open(src))
    per = sb['periods']['today']; day = per['to']
    fl = sb.get('fields') or FIELDS
    ads, ads_err = None, None
    if '--reports' in sys.argv:
        try:
            ads = ads_today(day)
        except Exception as e:  # Sellerboard-Werte trotzdem zeigen
            ads_err = str(e)
    sbt, sb_unassigned, sb_err = {}, 0.0, None
    if ads is not None:
        try:
            sbt, sb_unassigned = sb_today(day)
        except Exception as e:
            sb_err = str(e)
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    latest = json.load(open(os.path.join(HERE, 'data', 'latest.json')))
    lp = {p['key']: p for p in latest['products']}
    res = {}
    for pc in conf['products']:
        labels = pc.get('variant_labels') or []
        variants = [(pc['asin'], '1er')] + [(a, labels[i] if i < len(labels) else a) for i, a in enumerate(pc.get('variant_asins') or [])]

        def calc(asins):
            s = summed(per['rows'], asins, fl)
            sb_ads = s['ads']
            amz = sum((ads or {}).get(a, {}).get('cost', 0) for a in asins) if ads is not None else None
            if amz is not None:
                s['ads'] = -amz
            m = metrics(s)
            m['ads_sellerboard'] = round(sb_ads, 2)
            m['ads_amazon'] = round(-amz, 2) if amz is not None else None
            m['ad_clicks'] = sum((ads or {}).get(a, {}).get('clicks', 0) for a in asins) if ads is not None else None
            m['ad_sales'] = round(sum((ads or {}).get(a, {}).get('sales', 0) for a in asins), 2) if ads is not None else None
            return m

        m = calc([a for a, _ in variants])
        # Sponsored Brands/Video gehören zum Artikel, nicht zu einer Variante → nur in der Artikelsumme
        sbx = sbt.get(pc['key'])
        if sbx and m.get('ads_amazon') is not None:
            m['ads_sb'] = -sbx['cost']
            m['ads_sp'] = m['ads_amazon']
            m['ads_amazon'] = round(m['ads_amazon'] - sbx['cost'], 2)
            m['net'] = round(m['net'] - sbx['cost'], 2)
            if m.get('sales'):
                m['margin'] = round(m['net'] / m['sales'] * 100, 1)
                m['tacos'] = round(abs(m['ads_amazon']) / m['sales'] * 100, 1)
            if m.get('units'):
                m['net_per_unit'] = round(m['net'] / m['units'], 2)
            if m.get('ad_sales') is not None:
                m['ad_sales'] = round(m['ad_sales'] + sbx['sales'], 2)
            if m.get('ad_clicks') is not None:
                m['ad_clicks'] += sbx['clicks']
        m['variants'] = [dict(calc([a]), asin=a, label=l) for a, l in variants]
        # Woche: Mo…gestern aus dem Morgenlauf + heute
        p = lp.get(pc['key']) or {}
        pf = p.get('profit') or {}
        w, p14 = pf.get('w'), pf.get('14')
        d = datetime.date.fromisoformat(day)
        mon = d - datetime.timedelta(days=d.weekday())
        rest = 6 - d.weekday()  # volle Tage nach heute bis Sonntag
        week = None
        if w and w.get('from') == mon.isoformat():
            wnet, wsales = w['net'], w['sales']
        elif d.weekday() == 0:  # Montag: Woche beginnt heute
            wnet, wsales = 0.0, 0.0
        else:
            wnet = wsales = None
        if wnet is not None:
            week = {'from': mon.isoformat(), 'to': day, 'net': round(wnet + m['net'], 2), 'sales': round(wsales + m['sales'], 2)}
            if p14:
                # heute ist erst teilweise vorbei: Rest des Tages nicht hochrechnen, nur volle Resttage mit Tagesschnitt 14 T.
                week['fc_net'] = round(week['net'] + p14['net'] / 14 * rest, 2)
                week['fc_sales'] = round(week['sales'] + p14['sales'] / 14 * rest, 2)
                week['rest_days'] = rest
        m['week'] = week
        res[pc['key']] = m
    live, live_err = None, None
    try:
        live = live_spend(conf)
    except Exception as e:
        live_err = 'Echtzeit-Werbekosten: ' + str(e)
    if live:
        for k, m in res.items():
            cost = live['sp'].get(k, 0) + live['sb'].get(k, 0)
            old = abs(m['ads_amazon']) if m.get('ads_amazon') is not None else abs(m.get('ads_sellerboard') or 0)
            m['net'] = round(m['net'] + old - cost, 2)
            m['ads_amazon'] = -round(cost, 2); m['ads_sp'] = -round(live['sp'].get(k, 0), 2); m['ads_sb'] = -round(live['sb'].get(k, 0), 2)
            if m.get('sales'):
                m['margin'] = round(m['net'] / m['sales'] * 100, 1); m['tacos'] = round(cost / m['sales'] * 100, 1)
            if m.get('units'):
                m['net_per_unit'] = round(m['net'] / m['units'], 2)
            wk = m.get('week')
            if wk:
                wk['net'] = round(wk['net'] + old - cost, 2)
                if 'fc_net' in wk:
                    wk['fc_net'] = round(wk['fc_net'] + old - cost, 2)
        sb_unassigned = live['unassigned']
        ads = ads or {}
    as_of = None
    if live and live.get('as_of'):
        as_of = datetime.datetime.fromisoformat(live['as_of'].replace('Z', '+00:00')).astimezone().strftime('%H:%M')
    out = {'generated': datetime.datetime.now().strftime('%d.%m.%Y %H:%M'), 'date': day,
           'ads_source': 'Amazon Budget-Auslastung (Echtzeit, SP + SB)' if live else (('Amazon Ads API (SP + SB)' if not sb_err else 'Amazon Ads API (nur SP)') if ads is not None else 'Sellerboard'),
           'ads_as_of': as_of, 'ads_error': live_err or ads_err or sb_err, 'sb_unassigned': sb_unassigned, 'products': res}
    json.dump(out, open(os.path.join(HERE, 'data', 'today.json'), 'w'), ensure_ascii=False, indent=1)
    for k, m in res.items():
        wk = m['week'] or {}
        print(f"{k}: Umsatz {m['sales']} € · Einheiten {m['units']} · Werbung Amazon {m['ads_amazon']} € (davon SB {m.get('ads_sb', 0)} €) (Sellerboard {m['ads_sellerboard']} €) · Gewinn {m['net']} € · Woche Gewinn {wk.get('net')} € → Prognose Gewinn bis So {wk.get('fc_net')} €")
    ts = sum(m.get('sales') or 0 for m in res.values())
    ta = sum(abs(m['ads_amazon'] if m.get('ads_amazon') is not None else (m.get('ads_sellerboard') or 0)) for m in res.values()) + abs(sb_unassigned or 0)
    if ts:
        pct = ta / ts * 100
        print(f"WERBEANTEIL HEUTE (alle Artikel): {pct:.1f} % = {ta:.2f} € Werbung von {ts:.2f} € Umsatz · Grenze 20 % → {'ÜBER der Grenze' if pct > 20 else 'unter der Grenze'}")
    if ads_err:
        print('Werbekosten aus Sellerboard, Ads-API-Fehler:', ads_err)
    print('ok')


if __name__ == '__main__':
    main()
