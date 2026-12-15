#!/usr/bin/env bash
# Disposable Compose project with its own PostgreSQL, no published ports or project .env.
set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
check_dir="$(mktemp -d "${TMPDIR:-/tmp}/rhythm-backup.XXXXXX")"
cd "$check_dir"
export COMPOSE_PROJECT_NAME="$(basename "$check_dir" | tr '[:upper:].' '[:lower:]-')"
export COMPOSE_FILE="$check_dir/compose.yaml"
export POSTGRES_USER=postgres POSTGRES_NAME=source_db
mkdir -p deploy/backup
cp "$repo/Makefile" .
cp "$repo/deploy/backup/restore.sh" deploy/backup/
cat > compose.yaml <<'YAML'
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: postgres
      POSTGRES_DB: source_db
      POSTGRES_PASSWORD: local-test
      BACKUP_RETENTION_DAYS: "1"
    healthcheck:
      test: ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "source_db"]
      interval: 1s
      retries: 45
YAML
cleanup() {
  docker compose down -v
  rm -rf "$check_dir"
}
trap cleanup EXIT
docker compose up -d --wait --wait-timeout 60

sql() {
  docker compose exec -T postgres psql -X -U postgres -d "$1" -v ON_ERROR_STOP=1 -Atq
}
backup() {
  docker compose exec -T -e POSTGRES_NAME="$1" postgres sh -s -- --once < "$repo/deploy/backup/backup.sh"
}
{
  for migration in "$repo"/migrations/*.up.sql; do
    cat "$migration"
    printf '\n'
  done
  cat <<'SQL'
INSERT INTO users (username,email,password_hash) VALUES ('demo','demo@example.org','test');
INSERT INTO tasks (user_id,title,due_at) SELECT id,'Защита проекта',now()+interval '1 day' FROM users;
INSERT INTO events (user_id,title,start_at,end_at) SELECT id,'Защита',now(),now()+interval '1 hour' FROM users;
INSERT INTO reminders (user_id,entity_type,entity_id,remind_at) SELECT user_id,'task',id,due_at FROM tasks;
CREATE DATABASE restored;
SQL
} | sql source_db
snapshot() {
  sql "$1" <<'SQL'
SELECT row_to_json(u),row_to_json(t),row_to_json(e),row_to_json(r)
FROM users u JOIN tasks t ON t.user_id=u.id JOIN events e ON e.user_id=u.id
JOIN reminders r ON r.user_id=u.id AND r.entity_id=t.id;
SQL
}
expected="$(snapshot source_db)"
test -n "$expected"
backup source_db
previous="$(docker compose exec -T postgres ls -A /backups)"
backup source_db
archive="$(docker compose exec -T postgres ls -A /backups)"
test "$archive" != "$previous"
docker compose exec -T postgres cat "/backups/$archive" > valid.sql.gz
if backup missing_database; then
  echo "Backup succeeded for a missing database" >&2
  exit 1
fi
test "$(docker compose exec -T postgres ls -A /backups)" = "$archive"
docker compose exec -T postgres cat "/backups/$archive" | cmp - valid.sql.gz
echo "PASS: rotated after success, failed pg_dump preserved the only archive and left no partial files"

head -c 100 valid.sql.gz > damaged.sql.gz
printf 'CREATE TABLE partial(id int);\n' | gzip > partial.sql.gz
printf 'CREATE TABLE partial(id int);\nSELECT 1/0;\n-- PostgreSQL database dump complete\n' | gzip > invalid.sql.gz
for bad in damaged.sql.gz partial.sql.gz invalid.sql.gz; do
  if make backup-restore file="$bad" RESTORE_DB=restored; then
    echo "Unexpected restore success for $bad" >&2
    exit 1
  fi
  test "$(sql restored <<< "SELECT count(*) FROM pg_tables WHERE schemaname='public'")" = 0
done
echo "PASS: rejected broken gzip, incomplete dump and SQL error without partial writes"
make backup-restore file=valid.sql.gz RESTORE_DB=restored > restore.log
test "$(snapshot restored)" = "$expected"
echo "PASS: restored users, tasks, events, reminders and their relations match the originals"
