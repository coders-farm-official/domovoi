#!/usr/bin/env bash
# A throwaway, low-write test Postgres in RAM, for running the tests
# (dev disk load, 2026-12-03: design-notes DEV-DISK-LOAD.md item 2).
#
# The tests empty tables before every test; on a durable Postgres each of
# those writes files and WAL to your disk. This one keeps its data in RAM
# (tmpfs, capped) and skips durability (fsync, full-page writes, WAL beyond
# the minimum): safe only because the data is thrown away. It is NOT for a
# house: the compose file's Postgres stays the durable one.
#
#   scripts/dev/test-db.sh start   # start it, create + migrate domovoi_test, print the URL
#   scripts/dev/test-db.sh url     # print the TEST_DATABASE_URL to use
#   scripts/dev/test-db.sh stop    # remove it (its data goes with it)
#
# Then:  export TEST_DATABASE_URL=... ; pytest -n 2 ...
# Windows: scripts/dev/test-db.ps1 does the same.
#
# Settings (environment): DOMOVOI_TEST_DB_PORT (6436), DOMOVOI_TEST_DB_MEMORY
# (3g, the container's memory cap), DOMOVOI_TEST_DB_RAMDISK (2g, the data's
# tmpfs), DOMOVOI_TEST_DB_MAX_CONNECTIONS (300), DOMOVOI_TEST_DB_NAME
# (domovoi-test-ramdb, the container).
set -euo pipefail

NAME=${DOMOVOI_TEST_DB_NAME:-domovoi-test-ramdb}
PORT=${DOMOVOI_TEST_DB_PORT:-6436}
MEMORY=${DOMOVOI_TEST_DB_MEMORY:-3g}
RAMDISK=${DOMOVOI_TEST_DB_RAMDISK:-2g}
CONNS=${DOMOVOI_TEST_DB_MAX_CONNECTIONS:-300}
# The images domovoi/docker-compose.yml and CI use, by digest.
PG_IMAGE=postgres:16.15-trixie@sha256:ca0bd484cb98bf4b24eb1010e73fb3fcbd6714d240fbc1a10eea5b7dbecb641d
FLYWAY_IMAGE=flyway/flyway:10.22.0@sha256:43592cc125eb0594d9b013e8dced2fa67d473c091abaa5dec03b22f49e682949
HERE=$(cd "$(dirname "$0")" && pwd)
MIGRATIONS=$(cd "$HERE/../../domovoi/db/migrations" && pwd)
URL="postgresql+asyncpg://domovoi:domovoi@127.0.0.1:${PORT}/domovoi_test"

case "$PORT" in
  5432|6369|6370|6432|11434)
    echo "test-db: port $PORT belongs to a house or its database; pick another DOMOVOI_TEST_DB_PORT" >&2
    exit 2 ;;
esac

running() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null)" = "true" ]; }

start() {
  if running; then
    echo "test-db: $NAME is already running"
  else
    docker rm "$NAME" >/dev/null 2>&1 || true   # a stopped one of ours (only this name)
    docker run -d --name "$NAME" --label org.domovoi.dev=test-db \
      --memory "$MEMORY" \
      --tmpfs "/var/lib/postgresql/data:rw,size=$RAMDISK" \
      -p "127.0.0.1:${PORT}:5432" \
      -e POSTGRES_USER=domovoi -e POSTGRES_PASSWORD=domovoi -e POSTGRES_DB=domovoi_test \
      "$PG_IMAGE" \
      -c fsync=off -c synchronous_commit=off -c full_page_writes=off \
      -c wal_level=minimal -c max_wal_senders=0 -c max_connections="$CONNS" >/dev/null
    for _ in $(seq 1 60); do
      docker exec "$NAME" pg_isready -h 127.0.0.1 -U domovoi -d domovoi_test >/dev/null 2>&1 && break
      sleep 1
    done
    docker exec "$NAME" pg_isready -h 127.0.0.1 -U domovoi -d domovoi_test >/dev/null \
      || { echo "test-db: $NAME didn't come up (docker logs $NAME)" >&2; exit 1; }
  fi
  # Migrate (Flyway, as the compose file's flyway-test), inside the
  # database container's network so no port mapping is involved.
  docker run --rm --network "container:$NAME" \
    -v "$MIGRATIONS:/flyway/sql:ro" "$FLYWAY_IMAGE" \
    -url=jdbc:postgresql://127.0.0.1:5432/domovoi_test -user=domovoi -password=domovoi \
    -connectRetries=20 -q migrate
  echo "test-db: ready (data in RAM; it goes when the container stops)"
  echo "export TEST_DATABASE_URL=$URL"
}

case "${1:-start}" in
  start) start ;;
  url) echo "$URL" ;;
  stop) docker rm -f "$NAME" >/dev/null 2>&1 && echo "test-db: $NAME removed" || echo "test-db: no $NAME" ;;
  *) echo "usage: $0 [start|url|stop]" >&2; exit 2 ;;
esac
