#!/usr/bin/env bash
# Start the local PostgreSQL 16 server on a unix socket and ensure the
# settlement role and database exist. Safe to run repeatedly.
set -euo pipefail
PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PG_BIN="${PG_BIN:-/usr/lib/postgresql/16/bin}"
PGHOST_DIR="/var/run/postgresql"
mkdir -p "$PGHOST_DIR"
chown postgres:postgres "$PGHOST_DIR"
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  mkdir -p "$PGDATA"
  chown postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"
  su postgres -c "$PG_BIN/initdb -D '$PGDATA' -A trust -U postgres" >/tmp/initdb.log 2>&1
  printf "listen_addresses = ''\nunix_socket_directories = '/var/run/postgresql'\n" >> "$PGDATA/postgresql.conf"
fi
if ! su postgres -c "$PG_BIN/pg_ctl -D '$PGDATA' status" >/dev/null 2>&1; then
  su postgres -c "$PG_BIN/pg_ctl -D '$PGDATA' -l /tmp/postgres.log -w start"
fi
if ! su postgres -c "$PG_BIN/psql -h $PGHOST_DIR -d postgres -tAc \"SELECT 1 FROM pg_roles WHERE rolname='settlement'\"" | grep -q 1; then
  su postgres -c "$PG_BIN/createuser -h $PGHOST_DIR settlement"
fi
if ! su postgres -c "$PG_BIN/psql -h $PGHOST_DIR -d postgres -tAc \"SELECT 1 FROM pg_database WHERE datname='settlement'\"" | grep -q 1; then
  su postgres -c "$PG_BIN/createdb -h $PGHOST_DIR -O settlement settlement"
fi
echo "postgres ready"
