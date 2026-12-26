#!/usr/bin/env sh
set -eu

DB_HOST="${POSTGRES_HOST:-postgres}"
DB_PORT="${POSTGRES_PORT:-5432}"
DB_NAME="${POSTGRES_DB:-qa_agent}"
DB_USER="${POSTGRES_USER:-qa}"
DB_PASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is not set}"
MIGRATIONS_DIR="${MIGRATIONS_DIR:-/migrations}"
BACKUP_DIR="${BACKUP_DIR:-}"

export PGPASSWORD="$DB_PASSWORD"

until pg_isready -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" >/dev/null 2>&1; do
  echo "Waiting for Postgres at ${DB_HOST}:${DB_PORT}/${DB_NAME}..."
  sleep 2
done

echo "Postgres is ready."

run_sql() {
  psql -v ON_ERROR_STOP=1 -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" "$@"
}

if ! run_sql -c "select 1" >/dev/null 2>&1; then
  # Versions before 1.0 created the database with this fixed password.
  if PGPASSWORD=qa run_sql -c "select 1" >/dev/null 2>&1; then
    echo "Replacing the default password of the database with the one from .env."
    # psql quotes the value of the variable itself.
    echo "alter role :\"db_user\" with password :'new_password';" \
      | PGPASSWORD=qa run_sql -q -v db_user="$DB_USER" -v new_password="$DB_PASSWORD"
  else
    echo "The database does not accept POSTGRES_PASSWORD from .env. The password is stored in the database itself:" >&2
    echo "restore the .env file that was used when the database was created, see docs/OPERATIONS.md." >&2
    exit 1
  fi
fi

run_sql -q <<'SQL'
create table if not exists schema_migrations (
  version varchar(255) primary key,
  applied_at timestamptz not null default now()
);
SQL

is_applied() {
  [ "$(run_sql -t -A -c "select 1 from schema_migrations where version = '$1' limit 1;")" = "1" ]
}

backup_done=""

# A copy of the data before the first change of an existing database.
backup_once() {
  [ -z "$backup_done" ] || return 0
  backup_done=1
  [ -n "$BACKUP_DIR" ] || return 0
  [ "$(run_sql -t -A -c "select to_regclass('public.tasks') is not null;")" = "t" ] || return 0
  file="$BACKUP_DIR/before-upgrade-$(date -u +%Y%m%dT%H%M%SZ).dump"
  umask 077
  mkdir -p "$BACKUP_DIR"
  echo "Saving a copy of the database to $file"
  trap 'rm -f "$file.part"' EXIT
  pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -Fc -f "$file.part"
  # The person who owns the folder has to read the copy for a restore.
  chown --reference="$BACKUP_DIR" "$file.part"
  mv "$file.part" "$file"
}

apply_file() {
  file_path="$1"
  version="$(basename "$file_path")"

  if is_applied "$version"; then
    echo "Skipping already applied migration: $version"
    return
  fi

  backup_once
  echo "Applying migration: $version"
  # One transaction with its record: a failed migration leaves no trace.
  run_sql -q -1 -f "$file_path" -c "insert into schema_migrations(version) values ('$version');"
}

# Base tables first: the other migrations extend them.
apply_file "$MIGRATIONS_DIR/init.sql"

for file in $(find "$MIGRATIONS_DIR" -maxdepth 2 -type f -name '*.sql' ! -name init.sql | sort); do
  apply_file "$file"
done

echo "All migrations applied."
