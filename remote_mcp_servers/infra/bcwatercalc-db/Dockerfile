# bcwatercalc database for the BC Agriculture Calculator MCP server: PostGIS with the
# BC Agriculture Water Calculator data, restored from a pg_dump backup on first start.
#
# Built in the tools namespace by the bcwatercalc-db BuildConfig, as a binary build:
# the 1 GB backup is not in git, so build.sh uploads this folder plus the backup.
#
# On first start (empty PVC) the scripts in init/ create the read-only "awlc" role,
# restore the backup (~7 GB once restored) and create the water_demand schema the
# MCP server queries. Later starts reuse the PVC and skip all of that.

# The backup was written by pg_dump 18; pg_restore 17 reads it (the version the
# bcwatercalc project runs locally).
FROM postgis/postgis:17-3.5

COPY bcwatercalc.backup /backup/bcwatercalc.backup

# Replace the image's own init script, which also installs the tiger geocoder and
# topology extensions this database does not use; the restore creates postgis itself.
RUN rm -f /docker-entrypoint-initdb.d/*
COPY init/ /docker-entrypoint-initdb.d/
# A Windows checkout can carry CRLF line endings, which break the shell scripts.
RUN sed -i 's/\r$//' /docker-entrypoint-initdb.d/*.sh \
 && chmod 0755 /docker-entrypoint-initdb.d/*.sh \
 && chmod 0644 /backup/bcwatercalc.backup /docker-entrypoint-initdb.d/*.sql

# The data directory is a subfolder of the PVC mount: a volume root can hold
# lost+found, which initdb refuses. OpenShift runs the container as an arbitrary
# UID; the postgres entrypoint supports that (nss_wrapper) as long as this folder's
# parent is writable, which the PVC's fsGroup makes it.
ENV PGDATA=/var/lib/postgresql/data/pgdata
