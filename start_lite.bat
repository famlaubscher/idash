@echo off
cd /d "%~dp0"

REM Lite-Edition zum Testen: gleiche App, IDASH_EDITION uebersteuert den
REM eingebackenen Wert aus app\_edition.py (siehe app\edition.py).
set IDASH_EDITION=lite

REM Virtuelle Umgebung aktivieren
IF EXIST ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) ELSE IF EXIST "venv\Scripts\activate.bat" (
    call "venv\Scripts\activate.bat"
)

cd app

REM Overlay-Manager startet den Telemetry-Server intern als Thread
start "iDash Lite" pythonw overlay_manager.py
