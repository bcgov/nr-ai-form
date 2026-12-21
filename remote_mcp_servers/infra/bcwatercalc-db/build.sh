#!/usr/bin/env bash
# Build the bcwatercalc-db image in the tools namespace: uploads this folder's
# Dockerfile and init/ scripts plus the pg_dump backup as a binary build, which
# pushes <tools-namespace>/bcwatercalc-db:dev.
#
# Usage:  ./build.sh <tools-namespace> <path-to-bcwatercalc.backup>
#   e.g.  ./build.sh 1dca6b-tools ~/Downloads/bcwatercalc_postgres11.7_2026.09.15.backup
#
# Needs `oc login` first. The upload is ~1 GB.
set -euo pipefail

if [ $# -ne 2 ]; then
  sed -n '2,9p' "$0" >&2
  exit 2
fi
namespace=$1
backup=$2
[ -f "$backup" ] || { echo "No backup file at $backup" >&2; exit 1; }

here=$(cd "$(dirname "$0")" && pwd)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT

cp "$here/Dockerfile" "$stage/"
cp -R "$here/init" "$stage/"
echo "Staging the backup ($(du -h "$backup" | cut -f1))..."
cp "$backup" "$stage/bcwatercalc.backup"

oc start-build bcwatercalc-db -n "$namespace" --from-dir="$stage" --follow --wait
