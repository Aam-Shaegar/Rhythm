#!/bin/sh
set -eu
: "${1:?Usage: make backup-restore file=archive.sql.gz}"
: "${POSTGRES_USER:?POSTGRES_USER is required}"
database="${RESTORE_DB:-${POSTGRES_NAME:?POSTGRES_NAME is required}}"

# Сначала проверяем весь файл. Даже корректный gzip может содержать обрывок SQL.
sql=$(mktemp "${TMPDIR:-/tmp}/rhythm-restore.XXXXXX")
trap 'rm -f "$sql"' EXIT
gzip -dc < "$1" > "$sql"
if ! grep -Fxq -- '-- PostgreSQL database dump complete' "$sql"; then
  echo "Incomplete PostgreSQL dump" >&2
  exit 1
fi

echo "Restoring $1 into database $database..."
docker compose exec -T postgres psql -X -U "$POSTGRES_USER" -d "$database" \
  -v ON_ERROR_STOP=1 --single-transaction -f - < "$sql"
