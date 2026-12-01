import json
import os
import sys
import time

from telemetry_common import get_driver_list, normalize_tyre_label

# Streckenprofil-Cache: pro Strecke die schnellste saubere Runde als Kurvenform
# persistieren, damit der praezise Profil-Gap ab Sekunde 1 verfuegbar ist —
# gerade Rennstart/erste Runde (die intensivsten Positionskaempfe) liefen sonst
# auf der linearen Naeherung. Gleiches Pfad-Muster wie strategy_cache.json:
# im Bundle nach ~/.idash_overlay (ein Update ersetzt den Programmordner),
# im Dev-Betrieb neben das Modul.
if hasattr(sys, "_MEIPASS"):
    _base = os.path.join(os.path.expanduser("~"), ".idash_overlay")
    os.makedirs(_base, exist_ok=True)
else:
    _base = os.path.dirname(os.path.abspath(__file__))
PROFILE_CACHE_PATH = os.path.join(_base, "relative_profile_cache.json")


class RelativeBuilder:
    """
    Baut die Relative-Liste um das eigene Auto herum.

    Gap-Vorzeichen-Konvention (durchgehend):
      positiv  = anderes Auto IST VOR mir
      negativ  = anderes Auto IST HINTER mir

    CarIdxEstTime = verstrichene Zeit auf der aktuellen Runde (elapsed, NICHT remaining).
    Auto weiter vorne hat MEHR elapsed time → höherer Wert.

    Primäre Quelle: CarIdxEstTime
      gap = other_est - my_est
      → other_est > my_est (Auto weiter vorne) → gap > 0 ✓

    Fallback: CarIdxLapDistPct * ref_lap
      dd = other_pct - my_pct,  wrappe auf [-0.5, +0.5]
      gap = dd * ref_lap
      → andere weiter auf der Strecke → gap > 0 ✓
    """

    WINDOW_SIZE = 5
    CENTER_INDEX = 2

    BRAND_KEYWORDS = [
        ("bmw",          "BMW"),
        ("porsche",      "Porsche"),
        ("ferrari",      "Ferrari"),
        ("mercedes",     "Mercedes"),
        ("amg",          "Mercedes"),
        ("audi",         "Audi"),
        ("mclaren",      "McLaren"),
        ("lamborghini",  "Lamborghini"),
        ("ford",         "Ford"),
        ("corvette",     "Chevrolet"),
        ("chevrolet",    "Chevrolet"),
        ("camaro",       "Chevrolet"),
        ("cadillac",     "Cadillac"),
        ("acura",        "Acura"),
        ("aston",        "Aston Martin"),
        ("amr",          "Aston Martin"),
        ("toyota",       "Toyota"),
        ("honda",        "Honda"),
        ("dallara",      "Dallara"),
        ("oreca",        "Oreca"),
        ("nissan",       "Nissan"),
        ("volkswagen",   "Volkswagen"),
        ("vw",           "Volkswagen"),
        ("hyundai",      "Hyundai"),
        ("kia",          "Kia"),
        ("mazda",        "Mazda"),
        ("buick",        "Buick"),
        ("pontiac",      "Pontiac"),
        ("renault",      "Renault"),
        ("lotus",        "Lotus"),
        ("ruf",          "Ruf"),
        ("williams",     "Williams"),
        ("radical",      "Radical"),
    ]

    def __init__(self, ir):
        self.ir = ir
        self.pit_tracker = None   # vom Server gesetzt (PitTracker)
        # Fenstergröße: wie viele Autos vor / hinter dem Spieler (vom Server
        # aus overlay_layout.json["relative_window"] gesetzt; Default 2/2).
        self.window_ahead = 2
        self.window_behind = 2

        # ── Streckenprofil (Position→Zeit) aus meiner schnellsten sauberen Runde.
        # Am 12.07.2026 gegen die Wahrheit gemessen: der Gap über das Profil ist
        # ~6–10× genauer als die reine dd×Rundenzeit-Näherung (Median-Fehler
        # ~0,9 s → ~0,1 s), weil die Zeit über die Strecke NICHT linear ist
        # (Geraden schnell, Kurven langsam). Solange kein Profil vorliegt (Out-Lap,
        # Rennstart), fällt _calc_gap sauber auf die alte Methode zurück.
        self._prof_cum = None       # Liste[201] kumulierte Zeit ab S/F je pct-Bin
        self._prof_lap = None       # Rundenzeit des Profils (s)
        self._lap_samples = []      # (pct, SessionTime) der laufenden Runde
        self._lap_start_t = None    # SessionTime bei S/F-Überfahrt
        self._lap_had_pit = False   # Runde berührte Pitroad → verwerfen
        self._last_pct = None       # für Wrap-Erkennung
        self._prof_from_cache = False  # Profil ist nur ein Cache-Seed (kein Live)
        self._prof_seed_tried = False  # Cache-Datei nur einmal pro Session lesen

    def reset(self):
        """Session-/Server-Wechsel: Streckenprofil + Lap-Puffer verwerfen — die
        neue Strecke hat ein anderes Position→Zeit-Profil. Der Strecken-Cache
        seedet danach neu (fuer die neue Strecke); bis dahin bzw. ohne Cache
        faellt _calc_gap auf dd×Rundenzeit zurueck."""
        self._prof_cum = None
        self._prof_lap = None
        self._lap_samples = []
        self._lap_start_t = None
        self._lap_had_pit = False
        self._last_pct = None
        self._prof_from_cache = False
        self._prof_seed_tried = False

    # ------------------------------------------------------------------
    # Öffentliche API
    # ------------------------------------------------------------------

    def build(self) -> list:
        ir = self.ir
        if not ir.is_connected:
            return []

        drivers, player_idx = get_driver_list(ir)
        if not drivers or player_idx is None or player_idx < 0:
            return []

        # Rohdaten aus iRacing
        est_raw        = self._arr(ir, "CarIdxEstTime")
        lap_pct_raw    = self._arr(ir, "CarIdxLapDistPct")
        lap_raw        = self._arr(ir, "CarIdxLap")
        cls_pos_raw    = self._arr(ir, "CarIdxClassPosition")
        pos_raw        = self._arr(ir, "CarIdxPosition")
        last_lap_raw   = self._arr(ir, "CarIdxLastLapTime")
        best_lap_raw   = self._arr(ir, "CarIdxBestLapTime")
        tire_raw       = self._arr(ir, "CarIdxTireCompound")
        player_tire    = self._scalar(ir, "PlayerTireCompound")

        if not lap_pct_raw:
            return []

        # Fahrer-Index (ohne Pace-Car)
        drivers_by_idx = {}
        for d in drivers:
            idx = d.get("CarIdx") if isinstance(d, dict) else getattr(d, "CarIdx", None)
            if idx is None:
                continue
            pace = (d.get("CarIsPaceCar") or d.get("IsPaceCar")) if isinstance(d, dict) \
                   else (getattr(d, "CarIsPaceCar", False) or getattr(d, "IsPaceCar", False))
            if not pace:
                drivers_by_idx[idx] = d

        # Autos einsammeln
        cars = []
        my_est = my_pct = my_last_lap = my_best_lap = None

        for idx, drv in drivers_by_idx.items():
            pct = self._clamp(lap_pct_raw, idx, lo=-1.0, hi=2.0)
            if pct is None:
                continue

            est      = self._clamp(est_raw, idx, lo=0.0, hi=1e6)
            last_lap = self._clamp(last_lap_raw, idx, lo=0.1, hi=1e4)
            best_lap = self._clamp(best_lap_raw, idx, lo=0.1, hi=1e4)
            try:
                lap = int(lap_raw[idx]) if lap_raw and idx < len(lap_raw) else 0
            except Exception:
                lap = 0

            # Echte iRacing-Position: zuerst Klassen-Position, dann Gesamt
            cls_pos = self._int_pos(cls_pos_raw, idx)
            ovr_pos = self._int_pos(pos_raw, idx)

            tire = None
            try:
                if tire_raw and idx < len(tire_raw):
                    tire = tire_raw[idx]
            except Exception:
                pass
            if tire is None and idx == player_idx and player_tire is not None:
                tire = player_tire

            name       = self._drv(drv, "UserName", "AbbrevName", "Initials") or "Unknown"
            team_name  = self._drv(drv, "TeamName") or ""
            car_class  = self._drv(drv, "CarScreenNameShort", "CarClassShortName", "CarScreenName") or "-"
            car_path   = self._drv(drv, "CarPath") or "-"

            try:
                car_class_id = int(self._drv(drv, "CarClassID") or 0)
            except Exception:
                car_class_id = 0
            irating = self._drv(drv, "IRating")   # Lic/IR-Spalte; None bei 0/fehlend
            license_str = self._drv(drv, "LicString") or ""
            car_class_color = self._class_color(self._drv(drv, "CarClassColor"))
            car_number = self._drv(drv, "CarNumber", "CarNumberRaw") or ""
            country    = self._drv(drv, "ClubShortName", "ClubName") or ""
            inc_raw    = self._drv(drv, "CurDriverIncidentCount", "TeamIncidentCount")
            try:
                inc = int(inc_raw)
            except Exception:
                inc = 0

            brand = self._brand(car_path, car_class)

            if idx == player_idx:
                my_est      = est
                my_pct      = pct
                my_last_lap = last_lap
                my_best_lap = best_lap

            cars.append({
                "car_idx":    idx,
                "race_pos":   0,   # computed below (echte Pos, sonst Track-Reihenfolge)
                "_cls_pos":   cls_pos,
                "_ovr_pos":   ovr_pos,
                "_lap":       lap,
                "name":       name,
                "car_class":  str(car_class),
                "car_class_id":    car_class_id,
                "car_class_color": car_class_color,
                "irating":    irating,
                "license":    str(license_str),
                "car_path":   str(car_path),
                "car_number": str(car_number),
                "country":    str(country),
                "car_brand":  brand,
                "team_name":  team_name,
                "est":        est,
                "pct":        pct,
                "last_lap":   last_lap,
                "best_lap":   best_lap,
                "tyre":       normalize_tyre_label(tire),
                "inc":        inc,
            })

        if not cars:
            return []

        # Klassenposition: innerhalb jeder Klasse nach der OFFIZIELLEN
        # iRacing-Position sortieren (CarIdxPosition) — dieselbe Wertung, die
        # das Standings ueber ResultsPositions.Position nutzt. Dadurch ist die
        # POS-Spalte in beiden Overlays IDENTISCH: in Practice/Qualy die
        # Bestzeit-Reihenfolge, im Race die Renn-Position. Autos ohne gueltige
        # Position (noch keine Zeit/Runde → _ovr_pos=None) landen dahinter und
        # werden dort nach Track-Reihenfolge (lap, pct) gereiht (Fallback).
        from collections import defaultdict
        cls_cars = defaultdict(list)
        for c in cars:
            cls_cars[c["car_class_id"]].append(c)
        for grp in cls_cars.values():
            grp.sort(key=lambda c: (
                c["_ovr_pos"] if c["_ovr_pos"] is not None else 1_000_000,
                -(c["_lap"] or 0),
                -(c.get("pct") or 0.0),
            ))
            for rank, c in enumerate(grp, start=1):
                c["race_pos"] = rank

        # Referenzrundenzeit (meine letzte Runde, sonst Schnitt aller)
        ref_lap = my_last_lap
        if not ref_lap or ref_lap <= 0:
            valid = [c["last_lap"] for c in cars
                     if c.get("last_lap") and c["last_lap"] > 0
                     and c["car_idx"] != player_idx]
            ref_lap = sum(valid) / len(valid) if valid else None
        # Einführungsrunde: noch KEINE gefahrene Runde vorhanden (weder meine
        # noch fremde) → ref_lap bliebe None, der gute Primär-Gap (dd × lap_t)
        # fiele aus und es kippte in den wrap-losen EstTime-Fallback → aufgeblähte
        # Gaps. iRacings geschätzte Rundenzeit als letzter Fallback behebt genau
        # das; nach der ersten gefahrenen Runde greift wieder my_last_lap/Schnitt,
        # der Fallback ist dann nie relevant (null Verhaltensänderung im Rennen).
        if not ref_lap or ref_lap <= 0:
            ref_lap = self._est_lap_time()

        # Profil-Seed aus dem Strecken-Cache: solange keine eigene saubere Runde
        # vorliegt (Rennstart!), die gespeicherte Kurvenform dieser Strecke nehmen.
        # Die Form ist wetter-/spritrobust, weil sie normiert eingeht — die
        # aktuelle Rundenzeit fliesst ja separat ein. Die erste saubere LIVE-Runde
        # ersetzt den Seed immer (siehe _finish_lap).
        if self._prof_cum is None and not self._prof_seed_tried:
            self._seed_profile_from_cache()

        # Streckenprofil aus meiner Fahrt fortschreiben (schnellste saubere Runde)
        try:
            sess_t = self._scalar(ir, "SessionTime")
            onpit_raw = self._arr(ir, "CarIdxOnPitRoad")
            my_on_pit = bool(onpit_raw[player_idx]) if (onpit_raw and player_idx < len(onpit_raw)) else False
            self._update_profile(my_pct, sess_t, my_on_pit)
        except Exception:
            pass

        # Gap berechnen: positiv = anderes Auto VOR mir. my_pace = meine plausible
        # Rundenzeit (letzte Runde, gedeckelt auf Bestzeit x 1.15).
        my_pace = self._pace(my_last_lap, my_best_lap)
        for c in cars:
            c["gap"] = self._calc_gap(c, my_est, my_pct, ref_lap, my_pace,
                                      self._prof_cum, self._prof_lap)

        # Fenstergröße aus den (vom Server gesetzten) Attributen
        n_ahead  = max(0, min(int(self.window_ahead), 20))
        n_behind = max(0, min(int(self.window_behind), 20))
        total    = n_ahead + 1 + n_behind
        center   = n_ahead

        player_car = next((c for c in cars if c["car_idx"] == player_idx), None)
        if player_car is None:
            return self._build_rows(cars[:total], player_idx, 0)

        my_lap = player_car.get("_lap") or 0

        # rel_laps: kontinuierliche Rundendifferenz (their_pos - my_pos) in Runden.
        #   >0  = Auto ist >=1 Runde VOR mir  -> es hat mich ueberrundet (rot)
        #   <0  = ich habe es ueberrundet                               (blau)
        # Ergaenzt das ganzzahlige lap_diff: das Overlay faerbt nur wenn lap_diff
        # != 0 UND |rel_laps| >= 0.5. So wird echtes Ueberrunden sofort erkannt
        # (Auto neben mir, rel ~ 1.0), das Ziellinien-Artefakt (lap_diff = +-1, aber
        # rel ~ 0.0x) unterdrueckt, und Autos auf DERSELBEN Runde (lap_diff = 0) nie
        # gefaerbt. pct == -1 (NotInWorld/Garage) bzw. my_pct None/-1 -> rel_laps 0.
        my_pos = my_lap + my_pct if (my_pct is not None and my_pct >= -0.999) else None
        for c in cars:
            their_pct = c.get("pct")
            if (my_pos is not None and their_pct is not None
                    and their_pct >= -0.999 and c["car_idx"] != player_idx):
                c["rel_laps"] = ((c.get("_lap") or 0) + their_pct) - my_pos
            else:
                c["rel_laps"] = 0.0

        # Autos in "vor mir" / "hinter mir" aufteilen.
        # Split bei 0 (nicht ±0.05), sonst verschwindet ein Auto das direkt
        # neben dir fährt (|gap| < 0.05) aus beiden Listen → fehlt im Fenster.
        ahead  = [c for c in cars if c["car_idx"] != player_idx and c["gap"] is not None and c["gap"] >= 0]
        behind = [c for c in cars if c["car_idx"] != player_idx and c["gap"] is not None and c["gap"] <  0]

        # Nächstes Auto zuerst:
        #   ahead:  kleinstes positives gap  → aufsteigend
        #   behind: kleinstes negatives gap (nächstes) → absteigend (weniger negativ zuerst)
        ahead.sort( key=lambda c: c["gap"])
        behind.sort(key=lambda c: c["gap"], reverse=True)

        slots = [None] * total
        slots[center] = player_car
        for i in range(n_ahead):
            if i < len(ahead):
                slots[center - 1 - i] = ahead[i]
        for i in range(n_behind):
            if i < len(behind):
                slots[center + 1 + i] = behind[i]

        return self._build_rows(slots, player_idx, my_lap)

    # ------------------------------------------------------------------
    # Interne Hilfsmethoden
    # ------------------------------------------------------------------

    @staticmethod
    def _pace(last, best, cap: float = 1.15):
        """Plausible Rundenzeit eines Autos: letzte Runde, gedeckelt auf
        Bestzeit x cap. War die letzte Runde eine Out-Lap, ein Dreher oder
        Verkehr, wuerde der Gap sonst sichtbar springen."""
        last = last if (last and last > 0) else None
        best = best if (best and best > 0) else None
        if last and best:
            return min(last, best * cap)
        return last or best

    @staticmethod
    def _calc_gap(car: dict, my_est, my_pct, ref_lap, my_pace,
                  prof_cum=None, prof_lap=None) -> float | None:
        """
        Gibt den Gap zurück (positiv = Auto VOR mir, negativ = hinter mir).

        Pace-Wahl: "DER HINTERE FAEHRT DIE LUECKE ZU." Wer hinten liegt, muss
        die Distanz ueberbruecken — seine Rundenzeit rechnet die Distanz in Zeit
        um. Auto VOR mir -> meine Pace ("wann bin ich dort, wo er jetzt ist?"),
        Auto HINTER mir -> seine Pace ("wann ist er an meinem Heck?"). Multiclass
        stimmt damit in beide Richtungen: der GTP hinter mir kommt in SEINER
        Zeit, den GT4 vor mir hole ich in MEINER. Innerhalb einer Klasse ist der
        Unterschied ohnehin minimal. Beide Pace-Werte sind ausreisser-gedeckelt
        (siehe _pace).

        Primär (wenn ein Streckenprofil vorliegt): Zeit über die Strecke ist NICHT
        linear (Geraden schnell, Kurven langsam). Statt dd×Pace wird der
        Streckenabschnitt my_pct → my_pct+dd über das Profil integriert und auf
        die gewaehlte Pace skaliert:
                gap = (P(my_pct+dd) − P(my_pct)) / prof_lap × pace
        Gemessen ~6–10× genauer als die lineare Näherung.

        Fallback 1 (kein Profil): dd × Pace (lineare Naeherung).
        Fallback 2 (kein pct):    CarIdxEstTime-Differenz mit Lap-Wrap.
        """
        est = car.get("est")
        pct = car.get("pct")
        car_pace = RelativeBuilder._pace(car.get("last_lap"), car.get("best_lap"))

        if my_pct is not None and pct is not None:
            dd = pct - my_pct
            if dd >  0.5: dd -= 1.0
            elif dd < -0.5: dd += 1.0
            if dd > 0:      # Auto VOR mir  -> ICH fahre die Luecke zu -> meine Pace
                lap_t = my_pace or car_pace or ref_lap
            else:           # Auto HINTER mir -> ER faehrt die Luecke zu -> seine Pace
                lap_t = car_pace or my_pace or ref_lap
            if lap_t:
                # Profil-Pfad: nichtlineare Zeit über die Strecke (genauer)
                if prof_cum and prof_lap:
                    p0 = RelativeBuilder._prof_time(prof_cum, prof_lap, my_pct)
                    p1 = RelativeBuilder._prof_time(prof_cum, prof_lap, my_pct + dd)
                    return (p1 - p0) / prof_lap * lap_t
                # Fallback 1: lineare Näherung (bisher)
                return dd * lap_t

        # Fallback 2: CarIdxEstTime-Differenz, auf die AKTUELLE Runde gefaltet.
        # Ein Relativ-Gap ist immer eine Position INNERHALB der Runde -> auf
        # ±halbe Rundenzeit wrappen, und zwar VOLL (Modulo, nicht nur eine Runde)
        # und UNABHAENGIG von ref_lap. Sonst zeigt ein Auto ~1 Runde entfernt
        # absurde Werte (z.B. -232 s statt ~0), weil ref_lap in Practice oft None
        # ist -> kein Wrap. Periode: ref_lap, sonst Profil-/eigene Pace.
        if my_est is not None and est is not None:
            diff = est - my_est
            period = ref_lap or prof_lap or my_pace or car_pace
            if period and period > 1:
                half = period / 2.0
                diff = (diff + half) % period - half
            return diff

        return None

    # ── Streckenprofil ────────────────────────────────────────────────
    @staticmethod
    def _prof_time(cum, lap, p):
        """Kumulierte Zeit ab S/F an kontinuierlicher Position p (Runden zählen mit;
        p darf < 0 oder > 1 sein, dann wird pro Runde `lap` addiert/abgezogen)."""
        import math
        n = math.floor(p)
        frac = p - n
        N = len(cum) - 1
        x = frac * N
        i = int(x)
        if i >= N:
            return n * lap + cum[N]
        f = x - i
        return n * lap + cum[i] + (cum[i + 1] - cum[i]) * f

    def _update_profile(self, my_pct, t, on_pit):
        """Pro Tick: Position/Zeit puffern und bei S/F-Überfahrt die Runde als
        Profil-Kandidat prüfen. Nur meine SCHNELLSTE saubere volle Runde wird
        Profil (Out-/In-Laps via Pitroad verworfen, unplausible Zeiten raus)."""
        if my_pct is None or my_pct < 0 or t is None:
            self._last_pct = None
            return
        lp = self._last_pct
        # Runden-Wrap (Ziellinie): vorher hoch, jetzt niedrig → Runde abgeschlossen
        if lp is not None and lp > 0.7 and my_pct < 0.3:
            self._finish_lap(t)
            self._lap_samples = []
            self._lap_start_t = t
            self._lap_had_pit = False
        if self._lap_start_t is None:
            self._lap_start_t = t
        if on_pit:
            self._lap_had_pit = True
        self._lap_samples.append((my_pct, t))
        self._last_pct = my_pct

    def _finish_lap(self, t_end):
        samp = self._lap_samples
        if not samp or self._lap_had_pit or self._lap_start_t is None:
            return
        pcts = [s[0] for s in samp]
        if max(pcts) < 0.9 or min(pcts) > 0.1:       # keine volle Runde
            return
        lap_time = t_end - self._lap_start_t
        if not (30.0 < lap_time < 600.0):            # unplausibel
            return
        # Nur-schneller-Regel gilt zwischen LIVE-Runden. Ein Cache-Seed dagegen
        # wird von der ERSTEN sauberen Live-Runde immer ersetzt — er stammt von
        # einem anderen Tag (Wetter/Strecke koennen abweichen) und ist nur die
        # Starthilfe, bis echte Daten da sind.
        if (self._prof_lap is not None and lap_time >= self._prof_lap
                and not self._prof_from_cache):
            return                                   # nur schneller ersetzt
        cum = self._build_cum(samp, lap_time)
        if cum is not None:
            self._prof_cum = cum
            self._prof_lap = lap_time
            self._prof_from_cache = False            # ab jetzt ein LIVE-Profil
            self._persist_profile()                  # fuer den naechsten Start hier

    # ── Streckenprofil-Cache (Seed fuer Rennstart/erste Runde) ────────
    def _track_key(self) -> str | None:
        """Strecke+Layout als Cache-Schluessel (TrackName ist der stabile
        technische Name; DisplayName nur als Notnagel)."""
        try:
            wk = self.ir["WeekendInfo"] or {}
            name = wk.get("TrackName") or wk.get("TrackDisplayName")
            if not name:
                return None
            cfg = wk.get("TrackConfigName") or ""
            return f"{name}|{cfg}".strip().lower()
        except Exception:
            return None

    def _seed_profile_from_cache(self) -> None:
        """Gespeicherte Kurvenform dieser Strecke als Start-Profil laden.
        Kein Track-Key (WeekendInfo noch nicht da) -> naechster Tick probiert
        erneut; sonst wird die Datei genau EINMAL pro Session gelesen."""
        key = self._track_key()
        if not key:
            return
        self._prof_seed_tried = True
        try:
            with open(PROFILE_CACHE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            e = (data.get("tracks") or {}).get(key) if isinstance(data, dict) else None
            if not isinstance(e, dict):
                return
            cum, lap = e.get("prof_cum"), e.get("prof_lap")
            if (isinstance(cum, list) and len(cum) == 201
                    and isinstance(lap, (int, float)) and 30.0 < lap < 600.0):
                self._prof_cum = [float(v) for v in cum]
                self._prof_lap = float(lap)
                self._prof_from_cache = True
        except Exception:
            pass          # kein/kaputter Cache -> einfach ohne Seed weiter

    def _persist_profile(self) -> None:
        """LIVE-Profil fuer diese Strecke wegschreiben (atomar, tmp+replace).
        Seeds werden nie zurueckgeschrieben (_persist laeuft nur in _finish_lap
        nach einer echten Runde)."""
        key = self._track_key()
        if not key or not self._prof_cum or not self._prof_lap:
            return
        try:
            data = {}
            try:
                with open(PROFILE_CACHE_PATH, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            if not isinstance(data, dict) or not isinstance(data.get("tracks"), dict):
                data = {"version": 1, "tracks": {}}
            tracks = data["tracks"]
            tracks[key] = {
                "prof_cum": [round(float(v), 3) for v in self._prof_cum],
                "prof_lap": round(float(self._prof_lap), 3),
                "updated_at": time.time(),
            }
            # Kappen, sonst waechst die Datei ueber Jahre unbegrenzt
            if len(tracks) > 60:
                old = sorted(tracks, key=lambda k: tracks[k].get("updated_at") or 0)
                for k in old[:len(tracks) - 60]:
                    tracks.pop(k, None)
            tmp = PROFILE_CACHE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, PROFILE_CACHE_PATH)
        except Exception:
            pass          # Cache ist nur Komfort — nie den Tick gefaehrden

    @staticmethod
    def _build_cum(samp, lap_time, N=200):
        """(pct,t)-Runde → 201-Punkt-Kurve kumulierter Zeit ab S/F je pct-Bin."""
        t0 = samp[0][1]
        xs = []; ys = []
        for pct, t in samp:
            if not xs or pct > xs[-1] + 1e-4:        # streng monoton in pct
                xs.append(pct); ys.append(t - t0)
        if len(xs) < 20:
            return None
        def interp(x):
            if x <= xs[0]: return ys[0]
            if x >= xs[-1]: return ys[-1]
            import bisect
            i = bisect.bisect_left(xs, x)
            x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
            return y0 if x1 <= x0 else y0 + (x - x0) * (y1 - y0) / (x1 - x0)
        return [interp(i / N) for i in range(N + 1)]

    @staticmethod
    def _arr(ir, key: str) -> list:
        try:
            return ir[key] or []
        except KeyError:
            return []

    @staticmethod
    def _scalar(ir, key: str):
        try:
            return ir[key]
        except KeyError:
            return None

    def _est_lap_time(self):
        """iRacings geschätzte Rundenzeit fürs eigene Auto
        (DriverInfo.DriverCarEstLapTime) — verfügbar schon VOR der ersten
        gefahrenen Runde. Dient nur als ref_lap-Fallback in der Einführungsrunde.
        None, wenn nicht lesbar oder unplausibel."""
        try:
            di = self.ir["DriverInfo"]
            v = di.get("DriverCarEstLapTime") if isinstance(di, dict) \
                else getattr(di, "DriverCarEstLapTime", None)
            v = float(v)
            return v if v > 0 else None
        except Exception:
            return None

    @staticmethod
    def _int_pos(arr: list, idx: int):
        """Positions-Feld lesen; iRacing liefert 0 wenn (noch) keine Position."""
        try:
            v = int(arr[idx])
            return v if v > 0 else None
        except Exception:
            return None

    @staticmethod
    def _clamp(arr: list, idx: int, lo: float, hi: float):
        try:
            v = float(arr[idx])
            if v < lo or v > hi:
                return None
            return v
        except Exception:
            return None

    @staticmethod
    def _drv(d, *keys, default=None):
        for k in keys:
            v = d.get(k) if isinstance(d, dict) else getattr(d, k, None)
            if v not in (None, "", 0):
                return v
        return default

    @staticmethod
    def _class_color(raw_color) -> str:
        """iRacing CarClassColor (Dezimal-Int oder '0xRRGGBB') -> '#RRGGBB'."""
        if raw_color is None:
            return "#888888"
        try:
            s = str(raw_color).strip()
            color_int = int(s, 16) if s.lower().startswith("0x") else int(s)
            if color_int > 0:
                return f"#{color_int:06X}"
        except Exception:
            pass
        return "#888888"

    def _brand(self, car_path: str, car_class: str) -> str:
        src = f"{car_path} {car_class}".lower()
        for kw, brand in self.BRAND_KEYWORDS:
            if kw in src:
                return brand
        return str(car_class)

    # ------------------------------------------------------------------
    # Row-Builder
    # ------------------------------------------------------------------

    def _build_rows(self, slots: list, player_idx: int, my_lap: int = 0) -> list:
        rows = []
        prev_gap = None

        for c in slots:
            if c is None:
                rows.append({
                    "car_idx": -1,
                    "car_number": "", "pos": "", "race_pos": "", "name": "",
                    "gap": "--.-", "delta": "--.-",
                    "car_class": "", "car_class_full": "", "car_path": "",
                    "car_class_id": 0, "car_class_color": "#888888",
                    "country": "", "car_brand": "", "tyre": None, "inc": 0, "me": False, "lap_diff": 0, "rel_laps": 0,
                    "license": "", "irating": None,
                    "best_lap": None, "last_lap": None,
                    "pit_stops": None, "pit_time": None, "stint_laps": None, "pit_status": None,
                })
                prev_gap = None
                continue

            is_me = (c["car_idx"] == player_idx)
            g = 0.0 if is_me else c.get("gap")

            if is_me:
                gap_str = "0.0"
            elif g is None:
                gap_str = "--.-"
            else:
                gap_str = f"{g:+.1f}"

            delta_str = "--.-"
            if not is_me and prev_gap is not None and g is not None:
                delta_str = f"{g - prev_gap:+.1f}"

            pit = {}
            if self.pit_tracker is not None:
                try:
                    pit = self.pit_tracker.get(c["car_idx"])
                except Exception:
                    pit = {}

            rows.append({
                "car_idx":       c["car_idx"],
                "car_number":    c.get("car_number", ""),
                "pos":           c["race_pos"],
                "race_pos":      c["race_pos"],
                "name":          c["name"],
                "gap":           gap_str,
                "delta":         delta_str,
                "car_class":     c.get("car_brand") or c.get("car_class", ""),
                "car_class_full": c.get("car_class", ""),
                "car_class_id":   c.get("car_class_id", 0),
                "car_class_color": c.get("car_class_color", "#888888"),
                "car_path":      c.get("car_path", ""),
                "country":       c.get("country", ""),
                "car_brand":     c.get("car_brand", ""),
                "team_name":     c.get("team_name", ""),
                "tyre":          c.get("tyre"),
                "inc":           c.get("inc", 0),
                "me":            is_me,
                "lap_diff":      (c.get("_lap") or 0) - my_lap,
                "rel_laps":      c.get("rel_laps", 0),
                "license":       c.get("license", ""),
                "irating":       c.get("irating"),
                "best_lap":      c.get("best_lap"),
                "last_lap":      c.get("last_lap"),
                "pit_stops":     pit.get("pit_stops"),
                "pit_time":      pit.get("pit_time"),
                "stint_laps":    pit.get("stint_laps"),
                "pit_status":    "pit" if pit.get("on_pit") else None,
            })
            prev_gap = g

        return rows
