@echo off
REM iRacing Performance-Monitor: wartet auf iRacing, loggt CPU/GPU/RAM/Prozesse +
REM iRacing-Kanaele (FPS, CpuUsageFG/BG, GpuUsage) und schreibt beim Beenden
REM (Ctrl+C oder iRacing zu) einen Report nach app\perf_reports\.
REM Parameter werden durchgereicht, z.B.:  start_perfmon.bat --any --duration 300
cd /d "%~dp0"
REM Bewusst KEIN activate.bat: das venv wurde von C:\Dev kopiert und activate
REM zeigte auf das alte venv (Python 3.12 ohne pynvml). Direkt den Interpreter
REM dieses Ordners nehmen.
set "PY=%~dp0venv\Scripts\python.exe"
IF NOT EXIST "%PY%" set "PY=%~dp0.venv\Scripts\python.exe"
IF NOT EXIST "%PY%" set "PY=python"
cd app
"%PY%" perf_monitor.py --log auto %*
echo.
echo ==== Monitor beendet. Report liegt in app\perf_reports\ ====
pause
