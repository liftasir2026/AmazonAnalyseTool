#!/usr/bin/env python3
"""Ranking-Wächter: Empfehlungen (und passende Aktionen), sobald ein Keyword organisch schlechter als Platz 5 steht.

Läuft NACH var_ranks_merge.py (braucht ranks.rows[].variants und .campaigns), direkt vor dem Upload.
Regeln je Ranking-Keyword (beste Position heute über alle Varianten):
  - hoch:   heute > 5 (oder nicht gefunden), in den 7 Vortagen aber mindestens einmal ≤ 5  → „aus den Top 5 gefallen“
  - mittel: heute 6–15 bzw. in den Vortagen ≤ 10, Suchvolumen ≥ 500 → „knapp hinter den Top 5“ (eine Sammel-Empfehlung)
Hebel je Keyword:
  - aktive Exact-Kampagne mit ACOS 7 T. ≤ Gewinnschwelle + 5 → Gebot +15 % (Aktion keyword_bid)
  - aktive Exact-Kampagne, ACOS zu hoch → nur befristeter Ranking-Push (Hinweis, keine Aktion)
  - nur pausiertes Exact-Keyword → reaktivieren (Aktion keyword_state, wenn nur das Keyword pausiert ist)
  - gar kein Exact-Keyword → eigene Exact-Kampagne (Aktion create_exact, Portfolio aus config)
Idempotent: eigene Einträge (source "rank_watch", Aktions-ID …-rk<n>) werden bei jedem Lauf ersetzt.
"""
import json, os, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
TOP, NEAR, NEAR_HIST, MIN_SEARCHES = 5, 15, 10, 500


def de(x, nd=2):
    return f"{x:,.{nd}f}".replace(',', 'X').replace('.', ',').replace('X', '.')


def r05(x):
    return round(round(x / 0.05) * 0.05, 2)


def pos_txt(v):
    return str(v) if v is not None else '–'


def tos(x):
    return de(x.get('tos_7d'), 1) + ' %' if x.get('tos_7d') is not None else '–'


def main():
    target = os.path.join(HERE, 'data', 'latest.json')
    data = json.load(open(target))
    conf = {p['key']: p for p in json.load(open(os.path.join(HERE, 'config.json')))['products']}
    idx = json.load(open(os.path.join(HERE, 'data', 'index.json')))
    today = idx[-1] if idx else data.get('generated_at', '')[:10]
    for p in data['products']:
        c = conf.get(p['key'], {})
        p['recommendations'] = [r for r in p.get('recommendations', []) if r.get('source') != 'rank_watch']
        p['actions'] = [a for a in p.get('actions', []) if '-rk' not in str(a.get('id', ''))]
        rows = (p.get('ranks') or {}).get('rows') or []
        try:
            noads = {k.lower() for k in (json.load(open(os.path.join(HERE, 'data', 'keyword_flags.json'))).get('flags') or {}).get(p['key'], {})}
        except (OSError, ValueError):
            noads = set()
        be = p.get('break_even_acos') or c.get('break_even_acos') or 30
        other = {str(a.get('entity_id')): a for a in p['actions'] if not a.get('inline') and a.get('entity_id')}
        fell, near, n = [], [], 0
        for row in rows:
            vs = row.get('variants') or {}
            today_pos = {'1er': row['organic'][-1]}
            for l, v in vs.items():
                if l != '1er':
                    today_pos[l] = (v.get('organic') or [None])[-1]
            seen = [x for x in today_pos.values() if x is not None]
            best = min(seen) if seen else None
            if best is not None and best <= TOP:
                continue
            hist = [x for x in row['organic'][:-1] if x is not None]
            hmin = min(hist) if hist else None
            searches = (row.get('market') or {}).get('searches')
            if hmin is not None and hmin <= TOP:
                kind = 'fell'
            elif ((best is not None and best <= NEAR) or (hmin is not None and hmin <= NEAR_HIST)) and (searches or 0) >= MIN_SEARCHES:
                kind = 'near'
            else:
                continue
            kw = row['keyword']
            if kw.lower() in noads:
                continue  # bewusst nicht beworben (data/keyword_flags.json)
            exact = sorted([x for x in row.get('campaigns', []) if x['match'] == 'exact' and not x['similar']], key=lambda x: x['variant'])
            on = [x for x in exact if x['on']]
            lever, act = '', None
            good = sorted([x for x in on if x.get('acos_7d') is not None and x['acos_7d'] <= be + 5], key=lambda x: x['acos_7d'])
            if good:
                x = good[0]
                new = min(3.0, r05(x['bid'] * 1.15))
                clash = other.get(x['keyword_id'])
                if clash:
                    lever = (f"CPC erhöhen: {x['variant']}-Exact steht bei {de(x['bid'])} € mit ACOS 7 T. {de(x['acos_7d'], 1)} % – "
                             f"Achtung, die Aktion „{clash.get('label')}“ schlägt gerade {de(clash['old_value'])} → {de(clash['new_value'])} € vor; nicht beides umsetzen.")
                elif new > x['bid']:
                    n += 1
                    act = {'id': f"{today}-{p['key']}-rk{n}", 'type': 'sb_keyword_bid' if x.get('ad_type') else 'keyword_bid', 'entity_id': x['keyword_id'],
                           'campaign_id': x['campaign_id'], 'label': f"{x['keyword_text']} [exact]", 'campaign_name': x['campaign'],
                           'old_value': round(x['bid'], 2), 'new_value': new,
                           'reason': f"Organisch {'aus den Top 5 gefallen' if kind == 'fell' else 'knapp hinter den Top 5'} (heute {pos_txt(best)}); "
                                     f"ACOS 7 T. {de(x['acos_7d'], 1)} % ≤ Gewinnschwelle {be} % + 5 → Gebot +15 % für mehr Sichtbarkeit.",
                           'priority': 'hoch' if kind == 'fell' else 'mittel'}
                    lever = f"CPC erhöhen: {x['variant']}-Exact {de(x['bid'])} → {de(new)} € (ACOS 7 T. {de(x['acos_7d'], 1)} %, Top-of-Search-Anteil {tos(x)})."
            elif on:
                x = sorted(on, key=lambda y: -(y.get('spend_7d') or 0))[0]
                ac = f"ACOS 7 T. {de(x['acos_7d'], 1)} %" if x.get('acos_7d') is not None else 'noch keine Bestellungen'
                lever = (f"Exact läuft schon ({x['variant']}, {de(x['bid'])} €, {ac}, Top-of-Search-Anteil {tos(x)}). "
                         f"Über der Gewinnschwelle {be} % nur als befristeter Ranking-Push (z. B. 7 Tage +15 % auf {de(min(3.0, r05(x['bid'] * 1.15)))} €) "
                         f"oder eine weitere Kampagne für eine Variante mit besserer Marge.")
            elif exact:
                x = exact[0]
                if x['off_reason'] == 'Keyword pausiert' and x['keyword_id'] not in other and not x.get('ad_type'):
                    n += 1
                    act = {'id': f"{today}-{p['key']}-rk{n}", 'type': 'keyword_state', 'entity_id': x['keyword_id'],
                           'campaign_id': x['campaign_id'], 'label': f"{x['keyword_text']} [exact]", 'campaign_name': x['campaign'],
                           'old_value': 'paused', 'new_value': 'enabled',
                           'reason': f"Organisch heute {pos_txt(best)} (vorher bis {pos_txt(hmin)}) – pausiertes Exact-Keyword wieder einschalten.",
                           'priority': 'hoch' if kind == 'fell' else 'mittel'}
                    lever = f"Pausiertes {x['variant']}-Exact ({de(x['bid'])} €) wieder einschalten."
                else:
                    lever = f"Exact-Keyword nur in pausierter Kampagne „{x['campaign']}“ ({x['off_reason']}) – Kampagne reaktivieren."
            else:
                bids = [y['cpc_7d'] for y in row.get('campaigns', []) if y.get('cpc_7d')]
                bid = max(0.3, min(2.0, r05(max(bids)) if bids else 1.0))
                n += 1
                act = {'id': f"{today}-{p['key']}-rk{n}", 'type': 'create_exact', 'keyword_text': kw.lower(), 'sku': c.get('sku'),
                       'portfolio_id': c.get('portfolio_id'), 'source_campaign_id': None, 'source_ad_group_id': None,
                       'source_campaign_name': None, 'campaign_name': f"{c.get('name', p['name'])}_RANK_SP_MAN_KT_EXACT_{kw}",
                       'new_value': {'bid': bid, 'budget': 15}, 'old_value': None, 'stats': None,
                       'reason': f"Organisch heute {pos_txt(best)} (vorher bis {pos_txt(hmin)}), noch keine Exact-Kampagne – eigene Ranking-Kampagne.",
                       'priority': 'hoch' if kind == 'fell' else 'mittel'}
                lever = f"Noch keine Exact-Kampagne → neue Ranking-Kampagne mit {de(bid)} € und 15 €/Tag."
            if act:
                p['actions'].append(act)
            vtxt = ', '.join(f"{l} {pos_txt(v)}" for l, v in today_pos.items())
            item = {'kw': kw, 'best': best, 'hmin': hmin, 'searches': searches, 'vtxt': vtxt, 'lever': lever,
                    'hist': row['organic'][:-1]}
            (fell if kind == 'fell' else near).append(item)
        new = []
        fell.sort(key=lambda x: -(x['searches'] or 0))
        for it in fell:
            first = next((i for i, v in enumerate(it['hist']) if v is not None), 0)
            new.append({'priority': 'hoch', 'source': 'rank_watch',
                        'title': f"Ranking: „{it['kw']}“ aus den Top 5 gefallen – heute Platz {pos_txt(it['best'])}",
                        'detail': f"Organisch heute {it['vtxt']}; vor 7 Tagen {pos_txt(it['hist'][first])}, bestes {pos_txt(it['hmin'])}. "
                                  f"Suchvolumen 30 T. {de(it['searches'], 0) if it['searches'] else '–'}. {it['lever']}"})
        if near:
            near.sort(key=lambda x: -(x['searches'] or 0))
            new.append({'priority': 'mittel', 'source': 'rank_watch',
                        'title': f"Ranking: {len(near)} Keyword{'s' if len(near) > 1 else ''} knapp hinter den Top 5",
                        'detail': ' · '.join(f"„{it['kw']}“ heute {pos_txt(it['best'])} ({de(it['searches'], 0)} Suchen): {it['lever']}" for it in near)})
        p['recommendations'] = [r for r in new if r['priority'] == 'hoch'] + p['recommendations'] + [r for r in new if r['priority'] != 'hoch']
        print(p['key'], f"{len(fell)} gefallen, {len(near)} knapp dahinter, {n} Aktionen")
    json.dump(data, open(target, 'w'), ensure_ascii=False, indent=1)
    if idx:
        shutil.copy(target, os.path.join(HERE, 'data', idx[-1] + '.json'))
    print('ok')


if __name__ == '__main__':
    main()
