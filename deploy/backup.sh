#!/bin/sh
# Nightly backup of the database and all uploaded files.
# Run from the project folder. Schedule with cron (see README):
#   30 1 * * *  cd /opt/clubportal && ./deploy/backup.sh >> data/backup.log 2>&1
#
# Optional: set BACKUP_COPY_TO to a second disk / USB drive / mounted network folder,
#   e.g.  BACKUP_COPY_TO=/mnt/backupdisk ./deploy/backup.sh
set -e
cd "$(dirname "$0")/.."
KEEP_DAYS="${KEEP_DAYS:-30}"
STAMP="$(date +%Y-%m-%d_%H%M)"
DEST="backups/$STAMP"
mkdir -p "$DEST"

. ./.env 2>/dev/null || true
docker compose exec -T db pg_dump -U "${POSTGRES_USER:-portal}" "${POSTGRES_DB:-portal}" | gzip > "$DEST/database.sql.gz"
tar -czf "$DEST/files.tar.gz" -C data media
cp .env "$DEST/env.backup"

# Delete backups older than KEEP_DAYS
find backups -mindepth 1 -maxdepth 1 -type d -mtime +"$KEEP_DAYS" -exec rm -rf {} +

if [ -n "$BACKUP_COPY_TO" ]; then
  mkdir -p "$BACKUP_COPY_TO/clubportal-backups"
  cp -r "$DEST" "$BACKUP_COPY_TO/clubportal-backups/"
fi
echo "$(date) backup OK -> $DEST ($(du -sh "$DEST" | cut -f1))"
