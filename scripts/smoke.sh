#!/usr/bin/env bash
# Test the whole stack in a separate project with its own data: start, log in, backup, restore.
export JARVIS_PROJECT=jarvis-smoke JARVIS_PORT="${JARVIS_PORT:-3999}"
# Git Bash on Windows would turn this path inside a container into one on C:.
export MSYS2_ARG_CONV_EXCL=/run
TMP="$(mktemp -d)"
export JARVIS_SECRETS="$TMP/secrets" JARVIS_BACKUPS="$TMP/backups" JARVIS_VAULT="$TMP/vault"
# A fake model and a fake search run inside the worker container.
export LOCAL_MODEL_URL=http://127.0.0.1:1234/v1 PERPLEXITY_URL=http://127.0.0.1:1234
export JARVIS_HERMES=1 HERMES_MODEL_URL=http://worker:1234/v1 HERMES_WEB_BACKEND=searxng HERMES_SEARXNG_URL=http://worker:1234
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
trap 'dc --profile tools --profile hermes down -v --remove-orphans >/dev/null 2>&1; rm -rf "$TMP"' EXIT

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

mkdir -p "$JARVIS_SECRETS"
echo fake >"$JARVIS_SECRETS/perplexity_api_key"
"$ROOT/scripts/start.sh" </dev/null
printf 'owner\n%s\n%s\n' "$PASSWORD" "$PASSWORD" | dc run --rm --no-deps -T api python -m jarvis.create_owner 2>/dev/null >/dev/null

expect "stack is ready" "$(ready)" 200
expect "login works" "$(login "$PASSWORD")" 200
expect "wrong password is refused" "$(login wrong)" 401
expect "only the web port is published" "$(dc ps --format '{{.Ports}}' | grep -c '127.0.0.1:')" 1
expect "postgres has no internet access" \
  "$(dc exec -T postgres sh -c 'wget -q -T 3 -O /dev/null http://1.1.1.1 && echo open || echo closed' 2>/dev/null)" closed

dc exec -d worker python -c "$(cat "$ROOT/scripts/fake_model.py")"
api() { curl -s -b "$TMP/cookies" -H "Origin: $URL" -H "x-csrf-token: ${csrf:-}" -H 'content-type: application/json' "$@"; }
field() { sed -E "s/.*\"$1\":\"([^\"]+)\".*/\1/"; }
csrf="$(api -c "$TMP/cookies" -X POST "$URL/api/v1/session" -d "{\"login\":\"owner\",\"password\":\"$PASSWORD\"}" | field csrf_token)"
chat="$URL/api/v1/conversations/$(api -X POST "$URL/api/v1/conversations" | field id)/messages"
events="$URL$(api -X POST "$chat" -H 'idempotency-key: smoke-test-1' -d '{"text":"hej","model":"local"}' | field events_url)"
# The fake answer takes 4 seconds, so text within 3 seconds proves that nothing on the way holds it back.
expect "answer arrives while it is written" "$(api -N -m 3 "$events" | grep -c '^event: text.delta' | sed 's/^[1-9].*/some/')" some
expect "and ends after a reconnect" "$(api -N -m 20 "$events" | grep -c '"status": "succeeded"')" 1
expect "answer, model and cost are saved" \
  "$(api "$chat" | grep -c '"text":"To jest \*\*testowa\*\* odpowiedź.*"route_reason":"user_override","cost_microusd":0')" 1
events="$URL$(api -X POST "$chat" -H 'idempotency-key: smoke-test-2' -d '{"text":"szukaj","model":"local","research":true}' | field events_url)"
expect "research finishes" "$(api -N -m 30 "$events" | grep -c '"status": "succeeded"')" 1
source="$(api "$chat" | grep -oE '"id":"[^"]+","url":"https://b.example/' | field id)"
expect "a cited source opens" "$(api "$URL/api/v1/sources/$source" | grep -c '"published_on":null.*Tekst drugiej strony')" 1
answer="$(api "$chat" | grep -oE '"id":[0-9]+,"role":"assistant"' | tail -1 | tr -dc 0-9)"
events="$URL$(api -X POST "$URL/api/v1/messages/$answer/remember" | field events_url)"
expect "a note is drafted" "$(api -N -m 30 "$events" | grep -c '"status": "succeeded"')" 1
expect "and is not written yet" "$(find "$JARVIS_VAULT" -name '*.md' | wc -l | tr -d ' ')" 0
note="$(api "$URL/api/v1/approvals")"
api -o /dev/null -X POST "$URL/api/v1/approvals/$(field id <<<"$note")/decision" \
  -d "{\"decision\":\"approve\",\"payload_sha256\":\"$(field payload_sha256 <<<"$note")\"}"
file="$JARVIS_VAULT/03-Research/Testowa notatka.md"
for _ in $(seq 10); do [ -s "$file" ] && break; sleep 1; done
expect "the approved note is in the vault" "$(grep -c 'https://a.example/1' "$file")" 1
expect "and belongs to this user" "$([ -O "$file" ] && echo yes)" yes
# The clip that comes with the speech model, as the web app would send it: 16 kHz.
dc exec -T speech python -c 'import sys, wave, array
r = wave.open("/model/test_wavs/en.wav"); s = array.array("h", r.readframes(r.getnframes())); step = r.getframerate() / 16000
w = wave.open("/tmp/clip.wav", "wb"); w.setparams((1, 2, 16000, 0, "NONE", ""))
w.writeframes(array.array("h", (s[int(i * step)] for i in range(int(len(s) / step)))).tobytes()); w.close()
sys.stdout.buffer.write(open("/tmp/clip.wav", "rb").read())' >"$TMP/clip.wav"
expect "speech becomes text" \
  "$(api -X POST "$URL/api/v1/voice/transcriptions" --data-binary "@$TMP/clip.wav" | grep -c 'what you can do for your country')" 1
expect "the speech container has no internet access" "$(dc exec -T speech python -c '
import socket
try: socket.create_connection(("1.1.1.1", 80), 3); print("open")
except OSError: print("closed")')" closed
# The fake model first asks Hermes for a terminal command, then searches, then answers.
events="$URL$(api -X POST "$chat" -H 'idempotency-key: smoke-test-3' -d '{"text":"zbadaj","model":"local","agent":"hermes"}' | field events_url)"
expect "Hermes does a task, without a terminal" "$(api -N -m 60 "$events" | grep -c '"status": "succeeded"')" 1
expect "and its answer says where it is from" "$(api "$chat" | grep -c '"text":"To jest [^}]*"model":"Hermes · Lokalny')" 1
expect "a made-up link and an answer without an opened page are marked" \
  "$(api "$chat" | grep -c 'Link \[z wyszukiwarki\](https://a.example/1) i zmyślony \[link spoza wyników\].*nie otworzył żadnej strony')" 1
task="$(api -X POST "$chat" -H 'idempotency-key: smoke-test-4' -d '{"text":"zbadaj","model":"local","agent":"hermes"}' | field task_id)"
api -N -m 20 "$URL/api/v1/tasks/$task/events" | grep -m1 -q '^event: text.delta' || true
api -o /dev/null -X POST "$URL/api/v1/tasks/$task/cancel"
expect "a stopped task ends as cancelled" "$(api -N -m 20 "$URL/api/v1/tasks/$task/events" | grep -c '"status": "cancelled"')" 1
run="$(sql jarvis "SELECT external_ref FROM tasks WHERE id = '$task'")"
in_hermes() { dc --profile hermes exec -T hermes "$@"; }
for _ in $(seq 10); do
  state="$(in_hermes sh -c "curl -s -H \"authorization: Bearer \$(cat /run/secrets/hermes_server_key)\" http://127.0.0.1:8642/v1/runs/$run" | sed -E 's/.*"status": ?"([a-z]+)".*/\1/')"
  [ "$state" = cancelled ] && break; sleep 1
done
expect "in Hermes too" "$state" cancelled
expect "the agent does not run as root" "$(in_hermes ps -eo user=,args= | grep 'gateway run --replace' | cut -d' ' -f1 | sort -u)" hermes
expect "Hermes sees its own keys only" \
  "$(in_hermes ls /run/secrets | tr '\n' ' ')" "hermes_anthropic_api_key hermes_openai_api_key hermes_server_key "
expect "and no folder of this computer" "$(in_hermes sh -c 'ls -d /vault /var/run/docker.sock 2>/dev/null | wc -l' | tr -d ' ')" 0
expect "it cannot find the database" "$(in_hermes sh -c 'getent hosts postgres || echo no')" no
expect "and the API cannot find it" "$(dc exec -T api sh -c 'getent hosts hermes || echo no')" no
expect "the API cannot see the vault" "$(dc exec -T api sh -c 'ls /vault 2>/dev/null | wc -l' | tr -d ' ')" 0
expect "the API cannot see the model keys" "$(dc exec -T api ls /run/secrets | tr '\n' ' ')" "db_app_password "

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
