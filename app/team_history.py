# team_history.py
#
# Team-Cockpit: schreibt pro TEAM pro RENNEN pro FAHRER mit — Runden, Ø/beste
# Rundenzeit, Ø der letzten 5, Incidents, Stints, Verbrauch und (nur fuers eigene
# Auto) Reifen-Degradation.
#
# QUELLEN — bewusst nur Dinge, die ohnehin schon fliessen:
#   * Rundenzeiten  : CarIdxLastLapTime — oeffentlich fuer ALLE Autos
#   * Stints/Stops  : PitTracker (CarIdxOnPitRoad ist ebenfalls ein Array)
#   * Verbrauch     : payload["strategy"]["avg_fuel_per_lap"] — NUR fuer eigene
#                     Stints. Sprit-Daten gibt iRacing allein dem, der faehrt;
#                     beim Zuschauen bleibt der Verbrauch des Kollegen leer.
#   * Reifen        : LF/RF/LR/RRwearL|M|R — Rest-Lauffläche in % (100 = neu),
#                     live verfuegbar, aber NUR fuers eigene Auto. Fremde Fahrer
#                     bleiben daher ohne Deg (Phase 2: Stint-Ende-Paket teilen).
#
# PERSISTENZ: atomar nach team_history.json — dasselbe Muster wie
# telemetry_status.json (Server schreibt, Overlay-Manager liest → keine
# Schreibkonkurrenz). Nebeneffekt: die Statistik ueberlebt einen Neustart.
#
# WICHTIG: Diese Klasse wird NICHT von _reset_builders() geleert. Sie ist
# Historie — ein Sessionwechsel (SubSessionID) legt lediglich einen neuen
# Renn-Eintrag an, statt alles zu vergessen.

import json
import os
import threading
import time

CORNERS = ("LF", "RF", "LR", "RR")

MAX_RACES_PER_TEAM = 40      # aeltere Rennen fallen raus, sonst waechst die Datei ewig
LAST5 = 5


def _f(v):
    try:
        f = float(v)
        return f if f == f else None          # NaN raus
    except (TypeError, ValueError):
        return None


class TeamHistory:
    SAVE_EVERY_S = 10.0

    def __init__(self, ir, path: str):
        self.ir = ir
        self.path = path
        self.pit_tracker = None               # vom Server gesetzt
        self._lock = threading.RLock()        # gegen Delete-Klicks aus dem GUI-Thread
        self._data = self._load()
        self._last_save = 0.0
        self._dirty = False
        self._our_lap = None                  # zuletzt gesehene Rundenzahl unseres Autos
        self._stint_wear0 = None              # Rest-Lauffläche bei Stint-Beginn
        self._last_stint_laps = None
        self._cur_race = None                 # (team_key, race_key) des laufenden Rennens
        # Beim Start ist ein persistiertes "active" IMMER von einem frueheren Lauf und
        # damit stale — sonst erscheint das letzte Rennen (z. B. von gestern) ewig als
        # "AKTIV". Leeren; der Tick-Loop setzt es live neu, sobald wirklich in einem
        # Rennen gefahren wird. Sofort persistieren, damit der Manager schon vor dem
        # ersten Tick None sieht.
        if self._data.get("active") is not None:
            self._data["active"] = None
            self._dirty = True
            self._persist(force=True)

    def _set_active(self, val) -> None:
        """active nur bei echter Aenderung schreiben (spart Writes) und dabei dirty
        setzen, damit es auch persistiert wird."""
        with self._lock:
            if self._data.get("active") != val:
                self._data["active"] = val
                self._dirty = True

    def mark_inactive(self) -> None:
        """Vom Server bei Verbindungsverlust aufgerufen: nichts laeuft mehr -> kein
        AKTIV. (update() wird im getrennten Zustand nicht aufgerufen, deshalb hier.)"""
        self._set_active(None)
        self._persist(force=True)

    # ── Datei ────────────────────────────────────────────────────────
    def _load(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("teams"), dict):
                return d
        except Exception:
            pass
        return {"version": 1, "teams": {}, "active": None}

    def _persist(self, force=False) -> None:
        now = time.time()
        if not self._dirty:
            return
        if not force and (now - self._last_save) < self.SAVE_EVERY_S:
            return
        self._last_save = now
        self._dirty = False
        try:
            # Snapshot unter Lock, damit ein gleichzeitiger Delete (GUI-Thread) nicht
            # mitten im Serialisieren die Struktur aendert (dict changed size).
            with self._lock:
                blob = json.dumps(self._data, indent=1)
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(blob)
            os.replace(tmp, self.path)        # atomar -> Manager liest nie halb
        except Exception:
            pass

    # ── Telemetrie-Helfer ────────────────────────────────────────────
    def _arr(self, name):
        try:
            v = self.ir[name]
            return v if isinstance(v, (list, tuple)) else None
        except Exception:
            return None

    def _at(self, name, idx):
        a = self._arr(name)
        try:
            if a is not None and 0 <= idx < len(a):
                return a[idx]
        except Exception:
            pass
        return None

    def _scalar(self, name):
        try:
            return _f(self.ir[name])
        except Exception:
            return None

    def _session_type(self):
        """Typ der aktuellen Session (Practice/Qualify/Race) aus dem YAML —
        gleiche Mechanik wie lap_setup_log._session_type."""
        try:
            snum = int(self.ir["SessionNum"])
            for s in self.ir["SessionInfo"]["Sessions"]:
                if int(s.get("SessionNum")) == snum:
                    return s.get("SessionType")
        except Exception:
            pass
        return None

    def _current_driver(self, drivers, car_idx):
        """Aktueller Fahrer unseres Autos. In Team-Events listet DriverInfo den
        ganzen Roster je CarIdx; der aktive Fahrer steht empirisch ZULETZT —
        dieselbe Mechanik wie im Focus-Car-Overlay, die live bestaetigt ist.
        (Achtung: telemetry_server._team_context nimmt den ERSTEN Eintrag und
        benennt damit in Team-Events vermutlich den falschen Fahrer.)"""
        hit = None
        for d in drivers or []:
            if not isinstance(d, dict):
                continue
            if d.get("CarIdx") != car_idx:
                continue
            if d.get("CarIsPaceCar") or d.get("IsPaceCar"):
                continue
            hit = d
        return hit

    def _wear(self):
        """Rest-Lauffläche in % (100 = neu) je Ecke, gemittelt ueber L/M/R.
        Die Rohkanaele liefern Bruechteile 0..1 (1 = neu) -> x100.
        Nur fuers eigene Auto verfuegbar."""
        out = {}
        for c in CORNERS:
            vals = [v for v in (self._scalar(c + "wear" + p) for p in ("L", "M", "R"))
                    if v is not None]
            if not vals:
                return None
            out[c] = sum(vals) / len(vals) * 100.0
        return out

    # ── Hauptmethode ─────────────────────────────────────────────────
    def update(self, payload: dict) -> None:
        """Pro Tick aufrufen — mit dem fertigen Payload, weil der Verbrauch aus
        payload['strategy'] gelesen wird."""
        try:
            if not self.ir.is_connected:
                return
        except Exception:
            return

        try:
            wk = self.ir["WeekendInfo"] or {}
            if not bool(wk.get("TeamRacing")):
                self._set_active(None); self._persist()
                return
            sub = wk.get("SubSessionID")
        except Exception:
            return
        if sub in (None, 0):
            self._set_active(None); self._persist()
            return

        # Nur RENNEN mitschreiben. Mit dem Team zu trainieren (Practice/Qualify)
        # soll im Team-Cockpit NICHT auftauchen — der Nutzer will dort nur echte
        # Rennen sehen. Typ der aktuellen SessionNum aus dem SessionInfo-YAML.
        if (self._session_type() or "").strip().lower() != "race":
            self._set_active(None); self._persist()
            return

        try:
            di = self.ir["DriverInfo"] or {}
            drivers = di.get("Drivers") or []
            our_idx = int(di.get("DriverCarIdx", -1))
        except Exception:
            return
        if our_idx < 0:
            return

        me = self._current_driver(drivers, our_idx)
        if not me:
            return
        team_id = me.get("TeamID")
        if team_id in (None, 0):
            return

        tkey, rkey = str(int(team_id)), str(int(sub))

        # Rennwechsel: die laufenden Zaehler gehoeren zum ALTEN Rennen. Ohne Reset
        # startet das neue Rennen mit der Rundenzahl des alten (und die erste
        # Runde ginge verloren) bzw. mit dessen Reifen-Referenz.
        if self._cur_race != (tkey, rkey):
            self._cur_race = (tkey, rkey)
            self._our_lap = None
            self._stint_wear0 = None
            self._last_stint_laps = None

        team = self._data["teams"].setdefault(tkey, {
            "team_id": int(team_id), "name": None, "races": {},
        })
        team["name"] = me.get("TeamName") or team.get("name")
        team["last_seen"] = time.time()

        race = team["races"].get(rkey)
        if race is None:
            race = {
                "sub_session": int(sub),
                "name": (wk.get("SeriesName") or wk.get("Category") or None),
                "track": (wk.get("TrackDisplayName") or wk.get("TrackName") or None),
                "country": wk.get("TrackCountry") or None,   # fuer Flaggen (spaeter)
                "started": time.time(),
                "drivers": {},
            }
            team["races"][rkey] = race
            self._prune(team)
            self._dirty = True
        race["updated"] = time.time()
        self._set_active({"team_id": int(team_id), "sub_session": int(sub)})

        uid = str(me.get("UserID") or me.get("UserName") or "?")
        drv = race["drivers"].setdefault(uid, {
            "name": me.get("UserName") or "?", "laps": 0, "sum_lap": 0.0,
            "best_lap": None, "last5": [], "incidents": None, "stints": None,
            "fuel_per_lap": None, "tire_deg": None,
        })
        drv["name"] = me.get("UserName") or drv["name"]
        race["current_driver"] = uid

        self._track_lap(drv, our_idx)
        self._track_live(drv, me, payload, our_idx)
        self._persist()

    def _track_lap(self, drv, our_idx) -> None:
        """Runde fertig? -> Zeit dem AKTUELLEN Fahrer zuschreiben."""
        lap = self._at("CarIdxLap", our_idx)
        try:
            lap = int(lap)
        except (TypeError, ValueError):
            return
        # Basislinie IMMER mitfuehren, auch bei Runde 0 — sonst fehlt beim ersten
        # Zuwachs der Vorgaenger und die erste Runde jedes Rennens geht verloren.
        prev, self._our_lap = self._our_lap, lap
        # Gezaehlt wird nur ein echter Zuwachs. prev is None = wir sind gerade erst
        # dazugekommen: die laufende Runde koennte ein anderer gefahren haben.
        if prev is None or lap <= prev or lap < 1:
            return

        t = _f(self._at("CarIdxLastLapTime", our_idx))
        if not t or t <= 0:
            return
        drv["laps"] += 1
        drv["sum_lap"] += t
        if drv["best_lap"] is None or t < drv["best_lap"]:
            drv["best_lap"] = round(t, 3)
        drv["last5"] = (drv["last5"] + [round(t, 3)])[-LAST5:]
        self._dirty = True

    def _track_live(self, drv, me, payload, our_idx) -> None:
        """Werte, die jeden Tick anliegen: Incidents, Stint, Verbrauch, Reifen."""
        inc = me.get("CurDriverIncidentCount")
        if inc is None:
            inc = me.get("TeamIncidentCount")
        try:
            drv["incidents"] = int(inc)
        except (TypeError, ValueError):
            pass

        if self.pit_tracker is not None:
            try:
                st = self.pit_tracker.get(our_idx) or {}
                drv["stints"] = st.get("pit_stops")
                stint_laps = st.get("stint_laps")
                # Stint-Wechsel -> Reifen-Referenz neu setzen
                if stint_laps is not None and self._last_stint_laps is not None \
                        and stint_laps < self._last_stint_laps:
                    self._stint_wear0 = None
                self._last_stint_laps = stint_laps
            except Exception:
                pass

        # Verbrauch und Reifen liefert iRacing NUR dem, der gerade faehrt. Schauen
        # wir einem Teamkollegen zu, sind die lokalen Werte nicht seine — dann
        # nichts eintragen, sonst stuende UNSER Verbrauch unter SEINEM Namen.
        try:
            on_track = bool(self.ir["IsOnTrack"])
        except Exception:
            on_track = False
        if not on_track:
            return

        strat = payload.get("strategy")
        if isinstance(strat, dict):
            v = _f(strat.get("avg_fuel_per_lap"))
            if v and v > 0.01:
                drv["fuel_per_lap"] = round(v, 3)

        w = self._wear()
        if not w:
            return
        if self._stint_wear0 is None:
            self._stint_wear0 = dict(w)
        deg = {c: round(self._stint_wear0[c] - w[c], 2) for c in CORNERS
               if c in self._stint_wear0}
        if deg:
            drv["tire_deg"] = deg          # Prozentpunkte Abrieb im laufenden Stint
            self._dirty = True

    def _prune(self, team) -> None:
        races = team.get("races") or {}
        if len(races) <= MAX_RACES_PER_TEAM:
            return
        old = sorted(races.items(), key=lambda kv: kv[1].get("started") or 0)
        for k, _ in old[:len(races) - MAX_RACES_PER_TEAM]:
            races.pop(k, None)

    # ── Aufräumen (aus dem GUI-Thread) ───────────────────────────────
    def delete_team(self, team_id) -> bool:
        """Ein ganzes Team samt Rennen entfernen. True, wenn etwas geloescht wurde."""
        tk = str(team_id)
        with self._lock:
            gone = self._data.get("teams", {}).pop(tk, None) is not None
            if gone and str((self._data.get("active") or {}).get("team_id")) == tk:
                self._data["active"] = None
            if gone:
                self._cur_race = None          # laufende Zaehler nicht auf Geloeschtes beziehen
                self._dirty = True
        if gone:
            self._persist(force=True)
        return gone

    def delete_race(self, team_id, sub) -> bool:
        """Ein einzelnes Rennen eines Teams entfernen."""
        tk, rk = str(team_id), str(sub)
        with self._lock:
            team = self._data.get("teams", {}).get(tk)
            gone = bool(team) and team.get("races", {}).pop(rk, None) is not None
            if gone:
                act = self._data.get("active") or {}
                if str(act.get("team_id")) == tk and str(act.get("sub_session")) == rk:
                    self._data["active"] = None
                if self._cur_race == (tk, rk):
                    self._cur_race = None
                self._dirty = True
        if gone:
            self._persist(force=True)
        return gone

    def snapshot(self) -> dict:
        """JSON-sichere Kopie fuers Web-Cockpit — frischer als die gedrosselte Datei."""
        with self._lock:
            try:
                return json.loads(json.dumps(self._data))
            except Exception:
                return {"version": 1, "teams": {}, "active": None}

    def flush(self) -> None:
        self._persist(force=True)
