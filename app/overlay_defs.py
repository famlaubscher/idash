# overlay_defs.py
#
# Gemeinsame Overlay-Definitionen für Manager UND Telemetrie-Server.
#
# Warum ein eigenes Modul: der Manager (PyQt) injiziert die Spalten-Konfiguration
# per runJavaScript in seine eigenen Fenster; der Server schickt dieselbe Konfig
# als `payload["ui"]` an alle Clients (u.a. die Browser-Quelle in OBS). Beide
# müssen EXAKT dieselbe Map erzeugen — inklusive der Default-Sichtbarkeit.
#
# Der Server darf `overlay_manager` nicht importieren (zieht PyQt hoch), darum
# leben die Definitionen hier. Qt-frei, importfrei, nur Daten.
#
# Wichtig: `setColumns()` im Overlay blendet NUR Spalten aus, die explizit auf
# False stehen, und ersetzt dabei das komplette Style-Tag. Wer die Map baut,
# MUSS deshalb alle Spalten enthalten (gespeicherter Wert, sonst Default) —
# eine Teil-Map macht die Default-aus-Spalten wieder sichtbar.

# (key, label, default_visible)
COLUMN_DEFS = {
    "standings": [
        ("pos",        "Position",       True),
        ("car_number", "Car #",          True),
        ("name",       "Driver",         True),
        ("car_logo",   "Logo",           True),
        ("license",    "Lic / IR",       True),
        ("tyre",       "Reifen/Stint",   True),
        ("gap_front",  "Int",            True),
        ("gap_lead",   "Gap",            True),
        ("best_lap",   "Best",           True),
        ("last_lap",   "Last",           True),
        ("pit_stops",  "Stops",          False),
        ("pit_time",   "Pit T.",         False),
        ("pit_status", "Status",         False),
    ],
    "relative": [
        ("pos",        "Position",       True),
        ("car_number", "Car #",          True),
        ("name",       "Driver",         True),
        ("car_logo",   "Logo",           True),
        ("license",    "Lic / IR",       True),
        ("tyre",       "Reifen/Stint",   True),
        ("gap",        "Gap",            True),
        ("best_lap",   "Best",           False),
        ("delta",      "Delta",          False),
        ("last_lap",   "Last",           False),
        ("pit_stops",  "Stops",          False),
        ("pit_time",   "Pit T.",         False),
        ("pit_status", "Status",         False),
    ],
    "wind": [
        ("wind",       "Wind",           True),
        ("track_temp", "Track-Temp",     True),
        ("air_temp",   "Air-Temp",       True),
        ("wetness",    "Wetness",        True),
    ],
}

# Frei konfigurierbare Header-/Footer-Felder (Scalar-Werte). Keys müssen mit
# dem FIELD_REGISTRY im Overlay (relative.html) übereinstimmen.
HF_DEFAULTS = {
    "relative": {
        "header": ["inc", "local_time", "sof"],
        "footer": ["air_temp", "track_temp", "wetness"],
    },
}

# Overlays mit Uhr/Restzeit-Auswahl (entweder/oder, Single-Choice)
CLOCK_MODE_KEYS = {"strategy"}

# ── Design der Overlays ──────────────────────────────────────────────────
# "classic" ist das CSS in den HTML-Dateien selbst; jedes andere Design ist eine
# Schicht darueber (overlays/theme-<name>.css, geschaltet von overlays/theme.js).
# Gespeichert wird beides global in overlay_layout.json: "ui_theme", "ui_accent".
THEMES = ("classic", "broadcast")
DEFAULT_THEME = "classic"
DEFAULT_ACCENT = "#e0623f"
# (Farbwert, Name) — die Vorgaben im Manager
ACCENT_PRESETS = [
    ("#e0623f", "iDash-Orange"),
    ("#4f97d6", "Blau"),
    ("#37d08a", "Grün"),
    ("#f0b429", "Gelb"),
    ("#e24b4a", "Rot"),
    ("#f2f4f7", "Weiß"),
]


def theme_for(layout):
    """Gewaehltes Design aus dem Layout — bei Unbekanntem das klassische."""
    name = layout.get("ui_theme") if isinstance(layout, dict) else None
    return name if name in THEMES else DEFAULT_THEME


def accent_for(layout):
    """Akzentfarbe als '#rrggbb' — bei Unsinn die Standardfarbe."""
    raw = layout.get("ui_accent") if isinstance(layout, dict) else None
    text = str(raw or "").strip().lower()
    if len(text) == 7 and text[0] == "#" and all(c in "0123456789abcdef" for c in text[1:]):
        return text
    return DEFAULT_ACCENT


# Standings-Fenster (Zeilen oben/vor/hinter/andere Klassen)
STANDINGS_WINDOW_DEFAULTS = {"own_top": 3, "ahead": 3, "behind": 3, "other_top": 3}


def columns_for(key, saved):
    """Vollständige Spalten-Map: gespeicherter Wert, sonst Default.

    `saved` ist der (oft unvollständige) Block aus overlay_layout.json["columns"].
    Gibt {} zurück, wenn das Overlay keine konfigurierbaren Spalten hat.
    """
    defs = COLUMN_DEFS.get(key)
    if not defs:
        return {}
    saved = saved if isinstance(saved, dict) else {}
    return {ck: bool(saved.get(ck, dflt)) for ck, _, dflt in defs}


def column_order_for(key, saved_order):
    """Spalten-Reihenfolge: gespeicherte zuerst, unbekannte/neue hinten dran."""
    defs = COLUMN_DEFS.get(key)
    if not defs:
        return []
    all_k = [k for k, _, _ in defs]
    so = saved_order if isinstance(saved_order, list) else []
    return [k for k in so if k in all_k] + [k for k in all_k if k not in so]
