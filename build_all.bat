@echo off
setlocal
cd /d "%~dp0"

echo === iDash Build ===

if exist "venv\Scripts\activate.bat" (
    call "venv\Scripts\activate.bat"
) else (
    echo WARNUNG: venv nicht gefunden.
)

pyinstaller --version >nul 2>&1
if errorlevel 1 (
    echo FEHLER: PyInstaller fehlt. Installieren mit: pip install pyinstaller
    goto :fail
)

REM Die Versionsnummer steht nur in app\_version.py.
set "VER="
for /f "usebackq delims=" %%v in (`python -c "import sys; sys.path.insert(0, 'app'); import _version; print(_version.__version__)"`) do set "VER=%%v"
if not defined VER (
    echo FEHLER: Version aus app\_version.py nicht lesbar.
    goto :fail
)
echo Version %VER%

echo.
echo Baue den Programmordner dist\iDash ...
pyinstaller --noconfirm --clean --windowed --name iDash --distpath dist ^
    --icon "app\idash_logo.ico" ^
    --hidden-import PyQt5.QtWebEngineWidgets --hidden-import PyQt5.QtWebEngineCore ^
    --hidden-import PyQt5.QtWebChannel --hidden-import PyQt5.QtNetwork ^
    --hidden-import irsdk --hidden-import websockets --hidden-import asyncio ^
    --add-data "overlays;overlays" ^
    --add-data "app\idash_logo.png;app" --add-data "app\idash_logo.ico;app" ^
    app\overlay_manager.py
if errorlevel 1 goto :fail

REM Release-Paket fuer den Updater: der Ordner iDash\ als ZIP. Der Name ist
REM fest (app\self_update.py sucht genau danach); Lite heisst iDash-Lite-...
set "ED="
for /f "usebackq delims=" %%e in (`python -c "import sys; sys.path.insert(0, 'app'); import _edition; print('Lite-' if _edition.EDITION == 'lite' else '-')"`) do set "ED=%%e"
if "%ED%"=="-" set "ED="
set "PKG=dist\iDash-%ED%%VER%-win64"

echo.
echo Packe %PKG%.zip ...
if exist "%PKG%.zip" del "%PKG%.zip"
python -c "import shutil, sys; shutil.make_archive(sys.argv[1], 'zip', 'dist', 'iDash')" "%PKG%"
if errorlevel 1 goto :fail
python -c "import hashlib, sys; print('SHA-256', hashlib.sha256(open(sys.argv[1], 'rb').read()).hexdigest())" "%PKG%.zip"

echo.
echo === Fertig ^(Version %VER%^) ===
echo Programmordner: dist\iDash\
echo Release-Paket:  %PKG%.zip
echo Veroeffentlichen: auf GitHub ein Release mit dem Tag v%VER% anlegen und
echo das Paket anhaengen - installierte iDash finden es dann von selbst.
endlocal
exit /b 0

:fail
echo Build fehlgeschlagen.
endlocal
exit /b 1
