"""Editions-Gating: Lite (die Fahrer-Overlays) vs. Full (+ Zuschauen & Team).

EIN Codebase, EIN Schalter — bewusst kein zweiter Fork: jeder Fix landet einmal
und ist automatisch in beiden Editionen. Nur ein NEUES Overlay verlangt eine
Entscheidung (Key in FULL_ONLY_OVERLAYS = Full-only, sonst beide).

Auflösung der Edition: ENV IDASH_EDITION ("lite"/"full") > eingebackener Wert
aus _edition.py (wird fuer einen Lite-Build auf "lite" gesetzt) > "full".

Aufteilung:
  Lite       Standings, Relative, Digital Dash, Wind/Env, Fuel Calc,
             Track Engineer; Werkzeuge (Kamera, Comparer); Nav: Overlays +
             Insights.
  Full-only  Focus Car; Nav "Team Driving" (Team-Cockpit).

Beide Editionen laufen komplett lokal — kein Konto, keine Cloud.
"""

import os

try:
    from app._edition import EDITION as _BAKED
except Exception:                      # Bundle/Dev ohne Paketpfad
    try:
        from _edition import EDITION as _BAKED
    except Exception:
        _BAKED = "full"


def _resolve() -> str:
    env = os.environ.get("IDASH_EDITION", "").strip().lower()
    if env in ("lite", "full"):
        return env
    return _BAKED if _BAKED in ("lite", "full") else "full"


EDITION = _resolve()

# Overlay-Keys (OVERLAYS-Registry im Manager), die es nur in Full gibt.
FULL_ONLY_OVERLAYS = {"focus_car"}

# Builder-Keys im telemetry_server, die nur Full braucht (spart CPU in Lite).
FULL_ONLY_BUILDERS = {"focus_car"}


def is_full() -> bool:
    return EDITION == "full"


def is_lite() -> bool:
    return not is_full()


def overlay_enabled(key: str) -> bool:
    return is_full() or key not in FULL_ONLY_OVERLAYS
