#!/usr/bin/env bash
# Earlier versions kept the database in an unnamed volume, which `docker compose down` detaches.
# Copies it to the named volume postgres_data. Does nothing when there is nothing to copy.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

container="$(docker compose ps -aq postgres)"
[ -n "$container" ] || exit 0

project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$container")"
old="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$container")"
new="${project}_postgres_data"
[ "$old" != "$new" ] || exit 0

if docker volume inspect "$new" >/dev/null 2>&1; then
  echo "Volume $new already exists and is used. Volume $old is kept."
  exit 0
fi

echo "Copying the database to volume $new..."
docker stop "$container" >/dev/null
docker volume create \
  --label "com.docker.compose.project=$project" \
  --label "com.docker.compose.volume=postgres_data" \
  "$new" >/dev/null
if ! docker run --rm -v "$old:/from:ro" -v "$new:/to" postgres:16 cp -a /from/. /to/; then
  docker volume rm "$new" >/dev/null
  echo "Copying failed, nothing was changed." >&2
  exit 1
fi
echo "Done. The old volume $old is kept."
