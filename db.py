"""
PostgreSQL data-layer shim.

Replaces the old MS Access (pyodbc) shim. This module exists so the rest
of the codebase — app.py, init_db.py, email_channel.py, smoke_test.py —
barely had to change: they were already written against a small
sqlite3-like surface (conn.execute(sql, params).fetchall()/.fetchone(),
dict-style rows, .lastrowid), and this module reproduces that same
surface on top of psycopg2 instead of pyodbc.

Every existing call site writes SQL in the old Access/sqlite dialect:
  - identifiers wrapped in [square brackets]     -> "double quoted" in PG
  - "?" positional placeholders                  -> "%s" in PG
  - "SELECT TOP n ..."  (Access, no LIMIT clause) -> "... LIMIT n" in PG
_translate_sql() below rewrites each query through these three
substitutions before it ever reaches psycopg2, so none of the calling
code needed to be rewritten query-by-query.

Connects to a Postgres server via plain env vars (no docker-compose is
generated here — point these at whatever container/host you run
Postgres in):

  PG_HOST       default: localhost
  PG_PORT       default: 5432
  PG_DATABASE   default: cqr
  PG_USER       default: cqr
  PG_PASSWORD   default: cqr

...or set PG_DSN / DATABASE_URL to a full connection string
(e.g. postgresql://cqr:change-me@localhost:5432/cqr) to override all of the
above at once — handy if your docker-compose exposes Postgres under a
service name like `postgres` rather than `localhost`.
"""
import os
import re

from dotenv import load_dotenv

load_dotenv()

import psycopg2
import psycopg2.extras
import psycopg2.errors

PG_DSN = os.getenv("PG_DSN") or os.getenv("DATABASE_URL")
PG_HOST = os.getenv("PG_HOST", "localhost")
PG_PORT = os.getenv("PG_PORT", "5432")
PG_DATABASE = os.getenv("PG_DATABASE") or os.getenv("POSTGRES_DB", "")
PG_USER = os.getenv("PG_USER") or os.getenv("POSTGRES_USER", "")

def read_secret_file(env_name):
    secret_path = os.getenv(env_name)

    if not secret_path:
        return ""

    with open(secret_path, encoding="utf-8") as secret_file:
        return secret_file.read().rstrip("\r\n")


PG_PASSWORD = (
    read_secret_file("PG_PASSWORD_FILE")
    or read_secret_file("POSTGRES_PASSWORD_FILE")
    or os.getenv("PG_PASSWORD")
    or os.getenv("POSTGRES_PASSWORD", "")
)

# Kept for backwards compatibility with anything printing "where's the
# data" (e.g. app.py's startup banner) — describes the target instead of
# a file path now.
ACCESS_DB_PATH = PG_DSN or f"postgresql://{PG_USER}@{PG_HOST}:{PG_PORT}/{PG_DATABASE}"

_INSERT_RE = re.compile(r"^\s*INSERT\b", re.IGNORECASE)
_BRACKET_RE = re.compile(r"\[([A-Za-z_][A-Za-z0-9_]*)\]")
_TOP_RE = re.compile(r"SELECT\s+TOP\s+(\d+)\s+", re.IGNORECASE)
_RETURNING_RE = re.compile(r"\bRETURNING\b", re.IGNORECASE)


def get_connection_string():
    return PG_DSN or (
        f"host={PG_HOST} port={PG_PORT} dbname={PG_DATABASE} "
        f"user={PG_USER} password={PG_PASSWORD}"
    )


def _translate_sql(sql):
    """[col] -> "col", ? -> %s, SELECT TOP n -> ... LIMIT n (appended at
    the end, after any ORDER BY — matches where these queries already put
    their ORDER BY, so this is a pure syntax swap, not a semantic one)."""
    limit_n = None
    m = _TOP_RE.search(sql)
    if m:
        limit_n = m.group(1)
        sql = _TOP_RE.sub("SELECT ", sql, count=1)

    sql = _BRACKET_RE.sub(r'"\1"', sql)
    sql = sql.replace("?", "%s")

    if limit_n is not None:
        sql = sql.rstrip() + f" LIMIT {limit_n}"

    return sql


class Row(dict):
    """Plain dict subclass so both row['col'] and dict(row) keep working
    exactly like they did with the old pyodbc/sqlite3 Row shim at every
    existing call site."""
    pass


def _row_from_cursor(cursor, raw_row):
    columns = [col.name for col in cursor.description]
    return Row(zip(columns, raw_row))


class _Result:
    """Returned by PgConnection.execute(); mirrors the bits of the old
    sqlite3/pyodbc cursor object this codebase actually uses."""

    def __init__(self, cursor, lastrowid=None):
        self._cursor = cursor
        self.lastrowid = lastrowid

    def fetchall(self):
        if self._cursor.description is None:
            return []
        return [_row_from_cursor(self._cursor, r) for r in self._cursor.fetchall()]

    def fetchone(self):
        if self._cursor.description is None:
            return None
        raw = self._cursor.fetchone()
        return _row_from_cursor(self._cursor, raw) if raw is not None else None


class PgConnection:
    """sqlite3.Connection-alike wrapping a psycopg2 connection. One
    instance per request/call, same lifecycle as the old
    Access/sqlite3 connections (open -> use -> commit -> close)."""

    def __init__(self):
        self._conn = psycopg2.connect(get_connection_string())
        self._conn.autocommit = False

    def execute(self, sql, params=None):
        translated = _translate_sql(sql)
        cur = self._conn.cursor()

        # Auto-fetch the new row's id on INSERT, same job the old shim's
        # "SELECT @@IDENTITY" did for Access — every table here has an
        # `id` primary key, so appending RETURNING id (when the caller
        # hasn't already written one) is safe across every INSERT in
        # this codebase.
        is_insert = bool(_INSERT_RE.match(translated))
        if is_insert and not _RETURNING_RE.search(translated):
            translated = translated.rstrip().rstrip(";") + " RETURNING id"

        if params:
            cur.execute(translated, tuple(params))
        else:
            cur.execute(translated)

        lastrowid = None
        if is_insert and cur.description is not None:
            row = cur.fetchone()
            if row:
                lastrowid = row[0]

        return _Result(cur, lastrowid=lastrowid)

    def commit(self):
        self._conn.commit()

    def close(self):
        self._conn.close()


def get_db(db_path=None):
    # db_path kept as an accepted (ignored) positional arg so any leftover
    # call site passing the old Access path doesn't break.
    return PgConnection()
