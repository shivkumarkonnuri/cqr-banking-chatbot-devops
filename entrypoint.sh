#!/bin/sh
# Runs on every container start (not just "first time") - init_db.py is
# fully idempotent (CREATE TABLE IF NOT EXISTS / ON CONFLICT DO NOTHING
# throughout, see init_db.py's own docstring), so re-running it on every
# boot is safe and means there's no separate manual setup step to forget.
#
# Postgres takes a moment to accept connections on a fresh container, so
# this waits for it first rather than letting init_db.py's own connection
# attempt fail on a cold start.
set -e

# PostgreSQL connection retry configurations
MAX_RETRIES=30
RETRY_INTERVAL=2
RETRY_COUNT=0

echo "Waiting for PostgreSQL..."

until python -c "
import sys, psycopg2
from db import get_connection_string

conn = psycopg2.connect(get_connection_string())
conn.close()
"; do

   RETRY_COUNT=$((RETRY_COUNT + 1))

   if [ "$RETRY_COUNT" -ge "$MAX_RETRIES" ]; then
	   echo "ERROR: PostgreSQL is unavailable after $MAX_RETRIES attempts"
	   exit 1
   fi

   echo "PostgreSQL not ready. $RETRY_COUNT/$MAX_RETRIES..."
   sleep "$RETRY_INTERVAL"

done

echo "PostgreSQL is available."

# Initialize database only in development
if [ "$APP_ENV" = "development" ]; then
    echo "Development environment detected."
    echo "Initializing database..."
    python init_db.py
else
    echo "Production environment detected."
    echo "Skipping development database initialization."
fi

echo "Starting application with Gunicorn"
#exec gunicorn --bind 0.0.0.0:5000 --workers 2 --timeout 180 app:app


exec gunicorn \
    --bind 0.0.0.0:5000 \
    --workers 2 \
    --timeout 180 \
    --access-logfile - \
    --error-logfile - \
    --log-level info \
    app:app
