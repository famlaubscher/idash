# Szenarien fuer den Boxen-/Stint-Tracker (app/pit_tracker.py).
#
#   python app/tests/test_pit_tracker.py        # ohne Zusatzpakete
#   pytest app/tests                            # falls pytest installiert ist
#
# Jedes Szenario spielt dem Tracker eine Folge von Ticks vor (SessionTime,
# OnPitRoad, Runde, TrackSurface) und prueft, was er danach fuer das Auto meldet.

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pit_tracker import HOLD_SEC, PitTracker  # noqa: E402

ON_TRACK, IN_STALL, NOT_IN_WORLD = 3, 1, -1


def ticks(t0, t1, on_pit, lap, surface=ON_TRACK, step=0.2):
    """Gleichbleibender Zustand von t0 bis t1 (Sekunden), alle `step` ein Tick."""
    out, t = [], t0
    while t < t1 - 1e-9:
        out.append((round(t, 3), on_pit, lap, surface))
        t += step
    return out


def play(steps):
    tracker = PitTracker()
    for time, on_pit, lap, surface in steps:
        tracker.update({"CarIdxOnPitRoad": [on_pit], "CarIdxLap": [lap],
                        "CarIdxTrackSurface": [surface], "SessionTime": time})
    return tracker


def state(pit_stops=0, pit_time=None, stint_laps=0, on_pit=False):
    return {"pit_stops": pit_stops, "pit_time": pit_time, "stint_laps": stint_laps, "on_pit": on_pit}


def test_normaler_stopp():
    steps = (ticks(100, 110, False, 5) + ticks(110, 150, True, 5, IN_STALL)
             + ticks(150, 160, False, 5) + ticks(160, 300, False, 8))
    assert play(steps).get(0) == state(pit_stops=1, pit_time=40.0, stint_laps=3)


def test_kurzer_ausschlag_zaehlt_nicht():
    assert HOLD_SEC > 0.6
    steps = ticks(100, 110, False, 5) + ticks(110, 110.6, True, 5) + ticks(110.6, 200, False, 9)
    assert play(steps).get(0) == state(stint_laps=4)


def test_anzeige_sofort_zaehlung_nach_haltezeit():
    steps = ticks(100, 110, False, 5) + ticks(110, 111, True, 5)
    assert play(steps).get(0) == state(on_pit=True)


def test_aussetzer_im_stopp_trennt_ihn_nicht():
    steps = (ticks(100, 110, False, 5) + ticks(110, 125, True, 5) + ticks(125, 125.4, False, 5)
             + ticks(125.4, 150, True, 5) + ticks(150, 160, False, 5) + ticks(160, 200, False, 7))
    assert play(steps).get(0) == state(pit_stops=1, pit_time=40.0, stint_laps=2)


def test_fahrerwechsel_ist_ein_stopp():
    # Das Auto verschwindet in der Box aus der Welt und taucht dort wieder auf.
    steps = (ticks(100, 110, False, 5) + ticks(110, 130, True, 5, IN_STALL)
             + ticks(130, 160, False, -1, NOT_IN_WORLD) + ticks(160, 170, True, 5, IN_STALL)
             + ticks(170, 180, False, 5) + ticks(180, 300, False, 9))
    assert play(steps).get(0) == state(pit_stops=1, pit_time=60.0, stint_laps=4)


def test_start_aus_der_box_ist_kein_stopp():
    steps = ticks(0, 20, True, 0, IN_STALL) + ticks(20, 30, False, 0) + ticks(30, 200, False, 3)
    assert play(steps).get(0) == state(stint_laps=3)


def test_zwei_stopps():
    steps = (ticks(100, 110, False, 5) + ticks(110, 140, True, 5) + ticks(140, 500, False, 15)
             + ticks(500, 555, True, 15) + ticks(555, 560, False, 15) + ticks(560, 700, False, 18))
    assert play(steps).get(0) == state(pit_stops=2, pit_time=55.0, stint_laps=3)


def test_unbekanntes_auto_und_reset():
    tracker = play(ticks(0, 5, False, 1))
    assert tracker.get(42) == state()
    tracker.reset()
    assert tracker.get(0) == state()


def test_ohne_sessiontime_gilt_ein_wechsel_sofort():
    tracker = PitTracker()
    for on_pit in (False, True, True, False):
        tracker.update({"CarIdxOnPitRoad": [on_pit], "CarIdxLap": [4], "SessionTime": None})
    assert tracker.get(0)["pit_stops"] == 1


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("  ok   ", name)
            except AssertionError as exc:
                failed += 1
                print("  FEHL ", name, exc)
    print("\nALLE OK" if not failed else f"\n{failed} FEHLGESCHLAGEN")
    sys.exit(1 if failed else 0)
