#!/usr/bin/env bash
# Records Box Registry - offline / personal use on macOS or Linux.
# Run: ./start-offline.sh   (Ctrl+C to stop)
set -euo pipefail
cd "$(dirname "$0")"
export REGISTRY_QR_MODE=text

if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up. This needs internet ONE time only..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements-offline.txt
fi

.venv/bin/python manage.py migrate -v 0
.venv/bin/python manage.py setup_roles >/dev/null
.venv/bin/python manage.py ensure_superuser
.venv/bin/python manage.py backup_db --keep 30

echo
echo "Records Box Registry is running at http://127.0.0.1:8000/"
echo "Only this computer can open it. Press Ctrl+C to stop."
echo
( sleep 3; { command -v open >/dev/null && open http://127.0.0.1:8000/; } || { command -v xdg-open >/dev/null && xdg-open http://127.0.0.1:8000/; } || true ) >/dev/null 2>&1 &
exec .venv/bin/python manage.py runserver 127.0.0.1:8000 --noreload
