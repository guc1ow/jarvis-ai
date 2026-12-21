#!/usr/bin/env bash
# Write an encrypted database backup, prove that it restores, and keep the newest 14.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

mkdir -p "$BACKUPS"
chmod 700 "$BACKUPS"
file="$BACKUPS/jarvis-$(date -u +%Y%m%dT%H%M%SZ).dump.enc"
check="jarvis_check_$$"
trap 'rm -f "$file.part"; sql postgres "DROP DATABASE IF EXISTS $check" || true' EXIT

dc exec -T postgres pg_dump -U jarvis_owner -Fc jarvis | dc run --rm --no-deps -T crypt -salt >"$file.part"
restore_into "$check" "$file.part"
mv "$file.part" "$file"

find "$BACKUPS" -maxdepth 1 -name 'jarvis-*.dump.enc' | sort -r | tail -n +15 | while read -r old; do rm -- "$old"; done
echo "Backup written and test-restored: $file"
