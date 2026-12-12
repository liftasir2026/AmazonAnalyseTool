"""Erzeugt CLOUD_RUN.md (Anleitung der Cloud-Aufgabe) aus der lokalen Anleitung SKILL.md.
Aufruf (auf dem Mac, nach jeder Änderung an SKILL.md): python3 make_cloud_run.py && git commit/push
"""
import os, re

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.expanduser('~/.claude/scheduled-tasks/amazon-artikel-analyse/SKILL.md')

HEADER = """# Tägliche Artikel-Analyse – Cloud-Lauf

Du läufst in der Claude-Cloud (nicht auf dem Mac). Repo-Ordner = aktuelles Verzeichnis (dort, wo diese Datei liegt).
Abweichungen gegenüber der Anleitung unten – sie gehen vor:

0. Vorbereitung (immer zuerst):
   - JEDER Bash-Aufruf beginnt mit `export TZ=Europe/Berlin && cd <Repo-Ordner> && …` (Datum/Uhrzeit in Berlin-Zeit).
   - `python3 sync_down.py` holt data/ (Vortage, Verlauf, Caches) sowie state/actions_log.json und state/nightrule_log.json vom Server. Schlägt das fehl: Lauf abbrechen und Fehler melden (ohne Vortagesdaten nichts hochladen).
   - Zugangsdaten stehen als Umgebungsvariablen bereit (AMZ_ADS_*, AMZ_SP_*, DATAFORSEO_*, ANALYSE_SYNC_TOKEN). Niemals ausgeben.
1. Lange Skripte (alles, was länger als ~8 Minuten dauern kann: sp_sessions.py, ads_perf.py, sb_daily.py, targets_enrich.py, sb_organic_enrich.py, rank_dataforseo.py): im Hintergrund starten und abwarten, weil ein einzelner Bash-Aufruf höchstens 10 Minuten laufen darf:
   `nohup python3 <skript> <args> > tmp/<skript>.log 2>&1 & echo $! > tmp/<skript>.pid`
   dann so oft wie nötig: `timeout 560 bash -c 'while kill -0 $(cat tmp/<skript>.pid) 2>/dev/null; do sleep 15; done'; tail -20 tmp/<skript>.log`
   Erst weitermachen, wenn der Prozess beendet ist. Beende deinen Zug NIE, solange ein Skript noch läuft.
2. Kein Browser, kein Chrome, kein FTP: Schritte, die einen Browser brauchen (Produktnamen nachschlagen, Browser-Suche auf amazon.de), überspringen und in notes vermerken. state/… liegt nach sync_down.py lokal vor (statt per FTP).
3. Scale Insights NICHT verwenden. Sellerboard ist als Connector verfügbar.
4. Upload am Ende: `python3 deploy.py --data` (lädt ohne FTP automatisch per HTTPS hoch). Nichts committen, nichts pushen.
5. Am Ende kurze Zusammenfassung wie unten beschrieben, plus eine Zeile „Cloud-Lauf: <Dauer>, Upload ok/fehlgeschlagen“.

---

"""


def main():
    s = open(SRC).read()
    s = re.sub(r'^---\n.*?\n---\n', '', s, flags=re.S)
    s = s.replace('cd /Users/liftasir/ClaudeCode/AmazonAnalyseTool && ', '')
    s = s.replace('/Users/liftasir/ClaudeCode/AmazonAnalyseTool', '<Repo-Ordner>')
    s = s.replace('(per FTP wie deploy.py laden;', '(liegt nach sync_down.py in state/;')
    s = s.replace('(per FTP wie deploy.py, oder im Tab „🌙 Nachtregel“)', '(liegt nach sync_down.py in state/)')
    open(os.path.join(HERE, 'CLOUD_RUN.md'), 'w').write(HEADER + s)
    print('CLOUD_RUN.md geschrieben:', len(HEADER + s), 'Zeichen')


if __name__ == '__main__':
    main()
