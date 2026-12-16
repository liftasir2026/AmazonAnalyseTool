"""Aktive SP-Anzeigengruppen ohne Nachtregel finden und als bestätigbare Aktionen (Typ nightrule_group) anlegen.

Zuordnung über das Portfolio der Kampagne (config.json portfolio_id → erste Regel mit diesem Artikel-Schlüssel;
Kamin 2er teilt das Kamin-Portfolio → Regel „kamin“). Gruppen in fremden Portfolios werden nur als Hinweis gemeldet.
Aufruf (Tageslauf, nach targets_enrich.py): python3 nightrule_missing.py
"""
import json, os, datetime
import ads_daily as A
import targets_enrich as T

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    conf = json.load(open(os.path.join(HERE, 'config.json')))
    nr = None
    if os.getenv('ANALYSE_SYNC_TOKEN'):  # Serverstand (im Tool per Knopf ergänzte Gruppen), sonst Repo-Kopie
        try:
            import sync_down
            b = sync_down.get('f=cron/nightrule_config.json')
            nr = json.loads(b) if b else None
        except Exception as e:
            print('Server-Konfiguration nicht lesbar, nehme Repo-Kopie:', e)
    if not nr:
        nr = json.load(open(os.path.join(HERE, 'cron', 'nightrule_config.json')))
    have = {str(g) for r in nr['rules'].values() for g in r.get('sp_ad_groups') or []}
    pf = {}
    for p in conf['products']:
        if p.get('portfolio_id') and p['key'] in nr['rules']:
            pf.setdefault(str(p['portfolio_id']), p['key'])
    c = A.cfg(); tok = A.token(c)
    camps = {str(x['campaignId']): x for x in T.lst(c, tok, '/sp/campaigns/list', 'campaign', 'campaigns', {'stateFilter': {'include': ['ENABLED']}})}
    ids = list(camps); ags = []
    for i in range(0, len(ids), 100):
        ags += T.lst(c, tok, '/sp/adGroups/list', 'adgroup', 'adGroups', {'campaignIdFilter': {'include': ids[i:i + 100]}, 'stateFilter': {'include': ['ENABLED']}})
    miss, foreign = {}, []
    for a in ags:
        g = str(a['adGroupId'])
        if g in have:
            continue
        cp = camps[str(a['campaignId'])]; key = pf.get(str(cp.get('portfolioId')))
        (miss.setdefault(key, []) if key else foreign).append((g, cp['name'], a['name'], str(a['campaignId'])))
    lp = os.path.join(HERE, 'data', 'latest.json'); d = json.load(open(lp))
    day = datetime.date.today().isoformat(); n = 0
    byk = {p['key']: p for p in d['products']}
    for key, rows in miss.items():
        p = byk.get(key)
        if not p:
            continue
        p['actions'] = [x for x in p.get('actions') or [] if x.get('type') != 'nightrule_group']
        for i, (g, cn, an, cid) in enumerate(rows, 1):
            p['actions'].append({'id': f'{day}-{key}-nr{i}', 'type': 'nightrule_group', 'entity_id': g, 'campaign_id': cid,
                'campaign_name': cn, 'label': cn if an == cn else f'{cn} / {an}', 'old_value': '', 'new_value': key,
                'priority': 'mittel', 'rule': 'Nachtregel',
                'reason': f'Aktive SP-Anzeigengruppe ohne Nachtregel – in die Regel „{nr["rules"][key]["name"]}“ aufnehmen (nachts {nr["rules"][key].get("pct")} % bzw. laut Einstellung im Tab Nachtregel).'})
            n += 1
    json.dump(d, open(lp, 'w'), ensure_ascii=False, separators=(',', ':'))
    df = os.path.join(HERE, 'data', f'{day}.json')
    if os.path.exists(df):
        dd = json.load(open(df))
        for p in dd['products']:
            if p['key'] in byk:
                p['actions'] = byk[p['key']].get('actions', p.get('actions'))
        json.dump(dd, open(df, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(f'Nachtregel: {n} Aktionen angelegt', {k: len(v) for k, v in miss.items()})
    if foreign:
        print('ohne Artikel-Portfolio (nicht angelegt):', '; '.join(f'{cn} ({g})' for g, cn, _, _ in foreign))


if __name__ == '__main__':
    main()
