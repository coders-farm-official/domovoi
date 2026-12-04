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
# EVERYTHING IN IT IS THROWN AWAY WHEN THE CONTAINER STOPS: `stop`, a
# `docker restart`, Docker or the computer restarting. Nothing is lost that
# matters: run `start` again and it comes back empty and is migrated again
# (the tests build the rest themselves). Databases you made in it by hand
# (a lane per worktree, say) are gone too, and must be made again.
#
#   scripts/dev/test-db.sh start     # start it, create + migrate domovoi_test, print the URL
#   scripts/dev/test-db.sh url       # print the TEST_DATABASE_URL to use
#   scripts/dev/test-db.sh stop      # remove it (its data goes with it)
#   scripts/dev/test-db.sh replace   # swap a durable test Postgres of this NAME for this one
#
# `replace` is for a test Postgres you already run on a Docker volume: it
# refuses while anything is connected to it, removes the container, starts
# this one in its place, and prints the `docker volume rm` for the old
# anonymous volume (it removes no volume itself).
#
# Then:  export TEST_DATABASE_URL=... ; pytest -n 2 ...
# Windows: scripts/dev/test-db.ps1 does the same.
#
# Settings (environment): DOMOVOI_TEST_DB_PORT (6436), DOMOVOI_TEST_DB_MEMORY
# (3g, the container's memory cap: the tmpfs counts against it, so keep it
# a gigabyte or two above the RAM disk), DOMOVOI_TEST_DB_RAMDISK (2g, the
# data's tmpfs; one migrated database is about 20 MB, so 2g holds a lane
# and its per-worker copies many times over), DOMOVOI_TEST_DB_MAX_CONNECTIONS
# (300), DOMOVOI_TEST_DB_NAME (domovoi-test-ramdb, the container).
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
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    # Git Bash rewrites "/flyway/sql" into a Windows path, so Flyway saw an
    # empty folder and "migrated" nothing; Docker wants the Windows path.
    export MSYS_NO_PATHCONV=1
    MIGRATIONS=$(cd "$MIGRATIONS" && pwd -W) ;;
esac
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
      --memory "$MEMORY" --shm-size 256m \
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
  # Flyway "succeeds" on an empty folder: the schema must really be there.
  local applied
  applied=$(docker exec "$NAME" psql -U domovoi -d domovoi_test -Atc \
    "SELECT count(*) FROM flyway_schema_history WHERE success" 2>/dev/null || echo 0)
  if [ "${applied:-0}" -lt 1 ]; then
    echo "test-db: no migration was applied (Flyway didn't see $MIGRATIONS)" >&2
    exit 1
  fi
  echo "test-db: ready. Its data is in RAM and is THROWN AWAY when the container stops or restarts;"
  echo "test-db: run \"$0 start\" again then (it comes back empty and is migrated again)."
  echo "export TEST_DATABASE_URL=$URL"
}

# A durable test Postgres of this name (one on a Docker volume) swapped for
# this one: only while nothing is connected to it. Its anonymous volume is
# named, never removed here.
replace() {
  local vols=""
  if docker inspect "$NAME" >/dev/null 2>&1; then
    if running; then
      local busy
      busy=$(docker exec "$NAME" psql -U domovoi -d postgres -Atc \
        "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()" \
        2>/dev/null || true)
      if [ "$busy" != "0" ]; then
        echo "test-db: ${busy:-unknown} connection(s) to $NAME: a test run may be using it. Nothing changed; try again when it's done." >&2
        exit 1
      fi
    fi
    vols=$(docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$NAME")
    docker rm -f "$NAME" >/dev/null
    echo "test-db: removed the old $NAME"
  fi
  start
  for v in $vols; do
    if [[ "$v" =~ ^[0-9a-f]{64}$ ]]; then
      echo "test-db: the old data is in anonymous volume $v; remove it with: docker volume rm $v"
    else
      echo "test-db: the old $NAME used the named volume $v; it was left as it is"
    fi
  done
}

case "${1:-start}" in
  start) start ;;
  replace) replace ;;
  url) echo "$URL" ;;
  stop) docker rm -f "$NAME" >/dev/null 2>&1 && echo "test-db: $NAME removed" || echo "test-db: no $NAME" ;;
  *) echo "usage: $0 [start|url|stop|replace]" >&2; exit 2 ;;
esac
