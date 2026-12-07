#!/bin/bash
# Update the running app: backup, pull, install dependencies, restart, check.
# Needs passwordless sudo for "systemctl restart fitapp" (see README).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

BACKUP="$(deploy/backup.sh pre-deploy)"
echo "Backup: $BACKUP"

git pull --ff-only
backend/.venv/bin/pip install -q -r backend/requirements.txt
sudo systemctl restart fitapp

# Same host/port as the unit (defaults, then /etc/default/fitapp).
FITAPP_HOST=0.0.0.0; FITAPP_PORT=8501
[ -r /etc/default/fitapp ] && . /etc/default/fitapp
HOST="$FITAPP_HOST"; [ "$HOST" = "0.0.0.0" ] && HOST=127.0.0.1

for _ in $(seq 1 30); do
    if curl -fsS "http://$HOST:$FITAPP_PORT/api/health" >/dev/null 2>&1; then
        echo "OK: app answers on $HOST:$FITAPP_PORT"
        exit 0
    fi
    sleep 1
done
echo "FAILED: no health answer after 30 s. Log:" >&2
journalctl -u fitapp -n 40 --no-pager >&2 || true
echo "Database before this deploy: $BACKUP" >&2
exit 1
