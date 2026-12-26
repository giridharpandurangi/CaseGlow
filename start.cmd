@echo off
rem Double-click to start CaseGlow. The first start sets up its own Python environment here.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Setting up, this takes a minute or two...
    py -3 -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import hid, numpy, dxcam, soundcard, mss, pystray, PIL" >nul 2>&1
if errorlevel 1 (
    echo Installing the packages it needs...
    ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || goto failed
)
start "" ".venv\Scripts\pythonw.exe" app.py --settings
exit /b 0
:failed
echo.
echo Could not finish the setup. Install Python from python.org, then try again.
pause
exit /b 1
