@echo off
rem Records Box Registry - offline / personal use on Windows.
rem Double-click to start. Close this window to stop the app.
setlocal
cd /d "%~dp0"
set REGISTRY_QR_MODE=text

if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up. This needs internet ONE time only...
  py -3 -m venv .venv || goto :error
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements-offline.txt || goto :error
)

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

:error
echo.
echo Something went wrong (see the message above).
echo If Python is missing, install it from python.org and tick "Add python.exe to PATH".
pause
exit /b 1
