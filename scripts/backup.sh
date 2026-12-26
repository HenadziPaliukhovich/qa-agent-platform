#!/usr/bin/env bash
# Saves a copy of the database to ./backups now, in addition to the daily ones.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose exec -T backup bash /scripts/backup.sh once
