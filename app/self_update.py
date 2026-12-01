# self_update.py
#
# Der Updater von iDash. Quelle sind die GitHub-Releases des Projekts:
#
#   1. check()      fragt das neueste Release ab und vergleicht die Version.
#   2. download()   laedt das Paket (iDash-<version>-win64.zip) und prueft
#                   Groesse und SHA-256.
#   3. stage()      entpackt es in einen Zwischenordner.
#   4. start_swap() startet die NEUE iDash.exe aus dem Zwischenordner im
#                   Tauschmodus (--apply-update); die laufende App beendet sich.
#   5. Die neue EXE wartet, bis die alte weg ist, schiebt den alten
#      Programmordner beiseite, kopiert sich an dessen Stelle, uebernimmt
#      Nutzerdateien (z.B. setups\) und startet iDash neu. Geht dabei etwas
#      schief, wird der alte Ordner zurueckgeholt.
#
# Aus dem Quelltext gestartet (nicht als EXE) wird nur geprueft und auf die
# Release-Seite verwiesen — dort aktualisiert man per git.
#
# Einstellungen (Umgebungsvariablen):
#   IDASH_UPDATE=0            Pruefung abschalten
#   IDASH_UPDATE_REPO=a/b     anderes GitHub-Repo
#   IDASH_UPDATE_URL=...      komplette Feed-URL (JSON im Format von GitHubs
#                             "latest release"); fuer Tests und eigene Server
#
# Nur Standardbibliothek, kein Qt: das Modul laeuft auch im Tauschmodus, bevor
# irgendein Fenster existiert.

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass

from _version import __version__

DEFAULT_REPO = "famlaubscher/idash"
EXE_NAME = "iDash.exe"
SWAP_FLAG = "--apply-update"
USER_AGENT = f"iDash/{__version__} (updater)"

# Was ein Release-Paket heissen muss, damit es zur laufenden Edition passt.
_ASSET_PATTERNS = {
    "full": re.compile(r"^iDash-\d[\w.]*-win64\.zip$", re.IGNORECASE),
    "lite": re.compile(r"^iDash-Lite-\d[\w.]*-win64\.zip$", re.IGNORECASE),
}

_CHUNK = 256 * 1024


class UpdateError(Exception):
    """Etwas am Update hat nicht geklappt; der Text ist fuer den Nutzer gedacht."""


@dataclass
class Release:
    version: str                 # "0.2.30"
    tag: str                     # "v0.2.30"
    notes: str                   # Release-Text (kann leer sein)
    page_url: str                # Release-Seite im Browser
    asset_name: str | None = None
    asset_url: str | None = None
    asset_size: int = 0
    sha256: str | None = None    # hex, wenn das Release ihn mitliefert


# ── Versionen ────────────────────────────────────────────────────────────

def parse_version(text) -> tuple:
    """'v0.2.30' -> (0, 2, 30). Zusaetze wie '-beta' werden ignoriert."""
    match = re.search(r"\d+(?:\.\d+)*", str(text or ""))
    if not match:
        raise ValueError(f"keine Versionsnummer: {text!r}")
    return tuple(int(part) for part in match.group(0).split("."))


def is_newer(candidate, current=None) -> bool:
    """True, wenn `candidate` eine hoehere Version ist als `current` (ohne
    Angabe: als die laufende Version)."""
    try:
        a, b = parse_version(candidate), parse_version(__version__ if current is None else current)
    except ValueError:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


# ── Wo liegt was ─────────────────────────────────────────────────────────

def is_frozen() -> bool:
    """Laeuft iDash als gepackte EXE (und nicht aus dem Quelltext)?"""
    return bool(getattr(sys, "frozen", False))


def install_dir() -> str | None:
    """Programmordner der laufenden EXE; None beim Start aus dem Quelltext."""
    return os.path.dirname(os.path.abspath(sys.executable)) if is_frozen() else None


def work_dir() -> str:
    """Arbeitsordner des Updaters (Downloads, Zwischenordner, Protokoll)."""
    path = os.path.join(os.path.expanduser("~"), ".idash_overlay", "update")
    os.makedirs(path, exist_ok=True)
    return path


def _log(message: str) -> None:
    try:
        with open(os.path.join(work_dir(), "update.log"), "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {message}\n")
    except OSError:
        pass


# ── Feed ─────────────────────────────────────────────────────────────────

def enabled() -> bool:
    return os.environ.get("IDASH_UPDATE", "1").strip().lower() not in ("0", "false", "no", "off")


def feed_url() -> str:
    custom = os.environ.get("IDASH_UPDATE_URL", "").strip()
    if custom:
        return custom
    repo = os.environ.get("IDASH_UPDATE_REPO", "").strip() or DEFAULT_REPO
    return f"https://api.github.com/repos/{repo}/releases/latest"


def _edition() -> str:
    try:
        import edition
        return "lite" if edition.is_lite() else "full"
    except Exception:
        return "full"


def _open(url: str, timeout: float):
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json, application/octet-stream;q=0.9, */*;q=0.5",
    })
    return urllib.request.urlopen(request, timeout=timeout)


def _trusted_download(url: str) -> bool:
    """Pakete nur von dort laden, wo auch der Feed herkommt: bei GitHub ueber
    HTTPS von github.com, bei einem eigenen Feed vom selben Server."""
    target, feed = urllib.parse.urlsplit(url), urllib.parse.urlsplit(feed_url())
    if feed.netloc == "api.github.com":
        return target.scheme == "https" and target.netloc == "github.com"
    return (target.scheme, target.netloc) == (feed.scheme, feed.netloc)


def fetch_latest(timeout: float = 8.0) -> Release | None:
    """Das neueste Release laut Feed — None, wenn es (noch) keines gibt.
    UpdateError, wenn der Feed nicht erreichbar oder unlesbar ist."""
    try:
        with _open(feed_url(), timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None                                   # Repo ohne Release
        raise UpdateError(f"Update-Server antwortet mit Fehler {exc.code}.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise UpdateError(f"Update-Server nicht erreichbar ({exc}).") from exc

    if not isinstance(data, dict) or not data.get("tag_name"):
        raise UpdateError("Antwort des Update-Servers ist unvollständig.")
    try:
        version = ".".join(str(part) for part in parse_version(data["tag_name"]))
    except ValueError as exc:
        raise UpdateError(f"Release ohne Versionsnummer: {data.get('tag_name')!r}") from exc

    release = Release(version=version, tag=str(data["tag_name"]),
                      notes=str(data.get("body") or "").strip(),
                      page_url=str(data.get("html_url") or ""))
    pattern = _ASSET_PATTERNS[_edition()]
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not pattern.match(name) or not _trusted_download(url):
            continue
        digest = str(asset.get("digest") or "")
        release.asset_name, release.asset_url = name, url
        release.asset_size = int(asset.get("size") or 0)
        release.sha256 = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else None
        break
    return release


def check(timeout: float = 8.0) -> Release | None:
    """Ein Release, das NEUER ist als die laufende Version — sonst None."""
    release = fetch_latest(timeout)
    if release is None or not is_newer(release.version):
        return None
    return release


def open_release_page(release: Release) -> None:
    if release.page_url.startswith("https://"):
        import webbrowser
        webbrowser.open(release.page_url)


# ── Laden und entpacken ──────────────────────────────────────────────────

def can_self_install() -> tuple:
    """(True, "") wenn sich iDash selbst ersetzen kann, sonst (False, Grund)."""
    target = install_dir()
    if target is None:
        return False, "iDash läuft aus dem Quelltext."
    parent = os.path.dirname(target)
    probe = os.path.join(parent, f".idash_write_test_{os.getpid()}")
    try:
        os.mkdir(probe)
        os.rmdir(probe)
    except OSError:
        return False, f"Kein Schreibrecht im Ordner {parent}."
    return True, ""


def download(release: Release, progress=None, should_cancel=None, timeout: float = 30.0) -> str:
    """Laedt das Paket in den Arbeitsordner und gibt den Pfad zurueck.

    progress(geladen, gesamt) wird laufend aufgerufen; liefert should_cancel()
    True, bricht der Download ab (UpdateError)."""
    if not release.asset_url or not release.asset_name:
        raise UpdateError("Dieses Release enthält kein passendes Paket.")
    target = os.path.join(work_dir(), os.path.basename(release.asset_name))
    partial = target + ".part"
    sha = hashlib.sha256()
    done = 0
    try:
        with _open(release.asset_url, timeout) as response, open(partial, "wb") as out:
            total = release.asset_size or int(response.headers.get("Content-Length") or 0)
            while True:
                if should_cancel is not None and should_cancel():
                    raise UpdateError("Abgebrochen.")
                chunk = response.read(_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                sha.update(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
    except UpdateError:
        _discard(partial)
        raise
    except (urllib.error.URLError, OSError) as exc:
        _discard(partial)
        raise UpdateError(f"Download fehlgeschlagen ({exc}).") from exc

    if release.asset_size and done != release.asset_size:
        _discard(partial)
        raise UpdateError(f"Download unvollständig ({done} von {release.asset_size} Bytes).")
    if release.sha256 and sha.hexdigest() != release.sha256:
        _discard(partial)
        raise UpdateError("Die Prüfsumme des Pakets stimmt nicht — Update verworfen.")
    os.replace(partial, target)
    _log(f"geladen: {release.asset_name} ({done} Bytes, sha256 {sha.hexdigest()[:16]}…)")
    return target


def stage(zip_path: str) -> str:
    """Entpackt das Paket in einen frischen Zwischenordner und gibt den Ordner
    zurueck, in dem die neue iDash.exe liegt."""
    root = os.path.join(work_dir(), "staging")
    _remove_tree(root)
    os.makedirs(root)
    base = os.path.realpath(root)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for member in archive.infolist():
                destination = os.path.realpath(os.path.join(base, member.filename))
                if destination != base and not destination.startswith(base + os.sep):
                    raise UpdateError("Das Paket enthält Pfade außerhalb des Zielordners.")
            archive.extractall(base)
    except (zipfile.BadZipFile, OSError) as exc:
        _remove_tree(root)
        raise UpdateError(f"Das Paket lässt sich nicht entpacken ({exc}).") from exc
    except UpdateError:
        _remove_tree(root)
        raise

    # Die EXE liegt entweder direkt im Paket oder in genau einem Unterordner.
    candidates = [base] + [os.path.join(base, name) for name in os.listdir(base)
                           if os.path.isdir(os.path.join(base, name))]
    for folder in candidates:
        if os.path.isfile(os.path.join(folder, EXE_NAME)):
            return folder
    _remove_tree(root)
    raise UpdateError(f"Im Paket fehlt {EXE_NAME}.")


# ── Tauschen ─────────────────────────────────────────────────────────────

def _spawn(command, cwd: str) -> None:
    """Startet eine iDash.exe als eigenstaendigen Prozess, der das Ende des
    aufrufenden ueberlebt.

    PYINSTALLER_RESET_ENVIRONMENT ist Pflicht: ohne die Variable haelt sich
    eine von einer PyInstaller-App gestartete PyInstaller-EXE fuer einen
    Kindprozess DERSELBEN Anwendung und laedt deren (alte) Programmdateien —
    der Tausch liefe dann mit altem Code und gesperrtem Ordner."""
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(command, cwd=cwd, env=env, close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def start_swap(staged_dir: str) -> None:
    """Startet die neue EXE im Tauschmodus. Danach muss sich die laufende App
    sofort beenden — der Tausch wartet auf ihr Prozessende."""
    target = install_dir()
    if target is None:
        raise UpdateError("iDash läuft aus dem Quelltext.")
    command = [os.path.join(staged_dir, EXE_NAME), SWAP_FLAG, target, str(os.getpid())]
    _log("starte Tausch: " + " ".join(command))
    try:
        _spawn(command, staged_dir)
    except OSError as exc:
        raise UpdateError(f"Die neue Version lässt sich nicht starten ({exc}).") from exc


def swap_requested(argv) -> bool:
    return SWAP_FLAG in argv


def apply_update_main(argv) -> int:
    """Einstieg der NEUEN EXE im Tauschmodus:  iDash.exe --apply-update <ziel> <pid>"""
    try:
        at = argv.index(SWAP_FLAG)
        target = os.path.abspath(argv[at + 1])
        old_pid = int(argv[at + 2]) if len(argv) > at + 2 else None
    except (ValueError, IndexError):
        _log("Tauschmodus mit unvollständigen Argumenten aufgerufen: " + " ".join(argv))
        return 2
    source = os.path.dirname(os.path.abspath(sys.executable)) if is_frozen() else None
    if source is None:
        _log("Tauschmodus funktioniert nur aus der gepackten EXE.")
        return 2
    return swap(target, source, old_pid=old_pid)


def swap(target: str, source: str, old_pid=None, restart: bool = True, wait_sec: float = 60.0) -> int:
    """Ersetzt den Programmordner `target` durch den Inhalt von `source`.
    Rueckgabe 0 bei Erfolg, 1 wenn der alte Stand wiederhergestellt wurde."""
    backup = target + ".old"
    _log(f"Tausch: {source} -> {target}")
    _wait_for_exit(old_pid, wait_sec)
    _remove_tree(backup)
    try:
        _rename_when_free(target, backup, wait_sec)
    except OSError as exc:
        _finish(False, f"Der Programmordner ist noch in Benutzung ({exc}).")
        if restart:
            _launch(target)
        return 1

    try:
        shutil.copytree(source, target)
        _keep_user_files(backup, target)
    except Exception as exc:                      # egal was: alten Stand zurueckholen
        _log(f"Kopieren fehlgeschlagen: {exc!r} — stelle den alten Stand wieder her")
        _remove_tree(target)
        try:
            os.rename(backup, target)
        except OSError as rollback_error:
            _finish(False, f"Update fehlgeschlagen UND Wiederherstellung fehlgeschlagen: {rollback_error}. "
                           f"Der alte Programmordner liegt unter {backup}.")
            return 1
        _finish(False, f"Das Update konnte nicht eingespielt werden ({exc}). iDash läuft in der alten Version weiter.")
        if restart:
            _launch(target)
        return 1

    _remove_tree(backup)
    _finish(True, "")
    if restart:
        _launch(target)
    return 0


def _wait_for_exit(pid, wait_sec: float) -> None:
    """Wartet, bis der alte Prozess beendet ist (hoechstens wait_sec)."""
    if not pid or sys.platform != "win32":
        return
    try:
        import ctypes
        SYNCHRONIZE = 0x00100000
        handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if handle:
            ctypes.windll.kernel32.WaitForSingleObject(handle, int(wait_sec * 1000))
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def _rename_when_free(source: str, destination: str, wait_sec: float) -> None:
    """Benennt um und versucht es so lange erneut, bis Windows die Dateien
    freigegeben hat (kurz nach Prozessende halten Virenscanner sie noch)."""
    deadline = time.monotonic() + wait_sec
    while True:
        try:
            os.rename(source, destination)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def _keep_user_files(old_dir: str, new_dir: str) -> None:
    """Alles, was der Nutzer in den Programmordner gelegt hat (z.B. setups\\),
    in die neue Version mitnehmen: jede oberste Datei/jeder Ordner, den das
    neue Paket nicht selbst mitbringt."""
    for name in os.listdir(old_dir):
        if not os.path.lexists(os.path.join(new_dir, name)):
            shutil.move(os.path.join(old_dir, name), os.path.join(new_dir, name))


def _launch(folder: str) -> None:
    try:
        _spawn([os.path.join(folder, EXE_NAME)], folder)
    except OSError as exc:
        _log(f"Neustart fehlgeschlagen: {exc}")


def _status_path() -> str:
    return os.path.join(work_dir(), "status.json")


def _finish(ok: bool, error: str) -> None:
    _log("Tausch erfolgreich" if ok else f"Tausch fehlgeschlagen: {error}")
    try:
        with open(_status_path(), "w", encoding="utf-8") as fh:
            json.dump({"ok": ok, "error": error, "version": __version__, "time": time.time()}, fh)
    except OSError:
        pass


def finish_pending_update() -> dict | None:
    """Beim normalen Start aufrufen. Raeumt Reste eines Updates weg (Paket,
    Zwischenordner, alter Programmordner) und liefert einmalig dessen Ergebnis:
    {"ok": bool, "error": str, "version": str} — oder None, wenn nichts anlag."""
    status = None
    try:
        with open(_status_path(), "r", encoding="utf-8") as fh:
            status = json.load(fh)
    except (OSError, ValueError):
        status = None
    _discard(_status_path())

    base = work_dir()
    _remove_tree(os.path.join(base, "staging"))
    try:
        for name in os.listdir(base):
            if name.lower().endswith((".zip", ".part")):
                _discard(os.path.join(base, name))
    except OSError:
        pass
    target = install_dir()
    if target:
        _remove_tree(target + ".old")
    return status if isinstance(status, dict) else None


def _discard(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _remove_tree(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


if __name__ == "__main__":
    print(f"iDash {__version__} — Feed: {feed_url()}")
    try:
        found = fetch_latest()
    except UpdateError as problem:
        raise SystemExit(f"Fehler: {problem}")
    if found is None:
        print("Kein Release gefunden.")
    else:
        newer = "NEUER" if is_newer(found.version) else "nicht neuer"
        print(f"Neuestes Release: {found.tag} ({newer} als die laufende Version)")
        print(f"Paket: {found.asset_name or '— keins für diese Edition —'}")
