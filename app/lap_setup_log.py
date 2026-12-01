# lap_setup_log.py
#
# Taggt LIVE jede gefahrene Runde mit dem aktiven iRacing-Setup, damit der
# spaetere A/B-Setup-Vergleich die .ibt-Runden AUTOMATISCH den Setups zuordnen
# kann -- ohne manuelles "Runde 1-10 = A".
#
# Quelle ist iRacings eigenes Feld DriverInfo.DriverSetupName (+ das
# modified-Flag und ein Hash der CarSetup-Werte, um dieselbe Basis von einer
# nachjustierten Variante zu unterscheiden). Pro abgeschlossener Runde wird
# festgehalten, welches Setup aktiv war; das Log wird atomar persistiert.
#
# NUR LIVE sinnvoll: eine fertige .ibt speichert das Session-YAML nur als einen
# Snapshot -- mid-session-Setupwechsel sind daraus nicht rekonstruierbar. Der
# Post-Run-Vergleich liest dieses Log + die .ibt und splittet die Runden.

import json
import os
import re
import hashlib
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


class LapSetupLogger:
    """Haelt pro Runde fest, welches Setup aktiv war. `feed(ir)` wird im
    Live-Server (gedrosselt) pro Tick gerufen."""

    def __init__(self, path: str):
        self.path = path
        self._sub_session = None      # aktuelle SubSessionID (Session-Wechsel -> Reset)
        self._last_lap = None
        self._laps: dict[int, dict] = {}
        self._meta: dict = {}

    # ── pro Tick ────────────────────────────────────────────────────
    def feed(self, ir) -> None:
        lap = self._scalar(ir, "Lap")
        if lap is None:
            return
        try:
            lap = int(lap)
        except (TypeError, ValueError):
            return

        # Session-Wechsel erkennen -> Log frisch beginnen
        sid = self._weekend(ir, "SubSessionID")
        if sid != self._sub_session:
            self._sub_session = sid
            self._laps = {}
            self._last_lap = None
            self._meta = {
                "sub_session_id": sid,
                "session_id":  self._weekend(ir, "SessionID"),
                "date":        datetime.now().isoformat(timespec="seconds"),
                "car_path":    self._me(ir, "CarPath"),
                "car_screen":  self._me(ir, "CarScreenName"),
                "driver":      self._me(ir, "UserName"),
                "track":       self._weekend(ir, "TrackDisplayName"),
                "track_config": self._weekend(ir, "TrackConfigName"),
            }

        # Rundenwechsel: die eben abgeschlossene Runde mit dem aktiven Setup taggen
        if self._last_lap is not None and lap != self._last_lap and lap > self._last_lap:
            self._record(self._last_lap, ir)
            self._save()
        self._last_lap = lap

    def _record(self, lap: int, ir) -> None:
        lt = self._round(self._scalar(ir, "LapLastLapTime"))
        rec = {
            "lap": lap,
            "setup": self._setup_name(ir),
            "modified": bool(self._driverinfo(ir, "DriverSetupIsModified")),
            "hash": self._setup_hash(ir),
            "t": self._round(self._scalar(ir, "SessionTime")),
            "session_type": self._session_type(ir),        # Practice/Qualify/Race
            "lap_time": lt if (lt and lt > 0.5) else None,
            "air_temp": self._round(self._scalar(ir, "AirTemp")),
            "track_temp": self._round(self._scalar(ir, "TrackTemp")),
            "wetness": self._scalar(ir, "TrackWetness"),    # iRacing-Enum (int)
        }
        self._laps[lap] = rec

    def _save(self) -> None:
        data = dict(self._meta)
        data["laps"] = [self._laps[k] for k in sorted(self._laps)]
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self.path)
        except Exception:
            logger.exception("Konnte lap_setup_log nicht schreiben")

    # ── sichere Reads ───────────────────────────────────────────────
    @staticmethod
    def _scalar(ir, key):
        try:
            return ir[key]
        except Exception:
            return None

    @staticmethod
    def _round(v):
        try:
            return round(float(v), 2)
        except (TypeError, ValueError):
            return None

    def _driverinfo(self, ir, key):
        try:
            return ir["DriverInfo"][key]
        except Exception:
            return None

    def _weekend(self, ir, key):
        try:
            return ir["WeekendInfo"][key]
        except Exception:
            return None

    def _me(self, ir, key):
        """Feld des eigenen Fahrers aus DriverInfo.Drivers[DriverCarIdx]."""
        try:
            di = ir["DriverInfo"]
            return di["Drivers"][di["DriverCarIdx"]].get(key) or None
        except Exception:
            return None

    def _session_type(self, ir):
        """Typ der aktuellen Session (Practice/Qualify/Race)."""
        try:
            snum = int(ir["SessionNum"])
            for s in ir["SessionInfo"]["Sessions"]:
                if int(s.get("SessionNum")) == snum:
                    return s.get("SessionType")
        except Exception:
            pass
        return None

    def _setup_name(self, ir) -> str:
        """Basisname aus DriverInfo.DriverSetupName (ohne Pfad und .sto)."""
        raw = self._driverinfo(ir, "DriverSetupName") or ""
        if not raw:
            return ""
        base = re.split(r"[\\/]", str(raw))[-1]
        base = re.sub(r"\.sto$", "", base, flags=re.IGNORECASE)
        return base.strip()

    def _setup_hash(self, ir) -> str:
        """Hash ueber die CarSetup-Werte (ohne UpdateCount) -- unterscheidet
        dieselbe Setup-Basis von einer nachjustierten Variante."""
        try:
            setup = ir["CarSetup"]
        except Exception:
            return ""
        if not isinstance(setup, dict):
            return ""
        payload = {k: v for k, v in setup.items() if k != "UpdateCount"}
        try:
            blob = json.dumps(payload, sort_keys=True, default=str)
        except Exception:
            return ""
        return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:8]
