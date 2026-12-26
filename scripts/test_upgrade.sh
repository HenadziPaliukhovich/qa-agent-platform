#!/usr/bin/env bash
# Checks that a database of the version before 1.0 (password "qa", no users) keeps its data after the upgrade.
# Uses its own containers and volumes and removes them at the end.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
export COMPOSE_PROJECT_NAME=qa-upgrade-test COMPOSE_FILE=docker-compose.yml POSTGRES_PASSWORD=qa
BACKUP_PATH="$(mktemp -d)"
export BACKUP_PATH
trap 'docker compose down --volumes >/dev/null 2>&1; docker run --rm -v "$BACKUP_PATH:/b" postgres:16 find /b -mindepth 1 -delete; rmdir "$BACKUP_PATH"' EXIT

sql() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -qtA -U qa -d qa_agent "$@"; }

docker compose up -d --wait postgres
{
  echo "create table schema_migrations (version varchar(255) primary key, applied_at timestamptz not null default now());"
  cat infra/postgres/init.sql infra/postgres/001_domain_thin_slice.sql infra/postgres/migrations/001_domains.sql
  echo "insert into schema_migrations (version) values ('init.sql'), ('001_domain_thin_slice.sql'), ('001_domains.sql');"
  cat scripts/test_upgrade.sql
} | sql >/dev/null

export POSTGRES_PASSWORD=a-new-password
docker compose run --rm -T db_migrate
docker compose run --rm -T db_migrate | grep -c "Skipping already applied" >/dev/null

expect() {
  actual="$(sql -c "$2")"
  if [ "$actual" != "$3" ]; then echo "FAILED: $1: expected $3, got $actual" >&2; exit 1; fi
  echo "ok: $1"
}
expect "tasks are kept" "select count(*) from tasks" 2
expect "the result became version 1" "select version || ' ' || (content_json->>'summary') from results" "1 Old summary"
expect "documents are kept and found in both languages" \
  "select count(*) from domain_context_chunks where search_vector @@ to_tsquery('russian', 'вывод | purchases')" 2
expect "tasks can be searched" "select count(*) from tasks where search_vector @@ to_tsquery('simple', 'оплата')" 1
expect "there are no users yet" "select count(*) from users" 0
docker compose run --rm -T --entrypoint bash db_migrate -c 'pg_restore --list /backups/before-upgrade-*.dump >/dev/null'
echo "ok: a copy was saved before the upgrade"
