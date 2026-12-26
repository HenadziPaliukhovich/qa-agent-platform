#!/usr/bin/env bash
# Shows the state of the containers, whether tasks can be accepted, and the newest backup.
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

docker compose ps --all --format 'table {{.Service}}\t{{.Status}}'
echo
echo "Console: $(docker compose exec -T qa_task_api python -m backend.shared.healthcheck 8001 /ready 2>&1 && echo ready)"
echo "Newest backup: $(docker compose exec -T backup sh -c 'ls -t /backups/*.dump 2>/dev/null | head -n 1')"
