# focus_car_builder.py
#
# Baut die Daten fuer das "Focus Car"-Overlay: Infos zu dem Auto, das die
# iRacing-Kamera gerade zeigt (CamCarIdx). Gedacht fuers Team-Spectating —
# beim Durchswitchen aktualisiert sich die Card sofort.
#
# Liefert build() -> dict (oder {} wenn kein gueltiges Kamera-Auto):
#   {
#     "car_idx": int,                 # CamCarIdx (Frontend erkennt Wechsel)
#     "car_number": str, "team_name": str,
#     "car_class": str, "car_class_color": "#RRGGBB",
#     "class_pos": int|None, "overall_pos": int|None,
#     "same_class": bool,             # gleiche Klasse wie wir? (Cross-Class -> A)
#     "gap_to_us": float|None,        # +vor uns / -hinter uns, Sekunden (Track-Gap)
#     "stint_laps": int|None, "tyre": str|None, "inc": int|None, "stops": int|None,
#     "roster": [ {name, license, irating, current} ],
#     "avg5": {"them": float|None, "us": float|None},   # Ø letzte 5 Runden (s)
#   }
#
# STATE: haelt pro Auto einen 5er-Ring-Puffer der letzten Rundenzeiten
# (iRacing gibt pro Snapshot nur die *letzte* Runde je Auto), aktualisiert bei
# jedem CarIdxLap-Inkrement. reset() beim Session-/Verbindungswechsel.
#
# LIVE-VERIFY (kein Live-Team-Datensatz beim Bau): in Team-Events sind ggf.
# mehrere DriverInfo.Drivers-Eintraege mit derselben CarIdx -> das ist der
# Roster. Welcher davon gerade faehrt, markieren wir heuristisch; das MUSS in
# einer echten Team-Session geprueft werden (siehe _pick_current).

from collections import deque

from telemetry_common import normalize_tyre_label


class FocusCarBuilder:
    def __init__(self, ir):
        self.ir = ir
        self.pit_tracker = None                 # vom Server gesetzt (optional)
        self._hist: dict[int, deque] = {}       # car_idx -> letzte 5 Rundenzeiten (s)
        self._last_lap: dict[int, int] = {}      # car_idx -> zuletzt gesehene Rundenzahl

    def reset(self):
        self._hist.clear()
        self._last_lap.clear()

    # ── kleine Helfer ────────────────────────────────────────────────
    def _arr(self, name):
        try:
            v = self.ir[name]
            return v if isinstance(v, (list, tuple)) else None
        except Exception:
            return None

    @staticmethod
    def _at(arr, idx, default=None):
        try:
            if arr is not None and 0 <= idx < len(arr):
                return arr[idx]
        except Exception:
            pass
        return default

    @staticmethod
    def _dget(d, *keys):
        if not isinstance(d, dict):
            return None
        for k in keys:
            v = d.get(k)
            if v not in (None, ""):
                return v
        return None

    @staticmethod
    def _class_color(raw):
        if raw is None:
            return "#888888"
        try:
            s = str(raw).strip()
            n = int(s, 16) if s.lower().startswith("0x") else int(s)
            return f"#{n:06X}" if n > 0 else "#888888"
        except Exception:
            return "#888888"

    @staticmethod
    def _pos(arr, idx):
        try:
            p = int(arr[idx]) if arr is not None and 0 <= idx < len(arr) else 0
            return p if p > 0 else None
        except Exception:
            return None

    # ── Rundenzeit-Historie fortschreiben (fuer alle Autos) ──────────
    def _update_history(self):
        laps = self._arr("CarIdxLap")
        last = self._arr("CarIdxLastLapTime")
        if not laps:
            return
        for idx in range(len(laps)):
            try:
                L = int(laps[idx])
            except Exception:
                continue
            if L < 1:
                continue
            prev = self._last_lap.get(idx)
            if prev is not None and L > prev:
                lt = self._at(last, idx)
                try:
                    lt = float(lt)
                except (TypeError, ValueError):
                    lt = None
                if lt and lt > 0:
                    self._hist.setdefault(idx, deque(maxlen=5)).append(lt)
            self._last_lap[idx] = L

    def _avg5(self, idx):
        h = self._hist.get(idx)
        if not h:
            return None
        return round(sum(h) / len(h), 3)

    # ── Roster + aktueller Fahrer ────────────────────────────────────
    def _roster(self, drivers, car_idx):
        """Alle DriverInfo.Drivers-Eintraege dieser CarIdx (= Team-Roster).
        In Nicht-Team-Sessions genau ein Eintrag."""
        rows, seen_uid = [], set()
        for d in drivers or []:
            try:
                if int(self._dget(d, "CarIdx")) != car_idx:
                    continue
            except (TypeError, ValueError):
                continue
            if d.get("CarIsPaceCar") or d.get("IsPaceCar"):
                continue
            uid = self._dget(d, "UserID")
            if uid is not None and uid in seen_uid:
                continue
            if uid is not None:
                seen_uid.add(uid)
            try:
                ir_val = int(float(self._dget(d, "IRating") or 0)) or None
            except (TypeError, ValueError):
                ir_val = None
            rows.append({
                "name":    self._dget(d, "UserName", "AbbrevName", "Initials") or "?",
                "license": str(self._dget(d, "LicString") or ""),
                "irating": ir_val,
                "_uid":    uid,
            })
        return rows

    @staticmethod
    def _pick_current(roster):
        """Markiert den aktuell fahrenden Fahrer. Bei genau einem Eintrag klar.
        Bei mehreren (Team) heuristisch der LETZTE — iRacing listet den aktiven
        Fahrer empirisch zuletzt. MUSS in echter Team-Session geprueft werden."""
        if not roster:
            return
        cur = len(roster) - 1
        for i, r in enumerate(roster):
            r["current"] = (i == cur)
            r.pop("_uid", None)

    # ── Hauptmethode ─────────────────────────────────────────────────
    def build(self) -> dict:
        ir = self.ir
        try:
            if not ir.is_connected:
                return {}
        except Exception:
            return {}

        self._update_history()

        try:
            cam_idx = int(ir["CamCarIdx"])
        except Exception:
            return {}
        if cam_idx is None or cam_idx < 0:
            return {}

        try:
            di = ir["DriverInfo"]
            drivers = di.get("Drivers") or []
            our_idx = int(di.get("DriverCarIdx", -1))
        except Exception:
            return {}

        # Nur im Spectator zeigen: sitze ich selbst im Auto (IsOnTrack) oder zeigt
        # die Kamera mein eigenes Auto, ist die Fokus-Karte sinnlos -> ausblenden.
        # (Fokus-Card ist ein Spotter-Werkzeug fuers Zuschauen bei anderen Teams.)
        try:
            on_track = bool(ir["IsOnTrack"])
        except Exception:
            on_track = False
        if on_track or (our_idx >= 0 and cam_idx == our_idx):
            return {}

        # Driver-Eintrag des Kamera-Autos (fuer Klasse/Team/Nummer)
        cam_d = next((d for d in drivers
                      if str(self._dget(d, "CarIdx")) == str(cam_idx)), None)
        if cam_d is None or cam_d.get("CarIsPaceCar") or cam_d.get("IsPaceCar"):
            return {}

        our_d = next((d for d in drivers
                      if str(self._dget(d, "CarIdx")) == str(our_idx)), None) if our_idx >= 0 else None

        # Klasse / gleiche Klasse wie wir?
        try:
            cam_cls = int(self._dget(cam_d, "CarClassID") or 0)
        except (TypeError, ValueError):
            cam_cls = 0
        try:
            our_cls = int(self._dget(our_d, "CarClassID") or 0) if our_d else None
        except (TypeError, ValueError):
            our_cls = None
        same_class = (our_cls is not None and cam_cls == our_cls)

        # Roster + aktueller Fahrer
        roster = self._roster(drivers, cam_idx)
        self._pick_current(roster)

        # Gap zu uns (Track-Gap ueber CarIdxEstTime, wrap an S/F). Nur wenn wir
        # ein eigenes Auto in der Session haben.
        gap = None
        if our_d is not None and our_idx >= 0:
            est = self._arr("CarIdxEstTime")
            ce, oe = self._at(est, cam_idx), self._at(est, our_idx)
            try:
                ce, oe = float(ce), float(oe)
                gap = ce - oe
                lap_t = None
                for cand in (self._at(self._arr("CarIdxLastLapTime"), our_idx),
                             self._at(self._arr("CarIdxBestLapTime"), our_idx)):
                    try:
                        cand = float(cand)
                        if cand > 0:
                            lap_t = cand
                            break
                    except (TypeError, ValueError):
                        pass
                if lap_t and lap_t > 0:
                    if gap > lap_t / 2:
                        gap -= lap_t
                    elif gap < -lap_t / 2:
                        gap += lap_t
                gap = round(gap, 1)
            except (TypeError, ValueError):
                gap = None

        # Reifen / Incidents / Stint
        tyre = None
        tc = self._at(self._arr("CarIdxTireCompound"), cam_idx)
        if tc is not None:
            tyre = normalize_tyre_label(tc)
        try:
            inc = int(self._dget(cam_d, "CurDriverIncidentCount", "TeamIncidentCount"))
        except (TypeError, ValueError):
            inc = None
        stint = None
        if self.pit_tracker is not None:
            try:
                stint = self.pit_tracker.get(cam_idx).get("stint_laps")
            except Exception:
                stint = None

        return {
            "car_idx":         cam_idx,
            "car_number":      str(self._dget(cam_d, "CarNumber", "CarNumberRaw") or ""),
            "team_name":       str(self._dget(cam_d, "TeamName", "UserName") or ""),
            "car_class":       str(self._dget(cam_d, "CarClassShortName", "CarScreenNameShort", "CarScreenName") or ""),
            "car_class_color": self._class_color(self._dget(cam_d, "CarClassColor")),
            "class_pos":       self._pos(self._arr("CarIdxClassPosition"), cam_idx),
            "overall_pos":     self._pos(self._arr("CarIdxPosition"), cam_idx),
            "same_class":      same_class,
            "gap_to_us":       gap,
            "stint_laps":      stint,
            "tyre":            tyre,
            "inc":             inc,
            "stops":           None,   # TODO: Boxenstopp-Zaehler nachruesten
            "roster":          roster,
            "avg5":            {"them": self._avg5(cam_idx),
                                "us":   self._avg5(our_idx) if our_idx >= 0 else None},
        }
