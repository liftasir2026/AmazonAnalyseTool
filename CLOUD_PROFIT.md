# Profit-Check 14 Uhr – Cloud-Lauf

Du läufst in der Claude-Cloud (nicht auf dem Mac). Repo-Ordner = aktuelles Verzeichnis. Abweichungen gegenüber der Anleitung unten – sie gehen vor:

0. Vorbereitung (immer zuerst):
   - JEDER Bash-Aufruf beginnt mit `export TZ=Europe/Berlin && cd <Repo-Ordner> && …`.
   - `mkdir -p tmp && python3 sync_down.py` – holt data/latest.json usw. vom Server über HTTPS. Schlägt das fehl: abbrechen und den Fehler melden.
   - Umgebungsvariablen (AMZ_ADS_*, ANALYSE_SYNC_TOKEN) NIE ausgeben, kein `env`, kein `cat .env`.
   - Kein FTP, kein Browser, kein Scale Insights. Nichts committen oder pushen.
   - Ein Bash-Aufruf darf höchstens ~10 Minuten dauern: profit_check.py deshalb so starten:
     `nohup python3 profit_check.py > tmp/profit.log 2>&1 & echo $! > tmp/profit.pid`
     und dann wiederholt `timeout 560 bash -c 'while kill -0 $(cat tmp/profit.pid) 2>/dev/null; do sleep 15; done'; tail -n 20 tmp/profit.log`, bis der Prozess fertig ist (höchstens 45 Minuten).
   - Ganz am Ende eine Zeile: „Cloud-Profit-Check: <Dauer>, Upload ok/fehlgeschlagen“.

---

Profit-Check für das Amazon-Artikel-Analyse-Tool (oneliqit.de/tools/amz/analyse/). Ziel: im Dashboard steht pro Artikel der Stand von HEUTE (Umsatz, Einheiten, Werbekosten, operativer Gewinn) plus Woche inkl. heute mit Prognose bis Sonntag. Werbekosten kommen direkt aus der Amazon Ads API, alles andere aus Sellerboard. Nichts an Kampagnen, Geboten oder Regeln ändern. Keine Zugangsdaten ausgeben.

Arbeitsordner: <Repo-Ordner>

1. Artikel und ASINs: config.json → products[] mit asin und variant_asins (alle Varianten je Artikel).

2. Sellerboard (Connector-Tools per ToolSearch laden: list_accounts, dashboard_period, dashboard_table). account_id per list_accounts (Konto mit Marktplatz Amazon.de). Zeitraum = HEUTE: start = end = heutiges Datum 00:00:00 UTC als Unix-Sekunden (Vielfaches von 86400, per python3 berechnen; das heutige UTC-Datum, nicht lokale Mitternacht). Erst dashboard_period mit marketplaces ["Amazon.de"] und diesem einen Zeitraum (bei status "preparing" nach ein paar Sekunden mit denselben Argumenten wiederholen), dann dashboard_table: entry_type "product", marketplaces ["Amazon.de"], page 1, count 35, sort "sales desc", omit_zero true, fields ["Sales","Units","Advertising","VAT","SalesCosts","PromotionValue","AmazonFeeDetails","NetProfit"]; falls total > 35 weitere Seiten holen.
   Schreibe tmp/sellerboard_today.json im Format {"fetched": "YYYY-MM-DD", "fields": ["sales","units","ads","vat","cogs","promo","commission","fba_fee","net_sb"], "periods": {"today": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD", "rows": {ASIN: [Sales, Units, Advertising, VAT, SalesCosts, PromotionValue, Summe AmazonFeeDetails "Commission", Summe AmazonFeeDetails "FBAPerUnitFulfillmentFee", NetProfit]}}}} – nur ASINs aus config.json, fehlende Felder = 0, Kosten negativ wie geliefert, mehrere SKUs derselben ASIN addieren, andere Gebührenarten (Lager, Erstattungen, REVERSAL_REIMBURSEMENT, WAREHOUSE_*, Clawbacks) NICHT übernehmen.

3. Zusammenführen mit Werbekosten von Amazon: python3 profit_check.py  (holt den Amazon-Ads-Report spAdvertisedProduct für heute – dauert oft 10–20 Minuten; das Skript wartet höchstens ca. 35 Minuten und nimmt dann die Sellerboard-Werbekosten. Im Hintergrund starten und bis zum Ende abwarten, NICHT abbrechen; schreibt data/today.json). Scheitert der Ads-Report, schreibt das Skript trotzdem today.json mit den Sellerboard-Werbekosten und vermerkt den Fehler – das ist in Ordnung.

4. Hochladen (nur today.json, über HTTPS): python3 -c "import deploy; deploy.https_put('today.json')"

5. Kurze Zusammenfassung auf Deutsch (Lif, Du-Form). ERSTE Zeile immer der Werbeanteil heute über alle Artikel, wie profit_check.py ihn als „WERBEANTEIL HEUTE“ ausgibt (Werbekosten SP+SB in % vom Umsatz, Grenze 12,5 %); liegt er darüber, deutlich mit ⚠️ markieren und die Artikel mit dem höchsten Werbeanteil nennen – Lif entscheidet dann, ob die Werbung pausiert wird (selbst nichts pausieren). Danach je Artikel eine Zeile: Umsatz heute, Werbekosten heute (Amazon), Gewinn heute, Woche inkl. heute und Prognose bis Sonntag gegen die Wochenziele Gewinn > 250 € und Umsatz > 2.500 €. Auffälligkeiten nennen (z. B. Werbekosten heute höher als der Gewinn vor Werbung, ACOS heute weit über der Gewinnschwelle laut data/latest.json products[].break_even_acos, Prognose verfehlt das Ziel). Hinweis: Amazon ordnet Werbeumsätze des laufenden Tages erst verzögert zu; der Werbe-ACOS von heute wirkt daher zu hoch.

6. Einmalige Zusatzprüfung (von Lif am 14.12. freigegeben, bis der Tausch erledigt ist): python3 video_swap_check.py
   Das Skript pausiert die alte Kamin-Video-Anzeige mit dem 2er nur dann, wenn die neue Video-Anzeige mit dem 3er von Amazon freigegeben ist. Sonst ändert es nichts. Seine eine Ergebniszeile unverändert ans Ende der Zusammenfassung setzen. Sonst nichts an Kampagnen ändern.
