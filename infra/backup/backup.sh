#!/usr/bin/env bash
# backup.sh once | loop | check. Settings: BACKUP_KEEP, BACKUP_INTERVAL_HOURS and the PG* variables.
set -euo pipefail
umask 077

DIR=/backups
KEEP="${BACKUP_KEEP:-14}"
INTERVAL=$(( ${BACKUP_INTERVAL_HOURS:-24} * 3600 ))

log() { printf '{"time":"%s","service":"backup","message":"%s"}\n' "$(date -u +%FT%TZ)" "$1"; }

newest_age() {
  local newest
  newest="$(ls -t "$DIR"/qa-*.dump 2>/dev/null | head -n 1)"
  if [ -z "$newest" ]; then echo 999999999; else echo $(( $(date +%s) - $(stat -c %Y "$newest") )); fi
}

backup() {
  file="$DIR/qa-$(date -u +%Y%m%dT%H%M%SZ).dump"
  # A failed attempt leaves nothing behind: many of them would fill the disk.
  trap 'rm -f "$file.part"' EXIT
  # Under another name until it is complete and readable.
  pg_dump -Fc -f "$file.part"
  pg_restore --list "$file.part" >/dev/null
  # The person who owns the folder has to read the copy for a restore.
  chown --reference="$DIR" "$file.part"
  mv "$file.part" "$file"
  log "saved $(basename "$file"), $(stat -c %s "$file") bytes"
  ls -t "$DIR"/qa-*.dump | tail -n "+$((KEEP + 1))" | xargs -r rm --
}

case "${1:-once}" in
  once) backup ;;
  check) [ "$(newest_age)" -lt $((INTERVAL + 7200)) ] ;;
  loop)
    rm -f "$DIR"/qa-*.part
    while true; do
      if [ "$(newest_age)" -ge "$INTERVAL" ]; then
        # A separate process: `set -e` has no effect inside a function called with ||.
        bash "$0" once || log "BACKUP FAILED, next attempt in 10 minutes"
      fi
      sleep 600 & wait $!
    done ;;
  *) echo "usage: backup.sh once|loop|check" >&2; exit 2 ;;
esac
