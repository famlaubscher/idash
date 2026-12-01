import json
import math
import os
import sys
import time
from collections import deque

from telemetry_common import normalize_tyre_label

# Referenz-Rundenzeit: Median ueber so viele zuletzt gefahrene Runden.
LAPTIME_HISTORY = 5
# Runden ueber Bestzeit x diesem Faktor kommen gar nicht erst in die Historie
# (Boxenstopp, Safety-Car, Dreher). 1.3 laesst normale Streuung inkl. Verkehr
# durch, filtert aber alles, was klar keine Renn-Runde war.
LAPTIME_OUTLIER = 1.3


class StrategyHelper:
    """
    Kapselt die komplette Strategy-Logik fuer das Strategy-Overlay.

    Klares Ablaufmodell pro Frame:
        1. _resolve_context()    – liest alle Basiswerte einmalig aus iRacing
        2. _update_*_state()     – mutiert internen Zustand (Fuel-History, Stint-Counter)
        3. _build_*_section()    – liest nur, baut Teil-Dicts ohne Seiteneffekte
        4. _maybe_persist()      – schreibt Cache bei Bedarf
    """

    def __init__(self, ir):
        self.ir = ir

        # Fuel-Tracking
        self._last_lap: int | None = None
        self._lap_fuel_start: float | None = None
        self._last_lap_fuel: float | None = None
        self._this_lap_fuel: float | None = None
        self._avg_fuel_per_lap: float | None = None
        self._fuel_lap_history: deque = deque(maxlen=5)

        # Rundenzeit-Historie fuer eine STABILE Referenz. Vorher war die
        # Referenz schlicht die LETZTE Runde — und die schwankt stark (Box,
        # Out-Lap, Verkehr, Safety-Car). Da "Laps in Race" als
        # Restzeit/Rundenzeit hochgerechnet wird, sprang die Anzeige damit
        # sichtbar: bei 60 min und 2:00-Runden sind es 30 Runden, eine
        # Boxenstopp-Runde von 2:25 macht daraus rechnerisch 24,8.
        # Der Median ist gegen einzelne Ausreisser praktisch immun.
        self._lap_time_history: deque = deque(maxlen=LAPTIME_HISTORY)
        self._last_seen_lap_time: float | None = None

        # Planungsgrundlage: die erste Renndistanz-Schaetzung dieses Rennens.
        # Daran misst sich, ob das Rennen schneller oder langsamer laeuft als
        # angenommen — genau die Information, die man fuer den Boxenstopp
        # braucht (mehr Runden = mehr Sprit = evtl. ein Stopp mehr).
        self._race_laps_baseline: float | None = None
        # Zählt die laufende Runde als "sauber" für den Verbrauchsschnitt?
        # NUR grüne Renn-Runden ohne Box zählen — die Einführungs-/Parade-Runde
        # (hinter dem Pace-Car, kaum Verbrauch) sonst den Schnitt der ersten
        # 5 Runden komplett verfälscht. Auch In-/Out-Laps (Box) werden so raus-
        # gehalten.
        self._lap_clean: bool = True

        # "Wrong Setup"-Warnung: welches Setup war in der Qualifikation aktiv?
        # Wer das Quali-Setup versehentlich ins Rennen mitnimmt, faehrt mit
        # Sprit fuer ein paar Runden los — das faellt oft erst auf, wenn es zu
        # spaet ist. Ueberlebt den Wechsel Quali -> Rennen bewusst: reset()
        # laeuft nur bei Event-/Server-Wechsel, und P/Q/R teilen sich EINE
        # SubSessionID.
        self._quali_setup: str | None = None

        # Sprit-Reserve in RUNDEN (Fahrer-Einstellung; vom Server aus der
        # Config gesetzt). Geplant wird so, dass du mit dieser Reserve ankommst.
        self.fuel_reserve: float = 1.0

        # Letzte gültige Referenzrundenzeit – Puffer gegen kurze Telemetrie-
        # Aussetzer (sonst kippt die ganze Sprit-Anzeige kurz auf leer/0).
        self._last_good_ref: float | None = None

        # Zuletzt bestimmte (absolute) Ziel-Runde – Hysterese gegen das
        # Sekunden-Flackern von "Laps in Race"/"Fuel at End" an der Rundengrenze.
        self._last_finish_lap: int | None = None

        # Referenz-Rundenzeit-Tracking (für Baseline-Persistenz)
        self._best_lap_time_seen: float | None = None
        self._seed_ref_lap_time: float | None = None

        # Maximales Kraftstoffniveau, das in dieser Session gesehen wurde.
        # Nach vollem Pit-Refuel = das series-spezifische Tankmaximum.
        self._max_fuel_seen: float | None = None

        # Letzter GÜLTIGER Tankstand (>0). iRacing liefert FuelLevel=0, wenn man
        # nicht aktiv im Auto sitzt (Replay/Spectate/Garage); dann halten wir den
        # letzten echten Wert, statt eine irreführende 0.0 anzuzeigen.
        self._last_good_fuel: float | None = None

        # Stint-Tracking
        self._in_pit_road: bool = False
        self._stint_start_lap: int | None = None

        # Persistenz — UPDATE-FEST. Im gepackten Build nach ~/.idash_overlay statt
        # neben das Modul: der Programmordner wird bei einem Update komplett
        # ersetzt, der gelernte Verbrauch waere sonst jedes Mal weg.
        # Im Dev-Betrieb weiterhin neben das Modul.
        if hasattr(sys, "_MEIPASS"):
            _base = os.path.join(os.path.expanduser("~"), ".idash_overlay")
            os.makedirs(_base, exist_ok=True)
        else:
            _base = os.path.dirname(os.path.abspath(__file__))
        self._cache_path = os.path.join(_base, "strategy_cache.json")
        self._cache: dict = {}
        self._cache_loaded: bool = False
        self._seed_loaded: bool = False
        self._last_save_time: float = 0.0

    # ================================================================== #
    #  Persistenz                                                          #
    # ================================================================== #

    def _load_cache(self):
        if self._cache_loaded:
            return
        self._cache_loaded = True
        try:
            if os.path.exists(self._cache_path):
                with open(self._cache_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self._cache = data if isinstance(data, dict) else {}
        except Exception as e:
            print("strategy_cache laden fehlgeschlagen:", e)

    def _save_cache(self):
        try:
            tmp = self._cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, indent=2, sort_keys=True)
            os.replace(tmp, self._cache_path)
        except Exception as e:
            print("strategy_cache schreiben fehlgeschlagen:", e)

    def _race_laps_trend(self, race_total, session_info) -> float | None:
        """Wie weit weicht die aktuelle Renndistanz von der Planungsgrundlage ab?

        Die Grundlage ist die ERSTE Schaetzung dieses Rennens (am Grid, aus der
        Renn-Pace der letzten Besuche). Danach zeigt die Differenz, ob das
        Rennen schneller laeuft als angenommen — die Zahl, an der die
        Boxenstopp-Planung haengt: mehr Runden heisst mehr Sprit und
        moeglicherweise ein Stopp mehr.

        Bei Runden-Rennen gibt es nichts zu schaetzen -> None.
        """
        if race_total is None:
            return None
        if (session_info or {}).get("laps_total") or (session_info or {}).get("laps_remain"):
            return None                      # Distanz von iRacing vorgegeben
        if self._race_laps_baseline is None:
            self._race_laps_baseline = float(race_total)
            return 0.0
        return float(race_total) - self._race_laps_baseline

    def _median_lap_time(self) -> float | None:
        """Median der zuletzt gefahrenen Runden (= aktuelle Renn-Pace).
        Median statt Mittelwert: ein einzelner Ausreisser verschiebt ihn nicht."""
        if not self._lap_time_history:
            return None
        s = sorted(self._lap_time_history)
        n = len(s)
        return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0

    def _cache_key(self, session_info: dict) -> str:
        # Schluessel NUR aus Auto + Strecke (keine Serie): der Verbrauch pro
        # Runde haengt an Auto/Strecke, nicht an der Serie. So traegt
        # Offline-Training zuverlaessig in jedes Rennen auf der Combo ueber.
        track  = session_info.get("track_name")  or "UnknownTrack"
        car    = "UnknownCar"
        try:
            di = self.ir["DriverInfo"]
            my_idx = di.get("DriverCarIdx") if isinstance(di, dict) else getattr(di, "DriverCarIdx", None)
            drivers = di.get("Drivers", []) if isinstance(di, dict) else getattr(di, "Drivers", [])
            if my_idx is not None and isinstance(drivers, list) and 0 <= my_idx < len(drivers):
                d = drivers[my_idx]
                car = (
                    (d.get("CarPath") or d.get("CarScreenNameShort") or d.get("CarScreenName"))
                    if isinstance(d, dict)
                    else (getattr(d, "CarPath", None) or getattr(d, "CarScreenNameShort", None))
                ) or car
        except Exception:
            pass
        return f"{car}|{track}"

    def _maybe_seed_from_cache(self, session_info: dict):
        if self._seed_loaded or self._avg_fuel_per_lap is not None:
            return
        self._load_cache()
        key = self._cache_key(session_info)
        entry = self._cache.get(key)
        # Rueckwaerts-Kompatibilitaet: alte Eintraege hatten "Auto|Strecke|Serie".
        # Passenden alten Eintrag (gleiches Auto|Strecke) finden, neuesten nehmen.
        if not isinstance(entry, dict):
            candidates = [
                v for k, v in self._cache.items()
                if isinstance(v, dict) and (k == key or k.startswith(key + "|"))
            ]
            if candidates:
                entry = max(candidates, key=lambda v: v.get("updated_at", 0))
        if not isinstance(entry, dict):
            return
        try:
            avg = float(entry["avg_fuel_per_lap"])
            if avg > 0.01:
                self._avg_fuel_per_lap = avg
                self._seed_loaded = True
                # History mit dem Cache-Schnitt VORFÜLLEN (volles 5er-Fenster).
                # Sonst überschreibt die erste grüne Runde den gespeicherten
                # Schnitt komplett (sum/len mit nur 1 Wert). So zählt die
                # Historie wie ~5 Runden und neue Runden mischen sich über das
                # rollierende Fenster langsam ein.
                self._fuel_lap_history.clear()
                for _ in range(self._fuel_lap_history.maxlen):
                    self._fuel_lap_history.append(avg)
                # Baseline-Rundenzeit mitseeden, damit die Strategie schon
                # vor der ersten gezeiteten Runde rechnen kann.
                # Renn-Pace bevorzugen (Median echter Renn-Runden), sonst die
                # alte Bestzeit-Baseline — so bleiben bestehende Caches gueltig.
                ref = entry.get("race_lap_time") or entry.get("ref_lap_time")
                if isinstance(ref, (int, float)) and ref > 0.5:
                    self._seed_ref_lap_time = float(ref)
                print(
                    f"Strategy-Seed geladen: avg_fuel_per_lap={avg:.3f} L/lap"
                    + (f", ref_lap_time={self._seed_ref_lap_time:.3f}s"
                       + (" (Renn-Pace)" if entry.get("race_lap_time") else " (Bestzeit)")
                       if self._seed_ref_lap_time else "")
                )
        except Exception:
            pass

    def _maybe_persist(self, session_info: dict):
        if self._avg_fuel_per_lap is None or len(self._fuel_lap_history) < 3:
            return
        now = time.time()
        if now - self._last_save_time < 30.0:
            return
        self._last_save_time = now
        self._load_cache()
        entry = {
            "avg_fuel_per_lap": float(self._avg_fuel_per_lap),
            "updated_at": now,
        }
        # Baseline-Rundenzeit (beste gesehene Runde, sonst Seed beibehalten)
        ref = self._best_lap_time_seen or self._seed_ref_lap_time
        if ref and ref > 0.5:
            entry["ref_lap_time"] = float(ref)
        # RENN-Pace zusaetzlich merken (Median der zuletzt gefahrenen Runden).
        # Fuer die Renndistanz ist das die richtige Zahl: die Bestzeit ist eine
        # perfekte Runde auf freier Strecke, im Rennen faehrt man mit Verkehr,
        # vollem Tank und abbauenden Reifen 2-3 s langsamer — bei 60 min rund
        # eine Runde Unterschied. Eigener Key, damit alte Caches (die unter
        # ref_lap_time die Bestzeit tragen) weiter gueltig bleiben.
        race_ref = self._median_lap_time()
        if race_ref:
            entry["race_lap_time"] = float(race_ref)
        self._cache[self._cache_key(session_info)] = entry
        self._save_cache()

    # ================================================================== #
    #  Schritt 1 — Kontext: einmalig pro Frame auflösen                   #
    # ================================================================== #

    def _resolve_context(self, ir):
        """
        Liest alle Frame-stabilen Basiswerte einmalig aus iRacing.

        Rückgabe:
            my_idx        – eigener CarIdx (int | None)
            my_class_id   – eigene CarClassID (int | None)
            lap           – aktuelle Runde (int | None)
            fuel_level    – aktueller Tankinhalt in Liter (float | None)
            tank_capacity – Tankkapazität in Liter (float | None)
            ref_lap_time  – Referenz-Rundenzeit in Sekunden (float | None)
        """
        # my_idx + my_class_id
        my_idx = None
        my_class_id = None
        try:
            di = ir["DriverInfo"]
            my_idx = di.get("DriverCarIdx") if isinstance(di, dict) else getattr(di, "DriverCarIdx", None)
            if isinstance(my_idx, int):
                drivers = di.get("Drivers", []) if isinstance(di, dict) else getattr(di, "Drivers", [])
                if isinstance(drivers, list) and 0 <= my_idx < len(drivers):
                    d = drivers[my_idx]
                    raw = d.get("CarClassID") if isinstance(d, dict) else getattr(d, "CarClassID", None)
                    try:
                        my_class_id = int(raw)
                    except Exception:
                        pass
        except Exception:
            pass

        # Aktuelle Runde
        lap = None
        try:
            car_laps = ir["CarIdxLap"]
            if my_idx is not None and isinstance(car_laps, (list, tuple)) and 0 <= my_idx < len(car_laps):
                lap = int(car_laps[my_idx])
        except Exception:
            pass
        if lap is None:
            for name in ("Lap", "LapCurrentLap", "LapCompleted"):
                try:
                    lap = int(ir[name])
                    break
                except Exception:
                    pass

        # Tankinhalt. iRacing liefert FuelLevel als uninitialisierten Müll (>500 L,
        # z.B. 1813.8) ODER als 0, wenn man NICHT aktiv im Auto sitzt (Replay,
        # Spectate, Garage). Strategie:
        #   * plausibler Wert >0..500  -> nutzen UND als letzten guten Wert merken
        #   * ~0 oder Müll, aber wir hatten schon einen guten Wert -> diesen HALTEN
        #     (sonst zeigt das Overlay im Replay/Box eine irreführende 0.0)
        #   * sonst None -> Anzeige "--"
        # Der >0.05-Schwellwert behandelt exakt 0.0 als Dropout; ein real fast
        # leerer Tank steht nie länger exakt auf 0 (Motor stirbt vorher).
        fuel_level = None
        try:
            v = float(ir["FuelLevel"])
            if 0.05 <= v <= 500:
                fuel_level = v
                self._last_good_fuel = v
            elif self._last_good_fuel is not None:
                fuel_level = self._last_good_fuel
        except Exception:
            if self._last_good_fuel is not None:
                fuel_level = self._last_good_fuel

        # Tankkapazität: Priorität FuelMaxLtr (series-/event-spezifisches Limit),
        # dann max gesehener FuelLevel (nach vollem Pit-Refuel = echtes Rennmaximum),
        # zuletzt fuel_level / FuelLevelPct (= physischer Tank, z.B. 110 L beim McLaren).
        tank_capacity = None

        # 1) Direkt aus iRacing-Feld (event-spezifisch, z.B. 108.9 L beim 6h-Rennen)
        for name in ("FuelMaxLtr", "FuelMax", "MaxFuel"):
            try:
                v = float(ir[name])
                if 0 < v <= 500:
                    tank_capacity = v
                    break
            except Exception:
                pass

        # 2) Höchster je gesehener Tankstand (steigt nach vollem Pit-Refuel auf das Limit)
        if fuel_level is not None and fuel_level > 1.0:
            if self._max_fuel_seen is None or fuel_level > self._max_fuel_seen:
                self._max_fuel_seen = fuel_level

        if tank_capacity is None and self._max_fuel_seen and self._max_fuel_seen > 1.0:
            tank_capacity = self._max_fuel_seen

        # 3) Fallback: fuel_level / FuelLevelPct  (= physischer Tank, kann zu groß sein)
        if tank_capacity is None:
            try:
                pct = float(ir["FuelLevelPct"])
                if pct > 1.5:
                    pct /= 100.0
                if pct > 0.01 and fuel_level is not None:
                    tank_capacity = fuel_level / pct
            except Exception:
                pass

        if tank_capacity is not None and not (0 < tank_capacity <= 500):
            tank_capacity = None

        # Referenz-Rundenzeit: MEDIAN der letzten Runden, nicht die letzte.
        # Bei Zeitrennen wird daraus die Renndistanz hochgerechnet — mit der
        # letzten Runde sprang die Anzeige nach jedem Boxenstopp/Verkehr
        # sichtbar (60 min bei 2:00 = 30 Runden; eine 2:25-Runde macht daraus
        # rechnerisch 24,8). Der Median ist gegen einzelne Ausreisser immun.
        last = best = None
        for name, slot in (("LapLastLapTime", "last"), ("LapBestLapTime", "best")):
            try:
                v = float(ir[name])
                if v > 0.5:
                    if slot == "last":
                        last = v
                    else:
                        best = v
            except Exception:
                pass

        # Neue abgeschlossene Runde? -> in die Historie, klare Ausreisser raus
        if last and last != self._last_seen_lap_time:
            self._last_seen_lap_time = last
            if not best or last <= best * LAPTIME_OUTLIER:
                self._lap_time_history.append(last)

        ref_lap_time = self._median_lap_time() or last or best

        # Beste gesehene Runde tracken (Baseline für die nächste Session)
        if ref_lap_time and ref_lap_time > 0.5:
            if self._best_lap_time_seen is None or ref_lap_time < self._best_lap_time_seen:
                self._best_lap_time_seen = ref_lap_time

        # Fallback: gibt es noch keine Live-Rundenzeit, nimm die Baseline aus
        # dem Cache, damit die Strategie schon ab dem Start rechnen kann.
        if ref_lap_time is None and self._seed_ref_lap_time:
            ref_lap_time = self._seed_ref_lap_time

        return my_idx, my_class_id, lap, fuel_level, tank_capacity, ref_lap_time

    # ================================================================== #
    #  Schritt 2 — State-Updates (Mutation, kein Return-Wert)             #
    # ================================================================== #

    def _update_fuel_state(self, lap, fuel_level, racing=True):
        """Aktualisiert Fuel-Tracking bei Rundenwechsel.

        ``racing`` = True nur unter grüner Flagge auf der Strecke (nicht Parade/
        Warmup/Box). Eine Runde fließt nur in den Schnitt, wenn sie DURCHGEHEND
        sauber war — die Einführungsrunde und Box-In/Out-Laps verfälschen sonst
        den Verbrauch (v.a. die ersten 5 Runden im rollierenden Fenster)."""
        if lap is None or fuel_level is None:
            return
        if self._last_lap is None:
            self._last_lap = lap
            self._lap_fuel_start = fuel_level
            self._lap_clean = racing
            return
        if lap == self._last_lap:
            if not racing:
                self._lap_clean = False   # eine Nicht-Renn-Phase macht die Runde unsauber
            return
        # Neue Runde abgeschlossen — nur saubere grüne Runden zählen
        if self._lap_fuel_start is not None and self._lap_clean:
            used = self._lap_fuel_start - fuel_level
            if 0.01 < used < 20.0:
                self._last_lap_fuel = self._this_lap_fuel
                self._this_lap_fuel = used
                self._fuel_lap_history.append(used)
                self._avg_fuel_per_lap = sum(self._fuel_lap_history) / len(self._fuel_lap_history)
        self._lap_fuel_start = fuel_level
        self._last_lap = lap
        self._lap_clean = racing          # neue Runde: sauber, wenn jetzt grün

    def _update_stint_state(self, ir, lap):
        """Aktualisiert Stint-Zähler anhand des OnPitRoad-Flags."""
        on_pit = False
        try:
            on_pit = bool(ir["OnPitRoad"])
        except Exception:
            pass

        if on_pit and not self._in_pit_road:
            self._stint_start_lap = None   # Pit-Einfahrt: Stint zurücksetzen
            self._in_pit_road = True
        elif not on_pit and self._in_pit_road:
            self._stint_start_lap = lap    # Pit-Ausfahrt: neuen Stint beginnen
            self._in_pit_road = False

    # ================================================================== #
    #  Schritt 3 — Sektions-Builder (lesen nur, keine Seiteneffekte)     #
    # ================================================================== #

    def _estimate_laps_to_finish(self, ir, session_info, my_idx, my_lap, ref_lap_time):
        """Schätzt, wie viele Runden ICH bis zur Zielflagge noch fahre (Zeitrennen).

        Multiclass-Regel: Die Flagge fällt für ALLE, sobald der GESAMT-Leader
        (= Leader der schnellsten Klasse, Overall P1) nach Uhr-0 die S/F-Linie
        überfährt. Danach nimmt jedes Auto die Flagge bei SEINER nächsten
        Überfahrt. Daraus:

            t_flag  = Zeit, bis der Gesamt-Leader die Flagge nimmt
                      (aus dessen Position + stabiler Rundenzeit)
            my_laps = ceil(meine_Position + t_flag / meine_Rundenzeit)

        Eigene Größen (Position + Best-Lap) sind stabil und direkt — kein
        anfälliger Leader-Last-Lap und KEIN Runden-Rückstand-Abzug (ein über-
        rundetes Auto gleicher Pace fährt gleich VIELE Restrunden!). Solange
        Restzeit > 0, ist das Ergebnis immer ≥ 1 (nie spontan 0). Robuste
        Fallbacks, falls Leader-/Positionsdaten fehlen.
        """
        # ── Runden-Rennen: iRacing gibt die Distanz vor → NICHT schaetzen ──
        # Steht die Rundenzahl fest, ist jede Hochrechnung aus Rundenzeiten
        # falsch und schwankt nur. Vorher wurde die exakte Zahl im
        # session_builder in Sekunden umgerechnet und hier aus der letzten
        # Rundenzeit zurueckgerechnet — ein Rundtrip mit Verlust.
        laps_total = (session_info or {}).get("laps_total")
        laps_remain = (session_info or {}).get("laps_remain")
        base_lap0 = my_lap if (my_lap is not None and my_lap >= 0) else 0
        if laps_total or laps_remain:
            if laps_total:
                total = float(laps_total)
            else:
                total = base_lap0 + float(laps_remain)
            p = None
            try:
                v = float(ir["CarIdxLapDistPct"][my_idx]) if my_idx is not None else None
                p = (v % 1.0) if (v is not None and v >= -0.5) else None
            except Exception:
                pass
            my_laps = max(int(math.ceil(total - base_lap0)), 1)
            frac = max(total - (base_lap0 + (p if p is not None else 0.0)), 0.0)
            return my_laps, frac, total

        time_left = session_info.get("time_left") if session_info else None
        # Referenzrundenzeit halten: ein kurzer Aussetzer (ref_lap_time transient
        # 0/-1, Session-Wechsel, Telemetrie-Lücke) soll nicht die ganze Anzeige
        # auf leer kippen. Erst wenn es noch nie eine gültige Zeit gab, geben wir
        # auf (echter Kaltstart). Rückgabe: (ganzzahlig, fraktional).
        ref = ref_lap_time
        if not ref or ref <= 0.1:
            ref = self._last_good_ref
        if not ref or ref <= 0.1:
            return None, None, None
        self._last_good_ref = ref
        L_me = float(ref)

        # ── Session-Uhr richtig interpretieren ──────────────────────────
        # 1. VOR dem Start (SessionState < 4 = Racing) zaehlt SessionTimeRemain
        #    nur das Gridding herunter — fuer die Renndistanz zaehlt die
        #    GESAMTDAUER. Sonst steht am Grid keine geschaetzte Rundenzahl,
        #    sondern die Rundenzahl des Gridding-Countdowns.
        try:
            state = int(ir["SessionState"])
        except Exception:
            state = None
        total_time = (session_info or {}).get("session_time_total")
        if state is not None and state < 4 and total_time:
            time_left = float(total_time)

        # 2. Uhr ABGELAUFEN (<= 0): die Renndistanz steht fest, die letzte Runde
        #    laeuft aber noch — das letzte Ziel halten statt "--" anzuzeigen.
        #    Deckt auch einen transienten time_left-Aussetzer mit ab.
        if not time_left or time_left <= 0:
            tgt = self._last_finish_lap
            base_lap = my_lap if (my_lap is not None and my_lap >= 0) else 0
            if tgt is None:
                return None, None, None      # nie eine Schaetzung gehabt (Kaltstart)
            p = 0.0
            try:
                v = float(ir["CarIdxLapDistPct"][my_idx])
                if v >= -0.5:
                    p = v % 1.0
            except Exception:
                pass
            my_laps = max(tgt - base_lap, 0)          # 0 nach der Zielflagge
            frac = max(tgt - (base_lap + p), 0.0)
            return my_laps, frac, float(tgt)

        T = float(time_left)

        def _stable_lap(idx, fallback):
            # Best-Lap bevorzugen (kein Box-/Out-Lap-Ausreißer), dann Last, dann Fallback
            for ch in ("CarIdxBestLapTime", "CarIdxLastLapTime"):
                try:
                    v = float(ir[ch][idx])
                    if v and v > 0.5:
                        return v
                except Exception:
                    pass
            return fallback

        def _pct(idx):
            # CarIdxLapDistPct läuft in der non-timed Zone kurz vor S/F über 1.0
            # und wrappt erst an der Linie auf 0; -1 heißt "nicht in der Welt"
            # (Box-Exit, Pace-Car, Disconnect). Statt den Wert an JEDER Runden-
            # überfahrt zu verwerfen (→ Flackern), nur das Sentinel filtern und
            # den Rest sauber auf [0,1) modulo-wrappen.
            try:
                v = float(ir["CarIdxLapDistPct"][idx])
            except Exception:
                return None
            if v < -0.5:
                return None
            return v % 1.0

        # Gesamt-Leader (Overall P1 = schnellste Klasse) finden
        ov = None
        try:
            for i, p in enumerate(ir["CarIdxPosition"]):
                if p == 1:
                    ov = i
                    break
        except Exception:
            pass

        p_me = _pct(my_idx) if my_idx is not None else None

        # t_flag: wann nimmt der Gesamt-Leader die Flagge (setzt die Renndistanz)
        t_flag = T   # Fallback: grob bei Uhr-0
        if ov is not None:
            p_ov = _pct(ov)
            L_ov = _stable_lap(ov, L_me)
            if p_ov is not None and L_ov > 0.1:
                n_ov = math.ceil(p_ov + T / L_ov)        # Leader-Überfahrten bis Flagge
                t_flag = max((n_ov - p_ov) * L_ov, T)    # nie vor Uhr-0

        # Ziel-Runde (ABSOLUT) statt jedes Frame neu hochzurunden:
        #   finish_cont = meine_Rundenzahl + p_me + t_flag/L_me  → STETIG, auch
        #     über S/F (my_lap +1 und p_me-Wrap 1→0 heben sich exakt auf).
        #   finish_lap  = ceil(finish_cont) MIT HYSTERESE: an der Ganzzahlgrenze
        #     wird der Wert nur gewechselt, wenn finish_cont die Schwelle um eine
        #     Deadband übertritt. Sonst kippt er in der Schlussphase jede Sekunde
        #     durch Mini-Rauschen hin und her (= das eigentliche "ständige
        #     Wechseln" + der Leader-Wrap-Sprung).
        # Daraus: my_laps = finish_lap - meine_Rundenzahl (zählt sauber pro
        # Runde runter), frac = finish_lap - (meine_Rundenzahl + p_me) → glatt.
        base_lap = my_lap if (my_lap is not None and my_lap >= 0) else 0
        if p_me is not None:
            finish_cont = base_lap + p_me + t_flag / L_me
            base_prog = base_lap + p_me
        else:
            finish_cont = base_lap + t_flag / L_me + 0.5   # ohne Eigenposition: Rundenmitte
            base_prog = base_lap + 0.5

        HYST = 0.15
        cand = max(math.ceil(finish_cont - 1e-9), base_lap + 1)
        prev = self._last_finish_lap
        if prev is not None and prev >= base_lap + 1 and abs(cand - prev) == 1:
            if cand == prev - 1 and finish_cont > (prev - 1) - HYST:
                cand = prev          # will runter, aber noch innerhalb Deadband → halten
            elif cand == prev + 1 and finish_cont < prev + HYST:
                cand = prev          # will hoch, aber knapp → halten
        self._last_finish_lap = cand

        my_laps = max(cand - base_lap, 1)
        frac = max(cand - base_prog, 0.0)
        # race_total = ABSOLUTE, STETIGE Ziel-Rundenzahl (= Gesamt-Renndistanz fuer
        # mich, roh/ungerundet). Das ist der Wert fuer "LAPS IN RACE": am Grid
        # z.B. 11.66, nach 5 Runden 12.02 -> das Rennen hat eine Runde gewonnen
        # (schneller als angenommen). NICHT gerundet, NICHT die Hysterese-Ganzzahl.
        race_total = finish_cont
        return float(my_laps), float(frac), float(race_total)

    def _build_fuel_section(self, ir, session_info, my_idx, lap, fuel_level, tank_capacity, ref_lap_time):
        """Alle Fuel- und Stint-Plan-Felder."""
        # Bevorzuge geglätteten Durchschnitt, dann letzte bekannte Werte
        fuel_per_lap = next(
            (v for v in (self._avg_fuel_per_lap, self._this_lap_fuel, self._last_lap_fuel)
             if v is not None and v > 0.01),
            None,
        )

        # Live-Tankreichweite – darf laufend runterzählen (Anzeige "Laps on fuel").
        laps_by_fuel = None
        if fuel_level is not None and fuel_per_lap:
            laps_by_fuel = min(max(fuel_level / fuel_per_lap, 0.0), 999.0)

        # Stint-Restzeit: wie lange reicht der Sprit im Tank noch (Sekunden)
        stint_time_left = None
        if laps_by_fuel is not None and ref_lap_time and ref_lap_time > 0.1:
            stint_time_left = laps_by_fuel * ref_lap_time

        # Runden bis Rennende – leader-basiert (Zeitrennen-Regel)
        laps_to_finish, laps_to_finish_frac, race_laps_total = self._estimate_laps_to_finish(
            ir, session_info, my_idx, lap, ref_lap_time
        )

        # ── Strategische Werte: stabil halten ──────────────────────────
        # Defizit/Stopps/Refuel basieren auf dem Tankstand zu RUNDENBEGINN
        # (self._lap_fuel_start), NICHT auf dem live runterzählenden Wert.
        # Sonst wächst der Refuel-Wert kontinuierlich während man fährt, weil
        # laps_to_finish (ganzzahlig) konstant bleibt, der Tank aber sinkt.
        # So steht der Wert innerhalb einer Runde fix und springt nur beim
        # Rundenwechsel auf den neuen Schnitt.
        fuel_basis = self._lap_fuel_start if self._lap_fuel_start is not None else fuel_level
        laps_by_fuel_strat = (fuel_basis / fuel_per_lap) if (fuel_basis is not None and fuel_per_lap) else None

        # Sprit-Reserve (Fahrer-Einstellung, in Runden → Liter): es wird so
        # geplant, dass du mit dieser Reserve im Tank ankommst.
        reserve_laps = max(0.0, float(getattr(self, "fuel_reserve", 1.0) or 0.0))
        reserve_fuel = reserve_laps * fuel_per_lap if fuel_per_lap else 0.0

        # Fuel-Defizit und Stopp-Kalkulation (inkl. Reserve)
        fuel_deficit = None
        refuel_to_end = 0.0
        refuel_next_stop = 0.0
        pit_stops_left = 0
        if laps_to_finish and fuel_per_lap and fuel_basis is not None and tank_capacity:
            fuel_deficit = laps_to_finish * fuel_per_lap + reserve_fuel - fuel_basis
            if fuel_deficit > 0:
                refuel_to_end = fuel_deficit
                pit_stops_left = math.ceil(fuel_deficit / tank_capacity)
                # "Refuel this stop": Beim nächsten Stopp kommst du ~leer rein
                # (du boxt, wenn der Tank leer ist). Daher zählt NICHT der jetzt
                # freie Tankplatz, sondern wie viel du ab Boxenausfahrt bis ins
                # Ziel brauchst – begrenzt aufs Tankvolumen.
                #   - letzter Stopp  → genau bis ins Ziel auftanken
                #   - weitere Stopps → voll tanken (fuel_after_pit > tank)
                laps_after_pit = max(laps_to_finish - (laps_by_fuel_strat or 0.0), 0.0)
                fuel_after_pit = laps_after_pit * fuel_per_lap
                refuel_next_stop = min(fuel_after_pit, tank_capacity)

        # iRacing Add-Fuel-Einstellung (Blackbox "Add"): PitSvFuel ist die
        # aktuell gewählte Tankmenge (Liter). Fallback auf alte Namen, sonst 0.
        user_add = None
        for name in ("PitSvFuel", "FuelAddLtr", "FuelAdd"):
            try:
                v = float(ir[name])
                if v >= 0:
                    user_add = v
                    break
            except Exception:
                pass

        # Fuel @ End: LIVE-Tankstand + geplantes Nachtanken (Add aus der iRacing-
        # Blackbox) − Verbrauch bis ins Ziel über die FRAKTIONALE Reststrecke.
        # Live-Fuel und frac sinken synchron, während du fährst → der Wert
        # GLEITET glatt, statt bei jedem Rundenwechsel um einen vollen Runden-
        # verbrauch zu springen, und ist über die S/F-Linie hinweg stetig.
        fuel_at_end = None
        if fuel_level is not None and laps_to_finish_frac is not None and fuel_per_lap:
            fuel_at_end = fuel_level + (user_add or 0.0) - laps_to_finish_frac * fuel_per_lap

        return {
            "fuel_level":          fuel_level,
            "fuel_tank_capacity":  tank_capacity,
            "avg_fuel_per_lap":    fuel_per_lap,
            "fuel_reserve":        reserve_laps,    # Runden (Fahrer-Einstellung)
            "fuel_reserve_l":      reserve_fuel,    # entspr. Liter
            "laps_remaining":      laps_by_fuel,
            "stint_time_left":     stint_time_left,
            "stint_laps_remaining": laps_by_fuel,
            "stint_laps_done":     (tank_capacity - fuel_level) / fuel_per_lap
                                   if (tank_capacity and fuel_per_lap and fuel_level is not None
                                       and tank_capacity - fuel_level > 0)
                                   else None,
            "pit_stops_left":      pit_stops_left if fuel_deficit is not None else None,
            "refuel_to_end":       refuel_to_end  if fuel_deficit is not None else None,
            "refuel_next_stop":    refuel_next_stop if fuel_deficit is not None else None,
            "fuel_add_setting":    user_add,
            "fuel_at_end":         fuel_at_end,
            "last_lap_fuel":       self._last_lap_fuel,
            "this_lap_fuel":       self._this_lap_fuel,
            "fuel_history":        list(self._fuel_lap_history),
            "laps_to_finish":      laps_to_finish,
            "race_laps_total":     race_laps_total,   # absolute Gesamt-Renndistanz (fraktional)
            # Tendenz gegen die Planungsgrundlage: >0 = das Rennen laeuft
            # SCHNELLER als angenommen (mehr Runden -> mehr Sprit), <0 =
            # langsamer. Bei Runden-Rennen None (Distanz steht fest).
            "race_laps_trend":     self._race_laps_trend(race_laps_total, session_info),
            "lap_number":          lap,
            "pit_in_on_lap":       (lap + math.floor(laps_by_fuel_strat))
                                   if (lap is not None and laps_by_fuel_strat is not None)
                                   else None,
        }

    def _build_laptime_section(self, ir):
        """Rundenzeiten und Delta."""
        out = {
            "last_lap_time":    None,
            "best_lap_time":    None,
            "current_lap_time": None,
            "delta_to_best":    None,
        }
        for ir_name, key in (
            ("LapLastLapTime",    "last_lap_time"),
            ("LapBestLapTime",    "best_lap_time"),
            ("LapCurrentLapTime", "current_lap_time"),
        ):
            try:
                v = float(ir[ir_name])
                if v > 0.0:
                    out[key] = v
            except Exception:
                pass
        try:
            v = float(ir["LapDeltaToBestLap"])
            if abs(v) < 100:
                out["delta_to_best"] = v
        except Exception:
            pass
        return out

    def _build_race_section(self, ir, lap):
        """Position, Reifen, Incidents, Stint-Runden."""
        out = {
            "class_position":  None,
            "overall_position": None,
            "team_incidents":  None,
            "tire_compound":   None,
            "stint_laps":      None,
        }
        try:
            v = int(ir["PlayerCarClassPosition"])
            if v > 0: out["class_position"] = v
        except Exception:
            pass
        try:
            v = int(ir["PlayerCarPosition"])
            if v > 0: out["overall_position"] = v
        except Exception:
            pass
        for name in ("PlayerCarTeamIncidentCount", "PlayerCarDriverIncidentCount", "PlayerCarMyIncidentCount"):
            try:
                v = int(ir[name])
                if v >= 0:
                    out["team_incidents"] = v
                    break
            except Exception:
                pass
        try:
            out["tire_compound"] = normalize_tyre_label(ir["PlayerTireCompound"])
        except Exception:
            pass
        if lap is not None and self._stint_start_lap is not None:
            out["stint_laps"] = lap - self._stint_start_lap
        return out

    def _build_conditions_section(self, ir):
        """Luft- und Streckentemperatur."""
        out = {"air_temp": None, "track_temp": None}
        for name in ("AirTemp", "AirTempCrew", "Temp"):
            try:
                v = float(ir[name])
                if -50 < v < 80:
                    out["air_temp"] = v
                    break
            except Exception:
                pass
        for name in ("TrackTempCrew", "TrackTemp", "TrackSurfaceTemp"):
            try:
                v = float(ir[name])
                if 0 < v < 100:
                    out["track_temp"] = v
                    break
            except Exception:
                pass
        return out

    def _build_class_gaps(self, ir, my_idx, my_class_id, ref_lap_time):
        """
        Gap zu P-1 (direkt vor uns) und P+1 (direkt hinter uns) in der Klasse.

        Formel:  gap = |Δlap * ref_lap_time + (other_est - my_est)|
        CarIdxEstTime = verstrichene Zeit auf der aktuellen Runde.
        Lap-Differenz kompensiert korrekt, wenn Autos auf verschiedenen Runden sind.
        """
        out = {"gap_class_ahead": None, "gap_class_behind": None}
        if ref_lap_time is None:
            return out

        # Telemetrie-Arrays laden
        try:
            est_arr  = ir["CarIdxEstTime"]
            lap_arr  = ir["CarIdxLap"]
            cpos_arr = ir["CarIdxClassPosition"]
        except KeyError:
            return out

        def _safe(arr, idx, cast, ok=None):
            try:
                v = cast(arr[idx])
                return v if (ok is None or ok(v)) else None
            except Exception:
                return None

        my_est  = _safe(est_arr,  my_idx, float, lambda v: abs(v) < 1e6)
        my_lap  = _safe(lap_arr,  my_idx, int,   lambda v: v >= 0)
        my_cpos = _safe(cpos_arr, my_idx, int,   lambda v: v > 0)

        if None in (my_est, my_lap, my_cpos):
            return out

        # Direkt benachbarte Autos in der Klasse finden
        try:
            di = ir["DriverInfo"]
            drivers = di.get("Drivers", []) if isinstance(di, dict) else getattr(di, "Drivers", [])
        except Exception:
            return out

        # Alle Autos derselben Klasse einsammeln
        class_cars = []
        for d in (drivers if isinstance(drivers, list) else []):
            if not isinstance(d, dict) or d.get("CarIsPaceCar"):
                continue
            idx = d.get("CarIdx")
            if idx is None:
                continue
            try:
                if int(d.get("CarClassID") or 0) != my_class_id:
                    continue
            except Exception:
                continue
            cpos = _safe(cpos_arr, idx, int, lambda v: v > 0)
            class_cars.append((idx, cpos))

        # Wenn CarIdxClassPosition für alle 0 ist → selbst aus Runden+Distanz berechnen
        if all(cpos == 0 for _, cpos in class_cars):
            try:
                lap_arr2  = ir["CarIdxLap"]
                pct_arr   = ir["CarIdxLapDistPct"]
                def _sort_key(entry):
                    idx2, _ = entry
                    l = int(lap_arr2[idx2]) if idx2 < len(lap_arr2) else 0
                    p = float(pct_arr[idx2]) if idx2 < len(pct_arr) else 0.0
                    return (l, p)
                class_cars.sort(key=_sort_key, reverse=True)
                for rank, (idx2, _) in enumerate(class_cars, start=1):
                    class_cars[class_cars.index((idx2, _))] = (idx2, rank)
                # my_cpos neu setzen
                for idx2, rank in class_cars:
                    if idx2 == my_idx:
                        my_cpos = rank
                        break
            except Exception:
                pass

        ahead_idx = behind_idx = None
        for idx, cpos in class_cars:
            if idx == my_idx:
                continue
            if cpos == my_cpos - 1:
                ahead_idx = idx
            elif cpos == my_cpos + 1:
                behind_idx = idx
            if ahead_idx is not None and behind_idx is not None:
                break

        def _gap_sec(other_idx):
            o_est = _safe(est_arr, other_idx, float, lambda v: abs(v) < 1e6)
            o_lap = _safe(lap_arr, other_idx, int,   lambda v: v >= 0)
            if o_est is None or o_lap is None:
                return None
            return abs((o_lap - my_lap) * ref_lap_time + (o_est - my_est))

        if ahead_idx  is not None: out["gap_class_ahead"]  = _gap_sec(ahead_idx)
        if behind_idx is not None: out["gap_class_behind"] = _gap_sec(behind_idx)
        return out

    # ================================================================== #
    #  Öffentliche API                                                     #
    # ================================================================== #

    def reset(self):
        """Setzt alle transienten Session-Daten zurück (neues Rennen / neue Session).
        Cache-Daten (Baseline) bleiben erhalten."""
        self._last_lap = None
        self._lap_fuel_start = None
        self._last_lap_fuel = None
        self._this_lap_fuel = None
        self._avg_fuel_per_lap = None
        self._last_good_ref = None
        self._last_finish_lap = None
        self._lap_clean = True
        self._fuel_lap_history.clear()
        self._lap_time_history.clear()
        self._last_seen_lap_time = None
        self._race_laps_baseline = None
        self._best_lap_time_seen = None
        self._seed_ref_lap_time = None
        self._max_fuel_seen = None
        self._last_good_fuel = None
        self._in_pit_road = False
        self._stint_start_lap = None
        self._seed_loaded = False  # Cache-Seeding für neue Session neu auslösen
        self._quali_setup = None   # neues Event -> altes Quali-Setup vergessen

    # ================================================================== #

    def build_strategy_payload(self, session_info=None):
        """
        Baut das komplette Strategy-Payload fuer das Overlay.

        Ablauf: Kontext → State-Update → Sektionen → Persistenz
        """
        session_info = session_info or {}

        if not self.ir.is_connected:
            return self._empty_payload()

        ir = self.ir
        self._maybe_seed_from_cache(session_info)

        # 1. Kontext einmalig auflösen
        my_idx, my_class_id, lap, fuel_level, tank_capacity, ref_lap_time = (
            self._resolve_context(ir)
        )

        # 2. Zustand aktualisieren (Fuel-History, Stint-Counter)
        # Renn-Phase: nur unter grüner Flagge (SessionState==Racing) UND nicht
        # auf der Boxengasse zählt der Verbrauch. So fällt die Einführungsrunde
        # (Parade, SessionState 3) und jeder Box-In/Out-Lap aus dem Schnitt.
        racing = True
        try:
            racing = int(ir["SessionState"]) == 4   # irsdk_StateRacing
        except Exception:
            pass    # Feld fehlt (z.B. reines Practice) → nicht blockieren
        try:
            if bool(ir["OnPitRoad"]):
                racing = False
        except Exception:
            pass
        self._update_fuel_state(lap, fuel_level, racing)
        self._update_stint_state(ir, lap)

        # 3. Sektionen aufbauen und zusammenführen
        payload = {}
        payload.update(self._build_fuel_section(ir, session_info, my_idx, lap, fuel_level, tank_capacity, ref_lap_time))
        payload.update(self._build_laptime_section(ir))
        payload.update(self._build_race_section(ir, lap))
        payload.update(self._build_conditions_section(ir))
        payload.update(
            self._build_class_gaps(ir, my_idx, my_class_id, ref_lap_time)
            if my_idx is not None and my_class_id is not None
            else {"gap_class_ahead": None, "gap_class_behind": None}
        )

        # Pit-Status des Spielers (fuer PIT-Badge im Fuel-Overlay)
        try:
            payload["on_pit"] = bool(ir["OnPitRoad"])
        except Exception:
            payload["on_pit"] = False

        # Restzeit im Rennen (Sekunden) fuer die HH:MM:SS-Anzeige
        payload["time_remaining"] = session_info.get("time_left")

        # "Wrong Setup"-Warnung (Quali-Setup versehentlich im Rennen)
        payload["setup_warn"] = self._check_setup_warning(ir, session_info, payload, lap)

        # 4. Persistenz (max. alle 30 s)
        self._maybe_persist(session_info)

        return payload

    # ------------------------------------------------------------------ #

    # "Wrong Setup": Sprit fuer 3 Runden reicht fuer eine Quali, nicht fuer ein
    # Rennen. Ein Renn-Setup hat immer mehr — ausser am Stint-Ende, deshalb
    # greift der Sprit-Check nur in den ersten Runden.
    _WARN_MAX_LAPS_FUEL = 5.0    # weniger Sprit als das -> verdaechtig
    _WARN_MIN_RACE_LAPS = 10.0   # ... aber nur, wenn das Rennen laenger ist
    _WARN_EARLY_LAP = 2          # ... und wir noch am Anfang stehen

    @staticmethod
    def _setup_name(ir) -> str | None:
        """Basisname des geladenen Setups (ohne Pfad/.sto) — wie lap_setup_log."""
        try:
            raw = ir["DriverInfo"]["DriverSetupName"] or ""
        except Exception:
            return None
        raw = str(raw).replace("\\", "/").split("/")[-1].strip()
        if raw.lower().endswith(".sto"):
            raw = raw[:-4]
        return raw or None

    def _check_setup_warning(self, ir, session_info, payload, lap):
        """Warnt im Rennen, wenn offensichtlich noch das Quali-Setup geladen ist.

        Zwei unabhaengige Signale — eins reicht:
          1. NAME: das Setup heisst genauso wie das, mit dem die Quali gefahren
             wurde. Trifft den typischen Fall exakt, setzt aber voraus, dass
             iDash bei der Quali lief (Quali und Rennen teilen sich die
             SubSessionID, reset() laeuft also nicht dazwischen).
          2. SPRIT: der Tank reicht fuer weniger als ein paar Runden, obwohl das
             Rennen deutlich laenger ist. Objektiver Schaden, funktioniert auch
             ohne Quali-Beobachtung — begrenzt auf die ersten Runden, weil "wenig
             Sprit" am Stint-Ende voellig normal ist.

        Liefert None (keine Warnung) oder {"reason", "setup", "laps"}.
        """
        name = self._setup_name(ir)
        stype = str(session_info.get("type") or "")
        low = stype.lower()

        # Quali-Setup mitschreiben (auch "Open Qualify"/"Lone Qualify")
        if "qual" in low and name:
            self._quali_setup = name

        if "race" not in low:
            return None

        laps_fuel = payload.get("laps_remaining")
        race_laps = payload.get("race_laps_total")

        same_as_quali = bool(name and self._quali_setup and name == self._quali_setup)
        low_fuel = bool(
            laps_fuel is not None and laps_fuel < self._WARN_MAX_LAPS_FUEL
            and race_laps and race_laps > self._WARN_MIN_RACE_LAPS
            and (lap is None or lap <= self._WARN_EARLY_LAP)
        )
        if not (same_as_quali or low_fuel):
            return None
        return {
            "reason": "quali" if same_as_quali else "fuel",
            "setup": name,
            "laps": round(laps_fuel, 1) if laps_fuel is not None else None,
        }

    @staticmethod
    def _empty_payload() -> dict:
        """Leeres Payload wenn iRacing nicht verbunden ist."""
        keys = (
            "fuel_level", "fuel_tank_capacity", "laps_remaining", "stint_laps_done",
            "stint_laps_remaining", "pit_stops_left", "refuel_to_end", "refuel_next_stop",
            "fuel_add_setting", "fuel_at_end", "last_lap_fuel", "this_lap_fuel",
            "laps_to_finish", "lap_number", "pit_in_on_lap",
            "last_lap_time", "best_lap_time", "current_lap_time", "delta_to_best",
            "class_position", "overall_position", "team_incidents", "tire_compound", "stint_laps",
            "air_temp", "track_temp",
            "gap_class_ahead", "gap_class_behind",
        )
        return dict.fromkeys(keys, None)
