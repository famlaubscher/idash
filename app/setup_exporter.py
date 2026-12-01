"""
Liest das aktuelle Setup aus dem iRacing SDK (ir["CarSetup"])
und speichert es automatisch als HTM-Datei wenn es sich ändert.
"""
import os
import logging
import re
import time

logger = logging.getLogger(__name__)

SETUPS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "setups")
DEBOUNCE_SECONDS = 5.0   # Warten bis Setup stabil ist


class SetupExporter:
    def __init__(self, setups_dir: str | None = None):
        self._last_exported_count = None
        self._changed_at = None          # Zeitpunkt der letzten UpdateCount-Änderung
        self._pending_count = None
        self._session_counter = 0
        # Zielordner kommt idealerweise vom Server (identisch zu dem, den der
        # HTTP-Server serviert & der Setup-Comparer liest); Fallback = Modul-Default.
        self.setups_dir = os.path.abspath(setups_dir) if setups_dir else SETUPS_DIR
        os.makedirs(self.setups_dir, exist_ok=True)

    def check_and_export(self, ir) -> str | None:
        try:
            setup = ir["CarSetup"]
        except Exception:
            return None
        if not isinstance(setup, dict):
            return None

        update_count = setup.get("UpdateCount", 0)

        # UpdateCount hat sich geändert → Timer starten/zurücksetzen
        if update_count != self._pending_count:
            self._pending_count = update_count
            self._changed_at = time.monotonic()
            return None

        # Noch nicht stabil genug
        if time.monotonic() - self._changed_at < DEBOUNCE_SECONDS:
            return None

        # Bereits exportiert
        if update_count == self._last_exported_count:
            return None

        # Stabil und neu → exportieren
        self._last_exported_count = update_count
        self._session_counter += 1

        try:
            filename = self._export(ir, setup)
            if filename:
                logger.info("Setup exportiert: %s", filename)
            else:
                logger.debug("Setup unveraendert -> nicht erneut abgelegt")
            return filename
        except Exception:
            logger.exception("Fehler beim Setup-Export")
            return None

    @staticmethod
    def _setup_name(ir) -> str:
        """Original-Setup-Name aus iRacing (DriverInfo.DriverSetupName), z.B.
        'spa 2024 combined\\26s3\\GO 26S3 Spa24H 720SGT3 R Esport.sto'
        -> Basisname ohne Pfad und .sto. Leer, wenn nicht lesbar."""
        try:
            raw = ir["DriverInfo"]["DriverSetupName"] or ""
        except Exception:
            raw = ""
        if not raw:
            return ""
        base = re.split(r"[\\/]", str(raw))[-1]          # letzter Pfadteil
        base = re.sub(r"\.sto$", "", base, flags=re.IGNORECASE)
        return base.strip()

    def _export(self, ir, setup: dict) -> str | None:
        try:
            car_path = ir["DriverInfo"]["Drivers"][ir["PlayerCarIdx"]]["CarPath"] or "unknown"
        except Exception:
            car_path = "unknown"

        try:
            track = ir["WeekendInfo"]["TrackDisplayName"] or "unknown"
        except Exception:
            track = "unknown"

        # Original-Setup-Name uebernehmen; Fallback = Session-Zaehler.
        setup_name = self._setup_name(ir) or f"setup_{self._session_counter:02d}"

        safe_car   = re.sub(r'[^\w]', '_', car_path)[:20]
        safe_track = re.sub(r'[^\w]', '_', track)[:25]
        safe_name  = re.sub(r'[^\w]', '_', setup_name)[:50].strip('_') or "setup"
        base       = f"{safe_car}_{safe_track}_{safe_name}"

        html = self._build_html(car_path, track, setup_name, setup)

        # Eine Datei pro Setup-Name. Ist der Inhalt unveraendert -> nichts tun.
        # Ist er anders (Setup nachjustiert), wird die gleichnamige Datei mit dem
        # aktuellen Stand UEBERSCHRIEBEN -- kein zweites File mit Hash-Suffix.
        # (Der HTML-Inhalt ist deterministisch, kein Zeitstempel im Body.)
        filepath = os.path.join(self.setups_dir, base + ".htm")
        if os.path.exists(filepath):
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    if f.read() == html:
                        return None            # unveraendert -> nicht neu ablegen
            except Exception:
                pass

        with open(filepath, "w", encoding="utf-8") as f:
            f.write(html)

        return os.path.basename(filepath)

    def _build_html(self, car: str, track: str, setup_name: str, setup: dict) -> str:
        lines = [
            '<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.0 Transitional//EN">',
            '<html><head>',
            '<title>iRacing.com Motorsport Simulations Car Setup</title>',
            '<meta name="GENERATOR" content="iRacing.com Simulator">',
            '</head><body>',
            f'<H2 align="center">iRacing.com Motorsport Simulations<br>',
            f'{car} setup: {setup_name}<br>',
            f'track: {track}</H2><br><br>',
        ]

        def render_section(name: str, data: dict):
            lines.append(f'<H2><U>{name.upper()}:</U></H2>')
            for key, val in data.items():
                if key == "UpdateCount":
                    continue
                if isinstance(val, dict):
                    render_section(key, val)
                elif isinstance(val, list):
                    for i, item in enumerate(val):
                        if isinstance(item, dict):
                            render_section(f"{key} {i+1}", item)
                        else:
                            lines.append(f'{key} {i+1}:<U>{item}</U><br>')
                else:
                    lines.append(f'{_fmt_key(key)}:<U>{val}</U><br>')
            lines.append('<br>')

        for section_name, section_data in setup.items():
            if section_name == "UpdateCount":
                continue
            if isinstance(section_data, dict):
                render_section(section_name, section_data)
            else:
                lines.append(f'{_fmt_key(section_name)}:<U>{section_data}</U><br><br>')

        lines.append('</body></html>')
        return '\n'.join(lines)


def _fmt_key(key: str) -> str:
    return re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', key)
