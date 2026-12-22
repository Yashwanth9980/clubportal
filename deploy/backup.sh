#!/bin/sh
# Nightly backup of the database and all uploaded files.
# Run from the project folder. Schedule with cron (see README):
#   30 1 * * *  cd /opt/clubportal && ./deploy/backup.sh >> data/backup.log 2>&1
#
# Optional: set BACKUP_COPY_TO to a second disk / USB drive / mounted network folder,
#   e.g.  BACKUP_COPY_TO=/mnt/backupdisk ./deploy/backup.sh
#
# Any failure prints "backup FAILED", exits with an error, and leaves old backups alone.
set -e
cd "$(dirname "$0")/.."
. ./deploy/env.sh
KEEP_DAYS="${KEEP_DAYS:-30}"
STAMP="$(date +%Y-%m-%d_%H%M)"
DEST="backups/$STAMP"
PARTIAL="$DEST.partial"

finish() {
  code=$?
  [ "$code" -eq 0 ] && return
  rm -rf "$PARTIAL"
  echo "$(date) backup FAILED (see the error above). Older backups were kept." >&2
}
trap finish EXIT
trap 'exit 1' HUP INT TERM

mkdir -p backups
mkdir "$PARTIAL"

# Dump to a plain file first: in "pg_dump | gzip" a failed dump would go unnoticed.
docker compose exec -T db pg_dump -U "$(env_value POSTGRES_USER portal)" "$(env_value POSTGRES_DB portal)" > "$PARTIAL/database.sql"
[ -s "$PARTIAL/database.sql" ] || { echo "The database dump is empty." >&2; exit 1; }
gzip "$PARTIAL/database.sql"
tar -czf "$PARTIAL/files.tar.gz" -C data media
cp .env "$PARTIAL/env.backup"
mv "$PARTIAL" "$DEST"

if [ -n "$BACKUP_COPY_TO" ]; then
  mkdir -p "$BACKUP_COPY_TO/clubportal-backups"
  cp -r "$DEST" "$BACKUP_COPY_TO/clubportal-backups/"
fi

# Only reached when everything above worked: delete backups older than KEEP_DAYS
find backups -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +
echo "$(date) backup OK -> $DEST ($(du -sh "$DEST" | cut -f1))"
