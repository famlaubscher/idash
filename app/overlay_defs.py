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
