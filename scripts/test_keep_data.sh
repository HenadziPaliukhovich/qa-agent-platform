#!/usr/bin/env bash
# Checks that keep-postgres-data.sh copies the database again after an interrupted copy, and only then.
# Uses its own containers and volumes and removes them at the end.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
folder="$(mktemp -d)"
export COMPOSE_PROJECT_NAME=qa-keep-test COMPOSE_FILE="$folder/compose.yml"
volume=qa-keep-test_postgres_data
trap 'docker compose down --volumes >/dev/null 2>&1; docker volume rm "$volume" >/dev/null 2>&1; rm -r "$folder"' EXIT
# As before 1.0: the data is in an unnamed volume.
printf 'services:\n  postgres:\n    image: postgres:16\n    command: ["touch", "/var/lib/postgresql/data/PG_VERSION"]\n' >"$COMPOSE_FILE"
docker compose up >/dev/null 2>&1

docker run --rm -v "$volume:/to" postgres:16 touch /to/.copying /to/half
scripts/keep-postgres-data.sh
files="$(docker run --rm -v "$volume:/to" postgres:16 ls -A /to)"
[ "$files" = PG_VERSION ] || { echo "FAILED: the volume holds: $files" >&2; exit 1; }

docker run --rm -v "$volume:/to" postgres:16 touch /to/new
scripts/keep-postgres-data.sh
docker run --rm -v "$volume:/to" postgres:16 test -e /to/new || { echo "FAILED: a finished copy was replaced" >&2; exit 1; }
echo "ok: an interrupted copy is made again"
