# i18n.py
#
# Leichtgewichtige Lokalisierung für iDash. QUELL-BASIERT: die deutschen Strings
# bleiben als Klartext im Code (Quellsprache). tr() übersetzt sie zur Laufzeit in
# die aktive Sprache; fehlt eine Übersetzung, wird der deutsche Text zurückgegeben
# — die UI ist also nie kaputt, nur an noch nicht übersetzten Stellen deutsch.
#
#   from i18n import tr, set_lang, get_lang
#   btn = QPushButton(tr("Aufnahme starten"))
#   set_lang("en")   # oder "de"
#
# Neue Sprache = neues Dict + Eintrag in _TABLES. Neue übersetzbare Strings einfach
# mit tr(...) umschließen und (optional) hier eine Übersetzung ergänzen.

_LANG = "de"

# Deutsche Quell-Strings -> Englisch.
_EN = {
    # ── Chrome / allgemein ──
    "Overlays": "Overlays",
    "Sprache": "Language",
    "Die Sprache wird beim nächsten Start von iDash übernommen.":
        "The language will be applied the next time iDash starts.",
    "Edit Layout": "Edit layout",
    "Global Alpha": "Global alpha",
    "Overlay Opacity": "Overlay opacity",
    "Basis-Schriftgröße": "Base font size",
    "Auf Standard zurücksetzen": "Reset to defaults",
    "inaktiv": "inactive",
    "OBS-URL": "OBS URL",
    "Kopieren": "Copy",
    "Kopiert!": "Copied!",
    "Adresse dieses Overlays fuer eine OBS Browser Source":
        "This overlay's address for an OBS browser source",

    # ── Card-Titel ──
    "AUFNEHMEN": "RECORD",
    "ABSPIELEN": "PLAYBACK",
    "TÖNE": "SOUNDS",
    "SCHRIFTGRÖSSE": "FONT SIZE",

    # ── Track Engineer: Aufnehmen ──
    "●  Aufnahme starten": "●  Start recording",
    "●  Aufnahme läuft – stoppen": "●  Recording — stop",
    "Auf leerem Server (Solo / Training) fahren. Runden mit Incident "
    "werden automatisch verworfen, die schnellste saubere Runde wird zur Referenz.":
        "Drive on an empty server (solo / practice). Laps with an incident are "
        "discarded automatically; the fastest clean lap becomes the reference.",

    # ── Track Engineer: Abspielen ──
    "▶  Coach starten": "▶  Start coach",
    "▶  Coach läuft – stoppen": "▶  Coach running — stop",
    "Lead-Time": "Lead time",
    "Vorlauf des Pieps vor dem Punkt. Skaliert automatisch mit dem Tempo.":
        "Lead of the beep before the point. Scales automatically with speed.",
    "Lautstärke": "Volume",

    # ── Track Engineer: Pre-Beep ──
    "◉  Pre-Beep (Bremse)": "◉  Pre-beep (brake)",
    "Countdown-Töne vor dem Bremspunkt. Nur für die Bremse.":
        "Countdown tones before the braking point. Brake only.",
    "Anzahl": "Count",
    "Intervall": "Interval",
    "Offset": "Offset",
    "Feinjustierung: negativ = früher, positiv = später.":
        "Fine-tune: negative = earlier, positive = later.",

    # ── Track Engineer: Töne ──
    "Pre-Bremse": "Pre-brake",
    "Bremse LOS": "Brake GO",
    "Gas": "Throttle",
    "Frequenz": "Frequency",
    "Länge": "Length",
    "Frequenz und Länge der Cue-Töne. Sofort im Overlay hörbar.":
        "Frequency and length of the cue tones. Audible in the overlay instantly.",
    "↺  Coach-Einstellungen zurücksetzen": "↺  Reset coach settings",

    # ── Spalten ──
    "Reifen/Stint": "Tyre/Stint",

    # ── Header-/Footer-Felder ──
    "Uhrzeit": "Time of day",
    "Restzeit": "Time left",
    "Rest-Runden": "Laps left",
    "Runde": "Lap",
    "Session-Typ": "Session type",
    "Position Gesamt": "Position overall",
    "Position Klasse": "Position in class",
    "Delta zur Best": "Delta to best",
    "Tankinhalt": "Fuel level",
    "Sprit-Reichweite (Rdn)": "Fuel range (laps)",
    "Verbrauch Ø": "Avg. consumption",
    "Pit in Runde": "Pit on lap",
    "Stops übrig": "Stops left",
    "Stint-Runden": "Stint laps",
    "Lufttemperatur": "Air temperature",
    "Streckentemperatur": "Track temperature",
    "Streckennässe": "Track wetness",
    "Gap Klasse vorne": "Gap to class ahead",
    "Gap Klasse hinten": "Gap to class behind",
    # Feld-Kategorien
    "Sprit": "Fuel",
    "Umfeld": "Environment",
    "Abstände": "Gaps",

    # ── Card-Titel ──
    "ANZEIGEN WENN": "SHOW WHEN",
    "FAHRER IM FENSTER": "DRIVERS IN WINDOW",
    "ANZEIGE-FENSTER": "DISPLAY WINDOW",
    "UHR / RESTZEIT": "CLOCK / TIME LEFT",

    # ── Sichtbarkeit ──
    "Immer": "Always",
    "Rennen & Replay": "Race & replay",
    "Nur Rennen": "Race only",
    "Nur Replay": "Replay only",

    # ── Uhr / Restzeit ──
    "Uhr (HH:MM)": "Clock (HH:MM)",
    "Restzeit (HH:MM:SS)": "Time left (HH:MM:SS)",
    "Stint-Zeit (HH:MM:SS)": "Stint time (HH:MM:SS)",

    # ── Relative-Fenster ──
    "Vor mir": "Ahead of me",
    "Hinter mir": "Behind me",
    "Fahrer voraus": "Drivers ahead",
    "Fahrer dahinter": "Drivers behind",
    "Anzahl Autos vor und hinter dir im Relative-Fenster.":
        "Number of cars ahead of and behind you in the Relative window.",

    # ── Standings-Fenster ──
    "EIGENE KLASSE": "YOUR CLASS",
    "ANDERE KLASSEN": "OTHER CLASSES",
    "Eigene Klasse: Leader + Fenster um dich. Andere Klassen: nur Leader.":
        "Your class: leader + window around you. Other classes: leader only.",

    # ── Feld-Builder ──
    "+ Feld hinzufügen ▾": "+ Add field ▾",
    "Doppelklick entfernt · Ziehen zum Sortieren":
        "Double-click to remove · drag to reorder",

    # ── Status / Badge ──
    "aktiv": "active",
    "inaktiv": "inactive",

    # ── Sonstiges ──
    "Fenstergröße ziehen": "Drag to resize",

    # ── Design ──
    "Design": "Design",
    "Klassisch": "Classic",
    "Akzent": "Accent",
    "Akzentfarbe": "Accent colour",
    "Eigene Farbe wählen": "Pick a custom colour",
    "iDash-Orange": "iDash orange",
    "Blau": "Blue",
    "Grün": "Green",
    "Gelb": "Yellow",
    "Rot": "Red",
    "Weiß": "White",

    # ── Updates ──
    "Updates": "Updates",
    "Update": "Update",
    "Auf Updates prüfen": "Check for updates",
    "Update verfügbar": "Update available",
    "iDash ist aktuell.": "iDash is up to date.",
    "Version {new} ist verfügbar (installiert: {old}).":
        "Version {new} is available (installed: {old}).",
    "Jetzt installieren? iDash startet danach neu.":
        "Install now? iDash will restart afterwards.",
    "Dieses Release enthält kein passendes Paket.":
        "This release has no matching package.",
    "Release-Seite öffnen": "Open release page",
    "Update wird geladen …": "Downloading update …",
    "Abbrechen": "Cancel",
    "Das Update ist fehlgeschlagen.": "The update failed.",
}

_TABLES = {"de": {}, "en": _EN}

# Verfügbare Sprachen (Code, Anzeigename) — für den Sprachwähler.
LANGUAGES = [("de", "Deutsch"), ("en", "English")]


def set_lang(lang):
    """Aktive Sprache setzen ('de' oder 'en')."""
    global _LANG
    code = str(lang or "de").lower()[:2]
    _LANG = code if code in _TABLES else "de"


def get_lang():
    return _LANG


def tr(text):
    """Übersetzt einen deutschen Quell-String in die aktive Sprache.
    Ohne Übersetzung (oder für 'de') wird der Originaltext zurückgegeben."""
    if text is None:
        return text
    return _TABLES.get(_LANG, {}).get(text, text)
