#!/usr/bin/env python3
"""Gewinndaten aus Sellerboard in die Tagesdatei übernehmen.

Eingabe: tmp/sellerboard.json (vom täglichen Lauf über den Sellerboard-Connector geschrieben)
  {"fetched": "YYYY-MM-DD", "fields": ["sales","units","ads","vat","cogs","promo","commission","fba_fee","net_sb"],
   "periods": {"14"|"7"|"1"|"2"|"3": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "rows": {ASIN: [...]}}}}
  sales=Sales, units=Units, ads=Advertising, vat=VAT, cogs=SalesCosts (Wareneinsatz der verkauften Einheiten),
  promo=PromotionValue, commission/fba_fee = AmazonFeeDetails "Commission" / "FBAPerUnitFulfillmentFee", net_sb=NetProfit.
  Beträge wie Sellerboard sie liefert (Kosten negativ, Umsatz brutto inkl. USt). Mehrere SKUs je ASIN vorher addieren.
  Fehlt eine ASIN in einem Zeitraum, zählt sie als 0.

Gewinn = operativer Stückgewinn: Umsatz − USt − Wareneinsatz − Rabatte − Verkaufsprovision − FBA-Versandgebühr − Werbung.
  NICHT enthalten (stehen nur als Differenz "nicht berücksichtigt" daneben): Erstattungen/Retouren, Lager- und Langzeitlagergebühren,
  Entsorgung, Multichannel-Versand, Amazon-Erstattungen (verloren/beschädigt/Einlagerung), Clawbacks, sonstige Kosten.

Ausgabe: products[].profit = {period: {...}} in data/latest.json und der Datei des letzten Tages.
  Gewinnschwelle-ACOS = Gewinn vor Werbung / Umsatz (brutto), also der ACOS, bei dem der Nettogewinn 0 wäre.
"""
import datetime, json, os, shutil, sys

HERE = os.path.dirname(os.path.abspath(__file__))
FIELDS = ['sales', 'units', 'ads', 'vat', 'cogs', 'promo', 'commission', 'fba_fee', 'net_sb']


def summed(rows, asins, fields):
    s = dict.fromkeys(FIELDS, 0.0)
    for a in asins:
        for k, v in zip(fields, rows.get(a) or []):
            if k in s:
                s[k] += v or 0
    return s


def metrics(s):
    sales = s['sales']
    out = {k: round(v, 2) for k, v in s.items()}
    out['units'] = int(round(s['units']))
    net = s['sales'] + s['vat'] + s['cogs'] + s['promo'] + s['commission'] + s['fba_fee'] + s['ads']
    out['fees'] = round(s['commission'] + s['fba_fee'], 2)
    out['net'] = round(net, 2)
    out['excluded'] = round(s['net_sb'] - net, 2) or 0.0                        # Erstattungen, Lager, MCF, Amazon-Erstattungen …
    out['before_ads'] = round(net - s['ads'], 2)                          # Werbekosten sind negativ
    out['margin'] = round(net / sales * 100, 1) if sales else None
    out['roi'] = round(net / -s['cogs'] * 100, 1) if s['cogs'] < 0 else None
    out['be_acos'] = round(out['before_ads'] / sales * 100, 1) if sales else None
    out['tacos'] = round(abs(s['ads']) / sales * 100, 1) if sales else None
    out['net_per_unit'] = round(net / s['units'], 2) if s['units'] else None
    return out


def unit_costs(sb, conf):
    """Sätze je ASIN aus Sellerboard 14 T. für den Server-Profit-Check (profit_live.php):
    Preis/Stück, USt-, Rabatt- und Provisionsanteil am Umsatz, FBA-Gebühr und Wareneinsatz je Stück.
    ASINs ohne Verkäufe in 14 T. bekommen die Sätze ihres Artikels (Preis bleibt offen)."""
    per = sb['periods'].get('14')
    if not per:
        return None
    fl = sb.get('fields') or FIELDS

    def rates(s):
        if not s['units'] or not s['sales']:
            return None
        return {'price': round(s['sales'] / s['units'], 2), 'vat_rate': round(-s['vat'] / s['sales'], 4),
                'promo_rate': round(-s['promo'] / s['sales'], 4), 'comm_rate': round(-s['commission'] / s['sales'], 4),
                'fba_unit': round(-s['fba_fee'] / s['units'], 2), 'cogs_unit': round(-s['cogs'] / s['units'], 2)}
    out = {'generated': datetime.datetime.now().strftime('%d.%m.%Y %H:%M'), 'from': per['from'], 'to': per['to'], 'products': {}, 'asins': {}}
    for pc in conf['products']:
        labels = pc.get('variant_labels') or []
        variants = [(pc['asin'], '1er')] + [(a, labels[i] if i < len(labels) else a) for i, a in enumerate(pc.get('variant_asins') or [])]
        out['products'][pc['key']] = {'name': pc.get('name') or pc['key'], 'asins': [[a, l] for a, l in variants]}
        prod = rates(summed(per['rows'], [a for a, _ in variants], fl))
        for a, _ in variants:
            r = rates(summed(per['rows'], [a], fl))
            if r is None and prod:
                r = dict(prod, price=None)
            if r:
                out['asins'][a] = r
    return out


def main():
    src = os.path.join(HERE, 'tmp', 'sellerboard.json')
    if not os.path.exists(src):
        sys.exit('tmp/sellerboard.json fehlt')
    sb = json.load(open(src))
    if sb.get('fetched') != datetime.date.today().isoformat() and '--force' not in sys.argv:
        sys.exit(f"tmp/sellerboard.json ist vom {sb.get('fetched')}, nicht von heute – übersprungen")
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    target = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target))
    warn = []
    for p in data['products']:
        pc = next((x for x in conf['products'] if x['key'] == p['key']), None)
        if not pc:
            continue
        labels = pc.get('variant_labels') or []
        variants = [(pc['asin'], '1er')] + [(a, labels[i] if i < len(labels) else a) for i, a in enumerate(pc.get('variant_asins') or [])]
        pd = p.get('period_dates') or {}
        prof = {}
        for key, per in sb['periods'].items():
            want = pd.get(key)
            if want and [per['from'], per['to']] != list(want):
                warn.append(f"{p['key']} {key}: Sellerboard {per['from']}–{per['to']}, Tool {want[0]}–{want[1]}")
            fl = sb.get('fields') or FIELDS
            m = metrics(summed(per['rows'], [a for a, _ in variants], fl))
            m['from'], m['to'] = per['from'], per['to']
            m['variants'] = [dict(metrics(summed(per['rows'], [a], fl)), asin=a, label=l) for a, l in variants]
            prof[key] = m
        p['profit'] = prof
        # Gewinnschwelle laut Sellerboard (14 T., alle Varianten) – nur bei genug Umsatz
        q = prof.get('14') or {}
        if 'break_even_acos_si' not in p:
            p['break_even_acos_si'] = p.get('break_even_acos')
        if q.get('be_acos') is not None and q['sales'] >= 300 and 5 <= q['be_acos'] <= 80:
            p['break_even_acos'] = round(q['be_acos'])
            p['break_even_source'] = 'Sellerboard 14 T.'
        else:
            p['break_even_acos'] = p['break_even_acos_si']
            p['break_even_source'] = 'Scale Insights/Annahme'
        p['profit_fetched'] = sb.get('fetched')
    json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
    uc = unit_costs(sb, conf)
    if uc:
        json.dump(uc, open(os.path.join(HERE, 'data', 'unit_costs.json'), 'w'), ensure_ascii=False, indent=1)
    for w in warn:
        print('Zeitraum weicht ab:', w)
    for p in data['products']:
        q = (p.get('profit') or {}).get('7')
        if q:
            print(f"{p['key']}: Gewinnschwelle {p['break_even_acos']} % ({p['break_even_source']}) ·", end=' ')
            print(f"7 T. Umsatz {q['sales']} € · Gewinn {q['net']} € · Marge {q['margin']} % · Gewinnschwelle-ACOS {q['be_acos']} %")
    print('ok')


if __name__ == '__main__':
    main()
