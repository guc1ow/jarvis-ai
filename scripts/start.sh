#!/usr/bin/env bash
# Start JARVIS. The first run creates the secrets and asks for the owner login.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and try again." >&2; exit 1; }

mkdir -p "$JARVIS_SECRETS"
chmod 700 "$JARVIS_SECRETS"
for name in db_owner_password db_app_password backup_key; do
  file="$JARVIS_SECRETS/$name"
  [ -s "$file" ] || openssl rand -hex 32 >"$file"
done
# Paste your model keys into these files. An empty file means the provider is off.
touch "$JARVIS_SECRETS/anthropic_api_key" "$JARVIS_SECRETS/openai_api_key"
# Readable for the container user. The folder itself is closed to other users.
chmod 644 "$JARVIS_SECRETS"/*

dc build
dc up -d --wait api web
# A new container, so it reads the current keys.
dc up -d --wait --no-deps --force-recreate worker
if [ -t 0 ]; then dc run --rm --no-deps api python -m jarvis.create_owner; fi
echo "JARVIS is ready: ${JARVIS_ORIGIN:-http://localhost:${JARVIS_PORT:-3000}}"
