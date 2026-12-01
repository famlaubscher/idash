# pit_tracker.py

from __future__ import annotations

"""Verfolgt Boxen-/Stint-Daten für ALLE Autos über die Zeit.

iRacing liefert pro Auto keine fertigen Werte für "Anzahl Boxenstopps",
"Standzeit" oder "Runden im aktuellen Stint". Diese müssen aus den
CarIdx-Arrays über mehrere Ticks abgeleitet werden.

Der Tracker wird vom telemetry_server jeden (langsamen) Tick mit dem
irsdk-Objekt gefüttert (``update``) und liefert über ``get`` einen
Snapshot pro ``car_idx``:

    {
        "pit_stops":  int,    # gezaehlte Boxenbesuche
        "pit_time":   float|None,  # Dauer des letzten Stopps (s auf Pitroad)
        "stint_laps": int,    # Runden seit letzter Boxenausfahrt (bzw. Start)
        "on_pit":     bool,   # aktuell auf Pitroad
    }

Grundlagen:
- Boxen-Einfahrt  = CarIdxOnPitRoad wechselt False→True  → pit_stops += 1,
  Startzeit merken.
- Boxen-Ausfahrt  = True→False → Standzeit = Ausfahrt − Einfahrt,
  Stint-Start-Runde = Runde bei der Ausfahrt.
- stint_laps = aktuelle Runde − Stint-Start-Runde.
- Ein Wechsel zaehlt erst, wenn er HOLD_SEC lang anhaelt. Kurze Ausschlaege
  (Auto streift die Boxeneinfahrt, Aussetzer in den Daten) waeren sonst ein
  Stopp und wuerden den Stint neu starten. Gezaehlt wird dann rueckwirkend ab
  dem Beginn des Wechsels — die Standzeit bleibt also genau.
- Ist ein Auto gerade nicht in der Welt (CarIdxTrackSurface == -1: Fahrer
  ausgestiegen, Fahrerwechsel, Verbindung weg), bleibt sein Zustand eingefroren.
"""

# irsdk_TrkLoc: Auto existiert im Moment nicht auf dem Server
_NOT_IN_WORLD = -1

# So lange muss "auf der Boxengasse" bzw. "wieder draussen" anhalten (SessionTime)
HOLD_SEC = 1.5


class PitTracker:
    def __init__(self) -> None:
        # car_idx -> Zustands-dict
        self._cars: dict[int, dict] = {}

    def reset(self) -> None:
        """Bei Session-Wechsel komplett zurücksetzen."""
        self._cars.clear()

    @staticmethod
    def _arr(ir, key: str) -> list:
        try:
            return ir[key] or []
        except (KeyError, TypeError):
            return []

    @staticmethod
    def _scalar(ir, key: str):
        try:
            return ir[key]
        except (KeyError, TypeError):
            return None

    def update(self, ir) -> None:
        """Einmal pro Tick aufrufen. Liest die CarIdx-Arrays und schreibt
        den Zustand fort. Robust gegen fehlende/kurze Arrays."""
        on_pit_arr = self._arr(ir, "CarIdxOnPitRoad")
        lap_arr = self._arr(ir, "CarIdxLap")
        surface_arr = self._arr(ir, "CarIdxTrackSurface")
        if not on_pit_arr:
            return

        now = self._scalar(ir, "SessionTime")
        try:
            now = float(now)
        except (TypeError, ValueError):
            now = None

        for idx, on_pit in enumerate(on_pit_arr):
            # Nicht in der Welt: iRacing meldet dann OnPitRoad=False und Runde -1,
            # obwohl das Auto die Box nie verlassen hat. Wuerden wir das auswerten,
            # zaehlte jeder Fahrerwechsel als zwei Stopps mit falscher Standzeit.
            # Also Zustand stehen lassen, bis das Auto wieder da ist.
            if idx < len(surface_arr) and surface_arr[idx] == _NOT_IN_WORLD:
                continue

            on_pit = bool(on_pit)

            # aktuelle Runde dieses Autos
            try:
                lap = int(lap_arr[idx]) if idx < len(lap_arr) else 0
            except (TypeError, ValueError):
                lap = 0
            if lap < 0:
                lap = 0

            st = self._cars.get(idx)
            if st is None:
                st = {
                    "on_pit": on_pit,         # bestaetigter Zustand (zaehlt)
                    "shown_on_pit": on_pit,   # was iRacing gerade meldet (Anzeige)
                    "pit_stops": 0,
                    "pit_time": None,
                    "stint_start_lap": lap,   # Stint beginnt beim ersten Sichten
                    "_enter_time": None,
                    "_change_since": None,    # seit wann weicht die Meldung ab
                    "_change_lap": lap,
                }
                self._cars[idx] = st

            st["shown_on_pit"] = on_pit
            st["_cur_lap"] = lap

            if on_pit == st["on_pit"]:
                st["_change_since"] = None    # nichts los bzw. Ausschlag vorbei
                continue

            # Die Meldung weicht vom bestaetigten Zustand ab: Beginn merken …
            since = st["_change_since"]
            if since is None or (now is not None and now < since):
                since = st["_change_since"] = now
                st["_change_lap"] = lap
            # … und abwarten, ob sie anhaelt.
            if now is not None and since is not None and now - since < HOLD_SEC:
                continue

            if on_pit:
                # Einfahrt
                st["pit_stops"] += 1
                st["_enter_time"] = since
            else:
                # Ausfahrt
                if st["_enter_time"] is not None and since is not None:
                    dur = since - st["_enter_time"]
                    if dur >= 0:
                        st["pit_time"] = dur
                st["_enter_time"] = None
                st["stint_start_lap"] = st["_change_lap"]   # neuer Stint ab Ausfahrt-Runde

            st["on_pit"] = on_pit
            st["_change_since"] = None

    def get(self, car_idx: int) -> dict:
        """Snapshot für ein Auto. Liefert Defaults, wenn unbekannt."""
        st = self._cars.get(car_idx)
        if st is None:
            return {"pit_stops": 0, "pit_time": None, "stint_laps": 0, "on_pit": False}

        cur_lap = st.get("_cur_lap", 0)
        stint = cur_lap - st.get("stint_start_lap", 0)
        if stint < 0:
            stint = 0
        return {
            "pit_stops": st.get("pit_stops", 0),
            "pit_time": st.get("pit_time"),
            "stint_laps": stint,
            "on_pit": st.get("shown_on_pit", False),
        }
