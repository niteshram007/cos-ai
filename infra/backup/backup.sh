#!/bin/sh
# Logical backup of the Chief of Staff database with pg_dump (custom format, compressed).
#   backup.sh            one backup, then exit
#   backup.sh --loop     back up every $BACKUP_INTERVAL_SECONDS (default 3600) forever
# Env: PGHOST PGUSER PGPASSWORD PGDATABASE, BACKUP_DIR (default /backups),
#      BACKUP_RETENTION_DAYS (default 14).
# Backups contain encrypted token caches; the KEK is NOT in the dump (by design), so a restore
# also needs the same KEK (Key Vault key or TOKEN_ENCRYPTION_KEY) — keep them separately.
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
INTERVAL="${BACKUP_INTERVAL_SECONDS:-3600}"

run_once() {
  mkdir -p "$BACKUP_DIR"
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  target="$BACKUP_DIR/cos-$stamp.dump"
  tmp="$target.partial"
  echo "backup: starting $target"
  pg_dump --format=custom --compress=6 --no-owner --no-privileges --file="$tmp"
  # Verify the archive is readable before publishing it.
  pg_restore --list "$tmp" > /dev/null
  mv "$tmp" "$target"
  sha256sum "$target" > "$target.sha256"
  echo "backup: done $(du -h "$target" | cut -f1)"
  find "$BACKUP_DIR" -name 'cos-*.dump*' -type f -mtime "+$RETENTION_DAYS" -print -delete
}

if [ "${1:-}" = "--loop" ]; then
  while true; do
    run_once || echo "backup: FAILED (will retry next interval)" >&2
    sleep "$INTERVAL"
  done
else
  run_once
fi
