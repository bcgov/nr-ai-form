#!/bin/bash
# Restores the bcwatercalc pg_dump backup. Runs only when the data volume is
# empty; the dump itself creates the postgis extension.
set -Eeo pipefail

BACKUP_FILE=/backup/bcwatercalc.backup

if [ ! -f "$BACKUP_FILE" ]; then
  echo "ERROR: no backup file at $BACKUP_FILE." >&2
  echo "Set BCWATERCALC_BACKUP in .env to the path of the .backup file." >&2
  exit 1
fi

echo "Restoring $BACKUP_FILE into $POSTGRES_DB..."
pg_restore --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --jobs 4 --exit-on-error --no-password "$BACKUP_FILE"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -c "VACUUM ANALYZE;"
echo "Restore complete."
