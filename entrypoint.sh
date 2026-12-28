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

echo "Waiting for PostgreSQL..."
until python -c "
import sys, psycopg2
from db import get_connection_string
try:
    psycopg2.connect(get_connection_string()).close()
except psycopg2.OperationalError:
    sys.exit(1)
"; do
  sleep 1
done
echo "PostgreSQL is up."

echo "Running init_db.py..."
python init_db.py

echo "Starting app..."
exec python app.py
