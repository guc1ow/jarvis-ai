#!/usr/bin/env bash
# Replace the live database with a backup. The current database is kept under a new name.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

[ -f "${1:-}" ] || { echo "Usage: scripts/restore.sh backups/jarvis-....dump.enc" >&2; exit 1; }
stamp="$(date -u +%Y%m%d%H%M%S)"
# Restore next to the live database first, so a bad file changes nothing.
if ! restore_into "jarvis_new_$stamp" "$1"; then
  sql postgres "DROP DATABASE IF EXISTS jarvis_new_$stamp"
  echo "This backup cannot be restored. Nothing was changed." >&2
  exit 1
fi
trap 'dc start api worker' EXIT
dc stop api worker
sql postgres "ALTER DATABASE jarvis RENAME TO jarvis_before_$stamp"
sql postgres "ALTER DATABASE jarvis_new_$stamp RENAME TO jarvis"
# Brings an older backup up to the current schema.
dc run --rm --no-deps -T migrate
echo "Restored. The previous database is kept as jarvis_before_$stamp."
