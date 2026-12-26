#!/usr/bin/env bash
# Creates .env with random secrets, or adds the missing ones to an existing .env. Never changes a value.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
umask 077

random() { LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c "$1" || true; }

add() {
  if ! grep -Eq "^$1=.+" .env; then
    printf '%s=%s\n' "$1" "$2" >>.env
    echo "Added $1 to .env"
  fi
}

[ -f .env ] || cp .env.example .env
# The last line may have no line break.
[ -z "$(tail -c 1 .env)" ] || echo >>.env
chmod 600 .env
add POSTGRES_PASSWORD "$(random 32)"
add ADMIN_PASSWORD "$(random 16)"

# Made here, because Docker would create the folder for root, and its copies could not be read for a restore.
mkdir -p "$(sed -n 's/^BACKUP_PATH=//p' .env | tail -n 1 | grep . || echo ./backups)"
