#!/usr/bin/env python3
"""Kamin-Video: alte 2er-Anzeige pausieren, sobald die neue 3er-Anzeige freigegeben ist (Freigabe von Lif am 14.12.2026).

Prüft die neue Video-Anzeige „Kamin Video 3er“ (adId 304059477293717). Ist sie live (AD_STATUS_LIVE),
wird die alte Anzeige „Kamin Video 2er“ (adId 528686456144607) pausiert. Wurde die neue abgelehnt,
passiert nichts. Mehrfaches Ausführen ist unschädlich.
Ausgabe: eine Zeile mit dem Ergebnis (für den Cloud-Lauf bzw. die Zusammenfassung).
"""
import json, urllib.request
import ads_daily as A

NEW, OLD = '304059477293717', '528686456144607'
M = 'application/vnd.sbadresource.v4+json'


def call(c, tok, method, path, body):
    h = {'Authorization': 'Bearer ' + tok, 'Amazon-Advertising-API-ClientId': c['client_id'],
         'Amazon-Advertising-API-Scope': str(c['profile_id']), 'Accept': M, 'Content-Type': M}
    req = urllib.request.Request(A.API + path, data=json.dumps(body).encode(), headers=h, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def main():
    c = A.cfg(); tok = A.token(c)
    ads = {a['adId']: a for a in call(c, tok, 'POST', '/sb/v4/ads/list', {'adIdFilter': {'include': [NEW, OLD]}}).get('ads', [])}
    new, old = ads.get(NEW), ads.get(OLD)
    if not new or not old:
        return print('Video-Tausch: Anzeige nicht gefunden – nichts geändert')
    ns = new['extendedData']['servingStatus']
    if old['state'] != 'ENABLED':
        return print(f'Video-Tausch: erledigt (2er-Anzeige ist {old["state"].lower()}, 3er-Anzeige {ns})')
    if ns != 'AD_STATUS_LIVE':
        return print(f'Video-Tausch: 3er-Anzeige noch nicht live ({ns}) – 2er-Anzeige läuft weiter')
    r = call(c, tok, 'PUT', '/sb/v4/ads', {'ads': [{'adId': OLD, 'state': 'PAUSED'}]})
    ok = bool((r.get('ads') or {}).get('success'))
    print('Video-Tausch: 3er-Anzeige live → 2er-Anzeige pausiert' if ok else f'Video-Tausch: Pausieren fehlgeschlagen {json.dumps(r)[:300]}')


if __name__ == '__main__':
    main()
