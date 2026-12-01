# ibt_reader.py
#
# Zugriff auf iRacings Telemetriedateien (.ibt): wo sie liegen, welche es gibt
# und was drinsteht. Das Dateiformat selbst liest die IBT-Klasse aus pyirsdk —
# hier steckt nur die Komfortschicht fuer die Auswertungs-Tools (Setup-Comparer,
# Track-Engineer-Analyse, Performance-Monitor) und die /api/ibt*-Endpunkte.
#
#   ibt_reader.telemetry_dir()            -> Ordner mit den .ibt
#   ibt_reader.list_ibt(limit=20)         -> Pfade, neueste zuerst
#   ibt_reader.latest_ibt()               -> neueste Datei oder None
#   data = ibt_reader.read(pfad, ("Speed", "LapDistPct"))
#   for row in data:  row["Speed"] ...    -> ein Sample pro Schleifendurchlauf
#
# Hinweis: iRacing haelt die .ibt der LAUFENDEN Session exklusiv gesperrt. Sie
# laesst sich erst lesen, wenn man die Strecke verlassen hat; read() wirft bis
# dahin PermissionError (ein OSError) — Aufrufer behandeln das selbst.

import os
import sys

import irsdk

# Kleiner als Haupt- plus Disk-Header kann keine gueltige .ibt sein.
_MIN_FILE_BYTES = 144


def _documents_dirs():
    """Kandidaten fuer den Dokumente-Ordner, wahrscheinlichster zuerst.

    Windows kennt den echten Ort (auch wenn er nach OneDrive umgeleitet ist oder
    'Dokumente' heisst) — den fragen wir zuerst ab und raten erst danach."""
    found = []
    if sys.platform == "win32":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(520)
            # CSIDL_PERSONAL = 5 (Eigene Dokumente), 0 = aktueller Pfad
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
                found.append(buf.value)
        except Exception:
            pass
    home = os.path.expanduser("~")
    for parent in (home, os.path.join(home, "OneDrive")):
        for name in ("Documents", "Dokumente"):
            found.append(os.path.join(parent, name))
    seen, unique = set(), []
    for d in found:
        key = os.path.normcase(os.path.normpath(d))
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def telemetry_dir():
    """Ordner, in den iRacing die .ibt schreibt — oder None, wenn es keinen gibt.

    Mit der Umgebungsvariable IDASH_IBT_DIR laesst sich ein eigener Ordner
    erzwingen (z.B. fuer ein Archiv auf einer anderen Platte)."""
    forced = os.environ.get("IDASH_IBT_DIR", "").strip()
    if forced:
        return forced if os.path.isdir(forced) else None
    for docs in _documents_dirs():
        folder = os.path.join(docs, "iRacing", "telemetry")
        if os.path.isdir(folder):
            return folder
    return None


def list_ibt(limit=None, folder=None):
    """Alle .ibt im Telemetrie-Ordner, neueste zuerst (nach Aenderungszeit)."""
    folder = folder or telemetry_dir()
    if not folder:
        return []
    stamped = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.lower().endswith(".ibt") and entry.is_file():
                    try:
                        stamped.append((entry.stat().st_mtime, entry.path))
                    except OSError:
                        continue
    except OSError:
        return []
    stamped.sort(reverse=True)
    paths = [path for _mtime, path in stamped]
    return paths[:limit] if limit else paths


def latest_ibt(folder=None):
    """Pfad der zuletzt geschriebenen .ibt oder None."""
    newest = list_ibt(limit=1, folder=folder)
    return newest[0] if newest else None


class IbtRow:
    """Sicht auf EIN Sample. Liest sich wie ein dict, kopiert aber nichts —
    bei Stunden-Sessions mit 60 Hz waeren echte dicts pro Sample zu teuer."""

    __slots__ = ("_columns", "_index")

    def __init__(self, columns, index):
        self._columns = columns
        self._index = index

    def __getitem__(self, channel):
        return self._columns[channel][self._index]

    def __contains__(self, channel):
        return channel in self._columns

    def get(self, channel, default=None):
        column = self._columns.get(channel)
        return default if column is None else column[self._index]

    def keys(self):
        return self._columns.keys()


class IbtData:
    """Die angeforderten Kanaele einer .ibt, spaltenweise im Speicher.

    columns[kanal] ist eine Liste mit einem Wert pro Sample. Kanaele, die es in
    der Datei nicht gibt, fehlen einfach (`"X" in data` prueft das)."""

    def __init__(self, path, columns, count):
        self.path = path
        self.columns = columns
        self.count = count

    def __len__(self):
        return self.count

    def __contains__(self, channel):
        return channel in self.columns

    def __iter__(self):
        columns = self.columns
        for index in range(self.count):
            yield IbtRow(columns, index)

    def row(self, index):
        return IbtRow(self.columns, index)


def channel_names(path):
    """Namen aller Kanaele, die in der Datei stecken."""
    ibt = _open(path)
    try:
        return list(ibt.var_headers_names or ())
    finally:
        ibt.close()


def read(path, channels):
    """Liest die genannten Kanaele komplett ein und gibt ein IbtData zurueck.

    Nur das Noetige anfordern: jede .ibt enthaelt mehrere hundert Kanaele,
    darunter die 64 Autos breiten CarIdx*-Felder."""
    ibt = _open(path)
    try:
        available = set(ibt.var_headers_names or ())
        columns = {}
        for name in channels:
            if name in available and name not in columns:
                values = ibt.get_all(name)
                if values is not None:
                    columns[name] = values
    finally:
        ibt.close()
    count = min((len(v) for v in columns.values()), default=0)
    return IbtData(path, columns, count)


def _open(path):
    if os.path.getsize(path) < _MIN_FILE_BYTES:
        raise ValueError(f"keine gueltige .ibt (zu klein): {path}")
    ibt = irsdk.IBT()
    try:
        ibt.open(path)
    except Exception:
        ibt.close()
        raise
    return ibt


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else latest_ibt()
    if not target:
        raise SystemExit("Keine .ibt gefunden.")
    names = channel_names(target)
    print(f"{target}\n{len(names)} Kanaele")
    probe = read(target, ("SessionTime", "Speed", "LapDistPct"))
    print(f"{len(probe)} Samples")
    if len(probe):
        first, last = probe.row(0), probe.row(len(probe) - 1)
        print(f"SessionTime {first.get('SessionTime')} … {last.get('SessionTime')}")
