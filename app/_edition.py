"""Einzige Quelle der Wahrheit für die iDash-Edition ("full" | "lite").

Der Build liest diesen Wert; fuer einen Lite-Build wird er auf "lite" gesetzt
(zwei Pakete aus einem Codebase). Zur Laufzeit übersteuert die Umgebungsvariable IDASH_EDITION — für lokale
Tests ohne Neubau:  IDASH_EDITION=lite  ->  Lite-Ansicht.
"""

EDITION = "full"
