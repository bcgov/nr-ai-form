#!/bin/bash
# The backup grants SELECT on every table to "awlc", the read-only role the
# backend connects as. Create it before the restore so those grants apply.
set -Eeo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v awlc_password="${AWLC_PASSWORD:-awlc}" <<'SQL'
CREATE ROLE awlc LOGIN PASSWORD :'awlc_password';
SQL
