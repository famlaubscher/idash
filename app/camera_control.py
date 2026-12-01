# camera_control.py
#
# Steuert die iRacing-Kameras ueber die SDK-Broadcast-Messages (eine
# Windows-Message an den iRacing-Client auf derselben Maschine). MISST die
# verfuegbaren Kamera-Gruppen aus dem Session-YAML (CameraInfo.Groups) und
# schaltet auf ein Mausklick-Kommando vom Overlay zwischen ihnen um; das aktuell
# fokussierte Auto bleibt dabei erhalten.
#
# Nur LIVE sinnvoll (echtes iRacing) bzw. in iRacings eigenem Replay -- nicht im
# .jsonl/.ibt-Replay der Suite (dort gibt es keinen iRacing-Client, an den die
# Broadcast-Message gehen koennte). Alle Aufrufe sind darum defensiv gekapselt.

import irsdk

# Replay-Such-Modi (Sprungziele) — Name aus dem Overlay -> irsdk-Enum.
_SEARCH = {
    "to_start":      irsdk.RpySrchMode.to_start,
    "to_end":        irsdk.RpySrchMode.to_end,
    "prev_lap":      irsdk.RpySrchMode.prev_lap,
    "next_lap":      irsdk.RpySrchMode.next_lap,
    "prev_incident": irsdk.RpySrchMode.prev_incident,
    "next_incident": irsdk.RpySrchMode.next_incident,
    "prev_frame":    irsdk.RpySrchMode.prev_frame,
    "next_frame":    irsdk.RpySrchMode.next_frame,
}

# Kamera-Ziel-Spezialwerte (statt fester Position).
_TARGET = {
    "leader":   irsdk.csMode.at_leader,
    "incident": irsdk.csMode.at_incident,
    "exciting": irsdk.csMode.at_exciting,
}


class CameraController:
    """Duenner Wrapper um die irsdk-Kamera- UND Replay-Broadcasts."""

    def __init__(self, ir):
        self.ir = ir

    # ── Verfuegbare Kamera-Gruppen aus dem Session-YAML ──────────────
    def groups(self):
        """Liste [{'num': int, 'name': str}, ...] in YAML-Reihenfolge; [] wenn
        keine Session/keine Kameradaten (z.B. Suite-Replay)."""
        try:
            ci = self.ir["CameraInfo"]
        except Exception:
            return []
        grps = ci.get("Groups") if isinstance(ci, dict) else None
        out = []
        for g in grps or []:
            try:
                num = int(g.get("GroupNum"))
                name = str(g.get("GroupName") or "").strip()
            except Exception:
                continue
            if name:
                out.append({"num": num, "name": name})
        return out

    # ── Aktueller Kamerazustand (live) ──────────────────────────────
    def state(self):
        """{'car_idx', 'group', 'camera'} des aktuellen Kamerabildes (live);
        Werte None, wenn nicht lesbar (z.B. im Suite-Replay)."""
        def _get(k):
            try:
                v = self.ir[k]
                return int(v) if v is not None else None
            except Exception:
                return None
        return {"car_idx": _get("CamCarIdx"),
                "group":   _get("CamGroupNumber"),
                "camera":  _get("CamCameraNumber")}

    # ── Auf eine Kamera-Gruppe umschalten, aktuelles Auto behalten ──
    def set_group(self, group_num, camera=0):
        """Schaltet die Kamera auf die Gruppe `group_num`, ohne das verfolgte
        Auto zu wechseln. True bei erfolgreichem Broadcast, sonst False."""
        try:
            group_num = int(group_num)
        except (TypeError, ValueError):
            return False
        if not hasattr(self.ir, "cam_switch_num"):
            return False   # z.B. ReplayIRSDK -> kein echter iRacing-Client
        car_number = self._current_car_number()
        try:
            if car_number is not None:
                self.ir.cam_switch_num(str(car_number), group_num, int(camera))
            else:
                # Kein fokussiertes Auto lesbar -> auf den Leader in dieser
                # Gruppe schalten (aendert ausnahmsweise das Auto).
                self.ir.cam_switch_pos(irsdk.csMode.at_leader, group_num, int(camera))
            return True
        except Exception:
            return False

    # ── Fahrerliste + gezielt/schrittweise auf ein Auto schalten ────
    def drivers(self):
        """Teilnehmer [{'idx','num','name','pos'}] nach Renn-Position sortiert
        (ohne Pace-Car), fuer die Fahrer-Auswahl im Overlay."""
        try:
            ds = self.ir["DriverInfo"]["Drivers"]
        except Exception:
            return []
        try:
            pos_arr = self.ir["CarIdxPosition"]
        except Exception:
            pos_arr = None
        out = []
        for d in ds or []:
            try:
                idx = int(d.get("CarIdx"))
            except Exception:
                continue
            if d.get("CarIsPaceCar") or d.get("IsPaceCar") or d.get("IsSpectator"):
                continue
            name = d.get("UserName") or d.get("AbbrevName") or d.get("Initials") or "?"
            num = d.get("CarNumber") or d.get("CarNumberRaw") or ""
            if not str(num) and not str(name).strip():
                continue
            pos = 0
            if pos_arr is not None and 0 <= idx < len(pos_arr):
                try:
                    pos = int(pos_arr[idx]) or 0
                except Exception:
                    pos = 0
            out.append({"idx": idx, "num": str(num), "name": str(name), "pos": pos})
        out.sort(key=lambda c: (c["pos"] if c["pos"] > 0 else 9999, c["idx"]))
        return out

    def set_car(self, number, camera=0):
        """Kamera direkt auf ein Auto (Startnummer), aktuelle Gruppe behalten."""
        if number is None or not hasattr(self.ir, "cam_switch_num"):
            return False
        grp = self.state().get("group") or 0
        try:
            self.ir.cam_switch_num(str(number), int(grp), int(camera))
            return True
        except Exception:
            return False

    def switch_car(self, delta):
        """Kamera einen Fahrer vor/zurueck durch das Feld schalten (mit Umlauf),
        nach Renn-Position. delta = +1 (naechster) / -1 (vorheriger)."""
        order = self.drivers()
        if not order or not hasattr(self.ir, "cam_switch_num"):
            return False
        try:
            cam_idx = int(self.ir["CamCarIdx"])
        except Exception:
            cam_idx = None
        cur = next((i for i, d in enumerate(order) if d["idx"] == cam_idx), None)
        if cur is None:
            target = order[0]
        else:
            try:
                target = order[(cur + int(delta)) % len(order)]
            except Exception:
                return False
        return self.set_car(target["num"])

    # ── Kamera auf ein Ziel schalten (Leader/Incident/Exciting) ─────
    def switch_target(self, pos, camera=0):
        """Schaltet auf ein Spezialziel (leader/incident/exciting) in der
        aktuellen Kamera-Gruppe."""
        mode = _TARGET.get(pos)
        if mode is None or not hasattr(self.ir, "cam_switch_pos"):
            return False
        grp = self.state().get("group") or 0
        try:
            self.ir.cam_switch_pos(mode, int(grp), int(camera))
            return True
        except Exception:
            return False

    # ── Replay-Transport (iRacings eigenes Replay) ──────────────────
    def play_speed(self, speed, slow=False):
        """Wiedergabe-Tempo. speed>0 = vor, <0 = zurueck, 0 = Pause. slow=True →
        Zeitlupe (1/speed). Broadcast an den iRacing-Client."""
        if not hasattr(self.ir, "replay_set_play_speed"):
            return False
        try:
            self.ir.replay_set_play_speed(int(speed), bool(slow))
            return True
        except Exception:
            return False

    def search(self, mode):
        """Springt im Replay (to_start/to_end, prev/next lap|incident|frame)."""
        m = _SEARCH.get(mode)
        if m is None or not hasattr(self.ir, "replay_search"):
            return False
        try:
            self.ir.replay_search(m)
            return True
        except Exception:
            return False

    def jump_frame(self, frame_num):
        """Springt an eine absolute Frame-Position (Scrubber)."""
        if not hasattr(self.ir, "replay_set_play_position"):
            return False
        try:
            self.ir.replay_set_play_position(irsdk.RpyPosMode.begin, int(frame_num))
            return True
        except Exception:
            return False

    def replay_state(self):
        """Aktueller Replay-Zustand fuers Overlay (Speed/Play/Frame); Werte None,
        wenn nicht lesbar."""
        def _get(k):
            try:
                return self.ir[k]
            except Exception:
                return None
        playing = _get("IsReplayPlaying")
        slow = _get("ReplayPlaySlowMotion")
        return {
            "playing":   bool(playing) if playing is not None else None,
            "speed":     _get("ReplayPlaySpeed"),
            "slow":      bool(slow) if slow is not None else None,
            "frame":     _get("ReplayFrameNum"),
            "frame_end": _get("ReplayFrameNumEnd"),
        }

    # ── Helfer ──────────────────────────────────────────────────────
    def _current_car_number(self):
        """Startnummer des aktuell von der Kamera verfolgten Autos, sonst None."""
        try:
            cam_idx = self.ir["CamCarIdx"]
        except Exception:
            cam_idx = None
        if cam_idx is None or int(cam_idx) < 0:
            return None
        try:
            drivers = self.ir["DriverInfo"]["Drivers"]
        except Exception:
            return None
        for d in drivers or []:
            try:
                if int(d.get("CarIdx")) == int(cam_idx):
                    return d.get("CarNumber") or d.get("CarNumberRaw")
            except Exception:
                continue
        return None
