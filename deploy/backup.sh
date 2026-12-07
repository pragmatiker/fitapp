#!/bin/bash
# Consistent copy of the SQLite database (safe while the app runs), checked and gzipped.
# Usage: backup.sh [label]      label ends up in the file name, e.g. "pre-deploy"
# Env:   FITAPP_DB (default backend/data/fitapp.db), BACKUP_DIR (default ~/fitapp-backups), KEEP (default 14)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DB="${FITAPP_DB:-$ROOT/backend/data/fitapp.db}"
DIR="${BACKUP_DIR:-$HOME/fitapp-backups}"
KEEP="${KEEP:-14}"
LABEL="${1:+-$1}"
PY="$ROOT/backend/.venv/bin/python"; [ -x "$PY" ] || PY=python3

[ -f "$DB" ] || { echo "no database at $DB" >&2; exit 1; }
mkdir -p "$DIR"
OUT="$DIR/fitapp-$(date +%Y%m%d-%H%M%S)$LABEL.db"

"$PY" - "$DB" "$OUT" <<'PY'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
src.close(); dst.close()
if ok != "ok":
    sys.exit(f"integrity check failed: {ok}")
PY
gzip "$OUT"
echo "$OUT.gz"

# Keep the newest $KEEP backups (daily and pre-deploy ones together).
ls -1t "$DIR"/fitapp-*.db.gz 2>/dev/null | tail -n +$((KEEP + 1)) | xargs -r rm --
