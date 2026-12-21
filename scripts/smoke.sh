#!/usr/bin/env bash
# Test the whole stack in a separate project with its own data: start, log in, backup, restore.
export JARVIS_PROJECT=jarvis-smoke JARVIS_PORT="${JARVIS_PORT:-3999}"
TMP="$(mktemp -d)"
export JARVIS_SECRETS="$TMP/secrets" JARVIS_BACKUPS="$TMP/backups"
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
trap 'dc --profile tools down -v --remove-orphans >/dev/null 2>&1; rm -rf "$TMP"' EXIT

URL="http://localhost:$JARVIS_PORT"
PASSWORD="smoke-$(openssl rand -hex 8)"
login() {
  curl -s -o /dev/null -w '%{http_code}' -X POST "$URL/api/v1/session" -H "Origin: $URL" \
    -H 'content-type: application/json' -d "{\"login\":\"owner\",\"password\":\"$1\"}"
}
expect() { [ "$2" = "$3" ] && echo "ok   $1" || { echo "FAIL $1: expected $3, got $2"; dc logs --tail 40; exit 1; }; }
# Not grep -q: it would close the pipe early.
ready() {
  for _ in $(seq 30); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' "$URL/api/v1/health/ready")" = 200 ] && echo 200 && return
    sleep 1
  done
  echo timeout
}

"$ROOT/scripts/start.sh" </dev/null
printf 'owner\n%s\n%s\n' "$PASSWORD" "$PASSWORD" | dc run --rm --no-deps -T api python -m jarvis.create_owner 2>/dev/null >/dev/null

expect "stack is ready" "$(ready)" 200
expect "login works" "$(login "$PASSWORD")" 200
expect "wrong password is refused" "$(login wrong)" 401
expect "only the web port is published" "$(dc ps --format '{{.Ports}}' | grep -c '127.0.0.1:')" 1
expect "postgres has no internet access" \
  "$(dc exec -T postgres sh -c 'wget -q -T 3 -O /dev/null http://1.1.1.1 && echo open || echo closed' 2>/dev/null)" closed

"$ROOT/scripts/backup.sh"
file="$(ls "$JARVIS_BACKUPS"/*.enc)"
expect "backup is encrypted" "$(head -c 8 "$file")" "Salted__"
sql jarvis "UPDATE users SET login = 'someone-else'"
expect "login fails after the change" "$(login "$PASSWORD")" 401
head -c 2000 "$file" >"$TMP/broken.enc"
"$ROOT/scripts/restore.sh" "$TMP/broken.enc" >/dev/null 2>&1 && broken=accepted || broken=refused
expect "a damaged backup is refused" "$broken" refused
expect "and leaves the live data alone" "$(sql jarvis "SELECT login FROM users")" someone-else
"$ROOT/scripts/restore.sh" "$file"
expect "stack is ready after restore" "$(ready)" 200
expect "login works again after restore" "$(login "$PASSWORD")" 200
echo "All checks passed."
