# iDash — Overlay-Suite für iRacing

iDash legt Renn-Overlays über iRacing und liefert dieselben Overlays als
Browser-Quelle an OBS. Alles läuft lokal auf dem eigenen Rechner — kein Konto,
keine Cloud.

## Overlays

| Overlay | Zeigt |
|---|---|
| **Standings** | Klassement mit Klassen, Abständen, Reifen/Stint, Best/Last |
| **Relative** | die Autos direkt vor und hinter dir, Kopf- und Fußzeile frei belegbar |
| **Wind / Env** | Wind relativ zum Auto, Luft-/Streckentemperatur, Nässe |
| **Digital Dash** | Tempo, Gang, Bremsbalance, Pedale und Input-Verlauf |
| **Fuel Calc** | Verbrauch, Reichweite, Nachtanken, Renndistanz |
| **Track Engineer** | lernt Brems- und Gaspunkte und spielt sie als Töne zurück |
| **Focus Car** | Karte zum gerade beobachteten Auto (Fahrer, Lizenz, Pace) |

Spalten, Schriftgröße, Deckkraft und Sichtbarkeit stellst du pro Overlay im
Manager ein; Position und Größe im „Edit Layout"-Modus mit der Maus. Das Layout
wird pro Auto gemerkt.

## Werkzeuge

- **Insights** — Rundenvergleich aus den iRacing-Telemetriedateien (`.ibt`),
  gruppiert nach Strecke und Fahrzeugklasse, mit Aufräumen.
- **Setup Comparer** — zwei Setups nebeneinander; exportierte Setups landen
  automatisch im Ordner `setups/`.
- **Kamera-Regie** — Kameras und Replay von iRacing fernsteuern.
- **Team Driving** — Team-Cockpit: pro Team und Rennen die Runden, Pace,
  Incidents und Stints jedes Fahrers.
- **Performance-Monitor** — `start_perfmon.bat` protokolliert CPU, GPU und die
  iRacing-eigenen Leistungswerte und schreibt einen Bericht mit Empfehlungen.

## Starten (aus dem Quelltext)

```
python -m venv venv
venv\Scripts\pip install -r requirements.txt
start_apexoverlay.bat
```

`start_debug.bat` startet mit sichtbarer Konsole, `start_lite.bat` die
Lite-Edition (nur die Fahrer-Overlays).

## OBS

Jedes Overlay hat im Manager eine Karte „OBS-URL", zum Beispiel
`http://localhost:6912/relative.html`. Als Browser-Quelle einfügen — die
Einstellungen aus dem Manager gelten dort ebenfalls.

## Einstellungen

Optional: `overlay_config.example.json` nach `overlay_config.json` kopieren.

| Schlüssel | Bedeutung | Standard |
|---|---|---|
| `server.http_port` | Port für OBS und die Werkzeug-Seiten | 6912 |
| `server.update_hz` | Sendetakt der Overlays (10–60) | 30 |

## Updates

iDash sieht beim Start nach, ob es auf GitHub ein neueres Release gibt. Liegt
eines bereit, leuchtet das Zahnrad oben rechts grün; „Auf Updates prüfen" lädt
das Paket, prüft es, tauscht den Programmordner und startet iDash neu. Eigene
Dateien im Programmordner (zum Beispiel `setups\`) bleiben erhalten. Abschalten:
Umgebungsvariable `IDASH_UPDATE=0`.

## EXE bauen und veröffentlichen

```
pip install pyinstaller
build_all.bat
```

Das Ergebnis liegt in `dist\iDash\`, dazu das Release-Paket
`dist\iDash-<version>-win64.zip`. Die Versionsnummer steht in
`app/_version.py`. Zum Veröffentlichen auf GitHub ein Release mit dem Tag
`v<version>` anlegen und das Paket anhängen.
