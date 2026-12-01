# track_engineer.py
#
# Track Engineer — nimmt Lift-/Brems-/Gas-Punkte pro Runde auf (verankert auf
# Streckenposition, nicht Zeit), baut aus der schnellsten sauberen Runde eine
# Referenz und spielt sie im Play-Modus als akustische Cues ab.
#
# Architektur-Kontext:
#   - Läuft im Telemetry-Server-Thread (60 Hz). `feed()` wird pro Tick gerufen.
#   - Befehle vom Manager kommen via overlay_layout.json (mit hochgezaehlter Nonce).
#   - Status geht via Broadcast-Payload an das Coaching-Overlay.
#   - Audio wird direkt hier gefeuert (kürzester Weg, kein Cross-Thread-Jitter).
#
# Dieses Modul ist bewusst FRAMEWORK-FREI (nur stdlib + optionales Audio), damit
# es headless mit einer synthetischen Runde getestet werden kann:
#     python track_engineer.py --selftest
#     python track_engineer.py --selftest --audio

import json
import math
import os
import struct
import sys
import time
import wave
import io

# ── Event-Typen ────────────────────────────────────────────────────

EV_LIFT = "lift"      # Gas weggenommen
EV_BRAKE = "brake"    # Bremsen begonnen
EV_THROTTLE = "gas"   # wieder ans Gas

EVENT_TYPES = (EV_LIFT, EV_BRAKE, EV_THROTTLE)

# ── Erkennungs-Schwellen (mit Hysterese) ───────────────────────────
# Throttle/Brake sind 0..1. Der Coach gibt nur BREMS- und GASpunkte aus.
#
# GASPUNKT = wo das Gas die NULL VERLÄSST (man wieder ans Gas geht), nicht erst
# bei Vollgas. Erkennung wie beim Brake: der ONSET (Gas steigt über TH_OFF, bei
# gelöster Bremse) wird gemerkt; bestätigt wird er nur, wenn das Gas danach
# GAS_MIN_PEAK übersteigt — ein kurzer Stab unter ~15 % (oder Heel-Toe beim
# Bremsen) zählt NICHT. Das Event wird am Onset verankert.
# BREMSPUNKT = Beginn einer ECHTEN Bremsung: Onset gemerkt, bestätigt erst bei
# Peak ≥ BR_MIN_PEAK (Antippen/Schleifen zählt nicht), Event am Onset.
# LIFT wird NICHT mehr aufgenommen (unzuverlässig auf verrauschten Daten, wird
# ohnehin nicht gecoacht). Bei Bedarf später als robuster Coasting-Lift.
TH_OFF = 0.05         # Gas ≤ hier → "aus"; Überschreiten = Gas-Onset
GAS_MIN_PEAK = 0.15   # Gas zählt nur, wenn es danach diesen Peak übersteigt
BR_ON = 0.05          # darüber → Bremsung beginnt (Onset-Kandidat)
BR_OFF = 0.02         # darunter → Bremse gilt als gelöst
BR_MIN_PEAK = 0.20    # Bremsung zählt nur, wenn sie diesen Peak erreicht

# Schwellen für Rück-Verankerung: letzter Tick, wo das Signal noch wirklich null
# war, wird als Event-Position verwendet. Offset ist sonst speed-abhängig (gleiche
# Zeitverzögerung = doppelte Distanz bei doppeltem Tempo).
BK_NEAR_ZERO = 0.005  # Bremse ≤ hier → "noch null"
TH_NEAR_ZERO = 0.005  # Gas ≤ hier → "noch null"

# Mindestabstand zwischen zwei gleichartigen Events (Anteil der Runde),
# verhindert Flattern bei verrauschten Eingaben.
MIN_EVENT_GAP_PCT = 0.010   # ~1 % der Runde

# Mindestabstand (Meter) zwischen zwei HÖRBAREN Cues bei der Wiedergabe. An
# einer Kurve liegen Lift/Brake oft nur wenige Meter auseinander; winsound
# spielt aber nur EINEN Ton gleichzeitig (jeder neue schneidet den vorigen ab).
# Ohne diese Entprellung hört man nur abgehackte Klicks/gar nichts und die
# Anzeige flackert. Geclusterte Events werden still konsumiert (ein Cue pro Zone).
MIN_CUE_GAP_M = 22.0

# Eine Runde zählt nur als VOLL, wenn das Auto mindestens bis zu diesem Anteil
# der Strecke kam (höchste erreichte LapDistPct). Verhindert, dass ein kurzes
# Fragment (Box-Einfahrt/Reset/Abkürzung → Lap zählt mittendrin hoch) mit seiner
# winzigen "Rundenzeit" die echte schnelle Referenz überschreibt.
MIN_LAP_TRAVERSAL_PCT = 0.90


class EventDetector:
    """Zustandsmaschine, die aus Throttle/Brake-Spuren die drei Events ableitet.

    Verankert jedes Event auf LapDistPct (0..1) und merkt sich Speed (m/s) +
    LapDist (m) für die spätere Lead-Time-Rechnung.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self._braking = False        # aktuell in einer Bremsphase?
        self._brake_cand = None      # (pct,speed,lap_dist) Onset der laufenden Bremsung
        self._brake_peak = 0.0       # bisheriger Spitzendruck der laufenden Bremsung
        self._brake_emitted = False  # wurde die laufende Bremsung schon als Event gesetzt?
        self._brake_last_zero = None # letzter Tick wo Bremse ≈ 0 war (Rück-Verankerung)
        # Gas: None=erster Tick, "off"=Gas aus, "rising"=Onset offen, "on"=dran
        self._gas_state = None
        self._gas_cand = None        # (pct,speed,lap_dist) Onset, wo Gas die 0 verließ
        self._gas_peak = 0.0
        self._gas_last_zero = None   # letzter Tick wo Gas ≈ 0 war (Rück-Verankerung)
        self._last_evt_pct = {t: -1.0 for t in EVENT_TYPES}

    def _gap_ok(self, ev_type, pct):
        last = self._last_evt_pct.get(ev_type, -1.0)
        if last < 0:
            return True
        d = abs(pct - last)
        d = min(d, 1.0 - d)  # Wrap berücksichtigen
        return d >= MIN_EVENT_GAP_PCT

    def feed(self, throttle, brake, pct, speed, lap_dist):
        """Verarbeitet einen Tick. Gibt eine Liste neuer Events zurück."""
        events = []

        # Rück-Verankerung: letzten echten Null-Tick merken, damit Events nicht
        # am Threshold-Crossing, sondern am tatsächlichen Onset landen
        # (gleiche Zeitverzögerung = doppelte Distanz bei doppeltem Tempo).
        if brake < BK_NEAR_ZERO:
            self._brake_last_zero = (pct, speed, lap_dist)
        if throttle < TH_NEAR_ZERO:
            self._gas_last_zero = (pct, speed, lap_dist)

        # ── Brake: echte Bremsung mit Mindest-Peak, am Onset verankert ──
        if not self._braking:
            if brake >= BR_ON:
                self._braking = True
                # Onset = letzter Tick wo Bremse noch null war, nicht erst BR_ON
                self._brake_cand = self._brake_last_zero or (pct, speed, lap_dist)
                self._brake_peak = brake
                self._brake_emitted = False
        else:
            if brake > self._brake_peak:
                self._brake_peak = brake
            # Sobald der Peak die Schwelle erreicht: echtes Bremsen → Event am Onset
            if not self._brake_emitted and self._brake_peak >= BR_MIN_PEAK:
                oc = self._brake_cand
                if oc and self._gap_ok(EV_BRAKE, oc[0]):
                    events.append(self._mk(EV_BRAKE, oc[0], oc[1], oc[2]))
                    self._last_evt_pct[EV_BRAKE] = oc[0]
                self._brake_emitted = True
            if brake <= BR_OFF:
                self._braking = False   # zu schwach geblieben → kein Event (Antipper)

        # ── Throttle: GASPUNKT am Onset (Gas verlässt die 0), bestätigt per Peak ──
        if self._gas_state is None:
            # erster Tick: Zustand nur setzen, kein Event (kein falscher Start-Cue,
            # wenn die Aufnahme/Daten schon bei anliegendem Gas beginnen)
            self._gas_state = "on" if throttle > TH_OFF else "off"
        elif self._gas_state == "off":
            # Gas verlässt die Null bei gelöster Bremse → Onset merken
            if throttle > TH_OFF and brake < BR_ON:
                self._gas_state = "rising"
                # Onset = letzter Tick wo Gas noch null war, nicht erst TH_OFF
                self._gas_cand = self._gas_last_zero or (pct, speed, lap_dist)
                self._gas_peak = throttle
        elif self._gas_state == "rising":
            if throttle > self._gas_peak:
                self._gas_peak = throttle
            if self._gas_peak >= GAS_MIN_PEAK:
                # echtes Gasgeben → Event am Onset (wo es die 0 verließ)
                oc = self._gas_cand
                if oc and self._gap_ok(EV_THROTTLE, oc[0]):
                    events.append(self._mk(EV_THROTTLE, oc[0], oc[1], oc[2]))
                    self._last_evt_pct[EV_THROTTLE] = oc[0]
                self._gas_state = "on"
            elif throttle <= TH_OFF:
                self._gas_state = "off"   # kurzer Stab unter 15 % → verwerfen
                self._gas_cand = None
        else:  # "on"
            if throttle <= TH_OFF:
                self._gas_state = "off"   # Gas wieder weg → bereit für nächsten Onset
                self._gas_cand = None

        return events

    @staticmethod
    def _mk(ev_type, pct, speed, lap_dist):
        return {
            "type": ev_type,
            "pct": round(float(pct), 5),
            "speed": round(float(speed), 2),
            "lap_dist": round(float(lap_dist), 2),
        }


# ── Audio: prozedurale Pieptöne, latenzarm ─────────────────────────

def _make_beep_wav(freq_hz, ms=90, volume=0.6, sample_rate=44100):
    """Erzeugt einen kurzen Sinus-Piep als WAV-Bytes (16-bit mono)."""
    n = int(sample_rate * ms / 1000.0)
    fade = int(sample_rate * 0.008)  # 8ms Ein-/Ausblende gegen Klicken
    frames = bytearray()
    for i in range(n):
        a = volume
        if i < fade:
            a *= i / fade
        elif i > n - fade:
            a *= (n - i) / fade
        s = a * math.sin(2.0 * math.pi * freq_hz * (i / sample_rate))
        frames += struct.pack("<h", int(max(-1.0, min(1.0, s)) * 32767))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


# Grundtöne: Lift mittel, Brake tief+dringlich, Gas hoch.
# Bremscue mit Countdown (nur Bremse, wenn Pre-Beeps aktiv):
#   "pre"   = Pre-Bremse: der vertraute normale Bremston (440 Hz), 3× als Warnung
#             vor dem Punkt ("Bremse · Bremse · Bremse ...").
#   "start" = Bremse LOS: höherer, distinkter Ton (1400 Hz) exakt im Bremsmoment.
# Unterschieden per Tonhöhe, damit man den entscheidenden Ton sofort erkennt.
BEEP_FREQ = {EV_LIFT: 760, EV_BRAKE: 440, EV_THROTTLE: 1040, "pre": 440, "start": 1400}
BEEP_MS = {EV_LIFT: 70, EV_BRAKE: 110, EV_THROTTLE: 70, "pre": 110, "start": 110}


class CuePlayer:
    """Spielt die drei Cue-Töne. Backend-Reihenfolge: simpleaudio (niedrigster
    Jitter, optional) → winsound (stdlib, Windows, Zero-Dep-Fallback).

    Töne werden einmalig vorab gerendert (kein Rechnen zur Spielzeit).
    """

    def __init__(self, volume=0.6):
        self.volume = float(volume)
        # Je Ton Frequenz (Hz) + Länge (ms) — zur Laufzeit überschreibbar (Manager).
        self.freq = dict(BEEP_FREQ)
        self.ms = dict(BEEP_MS)
        self._wav = {}
        self._backend = None
        self._sa = None
        self._sa_objs = {}
        self._render()
        self._init_backend()

    def _render(self):
        """Rendert alle Töne mit der aktuellen Lautstärke (vorab, nicht zur Spielzeit)."""
        self._wav = {t: _make_beep_wav(self.freq[t], self.ms[t], self.volume)
                     for t in self.freq}
        if self._sa is not None:
            try:
                for t, data in self._wav.items():
                    self._sa_objs[t] = self._sa.WaveObject.from_wave_read(
                        wave.open(io.BytesIO(data), "rb"))
            except Exception:
                pass

    def set_volume(self, volume):
        """Setzt die Lautstärke (0..1) und rendert die Töne neu."""
        try:
            v = max(0.0, min(float(volume), 1.0))
        except (TypeError, ValueError):
            return
        if abs(v - self.volume) < 1e-3:
            return
        self.volume = v
        self._render()

    def set_tone(self, key, hz=None, ms=None):
        """Ändert Frequenz und/oder Länge eines Tons und rendert neu."""
        if key not in self.freq:
            return
        changed = False
        if hz is not None:
            try:
                self.freq[key] = max(50, min(int(hz), 5000)); changed = True
            except (TypeError, ValueError):
                pass
        if ms is not None:
            try:
                self.ms[key] = max(10, min(int(ms), 2000)); changed = True
            except (TypeError, ValueError):
                pass
        if changed:
            self._render()

    def _init_backend(self):
        try:
            import simpleaudio as sa  # type: ignore
            self._sa = sa
            for t, data in self._wav.items():
                self._sa_objs[t] = sa.WaveObject.from_wave_read(
                    wave.open(io.BytesIO(data), "rb"))
            self._backend = "simpleaudio"
            return
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                import winsound  # noqa: F401
                self._backend = "winsound"
                return
            except Exception:
                pass
        self._backend = None  # stumm (z.B. headless ohne Audio)

    @property
    def backend(self):
        return self._backend

    def play(self, ev_type):
        if ev_type not in self._wav:
            return
        if self._backend == "simpleaudio":
            try:
                self._sa_objs[ev_type].play()  # non-blocking
            except Exception:
                pass
        elif self._backend == "winsound":
            try:
                import winsound
                winsound.PlaySound(self._wav[ev_type],
                                   winsound.SND_MEMORY | winsound.SND_ASYNC)
            except Exception:
                pass


# ── Referenz-Speicher ──────────────────────────────────────────────

def _safe_name(s):
    keep = "-_. abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(c if c in keep else "_" for c in (s or "unknown")).strip() or "unknown"


class ReferenceStore:
    """Persistiert Referenzrunden als JSON, je Strecke+Auto eine Datei."""

    def __init__(self, base_dir):
        self.base_dir = base_dir
        os.makedirs(base_dir, exist_ok=True)

    def _path(self, track, car):
        return os.path.join(self.base_dir, f"{_safe_name(track)}__{_safe_name(car)}.json")

    def save(self, track, car, reference):
        path = self._path(track, car)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(reference, f, indent=2)
        os.replace(tmp, path)
        return path

    def load(self, track, car):
        path = self._path(track, car)
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    def list_all(self):
        out = []
        try:
            for fn in os.listdir(self.base_dir):
                if not fn.endswith(".json"):
                    continue
                try:
                    with open(os.path.join(self.base_dir, fn), "r", encoding="utf-8") as f:
                        ref = json.load(f)
                    out.append({
                        "track": ref.get("track"),
                        "car": ref.get("car"),
                        "lap_time": ref.get("lap_time"),
                        "events": len(ref.get("events", [])),
                        "file": fn,
                    })
                except Exception:
                    continue
        except Exception:
            pass
        return out


# ── Modi ───────────────────────────────────────────────────────────

MODE_IDLE = "idle"
MODE_RECORD = "record"
MODE_PLAY = "play"


class TrackEngineer:
    """Orchestriert Record- und Play-Modus.

    Aufnahme: sammelt Events pro Runde; bei Rundenende wird die Runde verworfen,
    falls währenddessen ein Incident kam. Die schnellste valide Runde wird zur
    Referenz. Wiedergabe: feuert Cues mit tempoabhängiger Lead-Time (als ZEIT,
    Distanz skaliert dadurch automatisch mit Speed).
    """

    def __init__(self, store=None, player=None, lead_time=0.25):
        self.store = store
        self.player = player
        self.lead_time = float(lead_time)

        self.mode = MODE_IDLE
        self.reference = None          # aktive Referenz (dict)
        self.track = None
        self.car = None

        # Welche Event-Typen werden abgespielt/angezeigt? Aufgenommen wird immer
        # alles (Lift/Brake/Gas), aber der Coach gibt nur Brems- und Gaspunkte
        # aus — der Lift fällt fast mit dem Bremspunkt zusammen und würde nur
        # flackern. (Bei Bedarf später EV_LIFT wieder ergänzen.)
        self.play_types = {EV_BRAKE, EV_THROTTLE}

        self._det = EventDetector()
        # Aufnahme-Zustand
        self._cur_events = []
        self._lap_start_incident = None
        self._lap_dirty = False        # Incident in dieser Runde?
        self._last_lap = None
        self._best_lap_time = None
        # Rundenzeit selbst aus SessionTime messen (S/F-zu-S/F). iRacings
        # LapLastLapTime hinkt ein paar Ticks hinterher → beim Lesen im
        # Linien-Moment bekäme man die VORHERIGE Rundenzeit (ein Lap Versatz).
        self._last_cross_time = None   # SessionTime der letzten S/F-Überfahrt
        # Nur VOLLE, saubere Runden zählen. Die erste Teilrunde (von "Aufnahme
        # starten" bis zur ersten S/F-Linie) und Box-/Out-Laps verfälschen sonst
        # die Referenz (z.B. Box hinter S/F → 3-Sekunden-"Runde" = "Bestzeit").
        self._lap_from_sf = False      # begann die laufende Runde an einer S/F-Linie?
        self._lap_on_pit = False       # war das Auto in dieser Runde auf der Boxengasse?
        self._lap_max_pct = 0.0        # höchste erreichte Streckenposition dieser Runde
        # Wiedergabe-Zustand
        self._fired = set()            # Indizes bereits gefeuerter Events (diese Runde)
        self._track_length = None      # m, live geschätzt
        self._last_fire_m = None       # cur_m beim letzten HÖRBAREN Cue (Entprellung)
        # Status für Overlay
        self.last_status = None        # "best" | "discarded" | None
        self.lap_count = 0
        self.next_cue = None           # {type, in_m} oder None
        # Audio läuft im BROWSER (Overlay), nicht über winsound: zuverlässiger
        # und funktioniert auch in OBS. Bei jedem ausgelösten Cue zählt
        # _fire_seq hoch; das Overlay spielt bei Änderung einen Ton (Web Audio).
        self._fire_seq = 0
        self.last_fire = None          # {"type", "seq", "pre"?}
        self.volume = 0.6              # 0..1, vom Manager gesetzt, fürs Overlay
        # Pre-Beeps (NUR Bremse): count Warn-Ticks vor dem Haupt-Brems-Cue, im
        # Abstand interval Sekunden, mit offset zum Feinjustieren. count=0 → aus.
        # Zeitbasiert (wie lead_time), skaliert also automatisch mit dem Tempo.
        self.pre_beep_count = 0        # 0 = aus, sonst 1..10 (Default: 3 Countdown-Töne)
        self.pre_beep_interval = 0.7   # s zwischen zwei Countdown-Tönen
        self.pre_beep_offset = 0.0     # s; negativ = früher, positiv = später
        self._pre_fired = {}           # {event_idx: Anzahl schon gefeuerter Pre-Beeps}
        # Cue-Töne (vom Manager einstellbar): Frequenz (Hz) + Länge (ms). Fürs
        # Overlay im Status gespiegelt, für winsound an den Player durchgereicht.
        self.tones = {
            "pre":   {"hz": BEEP_FREQ["pre"],       "ms": BEEP_MS["pre"]},
            "start": {"hz": BEEP_FREQ["start"],     "ms": BEEP_MS["start"]},
            "gas":   {"hz": BEEP_FREQ[EV_THROTTLE], "ms": BEEP_MS[EV_THROTTLE]},
        }

    # ── Befehle ──
    def start_record(self, track, car):
        self.track, self.car = track, car
        self.mode = MODE_RECORD
        self._det.reset()
        self._cur_events = []
        self._lap_dirty = False
        self._lap_start_incident = None
        self._last_lap = None
        self._last_cross_time = None
        self._lap_from_sf = False      # erste Runde ist immer Teilrunde → verwerfen
        self._lap_on_pit = False
        self._lap_max_pct = 0.0
        self.last_status = None
        self.lap_count = 0
        # Bestzeit/Referenz ZUERST zurücksetzen, dann ggf. neu laden. Sonst klebt
        # eine alte _best_lap_time im Speicher (z.B. die gelöschte 3.9-s-Runde)
        # und blockiert jede langsamere echte Runde.
        self.reference = None
        self._best_lap_time = None
        # vorhandene Referenz als Ausgangs-Bestzeit übernehmen
        if self.store:
            ref = self.store.load(track, car)
            if ref:
                self.reference = ref
                self._best_lap_time = ref.get("lap_time")

    def stop_record(self):
        self.mode = MODE_IDLE

    def start_play(self, track, car):
        self.track, self.car = track, car
        if self.store:
            self.reference = self.store.load(track, car)
        if not self.reference:
            return False
        self.mode = MODE_PLAY
        self._fired = set()
        self._pre_fired = {}
        self._last_fire_m = None
        self.last_fire = None   # _fire_seq bleibt monoton; Overlay synct sich
        self.next_cue = None
        return True

    def stop_play(self):
        self.mode = MODE_IDLE
        self.next_cue = None

    def set_tone(self, key, hz=None, ms=None):
        """Setzt Frequenz/Länge eines Cue-Tons (pre/start/gas). Spiegelt in
        self.tones (fürs Overlay) und rendert den winsound-Player neu."""
        if key not in self.tones:
            return
        if hz is not None:
            try:
                self.tones[key]["hz"] = max(50, min(int(hz), 5000))
            except (TypeError, ValueError):
                pass
        if ms is not None:
            try:
                self.tones[key]["ms"] = max(10, min(int(ms), 2000))
            except (TypeError, ValueError):
                pass
        if self.player:
            self.player.set_tone(key, hz=self.tones[key]["hz"], ms=self.tones[key]["ms"])

    # ── Track-Länge live schätzen (m) aus LapDist/LapDistPct ──
    def _update_track_length(self, pct, lap_dist):
        if pct is not None and lap_dist is not None and 0.05 < pct < 0.95 and lap_dist > 50:
            est = lap_dist / pct
            if self._track_length is None:
                self._track_length = est
            else:
                # langsam glätten, robust gegen Ausreißer
                if 0.5 * self._track_length < est < 1.5 * self._track_length:
                    self._track_length += 0.05 * (est - self._track_length)

    # ── Pro-Tick-Verarbeitung ──
    def feed(self, throttle, brake, pct, speed, lap_dist, lap, incident_count,
             last_lap_time=None, session_time=None, on_pit=None):
        """Wird im Telemetry-Loop pro Tick gerufen. Alle Werte aus iRacing.
        `lap` = aktuelle Rundennummer (int), `incident_count` = kumulierte 1x.
        `session_time` = laufende Session-Uhr (s) für die lag-freie Rundenzeit.
        `on_pit` = OnPitRoad (Box-/Out-Laps werden nicht als Referenz gewertet)."""
        if None in (throttle, brake, pct, speed, lap):
            return
        on_pit_now = bool(on_pit) if on_pit is not None else False
        throttle = float(throttle); brake = float(brake)
        pct = float(pct); speed = float(speed)
        lap_dist = float(lap_dist) if lap_dist is not None else pct * (self._track_length or 0)
        self._update_track_length(pct, lap_dist)

        # Rundenwechsel erkennen (Lap-Zähler erhöht sich)
        if self._last_lap is not None and lap != self._last_lap:
            # Rundenzeit aus SessionTime-Differenz (lag-frei). Fallback auf das
            # übergebene last_lap_time, falls keine Session-Uhr vorliegt.
            lap_time = last_lap_time
            if session_time is not None:
                if self._last_cross_time is not None:
                    dt = float(session_time) - self._last_cross_time
                    lap_time = dt if dt > 0.5 else None
                else:
                    lap_time = None   # erste Überfahrt: keine Referenz → verwerfen
                self._last_cross_time = float(session_time)
            self._on_lap_complete(lap_time, incident_count)
        if self._last_lap is None:
            self._lap_start_incident = incident_count
            if session_time is not None and self._last_cross_time is None:
                self._last_cross_time = float(session_time)
        self._last_lap = lap

        # Pit-Status + erreichte Streckenposition der LAUFENDEN Runde markieren
        # (nach evtl. Rundenwechsel, damit es die NEUE Runde betrifft)
        if on_pit_now:
            self._lap_on_pit = True
        if pct > self._lap_max_pct:
            self._lap_max_pct = pct

        if self.mode == MODE_RECORD:
            # Incident innerhalb der laufenden Runde?
            if (self._lap_start_incident is not None and incident_count is not None
                    and incident_count > self._lap_start_incident):
                self._lap_dirty = True
            for ev in self._det.feed(throttle, brake, pct, speed, lap_dist):
                self._cur_events.append(ev)

        elif self.mode == MODE_PLAY:
            self._play_tick(pct, speed, lap_dist)

    def _on_lap_complete(self, last_lap_time, incident_count):
        if self.mode == MODE_RECORD:
            self.lap_count += 1
            # Gültig nur als VOLLE Runde (von S/F bis S/F, Auto kam ~einmal rum),
            # ohne Incident, ohne Box-Berührung und mit erkannten Events. Damit
            # fallen raus: erste Teilrunde nach "Aufnahme starten" (_lap_from_sf),
            # Box-/Out-Laps und kurze Fragmente (Lap zählt mittendrin hoch →
            # _lap_max_pct bleibt klein, kann die echte Referenz nicht überschreiben).
            valid = (self._lap_from_sf and not self._lap_dirty
                     and not self._lap_on_pit and bool(self._cur_events)
                     and self._lap_max_pct >= MIN_LAP_TRAVERSAL_PCT)
            lt = None
            try:
                lt = float(last_lap_time) if last_lap_time is not None else None
            except (TypeError, ValueError):
                lt = None
            if not valid:
                self.last_status = "discarded"
            elif lt is None or lt <= 0.5:
                # keine valide Rundenzeit → konservativ verwerfen
                self.last_status = "discarded"
            elif self._best_lap_time is None or lt < self._best_lap_time:
                self._best_lap_time = lt
                self.reference = {
                    "track": self.track, "car": self.car,
                    "lap_time": round(lt, 3),
                    "track_length": round(self._track_length, 1) if self._track_length else None,
                    "events": list(self._cur_events),
                }
                if self.store:
                    self.store.save(self.track, self.car, self.reference)
                self.last_status = "best"
            else:
                self.last_status = "slower"
            # nächste Runde frisch beginnen — sie startet an DIESER S/F-Linie,
            # ist also eine volle Runde (Pit-Flag wird im feed neu gesetzt).
            self._cur_events = []
            self._lap_dirty = False
            self._lap_on_pit = False
            self._lap_from_sf = True
            self._lap_max_pct = 0.0
            self._det.reset()

        elif self.mode == MODE_PLAY:
            self._fired = set()
            self._pre_fired = {}
            self._last_fire_m = None

        self._lap_start_incident = incident_count

    def _play_tick(self, pct, speed, lap_dist):
        ref = self.reference
        if not ref:
            return
        events = ref.get("events", [])
        tl = self._track_length or ref.get("track_length")
        if not events or not tl or speed < 1.0:
            self.next_cue = None
            return

        cur_m = pct * tl
        best = None  # (meters_ahead, idx, ev)
        for i, ev in enumerate(events):
            if i in self._fired:
                continue
            if ev["type"] not in self.play_types:
                continue  # z.B. Lift wird nicht ausgegeben
            ev_m = ev["pct"] * tl
            ahead = ev_m - cur_m
            if ahead < 0:
                ahead += tl  # Wrap: Event liegt hinter S/F
            if ahead < 0 or ahead > tl * 0.5:
                continue  # nur Events im nächsten halben Rundenstück
            if best is None or ahead < best[0]:
                best = (ahead, i, ev)

        if best is None:
            self.next_cue = None
            return

        ahead_m, idx, ev = best
        ttime = ahead_m / max(speed, 0.1)
        self.next_cue = {"type": ev["type"], "in_m": round(ahead_m, 1)}

        # ── Pre-Beeps (nur Bremse): Countdown-Ticks vor dem Haupt-Cue ──
        # Pre-Beep k (k=1..count) feuert, sobald die Restzeit bis zum Punkt unter
        # (lead_time + k*interval - offset) fällt. Der früheste (k=count) hat die
        # größte Schwelle und klingt zuerst; der letzte (k=1) genau interval vor
        # dem Haupt-Beep. offset schiebt die ganze Kette (negativ = früher).
        if (ev["type"] == EV_BRAKE and self.pre_beep_count > 0
                and self.pre_beep_interval > 0 and idx not in self._fired):
            should = 0
            for k in range(1, self.pre_beep_count + 1):
                thr = self.lead_time + k * self.pre_beep_interval - self.pre_beep_offset
                if ttime <= thr:
                    should += 1
            already = self._pre_fired.get(idx, 0)
            if should > already:
                # Genau EIN Countdown-Ton pro fälligem Schritt. Bei spätem Pickup
                # (mehrere Schwellen auf einmal überschritten) trotzdem nur ein Ton
                # und direkt auf `should` aufschließen — kein Stakkato-Bunching.
                if self.player:
                    self.player.play("pre")   # winsound (Fallback/Selbsttest)
                self._fire_seq += 1
                self.last_fire = {"type": EV_BRAKE, "seq": self._fire_seq, "pre": True}
                self._pre_fired[idx] = should

        if ttime <= self.lead_time:
            # Entprellung: nur abspielen, wenn der letzte HÖRBARE Cue weit genug
            # zurückliegt — sonst schneidet winsound sich selbst ab. Geclusterte
            # Events (Lift+Brake an derselben Kurve) werden still konsumiert.
            gap = (cur_m - self._last_fire_m) if self._last_fire_m is not None else 1e9
            if gap < 0:
                gap = 1e9   # Rundenwechsel/Wrap → als groß behandeln
            if gap >= MIN_CUE_GAP_M:
                # Alpin-Start: der Bremspunkt ist der lange "Los!"-Startton (nur
                # wenn Countdown-Töne aktiv sind), sonst der normale Bremston.
                is_start = (ev["type"] == EV_BRAKE and self.pre_beep_count > 0)
                if self.player:
                    self.player.play("start" if is_start else ev["type"])
                self._fire_seq += 1
                self.last_fire = {"type": ev["type"], "seq": self._fire_seq}
                if is_start:
                    self.last_fire["start"] = True
                self._last_fire_m = cur_m
            self._fired.add(idx)
            self._pre_fired.pop(idx, None)   # Pre-Beep-State dieses Events räumen

    # ── Status für Broadcast-Payload ──
    def status(self):
        return {
            "mode": self.mode,
            "track": self.track,
            "car": self.car,
            "lap_count": self.lap_count,
            "best_lap": self._best_lap_time,
            "last_status": self.last_status,
            "next_cue": self.next_cue,
            "fire": self.last_fire,        # {"type","seq","pre"?} — Overlay spielt Ton bei seq-Wechsel
            "volume": self.volume,
            "cur_events": len(self._cur_events),   # Live-Cues der laufenden Aufnahme-Runde
            "has_reference": bool(self.reference),
            "ref_events": len(self.reference.get("events", [])) if self.reference else 0,
            "lead_time": self.lead_time,
            "pre_beep_count": self.pre_beep_count,
            "pre_beep_interval": self.pre_beep_interval,
            "pre_beep_offset": self.pre_beep_offset,
            "tones": self.tones,           # {pre/start/gas: {hz, ms}} — Overlay-Audio
            "track_length": round(self._track_length, 1) if self._track_length else None,
        }


# ── Selbsttest mit synthetischer Runde (ohne iRacing) ──────────────

def _synthetic_lap(track_length=4000.0, dt=0.016, with_incident=False):
    """Erzeugt Ticks für eine Runde mit 3 'Kurven' (Vollgas → Lift → Brake →
    Gas). Liefert (throttle, brake, pct, speed, lap_dist, lap, incident)."""
    # Kurven bei diesen pct-Positionen
    corners = [0.20, 0.55, 0.82]
    pos = 0.0
    lap = 1
    incident = 0
    t = 0.0
    speed = 60.0  # m/s
    while pos < 1.0:
        # Nähe zur nächsten Kurve bestimmt Gas/Bremse
        throttle, brake = 1.0, 0.0
        for c in corners:
            d = c - pos
            if 0.0 < d < 0.05:        # Anbremszone vor der Kurve
                throttle = 0.0
                brake = 0.9 if d < 0.03 else 0.0
                speed = max(25.0, speed - 8.0 * dt * 60)
            elif -0.04 < d < 0.0:     # raus aus der Kurve, wieder Gas
                throttle = 0.6
                brake = 0.0
                speed = min(75.0, speed + 5.0 * dt * 60)
        if throttle > 0.9:
            speed = min(80.0, speed + 2.0 * dt * 60)
        lap_dist = pos * track_length
        if with_incident and 0.40 < pos < 0.41:
            incident = 1
        yield (throttle, brake, pos, speed, lap_dist, lap, incident, None)
        pos += (speed * dt) / track_length
        t += dt


def _selftest(audio=False):
    import shutil
    print("== Track Engineer Selbsttest ==")
    test_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "track_engineer_refs_test")
    shutil.rmtree(test_dir, ignore_errors=True)   # sauber starten (keine alte Referenz)
    store = ReferenceStore(test_dir)
    player = CuePlayer() if audio else None
    if player:
        print(f"Audio-Backend: {player.backend or 'KEINS (stumm)'}")

    te = TrackEngineer(store=store, player=player, lead_time=0.25)

    # 1) Aufnahme. Erste Runde = Out-Lap (Teilrunde) → wird verworfen. Danach
    #    gewinnt die SCHNELLSTE saubere VOLLE Runde; Incident-Runde fällt raus.
    #    (lap, Rundenzeit, ist_Incident)
    te.start_record("SelftestTrack", "SelftestCar")
    laps = [
        (list(_synthetic_lap(with_incident=False)), 95.0),  # 1. Runde = Out-Lap → verworfen
        (list(_synthetic_lap(with_incident=False)), 91.0),  # saubere Runde → Bestzeit
        (list(_synthetic_lap(with_incident=True)),  90.0),  # schneller, aber Incident → verworfen
        (list(_synthetic_lap(with_incident=False)), 90.5),  # schnellste saubere → neue Beste
    ]
    lap_no = 1
    for li, (lap, lap_time) in enumerate(laps, 1):
        for (th, br, pct, sp, ld, _lap, inc, _llt) in lap:
            te.feed(th, br, pct, sp, ld, lap_no, inc, last_lap_time=None)
        lap_no += 1
        # Rundenende simulieren: feed mit erhöhter Lap-Nummer + Rundenzeit
        te.feed(1.0, 0.0, 0.001, 60.0, 0.0, lap_no, inc, last_lap_time=lap_time)
        print(f"  Runde {li}: status={te.last_status}  events={len(te._cur_events)}")

    ref = te.reference
    assert ref is not None, "Keine Referenz gebaut!"
    n_lift = sum(1 for e in ref["events"] if e["type"] == EV_LIFT)
    n_brake = sum(1 for e in ref["events"] if e["type"] == EV_BRAKE)
    n_gas = sum(1 for e in ref["events"] if e["type"] == EV_THROTTLE)
    print(f"  Referenz: lap_time={ref['lap_time']}  events={len(ref['events'])} "
          f"(lift={n_lift} brake={n_brake} gas={n_gas})  track_len={ref.get('track_length')}")
    assert n_brake >= 3, f"Erwartet >=3 Bremspunkte, erkannt {n_brake}"
    assert abs(ref["lap_time"] - 90.5) < 0.01, \
        f"Referenz sollte die schnellste saubere Runde (90.5) sein, ist {ref['lap_time']}"

    # 2) Wiedergabe: eine Runde abspielen, Cues zählen
    ok = te.start_play("SelftestTrack", "SelftestCar")
    assert ok, "Play konnte nicht starten"
    fired = {EV_LIFT: 0, EV_BRAKE: 0, EV_THROTTLE: 0}
    orig_play = player.play if player else None

    class _Counter:
        def play(self, t):
            fired[t] += 1
            if orig_play:
                orig_play(t)
            if audio:
                time.sleep(0.12)
    te.player = _Counter()

    te._last_lap = 1
    for (th, br, pct, sp, ld, _lap, inc, _llt) in _synthetic_lap(with_incident=False):
        te.feed(th, br, pct, sp, ld, 1, 0, last_lap_time=None)
    print(f"  Wiedergabe-Cues: lift={fired[EV_LIFT]} brake={fired[EV_BRAKE]} gas={fired[EV_THROTTLE]}")
    assert fired[EV_BRAKE] >= 3, f"Erwartet >=3 Brems-Cues, gefeuert {fired[EV_BRAKE]}"

    print("== OK: Erkennung + Referenz + Wiedergabe funktionieren ==")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--selftest" in args:
        _selftest(audio=("--audio" in args))
    else:
        print("Track Engineer — Modul. Test:  python track_engineer.py --selftest [--audio]")
