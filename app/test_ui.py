"""
Schnelltest: zeigt den Overlay Manager + ein Config-Fenster ohne iRacing.
Starten mit: .venv\Scripts\python.exe app\test_ui.py
"""
import os
import sys
import threading

# Telemetry-Server-Start unterdrücken
os.environ["IDASH_NO_SERVER"] = "1"

# Patch: threading.Thread so überschreiben dass der Server-Thread nie startet
_real_thread = threading.Thread
class _PatchedThread(_real_thread):
    def start(self):
        pass  # noop — kein Telemetry-Server in diesem Test
threading.Thread = _PatchedThread

sys.path.insert(0, os.path.dirname(__file__))

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import QApplication
from overlay_manager import OverlayManager, QSS_STYLE

app = QApplication(sys.argv)
app.setStyleSheet(QSS_STYLE)

win = OverlayManager()
win.show()

# Nach 300 ms das Standings-Config-Fenster automatisch öffnen
QTimer.singleShot(400, lambda: win._open_overlay_config("standings", "Standings"))

sys.exit(app.exec_())
