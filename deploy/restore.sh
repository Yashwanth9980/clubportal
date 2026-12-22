#!/bin/sh
# Restore a backup made by backup.sh. THIS REPLACES THE CURRENT DATA.
#   ./deploy/restore.sh backups/2027-01-15_0130
set -e
cd "$(dirname "$0")/.."
SRC="$1"
[ -f "$SRC/database.sql.gz" ] || { echo "Usage: $0 backups/<folder>"; exit 1; }
# Check both files are readable before anything is deleted.
gzip -t "$SRC/database.sql.gz" && gzip -t "$SRC/files.tar.gz" || { echo "This backup is damaged. Nothing was changed."; exit 1; }
printf "This will REPLACE the current database and files with %s. Type YES to continue: " "$SRC"
read ans; [ "$ans" = "YES" ] || exit 1
. ./deploy/env.sh
DB_USER="$(env_value POSTGRES_USER portal)"
DB_NAME="$(env_value POSTGRES_DB portal)"
docker compose stop web
docker compose exec -T db psql -U "$DB_USER" -d postgres -c "DROP DATABASE IF EXISTS $DB_NAME;"
docker compose exec -T db psql -U "$DB_USER" -d postgres -c "CREATE DATABASE $DB_NAME;"
gunzip -c "$SRC/database.sql.gz" | docker compose exec -T db psql -q -U "$DB_USER" "$DB_NAME"
rm -rf data/media && tar -xzf "$SRC/files.tar.gz" -C data
docker compose start web
echo "Restore complete."
