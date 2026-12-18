#!/usr/bin/env python3
"""Kamin-/Etikett-Video: alte 2er-Anzeige pausieren, sobald die neue 3er-Anzeige freigegeben ist (Freigabe von Lif am 14.12.2026).

Prüft die neue Video-Anzeige „Kamin Video 3er“ (adId 304059477293717). Ist sie live (AD_STATUS_LIVE),
wird die alte Anzeige „Kamin Video 2er“ (adId 528686456144607) pausiert. Wurde die neue abgelehnt,
passiert nichts. Mehrfaches Ausführen ist unschädlich.
Ausgabe: eine Zeile mit dem Ergebnis (für den Cloud-Lauf bzw. die Zusammenfassung).
"""
import json, urllib.request
import ads_daily as A

PAIRS = [  # (Name, neue Anzeige, alte Anzeige, Kampagne die bei Freigabe eingeschaltet wird)
    ('Kamin', '304059477293717', '528686456144607', None),
    ('Etikett', '499123029127215', '548415071678449', None),  # 2er-Anzeige am 17.12. direkt pausiert
    ('Imprägnierspray', '451681594785644', '521969338707844', None),  # 1er-Anzeige am 18.12. direkt pausiert
    ('Grillpflegespray', '326375069210365', '285767544832897', None),  # 1er-Anzeige am 18.12. direkt pausiert
]
M = 'application/vnd.sbadresource.v4+json'
MC = 'application/vnd.sbcampaignresource.v4+json'


def call(c, tok, method, path, body, media=M):
    h = {'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
         'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Accept': media, 'Content-Type': media}
    req = urllib.request.Request(A.API + path, data=json.dumps(body).encode(), headers=h, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def check(c, tok, name, NEW, OLD, camp):
    ads = {a['adId']: a for a in call(c, tok, 'POST', '/sb/v4/ads/list', {'adIdFilter': {'include': [NEW, OLD]}}).get('ads', [])}
    new, old = ads.get(NEW), ads.get(OLD)
    if not new or not old:
        return f'{name}-Video: Anzeige nicht gefunden – nichts geändert'
    ns = new['extendedData']['servingStatus']
    if old['state'] != 'ENABLED':
        return f'{name}-Video: erledigt (2er-Anzeige {old["state"].lower()}, 3er-Anzeige {ns})'
    if ns != 'AD_STATUS_LIVE':
        return f'{name}-Video: 3er-Anzeige noch nicht live ({ns}) – nichts geändert'
    r = call(c, tok, 'PUT', '/sb/v4/ads', {'ads': [{'adId': OLD, 'state': 'PAUSED'}]})
    ok = bool((r.get('ads') or {}).get('success'))
    msg = f'{name}-Video: 3er-Anzeige live → 2er-Anzeige pausiert' if ok else f'{name}-Video: Pausieren fehlgeschlagen {json.dumps(r)[:200]}'
    if ok and camp:
        r = call(c, tok, 'PUT', '/sb/v4/campaigns', {'campaigns': [{'campaignId': camp, 'state': 'ENABLED'}]}, MC)
        msg += ', Kampagne eingeschaltet' if (r.get('campaigns') or {}).get('success') else ', Kampagne einschalten fehlgeschlagen'
    return msg


def main():
    c = A.cfg(); tok = A.token(c)
    for p in PAIRS:
        print(check(c, tok, *p))


if __name__ == '__main__':
    main()
