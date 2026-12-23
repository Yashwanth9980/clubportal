#!/bin/sh
# Runs every time the web container starts.
set -e

# Wait for PostgreSQL (up to ~60 s).
if [ -n "$POSTGRES_DB" ]; then
  i=0
  until python -c "import psycopg,os; psycopg.connect(dbname=os.environ['POSTGRES_DB'],user=os.environ.get('POSTGRES_USER','portal'),password=os.environ.get('POSTGRES_PASSWORD',''),host=os.environ.get('POSTGRES_HOST','db'),port=os.environ.get('POSTGRES_PORT','5432')).close()" 2>/dev/null; do
    i=$((i+1)); [ $i -gt 30 ] && echo "Database not reachable" && exit 1
    echo "Waiting for database..."; sleep 2
  done
fi

mkdir -p "$DATA_DIR/media"
python manage.py migrate --noinput
python manage.py setup_portal

exec gunicorn config.wsgi:application \
  --bind 0.0.0.0:8000 \
  --workers "${GUNICORN_WORKERS:-3}" \
  --threads 4 \
  --timeout 120 \
  --access-logfile - \
  --forwarded-allow-ips="*"
