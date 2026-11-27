#!/bin/sh
# Restore a backup made by backup.sh into a database.
#   restore.sh /backups/cos-20261127T010000Z.dump [target_db]
# Restores into $2 (default: $PGDATABASE). The target should be EMPTY (a fresh database);
# restoring over a live database is refused unless FORCE=1.
# After restoring: start the API, then run `python -m app.cli verify-audit-chain`.
set -eu

dump="${1:?usage: restore.sh <file.dump> [target_db]}"
target="${2:-${PGDATABASE:?set PGDATABASE or pass target_db}}"

if [ -f "$dump.sha256" ]; then
  (cd "$(dirname "$dump")" && sha256sum -c "$(basename "$dump").sha256")
fi

tables="$(psql -d "$target" -Atc "select count(*) from information_schema.tables where table_schema='public'")"
if [ "$tables" != "0" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "restore: database '$target' is not empty ($tables tables). Use a fresh database or FORCE=1." >&2
  exit 1
fi

clean=""
[ "${FORCE:-0}" = "1" ] && clean="--clean --if-exists"
psql -d "$target" -c "CREATE EXTENSION IF NOT EXISTS vector"
# shellcheck disable=SC2086  # $clean is intentionally split into two flags
pg_restore --dbname="$target" --no-owner --no-privileges --exit-on-error $clean "$dump"
echo "restore: done. Row counts:"
psql -d "$target" -Atc "select 'source_items', count(*) from source_items union all select 'audit_log', count(*) from audit_log union all select 'principals', count(*) from principals"
