#!/bin/sh
# Ежедневный бэкап Postgres (ТЗ R.5: не реже 1 раза в сутки).
# Хранит последние $BACKUP_RETENTION_DAYS архивов в /backups (volume backup_data).
set -eu
: "${POSTGRES_USER:?POSTGRES_USER is required}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
: "${POSTGRES_NAME:?POSTGRES_NAME is required}"

retention="${BACKUP_RETENTION_DAYS:-7}"
case "$retention" in
  0*|*[!0-9]*) echo "BACKUP_RETENTION_DAYS must be a positive integer" >&2; exit 1 ;;
esac
mkdir -p /backups
export PGPASSWORD="$POSTGRES_PASSWORD"

while true; do
  start=$(date +%s)
  pending=$(mktemp "/backups/.rhytm-$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
  trap 'rm -f "$pending"' EXIT
  archive="/backups/${pending##*/.}.sql.gz"
  # PostgreSQL 16 сжимает SQL сам. Код выхода относится к pg_dump.
  if pg_dump -h postgres -U "$POSTGRES_USER" -d "$POSTGRES_NAME" -Z gzip > "$pending" &&
     gzip -t "$pending" && mv "$pending" "$archive"; then
    echo "backup ok: $archive"
    # Даже при совпадении времени двух запусков сохраняем только что созданную копию.
    ls -1t /backups/rhytm-*.sql.gz | grep -Fxv "$archive" | tail -n "+$retention" | xargs -r rm -f
    if [ "${1:-}" = --once ]; then exit 0; fi
    delay=$((start + 86400 - $(date +%s)))
    if [ "$delay" -gt 0 ]; then sleep "$delay"; fi
  else
    echo "backup FAILED" >&2
    rm -f "$pending"
    if [ "${1:-}" = --once ]; then exit 1; fi
    sleep 3600
  fi
done
