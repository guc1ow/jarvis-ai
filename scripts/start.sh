#!/usr/bin/env bash
# Start JARVIS. The first run creates the secrets and asks for the owner login.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and try again." >&2; exit 1; }

mkdir -p "$JARVIS_SECRETS"
chmod 700 "$JARVIS_SECRETS"
for name in db_owner_password db_app_password backup_key; do
  file="$JARVIS_SECRETS/$name"
  # Readable for the container user. The folder itself is closed to other users.
  [ -s "$file" ] || { openssl rand -hex 32 >"$file"; chmod 644 "$file"; }
done

dc build
dc up -d --wait api worker web
if [ -t 0 ]; then dc run --rm --no-deps api python -m jarvis.create_owner; fi
echo "JARVIS is ready: ${JARVIS_ORIGIN:-http://localhost:${JARVIS_PORT:-3000}}"
