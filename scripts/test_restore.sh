#!/usr/bin/env bash
# Checks backup.sh and restore.sh on the running stack: a domain created after the copy is gone, everything else is back.
# For test stacks: what other people do meanwhile is lost.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
sql() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -qtA -U qa -d qa_agent -c "$1"; }
count() { sql "select (select count(*) from tasks) || ' tasks, ' || (select count(*) from results) || ' results, ' || (select count(*) from users) || ' users'"; }

before="$(count)"
./scripts/backup.sh
copy="$(ls -t "${BACKUP_PATH:-backups}"/qa-*.dump | head -n 1)"
if docker compose exec -T -e PGPASSWORD=wrong backup bash /scripts/backup.sh once 2>/dev/null; then echo "FAILED: a copy without access" >&2; exit 1; fi
[ -z "$(docker compose exec -T backup find /backups -name '*.part')" ] || { echo "FAILED: a failed copy left a file" >&2; exit 1; }
sql "insert into domains (domain_id, name, slug) values (gen_random_uuid(), 'Later', 'later-$RANDOM')"

./scripts/restore.sh "$copy" --yes

[ "$(sql "select count(*) from domains where name = 'Later'")" = 0 ] || { echo "FAILED: the later domain is still there" >&2; exit 1; }
[ "$(count)" = "$before" ] || { echo "FAILED: $before became $(count)" >&2; exit 1; }
docker compose up -d --no-recreate --wait qa_task_api qa_orchestrator
echo "ok: restored $before"
