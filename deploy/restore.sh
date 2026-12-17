#!/bin/sh
# Restore a backup made by backup.sh. THIS REPLACES THE CURRENT DATA.
#   ./deploy/restore.sh backups/2027-01-15_0130
set -e
cd "$(dirname "$0")/.."
SRC="$1"
[ -f "$SRC/database.sql.gz" ] || { echo "Usage: $0 backups/<folder>"; exit 1; }
printf "This will REPLACE the current database and files with %s. Type YES to continue: " "$SRC"
read ans; [ "$ans" = "YES" ] || exit 1
. ./.env 2>/dev/null || true
docker compose stop web
docker compose exec -T db psql -U "${POSTGRES_USER:-portal}" -d postgres -c "DROP DATABASE IF EXISTS ${POSTGRES_DB:-portal};"
docker compose exec -T db psql -U "${POSTGRES_USER:-portal}" -d postgres -c "CREATE DATABASE ${POSTGRES_DB:-portal};"
gunzip -c "$SRC/database.sql.gz" | docker compose exec -T db psql -q -U "${POSTGRES_USER:-portal}" "${POSTGRES_DB:-portal}"
rm -rf data/media && tar -xzf "$SRC/files.tar.gz" -C data
docker compose start web
echo "Restore complete."
