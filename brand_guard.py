#!/usr/bin/env python3
"""Marken-Wächter: Suchbegriffe ohne Markennamen in Marken-Kampagnen (Lif, 18.12.2026).

Marken-Kampagnen (Name enthält PROTECT und ONELIQIT, Keyword-Targeting) sollen nur bei Suchen mit
oneliqit/oneliquid/oneliquit/one liqit/one liquid ausgespielt werden. Jeder Suchbegriff der letzten
30 Tage (tmp/ads_perf.json) ohne eine dieser Schreibweisen wird als bestätigbare Aktion
„add_negative“ (negativ exakt auf Kampagnenebene) angelegt. Schon negierte Begriffe werden übersprungen.
Läuft nach ads_perf.py und rank_watch.py, vor dem Upload.
"""
import json, os, re, shutil
import ads_daily as A
import targets_enrich as T
from targets_enrich import lst
T.M.setdefault('campaignNegativeKeyword', 'application/vnd.spCampaignNegativeKeyword.v3+json')

HERE = os.path.dirname(os.path.abspath(__file__))
BRAND = re.compile(r'one\s*li[qk]u?i[td]|oneliq|one\s*liq', re.I)
NEG_MEDIA = 'application/vnd.spCampaignNegativeKeyword.v3+json'


def is_brand_campaign(name):
    n = (name or '').upper()
    return 'PROTECT' in n and 'ONELIQIT' in n and '_PT_' not in n and 'PDP' not in n


def main():
    target = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target))
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    today = idx[-1] if idx else data.get('generated_at', '')[:10]
    perf = json.load(open(os.path.join(HERE, 'tmp', 'ads_perf.json')))['products']
    cands, seen = {}, set()   # gemeinsame Marken-Kampagne (mehrere Artikel): Suchbegriff nur beim ersten Artikel vorschlagen
    for p in data['products']:
        for st in (perf.get(p['key']) or {}).get('search_terms', []):
            t = (st.get('term') or '').strip().lower()
            if not t or re.fullmatch(r'b0[a-z0-9]{8}', t) or BRAND.search(t) or not is_brand_campaign(st.get('campaign')):
                continue
            if (st['campaign_id'], t) in seen:
                continue
            seen.add((st['campaign_id'], t))
            cands.setdefault(p['key'], {})[(st['campaign_id'], t)] = st
    have = set()
    cids = sorted({cid for v in cands.values() for cid, _ in v})
    if cids:
        c = A.cfg(); tok = A.token(c)
        for n in lst(c, tok, '/sp/campaignNegativeKeywords/list', 'campaignNegativeKeyword', 'campaignNegativeKeywords',
                     {'campaignIdFilter': {'include': cids}, 'stateFilter': {'include': ['ENABLED']}}):
            have.add((str(n['campaignId']), n['keywordText'].lower()))
    total = 0
    for p in data['products']:
        p['actions'] = [a for a in p.get('actions', []) if a.get('rule') != 'MARKE']
        items = sorted(((k, st) for k, st in (cands.get(p['key']) or {}).items() if k not in have),
                       key=lambda x: -(x[1].get('cost') or 0))
        for n, ((cid, t), st) in enumerate(items[:15], 1):
            p['actions'].append({'id': f"{today}-{p['key']}-mg{n}", 'type': 'add_negative', 'rule': 'MARKE',
                                 'campaign_id': cid, 'campaign_name': st.get('campaign'), 'keyword_text': t,
                                 'label': t, 'old_value': None, 'new_value': 'negativ exakt',
                                 'stats': {'clicks': st.get('clicks'), 'cost': st.get('cost'), 'orders': st.get('orders'), 'acos': st.get('acos')},
                                 'reason': f"Marken-Kampagne lief auf „{t}“ ohne Markennamen ({st.get('clicks') or 0} Klicks, "
                                           f"{st.get('cost') or 0:.2f} € in 30 T.) – als negativ exakt eintragen, damit sie nur bei Markensuche läuft.",
                                 'priority': 'mittel'})
            total += 1
    json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print(f'Marken-Wächter: {total} Suchbegriffe ohne Marke als Aktion angelegt')


if __name__ == '__main__':
    main()
