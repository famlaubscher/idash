@echo off
REM iDash MIT sichtbarer Konsole (Debug). Zeigt alle Logs des Telemetry-Servers.
REM Fuers Rennen weiter start_apexoverlay.bat nutzen (ohne Konsole).
cd /d "%~dp0"

REM Virtuelle Umgebung aktivieren
IF EXIST ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) ELSE IF EXIST "venv\Scripts\activate.bat" (
    call "venv\Scripts\activate.bat"
)

cd app

REM python (NICHT pythonw) im SELBEN Fenster -> Konsole bleibt offen und zeigt Logs
python overlay_manager.py

echo.
echo ==== iDash beendet. Fenster bleibt offen, damit du die Logs lesen kannst. ====
pause
