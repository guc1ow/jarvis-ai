# Shared by the other scripts. Not meant to be run directly.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export JARVIS_SECRETS="${JARVIS_SECRETS:-$ROOT/secrets}"
BACKUPS="${JARVIS_BACKUPS:-$ROOT/backups}"

export JARVIS_UID="$(id -u)"

dc() { docker compose -f "$ROOT/infrastructure/compose.yaml" "$@"; }
sql() { dc exec -T postgres psql -U jarvis_owner -d "$1" -v ON_ERROR_STOP=1 -qAtc "$2"; }

# restore_into DATABASE FILE: decrypt a backup into a new, empty database
restore_into() {
  sql postgres "CREATE DATABASE $1" &&
  dc run --rm --no-deps -T crypt -d <"$2" | dc exec -T postgres pg_restore -U jarvis_owner -d "$1" --exit-on-error &&
  [ "$(sql "$1" "SELECT count(*) > 0 FROM schema_migrations")" = t ]
}
