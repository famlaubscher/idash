import json
import os
import sys
import time
import ctypes
import threading

# Tauschmodus des Updaters: die NEUE iDash.exe wird mit --apply-update gestartet
# und ersetzt dann nur den Programmordner. Das muss vor allem anderen passieren —
# weiter unten startet schon der Import den Telemetrie-Server.
import self_update
if self_update.swap_requested(sys.argv):
    sys.exit(self_update.apply_update_main(sys.argv))

from PyQt5.QtCore import Qt, QUrl, QTimer, QRectF, QSize, QPropertyAnimation, QEasingCurve, pyqtSignal, QPoint
from PyQt5.QtGui import QPixmap, QIcon, QPainter, QColor, QBrush, QFont, QPen
from PyQt5.QtWidgets import (
    QApplication, QWidget, QPushButton, QAbstractButton,
    QVBoxLayout, QHBoxLayout, QRadioButton,
    QButtonGroup, QLabel, QSlider, QFrame, QSizePolicy,
    QScrollArea, QListWidget, QListWidgetItem, QAbstractItemView,
    QMessageBox, QSizeGrip, QMenu, QComboBox, QLineEdit,
    QGraphicsDropShadowEffect, QStackedWidget, QProgressDialog, QColorDialog,
)
from PyQt5.QtWebEngineWidgets import QWebEngineView, QWebEngineScript, QWebEngineSettings
from PyQt5.QtSvg import QSvgRenderer

import edition
from _version import __version__ as APP_VERSION
from i18n import tr, set_lang, get_lang, LANGUAGES

# ── Paths ──────────────────────────────────────────────────────────

BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(BASE_DIR)


def resource_path(*parts):
    base = sys._MEIPASS if hasattr(sys, "_MEIPASS") else PROJECT_ROOT
    return os.path.join(base, *parts)


LOGO_PATH   = resource_path("app", "idash_logo.png")
OVERLAY_DIR = resource_path("overlays")

# Nav-Beschriftung UND Schaltbedingung in _set_nav — als Konstante, damit die
# beiden beim Umbenennen nicht auseinanderlaufen.
NAV_TEAM = "Team Driving"

if hasattr(sys, "_MEIPASS"):
    CONFIG_DIR  = os.path.join(os.path.expanduser("~"), ".idash_overlay")
    os.makedirs(CONFIG_DIR, exist_ok=True)
    LAYOUT_PATH = os.path.join(CONFIG_DIR, "overlay_layout.json")
else:
    LAYOUT_PATH = os.path.join(BASE_DIR, "overlay_layout.json")

# Vom Telemetrie-Server geschriebene Status-Datei (aktuell geladenes Auto).
# Gleicher Ordner wie LAYOUT_PATH, damit Manager (liest) und Server (schreibt)
# sich einig sind. Einbahn: Server schreibt, Manager liest → keine Schreibkonkurrenz.
STATUS_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "telemetry_status.json")
# Team-Cockpit: der Server schreibt, wir lesen nur (siehe team_history.py).
TEAM_HISTORY_PATH = os.path.join(os.path.dirname(LAYOUT_PATH), "team_history.json")

# ── Column definitions ─────────────────────────────────────────────
# COLUMN_DEFS/HF_DEFAULTS/CLOCK_MODE_KEYS liegen in overlay_defs.py, weil der
# Telemetrie-Server dieselben Defaults braucht (er baut payload["ui"]) und
# overlay_manager nicht importieren kann (zoege PyQt hoch).
from overlay_defs import (COLUMN_DEFS, HF_DEFAULTS, CLOCK_MODE_KEYS,  # noqa: F401
                         columns_for, column_order_for,
                         THEMES, ACCENT_PRESETS, DEFAULT_ACCENT, theme_for, accent_for)

# Die gewaehlte Akzentfarbe (Manager-Einstellung "Akzent"). Faerbt nicht nur die
# Overlays, sondern auch den Manager selbst: Wortmarke, aktive Reiter, gewaehlte
# Zeile, Kacheln. Gesetzt beim Start und in _set_accent.
ACTIVE_ACCENT = DEFAULT_ACCENT


def _accent_rgb():
    h = ACTIVE_ACCENT.lstrip("#")
    return f"{int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)}"

# Frei konfigurierbare Header-/Footer-Felder (Scalar-Werte). Keys müssen mit
# dem FIELD_REGISTRY im Overlay (relative.html) übereinstimmen.
# (key, label, kategorie)
FIELD_CATALOG = {
    "relative": [
        ("inc",          "Incidents",              "Session"),
        ("local_time",   "Uhrzeit",                "Session"),
        ("sof",          "SoF",                    "Session"),
        ("session_type", "Session-Typ",            "Session"),
        ("time_left",    "Restzeit",               "Session"),
        ("laps_left",    "Rest-Runden",            "Session"),
        ("lap_number",   "Runde",                  "Session"),
        ("pos_overall",  "Position Gesamt",        "Position"),
        ("pos_class",    "Position Klasse",        "Position"),
        ("last_lap",     "Last Lap",               "Pace"),
        ("best_lap",     "Best Lap",               "Pace"),
        ("delta_best",   "Delta zur Best",         "Pace"),
        ("fuel_level",   "Tankinhalt",             "Sprit"),
        ("fuel_laps",    "Sprit-Reichweite (Rdn)", "Sprit"),
        ("fuel_per_lap", "Verbrauch Ø",            "Sprit"),
        ("pit_in",       "Pit in Runde",           "Sprit"),
        ("stops_left",   "Stops übrig",            "Sprit"),
        ("stint_done",   "Stint-Runden",           "Sprit"),
        ("air_temp",     "Lufttemperatur",         "Umfeld"),
        ("track_temp",   "Streckentemperatur",     "Umfeld"),
        ("wetness",      "Streckennässe",          "Umfeld"),
        ("gap_ahead",    "Gap Klasse vorne",       "Abstände"),
        ("gap_behind",   "Gap Klasse hinten",      "Abstände"),
    ],
}


# ── Demo payloads ──────────────────────────────────────────────────

def _demo_standings_rows():
    """Multiclass-Demo: LMP2 (3) + GT3 (12), Spieler = GT3 P8. Eindeutige
    car_idx (für Dedup im Overlay) + total_time (für Klassen-Gaps)."""
    rows = []
    lmp2 = [("2", "J. Vergne", "Oreca"), ("22", "A. Lynn", "Oreca"), ("38", "R. Kubica", "Dallara")]
    tt = 3600.0
    for i, (num, name, brand) in enumerate(lmp2):
        rows.append({
            "pos": i + 1, "car_idx": 20 + i, "car_number": num, "name": name,
            "car_class_id": 1, "car_class_name": "LMP2", "car_class_color": "#5ca0d6", "class_sof": 4180, "car_class_est_lap": 84.0,
            "license": "A", "irating": 6000 - i * 120, "tyre": "dry", "car_brand": brand,
            "best_lap": 84.2 + i * 0.1, "last_lap": 84.6 + i * 0.1, "pit_stops": 1, "stint_laps": 10 + i,
            "pit_time": 24, "pit_status": None, "total_time": tt,
        })
        tt += 12.3
    gt3 = [("7", "M. Rossi", "Ferrari"), ("14", "L. Schmidt", "Porsche"), ("91", "K. Tanaka", "BMW"),
           ("3", "A. Novak", "Audi"), ("45", "J. Müller", "Mercedes"), ("60", "R. Silva", "McLaren"),
           ("88", "D. Costa", "Lamborghini"), ("4", "M. Verstappen", "Porsche"), ("16", "C. Leclerc", "Ferrari"),
           ("55", "C. Sainz", "Aston Martin"), ("31", "E. Ocon", "Chevrolet"), ("81", "O. Piastri", "McLaren")]
    tt = 3702.0
    for i, (num, name, brand) in enumerate(gt3):
        rows.append({
            "pos": 4 + i, "car_idx": 30 + i, "car_number": num, "name": name,
            "car_class_id": 2, "car_class_name": "GT3", "car_class_color": "#D04F33", "class_sof": 2360, "car_class_est_lap": 88.0,
            "license": "A", "irating": 4200 - i * 90,
            "tyre": "wet" if i == 11 else "dry", "car_brand": brand,
            "best_lap": 88.4 + i * 0.08, "last_lap": 88.9 + i * 0.08, "pit_stops": 1, "stint_laps": 12 - (i % 5),
            "pit_time": 22, "pit_status": ("pit" if i == 9 else None), "total_time": tt,
            "me": (i == 7),
        })
        tt += 4.5
    return rows


DEMO_PAYLOADS = {
    "standings": {
        "connected": True, "is_replay": False,
        "session_info": {"track_name": "Sebring International Raceway", "session_type": "RACE"},
        "standings": _demo_standings_rows(),
    },
    "relative": {
        "connected": True, "is_replay": False,
        "session_info": {"track_name": "Spa-Francorchamps"},
        "air_temp": 24.5, "track_temp": 38.2,
        "track_wetness_idx": 1, "track_wet_bucket": "dry",
        "track_wet_label": "Dry", "track_wet_color": "#22c55e",
        "relative": [
            {"pos": 7, "car_number": "55", "name": "C. Sainz",      "tyre": "dry", "car_brand": "Aston Martin",
             "gap": "+5.812", "best_lap": 89.110, "last_lap": 89.540, "pit_stops": 1, "stint_laps": 6},
            {"pos": 6, "car_number": "81", "name": "O. Piastri",    "tyre": "dry", "car_brand": "McLaren",
             "gap": "+4.103", "best_lap": 89.020, "last_lap": 89.410, "pit_stops": 1, "stint_laps": 9},
            {"pos": 3, "car_number": "44", "name": "L. Hamilton",   "tyre": "dry", "car_brand": "Mercedes",
             "gap": "+2.341", "best_lap": 88.710, "last_lap": 89.101, "pit_stops": 0, "stint_laps": 24},
            {"pos": 2, "car_number": "11", "name": "S. Pérez",      "tyre": "dry", "car_brand": "Ferrari",
             "gap": "+0.912", "best_lap": 88.552, "last_lap": 89.012, "pit_stops": 1, "stint_laps": 11},
            {"pos": 1, "car_number": "4",  "name": "M. Verstappen", "tyre": "dry", "car_brand": "Porsche",
             "gap":  "0.000", "best_lap": 88.441, "last_lap": 88.901, "pit_stops": 1, "stint_laps": 12, "me": True},
            {"pos": 4, "car_number": "63", "name": "G. Russell",    "tyre": "dry", "car_brand": "BMW",
             "gap": "-1.543", "best_lap": 88.890, "last_lap": 89.230, "pit_stops": 1, "stint_laps": 5},
            {"pos": 5, "car_number": "16", "name": "C. Leclerc",    "tyre": "dry", "car_brand": "Audi",
             "gap": "-3.211", "best_lap": 88.950, "last_lap": 89.340, "pit_stops": 1, "stint_laps": 8},
            {"pos": 8, "car_number": "14", "name": "F. Alonso",     "tyre": "dry", "car_brand": "Lamborghini",
             "gap": "-4.880", "best_lap": 89.070, "last_lap": 89.500, "pit_stops": 2, "stint_laps": 3},
            {"pos": 9, "car_number": "31", "name": "E. Ocon",       "tyre": "wet", "car_brand": "Chevrolet",
             "gap": "-6.402", "best_lap": 89.210, "last_lap": 89.700, "pit_stops": 1, "stint_laps": 14},
        ],
    },
    "wind": {
        "connected": True, "is_replay": False,
        "wind_rel": 135, "wind_speed": 14,
        "air_temp": 24.5, "track_temp": 38.2,
        "track_wetness_idx": 1, "track_wet_bucket": "dry",
        "track_wet_label": "Dry", "track_wet_color": "#22c55e",
    },
    "hud": {
        "connected": True, "is_replay": False,
        "speed": 187, "gear": 5, "brake_bias": 56.5,
        "throttle": 0.85, "brake": 0.0, "clutch": 0.0,
        "steering": 90.0, "steering_max_deg": 450.0,
        "rpm": 7240, "rpm_first": 6500, "rpm_shift": 7600,
        "rpm_last": 8000, "rpm_blink": 7900,
    },
    "strategy": {
        "connected": True, "is_replay": False,
        "strategy": {
            "fuel_level": 12.4, "fuel_tank_capacity": 55.0,
            "avg_fuel_per_lap": 1.50, "on_pit": False,
            "time_remaining": 5025, "stint_time_left": 943,
            "laps_remaining": 8, "refuel_next_stop": 18.6,
            "refuel_to_end": 18.6, "fuel_at_end": 2.1,
            "pit_stops_left": 1, "lap_number": 16,
            "pit_in_on_lap": 22, "laps_to_finish": 8,
            # Renndistanz + Tendenz gegen die Planung. Ohne race_laps_total
            # stand in der Vorschau bisher nur "--" bei LAPS IN RACE.
            "race_laps_total": 24.30, "race_laps_trend": 1.2,
            "last_lap_fuel": 1.52, "this_lap_fuel": 1.48,
            "fuel_history": [1.47, 1.55, 1.49, 1.58, 1.52],
            "last_lap_time": 88.901, "best_lap_time": 88.441,
            "current_lap_time": 43.2, "delta_to_best": 0.3,
            "class_position": 1, "overall_position": 1,
            "team_incidents": 2, "tire_compound": "Soft",
            "stint_laps": 12, "air_temp": 24.5, "track_temp": 38.2,
            # "Wrong Setup"-Warnung in der Vorschau zeigen: im echten Rennen
            # taucht sie nur auf, wenn der Fehler wirklich passiert — man
            # bekaeme sie also nie zu Gesicht, ausser im Ernstfall.
            "setup_warn": {"reason": "quali", "setup": "quali_spa", "laps": 1.2},
        },
    },
    "coaching": {
        "connected": True, "is_replay": False,
        "track_engineer": {
            "mode": "record", "track": "Spa", "car": "GT3",
            "lap_count": 3, "best_lap": 83.412, "last_status": "best",
            "next_cue": None, "has_reference": True, "ref_events": 27,
            "lead_time": 0.25, "track_length": 7004.0,
        },
    },
    "focus_car": {
        "connected": True, "is_replay": False,
        "focus_car": {
            "car_idx": 7, "car_number": "7", "team_name": "Team WRT",
            "car_class": "GT3", "car_class_color": "#4f97d6",
            "class_pos": 2, "overall_pos": 3, "same_class": True,
            "gap_to_us": 4.2, "stint_laps": 14, "tyre": "Medium", "inc": 3, "stops": 2,
            "roster": [
                {"name": "Jules Vervisch", "license": "A 4.55", "irating": 5800, "current": True},
                {"name": "Sheldon van der Linde", "license": "A 5.20", "irating": 6400, "current": False},
                {"name": "Augusto Farfus", "license": "A 4.90", "irating": 5500, "current": False},
            ],
            "avg5": {"them": 137.9, "us": 138.3},
        },
    },
}

# ── Telemetry server ───────────────────────────────────────────────

def _launch_telemetry_server():
    try:
        import telemetry_server
        telemetry_server.main()
    except Exception as e:
        print("Telemetry-Server Fehler:", e)

_ts_thread = threading.Thread(target=_launch_telemetry_server, daemon=True)
_ts_thread.start()

# ── Design tokens (README spec) ────────────────────────────────────

TOKENS_DARK = {
    "bg":       "#0b0d11",
    "panel":    "#14171d",
    "panel2":   "#1a1f27",
    "raise":    "#222834",
    "border":   "#222833",
    "border2":  "#2c333d",
    "t1":       "#eef1f5",
    "t2":       "#98a1ad",
    "t3":       "#59616d",
    "accent":   "#e0623f",
    "blue":     "#4f97d6",
    "green":    "#37d08a",
    "amber":    "#f0b429",
}

TOKENS_LIGHT = {
    "bg":       "#eceef2",
    "panel":    "#ffffff",
    "panel2":   "#f6f8fa",
    "raise":    "#ffffff",
    "border":   "#e4e8ed",
    "border2":  "#d7dce2",
    "t1":       "#171a20",
    "t2":       "#5f6773",
    "t3":       "#98a0ab",
    "accent":   "#d8542f",
    "blue":     "#2f7fc0",
    "green":    "#149a5e",
    "amber":    "#c98708",
}


def _build_qss(t):
    # qlineargradient braucht rgba(r,g,b,a) — die Tokens sind Hex. Einmal umrechnen,
    # damit der Racing-Stripe aus denselben Tokens kommt wie alles andere und den
    # Theme-Wechsel mitmacht (frueher waren die Stops hart verdrahtet).
    def _rgb(key):
        h = t[key].lstrip("#")
        return f"{int(h[0:2], 16)},{int(h[2:4], 16)},{int(h[4:6], 16)}"

    g_rgb, a_rgb, o_rgb = _rgb("green"), _rgb("amber"), _rgb("accent")

    return f"""
QWidget {{
    background: transparent;
    color: {t['t1']};
    font-family: Bahnschrift, "Inter Tight", "Segoe UI", Arial, sans-serif;
    font-size: 10pt;
}}

/* ── Window ── */
QFrame#RootPanel {{
    background: {t['bg']};
    border-radius: 0;
    border: 1px solid {t['border2']};
}}

/* ── Racing stripe — folgt der Rev-Bar-Rampe des Logos: Gruen -> Amber -> Orange
   (links kalt, rechts heiss), genau wie der Bogen im App-Icon. ── */
QFrame#TopStripe {{
    background: qlineargradient(x1:0,y1:0,x2:1,y2:0,
        stop:0    rgba({g_rgb},0.0),
        stop:0.12 rgba({g_rgb},0.95),
        stop:0.5  rgba({a_rgb},0.90),
        stop:0.88 rgba({o_rgb},0.95),
        stop:1    rgba({o_rgb},0.0));
    border: none;
    border-top-left-radius: 0;
    border-top-right-radius: 0;
}}

/* ── Header ── */
QFrame#Header {{
    background: {t['panel']};
    border-bottom: 1px solid {t['border']};
}}
QLabel#AppSub {{
    font-size: 7.5pt; font-weight: 600;
    color: {t['t3']}; letter-spacing: 0.04em;
}}

/* Nav tabs */
QFrame#NavTabs {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
}}
QPushButton#NavTab {{
    background: transparent; border: none; border-radius: 0;
    padding: 5px 14px; font-size: 10pt; font-weight: 600;
    color: {t['t2']};
}}
QPushButton#NavTab:hover   {{ color: {t['t1']}; }}
QPushButton#NavTab[active=true] {{
    background: {t['raise']};
    color: {t['accent']};
}}

/* Window controls */
QPushButton#BtnClose, QPushButton#BtnMaximize {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t3']}; font-size: 10px;
    min-width:22px; max-width:22px; min-height:22px; max-height:22px; padding:0;
}}
QPushButton#BtnMaximize:hover {{ background: rgba(79,151,214,0.15); border-color: {t['blue']}; color: {t['blue']}; }}
QPushButton#BtnClose:hover    {{ background: rgba({o_rgb},0.15);  border-color: {t['accent']}; color: {t['accent']}; }}

/* Theme toggle */
QPushButton#ThemeBtn {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t3']}; font-size: 11px;
    min-width:30px; max-width:30px; min-height:28px; max-height:28px; padding:0;
}}
QPushButton#ThemeBtn:hover  {{ color: {t['t1']}; border-color: {t['border2']}; }}
QPushButton#ThemeBtn[active=true] {{ background: {t['raise']}; color: {t['t1']}; }}
QComboBox#LangCombo {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t1']}; font-size: 9.5pt; font-weight: 600;
    padding: 2px 10px; min-width: 92px;
}}
QComboBox#LangCombo:hover {{ border-color: {t['border2']}; }}
QComboBox#LangCombo::drop-down {{ border: none; width: 20px; }}
QComboBox#LangCombo QAbstractItemView {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    color: {t['t1']}; selection-background-color: {t['raise']};
    outline: none;
}}

/* ── Left panel ── */
QFrame#LeftPanel {{
    background: {t['bg']};
    border-right: 1px solid {t['border']};
}}
QLabel#LeftHeader {{
    font-size: 11pt; font-weight: 800; color: {t['t1']};
    padding: 0 16px;
}}
QLabel#LiveBadge {{
    background: rgba(47,208,127,0.14);
    color: {t['green']};
    border-radius: 0;
    font-size: 8pt; font-weight: 700;
    padding: 2px 8px;
}}

/* Filter tabs */
QFrame#FilterTabs {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
}}
QPushButton#FilterBtn {{
    background: transparent; border: none; border-radius: 0;
    padding: 4px 12px; font-size: 9pt; font-weight: 600;
    color: {t['t2']};
}}
QPushButton#FilterBtn:hover {{ color: {t['t1']}; }}
QPushButton#FilterBtn[active=true] {{
    background: {t['raise']};
    color: {t['t1']};
}}

/* Design-Umschalter (Klassisch / Broadcast) und Akzent-Farbfelder */
QFrame#SegTabs {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
}}
QPushButton#SegBtn {{
    background: transparent; border: none; border-radius: 0;
    padding: 3px 10px; font-size: 8.5pt; font-weight: 600;
    color: {t['t2']};
}}
QPushButton#SegBtn:hover {{ color: {t['t1']}; }}
QPushButton#SegBtn[active=true] {{ background: {t['raise']}; color: {t['t1']}; }}
QPushButton#AccentMore {{
    background: {t['panel2']}; border: 1px solid {t['border']}; border-radius: 0;
    color: {t['t2']}; font-size: 8pt; font-weight: 700;
    min-width: 20px; max-width: 20px; min-height: 18px; max-height: 18px; padding: 0;
}}
QPushButton#AccentMore:hover {{ color: {t['t1']}; border-color: {t['border2']}; }}

/* Overlay rows */
QFrame#OverlayRow {{
    background: transparent;
    border: none; border-radius: 0;
}}
QFrame#OverlayRow:hover {{ background: {t['panel2']}; }}
QFrame#OverlayRow[selected=true] {{
    background: rgba({o_rgb},0.17);
    border: 1px solid rgba({o_rgb},0.48);
}}
QLabel#OverlayName {{
    font-size: 10pt; font-weight: 700;
    letter-spacing: -0.01em;
    color: {t['t3']};
}}
QFrame#OverlayRow[on=true] QLabel#OverlayName   {{ color: {t['t1']}; }}
QFrame#OverlayRow[selected=true] QLabel#OverlayName {{ color: {t['t1']}; }}
QLabel#OverlayCat {{
    font-size: 8.5pt; font-weight: 500; color: {t['t3']};
}}

/* Left footer */
QFrame#LeftFooter {{
    border-top: 1px solid {t['border']};
    background: transparent;
}}
QFrame#GlobalRow  {{ background: transparent; border: none; }}
QLabel#GlobalLabel  {{ font-size: 9pt; color: {t['t2']}; }}
QLabel#GlobalLabel2 {{ font-size: 8pt; color: {t['t3']}; }}
QLabel#OpacityValue {{
    font-size: 8pt; font-weight: 700; color: {t['blue']};
    min-width: 32px;
}}
QFrame#LeftDivider {{
    background: {t['border']}; border: none;
    max-height: 1px; min-height: 1px;
}}

/* ── Center ── */
QFrame#CenterHeader {{
    background: {t['panel']};
    border-bottom: 2px solid {t['accent']};
}}
QLabel#CenterTitle  {{ font-size: 13pt; font-weight: 800; color: {t['t1']}; }}
QLabel#CenterBadge  {{
    font-size: 8pt; font-weight: 700;
    border-radius: 0; padding: 2px 9px;
}}

/* Team Driving: die Seite traegt nur noch das Team-Cockpit. */
QWidget#TeamsPage {{ background: {t['bg']}; }}

/* Team-Cockpit ist jetzt eine Web-Ansicht (team_cockpit.html) — Karten/Tabelle
   werden dort per CSS gestylt; hier bleibt nur das transparente Hosting. */
QWebEngineView#TcWeb {{ background: transparent; }}
QHeaderView::section {{
    background: {t['panel2']}; color: {t['t3']}; border: none;
    border-bottom: 1px solid {t['border2']}; padding: 6px 8px;
    font-size: 8pt; font-weight: 800; letter-spacing: 0.06em;
}}

/* Stage toolbar */
QFrame#StageToolbar {{ background: transparent; border: none; }}
QPushButton#EditLayoutBtn {{
    background: {t['accent']};
    border: none; border-radius: 0;
    color: #FFFFFF; font-size: 9pt; font-weight: 700;
    padding: 0 14px; min-height: 32px;
}}
QPushButton#EditLayoutBtn[active=false] {{
    background: {t['panel']};
    border: 1px solid {t['border']};
    color: {t['t2']};
}}
QPushButton#EditLayoutBtn:hover {{ filter: brightness(1.08); }}

/* ── Right panel ── */
QFrame#RightPanel {{ background: {t['bg']}; border-left: 1px solid {t['border']}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ── Scrollbars (passend zum Design) ── */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px 2px 2px 0;
    border: none;
}}
QScrollBar::handle:vertical {{
    background: {t['border2']};
    min-height: 28px;
    border-radius: 0;
}}
QScrollBar::handle:vertical:hover {{ background: {t['t3']}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0; background: none; border: none;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 0 2px 2px 2px;
    border: none;
}}
QScrollBar::handle:horizontal {{
    background: {t['border2']};
    min-width: 28px;
    border-radius: 0;
}}
QScrollBar::handle:horizontal:hover {{ background: {t['t3']}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
    width: 0; background: none; border: none;
}}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

/* Config cards */
QFrame#ConfigCard {{
    background: {t['raise']};
    border: 1px solid {t['border2']};
    border-radius: 0;
}}
QLabel#CardLabel {{
    font-size: 8.5pt; font-weight: 800;
    letter-spacing: 0.07em; color: {t['t2']};
}}
QLabel#RightRowLabel {{ font-size: 9.5pt; color: {t['t2']}; }}

/* OBS-URL Feld + Kopieren-Button */
QLineEdit#ObsUrlField {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
    color: {t['t1']};
    font-family: "JetBrains Mono", "Consolas", monospace;
    font-size: 9pt;
    padding: 6px 9px; min-height: 22px;
    selection-background-color: {t['blue']};
}}
QLineEdit#ObsUrlField:focus {{ border-color: {t['blue']}; }}
QPushButton#BtnCopyUrl {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t2']};
    font-size: 8.5pt; font-weight: 700;
    padding: 5px 12px; min-height: 22px;
}}
QPushButton#BtnCopyUrl:hover {{ border-color: {t['blue']}; color: {t['blue']}; }}

/* Column chips */
QPushButton#ColChip {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
    color: {t['t2']};
    font-size: 8.5pt; font-weight: 700;
    padding: 5px 10px; min-height: 22px;
}}
QPushButton#ColChip:hover   {{ border-color: {t['border2']}; color: {t['t1']}; }}
QPushButton#ColChip:checked {{
    background: rgba(79,151,214,0.16);
    border: 1px solid rgba(79,151,214,0.5);
    color: {t['blue']};
}}

/* Move buttons */
QPushButton#MoveBtn {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t3']}; font-size: 8px;
    min-width:16px; max-width:16px; min-height:14px; max-height:14px; padding:0;
}}
QPushButton#MoveBtn:hover    {{ color: {t['t2']}; border-color: {t['border2']}; }}
QPushButton#MoveBtn:disabled {{ color: {t['border2']}; }}

/* Column list (drag & drop) */
QListWidget#ColList {{ background: transparent; border: none; outline: none; }}
QListWidget#ColList::item {{
    background: {t['panel2']};
    border: 1px solid {t['border']};
    border-radius: 0;
    color: {t['t2']};
    font-size: 8.5pt; font-weight: 700;
    padding: 6px 8px; margin: 2px 0;
}}
QListWidget#ColList::item:hover {{ border-color: {t['border2']}; color: {t['t1']}; }}
QListWidget#ColList::item:selected {{
    background: rgba(79,151,214,0.16);
    border: 1px solid rgba(79,151,214,0.5);
    color: {t['t1']};
}}
QListWidget#ColList::indicator {{ width: 14px; height: 14px; }}

/* Right panel footer */
QFrame#RightFooter {{ border-top: 1px solid {t['border']}; background: transparent; }}
QPushButton#BtnReset {{
    background: {t['panel']}; border: 1px solid {t['border2']};
    border-radius: 0; color: {t['t2']};
    font-size: 9.5pt; min-height: 38px;
}}
QPushButton#BtnReset:hover {{ color: {t['t1']}; border-color: {t['t2']}; }}
QPushButton#BtnSave {{
    background: {t['accent']}; border: none;
    border-radius: 0; color: #FFFFFF;
    font-size: 9.5pt; font-weight: 800; min-height: 38px;
}}
QPushButton#BtnSave:hover {{ background: {t['accent']}; }}

/* Sliders */
QSlider::groove:horizontal {{
    height: 5px; background: {t['border2']}; border-radius: 0; border: none;
}}
QSlider::sub-page:horizontal {{ background: {t['blue']}; border-radius: 0; }}
QSlider::add-page:horizontal  {{ background: {t['border2']}; border-radius: 0; }}
QSlider::handle:horizontal {{
    background: {t['raise']}; border: 2px solid {t['blue']};
    width: 14px; margin: -5px 0; border-radius: 2px;
}}

/* Radio */
QRadioButton {{ spacing: 8px; color: {t['t2']}; font-size: 9pt; }}
QRadioButton::indicator {{
    width:13px; height:13px;
    border: 1px solid {t['border2']};
    background: {t['panel2']}; border-radius: 7px;
}}
QRadioButton::indicator:checked {{ background: {t['blue']}; border-color: {t['blue']}; }}
QRadioButton:hover {{ color: {t['t1']}; }}

/* ── Status bar ── */
QFrame#StatusBar {{
    background: {t['panel']};
    border-top: 1px solid {t['border']};
}}
QLabel#StatusBarText  {{ font-size: 8pt; color: {t['t3']}; font-family: "Courier New", monospace; }}
QLabel#StatusBarCount {{ font-size: 8pt; color: {t['blue']}; font-weight: 700; font-family: "Courier New", monospace; }}
QLabel#StatusBarVer   {{ font-size: 8pt; color: {t['t3']}; font-family: "Courier New", monospace; }}

/* Topbar: Zahnrad-Menue */
QPushButton#TopIconBtn {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t2']}; font-size: 13px;
    min-width:32px; max-width:32px; min-height:28px; max-height:28px; padding:0;
}}
QPushButton#TopIconBtn:hover {{ color: {t['t1']}; border-color: {t['border2']}; }}
QPushButton#TopIconBtn::menu-indicator {{ image: none; width: 0; }}
/* Update liegt bereit: Gruen ist im Projekt fuer "ok/verbunden" reserviert und
   sticht neben dem orangen Akzent heraus, ohne wie eine Warnung zu wirken. */
QPushButton#TopIconBtn[update=true] {{
    color: {t['green']}; border-color: {t['green']};
    background: rgba(55,208,138,0.10);
}}
QPushButton#TopIconBtn[update=true]:hover {{ background: rgba(55,208,138,0.18); }}

/* Werkzeuge-Icon-Reihe */
QLabel#SecLabel {{ font-size: 8pt; font-weight: 700; letter-spacing: 1px;
    color: {t['t3']}; padding: 10px 16px 4px; }}
QPushButton#ToolIcon {{
    background: {t['panel2']}; border: 1px solid {t['border']};
    border-radius: 0; color: {t['t2']}; font-size: 8pt; font-weight: 600;
    min-height: 48px; padding: 4px;
}}
QPushButton#ToolIcon:hover {{ color: {t['t1']}; border-color: {t['border2']}; }}
QPushButton#ToolIcon:checked {{
    background: rgba(55,208,138,0.14); border-color: rgba(55,208,138,0.6); color: #37d08a;
}}
"""


# ── Win32 ──────────────────────────────────────────────────────────

if sys.platform == "win32":
    user32 = ctypes.windll.user32
    GWL_EXSTYLE = -20
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_LAYERED     = 0x00080000

    def _set_click_through(hwnd, enable):
        try:
            s = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if enable:
                s |= WS_EX_TRANSPARENT | WS_EX_LAYERED
            else:
                s &= ~WS_EX_TRANSPARENT
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, s)
        except Exception:
            pass
else:
    def _set_click_through(hwnd, enable):
        pass


# =============================================================
# ToggleSwitch  (matches spec: 32×18 track, 14×14 knob)
# =============================================================

class ToggleSwitch(QAbstractButton):
    def __init__(self, green=False, parent=None):
        super().__init__(parent)
        self._green = green
        self.setCheckable(True)
        self.setFixedSize(36, 20)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        on = self.isChecked()
        if on:
            track = QColor("#2fd07f") if self._green else QColor("#4A8EC4")
        else:
            track = QColor("#2c323b")
        p.setBrush(QBrush(track))
        p.drawRoundedRect(QRectF(0, 3, 36, 14), 3, 3)
        knob_x = 20.0 if on else 2.0
        p.setBrush(QBrush(QColor(255, 255, 255)))
        p.setPen(QPen(QColor(0, 0, 0, 30), 0.5))
        p.drawRoundedRect(QRectF(knob_x, 1, 16, 16), 3, 3)

    def sizeHint(self):
        return QSize(36, 20)


# =============================================================
# CodeTile  (34×34 letter-code tile per spec)
# =============================================================

OVERLAY_ICONS = {
    "standings":      "<path d='M4 6h16'/><path d='M4 12h16'/><path d='M4 18h11'/>",
    "relative":       "<path d='M4 7h16'/><path d='M4 12h16'/><path d='M4 17h16'/>",
    "wind":           "<path d='M3 9h10a3 3 0 1 0-3-3'/><path d='M3 14h14a3 3 0 1 1-3 3'/>",
    "hud":            "<path d='M4 15l5-5 4 3 7-8'/><path d='M4 19h16'/>",
    "strategy":       "<path d='M6 21V8l6-4 6 4v13'/><path d='M10 21v-6h4v6'/>",
    "coaching":       "<path d='M4 12a8 8 0 0 1 8-8'/><path d='M20 12a8 8 0 0 1-8 8'/><circle cx='12' cy='12' r='2.4'/>",
}


class CodeTile(QLabel):
    def __init__(self, code, accent_color, icon=None, parent=None):
        super().__init__(parent)
        self._icon = icon
        self._code = code
        # Akzentfarbe des Overlays (aus OVERLAYS) — faerbt die Kachel, wenn das
        # Overlay AN ist. Wurde frueher entgegengenommen, aber nie benutzt.
        self._accent = accent_color or "#eef1f5"
        self._selected = False
        self._on = False
        self.setFixedSize(34, 34)
        self.setAlignment(Qt.AlignCenter)
        if not icon:
            f = QFont("Courier New", 9)
            f.setWeight(QFont.Bold)
            self.setFont(f)
        self._refresh()

    def set_state(self, selected, on):
        self._selected = selected
        self._on = on
        self._refresh()

    @staticmethod
    def _rgb(hex_color):
        h = (hex_color or "").lstrip("#")
        if len(h) != 6:
            return (238, 241, 245)
        try:
            return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
        except ValueError:
            return (238, 241, 245)

    def _fg(self):
        if self._selected:
            return ACTIVE_ACCENT
        if self._on:
            return self._accent      # eingeschaltet -> Farbe des Overlays
        return "#6b727d"

    def _refresh(self):
        if self._selected:
            bg = f"rgba({_accent_rgb()},0.16)"; bdr = f"rgba({_accent_rgb()},0.42)"
        elif self._on:
            r, g, b = self._rgb(self._accent)
            bg = f"rgba({r},{g},{b},0.26)"; bdr = f"rgba({r},{g},{b},0.75)"
        else:
            bg = "#1a1f27"; bdr = "#222833"
        base = f"background:{bg}; border:1px solid {bdr}; border-radius:2px;"
        if self._icon:
            self.setStyleSheet(base)
            self.setPixmap(self._render_icon(self._fg()))
        else:
            self.setStyleSheet(base + f"color:{self._fg()}; font-size:9.5pt; font-weight:700;")
            self.setText(self._code)

    def _render_icon(self, color):
        svg = (
            "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' "
            f"stroke='{color}' stroke-width='2' stroke-linecap='round' "
            f"stroke-linejoin='round'>{self._icon}</svg>"
        )
        r = QSvgRenderer(bytearray(svg, "utf-8"))
        dpr = self.devicePixelRatioF() or 1.0
        size = max(14, round(min(self.width(), self.height()) * 0.50))
        # In physischen Pixeln rendern (scharf), aber via DPR auf die logische
        # Zielgröße abbilden, sonst wird das Icon dpr-fach zu groß dargestellt.
        pm = QPixmap(round(size * dpr), round(size * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        r.render(p, QRectF(0, 0, size, size))
        p.end()
        return pm


# =============================================================
# OverlayWindow
# =============================================================

class OverlayWindow(QWidget):
    RESIZE_ZONE = 30      # px ab unterer rechter Ecke = Resize-Griff
    MIN_SCALE   = 0.4
    MAX_SCALE   = 3.0

    def set_content_opacity(self, opacity):
        if getattr(self, "webview", None):
            try:
                self.webview.page().runJavaScript(
                    f"document.documentElement.style.setProperty('--card-bg-alpha','{max(0.0,min(float(opacity),1.0)):.3f}');"
                )
            except Exception:
                pass

    def __init__(self, relative_path, title):
        super().__init__()
        self.relative_path = relative_path
        self.edit_mode     = False
        self._drag_offset  = None
        self._on_drag_end  = None
        self._on_load_extra = None
        # Skalierung (Zoom) + Auto-Fit ans Inhaltsmaß
        self._scale        = 1.0
        self._natural      = None     # (w, h) Inhaltsgröße bei Zoom 1 (CSS-px)
        self._resizing     = False
        self._resize_start = None
        self._on_scale_end = None
        self.setMouseTracking(True)
        self._fit_timer = QTimer(self)
        self._fit_timer.setInterval(1000)
        self._fit_timer.timeout.connect(self._measure_natural)
        self.setWindowTitle(title)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.resize(640, 200)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.webview = QWebEngineView(self)
        self.webview.setAttribute(Qt.WA_TranslucentBackground, True)
        self.webview.setStyleSheet("background:transparent;")
        # Web-Audio (Track-Engineer-Cues) ohne User-Geste erlauben — sonst
        # blockiert QtWebEngine das autoplay-Audio im rahmenlosen Overlay.
        try:
            self.webview.settings().setAttribute(
                QWebEngineSettings.PlaybackRequiresUserGesture, False)
        except Exception:
            pass
        try:
            self.webview.page().setBackgroundColor(Qt.transparent)
        except Exception:
            pass
        layout.addWidget(self.webview)
        html_path = os.path.abspath(os.path.join(OVERLAY_DIR, self.relative_path))
        self.webview.load(QUrl.fromLocalFile(html_path))
        self.webview.loadFinished.connect(self._on_load_finished)

    def _on_load_finished(self, ok):
        if ok:
            self._apply_js_edit_mode()
            if callable(self._on_load_extra):
                self._on_load_extra()
            # Inhaltsgröße messen und Fenster passend skalieren
            QTimer.singleShot(60, self._measure_natural)
            QTimer.singleShot(300, self._measure_natural)

    # ── Skalierung / Auto-Fit ──────────────────────────────────────
    def _measure_natural(self):
        """Misst die Inhaltsgröße (CSS-px, zoom-unabhängig) und passt das
        Fenster an. Läuft nach dem Laden und periodisch (Daten ändern die
        Höhe von Standings/Relative)."""
        if not (self.isVisible() and self.webview):
            return
        if self._resizing or self._drag_offset:
            return
        js = (
            "(function(){var mr=0,mb=0,c=document.body?document.body.children:[];"
            "for(var i=0;i<c.length;i++){var el=c[i];"
            "if(el.tagName==='SCRIPT'||el.tagName==='STYLE')continue;"
            "var st=getComputedStyle(el); if(st.display==='none')continue;"
            "var r=el.getBoundingClientRect();"
            "if(r.width&&r.height){if(r.right>mr)mr=r.right;if(r.bottom>mb)mb=r.bottom;}}"
            "return [Math.ceil(mr),Math.ceil(mb)];})()"
        )
        def cb(res):
            try:
                w, h = float(res[0]), float(res[1])
            except Exception:
                return
            if w > 1 and h > 1:
                self._natural = (w + 6.0, h + 6.0)   # kleiner Puffer für Eck-Griff
                self._fit_to_content()
        try:
            self.webview.page().runJavaScript(js, cb)
        except Exception:
            pass

    def set_scale(self, scale):
        self._scale = max(self.MIN_SCALE, min(self.MAX_SCALE, float(scale)))
        if self.webview:
            try:
                self.webview.setZoomFactor(self._scale)
            except Exception:
                pass
        self._fit_to_content()

    def _fit_to_content(self):
        if not self._natural:
            return
        w = max(40, round(self._natural[0] * self._scale))
        h = max(30, round(self._natural[1] * self._scale))
        if abs(self.width() - w) > 2 or abs(self.height() - h) > 2:
            self.resize(w, h)

    def _in_resize_zone(self, pos):
        return (pos.x() >= self.width() - self.RESIZE_ZONE
                and pos.y() >= self.height() - self.RESIZE_ZONE)

    def showEvent(self, event):
        # Beim Einblenden Zoom setzen und den Inhalt neu vermessen; ab dann haelt
        # der Fit-Timer die Fenstergroesse am Inhalt (auch nach einem Wechsel
        # auf einen Bildschirm mit anderer Skalierung).
        super().showEvent(event)
        if self.webview:
            try:
                self.webview.setZoomFactor(self._scale)
            except Exception:
                pass
        self._measure_natural()
        if not self._fit_timer.isActive():
            self._fit_timer.start()

    def hideEvent(self, event):
        self._fit_timer.stop()
        super().hideEvent(event)

    def _apply_js_edit_mode(self):
        if self.webview:
            self.webview.page().runJavaScript(
                f"if(window.setEditMode)window.setEditMode({str(self.edit_mode).lower()});"
            )

    def _update_click_through(self):
        _set_click_through(int(self.winId()), not self.edit_mode)

    def set_edit_mode(self, enabled):
        self.edit_mode = enabled
        self.setAttribute(Qt.WA_TransparentForMouseEvents, not enabled)
        if self.webview:
            self.webview.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setCursor(Qt.OpenHandCursor if enabled else Qt.ArrowCursor)
        if not enabled:
            self._drag_offset = None
        self._update_click_through()
        self._apply_js_edit_mode()

    def mousePressEvent(self, event):
        if self.edit_mode and event.button() == Qt.LeftButton:
            # Untere rechte Ecke = Resize, sonst Verschieben
            if self._natural and self._in_resize_zone(event.pos()):
                self._resizing = True
                self._resize_start = (event.globalPos(), self._scale)
                self.setCursor(Qt.SizeFDiagCursor)
                event.accept()
                return
            self.setCursor(Qt.ClosedHandCursor)
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.edit_mode and self._resizing and self._resize_start and self._natural:
            start_gp, start_scale = self._resize_start
            d = event.globalPos() - start_gp
            rel = max(d.x() / self._natural[0], d.y() / self._natural[1])
            self.set_scale(start_scale + rel)
            event.accept()
            return
        if self.edit_mode and self._drag_offset and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPos() - self._drag_offset)
            event.accept()
            return
        if self.edit_mode and not (event.buttons() & Qt.LeftButton):
            in_zone = self._natural and self._in_resize_zone(event.pos())
            self.setCursor(Qt.SizeFDiagCursor if in_zone else Qt.OpenHandCursor)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.edit_mode and event.button() == Qt.LeftButton:
            if self._resizing:
                self._resizing = False
                self._resize_start = None
                self.setCursor(Qt.OpenHandCursor)
                if callable(self._on_scale_end):
                    self._on_scale_end(self)
                event.accept()
                return
            self.setCursor(Qt.OpenHandCursor)
            self._drag_offset = None
            if callable(self._on_drag_end):
                self._on_drag_end(self)
            event.accept()
        else:
            super().mouseReleaseEvent(event)


# =============================================================
# OverlayManager
# =============================================================

class _ReorderList(QListWidget):
    """QListWidget mit Drag-and-Drop-Reihenfolge (InternalMove).

    Emittiert ``reordered`` NACH einem abgeschlossenen Drop. Während des Drops
    ist ``in_drop`` True, damit das itemChanged-Signal (Sichtbarkeit) nicht
    fälschlich auf die durch den Move neu erzeugten Items reagiert.
    """
    reordered = pyqtSignal()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.in_drop = False
        self.setDragDropMode(QAbstractItemView.InternalMove)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setUniformItemSizes(True)

    def dropEvent(self, event):
        self.in_drop = True
        try:
            super().dropEvent(event)
        finally:
            self.in_drop = False
        self.reordered.emit()


class OverlayManager(QWidget):
    # (key, label, file, category, code, accent_color)
    # Akzentfarben = die 7 echten Segmentfarben des Logo-Bogens (Rev-Arc), direkt
    # aus app/idash_logo.png gesampelt und gleichmaessig ueber die Liste verteilt:
    # die Overlay-Liste laeuft von oben (gruen) nach unten (rotorange) den Bogen
    # entlang — wie der Tacho im Logo.
    #   #48CC80 · #B8BC44 · #DCB430 · #ECA82C · #E89430 · #E48034 · #E06C3C
    # Beim Umsortieren/Ergaenzen der Liste die Farben mitziehen (Reihenfolge = Bogen).
    OVERLAYS = [
        ("standings", "Standings",       "standings.html", "Timing",    "ST", "#48CC80"),
        ("relative",  "Relative",        "relative.html",  "Timing",    "RL", "#B8BC44"),
        # ("lap_spread", "Lap Spread", "lap_spread_mock.html", "Timing", "LS", "#B8BC44"),
        # ^ Ivo 2026-07-14: vorerst aus dem Manager raus (WIP vom Rig) — später wieder rein.
        ("wind",      "Wind / Env",      "wind.html",      "Awareness", "WE", "#DCB430"),
        ("hud",       "Digital Dash",    "hud.html",       "Driving",   "DD", "#ECA82C"),
        ("strategy",  "Fuel Calc",       "strategy.html",  "Strategy",  "FC", "#E89430"),
        ("coaching",  "Track Engineer",  "coaching.html",  "Coaching",  "TE", "#E48034"),
        ("focus_car", "Focus Car",       "focus_car.html", "Spectating","FO", "#E06C3C"),
    ]
    # Editions-Gate: in Lite erscheinen Full-only-Overlays gar nicht erst
    # (kein Ausgrauen, kein Teaser — die Kachel existiert schlicht nicht).
    # Welche das sind, steht zentral in edition.FULL_ONLY_OVERLAYS.
    OVERLAYS = [o for o in OVERLAYS if edition.overlay_enabled(o[0])]
    HEADER_H = 60
    LOGO_H = 44        # Logo in der Topbar; fuellt den 60px-Header ohne ihn zu sprengen
    COL_HEADER_H = 92  # gemeinsame Höhe der drei Spalten-Header (links/Mitte/rechts) -> ein Baseline

    # Der Updater arbeitet im Hintergrund (Netz!) und meldet sich per Signal im
    # GUI-Thread zurueck — sonst fröre das Fenster ein, bis der Server antwortet.
    _update_checked  = pyqtSignal(object, object, bool)   # (Release|None, Fehlertext|None, vom Nutzer ausgeloest)
    _update_progress = pyqtSignal(int)                    # Download in Prozent
    _update_staged   = pyqtSignal(object, object)         # (entpackter Ordner|None, Fehlertext|None)

    def __init__(self):
        super().__init__()
        self.setWindowTitle("iDash Studio" + ("" if edition.is_full() else " · Lite"))
        self.setWindowIcon(QIcon(LOGO_PATH))

        self.hud_overlay       = None
        self.relative_overlay  = None
        self.lap_spread_overlay = None
        self.standings_overlay = None
        self.wind_overlay      = None
        self.strategy_overlay  = None
        self.coaching_overlay  = None
        self.focus_car_overlay = None
        self.comparer_window   = None
        self.camera_director_window = None

        self.current_opacity  = 0.9
        self._drag_offset     = None
        self._selected_key    = "relative"
        self._dark_theme      = True
        self._filter          = "all"
        self._te_recording    = False
        self._te_playing      = False
        self._te_record_btn   = None
        self._te_play_btn     = None
        self._te_pre_btn      = None
        self._te_pre_sliders: list      = []
        self._nav_frames: dict          = {}
        self._code_tiles: dict          = {}
        self._overlay_switches: dict    = {}
        self._preview_webview: QWebEngineView = None
        self._right_scroll: QScrollArea = None
        self._center_title_lbl: QLabel  = None
        self._center_badge_lbl: QLabel  = None
        self._right_vis_toggle: ToggleSwitch = None
        self._statusbar_count: QLabel   = None
        self._live_badge: QLabel        = None
        self._outer_layout              = None
        self._btn_maximize              = None
        self._btn_gear                  = None
        self._update_busy               = False
        self._update_cancel             = False
        self._update_dialog             = None
        self._update_checked.connect(self._on_update_checked)
        self._update_progress.connect(self._on_update_progress)
        self._update_staged.connect(self._on_update_staged)

        self.layout_path  = LAYOUT_PATH
        self.layout_state = self._load_layout_state()
        set_lang(self.layout_state.get("ui_lang", "de"))   # gespeicherte UI-Sprache
        saved_opacity = self.layout_state.get("opacity")
        if isinstance(saved_opacity, (int, float)):
            self.current_opacity = max(0.0, min(float(saved_opacity), 1.0))

        global ACTIVE_ACCENT
        ACTIVE_ACCENT = accent_for(self.layout_state)
        self._build_ui()
        self._apply_theme()   # QSS mit dem gespeicherten Akzent neu aufbauen
        QTimer.singleShot(300, self._restore_visible_overlays)
        # Updates: erst Reste eines eingespielten Updates wegraeumen, dann still
        # nach einer neuen Version sehen — beides nach dem Hochfahren, damit der
        # Start nicht wartet.
        QTimer.singleShot(3000, self._finish_pending_update)
        if self_update.enabled():
            QTimer.singleShot(4000, self._start_update_check)
        # Per-Auto-Layout: aktuelles Auto vom Server pollen und Layout umschalten.
        self._active_car       = self.layout_state.get("active_car")
        self._car_status_path  = STATUS_PATH
        self._car_status_mtime = None
        self._car_poll = QTimer(self)
        self._car_poll.setInterval(1500)
        self._car_poll.timeout.connect(self._poll_current_car)
        QTimer.singleShot(1500, self._car_poll.start)   # erst nach dem Restore

    # ── Theme ─────────────────────────────────────────────────

    def _tokens(self):
        base = TOKENS_DARK if self._dark_theme else TOKENS_LIGHT
        return dict(base, accent=ACTIVE_ACCENT)

    def _style_wordmark(self):
        """Wortmarke aus den Theme-Tokens einfaerben: 'i' im Akzent (= das heisse
        Ende des Logo-Bogens), 'Dash' in der Textfarbe. Vorher war 'Dash' hart auf
        Standings-Blau (#4A8EC4) — diese Farbe kommt im Logo nicht mehr vor und biss
        sich; ausserdem folgte die Wortmarke so nie dem Theme-Wechsel."""
        if getattr(self, "_wm_i", None) is None:
            return
        t = self._tokens()
        base = "font-size:24px; font-weight:800; letter-spacing:-0.02em; color:%s;"
        self._wm_i.setStyleSheet(base % t["accent"])
        self._wm_dash.setStyleSheet(base % t["t1"])

    def _apply_theme(self):
        QApplication.instance().setStyleSheet(_build_qss(self._tokens()))
        self._style_wordmark()
        t = self._tokens()
        if self._preview_webview:
            bg = "#111827" if self._dark_theme else "#1a1e25"
            self._preview_webview.setStyleSheet(f"background:{bg};")
            try:
                self._preview_webview.page().setBackgroundColor(QColor(bg))
            except Exception:
                pass
        self._btn_dark.setProperty("active", self._dark_theme)
        self._btn_dark.style().unpolish(self._btn_dark)
        self._btn_dark.style().polish(self._btn_dark)
        self._btn_light.setProperty("active", not self._dark_theme)
        self._btn_light.style().unpolish(self._btn_light)
        self._btn_light.style().polish(self._btn_light)
        self._refresh_all_tiles()

    def _toggle_theme(self, dark):
        self._dark_theme = dark
        self._apply_theme()

    def _set_nav(self, name):
        """Header-Nav: schaltet den Hauptbereich um. 'Team Driving' zeigt das
        Team-Cockpit. Insights wird erst beim ersten Klick geladen und bei
        erneutem Öffnen neu geladen (frische Aufzeichnungen)."""
        if name == NAV_TEAM:
            self._reload_teams_page()
            self._main_stack.setCurrentIndex(2)
        elif name == "Insights":
            if self._insights_view is None:
                self._insights_view = QWebEngineView()
                self._insights_view.load(self._tool_url("insights.html"))
                self._insights_page.layout().addWidget(self._insights_view)
            else:
                self._insights_view.reload()
            self._main_stack.setCurrentIndex(1)
        else:
            self._main_stack.setCurrentIndex(0)
        for lbl, btn in self._nav_btns.items():
            btn.setProperty("active", lbl == name)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    # ── Build UI ──────────────────────────────────────────────

    # ── Team-Driving-Seite ───────────────────────────────────────────
    #
    # Traegt das Team-Cockpit (siehe unten) ueber die volle Breite.

    def _build_teams_page(self):
        page = QWidget()
        page.setObjectName("TeamsPage")
        root = QVBoxLayout(page)
        root.setContentsMargins(26, 22, 26, 26)
        root.addWidget(self._build_team_cockpit())
        return page

    # ── Team-Cockpit ─────────────────────────────────────────────────
    #
    # Web-Ansicht (overlays/team_cockpit.html) mit denselben Karten wie Insights.
    # Drei Ebenen (Teams -> Rennen -> Fahrer) laufen im HTML; Daten kommen aus
    # /api/team_history, Aufräumen (Rennen/Team löschen) über /api/team_delete.

    def _build_team_cockpit(self):
        """Team-Cockpit als Web-Ansicht — nutzt EXAKT dieselben Karten wie Insights
        (overlays/team_cockpit.html), damit das Bild einheitlich ist. Daten/Delete
        laufen ueber /api/team_history bzw. /api/team_delete (Server-Instanz)."""
        from PyQt5.QtGui import QColor
        self._tc_web = QWebEngineView()
        self._tc_web.setObjectName("TcWeb")
        try:
            # transparent, damit es sich in die TeamsPage einfuegt (kein weisser Blitz)
            self._tc_web.page().setBackgroundColor(QColor(0, 0, 0, 0))
        except Exception:
            pass
        self._tc_web.load(self._tool_url("team_cockpit.html"))
        return self._tc_web

    def _reload_teams_page(self):
        """Cockpit beim Wechsel auf den Tab frisch laden: holt /api/team_history
        neu, danach aktualisiert sich die Seite selbst."""
        if getattr(self, "_tc_web", None) is not None:
            self._tc_web.reload()

    def _build_ui(self):
        self.setMinimumSize(1060, 660)
        self.resize(1220, 760)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        # Resize-Griff unten rechts (rahmenloses Fenster hat keine Ränder)
        self._size_grip = QSizeGrip(self)
        self._size_grip.setFixedSize(18, 18)
        self._size_grip.setToolTip(tr("Fenstergröße ziehen"))

        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(8, 8, 8, 8)
        self._outer_layout.setSpacing(0)

        root = QFrame()
        root.setObjectName("RootPanel")
        self._outer_layout.addWidget(root)

        vbox = QVBoxLayout(root)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        stripe = QFrame()
        stripe.setObjectName("TopStripe")
        stripe.setFixedHeight(4)
        vbox.addWidget(stripe)
        vbox.addWidget(self._build_header())

        body = QWidget()
        body_hl = QHBoxLayout(body)
        body_hl.setContentsMargins(0, 0, 0, 0)
        body_hl.setSpacing(0)
        body_hl.addWidget(self._build_left_panel())
        body_hl.addWidget(self._build_center_panel(), 1)
        body_hl.addWidget(self._build_right_panel())

        # Header-Nav schaltet den Hauptbereich um:
        # Overlays-Workspace (0) / Insights (1) / Team Driving (2)
        self._main_stack = QStackedWidget()
        self._main_stack.addWidget(body)
        self._insights_page = QWidget()
        _ipl = QVBoxLayout(self._insights_page)
        _ipl.setContentsMargins(0, 0, 0, 0)
        self._insights_view = None
        self._main_stack.addWidget(self._insights_page)

        # Team Driving (2): das Team-Cockpit. In Lite gar nicht bauen: der
        # Nav-Tab existiert dort nicht, _set_nav kann Index 2 also nie anspringen.
        self._teams_page = None
        if edition.is_full():
            self._teams_page = self._build_teams_page()
            self._main_stack.addWidget(self._teams_page)

        vbox.addWidget(self._main_stack, 1)
        vbox.addWidget(self._build_status_bar())

        QTimer.singleShot(200, lambda: self._select_overlay(self._selected_key, initial=True))

    # ── Header ────────────────────────────────────────────────

    def _build_header(self):
        hdr = QFrame()
        hdr.setObjectName("Header")
        hdr.setFixedHeight(self.HEADER_H)
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(22, 0, 14, 0)
        hl.setSpacing(0)

        # Logo-Icon vor der Wortmarke. pixmap() statt scaled(): respektiert den
        # Device-Pixel-Ratio (AA_UseHighDpiPixmaps ist gesetzt), bleibt also auf
        # HiDPI-Schirmen scharf — die Quelle ist 1024px.
        logo_lbl = QLabel()
        logo_lbl.setPixmap(QIcon(LOGO_PATH).pixmap(self.LOGO_H, self.LOGO_H))
        logo_lbl.setFixedSize(self.LOGO_H, self.LOGO_H)
        hl.addWidget(logo_lbl)
        hl.addSpacing(13)

        # Wortmarke
        wm_col = QVBoxLayout()
        wm_col.setSpacing(2)
        wm_col.setContentsMargins(0, 0, 0, 0)
        wm_row = QHBoxLayout()
        wm_row.setSpacing(0)
        wm_row.setContentsMargins(0, 0, 0, 0)
        self._wm_i    = QLabel("i")
        self._wm_dash = QLabel("Dash")
        self._style_wordmark()
        wm_row.addWidget(self._wm_i)
        wm_row.addWidget(self._wm_dash)
        wm_row.addStretch()
        sub = QLabel("OVERLAY WORKSPACE")
        sub.setObjectName("AppSub")
        wm_col.addStretch()
        wm_col.addLayout(wm_row)
        wm_col.addWidget(sub)
        wm_col.addStretch()
        hl.addLayout(wm_col)
        hl.addSpacing(28)

        # Nav tabs
        nav_frame = QFrame()
        nav_frame.setObjectName("NavTabs")
        nav_hl = QHBoxLayout(nav_frame)
        nav_hl.setContentsMargins(3, 3, 3, 3)
        nav_hl.setSpacing(2)
        self._nav_btns = {}
        # Lite: kein "Team Driving" (Team-Cockpit).
        nav_items = [("Overlays", True)]
        if edition.is_full():
            nav_items.append((NAV_TEAM, False))
        nav_items.append(("Insights", False))
        for label, active in nav_items:
            btn = QPushButton(label)
            btn.setObjectName("NavTab")
            btn.setProperty("active", active)
            btn.clicked.connect(lambda _=False, n=label: self._set_nav(n))
            self._nav_btns[label] = btn
            nav_hl.addWidget(btn)
        hl.addWidget(nav_frame)
        hl.addStretch()

        # Theme toggle
        theme_frame = QFrame()
        theme_frame.setObjectName("NavTabs")
        theme_hl = QHBoxLayout(theme_frame)
        theme_hl.setContentsMargins(3, 3, 3, 3)
        theme_hl.setSpacing(2)
        self._btn_dark  = QPushButton("☾")
        self._btn_light = QPushButton("☀")
        for btn, dark in [(self._btn_dark, True), (self._btn_light, False)]:
            btn.setObjectName("ThemeBtn")
            btn.setProperty("active", dark == self._dark_theme)
            btn.clicked.connect(lambda _, d=dark: self._toggle_theme(d))
            theme_hl.addWidget(btn)
        hl.addWidget(theme_frame)
        hl.addSpacing(8)

        # Sprach-Dropdown (wirkt nach Neustart → gesamte UI konsistent)
        self._lang_combo = QComboBox()
        self._lang_combo.setObjectName("LangCombo")
        self._lang_combo.setFixedHeight(30)
        cur = get_lang()
        for i, (code, name) in enumerate(LANGUAGES):
            self._lang_combo.addItem(name, code)
            if code == cur:
                self._lang_combo.setCurrentIndex(i)
        self._lang_combo.currentIndexChanged.connect(self._on_lang_selected)
        hl.addWidget(self._lang_combo)
        hl.addSpacing(10)

        # Zahnrad-Menue. Leuchtet gruen, sobald ein Update bereitliegt.
        self._btn_gear = QPushButton("⚙")
        self._btn_gear.setObjectName("TopIconBtn")
        self._btn_gear.setToolTip(tr("Updates"))
        gear_menu = QMenu(self)
        gear_menu.addAction(tr("Auf Updates prüfen"), lambda: self._start_update_check(manual=True))
        self._btn_gear.setMenu(gear_menu)
        hl.addWidget(self._btn_gear)
        hl.addSpacing(6)

        # Minimize / Maximize / Close
        self._btn_minimize = QPushButton("─")
        self._btn_minimize.setObjectName("BtnMaximize")   # gleiche Optik
        self._btn_minimize.setToolTip("In die Taskleiste minimieren")
        self._btn_minimize.clicked.connect(self.showMinimized)
        hl.addWidget(self._btn_minimize)
        hl.addSpacing(4)
        self._btn_maximize = QPushButton("⬜")
        self._btn_maximize.setObjectName("BtnMaximize")
        self._btn_maximize.clicked.connect(self._toggle_maximize)
        hl.addWidget(self._btn_maximize)
        hl.addSpacing(4)
        btn_close = QPushButton("✕")
        btn_close.setObjectName("BtnClose")
        btn_close.clicked.connect(QApplication.instance().quit)
        hl.addWidget(btn_close)
        return hdr

    # ── Left panel ────────────────────────────────────────────

    def _build_left_panel(self):
        panel = QFrame()
        panel.setObjectName("LeftPanel")
        panel.setFixedWidth(272)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        # Panel header
        hdr_w = QWidget()
        hdr_w.setFixedHeight(self.COL_HEADER_H)
        hdr_vl = QVBoxLayout(hdr_w)
        hdr_vl.setContentsMargins(16, 14, 16, 14)
        hdr_vl.setSpacing(10)

        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        lbl = QLabel(tr("Overlays"))
        lbl.setObjectName("LeftHeader")
        top_row.addWidget(lbl)
        self._live_badge = QLabel("0 live")
        self._live_badge.setObjectName("LiveBadge")
        top_row.addWidget(self._live_badge)
        top_row.addStretch()
        hdr_vl.addLayout(top_row)

        # Filter tabs
        filter_frame = QFrame()
        filter_frame.setObjectName("FilterTabs")
        filter_hl = QHBoxLayout(filter_frame)
        filter_hl.setContentsMargins(3, 3, 3, 3)
        filter_hl.setSpacing(2)
        for label, fkey in [("All", "all"), ("Active", "on"), ("Pinned", "fav")]:
            btn = QPushButton(label)
            btn.setObjectName("FilterBtn")
            btn.setProperty("active", fkey == self._filter)
            btn.clicked.connect(lambda _, k=fkey: self._set_filter(k))
            filter_hl.addWidget(btn)
        hdr_vl.addWidget(filter_frame)
        vbox.addWidget(hdr_w)

        # Overlay list (scrollable)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        list_w = QWidget()
        self._list_vbox = QVBoxLayout(list_w)
        self._list_vbox.setContentsMargins(10, 0, 10, 12)
        self._list_vbox.setSpacing(4)
        self._list_vbox.setAlignment(Qt.AlignTop)
        for key, label, _, cat, code, accent in self.OVERLAYS:
            row = self._make_overlay_row(key, label, cat, code, accent)
            self._nav_frames[key] = row
            self._list_vbox.addWidget(row)
        self._list_vbox.addStretch()
        scroll.setWidget(list_w)
        vbox.addWidget(scroll, 1)

        # Footer
        footer = QFrame()
        footer.setObjectName("LeftFooter")
        fvl = QVBoxLayout(footer)
        fvl.setContentsMargins(0, 8, 0, 12)
        fvl.setSpacing(0)

        div = QFrame()
        div.setObjectName("LeftDivider")
        fvl.addWidget(div)

        # Edit mode
        edit_row = QFrame()
        edit_row.setObjectName("GlobalRow")
        edit_hl = QHBoxLayout(edit_row)
        edit_hl.setContentsMargins(16, 8, 16, 4)
        edit_hl.setSpacing(8)
        edit_lbl = QLabel(tr("Edit Layout"))
        edit_lbl.setObjectName("GlobalLabel")
        self.chk_edit = ToggleSwitch(green=False)
        self.chk_edit.toggled.connect(self.on_edit_mode_changed)
        edit_hl.addWidget(edit_lbl, 1)
        edit_hl.addWidget(self.chk_edit)
        fvl.addWidget(edit_row)

        # Layout pro Auto (Positionen + welche Overlays offen je Fahrzeug merken)
        car_row = QFrame()
        car_row.setObjectName("GlobalRow")
        car_hl = QHBoxLayout(car_row)
        car_hl.setContentsMargins(16, 4, 16, 4)
        car_hl.setSpacing(8)
        car_lbl = QLabel("Layout pro Auto")
        car_lbl.setObjectName("GlobalLabel")
        self.chk_per_car = ToggleSwitch(green=True)
        self.chk_per_car.setChecked(bool(self.layout_state.get("per_car_layout", True)))
        self.chk_per_car.toggled.connect(self._on_per_car_toggled)
        car_hl.addWidget(car_lbl, 1)
        car_hl.addWidget(self.chk_per_car)
        fvl.addWidget(car_row)

        # Global opacity
        op_row = QFrame()
        op_row.setObjectName("GlobalRow")
        op_hl = QHBoxLayout(op_row)
        op_hl.setContentsMargins(16, 2, 16, 2)
        op_hl.setSpacing(6)
        op_lbl = QLabel(tr("Global Alpha"))
        op_lbl.setObjectName("GlobalLabel")
        self.lbl_global_opacity = QLabel(f"{int(self.current_opacity*100)}%")
        self.lbl_global_opacity.setObjectName("OpacityValue")
        op_hl.addWidget(op_lbl, 1)
        op_hl.addWidget(self.lbl_global_opacity)
        fvl.addWidget(op_row)

        op_sl_row = QFrame()
        op_sl_row.setObjectName("GlobalRow")
        op_sl_hl = QHBoxLayout(op_sl_row)
        op_sl_hl.setContentsMargins(16, 0, 16, 2)
        self.slider_global_opacity = QSlider(Qt.Horizontal)
        self.slider_global_opacity.setRange(0, 100)
        self.slider_global_opacity.setSingleStep(5)
        self.slider_global_opacity.setValue(int(self.current_opacity * 100))
        self.slider_global_opacity.valueChanged.connect(self.on_global_opacity_changed)
        op_sl_hl.addWidget(self.slider_global_opacity)
        fvl.addWidget(op_sl_row)

        # Design aller Overlays: klassisch oder Broadcast (jederzeit zurueckschaltbar)
        th_row = QFrame()
        th_row.setObjectName("GlobalRow")
        th_hl = QHBoxLayout(th_row)
        th_hl.setContentsMargins(16, 6, 16, 2)
        th_hl.setSpacing(8)
        th_lbl = QLabel(tr("Design"))
        th_lbl.setObjectName("GlobalLabel")
        th_hl.addWidget(th_lbl, 1)
        seg = QFrame()
        seg.setObjectName("SegTabs")
        seg_hl = QHBoxLayout(seg)
        seg_hl.setContentsMargins(2, 2, 2, 2)
        seg_hl.setSpacing(2)
        self._theme_btns = {}
        for name, label in (("classic", tr("Klassisch")), ("broadcast", "Broadcast")):
            btn = QPushButton(label)
            btn.setObjectName("SegBtn")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, n=name: self._set_theme(n))
            self._theme_btns[name] = btn
            seg_hl.addWidget(btn)
        th_hl.addWidget(seg)
        fvl.addWidget(th_row)

        # Akzentfarbe (Kopfbalken, Hervorhebungen) — wirkt im Broadcast-Design
        self._accent_row = QFrame()
        self._accent_row.setObjectName("GlobalRow")
        ac_hl = QHBoxLayout(self._accent_row)
        ac_hl.setContentsMargins(16, 4, 16, 6)
        ac_hl.setSpacing(5)
        ac_lbl = QLabel(tr("Akzent"))
        ac_lbl.setObjectName("GlobalLabel")
        ac_hl.addWidget(ac_lbl, 1)
        self._accent_btns = {}
        for color, name in ACCENT_PRESETS:
            sw = QPushButton()
            sw.setFixedSize(18, 18)
            sw.setCursor(Qt.PointingHandCursor)
            sw.setToolTip(tr(name))
            sw.clicked.connect(lambda _=False, c=color: self._set_accent(c))
            self._accent_btns[color] = sw
            ac_hl.addWidget(sw)
        more = QPushButton("…")
        more.setObjectName("AccentMore")
        more.setCursor(Qt.PointingHandCursor)
        more.setToolTip(tr("Eigene Farbe wählen"))
        more.clicked.connect(self._pick_accent)
        ac_hl.addWidget(more)
        fvl.addWidget(self._accent_row)
        self._refresh_theme_controls()

        div2 = QFrame()
        div2.setObjectName("LeftDivider")
        fvl.addWidget(div2)

        # ── Werkzeuge: kompakte Icon-Reihe (statt einzelner Textzeilen) ──
        tools_lbl = QLabel(tr("Werkzeuge"))
        tools_lbl.setObjectName("SecLabel")
        fvl.addWidget(tools_lbl)
        tools_row = QFrame()
        tools_row.setObjectName("GlobalRow")
        tools_hl = QHBoxLayout(tools_row)
        tools_hl.setContentsMargins(16, 0, 16, 10)
        tools_hl.setSpacing(8)
        btn_cam = QPushButton("▣\n" + tr("Kamera"))
        btn_cam.setObjectName("ToolIcon")
        btn_cam.setToolTip(tr("Kamera-Regie"))
        btn_cam.clicked.connect(self.open_camera_director)
        tools_hl.addWidget(btn_cam, 1)
        btn_cmp = QPushButton("⚙\n" + tr("Comparer"))
        btn_cmp.setObjectName("ToolIcon")
        btn_cmp.setToolTip(tr("Setup Comparer"))
        btn_cmp.clicked.connect(self.open_comparer)
        tools_hl.addWidget(btn_cmp, 1)
        fvl.addWidget(tools_row)

        vbox.addWidget(footer)
        return panel

    def _make_overlay_row(self, key, label, cat, code, accent):
        is_on  = self.layout_state.get("visible", {}).get(key, False)
        frame  = QFrame()
        frame.setObjectName("OverlayRow")
        frame.setProperty("selected", False)
        frame.setProperty("on", is_on)
        frame.setCursor(Qt.PointingHandCursor)
        hl = QHBoxLayout(frame)
        hl.setContentsMargins(11, 8, 11, 8)
        hl.setSpacing(12)

        tile = CodeTile(code, accent, OVERLAY_ICONS.get(key))
        tile.set_state(False, is_on)
        self._code_tiles[key] = tile
        hl.addWidget(tile)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        name_lbl = QLabel(label)
        name_lbl.setObjectName("OverlayName")
        cat_lbl  = QLabel(cat)
        cat_lbl.setObjectName("OverlayCat")
        text_col.addWidget(name_lbl)
        text_col.addWidget(cat_lbl)
        hl.addLayout(text_col, 1)

        sw = ToggleSwitch(green=True)
        sw.setChecked(is_on)
        sw.toggled.connect(lambda checked, k=key: self._on_row_switch(k, checked))
        self._overlay_switches[key] = sw
        hl.addWidget(sw)

        frame.mousePressEvent = lambda e, k=key: (
            self._select_overlay(k) if e.button() == Qt.LeftButton else None
        )
        return frame

    def _set_filter(self, fkey):
        self._filter = fkey
        # Update filter button states
        filter_frame = self.findChild(QFrame, "FilterTabs")
        if filter_frame:
            for btn in filter_frame.findChildren(QPushButton, "FilterBtn"):
                active = (btn.text().lower()[:3] == fkey[:3] or
                          (fkey == "all" and btn.text() == "All") or
                          (fkey == "on"  and btn.text() == "Active") or
                          (fkey == "fav" and btn.text() == "Pinned"))
                btn.setProperty("active", active)
                btn.style().unpolish(btn)
                btn.style().polish(btn)
        for key, *_ in self.OVERLAYS:
            row = self._nav_frames.get(key)
            if not row:
                continue
            is_on = self.layout_state.get("visible", {}).get(key, False)
            if fkey == "on":
                row.setVisible(is_on)
            else:
                row.setVisible(True)

    def _on_lang_selected(self, index):
        """UI-Sprache wählen. Wirkt beim NÄCHSTEN Start — dann wird die gesamte
        Oberfläche konsistent in einer Sprache gebaut (kein DE/EN-Mischbild).
        Die aktive Sprache bleibt bis zum Neustart unverändert."""
        code = self._lang_combo.itemData(index)
        if not code or code == self.layout_state.get("ui_lang", "de"):
            return
        self.layout_state["ui_lang"] = code
        self._save_layout_state()
        name = dict(LANGUAGES).get(code, code)
        QMessageBox.information(
            self, tr("Sprache"),
            tr("Die Sprache wird beim nächsten Start von iDash übernommen.")
            + f"\n\n→ {name}")

    # ── Center panel ──────────────────────────────────────────

    def _build_center_panel(self):
        panel = QFrame()
        panel.setObjectName("CenterPanel")
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)

        hdr = QFrame()
        hdr.setObjectName("CenterHeader")
        hdr.setFixedHeight(self.COL_HEADER_H)
        hdr_hl = QHBoxLayout(hdr)
        hdr_hl.setContentsMargins(18, 0, 18, 0)
        hdr_hl.setSpacing(12)

        self._center_title_lbl = QLabel("—")
        self._center_title_lbl.setObjectName("CenterTitle")
        self._center_badge_lbl = QLabel(tr("inaktiv"))
        self._center_badge_lbl.setObjectName("CenterBadge")
        self._update_center_badge(False)
        hdr_hl.addWidget(self._center_title_lbl, 0, Qt.AlignVCenter)
        hdr_hl.addWidget(self._center_badge_lbl, 0, Qt.AlignVCenter)
        hdr_hl.addStretch()

        demo_pill = QLabel("● Demo Mode")
        demo_pill.setStyleSheet(
            "background:#1a1f27; border:1px solid #222833; border-radius:14px;"
            "color:#98a1ad; font-size:9pt; font-weight:800; padding:4px 12px;"
        )
        hdr_hl.addWidget(demo_pill, 0, Qt.AlignVCenter)
        vbox.addWidget(hdr)

        # WebView preview
        self._preview_webview = QWebEngineView()
        self._preview_webview.setStyleSheet("background:#0b0d11;")
        try:
            self._preview_webview.page().setBackgroundColor(QColor("#0b0d11"))
        except Exception:
            pass
        try:
            self._preview_webview.settings().setAttribute(
                QWebEngineSettings.PlaybackRequiresUserGesture, False)
        except Exception:
            pass

        ws_script = QWebEngineScript()
        ws_script.setName("preview_fake_ws")
        ws_script.setInjectionPoint(QWebEngineScript.DocumentCreation)
        ws_script.setWorldId(QWebEngineScript.MainWorld)
        ws_script.setSourceCode("""
(function(){
    function FakeWS(url){
        var s=this; s.readyState=0;
        s.send=function(){}; s.close=function(){};
        setTimeout(function(){ s.readyState=1; if(typeof s.onopen==='function')s.onopen({}); },60);
    }
    FakeWS.CONNECTING=0;FakeWS.OPEN=1;FakeWS.CLOSING=2;FakeWS.CLOSED=3;
    window.WebSocket=FakeWS;
})();
""")
        self._preview_webview.page().scripts().insert(ws_script)
        vbox.addWidget(self._preview_webview, 1)
        return panel

    # ── Right panel ───────────────────────────────────────────

    def _build_right_panel(self):
        panel = QFrame()
        panel.setObjectName("RightPanel")
        panel.setFixedWidth(330)
        vbox = QVBoxLayout(panel)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)
        self._right_scroll = QScrollArea()
        self._right_scroll.setWidgetResizable(True)
        self._right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._right_scroll.setFrameShape(QFrame.NoFrame)
        vbox.addWidget(self._right_scroll, 1)
        return panel

    def _build_right_content(self, key):
        _, label, ovl_file, cat, code, accent = next(o for o in self.OVERLAYS if o[0] == key)
        w = QWidget()
        w.setObjectName("RightContent")
        vbox = QVBoxLayout(w)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)
        vbox.setAlignment(Qt.AlignTop)

        # Right panel header
        rp_hdr = QWidget()
        rp_hdr.setFixedHeight(self.COL_HEADER_H)
        rp_hdr_vl = QVBoxLayout(rp_hdr)
        rp_hdr_vl.setContentsMargins(18, 0, 18, 0)
        rp_hdr_vl.setSpacing(0)

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(14)
        tile = CodeTile(code, accent, OVERLAY_ICONS.get(key))
        tile.setFixedSize(42, 42)
        is_sel = (key == self._selected_key)
        is_on  = self.layout_state.get("visible", {}).get(key, False)
        tile.set_state(is_sel, is_on)
        hdr_row.addWidget(tile)

        title_col = QVBoxLayout()
        title_col.setSpacing(3)
        t_lbl = QLabel(label)
        t_lbl.setObjectName("CenterTitle")
        t_lbl.setStyleSheet("font-size:13.5pt;")
        sub_lbl = QLabel(cat)
        sub_lbl.setObjectName("OverlayCat")
        title_col.addWidget(t_lbl)
        title_col.addWidget(sub_lbl)
        hdr_row.addLayout(title_col, 1)

        self._right_vis_toggle = ToggleSwitch(green=True)
        self._right_vis_toggle.setChecked(is_on)
        self._right_vis_toggle.toggled.connect(
            lambda checked, k=key: getattr(self, f"toggle_{k}")(checked)
        )
        hdr_row.addWidget(self._right_vis_toggle)
        rp_hdr_vl.addStretch()
        rp_hdr_vl.addLayout(hdr_row)
        rp_hdr_vl.addStretch()
        vbox.addWidget(rp_hdr)

        # Divider
        d = QFrame()
        d.setObjectName("LeftDivider")
        vbox.addWidget(d)

        # Card stack
        cards_w = QWidget()
        cards_vl = QVBoxLayout(cards_w)
        cards_vl.setContentsMargins(14, 14, 14, 14)
        cards_vl.setSpacing(12)
        cards_vl.setAlignment(Qt.AlignTop)

        # ── OBS-URL card (Browser-Source-Adresse, mit Kopieren) ──
        cards_vl.addWidget(self._make_card(tr("OBS-URL"), self._build_obs_url_card(ovl_file)))

        # ── OPACITY card ──
        cards_vl.addWidget(self._make_card(tr("OPACITY"), self._build_opacity_card(key)))

        if key == "coaching":
            # ── TRACK ENGINEER: Aufnehmen / Abspielen / Töne ──
            cards_vl.addWidget(self._make_card(tr("AUFNEHMEN"), self._build_te_record_card()))
            cards_vl.addWidget(self._make_card(tr("ABSPIELEN"), self._build_te_play_card()))
            cards_vl.addWidget(self._make_card(tr("TÖNE"), self._build_te_tones_card()))
            cards_vl.addWidget(self._build_te_reset_row())
        else:
            # ── SCHRIFTGRÖSSE card ──
            cards_vl.addWidget(self._make_card(tr("SCHRIFTGRÖSSE"), self._build_fontsize_card(key)))

            # ── INPUT-VERLAUF (nur HUD: Dauer der Gas/Brems/Kupplung-Kurve links) ──
            if key == "hud":
                cards_vl.addWidget(self._make_card(tr("INPUT-VERLAUF"), self._build_trace_card(key)))

            # ── VISIBILITY card ──
            cards_vl.addWidget(self._make_card(tr("ANZEIGEN WENN"), self._build_visibility_card(key)))

            # ── FAHRER IM FENSTER (nur Relative: Anzahl vor/hinter) ──
            if key == "relative":
                cards_vl.addWidget(self._make_card(tr("FAHRER IM FENSTER"), self._build_relwindow_card()))

            # ── ANZEIGE-FENSTER (nur Standings: Multiclass Top + Fenster) ──
            if key == "standings":
                cards_vl.addWidget(self._make_card(tr("ANZEIGE-FENSTER"), self._build_stwindow_card()))

            # ── COLUMNS card (Standings/Relative: Drag-and-Drop) ──
            col_defs = COLUMN_DEFS.get(key, [])
            if col_defs:
                cards_vl.addWidget(self._make_card(tr("COLUMNS"), self._build_columns_card(key)))

            # ── HEADER / FOOTER Builder (frei konfigurierbare Felder) ──
            if key in FIELD_CATALOG:
                cards_vl.addWidget(self._make_card(tr("HEADER"), self._build_hf_builder(key, "header")))
                cards_vl.addWidget(self._make_card(tr("FOOTER"), self._build_hf_builder(key, "footer")))

        # ── UHR / RESTZEIT card (Fuel Calc: entweder/oder) ──
        if key in CLOCK_MODE_KEYS:
            cards_vl.addWidget(self._make_card(tr("UHR / RESTZEIT"), self._build_clock_card(key)))

        cards_vl.addStretch()
        vbox.addWidget(cards_w, 1)

        # Footer — Änderungen werden live übernommen & gespeichert; nur Reset.
        footer = QFrame()
        footer.setObjectName("RightFooter")
        footer_hl = QHBoxLayout(footer)
        footer_hl.setContentsMargins(14, 13, 14, 13)
        footer_hl.setSpacing(9)
        btn_reset = QPushButton(tr("Auf Standard zurücksetzen"))
        btn_reset.setObjectName("BtnReset")
        btn_reset.clicked.connect(lambda _=False, k=key: self._reset_overlay_config(k))
        footer_hl.addWidget(btn_reset, 1)
        vbox.addWidget(footer)
        return w

    def _reset_overlay_config(self, key):
        """Setzt ALLE Einstellungen des gewählten Overlays auf Standard zurück
        (Opacity, Schriftgröße, Spalten, Anzeigen-wenn, Uhr-Modus, Header/Footer-
        Felder, Fenstergrößen, Coaching-Werte). Der An/Aus-Zustand bleibt
        unangetastet. Wird live angewandt und gespeichert."""
        # Pro-Overlay-Buckets (dict[key])
        for d in ("overlay_opacity", "font_scale", "input_trace_sec", "columns", "col_order",
                  "visibility_mode", "clock_mode", "header_fields", "footer_fields"):
            bucket = self.layout_state.get(d)
            if isinstance(bucket, dict) and key in bucket:
                del bucket[key]
        # Flache, overlay-spezifische Keys
        if key == "relative":
            self.layout_state.pop("relative_window", None)
        if key == "standings":
            self.layout_state.pop("standings_window", None)
        if key == "coaching":
            for k in self._TE_STATE_KEYS:
                self.layout_state.pop(k, None)
        self._save_layout_state()

        # Live neu anwenden (alles ohne Eintrag → Default)
        self._push_columns_to_overlay(key)
        self._push_visibility_mode(key)
        self._push_clock_mode(key)
        self._push_fontsize(key)
        self._push_trace(key)
        self._push_header_footer(key)
        self._push_standings_window(key)
        opacity = self._get_overlay_opacity(key)
        win = getattr(self, f"{key}_overlay", None)
        if win:
            win.set_content_opacity(opacity)
        if key == "coaching":
            self._send_te_cmd("set_volume", volume=0.6)
            self._send_te_prebeep()   # Pre-Beeps auf Default zurück
            self._send_te_tones()     # Töne auf Default zurück

        # Vorschau komplett mit den Defaults neu befüllen (deckt Opacity,
        # Spalten, Header/Footer, Relative-/Standings-Fenster in einem ab)
        if key == self._selected_key:
            self._inject_demo_data(key)

        # Rechtes Panel neu aufbauen (verzögert → kein Crash, siehe Helper)
        self._rebuild_right_panel(key)

    def _rebuild_right_panel(self, key):
        """Baut das rechte Config-Panel VERZÖGERT neu auf (nächster Event-Loop-
        Tick). Wichtig: wird dies direkt aus dem Signal-Handler eines Kind-
        Widgets (Liste/Button/Menü-Action) aufgerufen, würde setWidget das alte
        Panel — und damit das gerade feuernde Widget — synchron zerstören → Crash.
        QTimer.singleShot(0, …) lässt den Handler erst sauber zurückkehren."""
        if not self._right_scroll:
            return
        def _do(k=key):
            if not (self._right_scroll and k == self._selected_key):
                return
            sb = self._right_scroll.verticalScrollBar()
            pos = sb.value() if sb else 0
            self._right_scroll.setWidget(self._build_right_content(k))
            # Scroll-Position nach dem Re-Layout wiederherstellen, damit man
            # nicht bei jedem Hinzufügen/Entfernen nach oben springt.
            def _restore():
                sb2 = self._right_scroll.verticalScrollBar() if self._right_scroll else None
                if sb2:
                    sb2.setValue(min(pos, sb2.maximum()))
            QTimer.singleShot(0, _restore)
        QTimer.singleShot(0, _do)

    def _make_card(self, title, content_widget):
        card = QFrame()
        card.setObjectName("ConfigCard")
        eff = QGraphicsDropShadowEffect(card)
        eff.setBlurRadius(22)
        eff.setColor(QColor(0, 0, 0, 150))
        eff.setOffset(0, 5)
        card.setGraphicsEffect(eff)
        vl = QVBoxLayout(card)
        vl.setContentsMargins(18, 16, 18, 18)
        vl.setSpacing(11)
        lbl = QLabel(title)
        lbl.setObjectName("CardLabel")
        vl.addWidget(lbl)
        vl.addWidget(content_widget)
        return card

    @staticmethod
    def _http_port():
        """HTTP-Port fuer OBS Browser Sources (overlay_config.json / ENV / 6912)."""
        try:
            import telemetry_server
            return telemetry_server.HTTP_PORT
        except Exception:
            return 6912

    def _obs_url(self, ovl_file):
        return f"http://localhost:{self._http_port()}/{ovl_file}"

    def _build_obs_url_card(self, ovl_file):
        """Read-only Adressfeld der OBS Browser Source + Kopieren-Button."""
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)
        edit = QLineEdit(self._obs_url(ovl_file))
        edit.setObjectName("ObsUrlField")
        edit.setReadOnly(True)
        edit.setCursorPosition(0)
        edit.setToolTip(tr("Adresse dieses Overlays fuer eine OBS Browser Source"))
        row.addWidget(edit, 1)

        btn = QPushButton(tr("Kopieren"))
        btn.setObjectName("BtnCopyUrl")
        btn.setCursor(Qt.PointingHandCursor)

        def _copy(_=False, e=edit, b=btn):
            QApplication.clipboard().setText(e.text())
            e.selectAll()
            b.setText(tr("Kopiert!"))
            QTimer.singleShot(1400, lambda b=b: b.setText(tr("Kopieren")))

        btn.clicked.connect(_copy)
        row.addWidget(btn)
        vl.addLayout(row)
        return w

    def _build_opacity_card(self, key):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)
        per_opacity = self._get_overlay_opacity(key)
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(tr("Overlay Opacity"))
        lbl.setObjectName("RightRowLabel")
        val_lbl = QLabel(f"{int(per_opacity*100)}%")
        val_lbl.setObjectName("OpacityValue")
        row.addWidget(lbl, 1)
        row.addWidget(val_lbl)
        vl.addLayout(row)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(0, 100)
        sl.setSingleStep(5)
        sl.setValue(int(per_opacity * 100))
        sl.valueChanged.connect(
            lambda v, k=key, lbl=val_lbl: self._on_per_overlay_opacity(k, v, lbl)
        )
        vl.addWidget(sl)
        return w

    def _get_fontsize_index(self, key):
        try:
            return int(self.layout_state.get("font_scale", {}).get(key, 10))
        except Exception:
            return 10

    def _build_fontsize_card(self, key):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)
        idx = self._get_fontsize_index(key)
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(tr("Basis-Schriftgröße"))
        lbl.setObjectName("RightRowLabel")
        val_lbl = QLabel(str(idx))
        val_lbl.setObjectName("OpacityValue")
        row.addWidget(lbl, 1)
        row.addWidget(val_lbl)
        vl.addLayout(row)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(7, 16)
        sl.setSingleStep(1)
        sl.setValue(idx)
        sl.valueChanged.connect(
            lambda v, k=key, lbl=val_lbl: self._on_fontsize_changed(k, v, lbl)
        )
        vl.addWidget(sl)
        return w

    def _on_fontsize_changed(self, key, value, lbl):
        self.layout_state.setdefault("font_scale", {})[key] = int(value)
        self._save_layout_state()
        lbl.setText(str(int(value)))
        self._push_fontsize(key)

    def _push_fontsize(self, key):
        scale = self._get_fontsize_index(key) / 10.0
        js = (f"document.documentElement.style.setProperty("
              f"'--font-scale','{scale:.3f}');")
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    # ── Input-Verlauf (HUD): wie lange man die Inputs links sieht ────────
    _TRACE_DEFAULT_SEC = 2.5

    def _get_trace_sec(self, key) -> float:
        try:
            v = float(self.layout_state.get("input_trace_sec", {}).get(key, self._TRACE_DEFAULT_SEC))
            return max(0.5, min(10.0, v))   # max 10 s — wie Regler und hud.html
        except Exception:
            return self._TRACE_DEFAULT_SEC

    def _build_trace_card(self, key):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)
        sec = self._get_trace_sec(key)
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(tr("Dauer des Verlaufs"))
        lbl.setObjectName("RightRowLabel")
        val_lbl = QLabel(f"{sec:.1f} s")
        val_lbl.setObjectName("OpacityValue")
        row.addWidget(lbl, 1)
        row.addWidget(val_lbl)
        vl.addLayout(row)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(5, 100)                 # 0,5 – 10,0 s in 0,5-Schritten (Wert ÷10)
        sl.setSingleStep(5)
        sl.setPageStep(5)
        sl.setValue(int(round(sec * 10)))
        sl.valueChanged.connect(
            lambda v, k=key, lb=val_lbl: self._on_trace_changed(k, v, lb)
        )
        vl.addWidget(sl)
        return w

    def _on_trace_changed(self, key, value, lbl):
        sec = max(0.5, min(10.0, int(value) / 10.0))
        self.layout_state.setdefault("input_trace_sec", {})[key] = sec
        self._save_layout_state()
        lbl.setText(f"{sec:.1f} s")
        self._push_trace(key)

    def _push_trace(self, key):
        sec = self._get_trace_sec(key)
        js = f"window.__setInputTraceSec && window.__setInputTraceSec({sec:.3f});"
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    def _build_visibility_card(self, key):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(4)
        saved = self.layout_state.get("visibility_mode", {}).get(key, "race_and_replay")
        grp = QButtonGroup(w)
        for mk, ml in [("always","Immer"),("race_and_replay","Rennen & Replay"),
                       ("race","Nur Rennen"),("replay","Nur Replay")]:
            rb = QRadioButton(tr(ml))
            rb.setChecked(mk == saved)
            rb.toggled.connect(lambda checked, k=key, m=mk: self._on_mode_changed(k, m, checked))
            grp.addButton(rb)
            vl.addWidget(rb)
        return w

    # ── Generisches Builder-Element (Spalten / Header / Footer) ──

    def _build_field_builder(self, active, pool, on_reorder, on_remove, on_add,
                             categorized=False):
        """Einheitliches Bedien-Element: aktive Liste (Drag-Reorder, Doppelklick
        entfernt) + '+ Hinzufügen'-Menü mit den freien Feldern.
        active: [(key,label)]  ·  pool: [(key,label,cat)]
        on_reorder(order_keys) · on_remove(key) · on_add(key)."""
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)

        lst = _ReorderList()
        lst.setObjectName("ColList")
        for k, label in active:
            it = QListWidgetItem(tr(label))
            it.setData(Qt.UserRole, k)
            it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsDragEnabled)
            lst.addItem(it)
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        lst.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)

        def _fit():
            rh = lst.sizeHintForRow(0)
            pitch = (rh if rh and rh > 0 else 28) + 4
            lst.setFixedHeight(pitch * max(1, lst.count()) + 2 * lst.frameWidth() + 6)
        _fit(); QTimer.singleShot(0, _fit)

        def _on_reordered():
            order = [lst.item(i).data(Qt.UserRole) for i in range(lst.count())]
            on_reorder([k for k in order if k])
        lst.reordered.connect(_on_reordered)

        def _on_double(item):
            on_remove(item.data(Qt.UserRole))
        lst.itemDoubleClicked.connect(_on_double)
        vl.addWidget(lst)

        hint = QLabel(tr("Doppelklick entfernt · Ziehen zum Sortieren"))
        hint.setStyleSheet("font-size:8pt;color:#5d646e;")
        vl.addWidget(hint)

        add_btn = QPushButton(tr("+ Feld hinzufügen ▾"))
        add_btn.setObjectName("ResetBtn")
        if not pool:
            add_btn.setEnabled(False)
        else:
            menu = QMenu(add_btn)
            if categorized:
                cats = {}
                for k, label, cat in pool:
                    cats.setdefault(cat, []).append((k, label))
                for cat, items in cats.items():
                    sub = menu.addMenu(tr(cat))
                    for k, label in items:
                        sub.addAction(tr(label)).triggered.connect(
                            lambda _=False, kk=k: on_add(kk))
            else:
                for k, label, _cat in pool:
                    menu.addAction(tr(label)).triggered.connect(
                        lambda _=False, kk=k: on_add(kk))
            add_btn.clicked.connect(
                lambda _=False, m=menu, b=add_btn:
                    m.exec_(b.mapToGlobal(QPoint(0, b.height()))))
        vl.addWidget(add_btn)
        return w

    # ── Spalten: aktive/versteckte Mengen + Mutatoren (Werte FIX) ──

    def _col_visible(self, key, k):
        vis = self.layout_state.get("columns", {}).get(key, {})
        if k in vis:
            return bool(vis[k])
        return next((d for ck, _, d in COLUMN_DEFS.get(key, []) if ck == k), True)

    def _col_ordered_keys(self, key):
        all_k = [k for k, _, _ in COLUMN_DEFS.get(key, [])]
        so = self.layout_state.get("col_order", {}).get(key, [])
        return [k for k in so if k in all_k] + [k for k in all_k if k not in so]

    def _col_active(self, key):
        return [k for k in self._col_ordered_keys(key) if self._col_visible(key, k)]

    def _col_hidden(self, key):
        return [k for k in self._col_ordered_keys(key) if not self._col_visible(key, k)]

    def _col_set_order(self, key, visible_order):
        self.layout_state.setdefault("col_order", {})[key] = \
            list(visible_order) + self._col_hidden(key)
        self._save_layout_state()
        self._push_columns_to_overlay(key)

    def _col_remove(self, key, k):
        self.layout_state.setdefault("columns", {}).setdefault(key, {})[k] = False
        self.layout_state.setdefault("col_order", {})[key] = \
            self._col_active(key) + self._col_hidden(key)
        self._save_layout_state()
        self._push_columns_to_overlay(key)
        self._rebuild_right_panel(key)

    def _col_add(self, key, k):
        self.layout_state.setdefault("columns", {}).setdefault(key, {})[k] = True
        others = [x for x in self._col_active(key) if x != k]
        self.layout_state.setdefault("col_order", {})[key] = \
            others + [k] + [h for h in self._col_hidden(key) if h != k]
        self._save_layout_state()
        self._push_columns_to_overlay(key)
        self._rebuild_right_panel(key)

    def _build_columns_card(self, key):
        info   = {k: lbl for k, lbl, _ in COLUMN_DEFS.get(key, [])}
        active = [(k, info.get(k, k)) for k in self._col_active(key)]
        pool   = [(k, info.get(k, k), None) for k in self._col_hidden(key)]
        return self._build_field_builder(
            active, pool, categorized=False,
            on_reorder=lambda order: self._col_set_order(key, order),
            on_remove=lambda k: self._col_remove(key, k),
            on_add=lambda k: self._col_add(key, k),
        )

    # ── Header/Footer Feld-Builder (frei konfigurierbar) ──────

    def _hf_list(self, key, target):
        """Aktuelle Feldliste für header/footer (mit Default-Fallback)."""
        store = self.layout_state.get(target + "_fields", {})
        if isinstance(store.get(key), list):
            return list(store[key])
        return list(HF_DEFAULTS.get(key, {}).get(target, []))

    def _hf_save(self, key, target, fields):
        self.layout_state.setdefault(target + "_fields", {})[key] = list(fields)
        self._save_layout_state()
        self._push_header_footer(key)

    def _push_header_footer(self, key):
        if key not in FIELD_CATALOG:
            return
        hdr = json.dumps(self._hf_list(key, "header"))
        ftr = json.dumps(self._hf_list(key, "footer"))
        js = (f"if(window.setHeaderFields)window.setHeaderFields({hdr});"
              f"if(window.setFooterFields)window.setFooterFields({ftr});")
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    def _build_hf_builder(self, key, target):
        info   = {fk: (lbl, cat) for fk, lbl, cat in FIELD_CATALOG.get(key, [])}
        active = [(fk, info[fk][0]) for fk in self._hf_list(key, target) if fk in info]
        used   = set(self._hf_list(key, "header")) | set(self._hf_list(key, "footer"))
        pool   = [(fk, lbl, cat) for fk, lbl, cat in FIELD_CATALOG.get(key, []) if fk not in used]
        return self._build_field_builder(
            active, pool, categorized=True,
            on_reorder=lambda order: self._hf_save(key, target, order),
            on_remove=lambda fk: self._hf_remove(key, target, fk),
            on_add=lambda fk: self._hf_add(key, target, fk),
        )

    def _hf_remove(self, key, target, field):
        self._hf_save(key, target, [f for f in self._hf_list(key, target) if f != field])
        self._rebuild_right_panel(key)

    def _hf_add(self, key, target, field):
        # Feld nur an EINEM Ort: aus dem anderen Ziel entfernen
        other = "footer" if target == "header" else "header"
        self.layout_state.setdefault(other + "_fields", {})[key] = \
            [f for f in self._hf_list(key, other) if f != field]
        cur = self._hf_list(key, target)
        if field not in cur:
            cur.append(field)
        self._hf_save(key, target, cur)
        self._rebuild_right_panel(key)

    # ── Relative: Fenstergröße (Autos vor/hinter) ─────────────

    def _relwin(self):
        rw = self.layout_state.get("relative_window", {})
        a = int(rw.get("ahead", 2)) if isinstance(rw, dict) else 2
        b = int(rw.get("behind", 2)) if isinstance(rw, dict) else 2
        return max(0, min(a, 12)), max(0, min(b, 12))

    def _set_relwin(self, ahead, behind):
        self.layout_state["relative_window"] = {"ahead": int(ahead), "behind": int(behind)}
        self._save_layout_state()   # Server liest die Datei und passt das Fenster live an
        if self._selected_key == "relative":
            self._inject_demo_data("relative")   # Vorschau sofort anpassen

    def _make_stepper(self, label, value, lo, hi, on_change):
        row = QFrame()
        row.setObjectName("RightRow")
        hl = QHBoxLayout(row)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        lbl = QLabel(label)
        lbl.setObjectName("RightRowLabel")
        hl.addWidget(lbl, 1)
        state = {"v": int(value)}
        val_lbl = QLabel(str(state["v"]))
        val_lbl.setObjectName("OpacityValue")
        val_lbl.setAlignment(Qt.AlignCenter)
        val_lbl.setMinimumWidth(26)
        btn_minus = QPushButton("−")
        btn_plus  = QPushButton("+")
        for b in (btn_minus, btn_plus):
            b.setObjectName("MoveBtn")
            b.setFixedSize(26, 24)
        def upd(delta):
            nv = max(lo, min(hi, state["v"] + delta))
            if nv == state["v"]:
                return
            state["v"] = nv
            val_lbl.setText(str(nv))
            on_change(nv)
        btn_minus.clicked.connect(lambda: upd(-1))
        btn_plus.clicked.connect(lambda: upd(+1))
        hl.addWidget(btn_minus)
        hl.addWidget(val_lbl)
        hl.addWidget(btn_plus)
        return row

    def _build_relwindow_card(self):
        a, b = self._relwin()
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)
        vl.addWidget(self._make_stepper(
            tr("Fahrer voraus"), a, 0, 12,
            lambda v: self._set_relwin(v, self._relwin()[1])))
        vl.addWidget(self._make_stepper(
            tr("Fahrer dahinter"), b, 0, 12,
            lambda v: self._set_relwin(self._relwin()[0], v)))
        hint = QLabel(tr("Anzahl Autos vor und hinter dir im Relative-Fenster."))
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(hint)
        return w

    # ── Standings: Multiclass-Anzeigefenster ──────────────────

    def _stwin(self):
        d = self.layout_state.get("standings_window", {})
        if not isinstance(d, dict):
            d = {}
        def g(key, dflt):
            try:
                return max(0, min(int(d.get(key, dflt)), 30))
            except (TypeError, ValueError):
                return dflt
        return g("own_top", 3), g("ahead", 3), g("behind", 3), g("other_top", 3)

    def _set_stwin(self, own_top, ahead, behind, other_top):
        self.layout_state["standings_window"] = {
            "own_top": int(own_top), "ahead": int(ahead),
            "behind": int(behind), "other_top": int(other_top),
        }
        self._save_layout_state()
        self._push_standings_window("standings")
        if self._selected_key == "standings":
            self._inject_demo_data("standings")

    def _push_standings_window(self, key):
        if key != "standings":
            return
        ot, a, b, xt = self._stwin()
        cfg = {"ownTop": ot, "ahead": a, "behind": b, "otherTop": xt}
        js = f"if(window.setStandingsWindow)window.setStandingsWindow({json.dumps(cfg)});"
        win = getattr(self, "standings_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    def _build_stwindow_card(self):
        ot, a, b, xt = self._stwin()
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(7)

        def section(text):
            l = QLabel(text)
            l.setStyleSheet("font-size:8pt;font-weight:700;color:#4A8EC4;letter-spacing:0.08em;")
            return l

        vl.addWidget(section(tr("EIGENE KLASSE")))
        vl.addWidget(self._make_stepper(tr("Top"), ot, 0, 30,
            lambda v: self._set_stwin(v, self._stwin()[1], self._stwin()[2], self._stwin()[3])))
        vl.addWidget(self._make_stepper(tr("Vor mir"), a, 0, 30,
            lambda v: self._set_stwin(self._stwin()[0], v, self._stwin()[2], self._stwin()[3])))
        vl.addWidget(self._make_stepper(tr("Hinter mir"), b, 0, 30,
            lambda v: self._set_stwin(self._stwin()[0], self._stwin()[1], v, self._stwin()[3])))
        vl.addWidget(section(tr("ANDERE KLASSEN")))
        vl.addWidget(self._make_stepper(tr("Top"), xt, 0, 30,
            lambda v: self._set_stwin(self._stwin()[0], self._stwin()[1], self._stwin()[2], v)))
        hint = QLabel(tr("Eigene Klasse: Leader + Fenster um dich. Andere Klassen: nur Leader."))
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(hint)
        return w

    def _build_clock_card(self, key):
        """Single-Choice: oben rechts entweder die Uhr ODER die Restzeit."""
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(4)
        saved = self.layout_state.get("clock_mode", {}).get(key, "clock")
        grp = QButtonGroup(w)
        for mk, ml in [("clock", "Uhr (HH:MM)"),
                       ("time_remaining", "Restzeit (HH:MM:SS)"),
                       ("stint_time", "Stint-Zeit (HH:MM:SS)")]:
            rb = QRadioButton(tr(ml))
            rb.setChecked(mk == saved)
            rb.toggled.connect(
                lambda checked, k=key, m=mk: self._on_clock_mode_changed(k, m, checked)
            )
            grp.addButton(rb)
            vl.addWidget(rb)
        return w

    # ── Track Engineer config cards ───────────────────────────

    @staticmethod
    def _style_te_button(btn, active, accent):
        if active:
            btn.setStyleSheet(
                f"QPushButton{{background:{accent};border:none;border-radius:9px;"
                f"color:#fff;font-size:10pt;font-weight:700;padding:9px;text-align:center;}}")
        else:
            btn.setStyleSheet(
                "QPushButton{background:rgba(255,255,255,0.04);"
                "border:1px solid rgba(255,255,255,0.10);border-radius:9px;"
                "color:#d1d5db;font-size:10pt;font-weight:600;padding:9px;text-align:center;}"
                "QPushButton:hover{background:rgba(255,255,255,0.08);}")

    def _build_te_record_card(self):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(8)
        btn = QPushButton(tr("●  Aufnahme starten") if not self._te_recording else tr("●  Aufnahme läuft – stoppen"))
        btn.setCheckable(True)
        btn.setChecked(self._te_recording)
        self._style_te_button(btn, self._te_recording, "#D04F33")
        btn.toggled.connect(self._on_te_record_toggled)
        self._te_record_btn = btn
        vl.addWidget(btn)
        hint = QLabel(tr("Auf leerem Server (Solo / Training) fahren. Runden mit Incident "
                         "werden automatisch verworfen, die schnellste saubere Runde wird zur Referenz."))
        hint.setObjectName("RightRowLabel")
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(hint)
        return w

    def _build_te_play_card(self):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(10)
        btn = QPushButton(tr("▶  Coach starten") if not self._te_playing else tr("▶  Coach läuft – stoppen"))
        btn.setCheckable(True)
        btn.setChecked(self._te_playing)
        self._style_te_button(btn, self._te_playing, "#4A8EC4")
        btn.toggled.connect(self._on_te_play_toggled)
        self._te_play_btn = btn
        vl.addWidget(btn)

        lead = float(self.layout_state.get("te_lead_time") or 0.25)
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(tr("Lead-Time"))
        lbl.setObjectName("RightRowLabel")
        val_lbl = QLabel(f"{lead:.2f}s")
        val_lbl.setObjectName("OpacityValue")
        row.addWidget(lbl, 1)
        row.addWidget(val_lbl)
        vl.addLayout(row)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(5, 60)          # 0.05 .. 0.60 s
        sl.setSingleStep(1)
        sl.setValue(int(round(lead * 100)))
        sl.valueChanged.connect(lambda v, l=val_lbl: self._on_te_lead_time(v, l))
        vl.addWidget(sl)
        hint = QLabel(tr("Vorlauf des Pieps vor dem Punkt. Skaliert automatisch mit dem Tempo."))
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(hint)

        # ── Lautstärke ──
        vol = float(self.layout_state.get("te_volume", 0.6))
        vrow = QHBoxLayout()
        vrow.setSpacing(8)
        vlbl = QLabel(tr("Lautstärke"))
        vlbl.setObjectName("RightRowLabel")
        vval_lbl = QLabel(f"{int(round(vol * 100))}%")
        vval_lbl.setObjectName("OpacityValue")
        vrow.addWidget(vlbl, 1)
        vrow.addWidget(vval_lbl)
        vl.addLayout(vrow)
        vsl = QSlider(Qt.Horizontal)
        vsl.setRange(0, 100)
        vsl.setSingleStep(5)
        vsl.setValue(int(round(vol * 100)))
        vsl.valueChanged.connect(lambda v, l=vval_lbl: self._on_te_volume(v, l))
        vl.addWidget(vsl)

        # ── Pre-Beep (nur Bremse) ──
        # count kurze Countdown-Töne im Abstand interval vor dem Bremspunkt, dann
        # der Bremston ("LOS") auf höherer Tonhöhe. offset zum Feinjustieren.
        # Nur Bremse — Gas bleibt beim einzelnen Piep.
        sep = QFrame(); sep.setFrameShape(QFrame.HLine); sep.setObjectName("CardSep")
        sep.setStyleSheet("color:rgba(255,255,255,0.08);margin-top:6px;")
        vl.addWidget(sep)
        pre_on = bool(self.layout_state.get("te_pre_enabled", True))
        pbtn = QPushButton(tr("◉  Pre-Beep (Bremse)"))
        pbtn.setCheckable(True)
        pbtn.setChecked(pre_on)
        self._style_te_button(pbtn, pre_on, "#4A8EC4")
        pbtn.toggled.connect(self._on_te_pre_enabled)
        self._te_pre_btn = pbtn
        vl.addWidget(pbtn)
        phint = QLabel(tr("Countdown-Töne vor dem Bremspunkt. Nur für die Bremse."))
        phint.setWordWrap(True)
        phint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(phint)

        # Anzahl (1..10)
        pcount = int(self.layout_state.get("te_pre_count", 3))
        crow = QHBoxLayout(); crow.setSpacing(8)
        clbl = QLabel(tr("Anzahl")); clbl.setObjectName("RightRowLabel")
        cval = QLabel(str(pcount)); cval.setObjectName("OpacityValue")
        crow.addWidget(clbl, 1); crow.addWidget(cval)
        vl.addLayout(crow)
        csl = QSlider(Qt.Horizontal)
        csl.setRange(1, 10); csl.setSingleStep(1)
        csl.setValue(pcount)
        csl.valueChanged.connect(lambda v, l=cval: self._on_te_pre_count(v, l))
        vl.addWidget(csl)

        # Intervall (0.20 .. 1.50 s)
        pint = float(self.layout_state.get("te_pre_interval", 0.7))
        irow = QHBoxLayout(); irow.setSpacing(8)
        ilbl = QLabel(tr("Intervall")); ilbl.setObjectName("RightRowLabel")
        ival = QLabel(f"{pint:.2f}s"); ival.setObjectName("OpacityValue")
        irow.addWidget(ilbl, 1); irow.addWidget(ival)
        vl.addLayout(irow)
        isl = QSlider(Qt.Horizontal)
        isl.setRange(20, 150); isl.setSingleStep(5)
        isl.setValue(int(round(pint * 100)))
        isl.valueChanged.connect(lambda v, l=ival: self._on_te_pre_interval(v, l))
        vl.addWidget(isl)

        # Offset (-0.50 .. +0.50 s)
        poff = float(self.layout_state.get("te_pre_offset", 0.0))
        orow = QHBoxLayout(); orow.setSpacing(8)
        olbl = QLabel(tr("Offset")); olbl.setObjectName("RightRowLabel")
        oval = QLabel(f"{poff:+.2f}s"); oval.setObjectName("OpacityValue")
        orow.addWidget(olbl, 1); orow.addWidget(oval)
        vl.addLayout(orow)
        osl = QSlider(Qt.Horizontal)
        osl.setRange(-50, 50); osl.setSingleStep(5)
        osl.setValue(int(round(poff * 100)))
        osl.valueChanged.connect(lambda v, l=oval: self._on_te_pre_offset(v, l))
        vl.addWidget(osl)
        ohint = QLabel(tr("Feinjustierung: negativ = früher, positiv = später."))
        ohint.setWordWrap(True)
        ohint.setStyleSheet("font-size:8.5pt;color:#6b7280;")
        vl.addWidget(ohint)

        # Slider nur aktiv, wenn Pre-Beeps eingeschaltet sind
        self._te_pre_sliders = [csl, isl, osl]
        for s in self._te_pre_sliders:
            s.setEnabled(pre_on)
        return w

    def _on_te_record_toggled(self, checked):
        self._te_recording = checked
        if checked and self._te_playing:
            self._te_playing = False
            if self._te_play_btn:
                self._te_play_btn.blockSignals(True)
                self._te_play_btn.setChecked(False)
                self._te_play_btn.setText(tr("▶  Coach starten"))
                self._style_te_button(self._te_play_btn, False, "#4A8EC4")
                self._te_play_btn.blockSignals(False)
            self.te_play(False)
        self.te_record(checked)
        if self._te_record_btn:
            self._te_record_btn.setText(tr("●  Aufnahme läuft – stoppen") if checked else tr("●  Aufnahme starten"))
            self._style_te_button(self._te_record_btn, checked, "#D04F33")

    def _on_te_play_toggled(self, checked):
        self._te_playing = checked
        if checked and self._te_recording:
            self._te_recording = False
            if self._te_record_btn:
                self._te_record_btn.blockSignals(True)
                self._te_record_btn.setChecked(False)
                self._te_record_btn.setText(tr("●  Aufnahme starten"))
                self._style_te_button(self._te_record_btn, False, "#D04F33")
                self._te_record_btn.blockSignals(False)
            self.te_record(False)
        self.te_play(checked)
        if self._te_play_btn:
            self._te_play_btn.setText(tr("▶  Coach läuft – stoppen") if checked else tr("▶  Coach starten"))
            self._style_te_button(self._te_play_btn, checked, "#4A8EC4")

    def _on_te_lead_time(self, value, val_lbl):
        lead = value / 100.0
        self.layout_state["te_lead_time"] = lead
        self._save_layout_state()
        val_lbl.setText(f"{lead:.2f}s")
        if self._te_playing:
            self._send_te_cmd("play_start", lead_time=lead,
                              volume=self.layout_state.get("te_volume", 0.6))

    def _on_te_volume(self, value, val_lbl):
        vol = value / 100.0
        self.layout_state["te_volume"] = vol
        self._save_layout_state()
        val_lbl.setText(f"{int(value)}%")
        # Lautstärke live anwenden (auch ohne aktiven Play-Modus)
        self._send_te_cmd("set_volume", volume=vol)

    def _on_te_pre_enabled(self, checked):
        self.layout_state["te_pre_enabled"] = bool(checked)
        self._save_layout_state()
        self._style_te_button(self._te_pre_btn, checked, "#4A8EC4")
        for s in self._te_pre_sliders:
            s.setEnabled(bool(checked))
        self._send_te_prebeep()   # count=0 wenn aus

    def _on_te_pre_count(self, value, val_lbl):
        self.layout_state["te_pre_count"] = int(value)
        self._save_layout_state()
        val_lbl.setText(str(int(value)))
        self._send_te_prebeep()

    def _on_te_pre_interval(self, value, val_lbl):
        iv = value / 100.0
        self.layout_state["te_pre_interval"] = iv
        self._save_layout_state()
        val_lbl.setText(f"{iv:.2f}s")
        self._send_te_prebeep()

    def _on_te_pre_offset(self, value, val_lbl):
        ov = value / 100.0
        self.layout_state["te_pre_offset"] = ov
        self._save_layout_state()
        val_lbl.setText(f"{ov:+.2f}s")
        self._send_te_prebeep()

    # ── TÖNE-Card: Frequenz + Länge je Cue-Ton ──
    def _build_te_tones_card(self):
        w = QWidget()
        vl = QVBoxLayout(w)
        vl.setContentsMargins(0, 0, 0, 0)
        vl.setSpacing(6)
        # (Titel, Schlüssel, Hz-min, Hz-max, ms-min, ms-max)
        sections = [
            ("Pre-Bremse", "pre",   100, 2000, 20, 300),
            ("Bremse LOS", "start", 100, 2500, 20, 500),
            ("Gas",        "gas",   100, 2000, 20, 300),
        ]
        for i, (title, key, hz_lo, hz_hi, ms_lo, ms_hi) in enumerate(sections):
            head = QLabel(tr(title))
            head.setStyleSheet("font-size:10pt;font-weight:600;color:#c9d1d9;"
                               + ("margin-top:8px;" if i else ""))
            vl.addWidget(head)
            d = self._TE_TONE_DEFAULTS[key]
            self._tone_slider_row(vl, tr("Frequenz"), f"te_tone_{key}_hz", d["hz"], hz_lo, hz_hi, "%d Hz")
            self._tone_slider_row(vl, tr("Länge"),    f"te_tone_{key}_ms", d["ms"], ms_lo, ms_hi, "%d ms")
        hint = QLabel(tr("Frequenz und Länge der Cue-Töne. Sofort im Overlay hörbar."))
        hint.setWordWrap(True)
        hint.setStyleSheet("font-size:8.5pt;color:#6b7280;margin-top:4px;")
        vl.addWidget(hint)
        return w

    def _tone_slider_row(self, vl, label, ls_key, default, lo, hi, fmt):
        val = int(self.layout_state.get(ls_key, default))
        row = QHBoxLayout()
        row.setSpacing(8)
        lbl = QLabel(label)
        lbl.setObjectName("RightRowLabel")
        vlbl = QLabel(fmt % val)
        vlbl.setObjectName("OpacityValue")
        row.addWidget(lbl, 1)
        row.addWidget(vlbl)
        vl.addLayout(row)
        sl = QSlider(Qt.Horizontal)
        sl.setRange(lo, hi)
        sl.setSingleStep(10)
        sl.setValue(val)
        sl.valueChanged.connect(lambda v, k=ls_key, l=vlbl, f=fmt: self._on_te_tone(k, v, l, f))
        vl.addWidget(sl)

    def _on_te_tone(self, ls_key, value, val_lbl, fmt):
        self.layout_state[ls_key] = int(value)
        self._save_layout_state()
        val_lbl.setText(fmt % int(value))
        self._send_te_tones()

    # ── Reset nur der Coach-Einstellungen (Lead-Time, Lautstärke, Pre-Beep, Töne) ──
    def _build_te_reset_row(self):
        w = QWidget()
        hl = QHBoxLayout(w)
        hl.setContentsMargins(0, 2, 0, 0)
        btn = QPushButton(tr("↺  Coach-Einstellungen zurücksetzen"))
        btn.setObjectName("BtnReset")
        btn.clicked.connect(lambda _=False: self._reset_te_settings())
        hl.addWidget(btn)
        return w

    def _reset_te_settings(self):
        """Setzt nur die Track-Engineer-Werte (Lead-Time, Lautstärke, Pre-Beep,
        Töne) auf Standard zurück — live angewandt, gespeichert, Panel neu."""
        for k in self._TE_STATE_KEYS:
            self.layout_state.pop(k, None)
        self._save_layout_state()
        self._send_te_cmd("set_volume", volume=0.6)
        self._send_te_prebeep()   # Pre-Beep-Defaults
        self._send_te_tones()     # Ton-Defaults
        self._rebuild_right_panel("coaching")

    # ── Selection & preview ───────────────────────────────────

    def _select_overlay(self, key, initial=False):
        self._selected_key = key
        for k, frame in self._nav_frames.items():
            sel = (k == key)
            frame.setProperty("selected", sel)
            frame.style().unpolish(frame)
            frame.style().polish(frame)
        self._refresh_all_tiles()
        label = next((lbl for k, lbl, *_ in self.OVERLAYS if k == key), key)
        self._center_title_lbl.setText(label)
        is_on = self.layout_state.get("visible", {}).get(key, False)
        self._update_center_badge(is_on)
        content = self._build_right_content(key)
        self._right_scroll.setWidget(content)
        self._load_preview(key)

    def _refresh_all_tiles(self):
        for key, _, _, _, _, _ in self.OVERLAYS:
            tile = self._code_tiles.get(key)
            if tile:
                is_sel = (key == self._selected_key)
                is_on  = self.layout_state.get("visible", {}).get(key, False)
                tile.set_state(is_sel, is_on)

    def _load_preview(self, key):
        html_file = next((f for k, _, f, *_ in self.OVERLAYS if k == key), None)
        if not html_file:
            return
        try:
            self._preview_webview.loadFinished.disconnect()
        except Exception:
            pass
        def _on_loaded(ok, k=key):
            if not ok or k != self._selected_key:
                return
            self._center_preview()   # Overlay mittig ins Vorschaufenster rücken
            QTimer.singleShot(350, lambda kk=k: self._inject_demo_data(kk))
        self._preview_webview.loadFinished.connect(_on_loaded)
        self._preview_webview.load(QUrl.fromLocalFile(
            os.path.abspath(os.path.join(OVERLAY_DIR, html_file))
        ))

    def _center_preview(self):
        """Zentriert das Overlay im Vorschaufenster — NUR in der Vorschau; die
        echten Overlay-Fenster bleiben unberührt. Der Body wird zur Flex-Mitte,
        wodurch das (in-flow) Wrapper-Element mittig statt oben links sitzt."""
        if not self._preview_webview:
            return
        self._preview_webview.page().runJavaScript(
            "(function(){var id='__idash_pv_center';"
            "var s=document.getElementById(id)||document.createElement('style');"
            "s.id=id;s.textContent='html,body{height:100%!important;margin:0!important;}"
            "body{display:flex!important;align-items:center!important;"
            "justify-content:center!important;overflow:hidden!important;"
            "background:radial-gradient(130% 95% at 50% 28%,#262d3a 0%,#0a0c10 66%),"
            "repeating-linear-gradient(0deg,transparent 0 31px,rgba(255,255,255,.055) 31px 32px),"
            "repeating-linear-gradient(90deg,transparent 0 31px,rgba(255,255,255,.055) 31px 32px)!important;}';"
            "if(!s.parentNode)document.head.appendChild(s);})();"
        )

    def _inject_demo_data(self, key):
        if key != self._selected_key:
            return
        payload = DEMO_PAYLOADS.get(key)
        if not payload:
            return
        # Relative: Demo-Liste auf das eingestellte Fenster (vor/hinter) zuschneiden
        if key == "relative":
            a, b = self._relwin()
            rel = payload.get("relative", [])
            me_i = next((i for i, r in enumerate(rel) if r.get("me")), len(rel) // 2)
            payload = {**payload, "relative": rel[max(0, me_i - a): me_i + b + 1]}
        js = [
            "if(window.setVisibilityMode)window.setVisibilityMode('always');",
            f"if(window.handleMessage)window.handleMessage({json.dumps(json.dumps(payload))});",
            "document.body.style.visibility='visible';",
        ]
        defs = self._defs_for(key)
        if defs:
            sv = self.layout_state.get("columns", {}).get(key, {})
            so = self.layout_state.get("col_order", {}).get(key, [])
            all_k = [k for k, _, _ in defs]
            cfg   = {ck: sv.get(ck, dflt) for ck, _, dflt in defs}
            order = [k for k in so if k in all_k] + [k for k in all_k if k not in so]
            js.append(f"if(window.setColumns)window.setColumns({json.dumps(cfg)});")
            js.append(f"if(window.setColumnOrder)window.setColumnOrder({json.dumps(order)});")
        if key in CLOCK_MODE_KEYS:
            mode = self.layout_state.get("clock_mode", {}).get(key, "clock")
            js.append(f"if(window.setClockMode)window.setClockMode('{mode}');")
        if key in FIELD_CATALOG:
            js.append(f"if(window.setHeaderFields)window.setHeaderFields({json.dumps(self._hf_list(key,'header'))});")
            js.append(f"if(window.setFooterFields)window.setFooterFields({json.dumps(self._hf_list(key,'footer'))});")
        if key == "standings":
            ot, a, b, xt = self._stwin()
            js.append("if(window.setStandingsWindow)window.setStandingsWindow("
                      f"{json.dumps({'ownTop':ot,'ahead':a,'behind':b,'otherTop':xt})});")
        fscale = self._get_fontsize_index(key) / 10.0
        js.append(f"document.documentElement.style.setProperty('--font-scale','{fscale:.3f}');")
        js.insert(0, self._theme_js())
        self._preview_webview.page().runJavaScript("\n".join(js))
        self._preview_webview.page().runJavaScript(
            f"document.documentElement.style.setProperty('--card-bg-alpha','{self._get_overlay_opacity(key):.3f}');"
        )

    def _update_center_badge(self, is_visible):
        if not self._center_badge_lbl:
            return
        t = self._tokens()
        if is_visible:
            self._center_badge_lbl.setText(tr("aktiv"))
            self._center_badge_lbl.setStyleSheet(
                f"font-size:8pt;font-weight:700;border-radius:0;padding:2px 9px;"
                f"background:rgba({_accent_rgb()},0.16);"
                f"border:1px solid rgba({_accent_rgb()},0.30);color:{t['accent']};"
            )
        else:
            self._center_badge_lbl.setText(tr("inaktiv"))
            self._center_badge_lbl.setStyleSheet(
                f"font-size:8pt;font-weight:700;border-radius:0;padding:2px 9px;"
                f"background:{t['panel2']};border:1px solid {t['border']};color:{t['t3']};"
            )

    # ── Status bar ────────────────────────────────────────────

    def _build_status_bar(self):
        bar = QFrame()
        bar.setObjectName("StatusBar")
        bar.setFixedHeight(28)
        hl = QHBoxLayout(bar)
        hl.setContentsMargins(16, 0, 16, 0)
        hl.setSpacing(0)

        dot = QLabel("●")
        dot.setStyleSheet("color:#2fd07f; font-size:7pt;")
        hl.addWidget(dot)
        hl.addSpacing(6)

        lbl = QLabel("iRacing · — Hz")
        lbl.setObjectName("StatusBarText")
        hl.addWidget(lbl)

        for txt in ["  /  Spa-Francorchamps", "  /  Endurance"]:
            sep = QLabel(txt)
            sep.setObjectName("StatusBarText")
            hl.addWidget(sep)

        self._statusbar_car = QLabel("")
        self._statusbar_car.setObjectName("StatusBarText")
        hl.addWidget(self._statusbar_car)

        hl.addStretch()

        self._statusbar_count = QLabel(f"0 / {len(self.OVERLAYS)} {tr('aktiv')}")
        self._statusbar_count.setObjectName("StatusBarCount")
        hl.addWidget(self._statusbar_count)

        hl.addSpacing(16)
        ver = QLabel(f"iDash v{APP_VERSION}")
        ver.setObjectName("StatusBarVer")
        hl.addWidget(ver)
        return bar

    def _update_status_bar(self):
        if not self._statusbar_count:
            return
        n = sum(1 for k, *_ in self.OVERLAYS if self.layout_state.get("visible", {}).get(k, False))
        self._statusbar_count.setText(f"{n} / {len(self.OVERLAYS)} {tr('aktiv')}")
        if self._live_badge:
            self._live_badge.setText(f"{n} live")

    # ── Maximize ──────────────────────────────────────────────

    def _toggle_maximize(self):
        if self.isMaximized():
            self._outer_layout.setContentsMargins(8, 8, 8, 8)
            self.showNormal()
            self._btn_maximize.setText("⬜")
        else:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            self.showMaximized()
            self._btn_maximize.setText("❐")

    def changeEvent(self, event):
        super().changeEvent(event)
        from PyQt5.QtCore import QEvent
        if event.type() == QEvent.WindowStateChange and not self.isMaximized():
            self._outer_layout.setContentsMargins(8, 8, 8, 8)
            self._btn_maximize.setText("⬜")

    # ── Title bar drag ────────────────────────────────────────

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and event.pos().y() <= self.HEADER_H + 8:
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPos() - self._drag_offset)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._drag_offset:
            self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # Doppelklick in die Titelleiste = maximieren/wiederherstellen (wie normal).
        if event.button() == Qt.LeftButton and event.pos().y() <= self.HEADER_H + 8:
            self._toggle_maximize()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def nativeEvent(self, eventType, message):
        # Rand-Resize an allen Seiten/Ecken (rahmenloses Fenster). Windows zeigt die
        # Resize-Cursor und übernimmt das Ziehen selbst — inkl. Aero-Snap. WICHTIG:
        # WM_NCHITTEST liefert PHYSISCHE Bildschirm-Pixel; darum auch das Fenster-
        # Rechteck physisch über GetWindowRect holen (NICHT Qts logische Maße), sonst
        # verrutscht bei DPI-Skalierung der „Rand" über das ganze Fenster und blockiert
        # alle Klicks. Bei jedem Fehler fällt es auf normales Verhalten zurück.
        if eventType == "windows_generic_MSG" and not self.isMaximized():
            try:
                import ctypes.wintypes as wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084:   # WM_NCHITTEST
                    gx = ctypes.c_short(msg.lParam & 0xFFFF).value
                    gy = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    rect = wintypes.RECT()
                    ctypes.windll.user32.GetWindowRect(int(self.winId()), ctypes.byref(rect))
                    b = max(6, int(8 * self.devicePixelRatioF()))   # Randbreite (physisch)
                    l  = rect.left <= gx < rect.left + b
                    r  = rect.right - b < gx <= rect.right
                    t  = rect.top <= gy < rect.top + b
                    bo = rect.bottom - b < gy <= rect.bottom
                    if t and l:  return True, 13   # HTTOPLEFT
                    if t and r:  return True, 14   # HTTOPRIGHT
                    if bo and l: return True, 16   # HTBOTTOMLEFT
                    if bo and r: return True, 17   # HTBOTTOMRIGHT
                    if l:  return True, 10   # HTLEFT
                    if r:  return True, 11   # HTRIGHT
                    if t:  return True, 12   # HTTOP
                    if bo: return True, 15   # HTBOTTOM
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def _position_size_grip(self):
        grip = getattr(self, "_size_grip", None)
        if not grip:
            return
        m = 10   # innerhalb des 8px-Randes, auf der Panel-Ecke
        grip.move(self.width() - grip.width() - m,
                  self.height() - grip.height() - m)
        grip.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_size_grip()

    def showEvent(self, event):
        super().showEvent(event)
        self._position_size_grip()

    # ── Column / mode push ────────────────────────────────────

    def _defs_for(self, key):
        return list(COLUMN_DEFS.get(key, []))

    def _push_columns_to_overlay(self, key):
        defs = self._defs_for(key)
        if not defs:
            return
        sv  = self.layout_state.get("columns", {}).get(key, {})
        so  = self.layout_state.get("col_order", {}).get(key, [])
        all_k = [k for k, _, _ in defs]
        cfg   = {ck: sv.get(ck, dflt) for ck, _, dflt in defs}
        order = [k for k in so if k in all_k] + [k for k in all_k if k not in so]
        js_col   = f"if(window.setColumns)window.setColumns({json.dumps(cfg)});"
        js_order = f"if(window.setColumnOrder)window.setColumnOrder({json.dumps(order)});"
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js_col)
            win.webview.page().runJavaScript(js_order)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js_col)
            self._preview_webview.page().runJavaScript(js_order)

    def _push_visibility_mode(self, key):
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            mode = self.layout_state.get("visibility_mode", {}).get(key, "race_and_replay")
            win.webview.page().runJavaScript(
                f"if(window.setVisibilityMode)window.setVisibilityMode('{mode}');"
            )

    def _on_overlay_loaded(self, key):
        self._push_theme(key)
        self._push_columns_to_overlay(key)
        self._push_visibility_mode(key)
        self._push_clock_mode(key)
        self._push_fontsize(key)
        self._push_trace(key)
        self._push_header_footer(key)
        self._push_standings_window(key)

    def _on_mode_changed(self, key, mode_key, checked):
        if not checked:
            return
        self.layout_state.setdefault("visibility_mode", {})[key] = mode_key
        self._save_layout_state()
        self._push_visibility_mode(key)

    def _on_clock_mode_changed(self, key, mode, checked):
        if not checked:
            return
        self.layout_state.setdefault("clock_mode", {})[key] = mode
        self._save_layout_state()
        self._push_clock_mode(key)

    def _push_clock_mode(self, key):
        mode = self.layout_state.get("clock_mode", {}).get(key, "clock")
        js = f"if(window.setClockMode)window.setClockMode('{mode}');"
        win = getattr(self, f"{key}_overlay", None)
        if win and getattr(win, "webview", None):
            win.webview.page().runJavaScript(js)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    def _on_per_overlay_opacity(self, key, value, lbl):
        opacity = value / 100.0
        self.layout_state.setdefault("overlay_opacity", {})[key] = opacity
        self._save_layout_state()
        lbl.setText(f"{value}%")
        win = getattr(self, f"{key}_overlay", None)
        if win:
            win.set_content_opacity(opacity)
        if key == self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(
                f"document.documentElement.style.setProperty('--card-bg-alpha','{opacity:.3f}');"
            )

    def _on_row_switch(self, key, checked):
        getattr(self, f"toggle_{key}")(checked)

    # ── Visibility helpers ────────────────────────────────────

    def _get_overlay_opacity(self, key):
        per = self.layout_state.get("overlay_opacity", {})
        return float(per[key]) if key in per else self.current_opacity

    def _set_visible(self, key, value):
        self.layout_state.setdefault("visible", {})[key] = value
        self._save_layout_state()
        self._refresh_all_tiles()
        self._update_status_bar()
        row = self._nav_frames.get(key)
        if row:
            row.setProperty("on", value)
            row.style().unpolish(row)
            row.style().polish(row)
        sw = self._overlay_switches.get(key)
        if sw:
            sw.blockSignals(True)
            sw.setChecked(value)
            sw.blockSignals(False)
        if key == self._selected_key:
            self._update_center_badge(value)
            if self._right_vis_toggle:
                self._right_vis_toggle.blockSignals(True)
                self._right_vis_toggle.setChecked(value)
                self._right_vis_toggle.blockSignals(False)

    def _restore_visible_overlays(self):
        for key, *_ in self.OVERLAYS:
            if self.layout_state.get("visible", {}).get(key):
                getattr(self, f"toggle_{key}")(True)

    # ── Layout state ──────────────────────────────────────────

    def _load_layout_state(self):
        try:
            if os.path.exists(self.layout_path):
                with open(self.layout_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception as e:
            print("Konnte overlay_layout.json nicht laden:", e)
        return {}

    def _save_layout_state(self):
        try:
            tmp = self.layout_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.layout_state, f, indent=2, sort_keys=True)
            # Windows verweigert os.replace gelegentlich kurz (Virenscanner oder
            # der Server-Thread liest die Datei gerade) — dann knapp warten und
            # noch einmal, statt die Einstellung zu verlieren.
            for attempt in range(3):
                try:
                    os.replace(tmp, self.layout_path)
                    return
                except PermissionError:
                    if attempt == 2:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        except Exception as e:
            print("Konnte overlay_layout.json nicht schreiben:", e)

    @staticmethod
    def _reachable_position(x, y, w, h):
        """Prueft eine gespeicherte Fensterposition gegen die JETZT angeschlossenen
        Bildschirme. Liegt die Fenstermitte auf keinem davon (Monitor abgezogen,
        Triple gegen Einzelschirm getauscht), waere das Overlay unauffindbar —
        dann kommt es oben links auf den Hauptbildschirm. Sonst bleibt es, wo es war."""
        x, y = int(x), int(y)
        try:
            centre = QPoint(x + int(w) // 2, y + int(h) // 2)
            if QApplication.screenAt(centre) is not None:
                return x, y
            primary = QApplication.primaryScreen()
            if primary is not None:
                area = primary.availableGeometry()
                return area.left() + 60, area.top() + 60
        except Exception:
            pass
        return x, y

    def _restore_geometry(self, win, key):
        """Setzt ein frisch erzeugtes Overlay auf seine gespeicherte Position."""
        saved = self.layout_state.get(key)
        if not win or not isinstance(saved, dict):
            return
        try:
            x, y = int(saved["x"]), int(saved["y"])
            w = int(saved.get("w") or win.width())
            h = int(saved.get("h") or win.height())
        except (KeyError, TypeError, ValueError):
            return
        win.move(*self._reachable_position(x, y, w, h))

    def _store_geometry(self, win, key):
        if not win:
            return
        g = win.geometry()
        self.layout_state[key] = {
            "x": g.x(), "y": g.y(),
            "w": g.width(), "h": g.height(),
            "scale": round(float(getattr(win, "_scale", 1.0)), 4),
        }
        self._save_layout_state()

    # ── Per-Auto-Layout ───────────────────────────────────────
    # Das Top-Level (layout_state[key] + layout_state["visible"]) bleibt die
    # LIVE-Kopie des aktiven Autos (bestehende Load/Save-Logik unverändert).
    # car_layouts[<CarPath>] hält je Auto eine Positions-/Sichtbarkeits-Kopie.

    def _poll_current_car(self):
        """Liest die Server-Status-Datei; schaltet bei Autowechsel das Layout um.
        mtime-Check überspringt unveränderte Dateien."""
        if not self.layout_state.get("per_car_layout", True):
            return
        try:
            p = self._car_status_path
            if not os.path.exists(p):
                return
            mt = os.path.getmtime(p)
            if mt == self._car_status_mtime:
                return
            self._car_status_mtime = mt
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        car    = (data or {}).get("car_path")
        screen = (data or {}).get("car_screen") or car
        if not car:
            return
        self._update_car_indicator(screen)      # Anzeige immer aktuell halten
        if car != self._active_car:
            self._switch_car_layout(car, screen)

    def _switch_car_layout(self, new_car, screen=None):
        """Sichert das Layout des bisherigen Autos und stellt das des neuen her
        (oder erbt das aktuelle, wenn für das Auto noch nichts gespeichert ist)."""
        cars = self.layout_state.setdefault("car_layouts", {})
        old  = self._active_car
        if old is not None:
            cars[old] = self._snapshot_layout()       # verlassenes Auto sichern
        target = cars.get(new_car)
        self._active_car = new_car
        self.layout_state["active_car"] = new_car
        if target is None:
            # Neues Auto: aktuelles Layout als Startpunkt übernehmen (erben).
            cars[new_car] = self._snapshot_layout()
        else:
            self._apply_layout(target)
        self._save_layout_state()
        self._update_car_indicator(screen or new_car)

    def _snapshot_layout(self):
        """Positions- + Sichtbarkeits-Teilmenge des aktuellen Layouts (ein Auto)."""
        pos = {}
        for key, *_ in self.OVERLAYS:
            g = self.layout_state.get(key)
            if isinstance(g, dict):
                pos[key] = dict(g)
        return {"pos": pos, "visible": dict(self.layout_state.get("visible", {}))}

    def _apply_layout(self, target):
        """Wendet ein gespeichertes Auto-Layout auf die Overlay-Fenster an
        (Position + Zoom + offen/zu)."""
        pos     = target.get("pos", {}) or {}
        visible = target.get("visible", {}) or {}
        # 1. Top-Level = EXAKTE Projektion des Ziel-Autos, BEVOR Fenster geöffnet
        #    werden (das Erstellen liest die Geometrie von dort). Overlay-Keys, die
        #    das Ziel-Auto NICHT hat, werden entfernt — sonst leckt die Position
        #    eines Autos ins nächste und wird dort dauerhaft eingebacken.
        for key, *_ in self.OVERLAYS:
            g = pos.get(key)
            if isinstance(g, dict):
                self.layout_state[key] = dict(g)
            else:
                self.layout_state.pop(key, None)
        self.layout_state.setdefault("visible", {})
        # 2. Fenster mit dem Ziel abgleichen
        for key, *_ in self.OVERLAYS:
            want     = bool(visible.get(key, False))
            win      = getattr(self, f"{key}_overlay", None)
            open_now = win is not None and win.isVisible()
            toggle   = getattr(self, f"toggle_{key}", None)
            if want:
                if callable(toggle):
                    toggle(True)                      # erstellt ODER zeigt (Fenster wird nur versteckt, nie zerstört)
                # Nur frisch erstellte Fenster bekommen von toggle die Geometrie;
                # wiederverwendete (versteckt gewesene) werden bloß ge-show()t →
                # Position/Zoom hier explizit erzwingen.
                win = getattr(self, f"{key}_overlay", None)
                if win is not None:
                    self._apply_geometry_live(win, key)
            elif open_now:
                win.hide()                            # verstecken OHNE _store_geometry
                self._set_visible(key, False)
            else:
                self._set_visible(key, False)

    def _apply_geometry_live(self, win, key):
        """Positioniert/zoomt ein bereits offenes Fenster auf die im Top-Level
        gespeicherte Geometrie."""
        g = self.layout_state.get(key)
        if not isinstance(g, dict):
            return
        try:
            x = int(g.get("x", win.x()))
            y = int(g.get("y", win.y()))
            win.move(*self._reachable_position(x, y, win.width(), win.height()))
        except Exception:
            pass
        try:
            win.set_scale(float(g.get("scale", getattr(win, "_scale", 1.0))))
        except Exception:
            pass
        try:
            win._measure_natural()   # Inhaltsgröße neu messen → Zoom greift auch,
        except Exception:            # wenn _natural beim Umschalten noch nicht stand
            pass

    def _update_car_indicator(self, text):
        lbl = getattr(self, "_statusbar_car", None)
        if lbl is not None:
            lbl.setText(f"   ·   \U0001F697 {text}" if text else "")

    def _on_per_car_toggled(self, checked):
        self.layout_state["per_car_layout"] = bool(checked)
        self._save_layout_state()
        if checked:
            self._car_status_mtime = None   # nächstes Poll erzwingen

    # ── Toggle overlays ───────────────────────────────────────

    def _make_overlay(self, key, html, w, h, x, y):
        win = OverlayWindow(html, key.title())
        win.set_content_opacity(self._get_overlay_opacity(key))
        win.resize(w, h)
        win.move(x, y)
        self._restore_geometry(win, key)
        g = self.layout_state.get(key)
        if isinstance(g, dict):
            try:
                win._scale = max(OverlayWindow.MIN_SCALE,
                                 min(OverlayWindow.MAX_SCALE, float(g.get("scale", 1.0))))
            except Exception:
                pass
        win._on_drag_end   = lambda ww: self._store_geometry(ww, key)
        win._on_scale_end  = lambda ww: self._store_geometry(ww, key)
        win._on_load_extra = lambda k=key: self._on_overlay_loaded(k)
        win.show()
        win.set_edit_mode(self.chk_edit.isChecked())
        return win

    def toggle_hud(self, checked):
        if checked:
            if self.hud_overlay is None:
                self.hud_overlay = self._make_overlay("hud", "hud.html", 520, 160, 200, 200)
            else:
                self.hud_overlay.show()
            self._set_visible("hud", True)
        else:
            if self.hud_overlay:
                self._store_geometry(self.hud_overlay, "hud")
                self.hud_overlay.hide()
            self._set_visible("hud", False)

    def toggle_relative(self, checked):
        if checked:
            if self.relative_overlay is None:
                self.relative_overlay = self._make_overlay("relative", "relative.html", 700, 420, 200, 420)
            else:
                self.relative_overlay.show()
            self._set_visible("relative", True)
        else:
            if self.relative_overlay:
                self._store_geometry(self.relative_overlay, "relative")
                self.relative_overlay.hide()
            self._set_visible("relative", False)

    def toggle_lap_spread(self, checked):
        if checked:
            if self.lap_spread_overlay is None:
                self.lap_spread_overlay = self._make_overlay("lap_spread", "lap_spread_mock.html", 520, 430, 260, 260)
            else:
                self.lap_spread_overlay.show()
            self._set_visible("lap_spread", True)
        else:
            if self.lap_spread_overlay:
                self._store_geometry(self.lap_spread_overlay, "lap_spread")
                self.lap_spread_overlay.hide()
            self._set_visible("lap_spread", False)

    def toggle_standings(self, checked):
        if checked:
            if self.standings_overlay is None:
                self.standings_overlay = self._make_overlay("standings", "standings.html", 780, 650, 700, 200)
            else:
                self.standings_overlay.show()
            self._set_visible("standings", True)
        else:
            if self.standings_overlay:
                self._store_geometry(self.standings_overlay, "standings")
                self.standings_overlay.hide()
            self._set_visible("standings", False)

    def toggle_wind(self, checked):
        if checked:
            if self.wind_overlay is None:
                self.wind_overlay = self._make_overlay("wind", "wind.html", 280, 160, 700, 420)
            else:
                self.wind_overlay.show()
            self._set_visible("wind", True)
        else:
            if self.wind_overlay:
                self._store_geometry(self.wind_overlay, "wind")
                self.wind_overlay.hide()
            self._set_visible("wind", False)

    def toggle_strategy(self, checked):
        if checked:
            if self.strategy_overlay is None:
                self.strategy_overlay = self._make_overlay("strategy", "strategy.html", 780, 340, 700, 640)
            else:
                self.strategy_overlay.show()
            self._set_visible("strategy", True)
        else:
            if self.strategy_overlay:
                self._store_geometry(self.strategy_overlay, "strategy")
                self.strategy_overlay.hide()
            self._set_visible("strategy", False)

    def toggle_focus_car(self, checked):
        if checked:
            if self.focus_car_overlay is None:
                self.focus_car_overlay = self._make_overlay(
                    "focus_car", "focus_car.html", 360, 440, 720, 300)
            else:
                self.focus_car_overlay.show()
            self._set_visible("focus_car", True)
        else:
            if self.focus_car_overlay:
                self._store_geometry(self.focus_car_overlay, "focus_car")
                self.focus_car_overlay.hide()
            self._set_visible("focus_car", False)

    def toggle_coaching(self, checked):
        if checked:
            if self.coaching_overlay is None:
                self.coaching_overlay = self._make_overlay("coaching", "coaching.html", 200, 120, 200, 200)
            else:
                self.coaching_overlay.show()
            self._set_visible("coaching", True)
        else:
            if self.coaching_overlay:
                self._store_geometry(self.coaching_overlay, "coaching")
                self.coaching_overlay.hide()
            self._set_visible("coaching", False)

    # ── Tools ─────────────────────────────────────────────────

    def _tool_url(self, page):
        """URL einer Tool-Seite mit Cache-Buster (Datei-mtime), damit
        QtWebEngine nach Aenderungen nicht die alte gecachte Version zeigt."""
        try:
            import telemetry_server
            port = telemetry_server.HTTP_PORT
        except Exception:
            port = 6912
        try:
            v = int(os.path.getmtime(os.path.join(OVERLAY_DIR, page)))
        except Exception:
            v = 0
        return QUrl(f"http://localhost:{port}/{page}?v={v}")

    def open_comparer(self):
        if self.comparer_window is None:
            win = QWidget()
            win.setWindowTitle("Setup Comparer")
            win.resize(1400, 900)
            layout = QVBoxLayout(win)
            layout.setContentsMargins(0, 0, 0, 0)
            view = QWebEngineView()
            view.load(self._tool_url("comparer.html"))
            layout.addWidget(view)
            self.comparer_window = win
        self.comparer_window.show()
        self.comparer_window.raise_()
        self.comparer_window.activateWindow()

    def open_camera_director(self):
        """Kamera-Regie als eigenes, KLICKBARES Always-on-top-Fenster (kein
        Display-Overlay — das waere klick-durchlaessig). Schaltet iRacing-Kameras
        und steuert das Replay ueber cam_cmd via WebSocket."""
        if self.camera_director_window is None:
            win = QWidget()
            win.setWindowTitle("iDash Kamera-Regie")
            win.setWindowIcon(QIcon(LOGO_PATH))
            win.setWindowFlags(Qt.Window | Qt.WindowStaysOnTopHint)
            win.setStyleSheet("background:#0d1117;")
            win.resize(360, 470)
            layout = QVBoxLayout(win)
            layout.setContentsMargins(0, 0, 0, 0)
            view = QWebEngineView()
            view.load(self._tool_url("camera.html"))
            layout.addWidget(view)
            self.camera_director_window = win
        self.camera_director_window.show()
        self.camera_director_window.raise_()
        self.camera_director_window.activateWindow()

    # ── Track Engineer ───────────────────────────────────────

    def _send_te_cmd(self, action, lead_time=None, volume=None,
                     pre_beep_count=None, pre_beep_interval=None, pre_beep_offset=None,
                     tones=None):
        """Schickt ein Track-Engineer-Kommando an den Telemetry-Server
        (record_start/record_stop/play_start/play_stop/set_prebeep/set_tones).
        Parameter werden serverseitig unabhängig von der Action angewandt."""
        nonce = int(self.layout_state.get("_te_cmd_nonce", 0)) + 1
        self.layout_state["_te_cmd_nonce"] = nonce
        cmd = {"action": action, "nonce": nonce}
        if lead_time is not None:
            cmd["lead_time"] = float(lead_time)
        if volume is not None:
            cmd["volume"] = float(volume)
        if pre_beep_count is not None:
            cmd["pre_beep_count"] = int(pre_beep_count)
        if pre_beep_interval is not None:
            cmd["pre_beep_interval"] = float(pre_beep_interval)
        if pre_beep_offset is not None:
            cmd["pre_beep_offset"] = float(pre_beep_offset)
        if tones is not None:
            cmd["tones"] = tones
        self.layout_state["track_engineer_cmd"] = cmd
        self._save_layout_state()

    # ── Pre-Beep-Helfer ──
    def _te_pre_count_eff(self):
        """Effektive Pre-Beep-Anzahl: 0 wenn deaktiviert, sonst der gespeicherte Wert."""
        if not self.layout_state.get("te_pre_enabled", True):
            return 0
        return int(self.layout_state.get("te_pre_count", 3))

    def _send_te_prebeep(self):
        """Aktuelle Pre-Beep-Settings live an den Server schicken (ohne Modus-Wechsel)."""
        self._send_te_cmd(
            "set_prebeep",
            pre_beep_count=self._te_pre_count_eff(),
            pre_beep_interval=self.layout_state.get("te_pre_interval", 0.7),
            pre_beep_offset=self.layout_state.get("te_pre_offset", 0.0),
        )

    # ── Ton-Helfer (Frequenz/Länge je pre/start/gas) ──
    _TE_TONE_DEFAULTS = {
        "pre":   {"hz": 440,  "ms": 110},
        "start": {"hz": 1400, "ms": 110},
        "gas":   {"hz": 1040, "ms": 70},
    }
    # Alle layout_state-Keys der Track-Engineer-Einstellungen (für Reset)
    _TE_STATE_KEYS = (
        "te_lead_time", "te_volume", "te_pre_enabled", "te_pre_count",
        "te_pre_interval", "te_pre_offset",
        "te_tone_pre_hz", "te_tone_pre_ms", "te_tone_start_hz",
        "te_tone_start_ms", "te_tone_gas_hz", "te_tone_gas_ms",
    )

    def _te_tones(self):
        """Aktuelle Ton-Konfiguration aus dem layout_state (mit Defaults)."""
        ls = self.layout_state
        out = {}
        for key, d in self._TE_TONE_DEFAULTS.items():
            out[key] = {
                "hz": int(ls.get(f"te_tone_{key}_hz", d["hz"])),
                "ms": int(ls.get(f"te_tone_{key}_ms", d["ms"])),
            }
        return out

    def _send_te_tones(self):
        """Aktuelle Töne live an den Server schicken (ohne Modus-Wechsel)."""
        self._send_te_cmd("set_tones", tones=self._te_tones())

    def te_record(self, checked):
        """Record-Modus an/aus. Schaltet das Coaching-Overlay automatisch ein."""
        if checked:
            self._send_te_cmd("record_start")
            if not self.layout_state.get("visible", {}).get("coaching", False):
                self.toggle_coaching(True)
        else:
            self._send_te_cmd("record_stop")

    def te_play(self, checked):
        """Play-Modus an/aus. Schaltet das Coaching-Overlay automatisch ein."""
        if checked:
            self._send_te_cmd("play_start",
                              lead_time=self.layout_state.get("te_lead_time") or 0.25,
                              volume=self.layout_state.get("te_volume") or 0.6,
                              pre_beep_count=self._te_pre_count_eff(),
                              pre_beep_interval=self.layout_state.get("te_pre_interval", 0.7),
                              pre_beep_offset=self.layout_state.get("te_pre_offset", 0.0),
                              tones=self._te_tones())
            if not self.layout_state.get("visible", {}).get("coaching", False):
                self.toggle_coaching(True)
        else:
            self._send_te_cmd("play_stop")

    # ── Updates ───────────────────────────────────────────────
    #
    # Die Arbeit macht self_update.py (pruefen, laden, entpacken, tauschen). Hier
    # steckt nur die Oberflaeche: Zahnrad faerben, fragen, Fortschritt zeigen.
    # Alles mit Netz oder Platte laeuft in einem Worker-Thread.

    def _finish_pending_update(self):
        """Nach dem Start: Reste eines Updates loeschen; ist eines gescheitert,
        das einmalig melden."""
        try:
            status = self_update.finish_pending_update()
        except Exception:
            return
        if status and not status.get("ok"):
            QMessageBox.warning(self, tr("Update"),
                                status.get("error") or tr("Das Update ist fehlgeschlagen."))

    def _start_update_check(self, manual=False):
        """manual=False: stiller Check beim Start (faerbt nur das Zahnrad).
        manual=True: aus dem Menue — meldet das Ergebnis in jedem Fall."""
        if self._update_busy:
            return
        self._update_busy = True
        threading.Thread(target=self._update_check_worker, args=(manual,), daemon=True).start()

    def _update_check_worker(self, manual):
        release, error = None, None
        try:
            release = self_update.check()
        except Exception as exc:                 # ein kaputter Check darf nie stoeren
            error = str(exc)
        self._update_checked.emit(release, error, manual)

    def _on_update_checked(self, release, error, manual):
        self._update_busy = False
        if self._btn_gear is not None:
            self._btn_gear.setProperty("update", release is not None)
            self._btn_gear.setToolTip(f"{tr('Update verfügbar')}: v{release.version}"
                                      if release is not None else tr("Updates"))
            self._btn_gear.style().unpolish(self._btn_gear)
            self._btn_gear.style().polish(self._btn_gear)
        if not manual:
            return
        if error:
            QMessageBox.warning(self, tr("Update"), error)
        elif release is None:
            QMessageBox.information(self, tr("Update"), f"{tr('iDash ist aktuell.')}  (v{APP_VERSION})")
        else:
            self._offer_update(release)

    def _offer_update(self, release):
        text = tr("Version {new} ist verfügbar (installiert: {old}).").format(
            new=release.version, old=APP_VERSION)
        notes = release.notes.strip()
        if notes:
            text += "\n\n" + (notes if len(notes) <= 700 else notes[:700] + " …")

        installable, reason = self_update.can_self_install()
        if not release.asset_url:
            installable, reason = False, tr("Dieses Release enthält kein passendes Paket.")
        if not installable:
            # Aus dem Quelltext gestartet oder kein Schreibrecht: nur hinfuehren.
            box = QMessageBox(QMessageBox.Information, tr("Update"), f"{text}\n\n{reason}",
                              QMessageBox.Close, self)
            open_btn = box.addButton(tr("Release-Seite öffnen"), QMessageBox.AcceptRole)
            box.exec_()
            if box.clickedButton() is open_btn:
                self_update.open_release_page(release)
            return

        question = text + "\n\n" + tr("Jetzt installieren? iDash startet danach neu.")
        if QMessageBox.question(self, tr("Update"), question,
                                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes) == QMessageBox.Yes:
            self._install_update(release)

    def _install_update(self, release):
        self._update_cancel = False
        dlg = QProgressDialog(tr("Update wird geladen …"), tr("Abbrechen"), 0, 100, self)
        dlg.setWindowTitle(tr("Update"))
        dlg.setWindowModality(Qt.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.canceled.connect(self._cancel_update)
        dlg.setValue(0)
        self._update_dialog = dlg
        threading.Thread(target=self._update_install_worker, args=(release,), daemon=True).start()

    def _cancel_update(self):
        self._update_cancel = True

    def _update_install_worker(self, release):
        staged, error, shown = None, None, [-1]

        def progress(done, total):
            pct = min(99, int(done * 100 / total)) if total else 0
            if pct != shown[0]:                  # nicht fuer jeden Block ein Signal
                shown[0] = pct
                self._update_progress.emit(pct)

        try:
            package = self_update.download(release, progress=progress,
                                           should_cancel=lambda: self._update_cancel)
            staged = self_update.stage(package)
        except Exception as exc:
            error = str(exc)
        self._update_staged.emit(staged, error)

    def _on_update_progress(self, percent):
        if self._update_dialog is not None:
            self._update_dialog.setValue(percent)

    def _on_update_staged(self, staged, error):
        dlg, self._update_dialog = self._update_dialog, None
        if dlg is not None:
            dlg.canceled.disconnect(self._cancel_update)
            dlg.close()
        if error:
            if not self._update_cancel:          # Abbruch durch den Nutzer ist kein Fehler
                QMessageBox.warning(self, tr("Update"), error)
            return
        try:
            self_update.start_swap(staged)
        except self_update.UpdateError as exc:
            QMessageBox.warning(self, tr("Update"), str(exc))
            return
        # Die neue EXE wartet jetzt auf unser Prozessende und tauscht dann.
        QApplication.instance().quit()

    # ── Design + Akzentfarbe ──────────────────────────────────
    #
    # Global fuer alle Overlays. Gespeichert im Layout ("ui_theme", "ui_accent");
    # der Server schickt beides im Payload mit (OBS), die eigenen Fenster und die
    # Vorschau bekommen es zusaetzlich sofort per JavaScript.

    def _theme_js(self):
        theme, accent = theme_for(self.layout_state), accent_for(self.layout_state)
        return f"if(window.setTheme)window.setTheme('{theme}','{accent}');"

    def _push_theme(self, key=None):
        """Design an ein Overlay-Fenster schicken (key) oder an alle + Vorschau."""
        js = self._theme_js()
        keys = [key] if key else [k for k, *_ in self.OVERLAYS]
        for k in keys:
            win = getattr(self, f"{k}_overlay", None)
            if win and getattr(win, "webview", None):
                win.webview.page().runJavaScript(js)
        if key is None and self._preview_webview:
            self._preview_webview.page().runJavaScript(js)

    def _refresh_theme_controls(self):
        theme, accent = theme_for(self.layout_state), accent_for(self.layout_state)
        for name, btn in self._theme_btns.items():
            btn.setProperty("active", name == theme)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        for color, sw in self._accent_btns.items():
            ring = "#ffffff" if color == accent else "transparent"
            sw.setStyleSheet(f"QPushButton {{ background: {color}; border: 2px solid {ring}; border-radius: 5px; }}")
        # Die Akzentfarbe gibt es nur im Broadcast-Design.
        self._accent_row.setEnabled(theme != "classic")

    def _set_theme(self, name):
        if name not in THEMES:
            return
        self.layout_state["ui_theme"] = name
        self._save_layout_state()
        self._refresh_theme_controls()
        self._push_theme()

    def _set_accent(self, color):
        global ACTIVE_ACCENT
        self.layout_state["ui_accent"] = color
        self.layout_state["ui_accent"] = accent_for(self.layout_state)   # prueft den Wert
        ACTIVE_ACCENT = self.layout_state["ui_accent"]
        self._save_layout_state()
        self._refresh_theme_controls()
        self._apply_theme()       # Manager-Chrome (QSS, Wortmarke, Kacheln) umfaerben
        self._push_theme()

    def _pick_accent(self):
        chosen = QColorDialog.getColor(QColor(accent_for(self.layout_state)), self, tr("Akzentfarbe"))
        if chosen.isValid():
            self._set_accent(chosen.name())

    # ── Global settings ───────────────────────────────────────

    def on_edit_mode_changed(self, state):
        enabled = bool(state) if isinstance(state, bool) else (state == Qt.Checked)
        for key, *_ in self.OVERLAYS:
            win = getattr(self, f"{key}_overlay", None)
            if win:
                win.set_edit_mode(enabled)

    def on_global_opacity_changed(self, value):
        opacity = max(0.0, min(value / 100.0, 1.0))
        self.current_opacity = opacity
        self.lbl_global_opacity.setText(f"{value}%")
        self.layout_state["opacity"] = opacity
        self._save_layout_state()
        for key, *_ in self.OVERLAYS:
            win = getattr(self, f"{key}_overlay", None)
            if win:
                win.set_content_opacity(opacity)
        if self._selected_key and self._preview_webview:
            self._preview_webview.page().runJavaScript(
                f"document.documentElement.style.setProperty('--card-bg-alpha','{opacity:.3f}');"
            )

    def closeEvent(self, event):
        for key, *_ in self.OVERLAYS:
            win = getattr(self, f"{key}_overlay", None)
            if win:
                self._store_geometry(win, key)
        super().closeEvent(event)


# ── main ──────────────────────────────────────────────────────────

def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = (
        os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "") + " --disable-gpu --no-sandbox"
    ).strip()
    os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")

    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(LOGO_PATH))
    app.setStyleSheet(_build_qss(TOKENS_DARK))

    win = OverlayManager()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
