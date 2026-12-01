# Tests fuer den Updater (app/self_update.py) — komplett offline: ein kleiner
# HTTP-Server im Testprozess spielt den Release-Feed, alle Dateien liegen in
# Temp-Ordnern.
#
#   python app/tests/test_self_update.py        # ohne Zusatzpakete
#   pytest app/tests                            # falls pytest installiert ist

import contextlib
import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import self_update as su  # noqa: E402


# ── Hilfen ───────────────────────────────────────────────────────────────

def make_zip(files: dict) -> bytes:
    """{pfad_im_zip: inhalt} -> ZIP als Bytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


PACKAGE = make_zip({"iDash/iDash.exe": b"neue exe", "iDash/_internal/lib.dll": b"neue lib",
                    "iDash/_internal/overlays/hud.html": b"<html>neu</html>"})


class Feed:
    """Lokaler Release-Feed. `routes` bildet Pfad -> (status, bytes) ab."""

    def __init__(self):
        self.routes = {}
        feed = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                status, body = feed.routes.get(self.path, (404, b"{}"))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def publish(self, tag="v9.9.9", assets=None, body="Neu: alles besser."):
        """Stellt ein Release in den Feed; assets = {name: bytes}."""
        assets = {"iDash-9.9.9-win64.zip": PACKAGE} if assets is None else assets
        listing = []
        for name, blob in assets.items():
            self.routes[f"/dl/{name}"] = (200, blob)
            listing.append({"name": name, "size": len(blob),
                            "browser_download_url": f"{self.base}/dl/{name}",
                            "digest": "sha256:" + hashlib.sha256(blob).hexdigest()})
        self.release(tag_name=tag, body=body, html_url="https://example.invalid/release", assets=listing)

    def release(self, **fields):
        self.routes["/latest"] = (200, json.dumps(fields).encode("utf-8"))

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@contextlib.contextmanager
def sandbox(version="0.2.29", frozen_install=None):
    """Feed + Temp-Arbeitsordner; biegt die Pfade des Moduls dorthin um."""
    feed = Feed()
    tmp = tempfile.mkdtemp(prefix="idash_update_test_")
    saved = (su.work_dir, su.install_dir, su.__version__, os.environ.get("IDASH_UPDATE_URL"))
    work = os.path.join(tmp, "work")
    os.makedirs(work)
    su.work_dir = lambda: work
    su.install_dir = lambda: frozen_install
    su.__version__ = version
    os.environ["IDASH_UPDATE_URL"] = feed.base + "/latest"
    try:
        yield feed, tmp
    finally:
        su.work_dir, su.install_dir, su.__version__ = saved[:3]
        if saved[3] is None:
            os.environ.pop("IDASH_UPDATE_URL", None)
        else:
            os.environ["IDASH_UPDATE_URL"] = saved[3]
        feed.close()
        shutil.rmtree(tmp, ignore_errors=True)


def raises(fn, *args, **kwargs) -> str:
    """Erwartet einen UpdateError und gibt dessen Text zurueck."""
    try:
        fn(*args, **kwargs)
    except su.UpdateError as exc:
        return str(exc)
    raise AssertionError("UpdateError erwartet")


def write_tree(root: str, files: dict) -> None:
    for name, content in files.items():
        path = os.path.join(root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(content)


def read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


# ── Versionen ────────────────────────────────────────────────────────────

def test_versionsvergleich():
    assert su.parse_version("v0.2.30") == (0, 2, 30)
    assert su.parse_version("iDash 1.4-beta2") == (1, 4)
    assert su.is_newer("0.2.30", "0.2.29")
    assert su.is_newer("v0.3", "0.2.99")
    assert su.is_newer("0.10.0", "0.9.9")            # Zahlen, kein Textvergleich
    assert not su.is_newer("0.2.29", "0.2.29")
    assert not su.is_newer("0.2", "0.2.0")           # gleich trotz anderer Laenge
    assert not su.is_newer("0.2.28", "0.2.29")
    assert not su.is_newer("kaputt", "0.2.29")


# ── Feed ─────────────────────────────────────────────────────────────────

def test_neueres_release_wird_gefunden():
    with sandbox() as (feed, _):
        feed.publish()
        release = su.check()
        assert release.version == "9.9.9" and release.tag == "v9.9.9"
        assert release.asset_name == "iDash-9.9.9-win64.zip"
        assert release.asset_size == len(PACKAGE)
        assert release.sha256 == hashlib.sha256(PACKAGE).hexdigest()
        assert release.notes == "Neu: alles besser."


def test_gleiche_oder_aeltere_version_ist_kein_update():
    with sandbox(version="9.9.9") as (feed, _):
        feed.publish()
        assert su.check() is None
    with sandbox(version="10.0.0") as (feed, _):
        feed.publish()
        assert su.check() is None


def test_kein_release_und_kaputter_feed():
    with sandbox() as (feed, _):
        assert su.fetch_latest() is None                     # 404 = noch kein Release
        feed.routes["/latest"] = (500, b"oops")
        assert "500" in raises(su.fetch_latest)
        feed.routes["/latest"] = (200, b"kein json")
        raises(su.fetch_latest)
        feed.release(name="ohne tag")
        raises(su.fetch_latest)
    os.environ["IDASH_UPDATE_URL"] = "http://127.0.0.1:9/latest"   # nichts lauscht dort
    try:
        assert "nicht erreichbar" in raises(su.fetch_latest, timeout=2)
    finally:
        os.environ.pop("IDASH_UPDATE_URL", None)


def test_paketwahl_nach_edition_und_herkunft():
    lite = make_zip({"iDash.exe": b"lite"})
    with sandbox() as (feed, _):
        feed.publish(assets={"Quelltext.zip": b"x", "iDash-Lite-9.9.9-win64.zip": lite,
                             "iDash-9.9.9-win64.zip": PACKAGE})
        saved = su._edition
        try:
            su._edition = lambda: "full"
            assert su.fetch_latest().asset_name == "iDash-9.9.9-win64.zip"
            su._edition = lambda: "lite"
            assert su.fetch_latest().asset_name == "iDash-Lite-9.9.9-win64.zip"
        finally:
            su._edition = saved
        # Ein Paket, das von einem fremden Server kaeme, wird nicht angeboten.
        feed.release(tag_name="v9.9.9", assets=[{
            "name": "iDash-9.9.9-win64.zip", "size": 3,
            "browser_download_url": "http://boese.example/iDash-9.9.9-win64.zip"}])
        release = su.fetch_latest()
        assert release.version == "9.9.9" and release.asset_url is None


def test_github_urls_nur_per_https_von_github():
    saved = os.environ.pop("IDASH_UPDATE_URL", None)
    try:
        assert su.feed_url() == f"https://api.github.com/repos/{su.DEFAULT_REPO}/releases/latest"
        assert su._trusted_download("https://github.com/a/b/releases/download/v1/iDash-1-win64.zip")
        assert not su._trusted_download("http://github.com/a/b/releases/download/v1/x.zip")
        assert not su._trusted_download("https://github.com.boese.example/x.zip")
        assert not su._trusted_download("https://example.com/x.zip")
    finally:
        if saved is not None:
            os.environ["IDASH_UPDATE_URL"] = saved


# ── Laden ────────────────────────────────────────────────────────────────

def test_download_mit_fortschritt():
    with sandbox() as (feed, _):
        feed.publish()
        seen = []
        path = su.download(su.check(), progress=lambda done, total: seen.append((done, total)))
        assert read(path) == PACKAGE
        assert seen and seen[-1] == (len(PACKAGE), len(PACKAGE))
        assert not os.path.exists(path + ".part")


def test_download_verwirft_falsche_pruefsumme_und_groesse():
    with sandbox() as (feed, _):
        feed.publish()
        release = su.check()
        feed.routes["/dl/iDash-9.9.9-win64.zip"] = (200, PACKAGE[:-1] + b"X")    # gleiche Laenge, anderer Inhalt
        assert "Prüfsumme" in raises(su.download, release)
        feed.routes["/dl/iDash-9.9.9-win64.zip"] = (200, PACKAGE[:100])           # abgeschnitten
        assert "unvollständig" in raises(su.download, release)
        assert os.listdir(su.work_dir()) == []                                   # nichts bleibt liegen


def test_download_abbrechen():
    with sandbox() as (feed, _):
        feed.publish()
        assert "Abgebrochen" in raises(su.download, su.check(), should_cancel=lambda: True)
        assert os.listdir(su.work_dir()) == []


# ── Entpacken ────────────────────────────────────────────────────────────

def _stage_bytes(tmp: str, blob: bytes) -> str:
    path = os.path.join(tmp, "paket.zip")
    with open(path, "wb") as fh:
        fh.write(blob)
    return su.stage(path)


def test_entpacken_mit_und_ohne_unterordner():
    with sandbox() as (_, tmp):
        folder = _stage_bytes(tmp, PACKAGE)
        assert os.path.basename(folder) == "iDash"
        assert read(os.path.join(folder, "iDash.exe")) == b"neue exe"
        assert read(os.path.join(folder, "_internal", "lib.dll")) == b"neue lib"
        flat = _stage_bytes(tmp, make_zip({"iDash.exe": b"flach"}))
        assert read(os.path.join(flat, "iDash.exe")) == b"flach"
        assert not os.path.exists(os.path.join(flat, "iDash"))        # alter Stand wurde geleert


def test_entpacken_lehnt_unbrauchbare_pakete_ab():
    with sandbox() as (_, tmp):
        assert "fehlt" in raises(_stage_bytes, tmp, make_zip({"liesmich.txt": b"x"}))
        assert "außerhalb" in raises(_stage_bytes, tmp, make_zip({"../../boese.exe": b"x", "iDash.exe": b"x"}))
        assert not os.path.exists(os.path.join(os.path.dirname(tmp), "boese.exe"))
        raises(_stage_bytes, tmp, b"das ist kein zip")
        assert not os.path.exists(os.path.join(su.work_dir(), "staging"))


# ── Tauschen ─────────────────────────────────────────────────────────────

def _installed(tmp: str) -> str:
    target = os.path.join(tmp, "Programme", "iDash")
    write_tree(target, {"iDash.exe": b"alte exe", "_internal/lib.dll": b"alte lib",
                        "_internal/weg.dll": b"gibt es neu nicht mehr",
                        "setups/mein_setup.htm": b"NUTZERDATEN", "notiz.txt": b"vom Nutzer"})
    return target


def test_tausch_ersetzt_programm_und_behaelt_nutzerdateien():
    with sandbox() as (_, tmp):
        target = _installed(tmp)
        source = _stage_bytes(tmp, PACKAGE)
        assert su.swap(target, source, restart=False, wait_sec=2) == 0
        assert read(os.path.join(target, "iDash.exe")) == b"neue exe"
        assert read(os.path.join(target, "_internal", "lib.dll")) == b"neue lib"
        assert not os.path.exists(os.path.join(target, "_internal", "weg.dll"))
        assert read(os.path.join(target, "setups", "mein_setup.htm")) == b"NUTZERDATEN"
        assert read(os.path.join(target, "notiz.txt")) == b"vom Nutzer"
        assert not os.path.exists(target + ".old")

        su.install_dir = lambda: target                      # "die neue EXE startet"
        status = su.finish_pending_update()
        assert status["ok"] is True
        assert not os.path.exists(os.path.join(su.work_dir(), "staging"))
        assert su.finish_pending_update() is None            # Ergebnis nur einmal melden


def test_tausch_stellt_bei_fehler_den_alten_stand_wieder_her():
    with sandbox() as (_, tmp):
        target = _installed(tmp)
        before = sorted(os.listdir(target))
        missing_source = os.path.join(tmp, "gibt", "es", "nicht")
        assert su.swap(target, missing_source, restart=False, wait_sec=2) == 1
        assert sorted(os.listdir(target)) == before
        assert read(os.path.join(target, "iDash.exe")) == b"alte exe"
        assert read(os.path.join(target, "setups", "mein_setup.htm")) == b"NUTZERDATEN"
        assert not os.path.exists(target + ".old")
        status = su.finish_pending_update()
        assert status["ok"] is False and "alten Version" in status["error"]


def test_tausch_wartet_nicht_ewig_auf_einen_gesperrten_ordner():
    if sys.platform != "win32":
        return                                               # Sperren verhalten sich nur dort so
    with sandbox() as (_, tmp):
        target = _installed(tmp)
        source = _stage_bytes(tmp, PACKAGE)
        with open(os.path.join(target, "iDash.exe"), "rb"):  # "alte App laeuft noch"
            assert su.swap(target, source, restart=False, wait_sec=1.0) == 1
        assert read(os.path.join(target, "iDash.exe")) == b"alte exe"
        assert "Benutzung" in su.finish_pending_update()["error"]


def test_selbst_installieren_nur_als_exe_mit_schreibrecht():
    with sandbox() as (_, tmp):
        ok, why = su.can_self_install()
        assert not ok and "Quelltext" in why
        su.install_dir = lambda: _installed(tmp)
        assert su.can_self_install() == (True, "")
        su.install_dir = lambda: os.path.join(tmp, "fehlt", "ganz", "iDash")
        ok, why = su.can_self_install()
        assert not ok and "Schreibrecht" in why


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("  ok   ", name)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                print("  FEHL ", name, repr(exc))
    print("\nALLE OK" if not failed else f"\n{failed} FEHLGESCHLAGEN")
    sys.exit(1 if failed else 0)
