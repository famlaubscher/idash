# iDash — iRacing Overlay Suite

## Aufbau

`app/overlay_manager.py` ist das Programm, das man startet (PyQt5, „iDash
Studio"). Es fährt im selben Prozess den Telemetrie-Server als Daemon-Thread
hoch und öffnet die Overlays als rahmenlose, klick-durchlässige
`QWebEngineView`-Fenster (QtWebEngine = Chromium 83: kein Flex-`gap` u. Ä.).

`app/telemetry_server.py` ist der Kern: ein Tick-Loop (Default 30 Hz) baut über
die Builder aus iRacing-Daten (`irsdk`) ein `payload`-dict und broadcastet es
per WebSocket (`ws://127.0.0.1:8765`) an die Overlay-HTML-Seiten. Ein HTTP-Server
(`127.0.0.1:6912`) liefert dieselben Seiten für OBS-Browserquellen aus und
bedient die Werkzeug-Seiten über eine kleine JSON-API.

- **Fast-Builder** (jeder Tick): `hud`, `wind`, `env`.
- **Slow-Builder** (jeder 5. Tick, gecacht): `relative`, `standings`,
  `session_info`, `focus_car`, dazu `StrategyHelper` (Fuel Calc) und der
  Kamera-Zustand.
- Daneben laufen pro Tick: `PitTracker` (Stopps/Stint-Runden aller Autos),
  `TrackEngineer` (Brems-/Gaspunkte aufnehmen und als Töne abspielen),
  `TeamHistory` (Team-Cockpit), Auto-Setup-Export und Runden-Setup-Log.

Manager und Server reden über Dateien neben dem Layout: der Manager schreibt
`overlay_layout.json` (Fenster, Spalten, Kommandos an den Track Engineer), der
Server schreibt `telemetry_status.json` (aktuelles Auto → Layout pro Auto) und
`team_history.json`.

## Overlays und Werkzeuge

| Key | Datei | Inhalt |
|---|---|---|
| `standings` | `overlays/standings.html` | Klassement, multiclass |
| `relative` | `overlays/relative.html` | Autos vor/hinter dir, Header/Footer frei belegbar |
| `wind` | `overlays/wind.html` | Wind, Temperaturen, Streckennässe |
| `hud` | `overlays/hud.html` | Digital Dash: Tempo, Gang, Pedale, Input-Verlauf |
| `strategy` | `overlays/strategy.html` | Fuel Calc (`strategy_helper.py`) |
| `coaching` | `overlays/coaching.html` | Track Engineer (`track_engineer.py`) |
| `focus_car` | `overlays/focus_car.html` | Karte zum beobachteten Auto (nur Full) |

Die Liste steht in `OverlayManager.OVERLAYS`; Spalten-Defaults liegen in
`app/overlay_defs.py`, weil Manager UND Server sie brauchen (der Server schickt
die Overlay-Konfiguration als `payload["ui"]` mit, damit auch OBS-Quellen sie
bekommen).

Werkzeug-Seiten (über den HTTP-Server): `insights.html` (Rundenvergleich aus
`.ibt`, mit Aufräumen), `comparer.html` (Setup-Comparer), `camera.html`
(Kamera-Regie), `team_cockpit.html` (Team Driving: Team → Rennen → Fahrer).

HTTP-API: `GET /api/setups`, `/api/ibt`, `/api/lap_compare?files=a.ibt,b.ibt`,
`/api/team_history`, `/setups/<datei>`; `POST /api/ibt_delete`,
`/api/team_delete`. Neue Endpunkte immer gegen den laufenden Server testen
(`do_GET` und `do_POST` haben getrennte lokale Importe).

## Einstellungen

- `overlay_layout.json` — vom Manager verwaltet. Aus dem Quelltext heraus liegt
  sie in `app/`, als gepackte EXE in `~/.idash_overlay/`.
- `overlay_config.json` (optional, nicht im Repo; Vorlage:
  `overlay_config.example.json`) — `server.http_port` (Default 6912) und
  `server.update_hz` (Default 30, 10–60). Aus dem Quelltext im Projekt-Root, als
  EXE in `~/.idash_overlay/`.
- Umgebungsvariablen: `IDASH_HTTP_PORT`, `IDASH_UPDATE_HZ` (gewinnen gegen die
  Datei), `IDASH_EDITION` (`lite`/`full`), `IDASH_SETUP_EXPORT=0`,
  `IDASH_LAP_SETUP_LOG=0`, `IDASH_IBT_DIR` (anderer Telemetrie-Ordner).

Editionen (`app/edition.py`): eine Codebasis, ein Schalter. Lite = die
Fahrer-Overlays, Full = zusätzlich Focus Car und Team Driving.

## iRacing-Telemetriedateien (.ibt)

`app/ibt_reader.py` findet den Telemetrie-Ordner (`Dokumente\iRacing\telemetry`,
auch umgeleitet nach OneDrive), listet die Dateien und liest einzelne Kanäle
spaltenweise über die `IBT`-Klasse von pyirsdk:

```python
import ibt_reader
for row in ibt_reader.read(ibt_reader.latest_ibt(), ("Speed", "LapDistPct")):
    row["Speed"]
```

Darauf bauen `setup_compare.py` (Insights/Comparer), `te_analyze.py`
(Track-Engineer-Analyse als HTML) und `perf_monitor.py --ibt` auf. iRacing hält
die `.ibt` der LAUFENDEN Session exklusiv gesperrt — sie ist erst lesbar (und
löschbar), wenn man die Strecke verlassen hat.

## Starten

```
start_apexoverlay.bat      # normal (ohne Konsole)
start_debug.bat            # mit Konsole und Logs
start_lite.bat             # Lite-Edition
```

Nur den Server (z. B. für OBS-Tests): `cd app && python telemetry_server.py`.
Nie zwei Instanzen gleichzeitig — die Ports 8765/6912 kollidieren.

`build_all.bat` baut mit PyInstaller den Programmordner `dist\iDash\` und packt
ihn als `dist\iDash-<version>-win64.zip` (Lite: `iDash-Lite-…`). Die
Versionsnummer steht nur in `app/_version.py`.

## Updates

`app/self_update.py` (nur Standardbibliothek, kein Qt) holt das neueste
GitHub-Release (`DEFAULT_REPO`), vergleicht die Version, lädt das zur Edition
passende Paket, prüft Größe und SHA-256 und entpackt es nach
`~/.idash_overlay/update/staging`. Getauscht wird von der NEUEN EXE: sie startet
mit `--apply-update <programmordner> <pid>`, wartet auf das Ende der alten App,
schiebt den alten Ordner nach `<ordner>.old`, kopiert sich an dessen Stelle,
nimmt Nutzerdateien (z. B. `setups\`) mit und startet iDash neu; bei einem
Fehler kommt der alte Ordner zurück. `overlay_manager.py` prüft dafür ganz oben
`self_update.swap_requested(sys.argv)` — noch vor den schweren Importen.

- Veröffentlichen: `build_all.bat`, dann auf GitHub ein Release mit Tag
  `v<version>` anlegen und das ZIP anhängen. Der Paketname ist fest
  (`_ASSET_PATTERNS`).
- Umgebungsvariablen: `IDASH_UPDATE=0` (aus), `IDASH_UPDATE_REPO=owner/name`,
  `IDASH_UPDATE_URL=<Feed-URL>` (JSON wie GitHubs „latest release"; so laufen
  die Tests gegen einen lokalen Server).
- Tests: `python app/tests/test_self_update.py` (offline).
- Aus dem Quelltext gestartet wird nur geprüft und auf die Release-Seite
  verwiesen.

## Performance-Monitor (PC-Optimierung fuer fluessiges iRacing)

`app/perf_monitor.py` loggt waehrend einer Session parallel System (CPU gesamt +
pro Kern, Takt, RAM, Disk/Netz), GPU via NVML (Auslastung, VRAM, Temp, Watt,
Takt, **Drossel-Gruende** Power/Thermal), den iRacing-Prozess (CPU, RAM,
Threads, Prio) sowie die iRacing-eigenen Performance-Kanaele aus dem irsdk
(`FrameRate`, `CpuUsageFG`/`BG` = Render-/Hintergrund-Thread-Last als 0–1,
`GpuUsage`, `ChanLatency`/`ChanQuality`, `MemSoftPageFaultSec`) und die
CPU-hungrigsten Hintergrundprozesse (inkl. iDash selbst, RaceHub/RaceLab,
RGB-/Sensor-Tools — bekannte Stotter-Verursacher in `KNOWN_HOGS`). irsdk wird
in einem eigenen Thread mit 20 Hz gelesen, damit FPS-Einbrueche zwischen den
1-s-Systemsamples nicht verloren gehen.

Beim Beenden (Ctrl+C oder iRacing weg) entsteht `app/perf_reports/perf_<ts>.md`
+ `.json` (gitignored): Messwerte, FPS nach Streckenabschnitt (10 Bins),
Anlaufphase vs. Rest, Top-Prozesse und **regelbasierte Befunde** (`_findings`):
GPU-/CPU-Limit, „FPS fallen obwohl iRacing weder CPU noch GPU meldet" (→ DWM/
Borderless-Triples, Fremdprozesse, Limiter-Kollision, Treiber-Energiesparen),
Drosselung, VRAM, Stotter-Fenster, Hintergrund-Fresser, Windows-Settings
(GameDVR, Energieplan, HAGS, Spielmodus, Documents\iRacing in OneDrive) und
Renderer-Settings aus `rendererDX11Monitor.ini` (MSAA, Schatten, MaxCarsToDraw,
Limiter vs. Refresh, VidMemToUseMB …).

```
start_perfmon.bat                       # wartet auf iRacing, loggt bis Ctrl+C (+ Roh-Samples .jsonl)
python perf_monitor.py --check          # nur statische Checks (Windows + Renderer-INI)
python perf_monitor.py --any --duration 60
python perf_monitor.py --ibt            # Offline: FPS/CPU/GPU-Kanaele aus der neuesten .ibt
python perf_monitor.py --ibt PFAD.ibt
```
`--ibt` nutzt `ibt_reader.read(pfad, kanaele)` und liefert nur die
iRacing-Kanaele (keine System-/Prozessdaten) — gut, um vergangene Sessions
nachtraeglich zu pruefen. Abhaengigkeiten: `psutil`, `nvidia-ml-py` (optional,
ohne NVIDIA-GPU fehlen nur die GPU-Zeilen).
