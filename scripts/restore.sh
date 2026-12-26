#!/usr/bin/env bash
# Replaces the database with a copy: ./scripts/restore.sh backups/qa-20260101T000000Z.dump
# The current state is saved first. A copy of an older version is migrated to this version.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

file="${1:-}"
if [ ! -f "$file" ]; then
  echo "Usage: ./scripts/restore.sh FILE. Copies:" >&2
  folder="$(sed -n 's/^BACKUP_PATH=//p' .env 2>/dev/null | tail -n 1)"
  ls -1t "${folder:-./backups}"/*.dump >&2 2>/dev/null || echo "none in ${folder:-./backups}" >&2
  exit 2
fi
if [ "${2:-}" != "--yes" ]; then
  read -r -p "Replace all current data with $file? Type yes: " answer
  [ "$answer" = "yes" ] || exit 1
fi

services=(qa_task_api qa_orchestrator qa_rag_service qa_result_service)
docker compose up -d --wait postgres

echo "Checking the copy..."
docker compose exec -T postgres sh -c 'cat >/tmp/restore.dump && pg_restore --list /tmp/restore.dump >/dev/null' <"$file"

echo "Saving the current state..."
docker compose run --rm -T --entrypoint bash backup /scripts/backup.sh once

echo "Restoring..."
docker compose stop "${services[@]}"
# Everything or nothing: an error keeps the current database.
docker compose exec -T postgres sh -c '
  psql -q -v ON_ERROR_STOP=1 -U qa -d postgres -c "drop database if exists qa_restore" -c "drop database if exists qa_old" -c "create database qa_restore" &&
  pg_restore -U qa -d qa_restore --no-owner --exit-on-error /tmp/restore.dump &&
  psql -q -v ON_ERROR_STOP=1 -U qa -d postgres \
    -c "select pg_terminate_backend(pid) from pg_stat_activity where datname = '"'qa_agent'"'" \
    -c "begin; alter database qa_agent rename to qa_old; alter database qa_restore rename to qa_agent; commit" >/dev/null
  code=$?; [ $code != 0 ] || psql -q -U qa -d postgres -c "drop database if exists qa_old"; rm -f /tmp/restore.dump; exit $code' || {
  echo "The restore failed, the current data is unchanged." >&2
  docker compose start "${services[@]}"
  exit 1
}
docker compose up -d db_migrate
docker compose wait db_migrate >/dev/null || true
# Sessions of the copy may belong to people who have logged out or lost access since then.
docker compose exec -T postgres psql -q -U qa -d qa_agent -c "delete from sessions"
docker compose up -d
echo "Done. Users, passwords and data are now those of $file."
