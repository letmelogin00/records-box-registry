@echo off
rem Records Box Registry - offline / personal use on Windows.
rem Double-click to start. Close this window to stop the app.
setlocal
cd /d "%~dp0"
set REGISTRY_QR_MODE=text

rem First run only: make .venv and install. (Kept out of an "if ( )" block,
rem because cmd expands %PYTHON% for the whole block before :findpython sets it.)
rem Also re-runs the install if an earlier first run stopped half-way.
if exist ".venv\Scripts\python.exe" ".venv\Scripts\python.exe" -c "import django, segno, openpyxl" >nul 2>&1 && goto :ready
echo First run: setting up. This needs internet ONE time only...
if exist ".venv\Scripts\python.exe" goto :install
call :findpython || goto :nopython
echo Using: %PYTHON%
%PYTHON% -m venv .venv || goto :error

:install
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements-offline.txt || goto :error

:ready

".venv\Scripts\python.exe" manage.py migrate -v 0 || goto :error
".venv\Scripts\python.exe" manage.py setup_roles >nul || goto :error
".venv\Scripts\python.exe" manage.py ensure_superuser || goto :error
".venv\Scripts\python.exe" manage.py backup_db --keep 30 || goto :error

echo.
echo Records Box Registry is running at http://127.0.0.1:8000/
echo Only this computer can open it. Close this window to stop.
echo.
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000/"
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8000 --noreload
goto :eof

:findpython
rem The python.org installer adds "py"; Microsoft Store Python and some installs only have "python".
rem "python" can also be a Windows shortcut that only opens the Store, so check it really runs.
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && (set "PYTHON=py -3" & exit /b 0)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && (set "PYTHON=python" & exit /b 0)
python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && (set "PYTHON=python3" & exit /b 0)
exit /b 1

:nopython
echo.
echo Python 3.10 or newer was not found on this computer.
echo 1. Download it from https://www.python.org/downloads/
echo 2. In the installer, tick "Add python.exe to PATH", then click Install Now.
echo 3. Close this window and double-click start-offline.bat again.
pause
exit /b 1

:error
echo.
echo Something went wrong (see the message above).
echo If Python is missing, install it from python.org and tick "Add python.exe to PATH".
pause
exit /b 1
