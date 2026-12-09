# telemetry_server.py

import asyncio
import json
import logging
import os
import sys
import time
import traceback
from http.server import SimpleHTTPRequestHandler, HTTPServer
from threading import Thread

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger(__name__)

import irsdk
import irsdk_fix  # noqa: F401 — DriverInfo-Crash bei leeren Namen (pyirsdk 1.3.5)
from websockets.server import serve

from strategy_helper import StrategyHelper
from hud_builder import HudBuilder
from relative_builder import RelativeBuilder
from overlay_defs import (COLUMN_DEFS, HF_DEFAULTS, STANDINGS_WINDOW_DEFAULTS,
                          columns_for, column_order_for, theme_for, accent_for)
from session_builder import SessionInfoBuilder
from standings_builder import StandingsBuilder
from env_builder import WindBuilder, EnvBuilder
from focus_car_builder import FocusCarBuilder
from pit_tracker import PitTracker
from track_engineer import TrackEngineer, CuePlayer, ReferenceStore
from camera_control import CameraController
import edition
import ibt_reader
from team_history import TeamHistory
# Loop-/Broadcast-Takt ist jetzt konfigurierbar (_read_broadcast_hz, Default 30 Hz);
# self._update_interval wird pro Slow-Tick nachgeladen. Diese Konstante nur noch
# als Referenz für den früheren Fixwert.
UPDATE_INTERVAL = 0.016  # 60 Hz (Alt-Default, nicht mehr verwendet)

# So lange darf EIN Broadcast an alle Overlays dauern. Auf localhost ist ein
# Frame in unter einer Millisekunde draussen; wer bis zum Ablauf nicht fertig
# ist (eingefrorener Browser-Tab, OBS-Quelle im Hintergrund), wird getrennt und
# verbindet sich von selbst neu. Sonst wuerde ein haengender Client alle anderen
# Overlays mit anhalten.
BROADCAST_DEADLINE_SEC = 0.75

# Ablageorte (gleiche Logik wie overlay_manager.py): als gepackte EXE liegt alles
# Veraenderliche im Benutzerprofil, aus dem Quelltext heraus im Projekt.
_IS_BUNDLE = hasattr(sys, "_MEIPASS")
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_STATE_DIR = os.path.join(os.path.expanduser("~"), ".idash_overlay") if _IS_BUNDLE else _APP_DIR
LAYOUT_PATH = os.path.join(_STATE_DIR, "overlay_layout.json")
TE_REFS_DIR = os.path.join(_STATE_DIR, "track_engineer_refs")
# Von Hand gepflegte Einstellungen (HTTP-Port, Sendetakt): in der EXE neben dem
# Layout, sonst im Projekt-Root (eine Ebene ueber app/).
CONFIG_PATH = os.path.join(_STATE_DIR if _IS_BUNDLE else os.path.dirname(_APP_DIR),
                           "overlay_config.json")


def _to_number(value, fallback, kind=float):
    """Zahl aus einer JSON-/Kommando-Angabe; bei Unsinn gilt der Ersatzwert."""
    try:
        return kind(value)
    except (TypeError, ValueError):
        return fallback


def _load_json_dict(path: str) -> dict:
    """Eine JSON-Datei als dict — leer, wenn sie fehlt, kaputt oder kein Objekt ist."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_opacity() -> float:
    """Liest die gespeicherte Opacity aus overlay_layout.json."""
    try:
        with open(LAYOUT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        v = float(data.get("opacity", 0.9))
        return max(0.0, min(v, 1.0))
    except Exception:
        return 0.9


def _read_relative_window() -> tuple[int, int]:
    """Liest (ahead, behind) für das Relative-Fenster aus overlay_layout.json
    ["relative_window"]. Default 2/2, geclampt auf 0..20."""
    ahead, behind = 2, 2
    try:
        with open(LAYOUT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        rw = data.get("relative_window") if isinstance(data, dict) else None
        if isinstance(rw, dict):
            ahead  = int(rw.get("ahead", ahead))
            behind = int(rw.get("behind", behind))
    except Exception:
        pass
    return max(0, min(ahead, 20)), max(0, min(behind, 20))


# Overlay-Keys, für die eine UI-Konfiguration ausgeliefert wird.
_UI_KEYS = ("relative", "standings", "strategy", "hud", "wind",
            "coaching", "camera", "focus_car")


def _read_ui_config() -> dict:
    """Overlay-Konfiguration (Spalten, Felder, Schrift, Deckkraft …) je Overlay.

    Der Manager spritzt diese Werte per runJavaScript NUR in seine eigenen
    Fenster (`setColumns`, `setHeaderFields`, …). Eine Browser-Quelle in OBS
    lädt dieselbe HTML über HTTP, bekommt die Injektion aber nie und blieb
    deshalb auf den im HTML verdrahteten Defaults stehen — sie zeigte z.B.
    ausgeblendete Spalten weiterhin an. Darum reisen die Werte jetzt im
    Payload mit: jeder Client (Manager-Fenster wie OBS) bekommt dieselbe
    Konfiguration und Änderungen schlagen live durch.

    Die Spalten-Map muss VOLLSTÄNDIG sein (gespeicherter Wert, sonst Default aus
    COLUMN_DEFS): `setColumns()` ersetzt im Overlay das komplette Style-Tag und
    blendet nur explizit auf `false` gesetzte Spalten aus. Eine Teil-Map — die
    Layout-Datei speichert oft nur den EINEN abgewaehlten Key, z.B.
    {"best_lap": false} — macht darum alle per Default ausgeblendeten Spalten
    wieder sichtbar. Deshalb liegen die Defaults gemeinsam in overlay_defs.py.
    """
    out: dict = {}
    try:
        with open(LAYOUT_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return out

        def _sec(name) -> dict:
            v = data.get(name)
            return v if isinstance(v, dict) else {}

        columns, col_order = _sec("columns"), _sec("col_order")
        hdr, ftr = _sec("header_fields"), _sec("footer_fields")
        clock, fscale = _sec("clock_mode"), _sec("font_scale")
        per_opacity = _sec("overlay_opacity")
        trace_sec = _sec("input_trace_sec")   # HUD: Dauer des Input-Verlaufs (s)
        global_opacity = _to_number(data.get("opacity", 0.9), 0.9)
        theme, accent = theme_for(data), accent_for(data)   # gilt fuer alle Overlays

        for key in _UI_KEYS:
            cfg: dict = {"theme": theme, "accent": accent}
            # Nur Overlays mit definierten Spalten bekommen columns/col_order —
            # sonst reichten wir eine fremde Teil-Map durch (z.B. strategy, das
            # gar keine COLUMN_DEFS hat, aber einen columns-Block speichert).
            if key in COLUMN_DEFS:
                cfg["columns"] = columns_for(key, columns.get(key))
                cfg["col_order"] = column_order_for(key, col_order.get(key))
            hf = HF_DEFAULTS.get(key, {})
            if isinstance(hdr.get(key), list):
                cfg["header_fields"] = hdr[key]
            elif hf.get("header"):
                cfg["header_fields"] = list(hf["header"])
            if isinstance(ftr.get(key), list):
                cfg["footer_fields"] = ftr[key]
            elif hf.get("footer"):
                cfg["footer_fields"] = list(hf["footer"])
            if isinstance(clock.get(key), str):
                cfg["clock_mode"] = clock[key]
            try:                                   # Manager speichert den Index (10 = 1.0)
                cfg["font_scale"] = int(fscale[key]) / 10.0
            except (KeyError, TypeError, ValueError):
                pass
            try:                                   # HUD-Input-Verlauf in Sekunden
                cfg["input_trace_sec"] = float(trace_sec[key])
            except (KeyError, TypeError, ValueError):
                pass
            try:
                cfg["opacity"] = float(per_opacity[key])
            except (KeyError, TypeError, ValueError):
                cfg["opacity"] = global_opacity
            if key == "standings":
                sw = _sec("standings_window")

                def _g(k):
                    d = STANDINGS_WINDOW_DEFAULTS[k]
                    return max(0, min(_to_number(sw.get(k, d), d, int), 30))
                cfg["standings_window"] = {"ownTop": _g("own_top"), "ahead": _g("ahead"),
                                           "behind": _g("behind"), "otherTop": _g("other_top")}
            if cfg:
                out[key] = cfg
    except Exception:
        pass
    return out


_FUEL_RESERVE_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "fuel_reserve.json")


def _read_fuel_reserve() -> float:
    """Sprit-Reserve in Runden (Fahrer-Einstellung) aus eigener Datei.
    Eigene Datei statt overlay_layout.json, damit Overlay-Klick / Hotkey sie
    schreiben können, ohne dass der Manager sie beim Speichern überschreibt.
    Default 1.0, geclampt 0..20, auf 0.1 gerundet."""
    try:
        with open(_FUEL_RESERVE_PATH, "r", encoding="utf-8") as f:
            v = float(json.load(f).get("reserve", 1.0))
        return max(0.0, min(round(v, 1), 20.0))
    except Exception:
        return 1.0


def _write_fuel_reserve(v: float) -> float:
    """Schreibt die Reserve (geclampt/gerundet) atomar und gibt den Wert zurück."""
    v = max(0.0, min(round(float(v), 1), 20.0))
    try:
        tmp = _FUEL_RESERVE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"reserve": v}, f)
        os.replace(tmp, _FUEL_RESERVE_PATH)
    except Exception:
        pass
    return v


_STATUS_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "telemetry_status.json")
# Team-Cockpit: pro Team/Rennen/Fahrer. Server schreibt, Overlay-Manager liest.
TEAM_HISTORY_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "team_history.json")
TEAM_HISTORY = None     # gesetzt beim Server-Start; Manager (gleicher Prozess) loescht darueber
# Live-Log: welche Runde mit welchem Setup (fuer den A/B-Setup-Vergleich)
LAP_SETUP_LOG_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "lap_setup_log.json")


def _write_telemetry_status(car_path, car_screen, track) -> None:
    """Schreibt das aktuell geladene Auto (+ Strecke) atomar in eine eigene
    Datei. Der Overlay-Manager liest sie, um das Layout pro Auto umzuschalten.
    Eigene Datei (nicht overlay_layout.json) → keine Schreibkonkurrenz mit dem
    Manager, der overlay_layout.json besitzt."""
    try:
        tmp = _STATUS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"car_path": car_path, "car_screen": car_screen,
                       "track": track}, f)
        os.replace(tmp, _STATUS_PATH)
    except Exception:
        pass


def _read_track_engineer_cmd() -> dict | None:
    """Kommando des Managers an den Track Engineer (overlay_layout.json):
    {"track_engineer_cmd": {"action": "record_start"|"record_stop"|"play_start"|
    "play_stop", "nonce": <int>, "lead_time": <float?>}}. None, wenn keins anliegt."""
    cmd = _load_json_dict(LAYOUT_PATH).get("track_engineer_cmd")
    return cmd if isinstance(cmd, dict) and "action" in cmd else None


def _server_setting(env_name: str, key: str, parse):
    """Ein Wert aus dem "server"-Block der overlay_config.json.

    Die Umgebungsvariable gewinnt gegen die Datei. Was sich nicht lesen laesst,
    zaehlt als nicht gesetzt; fehlt beides, kommt None zurueck."""
    section = _load_json_dict(CONFIG_PATH).get("server")
    from_file = section.get(key) if isinstance(section, dict) else None
    for raw in (os.environ.get(env_name), from_file):
        if raw is None or raw == "":
            continue
        try:
            return parse(raw)
        except (TypeError, ValueError):
            continue
    return None


LOG_INTERVAL = 5.0      # Ausgabe im Terminal alle 5 Sekunden


def _read_broadcast_hz() -> float:
    """Broadcast-/Loop-Takt in Hz. Priorität: ENV IDASH_UPDATE_HZ >
    overlay_config.json["server"]["update_hz"] > Default 30. Geclampt auf 10..60.

    30 Hz halbiert die Server-CPU gegenüber 60 Hz (json.dumps + Builder + Broadcast
    laufen halb so oft) bei praktisch unsichtbarem Unterschied — die HUD-Balken
    bleiben flüssig, der HUD-Graph zeichnet ohnehin nur mit ~20 Hz. Slow-Overlays
    (Standings/Relative/Strategy) sind bei 30 Hz weiterhin überversorgt.
    Pro Slow-Tick neu gelesen → live umschaltbar ohne Neustart."""
    hz = _server_setting("IDASH_UPDATE_HZ", "update_hz", float)
    return max(10.0, min(30.0 if hz is None else hz, 60.0))


def _tcp_port(raw) -> int:
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ValueError(f"kein gueltiger Port: {raw!r}")
    return port


def _read_http_port(default: int = 6912) -> int:
    """Port des HTTP-Servers (OBS-Browserquellen, Insights, Setup-Comparer):
    ENV IDASH_HTTP_PORT > overlay_config.json["server"]["http_port"] > 6912."""
    port = _server_setting("IDASH_HTTP_PORT", "http_port", _tcp_port)
    return default if port is None else port


# Einmal beim Start festgelegt — ein anderer Port braucht einen Neustart.
HTTP_PORT = _read_http_port()

# Overlays-Verzeichnis (funktioniert im Dev-Modus und im PyInstaller-Build)
if hasattr(sys, "_MEIPASS"):
    OVERLAYS_DIR = os.path.join(sys._MEIPASS, "overlays")  # type: ignore[attr-defined]
    # setups: NICHT aus dem (temporären) Bundle, sondern neben der EXE,
    # damit der Nutzer dort eigene HTM-Setups ablegen kann.
    SETUPS_DIR = os.path.join(os.path.dirname(sys.executable), "setups")
else:
    OVERLAYS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "overlays")
    SETUPS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "setups")
OVERLAYS_DIR = os.path.abspath(OVERLAYS_DIR)
SETUPS_DIR = os.path.abspath(SETUPS_DIR)


def _start_http_server(port: int = HTTP_PORT) -> None:
    """Startet einen einfachen HTTP-Server, der den Overlays-Ordner ausliefert.
    Läuft in einem Daemon-Thread, damit er beim Programmende automatisch stoppt."""

    overlays_dir = OVERLAYS_DIR

    setups_dir = SETUPS_DIR
    os.makedirs(setups_dir, exist_ok=True)

    # Logging unterdrücken + UTF-8 für HTML/JS/CSS erzwingen
    class _QuietHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=overlays_dir, **kwargs)

        def log_message(self, fmt, *args):  # noqa: ANN001
            pass

        def do_GET(self):
            import json as _json
            from urllib.parse import urlparse, unquote

            # Query-String entfernen, sonst landet "?foo" im Dateinamen
            path = urlparse(self.path).path

            if path == "/api/setups":
                try:
                    files = sorted(
                        [f for f in os.listdir(setups_dir) if f.endswith((".htm", ".html"))],
                        key=lambda f: os.path.getmtime(os.path.join(setups_dir, f)),
                        reverse=True
                    )
                except Exception:
                    files = []
                body = _json.dumps(files).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            # Team-Cockpit: die komplette Historie (Teams/Rennen/Fahrer) fuers Web-UI.
            # Aus der Live-Instanz (frischer als die gedrosselte Datei), sonst Datei.
            if path == "/api/team_history":
                data = {"version": 1, "teams": {}, "active": None}
                try:
                    if TEAM_HISTORY is not None:
                        data = TEAM_HISTORY.snapshot()
                    else:
                        with open(TEAM_HISTORY_PATH, "r", encoding="utf-8") as f:
                            data = _json.load(f)
                except Exception:
                    pass
                body = _json.dumps(data).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            # Verfuegbare .ibt-Stints (fuer den Rundenvergleich im Comparer):
            # Dateiname + Setup-Name (aus dem .ibt-YAML) + Zeit, neueste zuerst.
            if path == "/api/ibt":
                out = []
                try:
                    import setup_compare as _sc
                    # ALLE .ibt listen (nicht nur die neuesten N): sonst rutschen
                    # aeltere Aufnahmen derselben Klasse/Strecke nach dem Loeschen
                    # aus dem Fenster nach und die Card "kommt wieder". Meta-Read
                    # ist billig (~15 ms/Datei); der Cap ist nur ein Sicherheitsnetz.
                    for fp in ibt_reader.list_ibt(limit=300):
                        nm, meta = "?", {}
                        _ir = None
                        try:
                            _ir = irsdk.IRSDK(); _ir.startup(test_file=fp)
                            nm = _sc._setup_name(_ir); meta = _sc._meta(_ir)
                        except Exception:
                            pass
                        finally:
                            # IMMER schliessen — sonst leakt der mmap-Handle und
                            # sperrt die Datei (dann scheitert spaeter das Loeschen).
                            if _ir is not None:
                                try:
                                    _ir.shutdown()
                                except Exception:
                                    pass
                        out.append({"file": os.path.basename(fp),
                                    "mtime": int(os.path.getmtime(fp)),
                                    "size_mb": round(os.path.getsize(fp) / 1e6, 1),
                                    "setup": nm, "car": meta.get("car"),
                                    "car_class": meta.get("car_class"),
                                    "track": meta.get("track")})
                except Exception:
                    logger.exception("Fehler in /api/ibt")
                body = _json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            # Rundenvergleich: analysiert die gewaehlten .ibt (?files=a.ibt,b.ibt)
            # und liefert die Vergleichs-Daten (setup_compare.build) als JSON.
            if path == "/api/lap_compare":
                from urllib.parse import parse_qs
                qs = parse_qs(urlparse(self.path).query)
                raw = (qs.get("files", [""])[0] or "").split(",")
                code, out = 200, {}
                try:
                    import setup_compare as _sc
                    folder = ibt_reader.telemetry_dir()
                    paths = []
                    for fn in raw:
                        fn = os.path.basename(fn.strip())
                        if not folder or not fn.lower().endswith(".ibt"):
                            continue
                        fp = os.path.join(folder, fn)
                        if os.path.isfile(fp):
                            paths.append(fp)
                    if len(paths) < 2:
                        code, out = 400, {"error": "Mindestens zwei .ibt waehlen."}
                    else:
                        out = _sc.build(paths)
                except Exception as e:
                    logger.exception("Fehler in /api/lap_compare")
                    code, out = 500, {"error": str(e)}
                body = _json.dumps(out).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path.startswith("/setups/"):
                # Nur den reinen Dateinamen zulassen — kein Pfad, kein Traversal
                fname = unquote(path[len("/setups/"):])
                fname = os.path.basename(fname)
                fpath = os.path.join(setups_dir, fname)

                # Sicherstellen, dass das Ergebnis wirklich in setups_dir liegt
                real_base = os.path.realpath(setups_dir)
                real_path = os.path.realpath(fpath)
                in_base = real_path == real_base or real_path.startswith(real_base + os.sep)

                if (
                    in_base
                    and fname.lower().endswith((".htm", ".html"))
                    and os.path.isfile(real_path)
                ):
                    with open(real_path, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_error(404)
                return

            super().do_GET()

        def do_POST(self):  # noqa: N802
            import json as _json
            from urllib.parse import urlparse
            path = urlparse(self.path).path
            # Insights-Aufräumen: gewaehlte .ibt endgueltig von der Platte loeschen.
            # Body {"files": ["a.ibt", ...]}. Streng auf den Telemetrie-Ordner
            # begrenzt (Basename + realpath-Confinement, kein Traversal).
            if path == "/api/ibt_delete":
                deleted, failed, freed = [], [], 0
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b""
                    names = (_json.loads(raw.decode("utf-8") or "{}").get("files")) or []
                    folder = ibt_reader.telemetry_dir()
                    real_base = os.path.realpath(folder) if folder else None
                    for fn in names:
                        fn = os.path.basename(str(fn).strip())
                        if not real_base or not fn.lower().endswith(".ibt"):
                            failed.append(fn); continue
                        real_fp = os.path.realpath(os.path.join(real_base, fn))
                        in_base = real_fp == real_base or real_fp.startswith(real_base + os.sep)
                        if in_base and os.path.isfile(real_fp):
                            try:
                                sz = os.path.getsize(real_fp)
                                os.remove(real_fp)
                                deleted.append(fn); freed += sz
                            except Exception:
                                failed.append(fn)
                        else:
                            failed.append(fn)
                except Exception:
                    logger.exception("Fehler in /api/ibt_delete")
                body = _json.dumps({"deleted": deleted, "failed": failed,
                                    "bytes_freed": freed}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            # Team-Cockpit aufräumen: ein Rennen (team_id+sub) oder ein ganzes Team
            # (nur team_id) entfernen. MUSS ueber die Live-Instanz laufen, sonst
            # re-persisted der Server es sofort wieder.
            if path == "/api/team_delete":
                ok = False
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length > 0 else b""
                    req = _json.loads(raw.decode("utf-8") or "{}")
                    tid = req.get("team_id")
                    sub = req.get("sub")
                    if TEAM_HISTORY is not None and tid is not None:
                        if sub is None:
                            ok = TEAM_HISTORY.delete_team(str(tid))
                        else:
                            ok = TEAM_HISTORY.delete_race(str(tid), str(sub))
                except Exception:
                    logger.exception("Fehler in /api/team_delete")
                body = _json.dumps({"ok": bool(ok)}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_error(404)

        def guess_type(self, path):  # noqa: ANN001
            ctype = super().guess_type(path)
            if isinstance(ctype, str):
                if ctype.startswith("text/html"):
                    return "text/html; charset=utf-8"
                if ctype.startswith("text/javascript") or ctype.startswith("application/javascript"):
                    return "text/javascript; charset=utf-8"
                if ctype.startswith("text/css"):
                    return "text/css; charset=utf-8"
            return ctype

    server = HTTPServer(("127.0.0.1", port), _QuietHandler)
    t = Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"HTTP-Server gestartet: http://localhost:{port}/")
    print(f"  OBS Browser Sources:")
    for name in ("hud", "relative", "strategy", "standings", "wind"):
        print(f"    http://localhost:{port}/{name}.html")


class TelemetryServer:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765):
        self.host = host
        self.port = port

        self.ir = irsdk.IRSDK()

        # Auto-Setup-Export: schreibt das aktuelle Setup als .htm in denselben
        # setups/-Ordner, den der HTTP-Server serviert → direkt im Setup-Comparer
        # nutzbar. Via IDASH_SETUP_EXPORT=0 abschaltbar.
        self._setup_exporter = None
        if os.environ.get("IDASH_SETUP_EXPORT", "1").strip().lower() not in ("0", "false", "no", "off"):
            try:
                from setup_exporter import SetupExporter
                self._setup_exporter = SetupExporter(SETUPS_DIR)
                print(f"Auto-Setup-Export aktiv → {SETUPS_DIR}")
            except Exception as e:
                print("Setup-Export nicht verfügbar:", e)

        # Live-Runden-Setup-Log: taggt jede Runde mit dem aktiven Setup, damit
        # der A/B-Vergleich die .ibt-Runden automatisch zuordnen kann.
        # Via IDASH_LAP_SETUP_LOG=0 abschaltbar.
        self._lap_setup_logger = None
        if os.environ.get("IDASH_LAP_SETUP_LOG", "1").strip().lower() not in ("0", "false", "no", "off"):
            try:
                from lap_setup_log import LapSetupLogger
                self._lap_setup_logger = LapSetupLogger(LAP_SETUP_LOG_PATH)
                print(f"Runden-Setup-Log aktiv → {LAP_SETUP_LOG_PATH}")
            except Exception as e:
                print("Runden-Setup-Log nicht verfügbar:", e)

        self.clients: set = set()
        self._closing: set = set()   # laufende Trennungen zu langsamer Clients

        # Interne Zustände
        self._last_ir_connected: bool = False
        self._last_log_time: float = 0.0
        self._seq: int = 0
        self._last_session_num: int | None = None  # Simsession-Wechsel (Practice→Race)
        self._last_sub_session: int | None = None   # SubSessionID = Event/Server-Wechsel
        self._slow_tick: int = 0
        self._slow_cache: dict = {}  # gecachte Daten der schweren Builder
        self._cached_opacity: float = _read_opacity()
        self._cached_ui: dict = _read_ui_config()
        self._update_interval: float = 1.0 / _read_broadcast_hz()

        # Boxen-/Stint-Tracking für ALLE Autos (Standings + Relative)
        self._pit_tracker = PitTracker()

        # Track Engineer (Brems-/Gaspunkt-Aufnahme + Audio-Cues)
        self._te_store = ReferenceStore(TE_REFS_DIR)
        self._te_player = CuePlayer()
        self._track_engineer = TrackEngineer(store=self._te_store, player=self._te_player)
        self._te_cmd_nonce = None

        # Tyre-Cache über mehrere Ticks hinweg
        # dict[car_idx] -> Tyre-String (z.B. "Dry"/"Wet")
        self._tyre_cache: dict[int, str] = {}

        # Initialisierung aller Builder
        self.strategy = StrategyHelper(self.ir)
        self.builders = {
            "hud": HudBuilder(self.ir),
            "relative": RelativeBuilder(self.ir),
            "session_info": SessionInfoBuilder(self.ir),
            "standings": StandingsBuilder(self.ir),
            "wind": WindBuilder(self.ir),
            "env": EnvBuilder(self.ir),
            "focus_car": FocusCarBuilder(self.ir),
        }
        # Lite: Full-only-Builder gar nicht erst rechnen lassen. Die Loops
        # iterieren ueber .items()/.get() — fehlende Keys sind dort sicher.
        if edition.is_lite():
            for _k in edition.FULL_ONLY_BUILDERS:
                self.builders.pop(_k, None)

        # Pit-/Stint-Daten in Standings & Relative & Focus-Car einmischen
        # (.get statt [] — focus_car existiert in Lite nicht)
        for _k in ("relative", "standings", "focus_car"):
            _b = self.builders.get(_k)
            if _b is not None:
                _b.pit_tracker = self._pit_tracker

        # Team-Cockpit. BEWUSST kein Eintrag in self.builders: das hier liefert
        # nichts ans Overlay-Payload, sondern schreibt Historie auf Platte — und
        # darf vor allem NICHT von _reset_builders() geleert werden.
        self._team_history = TeamHistory(self.ir, TEAM_HISTORY_PATH)
        self._team_history.pit_tracker = self._pit_tracker
        # Fuer den Overlay-Manager (gleicher Prozess) erreichbar machen: Team-Cockpit-
        # Deletes muessen durch DIESE Instanz laufen, sonst re-persisted der Server die
        # geloeschten Eintraege sofort wieder.
        global TEAM_HISTORY
        TEAM_HISTORY = self._team_history

        # Kamera-Steuerung (Broadcast an den iRacing-Client)
        self.camera = CameraController(self.ir)

    # ------------------------------------------------------------------
    # WebSocket-Handling
    # ------------------------------------------------------------------

    async def client_handler(self, websocket):
        """Verwaltet die Verbindung eines einzelnen Clients."""
        self.clients.add(websocket)
        print("Client verbunden. Aktive Clients:", len(self.clients))

        try:
            # Eingehende Client-Kommandos verarbeiten (z.B. Sprit-Reserve +/−);
            # die Schleife endet, wenn der Client die Verbindung schließt.
            async for raw in websocket:
                self._handle_client_msg(raw)
        except Exception as e:
            msg = str(e)
            # 1000 = normal closure, das spammen wir nicht ins Log
            if "code=1000" not in msg and "wait_closed" not in msg:
                print(
                    f"WebSocket-Fehler (Client {getattr(websocket, 'remote_address', '?')}):",
                    e,
                )
        finally:
            self.clients.discard(websocket)
            print("Client getrennt. Aktive Clients:", len(self.clients))

    def _handle_client_msg(self, raw) -> None:
        """Verarbeitet ein eingehendes Client-Kommando (vom Overlay).
        Aktuell: Sprit-Reserve setzen/anpassen (Maus-Klick im Fuel-Overlay)."""
        try:
            msg = json.loads(raw)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        if msg.get("cmd") == "fuel_reserve":
            if "set" in msg:
                new = msg.get("set")
            else:
                delta = _to_number(msg.get("delta", 0), None)
                if delta is None:
                    return
                new = _read_fuel_reserve() + delta
            new = _write_fuel_reserve(new)
            try:
                self.strategy.fuel_reserve = new
            except Exception:
                pass
            return

        # Regie-Kommando vom Kamera-Overlay. Broadcast an den iRacing-Client
        # (nur live wirksam). {"cam_cmd": {"action": ...}}:
        #   set_group {group}          Kamera-Gruppe wechseln
        #   car       {delta}|{number}  Fahrer vor/zurueck bzw. direkt (Nummer)
        #   target    {pos}            leader|incident|exciting
        #   speed     {value,[slow]}   Wiedergabe-Tempo (0=Pause, <0=zurueck)
        #   search    {mode}           to_start|to_end|prev/next lap|incident|frame
        #   jump      {frame}          absolute Frame-Position (Scrubber)
        cam = msg.get("cam_cmd") if isinstance(msg, dict) else None
        if isinstance(cam, dict):
            action = cam.get("action")
            try:
                if action == "set_group":
                    self.camera.set_group(cam.get("group"), cam.get("camera", 0))
                elif action == "car":
                    if cam.get("number") is not None:
                        self.camera.set_car(cam.get("number"))
                    else:
                        self.camera.switch_car(cam.get("delta", 1))
                elif action == "target":
                    self.camera.switch_target(cam.get("pos"), cam.get("camera", 0))
                elif action == "speed":
                    self.camera.play_speed(cam.get("value", 1), cam.get("slow", False))
                elif action == "search":
                    self.camera.search(cam.get("mode"))
                elif action == "jump":
                    self.camera.jump_frame(cam.get("frame"))
            except Exception:
                logger.exception("Fehler bei cam_cmd")
            return

    async def broadcast(self, payload: dict) -> None:
        """Sendet die Payload an alle verbundenen Clients.

        Alle Sends laufen gleichzeitig und teilen sich EINE Frist
        (BROADCAST_DEADLINE_SEC). Wer bis dahin nicht fertig ist oder beim Senden
        einen Fehler wirft, wird getrennt — sein Overlay baut die Verbindung von
        selbst neu auf, und die uebrigen Overlays laufen ungestoert weiter."""
        if not self.clients:
            return

        msg = json.dumps(payload)
        sends = {asyncio.ensure_future(ws.send(msg)): ws for ws in list(self.clients)}
        finished, overdue = await asyncio.wait(sends, timeout=BROADCAST_DEADLINE_SEC)

        for task in overdue:
            task.cancel()
            self._drop_client(sends[task], "Sende-Frist ueberschritten")
        for task in finished:
            if task.cancelled() or task.exception() is not None:
                self._drop_client(sends[task], "Sendefehler")

    def _drop_client(self, ws, why: str) -> None:
        """Nimmt einen Client aus dem Verteiler und schliesst seine Verbindung im
        Hintergrund (das Schliessen einer haengenden Verbindung kann selbst
        Sekunden dauern und darf den Takt nicht aufhalten)."""
        if ws not in self.clients:
            return
        self.clients.discard(ws)
        print(f"Entferne Client ({why}).")

        async def _close():
            try:
                await ws.close()
            except Exception:
                pass

        task = asyncio.ensure_future(_close())
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    # ------------------------------------------------------------------
    # iRSDK und Hauptlogik
    # ------------------------------------------------------------------

    def ensure_irsdk(self) -> None:
        """Stellt sicher, dass die iRSDK initialisiert ist."""
        if not self.ir.is_initialized:
            self.ir.startup()

    def _reset_builders(self) -> None:
        """Setzt Builder-Caches bei kompletter Trennung zurück."""
        print("Cache der Builder wird zurückgesetzt.")
        try:
            # Alle Builder mit reset() zuruecksetzen (relative wurde frueher
            # vergessen -> das Gap-Profil der ALTEN Strecke blieb haengen, daher
            # half nur ein App-Neustart beim Server-Wechsel).
            for name in ("standings", "relative", "focus_car"):
                b = self.builders.get(name)
                if hasattr(b, "reset"):
                    b.reset()

            if hasattr(self.strategy, "reset"):
                self.strategy.reset()
            self._pit_tracker.reset()
        except Exception as e:
            print("WARNUNG: Fehler beim Zurücksetzen der Builder:", e)

        # Caches leeren – explizite Leer-Werte damit das Overlay sofort
        # die alten Daten verwirft und nicht bis zum nächsten Slow-Tick wartet.
        self._tyre_cache.clear()
        self._slow_cache = {
            "relative":     [],
            "standings":    [],
            "focus_car":    {},
            "session_info": {},
            "strategy":     {},
        }
        self._slow_tick = 0

    # -------------------- Tyre-Handling ---------------------------------

    @staticmethod
    def _looks_like_valid_tyre(s: str) -> bool:
        """Heuristik: ist das schon ein 'echter' Tyre-String, den das Overlay versteht?"""
        s_l = s.strip().lower()
        if not s_l:
            return False
        return ("dry" in s_l) or ("wet" in s_l) or s_l in ("d", "w")

    def _merge_tyre_from_relative_into_standings(self, payload: dict) -> None:
        """Tyre-Infos aus `relative` stabil in `standings` übernehmen.

        Regeln:
        - Nur dann überschreiben, wenn wir einen Tyre-Wert haben.
        - Nie bestehende *gültige* Tyre-Werte löschen, wenn `relative` nichts liefert.
        - Tyre-Werte werden in einem Cache gehalten, damit sie bei Lücken
          in den Daten nicht flackern / verschwinden.
        """
        rel_list = payload.get("relative")
        if not isinstance(rel_list, list):
            rel_list = []

        standings_list = payload.get("standings")
        if not isinstance(standings_list, list):
            return

        # 1) Aus `relative`: Map car_idx -> Tyre-String für diesen Tick
        tyre_by_car_idx: dict[int, str] = {}

        for r in rel_list:
            if not isinstance(r, dict):
                continue

            car_idx = r.get("car_idx")
            if car_idx is None:
                # Fallback: manche Builder nennen es carIdx
                try:
                    car_idx = int(r.get("carIdx"))
                except Exception:
                    car_idx = None
            if car_idx is None:
                continue

            tyre_val = (
                r.get("tyre")
                or r.get("tire")
                or r.get("tyre_compound")
                or r.get("tyreCompound")
            )
            if not tyre_val:
                continue

            tyre_str = str(tyre_val).strip()
            if not tyre_str:
                continue

            tyre_by_car_idx[car_idx] = tyre_str

        # 2) Cache mit neuen Werten aktualisieren
        if tyre_by_car_idx:
            self._tyre_cache.update(tyre_by_car_idx)

        # 3) In die Standings eintragen:
        #    - wenn bereits ein „gültiger“ Tyre (Dry/Wet) drin ist, lassen wir ihn
        #    - sonst nehmen wir den Wert aus dem Cache, falls vorhanden
        for row in standings_list:
            if not isinstance(row, dict):
                continue

            car_idx = row.get("car_idx")
            if car_idx is None:
                continue

            current_val = row.get("tyre")
            current_str = str(current_val).strip() if current_val is not None else ""

            if current_str and self._looks_like_valid_tyre(current_str):
                continue

            cached = self._tyre_cache.get(car_idx)
            if cached:
                row["tyre"] = cached

    # -------------------- Payload-Bau ------------------------------------

    def _build_robust_payload(self) -> dict:
        """Ruft alle Builder auf und behandelt Fehler robust.

        Fast builders (HUD, wind, env) laufen jeden Tick.
        Slow builders (relative, standings, session_info, strategy) laufen
        nur jeden 5. Tick (~6 Hz), um den asyncio-Loop nicht zu blockieren.
        """
        SLOW_EVERY = 5

        payload: dict = {}

        # ── Fast builders: HUD-Inputs immer aktuell ──────────────────────
        fast_keys = {"hud", "wind", "env"}
        for key, builder in self.builders.items():
            if key not in fast_keys:
                continue
            try:
                data = builder.build()
                if isinstance(data, dict):
                    payload.update(data)
            except Exception:
                logger.exception("Fehler in Builder '%s'", key)

        # ── Slow builders: alle 5 Ticks (~12 Hz), gecacht ───────────────
        self._slow_tick += 1
        if self._slow_tick % 5 == 0:
            # Boxen-/Stint-Tracker fortschreiben, bevor die Builder ihn lesen
            try:
                self._pit_tracker.update(self.ir)
            except Exception:
                logger.exception("Fehler im PitTracker")
            slow_payload: dict = {}
            for key, builder in self.builders.items():
                if key in fast_keys:
                    continue
                try:
                    slow_payload[key] = builder.build()
                except Exception:
                    logger.exception("Fehler in Builder '%s'", key)
                    slow_payload[key] = [] if key in ("relative", "standings") else {}
            try:
                slow_payload["strategy"] = self.strategy.build_strategy_payload(
                    session_info=slow_payload.get("session_info", {})
                )
            except Exception:
                logger.exception("Fehler in StrategyHelper")
                slow_payload["strategy"] = {}
            # Kamera-Regie: Gruppen, aktueller Fahrer, Kamera- + Replay-Zustand
            try:
                cam_state = self.camera.state()
                cur_car = next((d for d in self.camera.drivers()
                                if d.get("idx") == cam_state.get("car_idx")), None)
                slow_payload["cam"] = {"groups": self.camera.groups(),
                                       **cam_state,
                                       "replay": self.camera.replay_state(),
                                       "car": cur_car}
            except Exception:
                logger.exception("Fehler in CameraController")
                slow_payload["cam"] = {"groups": []}
            self._slow_cache = slow_payload

        payload.update(self._slow_cache)

        # Opacity aus Layout-Datei in Payload (alle 5 Ticks aktualisiert)
        if self._slow_tick % 5 == 0:
            self._cached_opacity = _read_opacity()
            self._cached_ui = _read_ui_config()
            # Relative-Fenstergröße (vor/hinter) an den Builder durchreichen
            try:
                ra, rb = _read_relative_window()
                rb_builder = self.builders.get("relative")
                if rb_builder is not None:
                    rb_builder.window_ahead = ra
                    rb_builder.window_behind = rb
            except Exception:
                pass
            try:
                self.strategy.fuel_reserve = _read_fuel_reserve()
            except Exception:
                pass
            # Broadcast-Takt live nachziehen (60/30/20 Hz ohne Neustart)
            try:
                self._update_interval = 1.0 / _read_broadcast_hz()
            except Exception:
                pass
        payload["card_bg_alpha"] = self._cached_opacity
        payload["ui"] = self._cached_ui

        # Track Engineer: Kommandos + Live-Feed (jeden Tick für Event-Erkennung)
        payload["track_engineer"] = self._handle_track_engineer()

        # --- Car-Count Korrektur ---
        standings_list = payload.get("standings")
        if not isinstance(standings_list, list):
            standings_list = []
            payload["standings"] = standings_list

        sess_info = payload.get("session_info")
        if not isinstance(sess_info, dict):
            sess_info = {}
            payload["session_info"] = sess_info

        current_car_count = sess_info.get("car_count")
        if not isinstance(current_car_count, int) or current_car_count < len(standings_list):
            sess_info["car_count"] = len(standings_list)

        # --- Tyre-Merge: Relative -> Standings ---
        self._merge_tyre_from_relative_into_standings(payload)

        # --- Team-Cockpit mitschreiben (liest u.a. payload["strategy"], darum
        # erst hier am Ende). Schreibt selbst gedrosselt auf Platte.
        # Lite: kein Team Driving -> nichts aufzeichnen.
        if edition.is_full():
            try:
                self._team_history.update(payload)
            except Exception:
                logger.exception("Fehler in team_history.update")

        return payload

    def _read_channels(self, *names) -> dict:
        """Mehrere Telemetrie-Kanaele in einem Rutsch: {Name: Wert}. Was sich
        gerade nicht lesen laesst, steht mit None drin."""
        values = {}
        for name in names:
            try:
                values[name] = self.ir[name]
            except Exception:
                values[name] = None
        return values

    # ------------------------------------------------------------------
    # Track Engineer
    # ------------------------------------------------------------------

    def _te_track_car(self):
        """Ermittelt (Strecken-Name, Auto-Name) aus der Live-Telemetrie."""
        track = None
        sess = self._slow_cache.get("session_info") if isinstance(self._slow_cache, dict) else None
        if isinstance(sess, dict):
            track = sess.get("track_name")
        car = None
        try:
            drivers = self.ir["DriverInfo"]["Drivers"]
            idx = self.ir["DriverInfo"]["DriverCarIdx"]
            for d in drivers:
                if d.get("CarIdx") == idx:
                    car = d.get("CarScreenName") or d.get("CarPath")
                    break
        except Exception:
            pass
        return (track or "Unknown Track"), (car or "Unknown Car")

    def _current_car_ident(self):
        """(CarPath, CarScreenName) des eigenen Autos oder (None, None)."""
        try:
            di  = self.ir["DriverInfo"]
            idx = di["DriverCarIdx"]
            for d in di["Drivers"]:
                if d.get("CarIdx") == idx:
                    return (d.get("CarPath") or None,
                            d.get("CarScreenName") or d.get("CarPath") or None)
        except Exception:
            pass
        return (None, None)

    def _update_car_status(self):
        """Schreibt bei Autowechsel die Status-Datei (Per-Auto-Layout im Manager).
        Nur bei tatsächlicher Änderung des CarPath."""
        car_path, car_screen = self._current_car_ident()
        if not car_path or car_path == getattr(self, "_last_status_car", None):
            return
        self._last_status_car = car_path
        track = None
        sess = self._slow_cache.get("session_info") if isinstance(self._slow_cache, dict) else None
        if isinstance(sess, dict):
            track = sess.get("track_name")
        _write_telemetry_status(car_path, car_screen, track)

    def _handle_track_engineer(self):
        """Verarbeitet Track-Engineer-Kommandos und füttert die State-Machine.
        Liefert den Status-Dict für die Payload."""
        te = self._track_engineer

        # Ein Kommando gilt genau einmal: der Manager zaehlt die Nonce hoch.
        cmd = _read_track_engineer_cmd()
        if cmd and cmd.get("nonce") != self._te_cmd_nonce:
            self._te_cmd_nonce = cmd.get("nonce")
            self._apply_track_engineer_cmd(cmd)

        # Live füttern (nur wenn verbunden und aktiv)
        if self.ir.is_connected and te.mode != "idle":
            ch = self._read_channels(
                "Throttle", "Brake", "LapDistPct", "Speed", "LapDist", "Lap",
                "PlayerCarMyIncidentCount", "LapLastLapTime", "SessionTime", "OnPitRoad")
            try:
                te.feed(
                    throttle=ch["Throttle"],
                    brake=ch["Brake"],
                    pct=ch["LapDistPct"],
                    speed=ch["Speed"],
                    lap_dist=ch["LapDist"],
                    lap=ch["Lap"],
                    incident_count=ch["PlayerCarMyIncidentCount"],
                    last_lap_time=ch["LapLastLapTime"],
                    session_time=ch["SessionTime"],
                    on_pit=ch["OnPitRoad"],
                )
            except Exception:
                logger.exception("Fehler in TrackEngineer.feed")

        return te.status()

    def _apply_track_engineer_cmd(self, cmd: dict) -> None:
        """Uebernimmt die Einstellungen aus einem Manager-Kommando und fuehrt
        die Aktion (Aufnahme/Wiedergabe starten oder stoppen) aus."""
        te = self._track_engineer

        lead = _to_number(cmd.get("lead_time"), None)
        if lead is not None:
            te.lead_time = lead

        vol = cmd.get("volume")
        if vol is not None:
            self._te_player.set_volume(vol)              # winsound (Fallback)
            level = _to_number(vol, None)
            if level is not None:
                te.volume = max(0.0, min(level, 1.0))    # Browser-Audio

        # Pre-Beeps (nur Bremse): count=0 schaltet aus
        count = _to_number(cmd.get("pre_beep_count"), None, int)
        if count is not None:
            te.pre_beep_count = max(0, min(count, 10))
        interval = _to_number(cmd.get("pre_beep_interval"), None)
        if interval is not None:
            te.pre_beep_interval = max(0.05, interval)
        offset = _to_number(cmd.get("pre_beep_offset"), None)
        if offset is not None:
            te.pre_beep_offset = offset

        # Cue-Töne (Frequenz/Länge je pre/start/gas)
        tones = cmd.get("tones")
        if isinstance(tones, dict):
            for tkey, spec in tones.items():
                if isinstance(spec, dict):
                    te.set_tone(tkey, hz=spec.get("hz"), ms=spec.get("ms"))

        track, car = self._te_track_car()
        action = cmd.get("action")
        if action == "record_start":
            te.start_record(track, car)
        elif action == "record_stop":
            te.stop_record()
        elif action == "play_start":
            te.start_play(track, car)
        elif action == "play_stop":
            te.stop_play()

    # ------------------------------------------------------------------
    # Hauptloop
    # ------------------------------------------------------------------

    def _sub_session_id(self):
        """SubSessionID des laufenden Events als int — None, solange iRacing
        sie noch nicht geliefert hat."""
        try:
            weekend = self.ir["WeekendInfo"]
            raw = weekend.get("SubSessionID") if isinstance(weekend, dict) \
                else getattr(weekend, "SubSessionID", None)
            return int(raw) if raw is not None else None
        except Exception:
            return None

    async def telemetry_loop(self) -> None:
        print(f"Telemetry-Loop gestartet... (Broadcast {1.0/self._update_interval:.0f} Hz)")

        while True:
            self.ensure_irsdk()
            self._seq += 1

            if self.ir.is_initialized and self.ir.is_connected:
                if not self._last_ir_connected:
                    print("--> Mit iRacing verbunden.")
                    self._last_ir_connected = True

                # Snapshot des aktuellen Var-Buffers ziehen
                self.ir.freeze_var_buffer_latest()

                # Session-/Server-Wechsel erkennen und Builder zuruecksetzen:
                #  - SubSessionID wechselt = ANDERES Event/Server (auch Race→Race!
                #    SessionNum bliebe 2→2 und wuerde das NICHT erkennen).
                #  - SessionNum wechselt = andere Simsession im selben Event
                #    (Practice→Qualy→Race).
                try:
                    cur_session = int(self.ir["SessionNum"])
                    sub_id = self._sub_session_id()
                    changed = (
                        (self._last_sub_session is not None and sub_id is not None
                         and sub_id != self._last_sub_session)
                        or (self._last_session_num is not None
                            and cur_session != self._last_session_num))
                    if changed:
                        print(f"--> Session/Server gewechselt "
                              f"(sub {self._last_sub_session}→{sub_id}, "
                              f"num {self._last_session_num}→{cur_session}) — Builder-Reset.")
                        self._reset_builders()
                    if sub_id is not None:
                        self._last_sub_session = sub_id
                    self._last_session_num = cur_session
                except Exception:
                    pass

                # Fast builders (HUD, wind, env) — immer aktuell
                payload = self._build_robust_payload()
                payload["connected"] = True
                payload["seq"] = self._seq
                try:
                    payload["is_replay"] = bool(self.ir["IsReplayPlaying"])
                except Exception:
                    payload["is_replay"] = False

                # Aktuell geladenes Auto in die Status-Datei schreiben (nur bei
                # Wechsel) → Manager schaltet das Layout pro Auto um.
                self._update_car_status()

                # Auto-Setup-Export: bei stabiler Setup-Änderung eine .htm schreiben.
                # Gedrosselt (~2 Hz); der Exporter hat intern einen 5 s-Debounce.
                if self._setup_exporter is not None and self._seq % 30 == 0:
                    self._setup_exporter.check_and_export(self.ir)

                # Runden-Setup-Log: jede Runde mit dem aktiven Setup taggen (~2 Hz)
                if self._lap_setup_logger is not None and self._seq % 30 == 0:
                    try:
                        self._lap_setup_logger.feed(self.ir)
                    except Exception:
                        logger.exception("Fehler im Runden-Setup-Log")

                # asyncio Kontrolle abgeben damit WebSocket-Handler laufen können
                await asyncio.sleep(0)

            else:
                if self._last_ir_connected:
                    print("--> Von iRacing getrennt.")
                    self._reset_builders()
                    # Kein Live-Rennen mehr -> "AKTIV" im Team-Cockpit loeschen.
                    # (team_history.update() laeuft im getrennten Zustand nicht.)
                    try:
                        self._team_history.mark_inactive()
                    except Exception:
                        pass

                self._last_ir_connected = False
                self._last_session_num = None
                self._last_sub_session = None

                # Payload für Disconnected-Zustand. Die Overlay-Konfiguration
                # (Spalten, Schriftgröße, Deckkraft, Design) fährt trotzdem mit:
                # eine OBS-Browserquelle soll schon VOR dem iRacing-Start richtig
                # aussehen, nicht erst mit dem ersten Live-Payload.
                if self._seq % 5 == 0 or not self._cached_ui:
                    self._cached_ui = _read_ui_config()
                    self._cached_opacity = _read_opacity()
                payload = {
                    "connected": False,
                    "relative": [],
                    "standings": [],
                    "session_info": {},
                    "wind_rel": None,
                    "wind_speed": None,
                    "air_temp": None,
                    "track_temp": None,
                    "track_wetness": None,
                    "strategy": {},
                    "track_engineer": self._track_engineer.status(),
                    "card_bg_alpha": self._cached_opacity,
                    "ui": self._cached_ui,
                    "seq": self._seq,
                }

            self._log_status(payload)
            await self.broadcast(payload)
            await asyncio.sleep(self._update_interval)

    # ------------------------------------------------------------------
    # Logging
    # ------------------------------------------------------------------

    def _log_status(self, payload: dict) -> None:
        """Gibt den Status des Servers im Terminal aus (gedrosselt)."""
        now = time.time()
        if now - self._last_log_time <= LOG_INTERVAL:
            return

        self._last_log_time = now

        rel_len = len(payload.get("relative", []))
        std_len = len(payload.get("standings", []))
        sess = payload.get("session_info", {})

        print(
            f"Status: connected={payload['connected']} | clients={len(self.clients)} "
            f"| rel_len={rel_len} | std_len={std_len} | seq={self._seq}"
        )

        if isinstance(sess, dict) and sess:
            print(
                f"  Session: {sess.get('type')} | time_left={sess.get('time_left')} "
                f"| track={sess.get('track_name')} | SoF={sess.get('sof')} "
                f"| cars={sess.get('car_count')}"
            )

        if std_len > 0:
            try:
                first_standing = payload["standings"][0]
                print(f"  Beispiel-Standing: {str(first_standing)[:80]}...")
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Start
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Startet den WebSocket-Server und den Telemetrie-Loop."""
        print(f"Starte WebSocket-Server auf ws://127.0.0.1:{self.port} (IPv4+IPv6)")

        async with serve(
            self.client_handler,
            "127.0.0.1",
            self.port,
            ping_interval=None,  # kein automatischer Ping — localhost braucht das nicht
        ):
            await self.telemetry_loop()


def main() -> None:
    try:
        _start_http_server(HTTP_PORT)
        asyncio.run(TelemetryServer().run())
    except KeyboardInterrupt:
        print("\nServer manuell gestoppt.")
    except Exception as e:
        print("\nFATALER FEHLER IM TELEMETRY SERVER:")
        print(e)
        traceback.print_exc()


if __name__ == "__main__":
    main()
