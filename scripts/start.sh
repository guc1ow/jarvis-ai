#!/usr/bin/env bash
# Start JARVIS. The first run creates the secrets and asks for the owner login.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

command -v docker >/dev/null || { echo "Docker is not installed. Get Docker Desktop: https://www.docker.com/products/docker-desktop/" >&2; exit 1; }
docker info >/dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop and try again." >&2; exit 1; }

mkdir -p "$JARVIS_SECRETS"
chmod 700 "$JARVIS_SECRETS"
for name in db_owner_password db_app_password backup_key hermes_server_key; do
  file="$JARVIS_SECRETS/$name"
  # Without tr, openssl on Windows ends the line with a carriage return, which becomes part of the secret.
  [ -s "$file" ] || openssl rand -hex 32 | tr -d '\r\n' >"$file"
done
# Paste your keys into these files. An empty file means the provider is off.
touch "$JARVIS_SECRETS"/{anthropic,openai,perplexity,hermes_anthropic,hermes_openai}_api_key
# Readable for the container user. The folder itself is closed to other users.
chmod 644 "$JARVIS_SECRETS"/*

# The Obsidian vault. JARVIS_VAULT chooses the folder, and the choice is remembered.
env_file="$ROOT/infrastructure/.env"
if [ -n "${JARVIS_VAULT:-}" ] || ! grep -qs '^JARVIS_VAULT=' "$env_file"; then
  JARVIS_VAULT="${JARVIS_VAULT:-$HOME/JARVIS-VAULT}"
  mkdir -p "$JARVIS_VAULT"
  JARVIS_VAULT="$(cd "$JARVIS_VAULT" && pwd)"
  # Git Bash on Windows says /c/Users, which Docker does not understand in the .env file.
  if command -v cygpath >/dev/null; then JARVIS_VAULT="$(cygpath -m "$JARVIS_VAULT")"; fi
  export JARVIS_VAULT
  case "$JARVIS_VAULT" in *\'*) echo "The vault path cannot contain an apostrophe." >&2; exit 1 ;; esac
  # A test project brings its own vault every time.
  [ -n "${JARVIS_PROJECT:-}" ] || printf "JARVIS_VAULT='%s'\nJARVIS_UID=%s\n" "$JARVIS_VAULT" "$JARVIS_UID" >"$env_file"
fi

# Hermes is optional: JARVIS_HERMES=1 turns it on, JARVIS_HERMES=0 off, and the choice is remembered too.
JARVIS_HERMES="${JARVIS_HERMES-$(sed -n 's/^JARVIS_HERMES=//p' "$env_file" 2>/dev/null)}"
[ "$JARVIS_HERMES" = 1 ] || JARVIS_HERMES=
export JARVIS_HERMES
if [ -z "${JARVIS_PROJECT:-}" ]; then
  rest="$(grep -v '^JARVIS_HERMES=' "$env_file")"
  printf '%s\nJARVIS_HERMES=%s\n' "$rest" "$JARVIS_HERMES" >"$env_file"
fi

dc build api web
dc up -d --wait api web
# A new container, so it reads the current keys.
dc up -d --wait --no-deps --force-recreate worker
# The first time this downloads a speech model of 490 MB. JARVIS works without it, only not by voice.
{ dc build speech && dc up -d --wait speech; } || echo "Voice is off: the speech container did not start. See the message above." >&2
if [ -n "$JARVIS_HERMES" ]; then
  # The first time this downloads about 1.5 GB. A new container, so it reads the current keys.
  dc up -d --wait --force-recreate hermes || echo "Hermes is off: its container did not start. See the message above." >&2
else
  dc --profile hermes stop hermes
fi
if [ -t 0 ]; then dc run --rm --no-deps api python -m jarvis.create_owner; fi
echo "Notes go to: ${JARVIS_VAULT:-$(sed -n "s/^JARVIS_VAULT='\(.*\)'$/\1/p" "$env_file")}"
echo "JARVIS is ready: ${JARVIS_ORIGIN:-http://localhost:${JARVIS_PORT:-3000}}"
