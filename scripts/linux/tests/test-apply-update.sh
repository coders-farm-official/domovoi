#!/usr/bin/env bash
# Hermetic tests for scripts/linux/apply-update.sh.
#
# Each case builds a throwaway git repo (commit A, then commit B with the
# change under test), a fake venv, and PATH shims for systemctl, docker,
# pg_dump, pg_restore, psql and curl that log every call and can be told to
# fail. Nothing touches systemd, Docker or a real database, so this runs
# under Git Bash as well as on Linux.
#
# The shims model just enough of the real thing to test the decisions:
#   * each database is a file holding its flyway_schema_history row count,
#     plus a ledgers-<db> file of "plugin_<slug> <rows>" lines, one per
#     plugin migration ledger; every case starts with domovoi and its
#     domovoi_test twin;
#   * `systemctl restart domovoi-db.service` is Flyway: it raises the count
#     to the number of migration files in the checkout and never lowers it;
#     it also brings Postgres back while pg-down says it is down (every
#     `docker exec` into it fails meanwhile);
#   * the count is of applied migrations; extra-rows-<db> adds rows that
#     only `count(*)` sees (a baseline row), never the applied-migration
#     query (APPLIED_SQL);
#   * the main database also has a registry-<db> file, the plugins table as
#     "slug|t|status|last_error" lines;
#   * `systemctl start domovoi-core.service` is the core's boot: every
#     plugin in the checkout's plugins/ catches its ledger up to its
#     migration files, in each database that exists (never un-applies), and
#     every enabled registry row gets this boot's status: ok, or load_error
#     while plugin-fail-when-head names the plugin and HEAD, switched off
#     for an import failure and left on (ledger unmoved) for a failed
#     migration catch-up, the way the loader does it;
#   * pg_dump writes the count, the ledgers and the registry into the dump
#     and pg_restore reads them back;
#   * psql CREATE/DROP/ALTER ... RENAME DATABASE move those files around;
#   * curl can fail while HEAD is a given SHA (the "new code is broken" case);
#   * the venv's `python -m domovoi.egress --print-policy` prints the
#     internet answer held in internet-policy (nothing: unanswered), and
#     `docker compose` / `docker inspect` / `docker stop` model the search
#     helper (SearXNG): compose can be told to fail or to hang, inspect
#     reports searxng-running; a systemd-run shim (write_systemd_run) logs
#     the detached start;
#   * Docker's GPU runtime (scripts/linux/gpu-runtime.sh, run against the
#     case's helper root): nvidia-smi fails unless nvidia-smi-gpus lists
#     one, gpu_box gives the root a WSL NVIDIA GPU and puts apt-get,
#     dpkg-query, gpg and nvidia-ctk shims on PATH, curl serves NVIDIA's
#     key, `systemctl restart docker.service` loads the root's daemon.json
#     (or fails with the nvidia runtime in it, docker-rejects-nvidia),
#     `docker info` lists the runtimes it loaded, and apt-get fails while
#     apt-fail exists;
#   * the wake-word trainer image: `docker image inspect` knows only the
#     image named in trainer-image, labelled with trainer-label, and the
#     trainer's `docker build` relabels it;
#   * the venv's `python -m domovoi.config_env_writer --get KEY` reads the
#     case's domovoi/.env the way python-dotenv does (the core's reader),
#     or is missing (config-env-writer-missing, an older checkout).
#
# Usage: bash scripts/linux/tests/test-apply-update.sh [--case NAME|GLOB]... [--list]
# (case-filter.sh says how --case picks; scripts/dev/run-linux-harness.sh
# runs this in a pinned Linux container, much faster than Git Bash.)
# Exit status is non-zero if any case failed. Set HARNESS_PYTHON to a Python
# interpreter to also check that every result file is valid JSON.

set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
. "$HERE/case-filter.sh"
harness_parse_args "$@"
SCRIPT=$HERE/../apply-update.sh
WORK=$(mktemp -d)
KEEP_WORK=${KEEP_WORK:-0}
cleanup() { if [ "$KEEP_WORK" = 1 ]; then echo "work dir kept: $WORK"; else rm -rf "$WORK"; fi; }
trap cleanup EXIT

# Hermetic git: no user or system config (hooks, signing, autocrlf).
: >"$WORK/gitconfig"
export GIT_CONFIG_GLOBAL=$WORK/gitconfig GIT_CONFIG_NOSYSTEM=1
SHIM_REAL_GIT=$(command -v git)
SHIM_REAL_DATE=$(command -v date)
SHIM_REAL_STAT=$(command -v stat)
export SHIM_REAL_GIT SHIM_REAL_DATE SHIM_REAL_STAT
export GIT_AUTHOR_NAME=harness GIT_AUTHOR_EMAIL=harness@example.invalid
export GIT_COMMITTER_NAME=harness GIT_COMMITTER_EMAIL=harness@example.invalid

PASSED=0
FAILED=0
SKIPPED=0
CASE_FAILED=0

fail() { echo "    FAIL: $*"; CASE_FAILED=1; }
check() { local what=$1; shift; if ! "$@"; then fail "$what"; fi; }
# skip_case WHY: this case cannot run on this box; counted, never failed.
skip_case() { SKIPPED=$((SKIPPED + 1)); echo "skip $CASE_NAME ($1)"; }

# ─── fixtures ────────────────────────────────────────────────────────────

write_shims() {
  local bin=$1
  mkdir -p "$bin"

  cat >"$bin/systemctl" <<'SH'
#!/usr/bin/env bash
echo "systemctl $*" >>"$SHIM_STATE/calls.log"
if [ "${1-}" = show ]; then
  case "$*" in *ExecStart*) cat "$SHIM_STATE/show-execstart" 2>/dev/null ;; esac
  # The memory slice's limits (memory-limits.sh): none, once removed.
  case "$*" in *"-p MemoryMax "*|*"-p MemorySwapMax "*) echo infinity ;; esac
  # How the unit's last stop went: show-<unit> holds Key=Value lines.
  case "$*" in *Result*) cat "$SHIM_STATE/show-${2-}" 2>/dev/null ;; esac
  # The core unit's Restart= (reconcile_core_restart): show-restart, else
  # on-failure, the shipped unit's.
  case "$*" in *"-p Restart "*) cat "$SHIM_STATE/show-restart" 2>/dev/null || echo on-failure ;; esac
  # Its RestartSec= (show-restartusec), else systemd's default.
  case "$*" in *"-p RestartUSec "*) cat "$SHIM_STATE/show-restartusec" 2>/dev/null || echo 100ms ;; esac
  # The dashboard unit (reconcile_short_address): loaded, and with the
  # shipped unit's CAP_NET_BIND_SERVICE unless show-ambient / show-bounding
  # / show-loadstate say otherwise.
  case "$*" in *"-p LoadState "*) cat "$SHIM_STATE/show-loadstate" 2>/dev/null || echo loaded ;; esac
  case "$*" in *"-p AmbientCapabilities "*) cat "$SHIM_STATE/show-ambient" 2>/dev/null || echo cap_net_bind_service ;; esac
  case "$*" in *"-p CapabilityBoundingSet "*) cat "$SHIM_STATE/show-bounding" 2>/dev/null || echo cap_net_bind_service ;; esac
  exit 0
fi
# Every unit is enabled unless disabled-<unit> says otherwise; enable
# clears it.
if [ "${1-}" = is-enabled ]; then
  if [ -f "$SHIM_STATE/disabled-${!#}" ]; then exit 1; fi
  exit 0
fi
if [ "${1-}" = enable ]; then
  rm -f "$SHIM_STATE/disabled-${!#}"
  # enable --now also starts it (a failed path unit watches again).
  if [ "${2-}" = --now ]; then rm -f "$SHIM_STATE/stopped-${!#}" "$SHIM_STATE/killed-${!#}"; fi
fi
# stop-hangs lists units whose stop never finishes by itself: only a
# SIGKILL (`systemctl kill`) ends it, and not even that for a unit also in
# kill-fails.
hangs() { grep -qxF -- "$1" "$SHIM_STATE/stop-hangs" 2>/dev/null; }
still_up() {
  hangs "$1" && { [ ! -f "$SHIM_STATE/killed-$1" ] \
    || grep -qxF -- "$1" "$SHIM_STATE/kill-fails" 2>/dev/null; }
}
# Every unit runs until a stop finishes (stopped-<unit>) or a kill lands
# (killed-<unit>); a start brings it back.
# The unit is the LAST argument: `is-active --quiet <unit>` names it after
# the flag (reading $2 there asked about a unit called "--quiet", so every
# quiet check read active), and --quiet prints nothing.
if [ "${1-}" = is-active ]; then
  unit=${!#}
  say() { case " $* " in *" --quiet "*) ;; *) echo "$state" ;; esac; }
  state=""
  if still_up "$unit"; then state=deactivating; say "$@"; exit 0; fi
  if [ -f "$SHIM_STATE/killed-$unit" ]; then state=failed; say "$@"; exit 3; fi
  if [ -f "$SHIM_STATE/stopped-$unit" ]; then state=inactive; say "$@"; exit 3; fi
  state=active; say "$@"; exit 0
fi
if [ "${1-}" = kill ]; then
  : >"$SHIM_STATE/killed-${!#}"
  exit 0
fi
if [ "${1-}" = stop ] && ! grep -qxF -- "$*" "$SHIM_STATE/fail-systemctl" 2>/dev/null; then
  # systemd stops the units side by side: each is down as soon as its own
  # stop is done, whatever happens to the client waiting on the others.
  for u in "${@:2}"; do
    while still_up "$u"; do sleep 0.1; done
    : >"$SHIM_STATE/stopped-$u"
  done
fi
if [ -f "$SHIM_STATE/fail-systemctl" ] && grep -qxF -- "$*" "$SHIM_STATE/fail-systemctl"; then
  echo "systemctl: forced failure for: $*" >&2; exit 1
fi
if [ "${1-}" = restart ] && [ "${2-}" = docker.service ]; then
  # dockerd reads the helper root's daemon.json at its start (docker-loaded
  # keeps what it read, which `docker info` lists); with
  # docker-rejects-nvidia it won't start with the nvidia runtime in it.
  cfg=$SHIM_OSROOT/etc/docker/daemon.json
  if [ -f "$SHIM_STATE/docker-rejects-nvidia" ] && grep -q '"nvidia"' "$cfg" 2>/dev/null; then
    : >"$SHIM_STATE/stopped-docker.service"
    echo "Job for docker.service failed because the control process exited with error code." >&2; exit 1
  fi
  rm -f "$SHIM_STATE/stopped-docker.service"
  if [ -f "$cfg" ]; then cp "$cfg" "$SHIM_STATE/docker-loaded"; else : >"$SHIM_STATE/docker-loaded"; fi
fi
if [ "${1-}" = restart ] && [ "${2-}" = domovoi-db.service ]; then
  # Flyway: apply whatever the checkout ships, never un-apply.
  files=$(ls "$SHIM_REPO"/domovoi/db/migrations/V*.sql 2>/dev/null | wc -l | tr -d ' ')
  cur=$(cat "$SHIM_STATE/db-domovoi" 2>/dev/null || echo 0)
  if [ -f "$SHIM_STATE/flyway-fail-when-head" ] \
      && [ "$("$SHIM_REAL_GIT" -C "$SHIM_REPO" rev-parse HEAD)" = "$(cat "$SHIM_STATE/flyway-fail-when-head")" ]; then
    echo "flyway: migration failed" >&2; exit 1
  fi
  if [ "$files" -gt "$cur" ]; then echo "$files" >"$SHIM_STATE/db-domovoi"; fi
  # compose up -d postgres
  rm -f "$SHIM_STATE/pg-down"
fi
if [ "${1-}" = start ] && [[ " $* " == *" domovoi-core.service "* ]]; then
  # The core's boot, the loader's way: each plugin's migration catch-up
  # (main database, then _test), then its load, whose status lands in the
  # registry. plugin-fail-when-head lines: "<slug> <sha> import|catchup".
  head=$("$SHIM_REAL_GIT" -C "$SHIM_REPO" rev-parse HEAD)
  reg=$SHIM_STATE/registry-domovoi
  fails() { grep -qxF -- "$1 $head $2" "$SHIM_STATE/plugin-fail-when-head" 2>/dev/null; }
  for mig in "$SHIM_REPO"/plugins/*/migrations; do
    [ -d "$mig" ] || continue
    slug=$(basename "$(dirname "$mig")")
    ledger=plugin_$slug
    # Boot skips a switched-off plugin; a failed catch-up applies nothing.
    if grep -q "^$slug|f|" "$reg" 2>/dev/null || fails "$slug" catchup; then continue; fi
    files=$(ls "$mig"/V*.sql 2>/dev/null | wc -l | tr -d ' ')
    for db in domovoi domovoi_test; do
      [ -f "$SHIM_STATE/db-$db" ] || continue
      f=$SHIM_STATE/ledgers-$db
      cur=$(awk -v l="$ledger" '$1 == l { print $2 }' "$f" 2>/dev/null)
      if [ "$files" -gt "${cur:-0}" ]; then
        { grep -v "^$ledger " "$f" 2>/dev/null; echo "$ledger $files"; } >"$f.new"
        mv "$f.new" "$f"
      fi
    done
  done
  if [ -f "$reg" ]; then
    while IFS='|' read -r slug enabled status err; do
      [ -n "$slug" ] || continue
      if [ "$enabled" = f ]; then echo "$slug|f|$status|$err"
      elif fails "$slug" import; then echo "$slug|f|load_error|import failed: No module named 'boom'"
      elif fails "$slug" catchup; then echo "$slug|t|load_error|$slug: V002__played.sql failed | at line 1"
      else echo "$slug|t|ok|"
      fi
    done <"$reg" >"$reg.new"
    mv "$reg.new" "$reg"
  fi
fi
if [ "${1-}" = start ]; then
  for u in "${@:2}"; do rm -f "$SHIM_STATE/stopped-$u" "$SHIM_STATE/killed-$u"; done
fi
exit 0
SH

  cat >"$bin/docker" <<'SH'
#!/usr/bin/env bash
echo "docker $*" >>"$SHIM_STATE/calls.log"
case "${1-}" in
  exec)
    if [ -f "$SHIM_STATE/pg-down" ]; then
      echo "Error response from daemon: container domovoi-postgres is not running" >&2; exit 1
    fi
    shift
    while [ "${1-}" = -i ]; do shift; done
    shift   # the container
    exec "$@"
    ;;
  build)
    if [ -f "$SHIM_STATE/fail-docker-build" ]; then echo "build failed" >&2; exit 1; fi
    # The wake-word trainer's build (--label org.domovoi.wake-trainer.src=TREE
    # -t NAME DIR) leaves an image with that label.
    lbl="" tag="" file="" iid=""
    while [ $# -gt 0 ]; do
      case $1 in --label) lbl=$2; shift 2 ;; -t) tag=$2; shift 2 ;; -f) file=$2; shift 2 ;; --iidfile) iid=$2; shift 2 ;; *) shift ;; esac
    done
    case $lbl in
      org.domovoi.wake-trainer.src=*)
        echo "$tag" >"$SHIM_STATE/trainer-image"
        printf '%s' "${lbl#*=}" >"$SHIM_STATE/trainer-label" ;;
      *)
        # Any other build (the music player's) leaves an image under its
        # tag, in image-<tag>: the ID in mpd-build-id, else the SHA-256 of
        # the Dockerfile (another Dockerfile, another image). Nothing while
        # mpd-build-no-id says the ID can't be read. It prints its progress
        # (what the journal keeps), and --iidfile gets the ID (what
        # mpd-build-prints says instead, when it exists: a CLI that lies).
        # Under mpd-store-containerd the image is kept the way Docker's
        # containerd image store keeps it: the iidfile holds the config
        # digest, and the image's ID (image-<tag>) is another digest, the
        # config one in its Descriptor (image-<tag>.config).
        echo "#1 [internal] load build definition from Dockerfile.mpd (shim)"
        if [ -n "$tag" ] && [ ! -f "$SHIM_STATE/mpd-build-no-id" ]; then
          img=$SHIM_STATE/image-${tag//[\/:]/_}
          if [ -f "$SHIM_STATE/mpd-build-id" ]; then
            cat "$SHIM_STATE/mpd-build-id" >"$img"
          else
            echo "sha256:$(sha256sum <"$file" | cut -c1-64)" >"$img"
          fi
          printed=$(cat "$img")
          if [ -f "$SHIM_STATE/mpd-store-containerd" ]; then
            cp "$img" "$img.config"
            echo "sha256:$(printf 'index-%s' "$printed" | sha256sum | cut -c1-64)" >"$img"
          fi
          if [ -f "$SHIM_STATE/mpd-build-prints" ]; then printed=$(cat "$SHIM_STATE/mpd-build-prints"); fi
          # mpd-iid-link: the iidfile is a link to a file holding the ID.
          if [ -n "$iid" ] && [ -f "$SHIM_STATE/mpd-iid-link" ]; then
            printf '%s' "$printed" >"$SHIM_STATE/iid-target" && ln -s "$SHIM_STATE/iid-target" "$iid"
          elif [ -n "$iid" ]; then printf '%s' "$printed" >"$iid"; fi
        fi ;;
    esac
    exit 0
    ;;
  image)
    # image ls: the tags in image-tags ("TAG ID" a line); image-ls-fail:
    # Docker can't list them.
    if [ "${2-}" = ls ]; then
      [ ! -f "$SHIM_STATE/image-ls-fail" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
      cat "$SHIM_STATE/image-tags" 2>/dev/null
      exit 0
    fi
    # image inspect [-f FORMAT] NAME: an image a build above left (image-<tag>,
    # its ID), or the trainer image, named in trainer-image, with the label
    # in trainer-label (none: no file).
    name=${!#}
    if [ "${2-}" = inspect ] && [ -f "$SHIM_STATE/image-${name//[\/:]/_}" ]; then
      case " $* " in
        *.Id*) cat "$SHIM_STATE/image-${name//[\/:]/_}" ;;
        *.Descriptor*)
          if [ -f "$SHIM_STATE/image-${name//[\/:]/_}.config" ]; then
            printf '{"mediaType":"application/vnd.oci.image.manifest.v1+json","digest":"%s","size":1,"annotations":{"config.digest":"%s"}}\n' \
              "$(cat "$SHIM_STATE/image-${name//[\/:]/_}")" "$(cat "$SHIM_STATE/image-${name//[\/:]/_}.config")"
          else
            echo null
          fi ;;
      esac
      exit 0
    fi
    if [ "${2-}" != inspect ] || [ ! -f "$SHIM_STATE/trainer-image" ] || [ "$name" != "$(cat "$SHIM_STATE/trainer-image")" ]; then
      echo "Error response from daemon: No such image: $name" >&2; exit 1
    fi
    case " $* " in
      *Labels*) cat "$SHIM_STATE/trainer-label" 2>/dev/null; echo ;;
    esac
    exit 0
    ;;
  info)
    # Down after a restart that failed; the runtimes are what dockerd read
    # at its last start (the systemctl shim).
    if [ -f "$SHIM_STATE/stopped-docker.service" ]; then
      echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock" >&2; exit 1
    fi
    case " $* " in
      *Runtimes*) printf 'io.containerd.runc.v2 '; grep -q '"nvidia"' "$SHIM_STATE/docker-loaded" 2>/dev/null && printf 'nvidia '; echo 'runc ' ;;
    esac
    exit 0
    ;;
  ps)
    cat "$SHIM_STATE/containers" 2>/dev/null
    exit 0
    ;;
  rm)
    name=${!#}
    grep -vxF -- "$name" "$SHIM_STATE/containers" >"$SHIM_STATE/containers.new" || true
    mv "$SHIM_STATE/containers.new" "$SHIM_STATE/containers"
    exit 0
    ;;
  compose)
    if [ -f "$SHIM_STATE/fail-docker-compose" ]; then
      echo "Error response from daemon: pull access denied" >&2; exit 1
    fi
    # A first start that never finishes (an image pull on a slow line).
    if [ -f "$SHIM_STATE/hang-docker-compose" ]; then exec sleep 30; fi
    case " $* " in *" up "*) echo true >"$SHIM_STATE/searxng-running" ;; esac
    exit 0
    ;;
  logs)
    # The Postgres container's log (scripts/linux/db-diagnostics.sh):
    # pg-logs, while pg-state says there is a container.
    [ -f "$SHIM_STATE/pg-state" ] || { echo "Error: No such container: ${!#}" >&2; exit 1; }
    tail -n "$3" "$SHIM_STATE/pg-logs" 2>/dev/null
    exit 0
    ;;
  inspect)
    # The stop-grace probe (stop_db_without_grace): grace-<name>.
    if [[ "$*" == *StopTimeout* ]]; then cat "$SHIM_STATE/grace-${!#}" 2>/dev/null; exit 0; fi
    # The log-cap probe (reconcile_letta_log): a container from before the
    # cap is one with an uncapped-<name> file.
    if [[ "$*" == *LogConfig* ]]; then cat "$SHIM_STATE/uncapped-${!#}" 2>/dev/null; exit 0; fi
    # The Postgres container, as db-diagnostics.sh asks after it: pg-state
    # ("status|health|exit code|restarts"), pg-health (its last check).
    if [ "${!#}" = domovoi-postgres ] && [ "${2-}" = --format ] && [ -f "$SHIM_STATE/pg-state" ]; then
      case $3 in *Health.Log*) cat "$SHIM_STATE/pg-health" 2>/dev/null ;; *Config.Env*) cat "$SHIM_STATE/pg-env" 2>/dev/null ;; *) cat "$SHIM_STATE/pg-state" ;; esac
      exit 0
    fi
    # The chat helper (Letta) runs while letta-running exists.
    if [ "${!#}" = domovoi-letta ]; then
      if [ -f "$SHIM_STATE/letta-running" ]; then echo true; exit 0; fi
      echo "Error: No such object: domovoi-letta" >&2; exit 1
    fi
    if [ -f "$SHIM_STATE/searxng-running" ]; then cat "$SHIM_STATE/searxng-running"; exit 0; fi
    echo "Error: No such object: ${!#}" >&2; exit 1
    ;;
  stop)
    # A room's player (rebuild_mpd stops it before removing it).
    case "${!#}" in domovoi-mpd-*) exit 0 ;; esac
    echo false >"$SHIM_STATE/searxng-running"
    exit 0
    ;;
esac
exit 0
SH

  cat >"$bin/pg_dump" <<'SH'
#!/usr/bin/env bash
echo "pg_dump $*" >>"$SHIM_STATE/calls.log"
db=${!#}
if [ -f "$SHIM_STATE/fail-pg_dump" ] || [ -f "$SHIM_STATE/fail-pg_dump-$db" ]; then
  echo "pg_dump: connection refused" >&2; exit 1
fi
echo "DOMOVOI-FAKE-DUMP migrations=$(cat "$SHIM_STATE/db-$db")"
sed 's/^/ledger /' "$SHIM_STATE/ledgers-$db" 2>/dev/null
sed 's/^/registry /' "$SHIM_STATE/registry-$db" 2>/dev/null
exit 0
SH

  cat >"$bin/pg_restore" <<'SH'
#!/usr/bin/env bash
echo "pg_restore $*" >>"$SHIM_STATE/calls.log"
body=$(cat)
case "$body" in DOMOVOI-FAKE-DUMP*) ;; *) echo "pg_restore: not a dump" >&2; exit 1 ;; esac
db=""
while [ $# -gt 0 ]; do
  case "$1" in -d) db=$2; shift 2 ;; *) shift ;; esac
done
if [ -n "$db" ]; then
  [ -f "$SHIM_STATE/db-$db" ] || { echo "pg_restore: no database $db" >&2; exit 1; }
  head=${body%%$'\n'*}
  echo "${head##*migrations=}" >"$SHIM_STATE/db-$db"
  printf '%s\n' "$body" | sed -n 's/^ledger //p' >"$SHIM_STATE/ledgers-$db"
  printf '%s\n' "$body" | sed -n 's/^registry //p' >"$SHIM_STATE/registry-$db"
fi
exit 0
SH

  cat >"$bin/psql" <<'SH'
#!/usr/bin/env bash
echo "psql $*" >>"$SHIM_STATE/calls.log"
db="" sql=""
while [ $# -gt 0 ]; do
  case "$1" in
    -d) db=$2; shift 2 ;;
    -tAc|-c) sql=$2; shift 2 ;;
    *) shift ;;
  esac
done
dbfile() { printf '%s/db-%s' "$SHIM_STATE" "$1"; }
ledgers() { printf '%s/ledgers-%s' "$SHIM_STATE" "$1"; }
registry() { printf '%s/registry-%s' "$SHIM_STATE" "$1"; }
exists() { [ -f "$(dbfile "$1")" ] || { echo "psql: database $1 does not exist" >&2; exit 2; }; }
case "$sql" in
  "SELECT count(*) FROM flyway_schema_history")
    exists "$db"
    echo $(( $(cat "$(dbfile "$db")") + $(cat "$SHIM_STATE/extra-rows-$db" 2>/dev/null || echo 0) )) ;;
  "SELECT count(*) FROM flyway_schema_history WHERE success AND type = 'SQL' AND version IS NOT NULL")
    exists "$db"; cat "$(dbfile "$db")" ;;
  *query_to_xml*schema_history*)
    exists "$db"; cat "$(ledgers "$db")" 2>/dev/null ;;
  *" FROM plugins ORDER BY slug")
    exists "$db"; cat "$(registry "$db")" 2>/dev/null ;;
  "UPDATE plugins SET enabled = true"*" AND slug IN ("*")")
    exists "$db"
    list=${sql##*slug IN (}; list=${list%)}; list=${list//\'/}; list=${list//,/ }
    f=$(registry "$db") n=0
    while IFS='|' read -r slug enabled status err; do
      if [ "$enabled" = f ] && [ "$status" = load_error ] && [[ " $list " == *" $slug "* ]]; then
        enabled=t; n=$((n + 1))
      fi
      echo "$slug|$enabled|$status|$err"
    done <"$f" >"$f.new"
    mv "$f.new" "$f"
    echo "UPDATE $n" ;;
  "SELECT 1 FROM pg_database WHERE datname = '"*"'")
    name=${sql#*datname = \'}; name=${name%\'}
    if [ -f "$(dbfile "$name")" ]; then echo 1; fi ;;
  CREATE\ DATABASE*)
    name=$(printf '%s' "$sql" | sed 's/^CREATE DATABASE "\([^"]*\)".*/\1/')
    echo 0 >"$(dbfile "$name")"; : >"$(ledgers "$name")"; : >"$(registry "$name")" ;;
  DROP\ DATABASE*)
    name=$(printf '%s' "$sql" | sed 's/^DROP DATABASE IF EXISTS "\([^"]*\)".*/\1/')
    rm -f "$(dbfile "$name")" "$(ledgers "$name")" "$(registry "$name")" ;;
  ALTER\ DATABASE*)
    from=$(printf '%s' "$sql" | sed 's/^ALTER DATABASE "\([^"]*\)" RENAME TO "\([^"]*\)"$/\1/')
    to=$(printf '%s' "$sql" | sed 's/^ALTER DATABASE "\([^"]*\)" RENAME TO "\([^"]*\)"$/\2/')
    [ -f "$(dbfile "$from")" ] && [ ! -f "$(dbfile "$to")" ] || { echo "psql: rename failed" >&2; exit 1; }
    mv "$(dbfile "$from")" "$(dbfile "$to")"
    if [ -f "$(ledgers "$from")" ]; then mv "$(ledgers "$from")" "$(ledgers "$to")"; fi
    if [ -f "$(registry "$from")" ]; then mv "$(registry "$from")" "$(registry "$to")"; fi ;;
  "SELECT datname FROM pg_database WHERE datname ~ '^"*"_failed_[0-9]{14}\$' ORDER BY datname DESC")
    base=${sql#*\'^}; base=${base%%_failed_*}
    for f in "$SHIM_STATE"/db-"$base"_failed_*; do
      [ -f "$f" ] && basename "$f" | sed 's/^db-//'
    done | grep -E "^${base}_failed_[0-9]{14}\$" | sort -r ;;
  SELECT\ pg_terminate_backend*) ;;
  *) echo "psql: unexpected SQL: $sql" >&2; exit 1 ;;
esac
SH

  cat >"$bin/curl" <<'SH'
#!/usr/bin/env bash
url=${!#}
echo "curl $url" >>"$SHIM_STATE/calls.log"
# NVIDIA's apt key (-o FILE): the fingerprint in nvidia-fpr, plus a
# second key when nvidia-extra-key is set.
if [ "$url" = https://nvidia.github.io/libnvidia-container/gpgkey ]; then
  out="" prev=""
  for a in "$@"; do [ "$prev" != -o ] || out=$a; prev=$a; done
  printf 'KEY %s\n' "$(cat "$SHIM_STATE/nvidia-fpr")" >"$out"
  [ ! -f "$SHIM_STATE/nvidia-extra-key" ] || printf 'KEY %s\n' "$(cat "$SHIM_STATE/nvidia-extra-key")" >>"$out"
  exit 0
fi
if [ -f "$SHIM_STATE/curl-fail-always" ]; then exit 7; fi
if [ -f "$SHIM_STATE/curl-fail-when-head" ]; then
  head=$("$SHIM_REAL_GIT" -C "$SHIM_REPO" rev-parse HEAD)
  if [ "$head" = "$(cat "$SHIM_STATE/curl-fail-when-head")" ]; then exit 22; fi
fi
exit 0
SH

  cat >"$bin/git" <<'SH'
#!/usr/bin/env bash
echo "git $*" >>"$SHIM_STATE/calls.log"
exec "$SHIM_REAL_GIT" "$@"
SH

  # The NVIDIA driver's nvidia-smi (scripts/linux/gpu-runtime.sh asks it on
  # bare metal): the GPUs in nvidia-smi-gpus, else the driver's failure.
  # Always on PATH, so the host's own (Git for Windows sees Windows'
  # nvidia-smi.exe) never answers for a case.
  cat >"$bin/nvidia-smi" <<'SH'
#!/usr/bin/env bash
echo "nvidia-smi $*" >>"$SHIM_STATE/calls.log"
if [ -f "$SHIM_STATE/nvidia-smi-gpus" ]; then cat "$SHIM_STATE/nvidia-smi-gpus"; exit 0; fi
echo "NVIDIA-SMI has failed because it couldn't communicate with the NVIDIA driver."
exit 9
SH

  chmod +x "$bin"/*
}

# What gpu-runtime.sh installs and configures with, for the GPU cases (an
# extra PATH directory): apt-get (install -s prints a simulation's "Inst"
# lines; an install records pkg=ver in dpkg), dpkg-query (answers from
# dpkg), gpg (a key file is "KEY <fingerprint>" lines; as in
# test-provision.sh), gpgconf and nvidia-ctk (the nvidia runtime into the
# helper root's daemon.json).
write_gpu_shims() {
  local bin=$1
  mkdir -p "$bin"
  cat >"$bin/apt-get" <<'SH'
#!/usr/bin/env bash
echo "apt-get $*" >>"$SHIM_STATE/calls.log"
[ ! -f "$SHIM_STATE/apt-fail" ] || { echo "E: fixture failure" >&2; exit 100; }
sim=0 install=0
for a in "$@"; do case $a in -s|--simulate) sim=1 ;; esac; done
for a in "$@"; do
  case $a in
    install) install=1 ;;
    -*) ;;
    *) [ "$install" = 1 ] || continue
       p=${a%%=*}; v=1; [[ $a == *=* ]] && v=${a#*=}
       if [ "$sim" = 1 ]; then echo "Inst $p ($v fixture [amd64])"; continue; fi
       grep -v "^$p=" "$SHIM_STATE/dpkg" >"$SHIM_STATE/dpkg.new" 2>/dev/null; echo "$p=$v" >>"$SHIM_STATE/dpkg.new"
       mv "$SHIM_STATE/dpkg.new" "$SHIM_STATE/dpkg" ;;
  esac
done
exit 0
SH
  cat >"$bin/dpkg-query" <<'SH'
#!/usr/bin/env bash
fmt=""; pkgs=()
while [ $# -gt 0 ]; do
  case $1 in -W) shift ;; -f) fmt=$2; shift 2 ;; -f=*) fmt=${1#-f=}; shift ;; *) pkgs+=("$1"); shift ;; esac
done
rc=0
for p in "${pkgs[@]}"; do
  line=$(grep "^$p=" "$SHIM_STATE/dpkg" 2>/dev/null | tail -n 1)
  if [ -z "$line" ]; then echo "dpkg-query: no packages found matching $p" >&2; rc=1; continue; fi
  case $fmt in
    *Status*) echo "$p install ok installed" ;;
    *Version*) echo "$line" ;;
  esac
done
exit $rc
SH
  cat >"$bin/gpg" <<'SH'
#!/usr/bin/env bash
echo "gpg $*" >>"$SHIM_STATE/calls.log"
mode="" arg=""
for a in "$@"; do
  case $a in --import) mode=import ;; --list-keys) mode=list ;; --export) mode=export ;; -*) ;; *) arg=$a ;; esac
done
case $mode in
  import) grep -q '^KEY ' "$arg" || { echo "gpg: no valid OpenPGP data found." >&2; exit 2; }
          cat "$arg" >>"$GNUPGHOME/pubring.harness" ;;
  list) [ ! -f "$GNUPGHOME/pubring.harness" ] || while read -r tag fpr; do
          [ "$tag" = KEY ] || continue
          echo "pub:-:4096:1:${fpr:24}:1487788586:::-:::scESA::::::23::0:"
          echo "fpr:::::::::$fpr:"
        done <"$GNUPGHOME/pubring.harness" ;;
  export) if grep -qx "KEY $arg" "$GNUPGHOME/pubring.harness" 2>/dev/null; then
            printf -- '-----BEGIN PGP PUBLIC KEY BLOCK-----\nKEY %s\n-----END PGP PUBLIC KEY BLOCK-----\n' "$arg"
          fi ;;
esac
exit 0
SH
  cat >"$bin/gpgconf" <<'SH'
#!/usr/bin/env bash
echo "gpgconf $*" >>"$SHIM_STATE/calls.log"
SH
  cat >"$bin/nvidia-ctk" <<'SH'
#!/usr/bin/env bash
echo "nvidia-ctk $*" >>"$SHIM_STATE/calls.log"
cfg=$SHIM_OSROOT/etc/docker/daemon.json
for a in "$@"; do case $a in --config=*) cfg=${a#--config=} ;; esac; done
mkdir -p "$(dirname "$cfg")"
if [ -f "$cfg" ] && grep -q '"nvidia"' "$cfg"; then exit 0; fi
printf '{\n    "runtimes": {\n        "nvidia": {\n            "args": [],\n            "path": "nvidia-container-runtime"\n        }\n    }\n}\n' >"$cfg"
SH
  chmod +x "$bin"/*
}

# gpu_box: the helper's root is a WSL distro under systemd that sees an
# NVIDIA GPU (/dev/dxg and Windows' libcuda.so.1), Docker running without
# the nvidia runtime; NVIDIA's key served at the manifest's fingerprint.
# The GPU tools go in $CASE/gpubin (run_update's extra PATH directory).
gpu_box() {
  mkdir -p "$OSROOT/proc/1" "$OSROOT/proc/sys/kernel" "$OSROOT/dev" "$OSROOT/usr/lib/wsl/lib"
  echo systemd >"$OSROOT/proc/1/comm"
  echo 6.6.87.2-microsoft-standard-WSL2 >"$OSROOT/proc/sys/kernel/osrelease"
  : >"$OSROOT/dev/dxg"
  : >"$OSROOT/usr/lib/wsl/lib/libcuda.so.1"
  write_gpu_shims "$CASE/gpubin"
  echo C95B321B61E88C1809C4F759DDCAE044F796ECB0 >"$STATE/nvidia-fpr"
  : >"$STATE/dpkg"
  : >"$STATE/docker-loaded"
}
# toolkit_installed: the four packages already there (an earlier run).
toolkit_installed() {
  printf '%s\n' nvidia-container-toolkit=1.20.1-1 nvidia-container-toolkit-base=1.20.1-1 \
    libnvidia-container-tools=1.20.1-1 libnvidia-container1=1.20.1-1 >"$STATE/dpkg"
}
NVIDIA_PKGS="nvidia-container-toolkit=1.20.1-1 nvidia-container-toolkit-base=1.20.1-1 libnvidia-container-tools=1.20.1-1 libnvidia-container1=1.20.1-1"
# The helper's record of its last failure, under the case's helper root.
GPU_FAILURE=var/lib/domovoi-gpu-runtime/last-failure
APT_UPDATE="apt-get -o Dpkg::Use-Pty=0 -o DPkg::Lock::Timeout=300 -q update"
# write_getent BIN: `getent passwd tester` says the service user's home is
# $CASE/home (the dashboard's GPU retry flag is under it).
write_getent() {
  mkdir -p "$1"
  cat >"$1/getent" <<SH
#!/usr/bin/env bash
[ "\${1-}" = passwd ] && [ "\${2-}" = tester ] || exit 2
echo "tester:x:1000:1000::$CASE/home:/bin/bash"
SH
  chmod +x "$1/getent"
}

write_root_shims() {  # pretend to be root: id says 0, runuser logs and runs
  local bin=$1
  mkdir -p "$bin"
  cat >"$bin/id" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -u ]; then echo 0; exit 0; fi
exec /usr/bin/id "$@"
SH
  cat >"$bin/runuser" <<'SH'
#!/usr/bin/env bash
# runuser -u USER -- CMD...
echo "runuser $1 $2 -- ${*:4}" >>"$SHIM_STATE/calls.log"
shift 3
exec "$@"
SH
  chmod +x "$bin"/*
}

write_venv() {
  local venv=$1
  mkdir -p "$venv/bin"
  cat >"$venv/bin/python" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -m ] && [ "${2-}" = pip ]; then
  shift 2
  echo "pip $*" >>"$SHIM_STATE/calls.log"
  if [ -f "$SHIM_STATE/fail-pip" ]; then echo "pip: resolution failed" >&2; exit 1; fi
  if [[ " $* " == *" install "* ]] && [ -f "$SHIM_STATE/pip-fail-when-head" ] \
      && [ "$("$SHIM_REAL_GIT" -C "$SHIM_REPO" rev-parse HEAD)" = "$(cat "$SHIM_STATE/pip-fail-when-head")" ]; then
    cat "$SHIM_STATE/pip-fail-output" >&2; exit 1
  fi
  for a in "$@"; do
    if [ "$a" = freeze ]; then
      printf 'requests==2.31.0\ntorch==2.14.0+cpu\nlocalthing @ file:///tmp/localthing.whl\n'
    fi
    if [ "$a" = uninstall ] && [ -f "$SHIM_STATE/pip-uninstall-output" ]; then
      cat "$SHIM_STATE/pip-uninstall-output"
      if [ -f "$SHIM_STATE/pip-uninstall-fails" ]; then exit 1; fi
    fi
    if [ "$a" = -r ]; then echo "pip-r-file: $(tr '\n' ' ' <"${!#}")" >>"$SHIM_STATE/calls.log"; fi
  done
  exit 0
fi
echo "python $*" >>"$SHIM_STATE/calls.log"
if [ "${1-}" = -m ] && [ "${2-}" = domovoi.egress ]; then
  # A checkout from before the internet setting: no such module.
  if [ -f "$SHIM_STATE/egress-missing" ]; then echo "No module named domovoi.egress" >&2; exit 1; fi
  cat "$SHIM_STATE/internet-policy" 2>/dev/null
  echo
  exit 0
fi
# `python -m domovoi.config_env_writer --get KEY`: KEY's value in the
# checkout's domovoi/.env the python-dotenv way (a quoted value may span
# lines, its quotes and escapes undone; a bare one ends at " #"; a key
# matches whatever its case; the last one wins), nothing when unset. A
# checkout from before the reader while config-env-writer-missing exists.
if [ "${1-}" = -m ] && [ "${2-}" = domovoi.config_env_writer ]; then
  if [ -f "$SHIM_STATE/config-env-writer-missing" ]; then echo "No module named domovoi.config_env_writer" >&2; exit 1; fi
  [ "${3-}" = --get ] && [ -n "${4-}" ] || { echo "usage: python -m domovoi.config_env_writer --get KEY" >&2; exit 2; }
  [ -f "$SHIM_REPO/domovoi/.env" ] || exit 0
  awk -v want="$4" -v sq="'" '
    { s = s $0 "\n" }
    END {
      want = toupper(want); n = length(s); i = 1; found = 0
      while (i <= n) {
        c = substr(s, i, 1)
        if (c == " " || c == "\t" || c == "\r" || c == "\n") { i++; continue }
        if (c == "#") { while (i <= n && substr(s, i, 1) != "\n") i++; continue }
        st = i
        while (i <= n && (c = substr(s, i, 1)) != "=" && c != "\n") i++
        key = substr(s, st, i - st)
        sub(/^export[ \t]+/, "", key); sub(/[ \t]+$/, "", key)
        if (c != "=") continue
        i++
        while (i <= n && ((c = substr(s, i, 1)) == " " || c == "\t")) i++
        q = substr(s, i, 1); v = ""
        if (q == "\"" || q == sq) {
          i++
          while (i <= n) {
            c = substr(s, i, 1)
            if (c == "\\" && i < n) {
              d = substr(s, i + 1, 1)
              if (q == "\"" && d == "n") v = v "\n"
              else if (q == "\"" && d == "t") v = v "\t"
              else if (d == q || d == "\\") v = v d
              else v = v c d
              i += 2; continue
            }
            if (c == q) { i++; break }
            v = v c; i++
          }
          while (i <= n && substr(s, i, 1) != "\n") i++
        } else {
          st = i
          while (i <= n && substr(s, i, 1) != "\n") i++
          v = substr(s, st, i - st)
          sub(/\r$/, "", v); sub(/[ \t]+#.*$/, "", v); sub(/[ \t]+$/, "", v)
        }
        if (toupper(key) == want) { val = v; found = 1 }
      }
      if (found) print val
    }' "$SHIM_REPO/domovoi/.env"
  exit 0
fi
# `python -m domovoi.env_bootstrap --repair`: what env-repair-output says
# (default: both secrets already set), or a failure while env-repair-fails.
if [ "${1-}" = -m ] && [ "${2-}" = domovoi.env_bootstrap ]; then
  if [ -f "$SHIM_STATE/env-repair-fails" ]; then
    echo "could not repair $SHIM_REPO/domovoi/.env: [Errno 13] Permission denied" >&2; exit 1
  fi
  cat "$SHIM_STATE/env-repair-output" 2>/dev/null \
    || echo "$SHIM_REPO/domovoi/.env: LETTA_TOKEN and SEARXNG_SECRET already set; left untouched"
  exit 0
fi
# The venv's Python version (sync_deps asks before using the lock):
# py-version, else 3.14.
if [ "${1-}" = -c ] && [[ ${2-} == *version_info* ]]; then
  cat "$SHIM_STATE/py-version" 2>/dev/null || echo 3.14
  exit 0
fi
if [ "${1-}" = -c ]; then
  d=$(cd "$(dirname "$0")/.." && pwd)/lib/site-packages; mkdir -p "$d"; printf '%s\n' "$d"
fi
SH
  chmod +x "$venv/bin/python"
}

g() { git -C "$REPO" "$@"; }

commit_all() { g add -A >/dev/null && g commit -q -m "$1" && g rev-parse HEAD; }

# new_case NAME: a fresh repo at commit A, shims, venv and state. Sets
# CASE, REPO, STATE, UPD, CORE_STATE, SHA_A and exports the shim env.
new_case() {
  CASE_NAME=$1
  CASE_FAILED=0
  CASE=$WORK/$1
  REPO=$CASE/repo
  STATE=$CASE/state
  UPD=$CASE/update
  CORE_STATE=$CASE/core-state
  mkdir -p "$REPO/domovoi/db/migrations" "$STATE" "$CORE_STATE"
  # The system root scripts/linux/os-jobs.sh sees (its test-root pair, set
  # by run_update): empty unless a case puts Ubuntu's units in it, so the
  # helper never looks at, let alone masks, the host's own units.
  OSROOT=$CASE/osroot
  mkdir -p "$OSROOT"
  write_shims "$CASE/bin"
  write_venv "$CASE/venv"
  : >"$STATE/calls.log"
  printf 'domovoi-postgres\ndomovoi-mpd-kitchen\ndomovoi-mpd-office\n' >"$STATE/containers"
  echo 1 >"$STATE/db-domovoi"
  echo "plugin_radio 1" >"$STATE/ledgers-domovoi"
  echo "radio|t|ok|" >"$STATE/registry-domovoi"
  # The test twin compose creates at initdb: no Flyway run there, but the
  # plugin runtime migrates it too.
  echo 0 >"$STATE/db-domovoi_test"
  echo "plugin_radio 1" >"$STATE/ledgers-domovoi_test"
  # The journal is already kept on disk (reconcile_journal has nothing to
  # do); the journal_* cases take this away.
  mkdir -p "$CASE/journald"
  cp "$HERE/../units/journald-domovoi.conf" "$CASE/journald/50-domovoi.conf"

  g init -q -b main
  printf '[project]\nname = "domovoi"\nversion = "0"\n' >"$REPO/pyproject.toml"
  printf 'numpy==2.4.6\n' >"$REPO/requirements.lock"
  printf 'FROM debian:bookworm-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  printf 'music_directory "/music"\n' >"$REPO/domovoi/mpd.conf"
  printf 'CREATE TABLE a (id int);\n' >"$REPO/domovoi/db/migrations/V001__a.sql"
  printf 'print("a")\n' >"$REPO/domovoi/app.py"
  # A bundled plugin with one migration, already applied (ledgers above).
  mkdir -p "$REPO/plugins/radio/migrations"
  printf 'CREATE TABLE stations (id bigserial PRIMARY KEY);\n' >"$REPO/plugins/radio/migrations/V001__stations.sql"
  SHA_A=$(commit_all A)
  RESULT=""

  export SHIM_STATE=$STATE SHIM_REPO=$REPO SHIM_OSROOT=$OSROOT
}

# run_update [extra PATH dir]: run the script against the current case.
# NO_BASH_CLOCK=1 runs it without $EPOCHREALTIME, the way a bash older than
# 5 would, so its clock is date(1) and a shim can play that. SIGNERS names
# the allowed-signers file (default: a path that does not exist, so the
# host's own file never gets a say); UPSTREAM_URL and UPSTREAM_BRANCH set
# the upstream pins.
run_update() {
  local extra_bin=${1-}
  local path=$CASE/bin:$PATH venv_env=(DOMOVOI_VENV="$CASE/venv") manage_env=() pin_env=() lock_env=() osjobs_env=() gpu_env=() journal_env=()
  local run=(bash "$SCRIPT")
  if [ -n "$extra_bin" ]; then path=$extra_bin:$path; fi
  if [ "${NO_VENV_ENV:-0}" = 1 ]; then venv_env=(); fi
  if [ -n "${MANAGE_SEARXNG:-}" ]; then manage_env=(DOMOVOI_MANAGE_SEARXNG="$MANAGE_SEARXNG"); fi
  if [ -n "${UPSTREAM_URL:-}" ]; then pin_env+=(DOMOVOI_UPSTREAM_URL="$UPSTREAM_URL"); fi
  if [ -n "${UPSTREAM_BRANCH:-}" ]; then pin_env+=(DOMOVOI_UPSTREAM_BRANCH="$UPSTREAM_BRANCH"); fi
  if [ -n "${USE_LOCK:-}" ]; then lock_env=(DOMOVOI_USE_LOCK="$USE_LOCK"); fi
  if [ -n "${MANAGE_OS_JOBS:-}" ]; then osjobs_env=(DOMOVOI_MANAGE_OS_JOBS="$MANAGE_OS_JOBS"); fi
  if [ -n "${MANAGE_GPU_RUNTIME:-}" ]; then gpu_env+=(DOMOVOI_MANAGE_GPU_RUNTIME="$MANAGE_GPU_RUNTIME"); fi
  if [ -n "${MANAGE_WAKE_TRAINER:-}" ]; then gpu_env+=(DOMOVOI_MANAGE_WAKE_TRAINER="$MANAGE_WAKE_TRAINER"); fi
  if [ -n "${WAKE_TRAINER_IMAGE:-}" ]; then gpu_env+=(DOMOVOI_WAKE_TRAINER_IMAGE="$WAKE_TRAINER_IMAGE"); fi
  if [ -n "${MANAGE_JOURNAL:-}" ]; then journal_env=(DOMOVOI_MANAGE_JOURNAL="$MANAGE_JOURNAL"); fi
  # Off unless a case asks (the added-packages cases): every other case
  # would otherwise ask this machine's own dpkg-query and apt-get.
  gpu_env+=(DOMOVOI_MANAGE_DOCKER_LOGS="${MANAGE_DOCKER_LOGS:-0}")
  gpu_env+=(DOMOVOI_MANAGE_PACKAGES="${MANAGE_PACKAGES:-0}")
  # Off unless a case asks (the cache_trim_* cases), so every other case's
  # step list stays as it is.
  gpu_env+=(DOMOVOI_MANAGE_CACHE_TRIM="${MANAGE_CACHE_TRIM:-0}")
  # Off unless a case asks (the ollama_access_* cases): every other case
  # would otherwise ask this machine's own getent about an ollama group.
  gpu_env+=(DOMOVOI_MANAGE_OLLAMA_ACCESS="${MANAGE_OLLAMA_ACCESS:-0}")
  # Off unless a case asks (the fh_firewall_* cases), the same way.
  gpu_env+=(DOMOVOI_MANAGE_FH_FIREWALL="${MANAGE_FH_FIREWALL:-0}")
  # Off unless a case asks (the memory_limits_* cases), the same way.
  gpu_env+=(DOMOVOI_MANAGE_MEMORY_LIMITS="${MANAGE_MEMORY_LIMITS:-0}")
  # Off unless a case asks (the ollama_parallel_* cases), the same way.
  gpu_env+=(DOMOVOI_MANAGE_OLLAMA_PARALLEL="${MANAGE_OLLAMA_PARALLEL:-0}")
  # reconcile_ollama_release: the ollama_release_* cases' own pin document;
  # without a Domovoi ollama.service in the case's root it does nothing.
  gpu_env+=(DOMOVOI_TEST_OLLAMA_PIN_DOC="${OLLAMA_PIN_DOC:-}" \
    DOMOVOI_OLLAMA_UPGRADE_START_WAIT=2 DOMOVOI_OLLAMA_UPGRADE_QUIET_SAMPLE=0 \
    DOMOVOI_OLLAMA_UPGRADE_QUIET_WAIT="${OLLAMA_QUIET_WAIT:-2}" DOMOVOI_OLLAMA_UPGRADE_WORK_KB="${OLLAMA_NEED_KB:-0}" DOMOVOI_OLLAMA_UPGRADE_PREFIX_KB=0)
  # Unset, EPOCHREALTIME is an ordinary (empty) variable in that shell.
  if [ "${NO_BASH_CLOCK:-0}" = 1 ]; then run=(bash -c 'unset EPOCHREALTIME; . "$0"' "$SCRIPT"); fi
  # The script as the update verifier runs it (scripts/linux/update-verifier.sh):
  # this tree's scripts/linux as the verified copy of the case's HEAD, the
  # checkout itself standing in for the verifier's mirror. VERIFIED=0
  # starts it the old way instead (as a unit from before the verifier, or a
  # run by hand), for the cases about the verifier itself; VERIFIED_SHA
  # overrides the commit it is told it is.
  # UNIT=1 runs what domovoi-update.service runs now instead: the
  # verifier's prepare (ExecStartPre), then its run (ExecStart); UNIT=prepare
  # or UNIT=run one of them.
  local verifier=$HERE/../update-verifier.sh
  case ${UNIT:-0} in
    1) run=(bash -c 'bash "$0" prepare && exec bash "$0" run' "$verifier") ;;
    prepare|run) run=(bash "$verifier" "$UNIT") ;;
  esac
  local verified_env=() head_now
  if [ "${VERIFIED:-1}" = 1 ] && [ "${UNIT:-0}" = 0 ] && head_now=$(git -C "$REPO" rev-parse -q --verify HEAD 2>/dev/null); then
    # A stand-in for the verifier's copy: this repository's scripts (so the
    # script runs from "the copy") and compose file, and the commit's own
    # Dockerfile.mpd, which rebuild_mpd builds from (round 7, MAINREV-1).
    local real vcopy=$CASE/verified
    real=$(cd "$HERE/../../.." && pwd)
    rm -rf -- "$vcopy" && mkdir -p "$vcopy/domovoi"
    ln -s "$real/scripts" "$vcopy/scripts"
    ln -s "$real/docs" "$vcopy/docs"
    cp "$real/domovoi/docker-compose.yml" "$vcopy/domovoi/docker-compose.yml"
    git -C "$REPO" show "${VERIFIED_SHA:-$head_now}:domovoi/Dockerfile.mpd" >"$vcopy/domovoi/Dockerfile.mpd" 2>/dev/null \
      || rm -f -- "$vcopy/domovoi/Dockerfile.mpd"
    verified_env=(DOMOVOI_VERIFIED_SHA="${VERIFIED_SHA:-$head_now}" DOMOVOI_VERIFIED_DIR="$vcopy")
  fi
  RC=0
  env -u DOMOVOI_VERIFIED_SHA -u DOMOVOI_VERIFIED_DIR -u DOMOVOI_VERIFIED_MIRROR \
    -u DOMOVOI_VENV -u DOMOVOI_MANAGE_SEARXNG -u DOMOVOI_REVOKED_SIGNERS \
    -u DOMOVOI_UPSTREAM_URL -u DOMOVOI_UPSTREAM_BRANCH -u DOMOVOI_USE_LOCK -u DOMOVOI_MANAGE_OS_JOBS \
    -u DOMOVOI_MANAGE_GPU_RUNTIME -u DOMOVOI_MANAGE_WAKE_TRAINER -u DOMOVOI_WAKE_TRAINER_IMAGE \
    -u DOMOVOI_MANAGE_JOURNAL -u DOMOVOI_MANAGE_PACKAGES -u DOMOVOI_MANAGE_CACHE_TRIM \
    -u DOMOVOI_MANAGE_OLLAMA_ACCESS -u DOMOVOI_MANAGE_OLLAMA_PARALLEL -u DOMOVOI_MANAGE_OLLAMA_RELEASE -u DOMOVOI_MANAGE_MEMORY_LIMITS -u DOMOVOI_MANAGE_DOCKER_LOGS -u DOMOVOI_OFFLINE_SOURCE -u DOMOVOI_RELEASE_KEY PATH="$path"     ${RELEASE_KEY:+DOMOVOI_RELEASE_KEY="$RELEASE_KEY"}     DOMOVOI_REPO_DIR="$REPO" \
    DOMOVOI_PROVISION_ROOT="$OSROOT" DOMOVOI_PROVISION_TEST_HARNESS=1 \
    ${venv_env[@]+"${venv_env[@]}"} \
    ${manage_env[@]+"${manage_env[@]}"} \
    ${pin_env[@]+"${pin_env[@]}"} \
    ${lock_env[@]+"${lock_env[@]}"} \
    ${osjobs_env[@]+"${osjobs_env[@]}"} \
    ${gpu_env[@]+"${gpu_env[@]}"} \
    ${journal_env[@]+"${journal_env[@]}"} \
    ${verified_env[@]+"${verified_env[@]}"} \
    DOMOVOI_UPDATE_RUN_DIR="$CASE/run" \
    DOMOVOI_ALLOWED_SIGNERS="${SIGNERS:-$CASE/no-allowed-signers}" \
    DOMOVOI_UPDATE_DIR="$UPD" \
    DOMOVOI_OFFLINE_KIT_DIR="${OFFLINE_KIT_DIR:-$CASE/no-offline-kit}" \
    DOMOVOI_TEST_RELEASE_KEY="$(cut -d' ' -f1-2 "$CASE/release-key.pub" 2>/dev/null)" \
    DOMOVOI_USER=tester \
    DOMOVOI_CORE_STATE_DIR="$CORE_STATE" \
    DOMOVOI_CORE_DROPIN_DIR="$CASE/dropins" \
    DOMOVOI_WEB_DROPIN_DIR="$CASE/web-dropins" \
    DOMOVOI_JOURNALD_DROPIN_DIR="$CASE/journald" \
    DOMOVOI_UPDATE_HEALTH_TIMEOUT=1 \
    DOMOVOI_UPDATE_HEALTH_INTERVAL=0.2 \
    DOMOVOI_UPDATE_STOP_TIMEOUT="${STOP_TIMEOUT:-5}" \
    DOMOVOI_UPDATE_STOP_KILL_WAIT=1 \
    DOMOVOI_UPDATE_KEEP_BACKUPS="${KEEP_BACKUPS:-5}" \
    DOMOVOI_UPDATE_SEARXNG_DETACH="${SEARXNG_DETACH:-0}" \
    DOMOVOI_UPDATE_SEARXNG_TIMEOUT="${SEARXNG_TIMEOUT:-300}" \
    DOMOVOI_UPDATE_TRAINER_DETACH="${TRAINER_DETACH:-0}" \
    DOMOVOI_UPDATE_TRAINER_TIMEOUT="${TRAINER_TIMEOUT:-1800}" \
    "${run[@]}" >"$CASE/output.log" 2>&1 || RC=$?
  RESULT=$UPD/last-result.json
}

# A top-level field of the result, as raw JSON ("ok", true, null, 3 ...).
field() { sed -n "s/^  \"$1\": \(.*\)$/\1/p" "$RESULT" | sed 's/,$//'; }

# The retired-packages list as the script has it, recorded in UPD as a
# clean uninstall would: a case about something else then sees no pip
# uninstall from an update whose dependencies didn't change.
record_retired_list() {
  local RETIRED_PACKAGES
  eval "$(sed -n '/^RETIRED_PACKAGES=(/,/)/p' "$SCRIPT")"
  mkdir -p "$UPD" && printf '%s
' "${RETIRED_PACKAGES[*]}" >"$UPD/retired-packages"
}

called() { grep -qF -- "$1" "$STATE/calls.log"; }
not_said() { ! grep -qF -- "$1" "$CASE/output.log"; }
not_called() { ! grep -qF -- "$1" "$STATE/calls.log"; }
line_of() { grep -nF -- "$1" "$STATE/calls.log" | head -n 1 | cut -d: -f1; }
before() {  # before A B: the first call matching A precedes the first matching B
  local a b
  a=$(line_of "$1"); b=$(line_of "$2")
  [ -n "$a" ] && [ -n "$b" ] && [ "$a" -lt "$b" ]
}
again_after() {  # again_after A B: some call matching B comes after the first matching A
  local a b
  a=$(line_of "$1"); b=$(grep -nF -- "$2" "$STATE/calls.log" | tail -n 1 | cut -d: -f1)
  [ -n "$a" ] && [ -n "$b" ] && [ "$b" -gt "$a" ]
}
eq() { [ "$1" = "$2" ] || { echo "      expected [$2], got [$1]"; return 1; }; }
step_is() { grep -qF "{\"name\": \"$1\", \"status\": \"$2\"" "$RESULT"; }  # step_is NAME STATUS
step_is_timed() { grep -qF "{\"name\": \"$1\", \"status\": \"ok\", \"duration_sec\": $2," "$RESULT"; }  # step_is_timed NAME SECONDS
file_is() { [ -f "$1" ] && eq "$(tr -d '[:space:]' <"$1")" "$2"; }
# step_took_under NAME SECONDS: the step's recorded duration is below SECONDS.
step_took_under() {
  local d
  d=$(grep -o "{\"name\": \"$1\", \"status\": \"[a-z_]*\", \"duration_sec\": [0-9.]*" "$RESULT" \
    | head -n 1 | sed 's/.*"duration_sec": //')
  [ -n "$d" ] && [ "${d%.*}" -lt "$2" ] || { echo "      $1 took [$d], expected under ${2}s"; return 1; }
}
# The result's steps by name, in order, on one line.
step_names() { grep -o '{"name": "[a-z-]*"' "$RESULT" | sed 's/^{"name": "//; s/"$//' | tr '\n' ' ' | sed 's/ $//'; }

valid_json() {
  [ -n "${HARNESS_PYTHON:-}" ] || return 0
  local p=$RESULT py=$HARNESS_PYTHON
  if command -v cygpath >/dev/null 2>&1; then p=$(cygpath -w "$RESULT"); py=$(cygpath -u "$py"); fi
  "$py" -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); assert isinstance(d, dict) and isinstance(d["steps"], list)' "$p"
}

# durations_within SECONDS [AT_LEAST]: the result has AT_LEAST (1)
# durations, and every one is a plain N.NNN no longer than SECONDS.
durations_within() {
  local d n=0 bad=0
  while IFS= read -r d; do
    n=$((n + 1))
    if ! [[ $d =~ ^[0-9]{1,6}\.[0-9]{3}$ ]] || [ "${d%.*}" -gt "$1" ]; then
      echo "      duration $d is not a plain N.NNN of at most ${1}s"; bad=1
    fi
  done < <(grep -o '"duration_sec": [^,}]*' "$RESULT" | sed 's/^"duration_sec": //')
  [ "$n" -ge "${2:-1}" ] || { echo "      $n durations, expected at least ${2:-1}"; bad=1; }
  [ "$bad" = 0 ]
}

end_case() {
  # RESULT is empty in a case that never ran the script.
  if [ -n "$RESULT" ]; then
    check "result file is valid JSON" valid_json
    # Whatever date(1) the host has (uutils on Ubuntu 26.04), no case here
    # runs for anything like an hour.
    check "every duration is plausible" durations_within 3600
  fi
  if [ "$CASE_FAILED" = 0 ]; then
    PASSED=$((PASSED + 1)); echo "ok   $CASE_NAME"
  else
    FAILED=$((FAILED + 1)); echo "FAIL $CASE_NAME"
    echo "    --- calls"; sed 's/^/    /' "$STATE/calls.log"
    echo "    --- output"; sed 's/^/    /' "$CASE/output.log"
    [ -f "$RESULT" ] && { echo "    --- result"; sed 's/^/    /' "$RESULT"; }
  fi
}

# not_installed_said HEAD PREV: the error of a refusal whose checkout a
# pull had already moved off PREV, the commit root's applied_sha names
# (R7F-UPDATE-1): it says first that the files on disk are a commit that
# was not installed, that the services start from them at their next
# restart, and the command that moves them back, all within the 500
# characters the core keeps of an error (git_version._ERROR_MAX_CHARS; 501
# here for the JSON quote). The checkout's path once, single-quoted (a
# path with a space pastes whole), the SHA followed by a
# space (a full stop copied with it would be "unknown revision"). And never
# "nothing was changed".
not_installed_said() {
  local e; e=$(field error)
  check "says it was not installed" eq "$(printf '%s' "$e" | grep -c '^"Not installed. ')" 1
  check "names the commit on disk" eq "$(printf '%s' "$e" | grep -cF "The files on disk are at ${1:0:12}, a commit that was not installed")" 1
  check "says the services start from them" eq "$(printf '%s' "$e" | grep -cF "will start from them at their next restart (a reboot or a crash too)")" 1
  check "gives the command, in the first 500 characters" eq "$(printf '%s' "$e" | cut -c1-501 | grep -cF "To move them back to ${2:0:12}, the commit last installed, run: ")" 1
  check "the command itself, the SHA followed by a space" eq "$(printf '%s' "$e" | cut -c1-501 | grep -cF "run: sudo -u tester git -C '$REPO' reset --keep $2 (Why: ")" 1
  check "no full stop right after the SHA" eq "$(printf '%s' "$e" | grep -cF "$2.")" 0
  check "the checkout's path named once" eq "$(printf '%s' "$e" | grep -oF "$REPO" | wc -l | tr -d ' ')" 1
  check "never says nothing was changed" eq "$(printf '%s' "$e" | grep -ci 'nothing was changed')" 0
}

# no_record_said HEAD: the error of a refusal on a box with no record of
# root's (applied_sha) of the commit it last installed: what is known, no
# command (the core's pull record and ORIG_HEAD are the service user's to
# write), and never "nothing was changed".
no_record_said() {
  local e; e=$(field error)
  check "says it was not installed" eq "$(printf '%s' "$e" | grep -c '^"Not installed. Root ran nothing, and this box has no record of the commit it last installed (git reflog shows recent moves)')" 1
  check "names the commit on disk" eq "$(printf '%s' "$e" | grep -cF "The files on disk are at ${1:0:12}, and Domovoi's services will start from them at their next restart. Why: ")" 1
  check "no command" eq "$(printf '%s' "$e" | grep -c 'reset --keep')" 0
  check "never says nothing was changed" eq "$(printf '%s' "$e" | grep -ci 'nothing was changed')" 0
}

# nothing_changed_said: the error of a refusal whose checkout is the
# commit last installed: "so nothing was changed", as before.
nothing_changed_said() {
  check "says nothing was changed" eq "$(field error | grep -c 'so nothing was changed')" 1
  check "no not-installed warning" eq "$(field error | grep -c 'Not installed')" 0
}

# ─── cases ───────────────────────────────────────────────────────────────

case_noop_restart() {
  new_case noop_restart
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode restart" eq "$(field mode)" '"restart"'
  check "prev from applied_sha" eq "$(field prev_source)" '"applied"'
  check "stops web then core" called "systemctl stop domovoi-web.service domovoi-core.service"
  check "starts core and web" called "systemctl start domovoi-core.service domovoi-web.service"
  check "health-checks core" called "curl http://127.0.0.1:6370/v1/health"
  check "health-checks web" called "curl http://127.0.0.1:6369/api/health"
  check "no backup on a plain restart" not_called "pg_dump"
  check "no pip on a plain restart" not_called "pip "
  check "no docker build on a plain restart" not_called "docker build"
  # The dashboard's "Restart Domovoi" with nothing waiting: Postgres answers
  # with the checkout's one migration applied, so no Flyway run either.
  check "asks Flyway's history what is applied" called "WHERE success AND type = 'SQL' AND version IS NOT NULL"
  check "no migrations on a plain restart" not_called "systemctl restart domovoi-db.service"
  check "nothing but the restart's own steps, after the signature check" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "the helper secrets are checked, before the stop" before "python -m domovoi.env_bootstrap --repair" "systemctl stop"
  check "migration count recorded" eq "$(field migrations_before)" 1
  check "and left as it was" eq "$(field migrations_after)" 1
  check "applied_sha unchanged" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_noop_without_any_history() {
  new_case noop_without_any_history
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode restart" eq "$(field mode)" '"restart"'
  check "prev falls back to HEAD" eq "$(field prev_source)" '"head"'
  check "no migrations: the database has them all" not_called "systemctl restart domovoi-db.service"
  check "a healthy restart records the baseline" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# The checkout ships a migration the database never got (domovoi-db last
# ran before it was there): the plain restart still runs Flyway, as every
# plain restart did before it learned to leave the database alone.
case_noop_restart_migrates_a_database_behind_the_checkout() {
  new_case noop_restart_migrates_a_database_behind_the_checkout
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo 0 >"$STATE/db-domovoi"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "still a plain restart" eq "$(field mode)" '"restart"'
  check "runs Flyway through domovoi-db" called "systemctl restart domovoi-db.service"
  check "with core and web stopped" before "systemctl stop" "systemctl restart domovoi-db.service"
  check "before they start" before "systemctl restart domovoi-db.service" "systemctl start domovoi-core.service"
  check "the step says why" grep -qF \
    '"name": "migrate", "status": "ok", "duration_sec": ' "$RESULT"
  check "in words" grep -qF '"detail": "0 of the 1 migrations in the checkout applied"' "$RESULT"
  check "migrations before" eq "$(field migrations_before)" 0
  check "and after" eq "$(field migrations_after)" 1
  check "still no backup" not_called "pg_dump"
  check "still no pip" not_called "pip "
  end_case
}

# Postgres isn't answering (its container stopped): restarting domovoi-db
# brings it back, as the plain restart always did.
case_noop_restart_brings_postgres_back() {
  new_case noop_restart_brings_postgres_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$STATE/pg-down"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "restarts domovoi-db" called "systemctl restart domovoi-db.service"
  check "the step says why" grep -qF '"detail": "Postgres did not answer with its Flyway history"' "$RESULT"
  check "Postgres is back" test ! -f "$STATE/pg-down"
  check "count unknown before" eq "$(field migrations_before)" null
  check "known after" eq "$(field migrations_after)" 1
  end_case
}

# A baseline row in Flyway's history is a row, not a migration: count(*)
# matches the checkout's one file, but nothing was applied.
case_noop_restart_a_baseline_row_is_not_a_migration() {
  new_case noop_restart_a_baseline_row_is_not_a_migration
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo 0 >"$STATE/db-domovoi"
  echo 1 >"$STATE/extra-rows-domovoi"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "runs Flyway" called "systemctl restart domovoi-db.service"
  check "the step says why" grep -qF '"detail": "0 of the 1 migrations in the checkout applied"' "$RESULT"
  end_case
}

case_deps_changed_as_root() {
  new_case deps_changed_as_root
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps")
  write_root_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "deps_changed" eq "$(field deps_changed)" true
  check "mpd not changed" eq "$(field mpd_changed)" false
  check "from A" eq "$(field from_sha)" "\"$SHA_A\""
  check "to B" eq "$(field to_sha)" "\"$sha_b\""
  check "backs up through the postgres container" called "docker exec domovoi-postgres pg_dump -Fc -U domovoi domovoi"
  check "verifies the dump" called "pg_restore --list"
  check "backup before stopping anything" before "pg_dump" "systemctl stop"
  check "stops before syncing" before "systemctl stop" "install -e"
  check "snapshots the venv" called "pip --disable-pip-version-check --no-input freeze --exclude-editable"
  check "no torch step since 1.3.0" not_called "install torch"
  check "then the production extras" called "pip --disable-pip-version-check --no-input install -e .[real-clients,voice-profile]"
  check "no dev extra on a server" not_called "dev,"
  check "the lock is opt-in: the step has no detail, as before it existed" \
    grep -qE '\{"name": "sync-deps", "status": "ok", "duration_sec": [0-9.]+, "detail": null\}' "$RESULT"
  check "nothing asks which Python the venv runs" not_called "python -c import sys; print"
  check "syncs before migrating" before "install -e" "systemctl restart domovoi-db.service"
  check "migrates before starting" before "systemctl restart domovoi-db.service" "systemctl start domovoi-core.service"
  check "git runs as the service user" called "runuser -u tester -- git -C $REPO"
  check "every git call goes through runuser" eq \
    "$(grep -c '^runuser -u tester -- git ' "$STATE/calls.log")" "$(grep -c '^git ' "$STATE/calls.log")"
  check "pip runs as the service user" called "runuser -u tester -- $CASE/venv/bin/python -m pip"
  check "systemctl does not go through runuser" not_called "runuser -u tester -- systemctl"
  check "no MPD rebuild" not_called "docker build"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  check "one backup kept" eq "$(ls "$UPD/backups" | grep -c '^pre-.*Z\.dump$')" 1
  check "backs up the test twin too" called "docker exec domovoi-postgres pg_dump -Fc -U domovoi domovoi_test"
  check "one test backup kept" eq "$(ls "$UPD/backups" | grep -c '^pre-.*Z\.test\.dump$')" 1
  check "both dumps verified" eq "$(grep -c '^pg_restore --list' "$STATE/calls.log")" 2
  check "test backup in the result" eq "$(field test_backup | grep -c '\.test\.dump"$')" 1
  check "no test restore on success" eq "$(field test_db_restored)" false
  check "no bad_sha" eq "$(field bad_sha)" null
  end_case
}

case_mpd_changed() {
  new_case mpd_changed
  record_retired_list
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mpd_changed" eq "$(field mpd_changed)" true
  check "deps not changed" eq "$(field deps_changed)" false
  # From the verified copy (the harness hands the run the real repository
  # as DOMOVOI_VERIFIED_DIR), never the working tree (round 7, MAINREV-1).
  local vdir=$CASE/verified/domovoi
  check "builds like mpd_provisioner, from the verified copy" called " -t domovoi-mpd:latest -f $vdir/Dockerfile.mpd $vdir"
  check "not from the working tree" not_called "-f $REPO/domovoi/Dockerfile.mpd"
  check "the record says so" grep -qx '  "input": "verified-copy",' "$UPD/mpd-image.json"
  check "with an iidfile" called "docker build --iidfile "
  check "removes room kitchen" called "docker rm -f domovoi-mpd-kitchen"
  check "removes room office" called "docker rm -f domovoi-mpd-office"
  check "stops a room first so it saves its place" before "docker stop -t 15 domovoi-mpd-kitchen" "docker rm -f domovoi-mpd-kitchen"
  check "leaves postgres alone" not_called "docker rm -f domovoi-postgres"
  check "rebuild while core is stopped" before "systemctl stop" "docker build"
  check "rebuild before core starts" before "docker build" "systemctl start domovoi-core.service"
  check "no pip" not_called "pip "
  end_case
}

# The update unit records the music player image it built in
# DOMOVOI_UPDATE_DIR/mpd-image.json (root's, 0644): the core's container
# guard takes exactly that image, and no other, as Domovoi's own. On
# 2026-10-25 a rebuilt domovoi-mpd:latest that nothing named was reported
# as tampering when the next room was set up. Written after the build and
# before a room's player is removed or the core starts again, so no player
# can be made from the new image before the record exists.
rec_field() { sed -n "s/^  \"$1\": \(.*\)$/\1/p" "$UPD/mpd-image.json" | sed 's/,$//'; }
dockerfile_id() { printf 'sha256:%s' "$(printf "$1" | sha256sum | cut -c1-64)"; }
case_mpd_record_written() {
  new_case mpd_record_written
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  local sha_b; sha_b=$(commit_all "B: mpd")
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the record is there" test -f "$UPD/mpd-image.json"
  check "by the update" eq "$(rec_field by)" '"update"'
  check "names the image the build left" eq "$(rec_field image_id)" "\"$(dockerfile_id 'FROM debian:trixie-slim\n')\""
  check "and the tag" eq "$(rec_field tag)" '"domovoi-mpd:latest"'
  check "this run's (its started_at)" eq "$(rec_field run_started_at)" "$(field started_at)"
  check "the commit it updated to" eq "$(rec_field to_sha)" "\"$sha_b\""
  check "a UTC stamp" grep -Eq '^  "built_at": "[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",$' "$UPD/mpd-image.json"
  check "readable by everyone, written by its owner only" eq "$(stat -c %a "$UPD/mpd-image.json")" 644
  check "no temp file left" eq "$(ls -a "$UPD" | grep -c '^\.mpd-image')" 0
  check "the ID read after the build" before "docker build --iidfile" "docker image inspect -f {{.Id}} domovoi-mpd:latest"
  check "the build's output reaches the journal" said "load build definition from Dockerfile.mpd (shim)"
  local iiddir; iiddir=$(sed -n 's/^docker build --iidfile \([^ ]*\)\/iid .*/\1/p' "$STATE/calls.log" | head -n 1)
  check "the iidfile's directory is gone" test -n "$iiddir" -a ! -e "$iiddir"
  check "mpd_record says recorded" eq "$(field mpd_record)" '"recorded"'
  check "by root's own docker, not the service user's" not_called "runuser -u tester -- docker image inspect"
  check "recorded before a room's player goes" before "docker image inspect -f {{.Id}} domovoi-mpd:latest" "docker rm -f domovoi-mpd-kitchen"
  check "recorded before the core starts" before "docker image inspect -f {{.Id}} domovoi-mpd:latest" "systemctl start domovoi-core.service"
  check "says so" grep -qF "as the music player image this update built" "$CASE/output.log"
  if [ -n "${HARNESS_PYTHON:-}" ]; then
    local p=$UPD/mpd-image.json py=$HARNESS_PYTHON
    if command -v cygpath >/dev/null 2>&1; then p=$(cygpath -w "$p"); py=$(cygpath -u "$py"); fi
    check "the record is valid JSON" "$py" -c 'import json,sys; d=json.load(open(sys.argv[1], encoding="utf-8")); assert d["by"] == "update" and d["image_id"].startswith("sha256:")' "$p"
  fi
  end_case
}

# On Docker's containerd image store (Docker 29's default) `docker build -q`
# prints the image's config digest and the image ID is another digest: the
# record holds the ID, what the container guard compares, once root's own
# look at the tag finds the printed digest as that image's config.
case_mpd_record_containerd_store() {
  new_case mpd_record_containerd_store
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  touch "$STATE/mpd-store-containerd"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the record holds the image ID" eq "$(rec_field image_id)" "\"$(cat "$STATE/image-domovoi-mpd_latest")\""
  check "not the config digest" test "$(rec_field image_id)" != "\"$(dockerfile_id 'FROM debian:trixie-slim\n')\""
  check "root's look at the image's descriptor" called "docker image inspect -f {{json .Descriptor}} domovoi-mpd:latest"
  end_case
}

# What the build printed (the service user's docker CLI) and what root's
# docker says the tag names must agree, or nothing is recorded (and an
# earlier record is gone): the guard falls back to mpd_changed.
case_mpd_record_refused_when_the_build_and_root_disagree() {
  new_case mpd_record_refused_when_the_build_and_root_disagree
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '{"by": "update", "image_id": "sha256:%s"}\n' "$(printf 'a%.0s' $(seq 64))" >"$UPD/mpd-image.json"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  echo "sha256:$(printf 'c%.0s' $(seq 64))" >"$STATE/mpd-build-prints"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no record" test ! -e "$UPD/mpd-image.json"
  check "mpd_record says unconfirmed" eq "$(field mpd_record)" '"unconfirmed"'
  check "says why" grep -qF "not recorded for the container guard" "$CASE/output.log"
  check "the rooms still go" called "docker rm -f domovoi-mpd-kitchen"
  end_case
}

# The iidfile is the service user's: root reads it only as a regular file,
# never through a link (which could point it at a file of root's).
case_mpd_record_refused_through_a_link() {
  new_case mpd_record_refused_through_a_link
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  touch "$STATE/mpd-iid-link"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no record" test ! -e "$UPD/mpd-image.json"
  check "mpd_record says unconfirmed" eq "$(field mpd_record)" '"unconfirmed"'
  check "says what it read: nothing" grep -qF "the build wrote no image ID" "$CASE/output.log"
  end_case
}

# A build that fails takes the last run's record with it: after the
# rollback the record never names an image that isn't this run's.
case_mpd_record_stale_one_removed_by_a_failed_build() {
  new_case mpd_record_stale_one_removed_by_a_failed_build
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '{"by": "update", "image_id": "sha256:%s"}\n' "$(printf 'a%.0s' $(seq 64))" >"$UPD/mpd-image.json"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  touch "$STATE/fail-docker-build"
  run_update
  # (The shim's builds all fail, the rollback's too.)
  check "the update failed" eq "$(field status)" '"rollback_failed"'
  check "the build was tried" called "docker build --iidfile"
  check "no mpd_record for a build that failed" eq "$(field mpd_record)" null
  check "no record left" test ! -e "$UPD/mpd-image.json"
  end_case
}

# As root (the unit's own run): the build, and the directory its iidfile
# goes in, are the service user's; root reads the file and makes the record.
case_mpd_record_as_root() {
  new_case mpd_record_as_root
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  write_root_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "the directory is the service user's own" called "runuser -u tester -- mktemp -d"
  check "the build is the service user's" called "runuser -u tester -- docker build --iidfile "
  check "and so is the clean-up" called "runuser -u tester -- rm -rf -- "
  check "root's own look at the tag" not_called "runuser -u tester -- docker image inspect"
  check "recorded" eq "$(rec_field image_id)" "\"$(dockerfile_id 'FROM debian:trixie-slim\n')\""
  check "mpd_record says recorded" eq "$(field mpd_record)" '"recorded"'
  end_case
}

# An image ID that can't be read after the build leaves no record (the
# guard then falls back to the run's mpd_changed), says so, and fails
# nothing.
case_mpd_record_unreadable_id() {
  new_case mpd_record_unreadable_id
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  touch "$STATE/mpd-build-no-id"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "mpd_changed" eq "$(field mpd_changed)" true
  check "no record" test ! -e "$UPD/mpd-image.json"
  check "mpd_record says unconfirmed" eq "$(field mpd_record)" '"unconfirmed"'
  check "says why" grep -qF "not recorded for the container guard" "$CASE/output.log"
  check "the rooms still go" called "docker rm -f domovoi-mpd-kitchen"
  end_case
}

# A rollback that rebuilds the old image records that one: the record names
# the image the tag ends on, under the same run.
case_mpd_record_follows_the_rollback() {
  new_case mpd_record_follows_the_rollback
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: mpd + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "rolled back" eq "$(field status)" '"rolled_back"'
  check "built twice" eq "$(grep -c '^docker build --iidfile [^ ]* -t domovoi-mpd:latest' "$STATE/calls.log")" 2
  check "the record names the rollback's image" eq "$(rec_field image_id)" "\"$(dockerfile_id 'FROM debian:bookworm-slim\n')\""
  check "under the same run" eq "$(rec_field run_started_at)" "$(field started_at)"
  end_case
}

# Nothing built, nothing recorded: an update that leaves the music player
# alone, and a plain restart, leave an earlier record as it was.
case_mpd_record_untouched_without_a_build() {
  new_case mpd_record_untouched_without_a_build
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '{"by": "update", "image_id": "sha256:%s"}\n' "$(printf 'a%.0s' $(seq 64))" >"$UPD/mpd-image.json"
  cp "$UPD/mpd-image.json" "$CASE/record-before"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code only" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no build" not_called "docker build"
  check "the record is as it was" cmp -s "$UPD/mpd-image.json" "$CASE/record-before"
  run_update
  check "a plain restart" eq "$(field mode)" '"restart"'
  check "still as it was" cmp -s "$UPD/mpd-image.json" "$CASE/record-before"
  end_case
}

# A forward re-sync uninstalls what the release stopped using (piper-tts,
# GPL); pip never would. A step only when something went, and never in a
# rollback, whose older checkout still needs it.
case_retired_packages_uninstalled() {
  new_case retired_packages_uninstalled
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["onnxruntime"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  printf 'Found existing installation: piper-tts 1.8.0\nUninstalling piper-tts-1.8.0:\n  Successfully uninstalled piper-tts-1.8.0\nWARNING: Skipping piper-phonemize as it is not installed.\n' \
    >"$STATE/pip-uninstall-output"
  write_root_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "uninstalls the retired packages" called "pip --disable-pip-version-check --no-input uninstall -y piper-tts piper-phonemize"
  check "after the re-sync" before "install -e" "uninstall -y piper-tts"
  check "before the services start" before "uninstall -y piper-tts" "systemctl start domovoi-core.service"
  check "as the service user" called "runuser -u tester -- $CASE/venv/bin/python -m pip --disable-pip-version-check --no-input uninstall"
  check "the step names what went" grep -qF '"name": "drop-retired-packages", "status": "ok"' "$RESULT"
  check "and only that" grep -qF '"detail": "uninstalled piper-tts-1.8.0 (no longer used)"' "$RESULT"
  end_case
}

# edge-tts (LGPL) joined the list on 2026-10-12 when the Microsoft Edge
# online voices were dropped: uninstalled with the others, the same way.
case_retired_packages_include_edge_tts() {
  new_case retired_packages_include_edge_tts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["onnxruntime"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps without edge-tts" >/dev/null
  printf 'WARNING: Skipping piper-tts as it is not installed.\nWARNING: Skipping piper-phonemize as it is not installed.\nFound existing installation: edge-tts 7.2.8\nUninstalling edge-tts-7.2.8:\n  Successfully uninstalled edge-tts-7.2.8\n' \
    >"$STATE/pip-uninstall-output"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "asks pip for all three" called "pip --disable-pip-version-check --no-input uninstall -y piper-tts piper-phonemize edge-tts"
  check "after the re-sync" before "install -e" "uninstall -y piper-tts piper-phonemize edge-tts"
  check "before the services start" before "uninstall -y piper-tts piper-phonemize edge-tts" "systemctl start domovoi-core.service"
  check "the step names edge-tts" grep -qF '"detail": "uninstalled edge-tts-7.2.8 (no longer used)"' "$RESULT"
  end_case
}

# torch and resemblyzer joined the list in 1.3.0, when voice ID moved to an
# ONNX speaker model: uninstalled with the others, the same way.
case_retired_packages_include_torch() {
  new_case retired_packages_include_torch
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["onnxruntime"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps without torch" >/dev/null
  printf 'Found existing installation: torch 2.14.1+cpu\nUninstalling torch-2.14.1+cpu:\n  Successfully uninstalled torch-2.14.1+cpu\nFound existing installation: Resemblyzer 0.1.4\nUninstalling Resemblyzer-0.1.4:\n  Successfully uninstalled Resemblyzer-0.1.4\n' \
    >"$STATE/pip-uninstall-output"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "asks pip for torch and resemblyzer too" called "uninstall -y piper-tts piper-phonemize edge-tts torch resemblyzer"
  check "after the re-sync" before "install -e" "uninstall -y piper-tts"
  check "the step names both" grep -qF '"detail": "uninstalled torch-2.14.1+cpu Resemblyzer-0.1.4 (no longer used)"' "$RESULT"
  end_case
}

# The 2026-10-15 licence clean-up (mutagen, python-mpd2, lameenc, librosa
# and what only it brought, PyAV) joined the list in 1.4.1. A house that
# re-synced long ago gets them uninstalled by an update that changes no
# dependency, once: the list it ran with is recorded, and the next update
# with the same list leaves pip alone.
case_retired_packages_new_names_without_a_resync() {
  new_case retired_packages_new_names_without_a_resync
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code only" >/dev/null
  printf 'Found existing installation: mutagen 1.47.0\nUninstalling mutagen-1.47.0:\n  Successfully uninstalled mutagen-1.47.0\nFound existing installation: av 15.1.0\nUninstalling av-15.1.0:\n  Successfully uninstalled av-15.1.0\n' \
    >"$STATE/pip-uninstall-output"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no re-sync" not_called "pip --disable-pip-version-check --no-input install"
  check "asks pip for the clean-up's packages" called "uninstall -y piper-tts piper-phonemize edge-tts torch resemblyzer mutagen python-mpd2 lameenc librosa soxr soundfile numba llvmlite lazy-loader pooch scikit-learn joblib threadpoolctl av"
  check "with core and web stopped" before "systemctl stop domovoi-web.service" "uninstall -y piper-tts"
  check "before they start again" before "uninstall -y piper-tts" "systemctl start domovoi-core.service"
  check "the step names them" grep -qF '"detail": "uninstalled mutagen-1.47.0 av-15.1.0 (no longer used)"' "$RESULT"
  check "the list is recorded" grep -qF 'mutagen python-mpd2' "$UPD/retired-packages"
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  commit_all "C: code only" >/dev/null
  : >"$STATE/calls.log"
  run_update
  check "next update ok" eq "$(field status)" '"ok"'
  check "pip left alone the second time" not_called "uninstall -y"
  check "no step the second time" eq "$(grep -c 'drop-retired-packages' "$RESULT")" 0
  end_case
}

# A failed uninstall is not recorded, so the next update tries again.
case_retired_packages_failure_not_recorded() {
  new_case retired_packages_failure_not_recorded
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code only" >/dev/null
  printf 'ERROR: permission denied\n' >"$STATE/pip-uninstall-output"
  : >"$STATE/pip-uninstall-fails"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" grep -qF '"name": "drop-retired-packages", "status": "warn"' "$RESULT"
  check "nothing recorded" test ! -e "$UPD/retired-packages"
  end_case
}

case_retired_packages_absent_leave_no_step() {
  new_case retired_packages_absent_leave_no_step
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["onnxruntime"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  printf 'WARNING: Skipping piper-tts as it is not installed.\n' >"$STATE/pip-uninstall-output"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "asked pip" called "uninstall -y piper-tts piper-phonemize"
  check "no step when nothing went" eq "$(grep -c 'drop-retired-packages' "$RESULT")" 0
  end_case
}

case_retired_packages_failure_is_a_warning() {
  new_case retired_packages_failure_is_a_warning
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["onnxruntime"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  printf 'ERROR: permission denied\n' >"$STATE/pip-uninstall-output"
  : >"$STATE/pip-uninstall-fails"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" grep -qF '"name": "drop-retired-packages", "status": "warn"' "$RESULT"
  check "still starts" called "systemctl start domovoi-core.service"
  end_case
}

# A re-sync that fails rolls back before anything is uninstalled: the
# previous checkout still needs piper-tts, and nothing re-installs it then.
case_retired_packages_untouched_when_the_sync_fails() {
  new_case retired_packages_untouched_when_the_sync_fails
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]
name = "domovoi"
version = "1"
dependencies = ["onnxruntime"]
' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps")
  echo "$sha_b" >"$STATE/pip-fail-when-head"
  printf 'ERROR: no matching distribution
' >"$STATE/pip-fail-output"
  printf '  Successfully uninstalled piper-tts-1.8.0
' >"$STATE/pip-uninstall-output"
  run_update
  check "the sync failed" eq "$(field error | grep -c 'failed at sync-deps')" 1
  check "rolled back" eq "$(field status)" '"rolled_back"'
  check "nothing uninstalled" not_called "uninstall -y piper-tts"
  check "no such step" eq "$(grep -c 'drop-retired-packages' "$RESULT")" 0
  end_case
}

case_retired_packages_kept_through_a_rollback() {
  new_case retired_packages_kept_through_a_rollback
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "2"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: deps + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  printf '  Successfully uninstalled piper-tts-1.8.0\n' >"$STATE/pip-uninstall-output"
  run_update
  check "rolled back" eq "$(field status)" '"rolled_back"'
  check "uninstalled once, on the way forward" eq "$(grep -c 'uninstall -y piper-tts' "$STATE/calls.log")" 1
  check "the rollback re-syncs after it" again_after "uninstall -y piper-tts" "pip --disable-pip-version-check --no-input install -e"
  end_case
}

case_mpd_conf_only() {
  new_case mpd_conf_only
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'music_directory "/music"\naudio_output { type "httpd" }\n' >"$REPO/domovoi/mpd.conf"
  commit_all "B: mpd.conf" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "mpd.conf alone counts as an MPD change" eq "$(field mpd_changed)" true
  check "containers recreated for the new conf" called "docker rm -f domovoi-mpd-kitchen"
  end_case
}

# Incident 2026-10-14: the core exits on purpose when it finds itself
# frozen (status 70) and the dashboard ends one that stopped answering;
# only Restart=on-failure or always starts it again. A hand-made unit
# without one gets a drop-in that sets it (reconcile_core_restart).
case_core_restart_drop_in_for_a_unit_that_would_stay_down() {
  new_case core_restart_drop_in_for_a_unit_that_would_stay_down
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo no >"$STATE/show-restart"
  run_update
  local f=$CASE/dropins/50-domovoi-restart.conf
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the drop-in is there" test -f "$f"
  check "a [Service] section" grep -qx '\[Service\]' "$f"
  check "Restart=on-failure" grep -qx 'Restart=on-failure' "$f"
  check "RestartSec=5" grep -qx 'RestartSec=5' "$f"
  check "systemd reads it" called "systemctl daemon-reload"
  check "before the services start" before "systemctl daemon-reload" "systemctl start domovoi-core.service"
  check "an ok step says what changed" step_is core-restart ok
  check "after the signature check, before the restart" eq "$(step_names)" "signature core-restart stop-services start-services health searxng"
  end_case
}

case_core_restart_drop_in_on_a_full_update() {
  new_case core_restart_drop_in_on_a_full_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: app" >/dev/null
  echo no >"$STATE/show-restart"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "Restart=on-failure written" grep -qx 'Restart=on-failure' "$CASE/dropins/50-domovoi-restart.conf"
  check "before the backup" before "systemctl daemon-reload" "pg_dump"
  check "an ok step" step_is core-restart ok
  end_case
}

# Review 2026-10-15 (note 7): a restart policy the household chose is
# theirs. Only a unit with none (Restart=no) gets ours; RestartSec= is
# added only where the unit has systemd's default.
case_core_restart_a_households_own_policy_is_kept() {
  new_case core_restart_a_households_own_policy_is_kept
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # on-abnormal restarts after a signal, not after the watchdog's exit 70.
  echo on-abnormal >"$STATE/show-restart"
  echo 1min >"$STATE/show-restartusec"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no drop-in over their policy" test ! -e "$CASE/dropins/50-domovoi-restart.conf"
  check "no reload" not_called "systemctl daemon-reload"
  check "a warn step" step_is core-restart warn
  check "that says what it misses" grep -qF "does not start the core again after its loop watchdog" "$RESULT"
  end_case
}

case_core_restart_keeps_a_households_restart_sec() {
  new_case core_restart_keeps_a_households_restart_sec
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo no >"$STATE/show-restart"
  echo 1min >"$STATE/show-restartusec"
  run_update
  local f=$CASE/dropins/50-domovoi-restart.conf
  check "status ok" eq "$(field status)" '"ok"'
  check "Restart=on-failure" grep -qx 'Restart=on-failure' "$f"
  check "their RestartSec= is not overridden" bash -c '! grep -q "^RestartSec=" "$1"' _ "$f"
  check "an ok step" step_is core-restart ok
  end_case
}

case_core_restart_left_alone_when_the_unit_restarts() {
  local r
  for r in on-failure always; do
    new_case "core_restart_left_alone_when_the_unit_restarts_$r"
    mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
    echo "$r" >"$STATE/show-restart"
    run_update
    check "status ok" eq "$(field status)" '"ok"'
    check "no drop-in" test ! -e "$CASE/dropins/50-domovoi-restart.conf"
    check "no reload" not_called "systemctl daemon-reload"
    check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
    end_case
  done
}

case_core_restart_overridden_drop_in_is_a_warn() {
  new_case core_restart_overridden_drop_in_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # Ours is in place, yet systemd still says no: an admin's later drop-in
  # (or the unit) decides. Left as it is, said on the Version card.
  mkdir -p "$CASE/dropins"
  printf '[Service]\nRestart=on-failure\nRestartSec=5\n' >"$CASE/dropins/50-domovoi-restart.conf"
  echo no >"$STATE/show-restart"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is core-restart warn
  check "that names the override" grep -qF "overrides it" "$RESULT"
  check "no rewrite, no reload" not_called "systemctl daemon-reload"
  end_case
}

# 1.4.0, the short address: the dashboard listens on port 80 too, which
# needs CAP_NET_BIND_SERVICE. A web unit from before it has no capability
# at all (CapabilityBoundingSet= empty), so the update unit adds that one,
# in a drop-in, before the services start (reconcile_short_address).
case_short_address_drop_in_for_an_old_web_unit() {
  new_case short_address_drop_in_for_an_old_web_unit
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$STATE/show-ambient"
  : >"$STATE/show-bounding"
  run_update
  local f=$CASE/web-dropins/50-domovoi-short-address.conf
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the drop-in is there" test -f "$f"
  check "a [Service] section" grep -qx '\[Service\]' "$f"
  check "the capability, ambient" grep -qx 'AmbientCapabilities=CAP_NET_BIND_SERVICE' "$f"
  check "and the bounding set holds just that one" grep -qx 'CapabilityBoundingSet=CAP_NET_BIND_SERVICE' "$f"
  check "nothing else is granted" eq "$(grep -c '^[A-Za-z]*Capabilit' "$f")" 2
  check "no other capability named" bash -c '! grep -v "^#" "$1" | grep -i "cap_" | grep -vi "cap_net_bind_service"' _ "$f"
  check "systemd reads it" called "systemctl daemon-reload"
  check "before the services start" before "systemctl daemon-reload" "systemctl start domovoi-core.service"
  check "an ok step" step_is short-address ok
  check "after the signature check, before the restart" eq "$(step_names)" "signature short-address stop-services start-services health searxng"
  end_case
}

case_short_address_drop_in_on_a_full_update() {
  new_case short_address_drop_in_on_a_full_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: app" >/dev/null
  : >"$STATE/show-ambient"
  : >"$STATE/show-bounding"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "written" grep -qx 'AmbientCapabilities=CAP_NET_BIND_SERVICE' "$CASE/web-dropins/50-domovoi-short-address.conf"
  check "before the backup" before "systemctl daemon-reload" "pg_dump"
  check "an ok step" step_is short-address ok
  end_case
}

# The shipped unit (or a drop-in already read) has it: nothing to do.
case_short_address_left_alone_when_the_unit_has_it() {
  new_case short_address_left_alone_when_the_unit_has_it
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo "cap_chown cap_net_bind_service cap_kill" >"$STATE/show-bounding"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no drop-in" test ! -e "$CASE/web-dropins/50-domovoi-short-address.conf"
  check "no reload" not_called "systemctl daemon-reload"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

# No dashboard unit loaded (a hand-run dashboard): nothing to change.
case_short_address_left_alone_without_a_web_unit() {
  new_case short_address_left_alone_without_a_web_unit
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo not-found >"$STATE/show-loadstate"
  : >"$STATE/show-ambient"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no drop-in" test ! -e "$CASE/web-dropins/50-domovoi-short-address.conf"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_short_address_overridden_drop_in_is_a_warn() {
  new_case short_address_overridden_drop_in_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  mkdir -p "$CASE/web-dropins"
  printf '[Service]\nAmbientCapabilities=CAP_NET_BIND_SERVICE\n' >"$CASE/web-dropins/50-domovoi-short-address.conf"
  : >"$STATE/show-ambient"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is short-address warn
  check "that names the override" grep -qF "overrides it" "$RESULT"
  check "no rewrite, no reload" not_called "systemctl daemon-reload"
  end_case
}

# Docker after the media folders on a box provisioned before provision.sh
# wrote the drop-in (incident 2026-11-11): the update unit reads /etc/fstab's
# Domovoi block and writes docker.service.d/50-domovoi-media.conf once,
# reloads systemd and never restarts Docker; a second run has nothing to do;
# a box without the block gets nothing; a block that is gone takes the
# drop-in with it.
docker_media_fstab() {
  mkdir -p "$OSROOT/etc"
  printf '%s\n' \
    'UUID=1234 / ext4 defaults 0 1' \
    '# BEGIN Domovoi media folders (scripts/linux/provision.sh rewrites this block)' \
    'C:/Users/Public/Domovoi/Music /srv/media/music drvfs metadata,uid=1000,gid=1000,umask=022,fmask=133,noatime,nofail 0 0' \
    'C:/Users/Public/Domovoi/Audiobooks /srv/media/audiobooks drvfs metadata,uid=1000,gid=1000,umask=022,fmask=133,noatime,nofail 0 0' \
    '# END Domovoi media folders' >"$OSROOT/etc/fstab"
}

case_docker_media_order_written_once() {
  new_case docker_media_order_written_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  docker_media_fstab
  run_update
  local f=$OSROOT/etc/systemd/system/docker.service.d/50-domovoi-media.conf
  check "status ok" eq "$(field status)" '"ok"'
  check "wants the mounts" grep -qxF 'Wants=srv-media-music.mount srv-media-audiobooks.mount' "$f"
  check "after them" grep -qxF 'After=srv-media-music.mount srv-media-audiobooks.mount' "$f"
  check "never Requires" bash -c '! grep -q "^Requires" "$1"' _ "$f"
  check "systemd reloaded" called "systemctl daemon-reload"
  check "Docker not restarted" not_called "systemctl restart docker"
  check "an ok step" step_is docker-media ok
  check "where it sits" eq "$(step_names)" "signature docker-media stop-services start-services health searxng"
  : >"$STATE/calls.log"
  run_update
  check "second run ok" eq "$(field status)" '"ok"'
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "no reload the second time" not_called "systemctl daemon-reload"
  # The household dropped every media folder: the drop-in goes too.
  printf 'UUID=1234 / ext4 defaults 0 1\n' >"$OSROOT/etc/fstab"
  run_update
  check "removed" test ! -e "$f"
  check "an ok step for it" step_is docker-media ok
  end_case
}

case_docker_media_order_nothing_without_the_block() {
  new_case docker_media_order_nothing_without_the_block
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  mkdir -p "$OSROOT/etc" && printf 'UUID=1234 / ext4 defaults 0 1\n' >"$OSROOT/etc/fstab"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no drop-in" test ! -e "$OSROOT/etc/systemd/system/docker.service.d/50-domovoi-media.conf"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

# The journal kept on disk, so the core's account of why it stopped
# survives a power cycle (incident 2026-10-14).
# A compose file with the log cap, committed on top of A and recorded as
# what is applied; another commit then makes this run a full update.
capped_compose_update() {
  printf 'services:\n  postgres:\n    stop_grace_period: 2m\n    logging:\n      options:\n        max-size: "10m"\n  letta:\n    image: letta/letta:1\n' >"$REPO/domovoi/docker-compose.yml"
  local base; base=$(commit_all "A2: capped compose")
  mkdir -p "$UPD" && echo "$base" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all B >/dev/null
}

case_log_cap_an_uncapped_database_is_stopped_with_time_before_it_is_made_again() {
  new_case log_cap_an_uncapped_database_is_stopped_with_time_before_it_is_made_again
  capped_compose_update
  echo 'db true null postgres' >"$STATE/grace-domovoi-postgres"
  echo 'log true [] postgres' >"$STATE/uncapped-domovoi-postgres"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "stopped with time to checkpoint" called "docker stop -t 120 domovoi-postgres"
  check "after the backup" before "pg_dump" "docker stop -t 120 domovoi-postgres"
  check "before compose makes it again" before "docker stop -t 120 domovoi-postgres" "systemctl restart domovoi-db.service"
  end_case
}

case_log_cap_a_database_capped_by_docker_still_gets_time_to_stop() {
  new_case log_cap_a_database_capped_by_docker_still_gets_time_to_stop
  capped_compose_update
  # daemon.json already capped its log; compose makes it again all the same.
  echo 'db true null postgres' >"$STATE/grace-domovoi-postgres"
  echo 'log true [10m] postgres' >"$STATE/uncapped-domovoi-postgres"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "stopped with time to checkpoint" called "docker stop -t 120 domovoi-postgres"
  check "before compose makes it again" before "docker stop -t 120 domovoi-postgres" "systemctl restart domovoi-db.service"
  end_case
}

case_log_cap_a_capped_database_is_left_to_compose() {
  new_case log_cap_a_capped_database_is_left_to_compose
  capped_compose_update
  echo 'db true 120 postgres' >"$STATE/grace-domovoi-postgres"
  echo 'log true [10m] postgres' >"$STATE/uncapped-domovoi-postgres"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "not stopped" not_called "docker stop -t 120"
  check "no chat helper step" not_called "up -d --no-deps --pull never letta"
  end_case
}

case_log_cap_a_running_chat_helper_is_made_again_once() {
  new_case log_cap_a_running_chat_helper_is_made_again_once
  capped_compose_update
  echo 'log true [] letta volume letta/letta:1' >"$STATE/uncapped-domovoi-letta"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "stopped first" before "docker stop -t 60 domovoi-letta" "up -d --no-deps --pull never letta"
  check "an ok step" step_is letta-log ok
  end_case
}

case_log_cap_a_chat_helper_without_its_volume_is_not_touched() {
  new_case log_cap_a_chat_helper_without_its_volume_is_not_touched
  capped_compose_update
  echo 'log true [] letta  letta/letta:1' >"$STATE/uncapped-domovoi-letta"
  run_update
  check "not stopped" not_called "docker stop -t 60 domovoi-letta"
  check "not made again" not_called "up -d --no-deps --pull never letta"
  end_case
}

case_log_cap_a_chat_helper_on_another_image_is_not_touched() {
  new_case log_cap_a_chat_helper_on_another_image_is_not_touched
  capped_compose_update
  echo 'log true [] letta volume letta/letta:latest' >"$STATE/uncapped-domovoi-letta"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "not stopped" not_called "docker stop -t 60 domovoi-letta"
  check "not made again" not_called "up -d --no-deps --pull never letta"
  end_case
}

case_log_cap_a_failed_remake_starts_the_old_chat_helper() {
  new_case log_cap_a_failed_remake_starts_the_old_chat_helper
  capped_compose_update
  echo 'log true [] letta volume letta/letta:1' >"$STATE/uncapped-domovoi-letta"
  : >"$STATE/fail-docker-compose"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the old one started again" called "docker start domovoi-letta"
  check "a warn step" step_is letta-log warn
  end_case
}

case_log_cap_docker_default_written_once_without_a_restart() {
  new_case log_cap_docker_default_written_once_without_a_restart
  mkdir -p "$UPD" "$OSROOT/etc/docker" && echo "$SHA_A" >"$UPD/applied_sha"
  MANAGE_DOCKER_LOGS=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "capped" grep -q '"max-size": "10m"' "$OSROOT/etc/docker/daemon.json"
  check "an ok step" step_is docker-logs ok
  check "Docker not restarted" not_called "systemctl restart docker.service"
  MANAGE_DOCKER_LOGS=1 run_update
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_journal_made_persistent_once() {
  new_case journal_made_persistent_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  rm -f "$CASE/journald/50-domovoi.conf"
  run_update
  local f=$CASE/journald/50-domovoi.conf
  check "status ok" eq "$(field status)" '"ok"'
  check "the drop-in is the shipped file" cmp -s "$f" "$HERE/../units/journald-domovoi.conf"
  check "Storage=persistent" grep -qx 'Storage=persistent' "$f"
  # Review 2026-10-15 (owner-default call): nothing else, so a household's
  # own size limits (journald.conf, its drop-ins) stay.
  check "and nothing else set" eq "$(grep -v '^#' "$f" | grep -v '^$' | tr '\n' ' ')" "[Journal] Storage=persistent "
  check "journald restarted to read it" called "systemctl restart systemd-journald.service"
  check "an ok step" step_is journal ok
  check "where it sits" eq "$(step_names)" "signature journal stop-services start-services health searxng"
  # A second run has nothing to do.
  : >"$STATE/calls.log"
  run_update
  check "second run ok" eq "$(field status)" '"ok"'
  check "no second restart" not_called "systemctl restart systemd-journald.service"
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_journal_a_changed_drop_in_is_replaced() {
  new_case journal_a_changed_drop_in_is_replaced
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[Journal]\nStorage=persistent\nSystemMaxUse=100M\n' >"$CASE/journald/50-domovoi.conf"
  printf '[Journal]\nSystemMaxUse=200M\n' >"$CASE/journald/90-local.conf"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "ours is the shipped file again" cmp -s "$CASE/journald/50-domovoi.conf" "$HERE/../units/journald-domovoi.conf"
  check "an admin's own drop-in is never touched" grep -qx 'SystemMaxUse=200M' "$CASE/journald/90-local.conf"
  check "journald restarted" called "systemctl restart systemd-journald.service"
  end_case
}

case_journal_restart_failure_is_a_warn() {
  new_case journal_restart_failure_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  rm -f "$CASE/journald/50-domovoi.conf"
  echo "restart systemd-journald.service" >"$STATE/fail-systemctl"
  run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is journal warn
  check "that says when it takes effect" grep -qF "at the next boot" "$RESULT"
  check "the drop-in is in place for that boot" test -f "$CASE/journald/50-domovoi.conf"
  end_case
}

# The file-cache trim (2026-11-10): an install from before it gets the
# root-owned script and its units with the next update, and the timer is
# enabled once; a second run has nothing to do; an edited copy is put back.
case_cache_trim_installed_once() {
  new_case cache_trim_installed_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local lib=$OSROOT/usr/local/lib/domovoi-cache-trim/cache-trim.py units=$OSROOT/etc/systemd/system
  MANAGE_CACHE_TRIM=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the script is the commit's" cmp -s "$lib" "$HERE/../cache-trim.py"
  check "not executable, not writable by others" eq "$(stat -c %a "$lib")" 644
  check "its folder 0755" eq "$(stat -c %a "$(dirname "$lib")")" 755
  check "the service unit" cmp -s "$units/domovoi-cache-trim.service" "$HERE/../units/domovoi-cache-trim.service"
  check "the timer unit" cmp -s "$units/domovoi-cache-trim.timer" "$HERE/../units/domovoi-cache-trim.timer"
  check "the unit runs the root-owned copy" grep -qx 'ExecStart=/usr/bin/python3 -I -S /usr/local/lib/domovoi-cache-trim/cache-trim.py' "$units/domovoi-cache-trim.service"
  check "daemon-reload" called "systemctl daemon-reload"
  check "the timer enabled and started" called "systemctl enable --now domovoi-cache-trim.timer"
  # Memory use (1.6.0): the trim right after a big job.
  check "the path unit" cmp -s "$units/domovoi-cache-trim-now.path" "$HERE/../units/domovoi-cache-trim-now.path"
  check "the path unit enabled" called "systemctl enable --now domovoi-cache-trim-now.path"
  check "the doorbell folder" test -d "$OSROOT/var/lib/domovoi-cache-trim/request"
  check "an ok step" step_is cache-trim ok
  check "where it sits" eq "$(step_names)" "signature cache-trim stop-services start-services health searxng"
  : >"$STATE/calls.log"
  MANAGE_CACHE_TRIM=1 run_update
  check "second run ok" eq "$(field status)" '"ok"'
  check "no second enable" not_called "enable --now domovoi-cache-trim.timer"
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  printf 'print("edited")\n' >"$lib"
  : >"$STATE/calls.log"
  MANAGE_CACHE_TRIM=1 run_update
  check "an edited copy is put back" cmp -s "$lib" "$HERE/../cache-trim.py"
  check "and the timer enabled again" called "systemctl enable --now domovoi-cache-trim.timer"
  # Files as they should be, but the timer not enabled (review 2026-11-10):
  # enabled all the same.
  : >"$STATE/disabled-domovoi-cache-trim.timer"
  : >"$STATE/calls.log"
  MANAGE_CACHE_TRIM=1 run_update
  check "a disabled timer is enabled" called "systemctl enable --now domovoi-cache-trim.timer"
  check "an ok step that says so" grep -qF "domovoi-cache-trim.timer enabled" "$RESULT"
  : >"$STATE/calls.log"
  MANAGE_CACHE_TRIM=1 run_update
  check "then left alone" not_called "enable --now domovoi-cache-trim.timer"
  end_case
}

# Friend Houses' firewall (2026-11-17, threat-model finding 22): an install
# from before it gets root's copy of fh-firewall.sh and its unit with the
# next update, enabled and started once; a second run has nothing to do; an
# edited copy is put back and the unit started again to apply it.
case_fh_firewall_installed_once() {
  new_case fh_firewall_installed_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local lib=$OSROOT/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh units=$OSROOT/etc/systemd/system
  MANAGE_FH_FIREWALL=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the script is the commit's" cmp -s "$lib" "$HERE/../fh-firewall.sh"
  check "executable by root, not writable by others" eq "$(stat -c %a "$lib")" 755
  check "its folder 0755" eq "$(stat -c %a "$(dirname "$lib")")" 755
  check "the unit" cmp -s "$units/domovoi-fh-firewall.service" "$HERE/../units/domovoi-fh-firewall.service"
  check "the unit applies the rules with the root-owned copy" grep -qx 'ExecStartPre=/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh apply' "$units/domovoi-fh-firewall.service"
  check "and watches them with it" grep -qx 'ExecStart=/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh watch' "$units/domovoi-fh-firewall.service"
  check "it goes in before Docker" grep -qx 'Before=docker.service' "$units/domovoi-fh-firewall.service"
  check "it follows Docker" grep -qx 'PartOf=docker.service' "$units/domovoi-fh-firewall.service"
  check "daemon-reload" called "systemctl daemon-reload"
  check "enabled and started" called "systemctl enable --now domovoi-fh-firewall.service"
  check "and its rules applied now" called "systemctl try-restart domovoi-fh-firewall.service"
  check "an ok step" step_is fh-firewall ok
  check "where it sits" eq "$(step_names)" "signature fh-firewall stop-services start-services health searxng"
  : >"$STATE/calls.log"
  MANAGE_FH_FIREWALL=1 run_update
  check "second run ok" eq "$(field status)" '"ok"'
  check "no second start" not_called "enable --now domovoi-fh-firewall.service"
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  printf '#!/bin/sh\nexit 0\n' >"$lib"
  : >"$STATE/calls.log"
  MANAGE_FH_FIREWALL=1 run_update
  check "an edited copy is put back" cmp -s "$lib" "$HERE/../fh-firewall.sh"
  check "and the rules applied again" called "systemctl try-restart domovoi-fh-firewall.service"
  : >"$STATE/disabled-domovoi-fh-firewall.service"
  : >"$STATE/calls.log"
  MANAGE_FH_FIREWALL=1 run_update
  check "a disabled unit is enabled" called "systemctl enable --now domovoi-fh-firewall.service"
  check "nothing changed, so no try-restart" not_called "try-restart domovoi-fh-firewall.service"
  check "an ok step that says so" grep -qF "domovoi-fh-firewall.service enabled" "$RESULT"
  end_case
}

case_fh_firewall_start_failure_is_a_warn() {
  new_case fh_firewall_start_failure_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo "enable --now domovoi-fh-firewall.service" >"$STATE/fail-systemctl"
  MANAGE_FH_FIREWALL=1 run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is fh-firewall warn
  check "that says so" grep -qF "could not be started" "$RESULT"
  end_case
}

case_fh_firewall_refuses_a_folder_others_can_write() {
  new_case fh_firewall_refuses_a_folder_others_can_write
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local dir=$OSROOT/usr/local/lib/domovoi-fh-firewall
  mkdir -p "$dir" && chmod 0777 "$dir"
  MANAGE_FH_FIREWALL=1 run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is fh-firewall warn
  check "nothing put there" test ! -e "$dir/fh-firewall.sh"
  check "the unit not started" not_called "enable --now domovoi-fh-firewall.service"
  end_case
}

case_fh_firewall_opt_out() {
  new_case fh_firewall_opt_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  MANAGE_FH_FIREWALL=0 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no script" test ! -e "$OSROOT/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh"
  check "no unit started" not_called "domovoi-fh-firewall.service"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_cache_trim_enable_failure_is_a_warn() {
  new_case cache_trim_enable_failure_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo "enable --now domovoi-cache-trim.timer" >"$STATE/fail-systemctl"
  MANAGE_CACHE_TRIM=1 run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is cache-trim warn
  check "that says so" grep -qF "could not be enabled" "$RESULT"
  end_case
}

# A folder others can write is never where root's copy goes.
case_cache_trim_refuses_a_folder_others_can_write() {
  new_case cache_trim_refuses_a_folder_others_can_write
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local dir=$OSROOT/usr/local/lib/domovoi-cache-trim
  mkdir -p "$dir" && chmod 0777 "$dir"
  MANAGE_CACHE_TRIM=1 run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is cache-trim warn
  check "nothing put there" test ! -e "$dir/cache-trim.py"
  check "the timer not enabled" not_called "enable --now domovoi-cache-trim.timer"
  end_case
}

# Ollama's answers-at-once helper (1.5.0): an install whose ollama.service
# is Domovoi's gets root's copy of the helper, its two units and its state
# folder with the next update, the path unit enabled once; a second run has
# nothing to do; an edited copy is put back.
ollama_parallel_unit() {
  mkdir -p "$OSROOT/etc/systemd/system"
  printf '%s\n' '[Unit]' 'Description=Ollama Service' '' '[Service]' 'ExecStart=/usr/local/bin/ollama serve' \
    'User=ollama' >"$OSROOT/etc/systemd/system/ollama.service"
}
case_ollama_parallel_installed_once() {
  new_case ollama_parallel_installed_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  ollama_parallel_unit
  local lib=$OSROOT/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py units=$OSROOT/etc/systemd/system
  local state=$OSROOT/var/lib/domovoi-ollama-parallel
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the script is the commit's" cmp -s "$lib" "$HERE/../ollama-parallel.py"
  check "not executable, not writable by others" eq "$(stat -c %a "$lib")" 644
  check "its folder 0755" eq "$(stat -c %a "$(dirname "$lib")")" 755
  check "the service unit" cmp -s "$units/domovoi-ollama-parallel.service" "$HERE/../units/domovoi-ollama-parallel.service"
  check "the path unit" cmp -s "$units/domovoi-ollama-parallel.path" "$HERE/../units/domovoi-ollama-parallel.path"
  check "the unit runs the root-owned copy" grep -qx 'ExecStart=/usr/bin/python3 -I -S /usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py' "$units/domovoi-ollama-parallel.service"
  check "the state folder 0755" eq "$(stat -c %a "$state")" 755
  check "the request folder" test -d "$state/request"
  check "daemon-reload" called "systemctl daemon-reload"
  check "the path unit enabled and started" called "systemctl enable --now domovoi-ollama-parallel.path"
  check "Ollama not restarted" not_called "restart ollama.service"
  check "an ok step" step_is ollama-parallel ok
  check "where it sits" eq "$(step_names)" "signature ollama-parallel stop-services start-services health searxng"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "second run ok" eq "$(field status)" '"ok"'
  check "no second enable" not_called "enable --now domovoi-ollama-parallel.path"
  check "no step the second time" eq "$(step_names)" "signature stop-services start-services health searxng"
  printf 'print("edited")\n' >"$lib"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "an edited copy is put back" cmp -s "$lib" "$HERE/../ollama-parallel.py"
  : >"$STATE/disabled-domovoi-ollama-parallel.path"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "a disabled path unit is enabled" called "systemctl enable --now domovoi-ollama-parallel.path"
  check "an ok step that says so" grep -qF "domovoi-ollama-parallel.path enabled" "$RESULT"
  end_case
}

case_ollama_parallel_not_without_domovois_ollama() {
  new_case ollama_parallel_not_without_domovois_ollama
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no script" test ! -e "$OSROOT/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py"
  check "no unit enabled" not_called "domovoi-ollama-parallel"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_ollama_parallel_refuses_a_folder_others_can_write() {
  new_case ollama_parallel_refuses_a_folder_others_can_write
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  ollama_parallel_unit
  local dir=$OSROOT/usr/local/lib/domovoi-ollama-parallel
  mkdir -p "$dir" && chmod 0777 "$dir"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "the restart still ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is ollama-parallel warn
  check "nothing put there" test ! -e "$dir/ollama-parallel.py"
  check "the path unit not enabled" not_called "enable --now domovoi-ollama-parallel.path"
  end_case
}

case_ollama_parallel_failed_path_unit_is_reset() {
  new_case ollama_parallel_failed_path_unit_is_reset
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  ollama_parallel_unit
  MANAGE_OLLAMA_PARALLEL=1 run_update
  # Its service hit the start limit: the path unit failed, stopped watching
  # (the shim's is-active then says "failed", exit 3).
  : >"$STATE/killed-domovoi-ollama-parallel.path"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_PARALLEL=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "it was asked whether it watches" called "systemctl is-active --quiet domovoi-ollama-parallel.path"
  check "and watches again" test ! -e "$STATE/killed-domovoi-ollama-parallel.path"
  check "the failed marks cleared" called "systemctl reset-failed domovoi-ollama-parallel.service domovoi-ollama-parallel.path"
  check "before it is started again" before "systemctl reset-failed domovoi-ollama-parallel.service domovoi-ollama-parallel.path" "systemctl enable --now domovoi-ollama-parallel.path"
  check "an ok step" step_is ollama-parallel ok
  end_case
}

case_ollama_parallel_opt_out_turns_the_path_unit_off() {
  new_case ollama_parallel_opt_out_turns_the_path_unit_off
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  ollama_parallel_unit
  MANAGE_OLLAMA_PARALLEL=1 run_update
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_PARALLEL=0 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the path unit disabled and stopped" called "systemctl disable --now domovoi-ollama-parallel.path"
  check "nothing enabled" not_called "enable --now domovoi-ollama-parallel.path"
  check "an ok step" step_is ollama-parallel ok
  end_case
}

case_ollama_parallel_opt_out() {
  new_case ollama_parallel_opt_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  ollama_parallel_unit
  MANAGE_OLLAMA_PARALLEL=0 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no script" test ! -e "$OSROOT/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py"
  check "no unit enabled" not_called "domovoi-ollama-parallel"
  check "said why" said "Ollama's answers-at-once helper left alone (DOMOVOI_MANAGE_OLLAMA_PARALLEL=0)"
  end_case
}

case_cache_trim_opt_out() {
  new_case cache_trim_opt_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  MANAGE_CACHE_TRIM=0 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no script" test ! -e "$OSROOT/usr/local/lib/domovoi-cache-trim/cache-trim.py"
  check "no timer" not_called "domovoi-cache-trim"
  check "said why" said "the file-cache trim left alone (DOMOVOI_MANAGE_CACHE_TRIM=0)"
  end_case
}

case_journal_opt_out() {
  new_case journal_opt_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  rm -f "$CASE/journald/50-domovoi.conf"
  MANAGE_JOURNAL=0 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no drop-in" test ! -e "$CASE/journald/50-domovoi.conf"
  check "journald untouched" not_called "systemd-journald"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

case_starts_do_not_wait_for_the_cores_ready() {
  new_case starts_do_not_wait_for_the_cores_ready
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  # The core is Type=notify: a blocking start would wait for READY=1 up to
  # its TimeoutStartSec, past the health check's own bound.
  check "start does not block" called "systemctl start domovoi-core.service domovoi-web.service --no-block"
  end_case
}

# The memory limits (docs/LINUX_HOST.md, "Memory limits"): an update puts
# them in once, before the services stop; an update that then fails takes
# the ones it added out again, so the previous code starts as before.
memory_box() {
  mkdir -p "$OSROOT/proc" "$OSROOT/etc/systemd/system"
  printf 'MemTotal:       16384000 kB\n' >"$OSROOT/proc/meminfo"
}

case_memory_limits_installed_once() {
  new_case memory_limits_installed_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  local units=$OSROOT/etc/systemd/system
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the slice's limit" grep -qx 'MemoryMax=13952M' "$units/domovoi.slice"
  check "the core's drop-in" grep -qx 'Slice=domovoi.slice' "$units/domovoi-core.service.d/60-domovoi-memory.conf"
  check "no Ollama drop-in without our Ollama" test ! -e "$units/ollama.service.d"
  check "a step says so" grep -q '"memory-limits"' "$UPD/last-result.json"
  check "systemd reloaded" called "systemctl daemon-reload"
  : >"$STATE/calls.log"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "second run: status ok" eq "$(field status)" '"ok"'
  check "nothing to do: no step" eq "$(grep -c '"memory-limits"' "$UPD/last-result.json")" 0
  end_case
}

case_memory_limits_removed_when_an_update_fails() {
  new_case memory_limits_removed_when_an_update_fails
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "the new limits are out again" test ! -e "$OSROOT/etc/systemd/system/domovoi.slice"
  check "and the drop-in" test ! -e "$OSROOT/etc/systemd/system/domovoi-core.service.d/60-domovoi-memory.conf"
  end_case
}

# Our Ollama gets its drop-in and one restart through the updater, and
# opting out through the updater takes all of it back.
case_memory_limits_ollama_and_opt_out() {
  new_case memory_limits_ollama_and_opt_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  local units=$OSROOT/etc/systemd/system live=$OSROOT/sys/fs/cgroup/domovoi.slice
  printf '[Service]\nExecStart=/usr/local/bin/ollama serve\n' >"$units/ollama.service"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "Ollama's drop-in" grep -qx 'OOMScoreAdjust=800' "$units/ollama.service.d/60-domovoi-memory.conf"
  check "Ollama restarted" called "systemctl try-restart ollama.service"
  check "nothing left unproven" test ! -e "$UPD/memory-limits-unproven"
  mkdir -p "$live" && echo 1000 >"$live/memory.max"
  : >"$STATE/calls.log"
  MANAGE_MEMORY_LIMITS=0 run_update
  check "opted out: status ok" eq "$(field status)" '"ok"'
  check "the slice is gone" test ! -e "$units/domovoi.slice"
  check "and Ollama's drop-in" test ! -e "$units/ollama.service.d"
  check "Ollama restarted out of it" called "systemctl try-restart ollama.service"
  check "the live limit lifted" file_is "$live/memory.max" max
  check "before the services stop" before "try-restart ollama.service" "systemctl stop"
  end_case
}

# A plain restart has nothing to roll back to: the limits it added go, and
# the services start without them.
case_memory_limits_removed_when_a_plain_restart_fails() {
  new_case memory_limits_removed_when_a_plain_restart_fails
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  echo "$SHA_A" >"$STATE/curl-fail-when-head"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status failed" eq "$(field status)" '"failed"'
  check "the new limits are out again" test ! -e "$OSROOT/etc/systemd/system/domovoi.slice"
  check "and the drop-in" test ! -e "$OSROOT/etc/systemd/system/domovoi-core.service.d"
  check "services restarted without them" called "systemctl restart domovoi-core.service domovoi-web.service"
  end_case
}

# Limits left by a run that died before a healthy core (its marker) go when
# a later run fails.
case_memory_limits_of_a_dead_run_go_when_a_later_one_fails() {
  new_case memory_limits_of_a_dead_run_go_when_a_later_one_fails
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  MANAGE_MEMORY_LIMITS=1 run_update
  check "installed" test -f "$OSROOT/etc/systemd/system/domovoi.slice"
  : >"$UPD/memory-limits-unproven"
  echo "$SHA_A" >"$STATE/curl-fail-when-head"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status failed" eq "$(field status)" '"failed"'
  check "the dead run's limits are out" test ! -e "$OSROOT/etc/systemd/system/domovoi.slice"
  check "and the marker" test ! -e "$UPD/memory-limits-unproven"
  end_case
}

# A run that refuses leaves nothing behind.
case_memory_limits_not_added_by_a_refused_update() {
  new_case memory_limits_not_added_by_a_refused_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  memory_box
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  printf 'print("local tweak")\n' >"$REPO/domovoi/app.py"
  MANAGE_MEMORY_LIMITS=1 run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "no slice" test ! -e "$OSROOT/etc/systemd/system/domovoi.slice"
  check "no drop-in" test ! -e "$OSROOT/etc/systemd/system/domovoi-core.service.d"
  check "no marker" test ! -e "$UPD/memory-limits-unproven"
  end_case
}

case_migration_health_failure_rolls_back() {
  new_case migration_health_failure_rolls_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE b (id int);\n' >"$REPO/domovoi/db/migrations/V002__b.sql"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  printf '[project]\nname = "domovoi"\nversion = "2"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: migration + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "bad_sha in the result" eq "$(field bad_sha)" "\"$sha_b\""
  check "bad_sha file" file_is "$UPD/bad_sha" "$sha_b"
  check "applied_sha stays A" file_is "$UPD/applied_sha" "$SHA_A"
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "reset --keep, never --hard" called "git -C $REPO reset --keep $SHA_A"
  check "no hard reset" not_called "reset --hard"
  check "migration count before" eq "$(field migrations_before)" 1
  check "migration count grew" eq "$(field migrations_after)" 2
  check "db restored" eq "$(field db_restored)" true
  check "restores into a fresh database" called 'CREATE DATABASE "domovoi_restore_'
  check "pg_restore into it" called "pg_restore -U domovoi -d domovoi_restore_"
  check "swaps it in by rename" called 'RENAME TO "domovoi"'
  check "live database back to one migration" file_is "$STATE/db-domovoi" 1
  check "failed database kept aside" eq "$(ls "$STATE" | grep -c '^db-domovoi_failed_')" 1
  check "restore happens with core stopped" before "reset --keep" "pg_restore -U domovoi -d"
  check "re-syncs deps after the reset" again_after "reset --keep" "pip --disable-pip-version-check --no-input install -e"
  check "restores exact pins" called "pip-r-file: requests==2.31.0 torch==2.14.0+cpu"
  check "pins skip direct references" not_called "localthing @"
  check "pins can reach the CPU torch index" called "--extra-index-url https://download.pytorch.org/whl/cpu -r"
  check "health re-checked after the rollback" test "$(grep -c 'curl http://127.0.0.1:6370/v1/health' "$STATE/calls.log")" -gt 1
  check "error names the failing step" eq "$(field error | grep -c 'failed at health')" 1
  end_case
}

# ─── The venv's own CPython (step 4b) ────────────────────────────────────

# own_python BUILD VERSION: a CPython as python-runtime.sh installs it
# under the case's helper root, and its path on stdout. It answers the
# helper's version check, and `-m venv --upgrade DIR` the way python does
# (pyvenv.cfg's home and executable become its own).
own_python() {
  local d=$OSROOT/usr/local/lib/domovoi-python/$1/cpython-$2-linux-x86_64-gnu/bin
  mkdir -p "$d"
  echo "$2" >"$d/../version"
  cat >"$d/python${2%.*}" <<'SH'
#!/usr/bin/env bash
echo "own-python $0 $*" >>"$SHIM_STATE/calls.log"
bin=${0%/*}
if [ "${1-}" = -I ] && [ "${2-}" = -c ]; then cat "$bin/../version"; exit 0; fi
if [ "${1-}" = -m ] && [ "${2-}" = venv ] && [ "${3-}" = --upgrade ]; then
  # venv-upgrade-fail names the interpreter whose --upgrade fails.
  [ "$(cat "$SHIM_STATE/venv-upgrade-fail" 2>/dev/null)" != "$0" ] || { echo "Error: fixture" >&2; exit 1; }
  printf 'home = %s\nexecutable = %s\nversion = %s\n' "$bin" "$0" "$(cat "$bin/../version")" >"$4/pyvenv.cfg"
  exit 0
fi
exit 1
SH
  chmod +x "$d/python${2%.*}"
  printf '%s' "$d/python${2%.*}"
}
# The manifest's CPython (scripts/linux/provision-manifest.conf), which the
# helper finds installed, so these cases download nothing.
OWN_PIN_BUILD=$(sed -n 's/^python_build=//p' "$HERE/../provision-manifest.conf")
OWN_PIN_VERSION=$(sed -n 's/^python_version=//p' "$HERE/../provision-manifest.conf")

# own_python_case NAME: the venv on an older own CPython build, the pinned
# one installed beside it; commit B changes only code.
own_python_case() {
  new_case "$1"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  OLD_PY=$(own_python 20260901 3.14.9)
  NEW_PY=$(own_python "$OWN_PIN_BUILD" "$OWN_PIN_VERSION")
  printf 'home = %s\nexecutable = %s\nversion = 3.14.9\n' "${OLD_PY%/*}" "$OLD_PY" >"$CASE/venv/pyvenv.cfg"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  SHA_B=$(commit_all "B: code only")
}

case_own_python_new_pin_moves_the_venv() {
  own_python_case own_python_new_pin_moves_the_venv
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the preflight saw it" grep -qF 'python_changed=1' "$RESULT"
  check "a python step" step_is python ok
  check "moved in place" called "$NEW_PY -m venv --upgrade $CASE/venv"
  check "with core and web stopped" before "systemctl stop domovoi-web.service" "$NEW_PY -m venv --upgrade"
  check "before they start again" before "$NEW_PY -m venv --upgrade" "systemctl start domovoi-core.service"
  check "pyvenv.cfg names the pinned one" grep -qxF "home = ${NEW_PY%/*}" "$CASE/venv/pyvenv.cfg"
  check "the old one is left where it is" test -x "$OLD_PY"
  check "no deps re-sync for it" not_called "pip --disable-pip-version-check --no-input install"
  # Moved once: the next update finds the venv on the pin.
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  commit_all "C: code only" >/dev/null
  : >"$STATE/calls.log"
  run_update
  check "next update: ok" eq "$(field status)" '"ok"'
  check "next update: no python step" not_called "-m venv --upgrade"
  end_case
}

case_own_python_rollback_moves_it_back() {
  own_python_case own_python_rollback_moves_it_back
  echo "$SHA_B" >"$STATE/curl-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "moved forward" called "$NEW_PY -m venv --upgrade $CASE/venv"
  check "and back" called "$OLD_PY -m venv --upgrade $CASE/venv"
  check "a rollback-python step" step_is rollback-python ok
  check "after the checkout went back" before "reset --keep $SHA_A" "$OLD_PY -m venv --upgrade"
  check "pyvenv.cfg names the old one again" grep -qxF "home = ${OLD_PY%/*}" "$CASE/venv/pyvenv.cfg"
  end_case
}

case_own_python_move_failure_rolls_back() {
  own_python_case own_python_move_failure_rolls_back
  printf '%s' "$NEW_PY" >"$STATE/venv-upgrade-fail"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at python" eq "$(field error | grep -c 'failed at python')" 1
  check "the venv put back on the old one" called "$OLD_PY -m venv --upgrade $CASE/venv"
  end_case
}

# Under never, a pinned build that is not installed yet is not downloaded:
# the venv stays, a warn step says so, and the update goes on.
case_own_python_waits_under_never() {
  own_python_case own_python_waits_under_never
  rm -rf "$OSROOT/usr/local/lib/domovoi-python/$OWN_PIN_BUILD"
  echo never >"$STATE/internet-policy"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is python warn
  check "says why" grep -qF "internet access is turned off for this box, so the venv stays on ${OLD_PY%/*}" "$RESULT"
  check "nothing downloaded" not_called "curl https://github.com"
  check "the venv untouched" grep -qxF "home = ${OLD_PY%/*}" "$CASE/venv/pyvenv.cfg"
  end_case
}

# A venv on the system's python3 (Ubuntu 26.04, the Windows installer's
# distro) is never moved, whatever the manifest pins.
case_system_python_venv_is_left_alone() {
  new_case system_python_venv_is_left_alone
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'home = /usr/bin\nexecutable = /usr/bin/python3.14\nversion = 3.14.3\n' >"$CASE/venv/pyvenv.cfg"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code only" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no python step" not_called "-m venv"
  check "no python_changed" not_grep 'python_changed' "$RESULT"
  check "pyvenv.cfg as it was" grep -qxF "home = /usr/bin" "$CASE/venv/pyvenv.cfg"
  end_case
}
not_grep() { ! grep -qF -- "$1" "$2"; }

# After a successful update that moved the venv: the build it runs on and
# the one it came from stay, an older one no venv names goes.
case_own_python_old_builds_go_after_a_good_update() {
  own_python_case own_python_old_builds_go_after_a_good_update
  local older; older=$(own_python 20260701 3.14.8)
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the oldest build removed" test ! -e "$OSROOT/usr/local/lib/domovoi-python/20260701"
  check "the one the venv came from kept" test -x "$OLD_PY"
  check "the one it runs on kept" test -x "$NEW_PY"
  check "a python-cleanup step" step_is python-cleanup ok
  check "naming what went" grep -qF "removed CPython builds no venv uses: 20260701" "$RESULT"
  check "the step comes after the update was healthy" eq "$(grep -o '"name": "[a-z-]*"' "$RESULT" | grep -e '"health"' -e '"python-cleanup"' | tr -d '"' | tr '\n' ' ')" "name: health name: python-cleanup "
  check "the oldest one was there to remove" test -n "$older"
  end_case
}

# A build another venv on the box names is never removed, nor is anything
# removed during an update that rolls back.
case_own_python_builds_in_use_or_rolled_back_stay() {
  own_python_case own_python_builds_in_use_or_rolled_back_stay
  local older other
  older=$(own_python 20260701 3.14.8)
  other=$(own_python 20260601 3.14.7)
  mkdir -p "$OSROOT/opt/other/.venv"
  printf 'home = %s\n' "${other%/*}" >"$OSROOT/opt/other/.venv/pyvenv.cfg"
  echo "$SHA_B" >"$STATE/curl-fail-when-head"
  run_update
  check "rolled back" eq "$(field status)" '"rolled_back"'
  check "nothing removed during a rolled-back update" test -x "$older"
  check "no cleanup step" not_grep '"name": "python-cleanup"' "$RESULT"
  # The next update is good: the unused old build goes, the one another
  # venv names stays.
  rm -f "$STATE/curl-fail-when-head"
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  commit_all "C: code only" >/dev/null
  run_update
  check "next update: ok" eq "$(field status)" '"ok"'
  check "the unused build removed" test ! -e "$OSROOT/usr/local/lib/domovoi-python/20260701"
  check "the build another venv names kept" test -x "$other"
  check "the one the venv came from kept" test -x "$OLD_PY"
  check "the one it runs on kept" test -x "$NEW_PY"
  end_case
}

# An update that moves nothing keeps the current build and the newest
# older one; and a venv on the system's python3 never has its interpreters
# looked at.
case_own_python_cleanup_without_a_move() {
  new_case own_python_cleanup_without_a_move
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local cur prev oldest
  oldest=$(own_python 20260701 3.14.8)
  prev=$(own_python 20260901 3.14.9)
  cur=$(own_python "$OWN_PIN_BUILD" "$OWN_PIN_VERSION")
  printf 'home = %s\nexecutable = %s\n' "${cur%/*}" "$cur" >"$CASE/venv/pyvenv.cfg"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code only" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no python step" not_called "-m venv --upgrade"
  check "the oldest removed" test ! -e "$OSROOT/usr/local/lib/domovoi-python/20260701"
  check "the newest older kept" test -x "$prev"
  check "the current kept" test -x "$cur"
  # On the system's python3 now: nothing of Domovoi's own is touched.
  printf 'home = /usr/bin\n' >"$CASE/venv/pyvenv.cfg"
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  commit_all "C: code only" >/dev/null
  run_update
  check "system python: ok" eq "$(field status)" '"ok"'
  check "system python: the builds left alone" test -x "$prev"
  check "system python: no cleanup step" not_grep '"name": "python-cleanup"' "$RESULT"
  end_case
}

case_flyway_failure_without_growth() {
  new_case flyway_failure_without_growth
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE broken (;\n' >"$REPO/domovoi/db/migrations/V002__broken.sql"
  local sha_b; sha_b=$(commit_all "B: bad migration")
  # Flyway fails on B's migration set; the rollback's run on A's succeeds.
  echo "$sha_b" >"$STATE/flyway-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at migrate" eq "$(field error | grep -c 'failed at migrate')" 1
  check "no restore when nothing was applied" eq "$(field db_restored)" false
  check "no pg_restore into a database" not_called "pg_restore -U domovoi -d"
  check "core never started on the bad SHA" eq "$(grep -c 'systemctl start domovoi-core.service' "$STATE/calls.log")" 1
  check "bad_sha recorded" file_is "$UPD/bad_sha" "$sha_b"
  end_case
}

# 2026-10-17: when domovoi-db's restart fails, the update's journal holds
# the Postgres container's side (state, last health check, last 100 log
# lines, passwords blanked) and the step's error says why in one line.
case_db_restart_failure_says_why() {
  new_case db_restart_failure_says_why
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE fine (id int);\n' >"$REPO/domovoi/db/migrations/V002__fine.sql"
  local sha_b; sha_b=$(commit_all "B: a migration")
  echo "$sha_b" >"$STATE/flyway-fail-when-head"
  echo 'running|unhealthy|0|0' >"$STATE/pg-state"
  echo "127.0.0.1:5432 - no response" >"$STATE/pg-health"
  printf 'POSTGRES_PASSWORD="Env-File-S3cret"\n' >"$REPO/domovoi/.env"
  printf '%s\n' "LOG:  connection: host=127.0.0.1 user=domovoi password=hunter2-Secret" \
    'ERROR:  invalid input syntax for type integer: "Env-File-S3cret"' \
    "FATAL:  the database system is in recovery mode" >"$STATE/pg-logs"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "100 log lines asked for" called "docker logs --tail 100 domovoi-postgres"
  check "the journal has the container's state" grep -qF "Postgres container domovoi-postgres: running, health unhealthy" "$CASE/output.log"
  check "and its log" grep -qF "FATAL:  the database system is in recovery mode" "$CASE/output.log"
  check "no password in the journal" not_said "hunter2-Secret"
  check "nor in the result" bash -c '! grep -qF hunter2-Secret "$1"' _ "$RESULT"
  check "nor .env's POSTGRES_PASSWORD, as it is" not_said "Env-File-S3cret"
  check "which is blanked" grep -qF 'integer: "[hidden]"' "$CASE/output.log"
  check "blanked" grep -qF "password [hidden]" "$CASE/output.log"
  check "the error says why" eq "$(field error | grep -c 'domovoi-db.service failed: Postgres is unhealthy; its log: FATAL:  the database system is in recovery mode')" 1
  end_case
}

case_plugin_migration_health_failure_restores() {
  new_case plugin_migration_health_failure_restores
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # No core migration: only the bundled plugin's ledger moves, and only
  # when the new core boots (its migration catch-up), after Flyway ran.
  printf 'ALTER TABLE stations ADD COLUMN played_at timestamptz;\n' >"$REPO/plugins/radio/migrations/V002__played.sql"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: plugin migration + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "flyway count before" eq "$(field migrations_before)" 1
  check "flyway count did not move" eq "$(field migrations_after)" 1
  check "plugin ledgers before" eq "$(field plugin_migrations_before)" 1
  check "plugin ledgers grew" eq "$(field plugin_migrations_after)" 2
  check "db restored for the plugin migration alone" eq "$(field db_restored)" true
  check "restores into a fresh database" called 'CREATE DATABASE "domovoi_restore_'
  check "swaps it in by rename" called 'RENAME TO "domovoi"'
  check "plugin ledger back to one row" file_is "$STATE/ledgers-domovoi" "plugin_radio1"
  check "flyway untouched by the restore" file_is "$STATE/db-domovoi" 1
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "restore happens with core stopped" before "reset --keep" "pg_restore -U domovoi -d"
  # The same migration reached the test twin; it goes back too.
  check "test twin restored" eq "$(field test_db_restored)" true
  check "test twin restored into a fresh database" called 'CREATE DATABASE "domovoi_test_restore_'
  check "test twin swapped in by rename" called 'RENAME TO "domovoi_test"'
  check "test twin ledger back to one row" file_is "$STATE/ledgers-domovoi_test" "plugin_radio1"
  check "replaced test twin kept aside" eq "$(ls "$STATE" | grep -c '^db-domovoi_test_failed_')" 1
  check "test twin restored from its own dump" called "pg_restore -U domovoi -d domovoi_test_restore_"
  end_case
}

case_test_twin_restored_on_its_own() {
  new_case test_twin_restored_on_its_own
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # The main database already had V002 (an earlier catch-up reached it but
  # not the twin), so only the twin's ledger moves on B's boot.
  echo "plugin_radio 2" >"$STATE/ledgers-domovoi"
  printf 'ALTER TABLE stations ADD COLUMN played_at timestamptz;\n' >"$REPO/plugins/radio/migrations/V002__played.sql"
  local sha_b; sha_b=$(commit_all "B: plugin migration + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "main database left alone" eq "$(field db_restored)" false
  check "no restore into the main database" not_called 'CREATE DATABASE "domovoi_restore_'
  check "test twin restored" eq "$(field test_db_restored)" true
  check "test twin ledger back to one row" file_is "$STATE/ledgers-domovoi_test" "plugin_radio1"
  check "main ledger untouched" file_is "$STATE/ledgers-domovoi" "plugin_radio2"
  end_case
}

case_no_test_twin() {
  new_case no_test_twin
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  rm -f "$STATE/db-domovoi_test" "$STATE/ledgers-domovoi_test"
  printf 'ALTER TABLE stations ADD COLUMN played_at timestamptz;\n' >"$REPO/plugins/radio/migrations/V002__played.sql"
  local sha_b; sha_b=$(commit_all "B: plugin migration + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "asked whether the twin exists" called "SELECT 1 FROM pg_database WHERE datname = 'domovoi_test'"
  check "no dump of a missing twin" not_called "pg_dump -Fc -U domovoi domovoi_test"
  check "no test backup" eq "$(field test_backup)" null
  check "main database still backed up" eq "$(ls "$UPD/backups" | grep -c 'Z\.dump$')" 1
  check "main database still restored" eq "$(field db_restored)" true
  check "no test restore" eq "$(field test_db_restored)" false
  check "no twin created by the restore" test ! -f "$STATE/db-domovoi_test"
  end_case
}

case_test_twin_backup_failure_aborts() {
  new_case test_twin_backup_failure_aborts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  : >"$STATE/fail-pg_dump-domovoi_test"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status aborted" eq "$(field status)" '"aborted"'
  check "error says the backup failed" eq "$(field error | grep -c 'pre-update backup failed')" 1
  check "nothing stopped" not_called "systemctl stop"
  check "no partial test dump left" eq "$(ls "$UPD/backups" | grep -c 'partial')" 0
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  end_case
}

case_plugin_migration_kept_when_healthy() {
  new_case plugin_migration_kept_when_healthy
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'ALTER TABLE stations ADD COLUMN played_at timestamptz;\n' >"$REPO/plugins/radio/migrations/V002__played.sql"
  local sha_b; sha_b=$(commit_all "B: plugin migration")
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "plugin ledgers reported" eq "$(field plugin_migrations_after)" 2
  check "no restore on success" eq "$(field db_restored)" false
  check "no pg_restore into a database" not_called "pg_restore -U domovoi -d"
  check "the new plugin migration stays" file_is "$STATE/ledgers-domovoi" "plugin_radio2"
  check "and stays in the test twin" file_is "$STATE/ledgers-domovoi_test" "plugin_radio2"
  check "no test restore on success" eq "$(field test_db_restored)" false
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_plugin_switched_off_by_load_error_rolls_back() {
  new_case plugin_switched_off_by_load_error_rolls_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  mkdir -p "$REPO/plugins/radio/radio"
  printf 'import boom\n' >"$REPO/plugins/radio/radio/__init__.py"
  local sha_b; sha_b=$(commit_all "B: radio imports a missing module")
  # Core and web come up fine on B; only the plugin fails, and the loader
  # switches it off.
  echo "radio $sha_b import" >"$STATE/plugin-fail-when-head"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "health passed on B" step_is health ok
  check "then the plugin check failed" step_is plugins failed
  check "error names the step" eq "$(field error | grep -c 'failed at plugins')" 1
  check "error names the plugin and its error" \
    eq "$(field error | grep -c "radio: import failed: No module named 'boom'")" 1
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "switched back on" step_is reenable-plugins ok
  check "only the rows a load error switched off" \
    called "slug IN ('radio')"
  check "switched on with the core stopped" before "reset --keep" "UPDATE plugins SET enabled = true"
  check "before the previous SHA boots" again_after "UPDATE plugins SET enabled = true" "systemctl start domovoi-core.service"
  check "loads again on A" file_is "$STATE/registry-domovoi" "radio|t|ok|"
  check "plugins re-checked after the rollback" step_is rollback-plugins ok
  check "nothing grew, nothing restored" eq "$(field db_restored)" false
  check "bad_sha recorded" file_is "$UPD/bad_sha" "$sha_b"
  check "applied_sha stays A" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_enabled_plugin_at_load_error_rolls_back() {
  new_case enabled_plugin_at_load_error_rolls_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'ALTER TABLE stations ADD COLUMN played_at timestamptz;\n' >"$REPO/plugins/radio/migrations/V002__played.sql"
  local sha_b; sha_b=$(commit_all "B: plugin migration that fails")
  # The catch-up fails: the plugin stays switched on, at load_error.
  echo "radio $sha_b catchup" >"$STATE/plugin-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at plugins" eq "$(field error | grep -c 'failed at plugins')" 1
  check "the error keeps a | in last_error" eq "$(field error | grep -c 'V002__played.sql failed | at line 1')" 1
  check "still on, so nothing to switch on" not_called "UPDATE plugins"
  check "nothing applied, nothing restored" eq "$(field db_restored)" false
  check "test twin not restored either" eq "$(field test_db_restored)" false
  check "loads again on A" file_is "$STATE/registry-domovoi" "radio|t|ok|"
  check "plugins re-checked after the rollback" step_is rollback-plugins ok
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  end_case
}

case_plugin_broken_before_does_not_block() {
  new_case plugin_broken_before_does_not_block
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  # radio was already failing on A and still fails on B; sleep was switched
  # off by hand. Neither is this update's doing.
  printf 'radio|t|load_error|V002 failed before\nsleep|f|ok|\n' >"$STATE/registry-domovoi"
  printf 'radio %s catchup\nradio %s catchup\n' "$SHA_A" "$sha_b" >"$STATE/plugin-fail-when-head"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "plugin check passed" step_is plugins ok
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  check "the disabled plugin stays off" eq "$(grep -c '^sleep|f|' "$STATE/registry-domovoi")" 1
  check "nothing switched on" not_called "UPDATE plugins"
  end_case
}

case_rollback_cannot_bring_a_plugin_back() {
  new_case rollback_cannot_bring_a_plugin_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  # Loaded before the update, but fails on B and then on A as well.
  printf 'radio %s import\nradio %s import\n' "$sha_b" "$SHA_A" >"$STATE/plugin-fail-when-head"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rollback_failed" eq "$(field status)" '"rollback_failed"'
  check "names the rollback's plugin check" \
    eq "$(field error | grep -c 'the rollback then failed at rollback-plugins: rollback-plugins failed')" 1
  check "it did switch the plugin back on first" step_is reenable-plugins ok
  check "rollback health itself passed" step_is rollback-health ok
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "applied_sha not moved" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_dirty_tree_refused() {
  new_case dirty_tree_refused
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  printf 'print("local tweak")\n' >"$REPO/domovoi/app.py"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status refused" eq "$(field status)" '"refused"'
  check "error explains why" eq "$(field error | grep -c 'uncommitted changes')" 1
  check "names the file" eq "$(field error | grep -c 'domovoi/app.py')" 1
  check "nothing stopped" not_called "systemctl stop"
  check "nothing started" not_called "systemctl start"
  check "no backup taken" not_called "pg_dump"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  check "local change preserved" eq "$(cat "$REPO/domovoi/app.py")" 'print("local tweak")'
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_untracked_files_do_not_block() {
  new_case untracked_files_do_not_block
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  printf 'scratch\n' >"$REPO/notes.txt"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "untracked file kept" eq "$(cat "$REPO/notes.txt")" scratch
  end_case
}

case_backup_failure_aborts() {
  new_case backup_failure_aborts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  : >"$STATE/fail-pg_dump"
  run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "nothing stopped" not_called "systemctl stop"
  check "no partial dump left" eq "$(ls "$UPD/backups" 2>/dev/null | wc -l | tr -d ' ')" 0
  end_case
}

case_prev_from_core_pull_record() {
  new_case prev_from_core_pull_record
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  echo "$SHA_A" >"$CORE_STATE/prev_sha"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "prev from the core's pull record" eq "$(field prev_source)" '"pull"'
  check "from A" eq "$(field from_sha)" "\"$SHA_A\""
  check "applied_sha recorded" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_prev_from_orig_head() {
  new_case prev_from_orig_head
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  g update-ref ORIG_HEAD "$SHA_A"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "prev from ORIG_HEAD" eq "$(field prev_source)" '"orig_head"'
  check "from A" eq "$(field from_sha)" "\"$SHA_A\""
  end_case
}

case_garbage_prev_record_ignored() {
  new_case garbage_prev_record_ignored
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  printf 'not-a-sha; rm -rf /\n' >"$CORE_STATE/prev_sha"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "garbage record ignored" eq "$(field prev_source)" '"head"'
  check "garbage never echoed" not_called "rm -rf"
  end_case
}

case_backups_pruned() {
  new_case backups_pruned
  mkdir -p "$UPD/backups" && echo "$SHA_A" >"$UPD/applied_sha"
  local i
  for i in 1 2 3; do
    echo old >"$UPD/backups/pre-00000000000$i-2026010${i}T000000Z.dump"
    touch -d "2026-01-0$i" "$UPD/backups/pre-00000000000$i-2026010${i}T000000Z.dump"
  done
  # Test-twin dumps are their own series: these three don't push any main
  # dump out, and only one of them survives next to the new one.
  for i in 4 5 6; do
    echo old >"$UPD/backups/pre-00000000000$i-2026010${i}T000000Z.test.dump"
    touch -d "2026-01-0$i" "$UPD/backups/pre-00000000000$i-2026010${i}T000000Z.test.dump"
  done
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  KEEP_BACKUPS=2 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "keeps the newest two" eq "$(ls "$UPD/backups" | grep -c 'Z\.dump$')" 2
  check "the new dump survives" eq "$(ls "$UPD/backups" | grep -c "^pre-$(g rev-parse HEAD | cut -c1-12)-.*Z\.dump$")" 1
  check "the newest old dump survives" eq "$(ls "$UPD/backups" | grep -c '^pre-000000000003-')" 1
  check "keeps the newest two test dumps" eq "$(ls "$UPD/backups" | grep -c 'Z\.test\.dump$')" 2
  check "the new test dump survives" eq "$(ls "$UPD/backups" | grep -c "^pre-$(g rev-parse HEAD | cut -c1-12)-.*Z\.test\.dump$")" 1
  check "the newest old test dump survives" eq "$(ls "$UPD/backups" | grep -c '^pre-000000000006-')" 1
  end_case
}

case_noop_health_failure_reports() {
  new_case noop_health_failure_reports
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$STATE/curl-fail-always"
  run_update
  check "status failed" eq "$(field status)" '"failed"'
  check "no rollback on a plain restart" not_called "reset --keep"
  check "no bad_sha" eq "$(field bad_sha)" null
  check "an unhealthy run never touches the search helper" not_called "domovoi.egress"
  end_case
}

case_rollback_that_cannot_get_healthy() {
  new_case rollback_that_cannot_get_healthy
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  : >"$STATE/curl-fail-always"          # neither B nor A comes back up
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rollback_failed" eq "$(field status)" '"rollback_failed"'
  check "names the rollback step and its own error" \
    eq "$(field error | grep -c 'the rollback then failed at rollback-health: rollback-health failed')" 1
  check "checkout still went back to A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "bad_sha recorded" file_is "$UPD/bad_sha" "$sha_b"
  check "applied_sha not moved" file_is "$UPD/applied_sha" "$SHA_A"
  check "services started again anyway" again_after "reset --keep" "systemctl start domovoi-core.service"
  end_case
}

case_sync_failure_output_stays_valid_utf8() {
  new_case sync_failure_output_stays_valid_utf8
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["nope"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: unresolvable deps")
  echo "$sha_b" >"$STATE/pip-fail-when-head"
  # pip's own error art, long enough that a byte-counting cut(1) lands
  # inside a three-byte character, plus a quote and a backslash for the
  # JSON escaping. valid_json then reads the result as strict UTF-8.
  { printf 'error: resolution-impossible "quoted" C:\\path\n'
    printf 'x'; for _ in $(seq 150); do printf '\342\224\200'; done; printf '\n'
    printf '\303\227 No matching distribution found for nope \342\225\260\342\224\200> see above\n'
  } >"$STATE/pip-fail-output"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at sync-deps" eq "$(field error | grep -c 'failed at sync-deps')" 1
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "rollback re-synced A's deps" again_after "reset --keep" "install -e"
  end_case
}

case_clock_stepped_back_keeps_the_result_valid() {
  new_case clock_stepped_back_keeps_the_result_valid
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  # A wall clock that NTP steps back 90 s after the run's fourth reading
  # (START_MS, the signature step's t0 and end, then the preflight's
  # t0): the preflight and the whole run both end "before" they started.
  # The script reads bash's clock, which no shim can move, so this run
  # goes without it and reads date(1): 13 digits of milliseconds, taken
  # from the shim's own bash clock (the real date may be uutils, whose
  # +%s%3N is no use).
  mkdir -p "$CASE/clockbin"
  cat >"$CASE/clockbin/date" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = +%s%3N ]; then
  n=$(cat "$SHIM_STATE/date-readings" 2>/dev/null || echo 0)
  echo $((n + 1)) >"$SHIM_STATE/date-readings"
  t=$EPOCHREALTIME
  t=$(( ${t%[.,]*}${t#*[.,]} / 1000 ))
  if [ "$n" -ge 4 ]; then t=$((t - 90000)); fi
  echo "$t"
  exit 0
fi
exec "$SHIM_REAL_DATE" "$@"
SH
  chmod +x "$CASE/clockbin/date"
  NO_BASH_CLOCK=1 run_update "$CASE/clockbin"
  check "the clock did step back" eq "$(( $(cat "$STATE/date-readings" 2>/dev/null || echo 0) > 4 ))" 1
  check "status ok" eq "$(field status)" '"ok"'
  check "no negative duration" eq "$(grep -c '"duration_sec": -' "$RESULT")" 0
  check "no half-negative duration" eq "$(grep -c '[0-9]\.-' "$RESULT")" 0
  check "the run's duration reads 0" eq "$(field duration_sec)" 0.000
  check "so does the preflight's" step_is_timed preflight 0.000
  end_case
}

# A date(1) like uutils 0.8.0's, Ubuntu 26.04's coreutils: +%s%3N ignores
# the 3 and prints the nanoseconds unpadded ("1790745144" then "1476483"),
# 11 to 19 digits in all. Every call is counted.
write_uutils_date() {
  mkdir -p "$1"
  cat >"$1/date" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = +%s%3N ]; then
  echo x >>"$SHIM_STATE/uutils-3n-calls"
  t=$EPOCHREALTIME
  echo "${t%[.,]*}$(( 10#${t#*[.,]} * 1000 + RANDOM % 1000 ))"
  exit 0
fi
exec "$SHIM_REAL_DATE" "$@"
SH
  chmod +x "$1/date"
}

case_uutils_date_leaves_the_durations_alone() {
  new_case uutils_date_leaves_the_durations_alone
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  write_uutils_date "$CASE/uutilsbin"
  local t0=$SECONDS
  run_update "$CASE/uutilsbin"
  local wall=$((SECONDS - t0 + 1))
  check "status ok" eq "$(field status)" '"ok"'
  check "the run is timed by bash's clock, not date +%s%3N" eq "$(wc -l 2>/dev/null <"$STATE/uutils-3n-calls" || echo 0)" 0
  check "every duration is real" durations_within "$wall" 4
  end_case
}

case_uutils_date_without_bash_clock_falls_back_to_seconds() {
  new_case uutils_date_without_bash_clock_falls_back_to_seconds
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  write_uutils_date "$CASE/uutilsbin"
  local t0=$SECONDS
  NO_BASH_CLOCK=1 run_update "$CASE/uutilsbin"
  local wall=$((SECONDS - t0 + 1))
  check "status ok" eq "$(field status)" '"ok"'
  check "date +%s%3N was asked" eq "$(( $(wc -l 2>/dev/null <"$STATE/uutils-3n-calls" || echo 0) > 2 ))" 1
  check "every duration is real" durations_within "$wall" 4
  check "and in whole seconds" eq "$(grep -o '"duration_sec": [0-9]*\.[0-9]*' "$RESULT" | grep -vc '\.000$')" 0
  end_case
}

# now_ms and fmt_sec on their own, out of the script.
case_timing_helpers() {
  new_case timing_helpers
  mkdir -p "$CASE/fakebin"
  cat >"$CASE/fakebin/date" <<'SH'
#!/usr/bin/env bash
case "${1-}" in
  +%s%3N) printf '%s\n' "$FAKE_MS" ;;
  +%s) echo 1790745144 ;;
  *) exit 1 ;;
esac
SH
  chmod +x "$CASE/fakebin/date"
  local out
  out=$(
    eval "$(sed -n '/^now_ms() {/,/^}/p;/^fmt_sec() {/,/^}/p' "$SCRIPT")"
    PATH=$CASE/fakebin:$PATH
    FAKE_MS=1
    export FAKE_MS
    [[ $(now_ms) =~ ^[0-9]{13}$ ]] && echo "bash clock: 13 digits"
    # Unset, it is an ordinary variable, and each value below is kept.
    unset EPOCHREALTIME
    for EPOCHREALTIME in 1790745131.686341 1790745131,686341 1790745131.000999 1790745131.5; do
      echo "EPOCHREALTIME=$EPOCHREALTIME: $(now_ms)"
    done
    unset EPOCHREALTIME
    for FAKE_MS in 1790745131686 17907451441476483 1790745131688765458 179074513168 1790745131%3N ''; do
      echo "date +%s%3N=$FAKE_MS: $(now_ms)"
    done
    for ms in 0 7 1234 101766 -90412 -1 abc ''; do echo "fmt_sec $ms: $(fmt_sec "$ms")"; done
  )
  check "now_ms and fmt_sec" eq "$out" "bash clock: 13 digits
EPOCHREALTIME=1790745131.686341: 1790745131686
EPOCHREALTIME=1790745131,686341: 1790745131686
EPOCHREALTIME=1790745131.000999: 1790745131000
EPOCHREALTIME=1790745131.5: 1790745144000
date +%s%3N=1790745131686: 1790745131686
date +%s%3N=17907451441476483: 1790745144000
date +%s%3N=1790745131688765458: 1790745144000
date +%s%3N=179074513168: 1790745144000
date +%s%3N=1790745131%3N: 1790745144000
date +%s%3N=: 1790745144000
fmt_sec 0: 0.000
fmt_sec 7: 0.007
fmt_sec 1234: 1.234
fmt_sec 101766: 101.766
fmt_sec -90412: 0.000
fmt_sec -1: 0.000
fmt_sec abc: 0.000
fmt_sec : 0.000"
  end_case
}

case_venv_from_the_core_unit() {
  new_case venv_from_the_core_unit
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_venv "$CASE/unit-venv"
  : >"$CASE/unit-venv/pyvenv.cfg"
  printf '{ path=%s/unit-venv/bin/python ; argv[]=%s/unit-venv/bin/python -m domovoi.main ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }\n' \
    "$CASE" "$CASE" >"$STATE/show-execstart"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  NO_VENV_ENV=1 run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "asked the core unit" called "systemctl show -p ExecStart --value domovoi-core.service"
  check "pip ran (from the unit's venv)" eq "$(grep -c '^pip .*install -e' "$STATE/calls.log")" 1
  end_case
}

case_venv_ignores_a_non_venv_interpreter() {
  new_case venv_ignores_a_non_venv_interpreter
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 -m domovoi.main ; ignore_errors=no }\n' >"$STATE/show-execstart"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  NO_VENV_ENV=1 run_update
  check "aborted before anything changed" eq "$(field status)" '"aborted"'
  check "nothing stopped" not_called "systemctl stop"
  check "no backup taken" not_called "pg_dump"
  check "pip never ran" not_called "pip "
  check "no bad_sha" eq "$(field bad_sha)" null
  check "names the missing venv" eq "$(field error | grep -c "no venv interpreter at $REPO/.venv/bin/python")" 1
  end_case
}

case_venv_not_writable_aborts() {
  new_case venv_not_writable_aborts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps")
  write_root_shims "$CASE/rootbin"
  # The venv's site-packages belongs to someone else: `test -w` as the
  # service user says no for it (and only it).
  cat >"$CASE/rootbin/test" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -w ] && [ "${2-}" = "$(cat "$SHIM_STATE/not-writable")" ]; then exit 1; fi
exec /usr/bin/test "$@"
SH
  chmod +x "$CASE/rootbin/test"
  echo "$CASE/venv/lib/site-packages" >"$STATE/not-writable"
  run_update "$CASE/rootbin"
  check "exit non-zero" test "$RC" -ne 0
  check "status aborted" eq "$(field status)" '"aborted"'
  check "error names the dir and the user" \
    eq "$(field error | grep -c "$CASE/venv/lib/site-packages is not writable by tester")" 1
  check "asked as the service user" called "runuser -u tester -- test -w $CASE/venv/lib/site-packages"
  check "nothing stopped" not_called "systemctl stop"
  check "no backup taken" not_called "pg_dump"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  check "no bad_sha" eq "$(field bad_sha)" null
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# ─── the stop step (2026-09-30: a core that swallowed SIGTERM cost every
# update 90 s, recorded only as a slow stop-services step) ────────────────

case_stop_detail_says_how_each_unit_stopped() {
  new_case stop_detail_says_how_each_unit_stopped
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'Result=success\nActiveExitTimestampMonotonic=1000000\nInactiveEnterTimestampMonotonic=1412000\n' \
    >"$STATE/show-domovoi-web.service"
  printf 'Result=timeout\nActiveExitTimestampMonotonic=5000000\nInactiveEnterTimestampMonotonic=95457000\n' \
    >"$STATE/show-domovoi-core.service"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "stop step ok" step_is stop-services ok
  check "each unit's stop time, and systemd's kill, in the detail" grep -qF \
    '"detail": "domovoi-web.service 0.412 s; domovoi-core.service 90.457 s (systemd SIGKILLed it after TimeoutStopSec)"' \
    "$RESULT"
  check "nothing killed by the script" not_called "systemctl kill"
  end_case
}

case_a_unit_already_down_is_said_to_be() {
  new_case a_unit_already_down_is_said_to_be
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$STATE/stopped-domovoi-web.service"
  printf 'Result=success\nActiveExitTimestampMonotonic=1000000\nInactiveEnterTimestampMonotonic=1250000\n' \
    >"$STATE/show-domovoi-core.service"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "detail" grep -qF \
    '"detail": "domovoi-web.service was not running; domovoi-core.service 0.250 s"' "$RESULT"
  end_case
}

case_a_hung_stop_is_killed_and_the_restart_goes_on() {
  new_case a_hung_stop_is_killed_and_the_restart_goes_on
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo domovoi-core.service >"$STATE/stop-hangs"
  STOP_TIMEOUT=1 run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "stop step ok" step_is stop-services ok
  check "SIGKILLs the core" called "systemctl kill --signal=SIGKILL domovoi-core.service"
  check "leaves the web alone" not_called "systemctl kill --signal=SIGKILL domovoi-web.service"
  check "says so in the detail" grep -qF \
    'domovoi-core.service (still stopping after 1s: SIGKILLed by this script)' "$RESULT"
  check "then starts" again_after "systemctl kill" "systemctl start domovoi-core.service domovoi-web.service"
  check "the stop step is bounded" step_took_under stop-services 5
  end_case
}

case_a_hung_stop_during_an_update_still_updates() {
  new_case a_hung_stop_during_an_update_still_updates
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE b (id int);\n' >"$REPO/domovoi/db/migrations/V002__b.sql"
  local sha_b; sha_b=$(commit_all "B: migration")
  echo domovoi-core.service >"$STATE/stop-hangs"
  STOP_TIMEOUT=1 run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "backed up first" before "pg_dump" "systemctl kill --signal=SIGKILL domovoi-core.service"
  check "migrated after the kill" again_after "systemctl kill" "systemctl restart domovoi-db.service"
  check "no rollback" not_called "reset --keep"
  check "applied_sha moved" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_a_unit_that_survives_sigkill_fails_the_stop() {
  new_case a_unit_that_survives_sigkill_fails_the_stop
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo domovoi-core.service >"$STATE/stop-hangs"
  echo domovoi-core.service >"$STATE/kill-fails"
  STOP_TIMEOUT=1 run_update
  check "exit 1" eq "$RC" 1
  check "status failed" eq "$(field status)" '"failed"'
  check "stop step failed" step_is stop-services failed
  check "error names the unit" grep -qF 'still running after SIGKILL: domovoi-core.service' "$RESULT"
  check "still tries to bring the house back" called "systemctl start domovoi-core.service domovoi-web.service"
  check "bounded even so" step_took_under stop-services 6
  end_case
}

# ─── the search helper (SearXNG) follows the internet answer ─────────────

case_searxng_started_after_a_healthy_restart() {
  new_case searxng_started_after_a_healthy_restart
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo always >"$STATE/internet-policy"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "reads the answer the core's way" called "python -m domovoi.egress --print-policy"
  check "starts the search helper" called "docker compose -f $UPD/searxng-compose.yml --project-directory $REPO/domovoi up -d --no-deps searxng"
  check "only after health" before "curl http://127.0.0.1:6369/api/health" "docker compose"
  check "a searxng step, ok" step_is searxng ok
  check "applied_sha unchanged" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_searxng_failure_never_fails_an_update() {
  new_case searxng_failure_never_fails_an_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  echo sometimes >"$STATE/internet-policy"
  : >"$STATE/fail-docker-compose"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "no error" eq "$(field error)" null
  check "tried to start it" called "up -d --no-deps searxng"
  check "only after health" before "curl http://127.0.0.1:6369/api/health" "docker compose"
  check "recorded as a warning" step_is searxng warn
  check "never as a failure" eq "$(grep -c '"name": "searxng", "status": "failed"' "$RESULT")" 0
  check "the reason is kept" eq "$(grep -c 'pull access denied' "$RESULT")" 1
  check "no rollback" not_called "reset --keep"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_searxng_stopped_for_never() {
  new_case searxng_stopped_for_never
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  echo true >"$STATE/searxng-running"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "asks whether it runs" called "docker inspect -f {{.State.Running}} domovoi-searxng"
  check "stops it" called "docker stop domovoi-searxng"
  check "never starts it" not_called "docker compose"
  check "a searxng step, ok" step_is searxng ok
  end_case
}

case_searxng_not_running_for_never_is_left_alone() {
  new_case searxng_not_running_for_never_is_left_alone
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no stop for a container that isn't running" not_called "docker stop"
  check "a searxng step, ok" step_is searxng ok
  end_case
}

case_searxng_left_alone_when_unanswered() {
  new_case searxng_left_alone_when_unanswered
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo true >"$STATE/searxng-running"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no compose" not_called "docker compose"
  check "no stop" not_called "docker stop"
  check "a searxng step, ok" step_is searxng ok
  check "says why" eq "$(grep -c "the internet question isn't answered" "$CASE/output.log")" 1
  end_case
}

case_searxng_opt_out_and_an_older_checkout() {
  new_case searxng_opt_out_and_an_older_checkout
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo always >"$STATE/internet-policy"
  # Ubuntu's jobs (os-jobs.sh) read the same answer: opted out of both,
  # nothing reads it.
  MANAGE_SEARXNG=0 MANAGE_OS_JOBS=0 run_update
  check "opted out: status ok" eq "$(field status)" '"ok"'
  check "opted out: no compose" not_called "docker compose"
  check "opted out of both: the answer isn't even read" not_called "domovoi.egress"
  MANAGE_SEARXNG=0 run_update
  check "only the search helper opted out: status ok" eq "$(field status)" '"ok"'
  check "only the search helper opted out: still no compose" not_called "docker compose"
  check "only the search helper opted out: os-jobs reads the answer" called "domovoi.egress --print-policy"
  : >"$STATE/egress-missing"
  run_update
  check "older checkout: status ok" eq "$(field status)" '"ok"'
  check "older checkout: no compose" not_called "docker compose"
  check "older checkout: a searxng step, ok" step_is searxng ok
  end_case
}

# 2026-10-03 review: the first start pulls ~375 MB. Unbounded, it held the
# update open for the whole pull, and the unit's TimeoutStartSec could kill
# the run into a "failed" result after core and web were already healthy.
case_searxng_hung_start_is_bounded_and_the_update_stays_ok() {
  new_case searxng_hung_start_is_bounded_and_the_update_stays_ok
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  echo always >"$STATE/internet-policy"
  : >"$STATE/hang-docker-compose"
  SEARXNG_TIMEOUT=2 run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "no error" eq "$(field error)" null
  check "tried to start it" called "up -d --no-deps searxng"
  check "a warning, not a failure" step_is searxng warn
  check "the warning says why" eq "$(grep -c 'did not start within 2s' "$RESULT")" 1
  check "bounded: the step took under 20 s" step_took_under searxng 20
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  check "no rollback" not_called "reset --keep"
  end_case
}

write_systemd_run() {
  local bin=$1
  mkdir -p "$bin"
  cat >"$bin/systemd-run" <<'SH'
#!/usr/bin/env bash
echo "systemd-run $*" >>"$SHIM_STATE/calls.log"
exit 0
SH
  chmod +x "$bin/systemd-run"
}

case_searxng_start_detached_under_systemd() {
  new_case searxng_start_detached_under_systemd
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo sometimes >"$STATE/internet-policy"
  write_systemd_run "$CASE/sdbin"
  SEARXNG_DETACH=1 run_update "$CASE/sdbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "handed to a transient unit" called "systemd-run --no-block --collect --quiet --unit=domovoi-searxng-start docker compose -f $UPD/searxng-compose.yml --project-directory $REPO/domovoi up -d --no-deps searxng"
  check "the update did not run compose itself" eq "$(grep -c '^docker compose' "$STATE/calls.log")" 0
  check "a searxng step, ok" step_is searxng ok
  check "says it starts in the background" eq "$(grep -c 'in the background' "$RESULT")" 1
  end_case
}

# ─── Ubuntu's own background jobs follow the internet answer ─────────────
#
# Owner decision 2026-10-11: under never the updaters, news and
# crash-report timers are masked (scripts/linux/os-jobs.sh, which
# provision.sh runs too), and they come back when the answer does; on WSL
# wsl-pro and snapd stay off. The update unit re-applies it after every
# healthy restart or update, so an answer changed in Settings takes effect
# at the next Restart. A step is recorded only when something changed.

# os_units [--wsl] UNIT...: Ubuntu's units in the helper's root, with
# systemd as PID 1 (so the helper calls systemctl) and a bare-metal kernel,
# or a WSL one.
os_units() {
  local kernel=6.8.0-45-generic
  if [ "${1-}" = --wsl ]; then kernel=6.6.87.2-microsoft-standard-WSL2; shift; fi
  mkdir -p "$OSROOT/usr/lib/systemd/system" "$OSROOT/etc/systemd/system" "$OSROOT/proc/1" "$OSROOT/proc/sys/kernel"
  echo systemd >"$OSROOT/proc/1/comm"
  echo "$kernel" >"$OSROOT/proc/sys/kernel/osrelease"
  local u
  for u in "$@"; do : >"$OSROOT/usr/lib/systemd/system/$u"; done
}
os_masked() { [ "$(readlink "$OSROOT/etc/systemd/system/$1" 2>/dev/null)" = /dev/null ]; }
os_not_masked() { ! os_masked "$1"; }

case_os_jobs_follow_the_answer_on_restarts() {
  new_case os_jobs_follow_the_answer_on_restarts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer snapd.service snapd.socket wsl-pro.service
  echo never >"$STATE/internet-policy"
  run_update
  check "never: status ok" eq "$(field status)" '"ok"'
  check "never: a step after the search helper's" eq "$(step_names)" "signature stop-services start-services health searxng os-jobs"
  check "never: an ok step" step_is os-jobs ok
  check "never: it says what it masked" grep -qF '"detail": "masked apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer' "$RESULT"
  for u in apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer; do check "never: $u masked" os_masked "$u"; done
  check "never: snapd is the administrator's on bare metal" os_not_masked snapd.service
  check "never: so is wsl-pro" os_not_masked wsl-pro.service
  check "never: written down" grep -qx apt-daily.timer "$OSROOT/var/lib/domovoi-os-jobs/masked"
  check "never: systemd told" called "systemctl daemon-reload"
  # Real WSL run 2026-10-11: a masked timer still running at the reload
  # fails ("Unit to trigger vanished") and the box reports degraded. Each
  # is stopped before the reload, and every unit masked has its failed
  # mark cleared after it; the shutdown helper is left running.
  for u in apt-daily.timer apt-daily-upgrade.timer motd-news.timer; do
    check "never: $u stopped before systemd reloads" before "systemctl stop $u" "systemctl daemon-reload"
  done
  check "never: the shutdown helper left running" not_called "systemctl stop unattended-upgrades.service"
  for u in apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer; do
    check "never: $u's failed mark cleared after the reload" before "systemctl daemon-reload" "systemctl reset-failed $u"
  done
  check "never: after health" before "curl http://127.0.0.1:6369/api/health" "systemctl daemon-reload"
  # The household answers Yes in Settings, then presses Restart.
  echo always >"$STATE/internet-policy"
  run_update
  check "always: status ok" eq "$(field status)" '"ok"'
  check "always: an ok step" step_is os-jobs ok
  check "always: it says what it unmasked" grep -qF 'unmasked apt-daily-upgrade.timer apt-daily.timer motd-news.timer unattended-upgrades.service' "$RESULT"
  for u in apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer; do check "always: $u unmasked" os_not_masked "$u"; done
  check "always: nothing left written down" test ! -f "$OSROOT/var/lib/domovoi-os-jobs/masked"
  check "always: failed marks cleared again" eq "$(grep -cxF "systemctl reset-failed apt-daily.timer" "$STATE/calls.log")" 2
  # Another restart: nothing to change, nothing recorded.
  run_update
  check "again: status ok" eq "$(field status)" '"ok"'
  check "again: no os-jobs step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "again: the journal says so" grep -qF "os-jobs: nothing to change (internet: always; WSL: no)" "$CASE/output.log"
  check "again: nothing reset" eq "$(grep -cxF "systemctl reset-failed apt-daily.timer" "$STATE/calls.log")" 2
  end_case
}

case_os_jobs_on_wsl_keep_snapd_off() {
  new_case os_jobs_on_wsl_keep_snapd_off
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units --wsl apt-daily.timer snapd.service snapd.socket snapd.seeded.service snapd.snap-repair.timer wsl-pro.service
  echo sometimes >"$STATE/internet-policy"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "an ok step" step_is os-jobs ok
  for u in wsl-pro.service snapd.service snapd.socket snapd.seeded.service snapd.snap-repair.timer; do check "$u masked (WSL)" os_masked "$u"; done
  check "disabled and stopped first" called "systemctl disable --now wsl-pro.service"
  check "before systemd reloads" before "systemctl disable --now wsl-pro.service" "systemctl daemon-reload"
  for u in wsl-pro.service snapd.service snapd.socket snapd.seeded.service snapd.snap-repair.timer; do
    check "$u's failed mark cleared after the reload" before "systemctl daemon-reload" "systemctl reset-failed $u"
  done
  check "the updaters run as shipped (sometimes)" os_not_masked apt-daily.timer
  end_case
}

case_os_jobs_opt_out_and_failure_never_fail_an_update() {
  new_case os_jobs_opt_out_and_failure_never_fail_an_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units apt-daily.timer
  echo never >"$STATE/internet-policy"
  MANAGE_OS_JOBS=0 run_update
  check "opted out: status ok" eq "$(field status)" '"ok"'
  check "opted out: no os-jobs step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "opted out: nothing masked" os_not_masked apt-daily.timer
  check "opted out: said so" grep -qF "Ubuntu's background jobs left alone (DOMOVOI_MANAGE_OS_JOBS=0)" "$CASE/output.log"
  # A full update whose helper can't mask (here: no unit directory to write
  # in): a warn step, and the update stays ok.
  rm -rf "$OSROOT/etc/systemd/system"; : >"$OSROOT/etc/systemd/system"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  run_update
  check "failure: exit 0" eq "$RC" 0
  check "failure: status ok" eq "$(field status)" '"ok"'
  check "failure: mode update" eq "$(field mode)" '"update"'
  check "failure: a warn step" step_is os-jobs warn
  check "failure: it says why" grep -qF "could not mask apt-daily.timer" "$RESULT"
  # The detail is the helper's own lines (the Version card shows it), not
  # mkdir's raw error.
  check "failure: the detail the card shows" grep -qF '"detail": "Ubuntu'"'"'s background jobs: could not mask apt-daily.timer' "$RESULT"
  check "failure: no raw tool output in it" eq "$(grep -c 'mkdir: cannot' "$RESULT")" 0
  # Review 2026-10-11, finding 3: written down first, crossed off when the
  # mask failed, so the record never names a unit that is not masked.
  check "failure: nothing left written down" test ! -f "$OSROOT/var/lib/domovoi-os-jobs/masked"
  check "failure: no error on the run" eq "$(field error)" null
  check "failure: no rollback" not_called "reset --keep"
  check "failure: applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# Review 2026-10-11, finding 1: a mask the administrator made before stays
# through never and back to always; only what os-jobs.sh wrote down is
# taken back. (A helper that unmasks every listed unit whatever its record
# says fails this case.)
case_os_jobs_an_admins_mask_stays_through_never_and_always() {
  new_case os_jobs_an_admins_mask_stays_through_never_and_always
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units apt-daily.timer motd-news.timer ua-timer.timer
  ln -s /dev/null "$OSROOT/etc/systemd/system/motd-news.timer"
  check "set up: the admin's mask is there" os_masked motd-news.timer
  echo never >"$STATE/internet-policy"
  run_update
  check "never: status ok" eq "$(field status)" '"ok"'
  check "never: apt-daily masked" os_masked apt-daily.timer
  check "never: ua-timer masked" os_masked ua-timer.timer
  check "never: the admin's mask not written down" eq "$(grep -cx motd-news.timer "$OSROOT/var/lib/domovoi-os-jobs/masked")" 0
  check "never: what it masked is" grep -qx apt-daily.timer "$OSROOT/var/lib/domovoi-os-jobs/masked"
  echo always >"$STATE/internet-policy"
  run_update
  check "always: status ok" eq "$(field status)" '"ok"'
  check "always: apt-daily unmasked" os_not_masked apt-daily.timer
  check "always: ua-timer unmasked" os_not_masked ua-timer.timer
  check "always: the admin's mask stays" os_masked motd-news.timer
  check "always: the step names only its own" grep -qF '"detail": "unmasked apt-daily.timer ua-timer.timer (internet: always; WSL: no)"' "$RESULT"
  echo sometimes >"$STATE/internet-policy"
  run_update
  check "again: the admin's mask still stays" os_masked motd-news.timer
  check "again: no os-jobs step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

# Review 2026-10-11, finding 1: the Beelink's case. Bare metal, the
# question unanswered, Ubuntu's units installed: nothing changes and the
# result gains no step.
case_os_jobs_unanswered_bare_metal_changes_nothing() {
  new_case os_jobs_unanswered_bare_metal_changes_nothing
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service motd-news.timer \
    ua-timer.timer apport-autoreport.path apport-autoreport.timer snapd.snap-repair.timer \
    snapd.service snapd.socket wsl-pro.service
  local before; before=$(ls -A "$OSROOT/etc/systemd/system")
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "no os-jobs step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "said why" grep -qF "os-jobs: nothing to change (internet: unanswered; WSL: no)" "$CASE/output.log"
  check "no unit file touched" eq "$(ls -A "$OSROOT/etc/systemd/system")" "$before"
  check "nothing written down" test ! -e "$OSROOT/var/lib/domovoi-os-jobs"
  check "systemd not even asked" not_called "systemctl daemon-reload"
  end_case
}

# Review 2026-10-11, finding 3: os-jobs.sh writes a unit down before it
# masks it. A run killed in between leaves it written down and not masked:
# the next always run crosses it off without touching it, the next never
# run masks it (written down once).
case_os_jobs_a_kill_between_record_and_mask_heals() {
  new_case os_jobs_a_kill_between_record_and_mask_heals
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  os_units apt-daily.timer motd-news.timer
  mkdir -p "$OSROOT/var/lib/domovoi-os-jobs"
  echo apt-daily.timer >"$OSROOT/var/lib/domovoi-os-jobs/masked"
  echo always >"$STATE/internet-policy"
  run_update
  check "always: status ok" eq "$(field status)" '"ok"'
  check "always: crossed off" grep -qF "crossed off apt-daily.timer" "$RESULT"
  check "always: not masked, not unmasked" os_not_masked apt-daily.timer
  check "always: the record is gone" test ! -f "$OSROOT/var/lib/domovoi-os-jobs/masked"
  echo apt-daily.timer >"$OSROOT/var/lib/domovoi-os-jobs/masked"
  echo never >"$STATE/internet-policy"
  run_update
  check "never: status ok" eq "$(field status)" '"ok"'
  check "never: masked now" os_masked apt-daily.timer
  check "never: written down once" eq "$(grep -cx apt-daily.timer "$OSROOT/var/lib/domovoi-os-jobs/masked")" 1
  check "never: motd-news too" os_masked motd-news.timer
  echo always >"$STATE/internet-policy"
  run_update
  check "back to always: both unmasked" eq "$(ls -A "$OSROOT/etc/systemd/system" | grep -c .)" 0
  end_case
}

# 2026-10-03 review: under INTERNET_ACCESS=never the update unit must not
# go online behind the answer's back (pip, docker build).
case_never_refuses_a_dependency_update() {
  new_case never_refuses_a_dependency_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps")
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status aborted" eq "$(field status)" '"aborted"'
  check "says the internet is off" eq "$(field error | grep -c 'internet access is turned off for this box')" 1
  check "names the dependencies" eq "$(field error | grep -c 'Python dependencies')" 1
  check "nothing stopped" not_called "systemctl stop"
  check "no pip" not_called "pip "
  check "no backup taken" not_called "pg_dump"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# A release bumps [project]'s version and nothing else in pyproject.toml:
# not a dependency change (design-notes V1-RELEASE-PLAN 1.6, trap 1), so a
# box whose answer is "never" still takes it, and no venv re-sync runs.
case_version_bump_alone_is_not_a_dependency_change() {
  new_case version_bump_alone_is_not_a_dependency_change
  record_retired_list
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  printf '[project]\nname = "domovoi"\nversion = "1.0.0rc2"\n' >"$REPO/pyproject.toml"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: release 1.0.0rc2")
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "not a dependency change" eq "$(field deps_changed)" false
  check "no pip" not_called "pip "
  check "read pyproject at both commits" called "git -C $REPO show $SHA_A:pyproject.toml"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# Anything else in pyproject.toml beside the version still is one: a new
# dependency, and a version line outside [project] (another tool's).
case_pyproject_beyond_the_version_is_a_dependency_change() {
  new_case pyproject_beyond_the_version_is_a_dependency_change
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  printf '[project]\nname = "domovoi"\nversion = "0"\n[tool.other]\nversion = "2"\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: another table's version")
  run_update
  check "refused under never" eq "$(field status)" '"aborted"'
  check "names the dependencies" eq "$(field error | grep -c 'Python dependencies')" 1
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  # Online, the version bump with a new dependency re-syncs.
  rm -f "$STATE/internet-policy"
  printf '[project]\nname = "domovoi"\nversion = "1.0.0"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "C: version and a dependency" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a dependency change" eq "$(field deps_changed)" true
  check "the venv re-synced" called "install -e .[real-clients,voice-profile]"
  end_case
}

# A pyproject.toml that the previous commit didn't have counts as changed
# (git show fails on that side).
case_pyproject_added_is_a_dependency_change() {
  new_case pyproject_added_is_a_dependency_change
  g rm -q pyproject.toml
  local sha_a2; sha_a2=$(commit_all "A2: no pyproject")
  mkdir -p "$UPD" && echo "$sha_a2" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "0"\n' >"$REPO/pyproject.toml"
  commit_all "B: pyproject back" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a dependency change" eq "$(field deps_changed)" true
  end_case
}

case_never_refuses_a_music_image_change() {
  new_case never_refuses_a_music_image_change
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd image" >/dev/null
  run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "names the image" eq "$(field error | grep -c 'music player image')" 1
  check "no docker build" not_called "docker build"
  check "nothing stopped" not_called "systemctl stop"
  end_case
}

case_never_mpd_conf_only_keeps_the_image() {
  new_case never_mpd_conf_only_keeps_the_image
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  printf 'music_directory "/music"\naudio_output { type "httpd" }\n' >"$REPO/domovoi/mpd.conf"
  local sha_b; sha_b=$(commit_all "B: mpd.conf")
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no docker build" not_called "docker build"
  check "rooms recreated for the new conf" called "docker rm -f domovoi-mpd-kitchen"
  check "says why" eq "$(grep -c 'keeping the domovoi-mpd:latest image' "$CASE/output.log")" 1
  check "no image recorded (none built)" test ! -e "$UPD/mpd-image.json"
  check "no mpd_record (no build)" eq "$(field mpd_record)" null
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_rollback_keeps_only_the_newest_failed_database() {
  new_case rollback_keeps_only_the_newest_failed_database
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # Left by an earlier rolled-back update: a full copy of the database.
  echo 1 >"$STATE/db-domovoi_failed_20260101000000"
  : >"$STATE/ledgers-domovoi_failed_20260101000000"
  # Another database's copies, and a name that only looks like one, stay.
  echo 1 >"$STATE/db-domovoi_test_failed_20260101000000"
  echo 1 >"$STATE/db-domovoi_failed_keepme"
  printf 'CREATE TABLE b (id int);\n' >"$REPO/domovoi/db/migrations/V002__b.sql"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: migration + broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "db restored" eq "$(field db_restored)" true
  check "the older copy is dropped" called 'DROP DATABASE IF EXISTS "domovoi_failed_20260101000000"'
  check "one replaced copy of domovoi left" eq "$(ls "$STATE" | grep -cE '^db-domovoi_failed_[0-9]{14}$')" 1
  check "and it is this run's" test ! -f "$STATE/db-domovoi_failed_20260101000000"
  check "the test twin's copy is not this series" test -f "$STATE/db-domovoi_test_failed_20260101000000"
  check "a name outside the pattern is left alone" test -f "$STATE/db-domovoi_failed_keepme"
  end_case
}

case_result_file_is_for_the_service_users_group() {
  new_case result_file_is_for_the_service_users_group
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_root_shims "$CASE/rootbin"
  # The service user's group is the tester's own, so chgrp works unprivileged.
  cat >"$CASE/rootbin/id" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -u ] && [ $# -eq 1 ]; then echo 0; exit 0; fi
if [ "${1-}" = -gn ]; then /usr/bin/id -g; exit 0; fi   # a gid chgrp takes
exec /usr/bin/id "$@"
SH
  cat >"$CASE/rootbin/chgrp" <<'SH'
#!/usr/bin/env bash
echo "chgrp $1 $2 $(basename "${3-}")" >>"$SHIM_STATE/calls.log"
exec /usr/bin/chgrp "$@"
SH
  chmod +x "$CASE/rootbin/id" "$CASE/rootbin/chgrp"
  run_update "$CASE/rootbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "the result goes to the service user's group" called "chgrp -- $(/usr/bin/id -g) .last-result.json."
  check "the SHA files are not regrouped" not_called ".applied_sha."
  # Only where the filesystem keeps POSIX modes and groups (not Git for
  # Windows' NTFS view).
  local probe=$CASE/mode-probe
  : >"$probe" && chmod 0640 "$probe"
  if [ "$(stat -c %a "$probe")" = 640 ]; then
    check "not world-readable" eq "$(stat -c %a "$RESULT")" 640
    check "group is the service user's" eq "$(stat -c %g "$RESULT")" "$(/usr/bin/id -g)"
    check "applied_sha still world-readable" eq "$(stat -c %a "$UPD/applied_sha")" 644
  fi
  end_case
}

# A compose file with digest-pinned images, committed on top of A and
# recorded as applied; echoes the new SHA. Used by the image-pin cases.
compose_base() {
  printf 'services:
  postgres:
    # postgres 16
    image: postgres:16@sha256:%s
' "$(printf 'a%.0s' {1..64})"     >"$REPO/domovoi/docker-compose.yml"
  local sha; sha=$(commit_all "A2: compose")
  mkdir -p "$UPD" && echo "$sha" >"$UPD/applied_sha"
  printf '%s' "$sha"
}

case_never_refuses_a_container_image_change() {
  new_case never_refuses_a_container_image_change
  local base; base=$(compose_base)
  echo never >"$STATE/internet-policy"
  sed -i "s/@sha256:a*/@sha256:$(printf 'b%.0s' {1..64})/" "$REPO/domovoi/docker-compose.yml"
  local sha_b; sha_b=$(commit_all "B: new postgres digest")
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status aborted" eq "$(field status)" '"aborted"'
  check "names the images" eq "$(field error | grep -c 'container images (docker compose would pull them)')" 1
  check "says the internet is off" eq "$(field error | grep -c 'internet access is turned off for this box')" 1
  check "nothing stopped" not_called "systemctl stop"
  check "no migrate (compose would pull)" not_called "systemctl restart domovoi-db.service"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$base"
  end_case
}

case_compose_comment_change_is_not_an_image_change() {
  new_case compose_comment_change_is_not_an_image_change
  compose_base >/dev/null
  echo never >"$STATE/internet-policy"
  sed -i 's/# postgres 16/# postgres 16, the database/' "$REPO/domovoi/docker-compose.yml"
  local sha_b; sha_b=$(commit_all "B: compose comment")
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "migrates as usual" called "systemctl restart domovoi-db.service"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_image_change_online_updates() {
  new_case image_change_online_updates
  compose_base >/dev/null
  echo sometimes >"$STATE/internet-policy"
  sed -i "s/@sha256:a*/@sha256:$(printf 'c%.0s' {1..64})/" "$REPO/domovoi/docker-compose.yml"
  local sha_b; sha_b=$(commit_all "B: new postgres digest")
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the answer was read before stopping anything" before "domovoi.egress --print-policy" "systemctl stop"
  check "domovoi-db brings the new image up" called "systemctl restart domovoi-db.service"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_unanswered_dependency_update_reads_the_answer_once() {
  new_case unanswered_dependency_update_reads_the_answer_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  commit_all "B: deps" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "syncs as before" called "install -e"
  check "the answer was read before stopping anything" before "domovoi.egress --print-policy" "systemctl stop"
  end_case
}

# ─── the hash-pinned lock (OPS-9) ────────────────────────────────────────

# write_linux_lock [PIN...]: the checkout's requirements-linux-py314.lock,
# with pip-compile's header (which names the Python it was compiled for)
# and one hash line per pin (default: numpy and the build tools).
write_linux_lock() {
  local p pins=("$@")
  [ "${#pins[@]}" -gt 0 ] || pins=(numpy==2.4.6 setuptools==81.0.0 wheel==0.48.0)
  {
    printf '#\n# This file is autogenerated by pip-compile with Python 3.14\n'
    printf '# by the following command:\n#\n#    bash scripts/linux/compile-linux-lock.sh\n#\n'
    printf -- '--extra-index-url https://download.pytorch.org/whl/cpu\n\n'
    for p in "${pins[@]}"; do
      printf '%s \\\n    --hash=sha256:%064d\n' "$p" 0
    done
  } >"$REPO/requirements-linux-py314.lock"
}

PIP_RUN="pip --disable-pip-version-check --no-input install"

# The build tools' requirements file sync_deps_locked hands pip: what the
# pip shim logged of it (one "pip-r-file:" line, the file's lines joined).
build_tools_file() { grep '^pip-r-file: ' "$STATE/calls.log" | grep -F -e 'setuptools==' | head -n 1; }

case_deps_from_the_hash_pinned_lock() {
  new_case deps_from_the_hash_pinned_lock
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b; sha_b=$(commit_all "B: a new lock")
  write_root_shims "$CASE/rootbin"
  USE_LOCK=1 run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a lock change is a dependency change" eq "$(field deps_changed)" true
  check "asks the venv which Python it runs" called "python -c import sys; print"
  check "build tools first, from a requirements file of the lock's own stanzas" \
    called "$PIP_RUN --require-hashes -r $UPD/build-tools."
  check "not the -c form Ubuntu 26.04's pip 25.1 refuses" not_called "-c $REPO/requirements-linux-py314.lock setuptools wheel"
  check "the file holds setuptools and wheel, hash lines and all" \
    eq "$(build_tools_file | grep -o '[a-z]*==[0-9.]*' | sort | tr '\n' ' ')" "setuptools==81.0.0 wheel==0.48.0 "
  check "with their hashes" eq "$(build_tools_file | grep -o -- '--hash=sha256:' | wc -l | tr -d ' ')" 2
  check "and nothing else of the lock" eq "$(build_tools_file | grep -c numpy)" 0
  check "the lock read as the service user, never by root" called "runuser -u tester -- awk -v roots=setuptools wheel"
  check "the temporary file removed" eq "$(ls "$UPD" | grep -c build-tools)" 0
  check "then every pin, hash-checked, no isolated build env" \
    called "$PIP_RUN --require-hashes --no-build-isolation -r $REPO/requirements-linux-py314.lock"
  check "then the checkout, adding nothing" called "$PIP_RUN --no-deps --no-build-isolation -e ."
  check "tools before pins" before "-r $UPD/build-tools." "--no-build-isolation -r"
  check "pins before the checkout" before "--no-build-isolation -r" "--no-deps --no-build-isolation -e ."
  check "pip still runs as the service user" called "runuser -u tester -- $CASE/venv/bin/python -m pip"
  check "the lock names its own torch index" not_called "install torch"
  check "no resolver install" not_called "install -e .["
  check "no dev extra" not_called "dev,"
  check "the step says so" grep -qF '"detail": "installed from requirements-linux-py314.lock, every package hash-checked"' "$RESULT"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# Owner decision 2026-10-11: the locked re-sync installs the build tools
# the way provision.sh does (the lock's own stanzas, through pip-compile's
# "# via" lines: wheel needs packaging), because pip 25.1 refuses
# "-c <lock> setuptools wheel". A lock in pip-compile's real shape.
case_locked_build_tools_take_what_they_need() {
  new_case locked_build_tools_take_what_they_need
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  cat >"$REPO/requirements-linux-py314.lock" <<'LOCK'
#
# This file is autogenerated by pip-compile with Python 3.14
# by the following command:
#
#    bash scripts/linux/compile-linux-lock.sh
#
--extra-index-url https://download.pytorch.org/whl/cpu

fastapi==1.0 \
    --hash=sha256:00
    # via -r requirements-linux-py314.in
packaging==26.2 \
    --hash=sha256:11 \
    --hash=sha256:12
    # via
    #   fastapi
    #   wheel
wheel==0.48.0 \
    --hash=sha256:22
    # via -r requirements-linux-py314.in

# The following packages are considered to be unsafe in a requirements file:
setuptools==81.0.0 \
    --hash=sha256:33
    # via -r requirements-linux-py314.in
LOCK
  local sha_b; sha_b=$(commit_all "B: a lock in pip-compile's shape")
  USE_LOCK=1 run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the build tools and what they need, nothing else" \
    eq "$(build_tools_file | grep -o '[a-z]*==[0-9.]*' | sort | tr '\n' ' ')" "packaging==26.2 setuptools==81.0.0 wheel==0.48.0 "
  check "every hash of each" eq "$(build_tools_file | grep -o -- '--hash=sha256:[0-9]*' | sort | tr '\n' ' ')" \
    "--hash=sha256:11 --hash=sha256:12 --hash=sha256:22 --hash=sha256:33 "
  check "the journal names them" grep -qF "build tools from requirements-linux-py314.lock: " "$CASE/output.log"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# A lock with no hash-pinned wheel to build with: the step fails before pip
# runs, and the update rolls back.
case_locked_resync_without_build_tools_rolls_back() {
  new_case locked_resync_without_build_tools_rolls_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0
  local sha_b; sha_b=$(commit_all "B: a lock without wheel")
  USE_LOCK=1 run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at sync-deps" eq "$(field error | grep -c 'failed at sync-deps')" 1
  check "says why" grep -qF "has no hash-pinned setuptools and wheel to build with" "$RESULT"
  check "no hash-checked install of B's pins" not_called "-r $REPO/requirements-linux-py314.lock"
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "bad_sha recorded" file_is "$UPD/bad_sha" "$sha_b"
  end_case
}

# A pin whose download doesn't match its hash (a tampered or substituted
# package): pip refuses, the update rolls back, and the rollback's re-sync
# of A goes through A's lock, hash-checked, with no unchecked pin restore.
case_lock_hash_mismatch_rolls_back() {
  new_case lock_hash_mismatch_rolls_back
  write_linux_lock numpy==2.4.6 setuptools==81.0.0 wheel==0.48.0
  SHA_A=$(commit_all "A: lock")
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b; sha_b=$(commit_all "B: a pin that does not match its hash")
  echo "$sha_b" >"$STATE/pip-fail-when-head"
  printf '%s\n' \
    'ERROR: THESE PACKAGES DO NOT MATCH THE HASHES FROM THE REQUIREMENTS FILE.' \
    '    numpy==2.4.7 from https://files.pythonhosted.org/packages/numpy-2.4.7.whl:' \
    '        Expected sha256 0000000000000000000000000000000000000000000000000000000000000000' \
    '             Got        1111111111111111111111111111111111111111111111111111111111111111' \
    >"$STATE/pip-fail-output"
  USE_LOCK=1 run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "failed at sync-deps" eq "$(field error | grep -c 'failed at sync-deps')" 1
  check "pip's refusal is in the result" grep -qF 'DO NOT MATCH THE HASHES' "$RESULT"
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "bad_sha recorded" file_is "$UPD/bad_sha" "$sha_b"
  check "applied_sha stays A" file_is "$UPD/applied_sha" "$SHA_A"
  check "A's lock re-installed, hash-checked" again_after "reset --keep" \
    "--require-hashes --no-build-isolation -r $REPO/requirements-linux-py314.lock"
  check "no unchecked pin restore after a locked re-sync" not_called "pip-r-file: requests==2.31.0"
  check "the pin step says why" grep -qF 'skipped: requirements-linux-py314.lock put back the exact versions' "$RESULT"
  end_case
}

# The owner opted in and the lock can't be used (here: the venv moved to
# another Python). The run goes on through the resolver, but never as a
# clean `ok` step: sync-deps is a `warn` whose detail says the lock was not
# applied and why, which the core keeps for the Version card (REV-15). The
# lock is looked at as the service user, never by root.
case_lock_for_another_python_falls_back_loudly() {
  new_case lock_for_another_python_falls_back_loudly
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo 3.13 >"$STATE/py-version"
  write_linux_lock
  commit_all "B: lock" >/dev/null
  write_root_shims "$CASE/rootbin"
  USE_LOCK=1 run_update "$CASE/rootbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "no hash-checked install" not_called "--require-hashes"
  check "resolver, no torch step" not_called "$PIP_RUN torch"
  check "the production extras" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "warns in the journal" grep -qF \
    "WARNING: not installing from a hash-pinned lock (requirements-linux-py314.lock is for Python 3.14 and the venv runs Python 3.13)" \
    "$CASE/output.log"
  check "sync-deps is a warn step, not ok" step_is sync-deps warn
  check "its detail says the lock was not applied, and why" grep -qF \
    '"detail": "lock not applied: requirements-linux-py314.lock is for Python 3.14 and the venv runs Python 3.13; resolved from the index without hash checks"' \
    "$RESULT"
  check "the lock is looked for as the service user" called "runuser -u tester -- test -f $REPO/requirements-linux-py314.lock"
  check "and its header read as the service user" called "runuser -u tester -- sed -n"
  end_case
}

# Opted in, and the checkout has no lock at all (renamed, or a checkout from
# before it): the same loud warn, with that reason.
case_lock_missing_when_opted_in_is_a_warn() {
  new_case lock_missing_when_opted_in_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps, no lock")
  USE_LOCK=1 run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "no hash-checked install" not_called "--require-hashes"
  check "the resolver install" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "sync-deps is a warn step" step_is sync-deps warn
  check "its detail names the missing lock" grep -qF \
    '"detail": "lock not applied: the checkout has no requirements-linux-py314.lock; resolved from the index without hash checks"' \
    "$RESULT"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# 2026-10-15: faster-whisper and resemblyzer are installed without their
# declared dependencies (PyAV, librosa), from the no-deps lock compiled
# beside the main one: hash-checked, --no-deps, after the main lock (which
# holds what they do use) and before the checkout.
case_deps_from_the_lock_and_the_no_deps_lock() {
  new_case deps_from_the_lock_and_the_no_deps_lock
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  printf 'faster-whisper==1.2.1 \\\n    --hash=sha256:%064d\n' 0 >"$REPO/requirements-linux-py314-no-deps.lock"
  commit_all "B: a lock and a no-deps lock" >/dev/null
  write_root_shims "$CASE/rootbin"
  USE_LOCK=1 run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the no-deps lock, hash-checked, without dependencies" \
    called "$PIP_RUN --require-hashes --no-deps -r $REPO/requirements-linux-py314-no-deps.lock"
  check "after the main lock" before "--no-build-isolation -r $REPO/requirements-linux-py314.lock" "--no-deps -r $REPO/requirements-linux-py314-no-deps.lock"
  check "before the checkout" before "--no-deps -r $REPO/requirements-linux-py314-no-deps.lock" "--no-deps --no-build-isolation -e ."
  check "nothing through the resolver" not_called "requirements-no-deps.in"
  end_case
}

# The resolver path (the default): with the production extras, the
# editable install, then requirements-no-deps.in without dependencies; a
# change to that file counts as a dependency change.
case_resolved_installs_the_no_deps_requirements() {
  new_case resolved_installs_the_no_deps_requirements
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'faster-whisper>=1.0,<2\nresemblyzer>=0.1.4\n' >"$REPO/requirements-no-deps.in"
  local sha_b; sha_b=$(commit_all "B: no-deps requirements")
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a requirements .in change is a dependency change" eq "$(field deps_changed)" true
  check "the extras" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "then the no-deps requirements" called "$PIP_RUN --no-deps -r requirements-no-deps.in"
  check "in that order" before "-e .[real-clients,voice-profile]" "--no-deps -r requirements-no-deps.in"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_resolved_without_speech_extras_skips_the_no_deps_requirements() {
  new_case resolved_without_speech_extras_skips_the_no_deps_requirements
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'faster-whisper>=1.0,<2\n' >"$REPO/requirements-no-deps.in"
  commit_all "B: no-deps requirements" >/dev/null
  DOMOVOI_PIP_EXTRAS="" run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the bare install" called "$PIP_RUN -e ."
  check "no speech packages" not_called "requirements-no-deps.in"
  end_case
}

case_extras_beyond_the_lock_are_resolved_and_said_to_be() {
  new_case extras_beyond_the_lock_are_resolved_and_said_to_be
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock
  commit_all "B: lock" >/dev/null
  USE_LOCK=1 DOMOVOI_PIP_EXTRAS="real-clients, voice-profile,fastlane,cuda" run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the lock first" called "--require-hashes --no-build-isolation -r"
  check "then only the extras outside it" called "$PIP_RUN -e .[fastlane,cuda]"
  check "after the lock" before "--no-deps --no-build-isolation -e ." "-e .[fastlane,cuda]"
  check "the lock's own extras are not resolved again" not_called "-e .[real-clients"
  check "the step says which were unchecked" grep -qF \
    'extras outside it (fastlane,cuda) resolved from the index without hash checks' "$RESULT"
  end_case
}

case_empty_deps_lock_opts_out() {
  new_case empty_deps_lock_opts_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock
  commit_all "B: lock" >/dev/null
  USE_LOCK=1 DOMOVOI_DEPS_LOCK= run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no hash-checked install" not_called "--require-hashes"
  check "the resolver install" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "a warn step: opted in, yet no lock" step_is sync-deps warn
  check "the step says why" grep -qF '"detail": "lock not applied: DOMOVOI_DEPS_LOCK is empty;' "$RESULT"
  end_case
}

# The lock is opt-in (DOMOVOI_USE_LOCK=1): a box that has not opted in
# re-syncs exactly as it did before the lock existed, and the step says the
# lock is there. A live install's first update after the lock lands must
# not move every package to the lock's versions.
case_lock_is_opt_in_and_off_by_default() {
  new_case lock_is_opt_in_and_off_by_default
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps and a new lock")
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a dependency change, as before" eq "$(field deps_changed)" true
  check "no hash-checked install" not_called "--require-hashes"
  check "the lock is not read for its Python" not_called "python -c import sys; print"
  check "no torch step since 1.3.0" not_called "$PIP_RUN torch"
  check "then the production extras, as before" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "no fallback warning: nothing was asked of the lock" not_said "WARNING: not installing from a hash-pinned lock"
  check "an ok step, not a warn: the owner did not opt in" step_is sync-deps ok
  check "the step says the lock is there to opt into" grep -qF \
    '"detail": "resolved from the index, as before; requirements-linux-py314.lock is in the checkout and opt-in (DOMOVOI_USE_LOCK=1, docs/LINUX_HOST.md)"' \
    "$RESULT"
  check "said once in the journal" eq "$(grep -c 'is in the checkout and opt-in' "$CASE/output.log")" 1
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# Only 1 opts in: any other value (yes, true, 0) leaves the resolver path.
case_use_lock_other_than_1_stays_off() {
  new_case use_lock_other_than_1_stays_off
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_linux_lock
  commit_all "B: lock" >/dev/null
  USE_LOCK=yes run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "no hash-checked install" not_called "--require-hashes"
  check "the resolver install" called "$PIP_RUN -e .[real-clients,voice-profile]"
  check "the step says the lock is opt-in" grep -qF 'is in the checkout and opt-in (DOMOVOI_USE_LOCK=1' "$RESULT"
  end_case
}

# ─── the helper-container secrets (2026-10 review REV-16) ────────────────
#
# docker-compose.yml requires LETTA_TOKEN and SEARXNG_SECRET from .env (no
# shared fallback any more), so an upgraded box's .env gets them, appended
# by the checkout's own `env_bootstrap --repair` run as the service user,
# before anything uses compose: domovoi-db's restart, the search helper.

ENV_ADDED_BOTH="domovoi/.env: added LETTA_TOKEN, SEARXNG_SECRET (appended values generated for this install)"

case_env_secrets_added_before_compose_on_an_update() {
  new_case env_secrets_added_before_compose_on_an_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE b (id int);\n' >"$REPO/domovoi/db/migrations/V002__b.sql"
  local sha_b; sha_b=$(commit_all "B: migration")
  echo "$REPO/$ENV_ADDED_BOTH" >"$STATE/env-repair-output"
  write_root_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the repair ran as the service user" \
    called "runuser -u tester -- $CASE/venv/bin/python -m domovoi.env_bootstrap --repair"
  check "after the pre-flight" before "status --porcelain" "domovoi.env_bootstrap --repair"
  check "before the backup" before "domovoi.env_bootstrap --repair" "pg_dump"
  check "before the stop" before "domovoi.env_bootstrap --repair" "systemctl stop"
  check "before domovoi-db's compose up" before "domovoi.env_bootstrap --repair" "systemctl restart domovoi-db.service"
  check "an ok step that says what was added" grep -qF \
    '{"name": "env-secrets", "status": "ok"' "$RESULT"
  check "its detail names the keys, never a value" grep -qF \
    '"detail": "added LETTA_TOKEN, SEARXNG_SECRET to domovoi/.env"' "$RESULT"
  check "the step sits after the pre-flight" eq "$(step_names | cut -d' ' -f1-3)" "signature preflight env-secrets"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_env_secrets_added_on_a_plain_restart() {
  new_case env_secrets_added_on_a_plain_restart
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo "$REPO/domovoi/.env: added SEARXNG_SECRET (appended values generated for this install)" >"$STATE/env-repair-output"
  echo sometimes >"$STATE/internet-policy"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "the step, then the restart's own" eq "$(step_names)" "signature env-secrets stop-services start-services health searxng"
  check "names the one it added" grep -qF '"detail": "added SEARXNG_SECRET to domovoi/.env"' "$RESULT"
  check "the search helper is started after it" before "domovoi.env_bootstrap --repair" "docker compose"
  end_case
}

# LETTA_TOKEN is the core's Letta password too: a running Letta keeps the
# old shared one until it is recreated, so chat mode would fail. Said as a
# warn the Version card shows, not silently.
case_env_secrets_with_a_running_letta_is_a_warn() {
  new_case env_secrets_with_a_running_letta_is_a_warn
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo "$REPO/$ENV_ADDED_BOTH" >"$STATE/env-repair-output"
  : >"$STATE/letta-running"
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is env-secrets warn
  check "that says how to recreate Letta" grep -qF \
    'domovoi-letta still runs with the old shared password, so chat mode fails until it is recreated: docker compose --profile chat up -d letta' \
    "$RESULT"
  check "and in the journal" grep -qF "WARNING: LETTA_TOKEN added while domovoi-letta runs" "$CASE/output.log"
  check "Letta itself is left alone" not_called "--profile chat"
  end_case
}

case_env_secrets_repair_failure_aborts_before_anything() {
  new_case env_secrets_repair_failure_aborts_before_anything
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'CREATE TABLE b (id int);\n' >"$REPO/domovoi/db/migrations/V002__b.sql"
  commit_all "B: migration" >/dev/null
  : >"$STATE/env-repair-fails"
  run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status aborted" eq "$(field status)" '"aborted"'
  check "the error says what and why" eq "$(field error | grep -c 'domovoi/.env lacks LETTA_TOKEN or SEARXNG_SECRET and could not be given them, so nothing was changed')" 1
  check "and carries the repair's own words" eq "$(field error | grep -c 'Permission denied')" 1
  check "a failed env-secrets step" step_is env-secrets failed
  check "no backup taken" not_called "pg_dump"
  check "nothing stopped" not_called "systemctl stop"
  check "no compose" not_called "docker compose"
  check "no bad_sha" eq "$(field bad_sha)" null
  check "applied_sha stays A" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

case_env_secrets_failure_on_a_plain_restart_restarts_nothing() {
  new_case env_secrets_failure_on_a_plain_restart_restarts_nothing
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$STATE/env-repair-fails"
  run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "nothing restarted" eq "$(field error | grep -c 'so nothing was restarted')" 1
  check "nothing stopped" not_called "systemctl stop"
  end_case
}

# ─── signed updates (2026-10 audit, A8-01: root ran whatever upstream main
# held; now HEAD must verify against the root-owned signers file) ─────────

# Does this box's ssh-keygen sign and verify (OpenSSH 8.0+)? Without it
# the cases that need real signatures are skipped, not failed. (Not a
# pipeline: under pipefail ssh-keygen's usage exit would be the answer.)
have_ssh_signing() { local out; out=$(ssh-keygen -Y 2>&1); [[ $out == *"requires an argument"* ]]; }

# Two ed25519 keys in dir $1, owner (listed in allowed_signers) and
# stranger (not), and the allowed_signers file. The principal is what git
# reports as the signer (%GS).
write_signing_keys() {
  mkdir -p "$1"
  ssh-keygen -q -t ed25519 -N '' -C owner -f "$1/owner" >/dev/null
  ssh-keygen -q -t ed25519 -N '' -C stranger -f "$1/stranger" >/dev/null
  printf 'owner@example.invalid namespaces="git" %s\n' "$(cut -d' ' -f1,2 "$1/owner.pub")" >"$1/allowed_signers"
}

# commit_signed KEY MSG: commit everything, SSH-signed with private key KEY.
commit_signed() {
  g add -A >/dev/null && g -c gpg.format=ssh -c user.signingkey="$1" commit -q -S -m "$2" && g rev-parse HEAD
}

# For the root cases: a stat that answers for the signers file alone with
# what signers-stat holds ("0 644" unless a case says otherwise), so the
# ownership check can be judged without being root; everything else real.
write_stat_shim() {
  mkdir -p "$1"
  cat >"$1/stat" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -c ] && [ "${2-}" = '%u %a' ] && [ "${3-}" = "$(cat "$SHIM_STATE/signers-path" 2>/dev/null)" ]; then
  echo "stat $*" >>"$SHIM_STATE/calls.log"
  cat "$SHIM_STATE/signers-stat" 2>/dev/null || echo "0 644"
  exit 0
fi
exec "$SHIM_REAL_STAT" "$@"
SH
  chmod +x "$1/stat"
}

# A bare upstream for the case's repo, origin set and main tracking it.
# Prints the URL as git stores it (under Git Bash that is the Windows
# spelling of the path, not the /tmp one this harness uses).
add_upstream() {
  local bare=$CASE/upstream.git
  git init -q --bare -b main "$bare"
  g remote add origin "$bare"
  g push -q origin main 2>/dev/null
  g branch -q --set-upstream-to=origin/main main
  g remote get-url origin
}

# The result's signature object, one field.
sig_field() { field signature | sed -n "s/.*\"$1\": \([^,}]*\).*/\1/p"; }

case_unsigned_head_warns_when_signing_is_not_enforced() {
  new_case unsigned_head_warns_when_signing_is_not_enforced
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok: the box keeps working" eq "$(field status)" '"ok"'
  check "a signature step, as a warning" step_is signature warn
  check "the step says why" grep -qF '"detail": "not enforced: HEAD is not signed, and there is no ' "$RESULT"
  check "the journal says so, loudly" grep -qF 'WARNING: signed updates are not enforced on this box' "$CASE/output.log"
  check "and points at the doc" grep -qF 'Signed updates' "$CASE/output.log"
  check "the result carries the state" eq "$(sig_field status)" '"unsigned"'
  check "and that it is not enforced" eq "$(sig_field enforced)" false
  check "the signers path it looked for" eq "$(sig_field allowed_signers)" "\"$CASE/no-allowed-signers\""
  check "no verification without a file to verify against" not_called "verify-commit"
  check "no git as root" not_called "safe.directory"
  end_case
}

case_signed_head_without_a_signers_file_is_unverified() {
  new_case signed_head_without_a_signers_file_is_unverified
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_signed "$CASE/keys/owner" "B: signed" >/dev/null
  run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a signature step, as a warning" step_is signature warn
  check "says it is signed but unchecked" grep -qF 'HEAD is signed, but there is no ' "$RESULT"
  check "the result says unverified" eq "$(sig_field status)" '"unverified"'
  check "read the commit as the service user" called "cat-file commit"
  end_case
}

case_signed_head_verifies_as_root_before_anything_runs() {
  new_case signed_head_verifies_as_root_before_anything_runs
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_signed "$CASE/keys/owner" "B: deps, signed")
  write_root_shims "$CASE/rootbin"
  write_stat_shim "$CASE/rootbin"
  echo "$CASE/keys/allowed_signers" >"$STATE/signers-path"
  SIGNERS=$CASE/keys/allowed_signers run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "a signature step, ok" step_is signature ok
  check "names the signer" grep -qF '"detail": "HEAD is signed by owner@example.invalid (SHA256:' "$RESULT"
  check "the result says verified" eq "$(sig_field status)" '"verified"'
  check "and who" eq "$(sig_field signer)" '"owner@example.invalid"'
  check "and that it is enforced" eq "$(sig_field enforced)" true
  check "root verified HEAD itself" called "git -c advice.graftFileDeprecated=false -c safe.directory=$REPO -c gpg.ssh.allowedSignersFile=$CASE/keys/allowed_signers"
  check "with the programs pinned" called "-c gpg.ssh.program=ssh-keygen -c gpg.program=false"
  check "and verify-commit on the exact HEAD" called "verify-commit $sha_b"
  check "not through runuser" not_called "runuser -u tester -- git -c safe.directory"
  check "the signers file was judged" called "stat -c %u %a $CASE/keys/allowed_signers"
  check "verified before the backup" before "verify-commit" "pg_dump"
  check "verified before anything stopped" before "verify-commit" "systemctl stop"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

case_unsigned_head_refused_when_enforced() {
  new_case unsigned_head_refused_when_enforced
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: unsigned")
  SIGNERS=$CASE/keys/allowed_signers run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status refused" eq "$(field status)" '"refused"'
  check "the signature step refused" step_is signature refused
  check "error says it is not signed" eq "$(field error | grep -c 'HEAD is not signed; signed updates are enforced by')" 1
  check "and what to do" eq "$(field error | grep -c 'Pull a commit signed by a listed key, or remove that file')" 1
  check "the result says unsigned" eq "$(sig_field status)" '"unsigned"'
  check "and enforced" eq "$(sig_field enforced)" true
  check "nothing stopped" not_called "systemctl stop"
  check "nothing started" not_called "systemctl start"
  check "no backup taken" not_called "pg_dump"
  check "no pip" not_called "pip "
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  check "no bad_sha: nothing was tried" eq "$(field bad_sha)" null
  # The pull had moved the files off A: the error says so, and how back.
  not_installed_said "$sha_b" "$SHA_A"
  check "and still why" eq "$(field error | grep -c 'Why: HEAD is not signed; signed updates are enforced by')" 1
  # The command it gives works (as this harness's user, the service user here).
  g reset -q --keep "$SHA_A"
  check "the command moves the files back" eq "$(g rev-parse HEAD)" "$SHA_A"
  end_case
}

case_plain_restart_is_refused_too_when_head_does_not_verify() {
  new_case plain_restart_is_refused_too_when_head_does_not_verify
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  SIGNERS=$CASE/keys/allowed_signers run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "mode never decided" eq "$(field mode)" null
  check "nothing stopped" not_called "systemctl stop"
  check "the signature step is the only step" eq "$(step_names)" "signature"
  # HEAD is the commit last installed: nothing on disk moved.
  nothing_changed_said
  end_case
}

case_head_signed_by_a_stranger_is_refused() {
  new_case head_signed_by_a_stranger_is_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_signed "$CASE/keys/stranger" "B: signed by a stranger")
  SIGNERS=$CASE/keys/allowed_signers run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status refused" eq "$(field status)" '"refused"'
  check "error names the file the key is not in" eq "$(field error | grep -c "the signature on HEAD is not by a key in $CASE/keys/allowed_signers")" 1
  check "and keeps ssh-keygen's reason" eq "$(field error | grep -c 'No principal matched')" 1
  check "the result says unverified" eq "$(sig_field status)" '"unverified"'
  check "nothing stopped" not_called "systemctl stop"
  check "no backup taken" not_called "pg_dump"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  end_case
}

case_a_signers_file_others_can_write_is_refused() {
  new_case a_signers_file_others_can_write_is_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_signed "$CASE/keys/owner" "B: signed" >/dev/null
  write_root_shims "$CASE/rootbin"
  write_stat_shim "$CASE/rootbin"
  echo "$CASE/keys/allowed_signers" >"$STATE/signers-path"
  echo "0 664" >"$STATE/signers-stat"
  SIGNERS=$CASE/keys/allowed_signers run_update "$CASE/rootbin"
  check "status refused" eq "$(field status)" '"refused"'
  check "says the file cannot be trusted" eq "$(field error | grep -c 'can be written by a user other than root (mode 664)')" 1
  check "never verified against it" not_called "verify-commit"
  check "nothing stopped" not_called "systemctl stop"
  echo "1001 644" >"$STATE/signers-stat"
  SIGNERS=$CASE/keys/allowed_signers run_update "$CASE/rootbin"
  check "not root's: refused" eq "$(field status)" '"refused"'
  check "says whose it is not" eq "$(field error | grep -c 'is not owned by root')" 1
  end_case
}

case_upstream_pin_mismatch_is_refused() {
  new_case upstream_pin_mismatch_is_refused
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "exit non-zero" test "$RC" -ne 0
  check "status refused" eq "$(field status)" '"refused"'
  check "an upstream step, refused" step_is upstream refused
  check "error names both" eq "$(field error | grep -c "origin is not set, not the pinned https://github.com/coders-farm-official/domovoi.git")" 1
  check "and where the pin lives" eq "$(field error | grep -c 'DOMOVOI_UPSTREAM_URL in /etc/default/domovoi-update')" 1
  check "refused before the signature check" eq "$(step_names)" "upstream"
  check "nothing stopped" not_called "systemctl stop"
  check "no backup taken" not_called "pg_dump"
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  not_installed_said "$sha_b" "$SHA_A"
  # The same with another remote in place.
  g remote add origin https://example.invalid/someone-else/domovoi.git
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi run_update
  check "another origin: refused" eq "$(field status)" '"refused"'
  check "names it, quoted" eq "$(field error | grep -c "origin is 'https://example.invalid/someone-else/domovoi.git', not the pinned")" 1
  end_case
}

case_upstream_branch_pin_mismatch_is_refused() {
  new_case upstream_branch_pin_mismatch_is_refused
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  local bare; bare=$(add_upstream)
  UPSTREAM_URL=$bare UPSTREAM_BRANCH=release run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "the URL matched, the branch did not" eq "$(field error | grep -c "tracks 'refs/remotes/origin/main', not the pinned origin/release")" 1
  check "nothing stopped" not_called "systemctl stop"
  not_installed_said "$(g rev-parse HEAD)" "$SHA_A"
  end_case
}

case_upstream_pin_that_matches_goes_on() {
  new_case upstream_pin_that_matches_goes_on
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  local bare; bare=$(add_upstream)
  # The pin without the .git and with a trailing slash is the same remote.
  UPSTREAM_URL=${bare%.git}/ UPSTREAM_BRANCH=main run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "an upstream step, ok" step_is upstream ok
  check "then the signature step" eq "$(step_names | cut -d' ' -f1,2)" "upstream signature"
  check "asked git for the remote (as the service user: git_as)" called "git -C $REPO remote get-url origin"
  check "and for the tracking branch" called "git -C $REPO rev-parse --symbolic-full-name @{u}"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# R7F-UPDATE-1: only root's own applied_sha names a commit to go back to.
# The core's pull record (prev_sha) and ORIG_HEAD are the service user's
# to write, so a refusal that has only those gives no command, and with
# no record at all it can't say "nothing was changed" either.
case_refusal_with_only_the_pull_record_gives_no_command() {
  new_case refusal_with_only_the_pull_record_gives_no_command
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  echo "$SHA_A" >"$CORE_STATE/prev_sha"
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "prev from the core's pull record" eq "$(field prev_source)" '"pull"'
  no_record_said "$sha_b"
  check "and why" eq "$(field error | grep -c "Why: the checkout's origin is not set, not the pinned")" 1
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  end_case
}

case_refusal_with_only_orig_head_gives_no_command() {
  new_case refusal_with_only_orig_head_gives_no_command
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  g update-ref ORIG_HEAD "$SHA_A"
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "prev from ORIG_HEAD" eq "$(field prev_source)" '"orig_head"'
  no_record_said "$sha_b"
  end_case
}

case_refusal_with_no_record_never_says_nothing_changed() {
  new_case refusal_with_no_record_never_says_nothing_changed
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "prev is HEAD itself" eq "$(field prev_source)" '"head"'
  no_record_said "$SHA_A"
  end_case
}

# A long checkout path (about 120 characters) and a long reason: the error
# runs past the 500 characters the core keeps, and the command is still
# whole inside them.
case_refusal_command_survives_the_cut_with_a_long_checkout_path_and_a_long_reason_xxxxxxxxxx() {
  new_case refusal_command_survives_the_cut_with_a_long_checkout_path_and_a_long_reason_xxxxxxxxxx
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  check "the checkout's path is long" test "${#REPO}" -ge 110
  UPSTREAM_URL=https://example.invalid/$(printf 'pin%.0s' $(seq 1 100)) run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "the error is past the cut" test "$(field error | wc -c)" -gt 520
  not_installed_said "$sha_b" "$SHA_A"
  end_case
}

# A crafted origin URL can't pass for more of the message: it is quoted,
# without its own quotes, and cut to 80 characters.
case_refusal_quotes_and_caps_a_crafted_origin() {
  new_case refusal_quotes_and_caps_a_crafted_origin
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  local pad; pad=$(printf 'x%.0s' $(seq 1 70))
  g remote add origin "https://example.invalid/$pad' run: sudo -u tester git -C /tmp reset --keep 0000000000000000000000000000000000000000"
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "the URL quoted and cut" eq "$(field error | grep -cF "origin is 'https://example.invalid/$(printf 'x%.0s' $(seq 1 56))...', not the pinned")" 1
  check "none of the fake command" eq "$(field error | grep -c 'reset --keep 0000')" 0
  check "one command, the real one" eq "$(field error | grep -o 'reset --keep' | wc -l | tr -d ' ')" 1
  not_installed_said "$sha_b" "$SHA_A"
  end_case
}

# Nor can a right-to-left override (U+202E) or other non-ASCII in it
# reorder the quoted text on screen: only printable ASCII is kept.
case_refusal_shows_only_printable_ascii_of_the_origin() {
  new_case refusal_shows_only_printable_ascii_of_the_origin
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  g remote add origin "https://example.invalid/a$(printf '\342\200\256')live.git"
  UPSTREAM_URL=https://github.com/coders-farm-official/domovoi.git run_update
  check "status refused" eq "$(field status)" '"refused"'
  check "the URL without the override" eq "$(field error | grep -cF "origin is 'https://example.invalid/alive.git', not the pinned")" 1
  check "no U+202E anywhere in the result" eq "$(grep -c "$(printf '\342\200\256')" "$RESULT")" 0
  check "nothing but ASCII in the error" eq "$(field error | LC_ALL=C grep -c '[^ -~]')" 0
  not_installed_said "$sha_b" "$SHA_A"
  end_case
}

# The pin provision.sh writes names both release channels ("stable main"):
# the dashboard's channel switch moves between them and the unit follows,
# any other branch is refused (and so is a comma-separated pin's).
case_upstream_pin_of_both_channels_takes_either() {
  new_case upstream_pin_of_both_channels_takes_either
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  local bare; bare=$(add_upstream)
  UPSTREAM_BRANCH="stable main" run_update
  check "main: status ok" eq "$(field status)" '"ok"'
  check "main: an upstream step, ok" step_is upstream ok
  # Settings > Version switched it to stable: a branch at HEAD, tracking
  # origin/stable.
  g push -q origin main:stable 2>/dev/null
  g fetch -q origin
  g checkout -q -B stable
  g branch -q --set-upstream-to origin/stable stable
  UPSTREAM_BRANCH="stable main" run_update
  check "stable: status ok" eq "$(field status)" '"ok"'
  check "stable: an upstream step, ok" step_is upstream ok
  UPSTREAM_BRANCH="stable,main" run_update
  check "commas: status ok" eq "$(field status)" '"ok"'
  # A branch outside the pin.
  g push -q origin main:release 2>/dev/null
  g fetch -q origin
  g checkout -q -B release
  g branch -q --set-upstream-to origin/release release
  UPSTREAM_BRANCH="stable main" run_update
  check "release: refused" eq "$(field status)" '"refused"'
  check "names both channels" eq "$(field error | grep -c "tracks 'refs/remotes/origin/release', not one of the pinned branches (origin/stable, origin/main)")" 1
  check "HEAD untouched" eq "$(g rev-parse HEAD)" "$sha_b"
  end_case
}

# With a branch pin, HEAD itself must be on a pinned branch as last fetched
# (root's git; the tracking config is the service user's): a local commit
# no pinned branch holds is refused, plain restart included. A box on
# stable past the latest release is on origin/main, and goes on.
case_upstream_pin_refuses_a_head_on_no_pinned_branch() {
  new_case upstream_pin_refuses_a_head_on_no_pinned_branch
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  local bare; bare=$(add_upstream)
  # stable is the release, A; main and HEAD are past it (B).
  g push -q origin main:stable 2>/dev/null
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  g push -q origin main 2>/dev/null
  g fetch -q origin
  g checkout -q -B stable
  g branch -q --set-upstream-to origin/stable stable
  UPSTREAM_BRANCH="stable main" run_update
  check "past the release, on main: ok" eq "$(field status)" '"ok"'
  # Pinned to stable alone, the same box is on no pinned branch; HEAD is
  # what the first run applied, so it restarts with a warning (C2).
  : >"$STATE/calls.log"
  UPSTREAM_BRANCH=stable run_update
  check "stable alone: a warned restart" eq "$(field status)" '"ok"'
  check "an upstream step, warn" step_is upstream warn
  check "says why" grep -qF "HEAD ${sha_b:0:12} is on none of the pinned branches (origin/stable)" "$RESULT"
  # A commit of its own, never pushed: refused under both channels.
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  local sha_c; sha_c=$(commit_all "C: local only")
  UPSTREAM_BRANCH="stable main" run_update
  check "local commit: refused" eq "$(field status)" '"refused"'
  check "names both" eq "$(field error | grep -c 'is on none of the pinned branches (origin/stable, origin/main)')" 1
  not_installed_said "$sha_c" "$sha_b"
  end_case
}

# rc2 review C2: a pinned branch force-pushed back past this box's HEAD
# (upstream rewritten) must not stop a plain restart for ever. HEAD is the
# commit this box last applied: it restarts, with a warning the card shows.
# Anything else off the pinned branches is still refused.
case_a_rewound_upstream_still_restarts() {
  new_case a_rewound_upstream_still_restarts
  local bare; bare=$(add_upstream)
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  g push -q origin main 2>/dev/null
  mkdir -p "$UPD" && echo "$sha_b" >"$UPD/applied_sha"
  git -C "$bare" update-ref refs/heads/main "$SHA_A"
  g fetch -q origin 2>/dev/null
  UPSTREAM_BRANCH="stable main" run_update
  check "status ok" eq "$(field status)" '"ok"'
  check "a plain restart" eq "$(field mode)" '"restart"'
  check "an upstream step, warn" step_is upstream warn
  check "it says why" grep -qF "is the commit this box last applied, so this restart goes on" "$RESULT"
  check "restarted" called "systemctl start domovoi-core.service domovoi-web.service"
  # A new commit of its own on top: an update to it is refused.
  printf 'print("c")\n' >"$REPO/domovoi/app.py"
  commit_all "C: local only" >/dev/null
  : >"$STATE/calls.log"
  UPSTREAM_BRANCH="stable main" run_update
  check "C: refused" eq "$(field status)" '"refused"'
  check "C: nothing stopped" not_called "systemctl stop"
  end_case
}

# rc2 review C3: root's git ignores the service user's refs/replace. HEAD
# is an unsigned commit "replaced" by a signed one, the index reset and its
# changes hidden with skip-worktree: with signing enforced, refused.
case_a_replace_ref_never_passes_an_enforced_signature() {
  new_case a_replace_ref_never_passes_an_enforced_signature
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  write_signing_keys "$CASE/keys"
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 's\n' >"$REPO/review-s.txt"
  local sha_s; sha_s=$(commit_signed "$CASE/keys/owner" "S: signed")
  printf 'print("unsigned code")\n' >"$REPO/domovoi/app.py"
  local sha_u; sha_u=$(commit_all "U: unsigned")
  g replace "$sha_u" "$sha_s"
  g reset -q
  g diff --name-only | while read -r f; do g update-index --skip-worktree "$f"; done
  write_root_shims "$CASE/rootbin"
  write_stat_shim "$CASE/rootbin"
  echo "$CASE/keys/allowed_signers" >"$STATE/signers-path"
  SIGNERS=$CASE/keys/allowed_signers run_update "$CASE/rootbin"
  check "HEAD is the unsigned commit" eq "$(g rev-parse HEAD)" "$sha_u"
  check "refused" eq "$(field status)" '"refused"'
  check "not verified" test "$(sig_field status)" != '"verified"'
  check "nothing stopped" not_called "systemctl stop"
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# ─── Docker's GPU runtime (scripts/linux/gpu-runtime.sh, 2026-10-13) ─────
#
# A box installed before the helper existed gets the NVIDIA Container
# Toolkit at its next update or Restart, where an NVIDIA GPU is visible:
# while core and web are stopped, before domovoi-db's restart (a Docker
# restart bounces Postgres). Never fatal, never rolled back; a step only
# when something changed or the helper failed.

# ─── added system packages (xorriso for room sticks, 2026-10-16) ────────

# A box installed before xorriso was in provision.sh's list: the next
# healthy Restart installs it from Ubuntu's archive (no recommends, not
# held) as a step of its own after the search helper and Ubuntu's jobs;
# the Restart after that finds it and does nothing.
case_added_packages_installed_on_a_restart() {
  new_case added_packages_installed_on_a_restart
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_gpu_shims "$CASE/pkgbin"
  : >"$STATE/dpkg"
  echo always >"$STATE/internet-policy"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode restart" eq "$(field mode)" '"restart"'
  check "a step of its own, after the search helper" eq "$(step_names)" "signature stop-services start-services health searxng added-packages"
  check "an ok step" step_is added-packages ok
  check "it says what it installed" grep -qF '"detail": "installed xorriso tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client"' "$RESULT"
  check "no recommends, a short wait for apt's lock" called "apt-get -o Dpkg::Use-Pty=0 -o DPkg::Lock::Timeout=20 -q install -y --no-install-recommends xorriso tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client"
  check "installed after health" before "curl http://127.0.0.1:6369/api/health" "install -y --no-install-recommends xorriso"
  check "with the lists apt had: no update" not_called "DPkg::Lock::Timeout=20 -q update"
  check "not held" not_called "apt-mark"
  check "installed" grep -qx "xorriso=1" "$STATE/dpkg"
  check "the scan reader's OCR installed" grep -qx "tesseract-ocr-eng=1" "$STATE/dpkg"
  check "the update verifier's ssh-keygen installed (R7F-UPDATES-1)" grep -qx "openssh-client=1" "$STATE/dpkg"
  : >"$STATE/calls.log"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "again: status ok" eq "$(field status)" '"ok"'
  check "again: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "again: no apt" not_called "apt-get"
  end_case
}

# A box from before 1.4.0 already has xorriso: the next Restart installs
# only the scan reader's OCR, and the failure text names only what's missing.
case_added_packages_only_what_is_missing() {
  new_case added_packages_only_what_is_missing
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_gpu_shims "$CASE/pkgbin"
  echo "xorriso=1" >"$STATE/dpkg"
  echo always >"$STATE/internet-policy"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "an ok step" step_is added-packages ok
  check "it says what it installed" grep -qF '"detail": "installed tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client"' "$RESULT"
  check "only the missing ones" called "install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client"
  check "not xorriso again" not_called "--no-install-recommends xorriso"
  end_case
}

# A real update installs it too, and under never nothing is downloaded:
# no apt, no step, the journal says why.
case_added_packages_on_an_update_and_never_under_never() {
  new_case added_packages_on_an_update_and_never_under_never
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_gpu_shims "$CASE/pkgbin"
  : >"$STATE/dpkg"
  echo never >"$STATE/internet-policy"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "never: status ok" eq "$(field status)" '"ok"'
  check "never: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "never: no apt" not_called "apt-get"
  check "never: the journal says why" grep -qF "not installed while internet access is turned off: xorriso tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client (USB sticks for old computers need xorriso; reading scans and text in photos needs tesseract-ocr; offline kits need dosfstools and mtools; checking a signed release before an update needs ssh-keygen (openssh-client))" "$CASE/output.log"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  echo sometimes >"$STATE/internet-policy"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "update: status ok" eq "$(field status)" '"ok"'
  check "update: mode update" eq "$(field mode)" '"update"'
  check "update: an ok step" step_is added-packages ok
  check "update: after the plugins check and the search helper" eq "$(step_names)" "signature preflight backup stop-services migrate start-services health plugins searxng added-packages"
  check "update: installed" grep -qx "xorriso=1" "$STATE/dpkg"
  check "update: applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# ─── the core reads Ollama's models (offline kit, 1.5.0) ────────────────

# write_ollama_shims BIN: an ollama group and account whose home is
# $CASE/ollama-home (0750 is what the step makes of useradd's 0700/0750);
# `id -nG tester` answers from $STATE/groups, which the usermod shim
# appends to.
write_ollama_shims() {
  mkdir -p "$1" "$CASE/ollama-home"
  chmod 0700 "$CASE/ollama-home"
  : >"$STATE/groups"
  cat >"$1/getent" <<SH
#!/usr/bin/env bash
case "\${1-} \${2-}" in
  "group ollama") [ -e "$STATE/no-ollama-group" ] && exit 2; echo "ollama:x:998:" ;;
  "passwd ollama") echo "ollama:x:998:998::$CASE/ollama-home:/bin/false" ;;
  "passwd tester") echo "tester:x:1000:1000::$CASE/home:/bin/bash" ;;
  *) exit 2 ;;
esac
SH
  cat >"$1/id" <<SH
#!/usr/bin/env bash
if [ "\${1-}" = -nG ]; then echo "tester \$(tr '\n' ' ' <"$STATE/groups")"; exit 0; fi
exec /usr/bin/id "\$@"
SH
  cat >"$1/usermod" <<SH
#!/usr/bin/env bash
echo "usermod \$*" >>"$STATE/calls.log"
[ -e "$STATE/usermod-fail" ] && exit 6
[ "\${1-}" = -aG ] && echo "\$2" >>"$STATE/groups"
exit 0
SH
  chmod +x "$1/getent" "$1/id" "$1/usermod"
}

# A box provisioned before 1.5.0: the next Restart puts the service user in
# the ollama group and lets that group into Ollama's home, before the
# services stop (so the core starts in the group); the Restart after that
# changes nothing. Off: nothing.
case_ollama_access_granted_once() {
  new_case ollama_access_granted_once
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_ollama_shims "$CASE/olbin"
  MANAGE_OLLAMA_ACCESS=1 run_update "$CASE/olbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "a step before the services stop" eq "$(step_names)" "signature ollama-access stop-services start-services health searxng"
  check "an ok step" step_is ollama-access ok
  check "it joined the group" called "usermod -aG ollama tester"
  check "the home lets the group in" eq "$(stat -c %a "$CASE/ollama-home")" 750
  check "it says what it did" grep -qF "tester joined the ollama group" "$RESULT"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_ACCESS=1 run_update "$CASE/olbin"
  check "again: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "again: no usermod" not_called "usermod"
  chmod 0700 "$CASE/ollama-home"
  : >"$STATE/calls.log"
  MANAGE_OLLAMA_ACCESS=1 run_update "$CASE/olbin"
  check "a home closed again is opened to the group" eq "$(stat -c %a "$CASE/ollama-home")" 750
  check "only the home this time" step_is ollama-access ok
  check "no usermod this time" not_called "usermod"
  chmod 0700 "$CASE/ollama-home"
  MANAGE_OLLAMA_ACCESS=0 run_update "$CASE/olbin"
  check "off: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "off: the home as it was" eq "$(stat -c %a "$CASE/ollama-home")" 700
  end_case
}

# usermod fails: a warn step saying what it costs; the run stays ok.
# No ollama group (a box that uses another machine's Ollama): nothing.
case_ollama_access_failure_is_a_warning_and_no_group_is_nothing() {
  new_case ollama_access_failure_is_a_warning_and_no_group_is_nothing
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_ollama_shims "$CASE/olbin"
  touch "$STATE/usermod-fail"
  MANAGE_OLLAMA_ACCESS=1 run_update "$CASE/olbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is ollama-access warn
  check "it says what it costs" grep -qF "the offline kit downloads the models again instead of copying them" "$RESULT"
  rm -f "$STATE/usermod-fail"
  touch "$STATE/no-ollama-group"
  chmod 0700 "$CASE/ollama-home"
  MANAGE_OLLAMA_ACCESS=1 run_update "$CASE/olbin"
  check "no group: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  end_case
}

# apt fails (no network, a broken archive): a warn step in our words, after
# one more try with fresh lists; the run stays ok and nothing rolls back.
# DOMOVOI_MANAGE_PACKAGES=0 leaves the packages to the administrator.
case_added_packages_failure_is_a_warning_and_opt_out_is_honoured() {
  new_case added_packages_failure_is_a_warning_and_opt_out_is_honoured
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_gpu_shims "$CASE/pkgbin"
  : >"$STATE/dpkg"
  touch "$STATE/apt-fail"
  echo always >"$STATE/internet-policy"
  MANAGE_PACKAGES=1 run_update "$CASE/pkgbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is added-packages warn
  check "its detail is ours" grep -qF '"detail": "not installed: xorriso tesseract-ocr tesseract-ocr-eng dosfstools mtools openssh-client (apt-get failed, exit 100, or another program was using apt; journalctl -u domovoi-update says why). The next update or Restart tries again. USB sticks for old computers need xorriso; reading scans and text in photos needs tesseract-ocr; offline kits need dosfstools and mtools; checking a signed release before an update needs ssh-keygen (openssh-client)"' "$RESULT"
  check "tried again with fresh lists" called "apt-get -o Dpkg::Use-Pty=0 -o DPkg::Lock::Timeout=20 -q update"
  check "no error on the run" eq "$(field error)" null
  check "no rollback" not_called "reset --keep"
  check "not installed" eq "$(grep -c '^xorriso=' "$STATE/dpkg")" 0
  rm -f "$STATE/apt-fail"
  : >"$STATE/calls.log"
  MANAGE_PACKAGES=0 run_update "$CASE/pkgbin"
  check "opt-out: status ok" eq "$(field status)" '"ok"'
  check "opt-out: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "opt-out: no apt" not_called "apt-get"
  check "opt-out: the journal says so" grep -qF "added system packages left to the administrator (DOMOVOI_MANAGE_PACKAGES=0)" "$CASE/output.log"
  end_case
}

case_gpu_runtime_installed_while_the_services_are_stopped() {
  new_case gpu_runtime_installed_while_the_services_are_stopped
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  gpu_box
  echo always >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "an ok gpu-runtime step" step_is gpu-runtime ok
  check "it says what it did" grep -qF '"detail": "NVIDIA Container Toolkit 1.20.1-1 installed, Docker configured and restarted (WSL: yes; internet: always)"' "$RESULT"
  check "between the stop and domovoi-db's restart" eq "$(step_names)" "signature preflight backup stop-services gpu-runtime migrate start-services health plugins searxng"
  check "installed with core and web stopped" before "systemctl stop domovoi-web.service domovoi-core.service" "install -y --no-install-recommends $NVIDIA_PKGS"
  check "NVIDIA's key checked first" before "curl https://nvidia.github.io/libnvidia-container/gpgkey" "install -s"
  check "simulated before the install" before "install -s --no-install-recommends $NVIDIA_PKGS" "install -y --no-install-recommends $NVIDIA_PKGS"
  check "the keyring" grep -qx "KEY C95B321B61E88C1809C4F759DDCAE044F796ECB0" "$OSROOT/etc/apt/keyrings/nvidia-container-toolkit.asc"
  check "the source" grep -qx "Suites: /" "$OSROOT/etc/apt/sources.list.d/nvidia-container-toolkit.sources"
  check "Docker configured" called "nvidia-ctk runtime configure --runtime=docker --config=$OSROOT/etc/docker/daemon.json"
  check "Docker restarted before domovoi-db" before "systemctl restart docker.service" "systemctl restart domovoi-db.service"
  check "and before core and web start" before "systemctl restart docker.service" "systemctl start domovoi-core.service"
  check "the daemon runs the nvidia runtime" grep -q '"nvidia"' "$STATE/docker-loaded"
  check "no error" eq "$(field error)" null
  check "no rollback" not_called "reset --keep"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  # The next Restart: set up already, so nothing is done or recorded.
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "restart: status ok" eq "$(field status)" '"ok"'
  check "restart: no gpu-runtime step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "restart: the journal says so" grep -qF "gpu-runtime: already in place (NVIDIA Container Toolkit 1.20.1-1" "$CASE/output.log"
  check "restart: no download" not_called "curl https://nvidia"
  check "restart: no apt" not_called "apt-get"
  check "restart: Docker left alone" not_called "systemctl restart docker.service"
  check "restart: domovoi-db left alone" not_called "systemctl restart domovoi-db.service"
  end_case
}

# Under never nothing is downloaded: the toolkit stays uninstalled and the
# result gains no step.
case_gpu_runtime_under_never_downloads_nothing() {
  new_case gpu_runtime_under_never_downloads_nothing
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  echo never >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "no gpu-runtime step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "the journal says why" grep -qF "gpu-runtime: not installed: the NVIDIA Container Toolkit is a download and internet access is turned off" "$CASE/output.log"
  check "no download" not_called "curl https://nvidia"
  check "no apt" not_called "apt-get"
  check "Docker left alone" not_called "nvidia-ctk"
  check "not restarted" not_called "systemctl restart docker.service"
  check "domovoi-db left alone" not_called "systemctl restart domovoi-db.service"
  end_case
}

# The toolkit is there (an earlier run) but Docker lacks the runtime: on a
# plain Restart it is configured with nothing downloaded (under never
# too), Docker restarts, and so does domovoi-db before core and web start.
case_gpu_runtime_docker_restart_on_a_plain_restart_restarts_the_database() {
  new_case gpu_runtime_docker_restart_on_a_plain_restart_restarts_the_database
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  toolkit_installed
  echo never >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode restart" eq "$(field mode)" '"restart"'
  check "an ok gpu-runtime step" step_is gpu-runtime ok
  check "it says what it did" grep -qF '"detail": "Docker configured and restarted (WSL: yes; internet: never)"' "$RESULT"
  check "domovoi-db restarted after it" eq "$(step_names)" "signature stop-services gpu-runtime migrate start-services health searxng"
  check "and says why" grep -qF '"detail": "Docker was restarted for its GPU runtime"' "$RESULT"
  check "Docker before domovoi-db" before "systemctl restart docker.service" "systemctl restart domovoi-db.service"
  check "domovoi-db before core and web" before "systemctl restart domovoi-db.service" "systemctl start domovoi-core.service domovoi-web.service"
  check "no download" not_called "curl https://nvidia"
  check "no apt" not_called "apt-get"
  check "the daemon runs the nvidia runtime" grep -q '"nvidia"' "$STATE/docker-loaded"
  end_case
}

# A helper that fails (here NVIDIA's key is not the pinned one) is a warn
# step with its own summary: the update stands, nothing rolls back.
case_gpu_runtime_failure_is_a_warning() {
  new_case gpu_runtime_failure_is_a_warning
  record_retired_list
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: code")
  gpu_box
  echo 0000000000000000000000000000000000000000 >"$STATE/nvidia-fpr"
  echo sometimes >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "mode update" eq "$(field mode)" '"update"'
  check "a warn step" step_is gpu-runtime warn
  check "its detail is the helper's summary" grep -qF "\"detail\": \"Docker's GPU runtime: failed: NVIDIA's apt key from https://nvidia.github.io/libnvidia-container/gpgkey: its key has fingerprint '0000000000000000000000000000000000000000', the manifest pins C95B321B61E88C1809C4F759DDCAE044F796ECB0\"" "$RESULT"
  check "no error on the run" eq "$(field error)" null
  check "no rollback" not_called "reset --keep"
  check "the update went on" called "systemctl restart domovoi-db.service"
  check "nothing installed" not_called "install -y"
  check "Docker left alone" not_called "systemctl restart docker.service"
  check "no key installed" test ! -e "$OSROOT/etc/apt/keyrings/nvidia-container-toolkit.asc"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  end_case
}

# Docker won't start with the runtime configured: the helper puts
# daemon.json back (none there before: removed) and starts Docker again, a
# warn step says so, domovoi-db restarts (Docker did), and core and web
# come back as on any Restart.
case_gpu_runtime_docker_that_will_not_start_leaves_the_restart_ok() {
  new_case gpu_runtime_docker_that_will_not_start_leaves_the_restart_ok
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  toolkit_installed
  : >"$STATE/docker-rejects-nvidia"
  echo always >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is gpu-runtime warn
  check "it says Docker runs again" grep -qF "Docker's GPU runtime: failed: Docker did not start with the nvidia runtime configured; /etc/docker/daemon.json is back as it was and Docker runs again" "$RESULT"
  check "daemon.json gone again (there was none)" test ! -e "$OSROOT/etc/docker/daemon.json"
  check "Docker restarted twice" eq "$(grep -c 'systemctl restart docker.service' "$STATE/calls.log")" 2
  check "Docker up" test ! -e "$STATE/stopped-docker.service"
  check "domovoi-db restarted after it" called "systemctl restart domovoi-db.service"
  check "core and web started" called "systemctl start domovoi-core.service domovoi-web.service"
  check "healthy" step_is health ok
  check "the failure recorded" grep -qF "reason=failed: Docker did not start with the nvidia runtime configured" "$OSROOT/$GPU_FAILURE"
  # The next Restart does not bounce Docker (twice) all over again.
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "next Restart: status ok" eq "$(field status)" '"ok"'
  check "next Restart: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "next Restart: not retried" grep -qF "gpu-runtime: not retried: the last try failed at " "$CASE/output.log"
  check "next Restart: Docker left alone" not_called "systemctl restart docker.service"
  check "next Restart: not configured again" not_called "nvidia-ctk"
  check "next Restart: domovoi-db left alone" not_called "systemctl restart domovoi-db.service"
  end_case
}

# A failure is recorded and held off for a day (the helper's last-failure):
# the next Restart runs no apt-get at all and adds no step; a day later, or
# with other pins, it is tried again.
case_gpu_runtime_a_failure_is_not_retried_at_every_restart() {
  new_case gpu_runtime_a_failure_is_not_retried_at_every_restart
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  : >"$STATE/apt-fail"
  echo always >"$STATE/internet-policy"
  local rec=$OSROOT/$GPU_FAILURE rec_before aged
  run_update "$CASE/gpubin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is gpu-runtime warn
  check "apt-get update failed" grep -qF "\"detail\": \"Docker's GPU runtime: failed: apt-get update failed\"" "$RESULT"
  check "recorded: why" grep -qx "reason=failed: apt-get update failed" "$rec"
  check "recorded: the pins' hash" grep -qE '^pins=[0-9a-f]{64}$' "$rec"
  check "recorded: when" grep -qE '^at=[0-9]+$' "$rec"
  check "the journal says so" grep -qF "recorded in /$GPU_FAILURE" "$CASE/output.log"
  rec_before=$(cat "$rec")
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "next Restart: exit 0" eq "$RC" 0
  check "next Restart: status ok" eq "$(field status)" '"ok"'
  check "next Restart: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "next Restart: says when and why" grep -qF "gpu-runtime: not retried: the last try failed at " "$CASE/output.log"
  check "next Restart: and when it tries again" grep -qF "(apt-get update failed); it is tried again at the first update or Restart after " "$CASE/output.log"
  check "next Restart: or from the dashboard" grep -qF "or on Check the GPU and trainer again" "$CASE/output.log"
  check "next Restart: no apt-get at all" not_called "apt-get"
  check "next Restart: no download" not_called "curl https://nvidia"
  check "next Restart: Docker left alone" not_called "nvidia-ctk"
  check "next Restart: the record as it was" eq "$(cat "$rec")" "$rec_before"
  # A day and a second later: tried again, and recorded again.
  aged=$(( $(date +%s) - 86401 ))
  sed -i "s/^at=.*/at=$aged/" "$rec"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "a day later: tried again" called "$APT_UPDATE"
  check "a day later: a warn step" step_is gpu-runtime warn
  check "a day later: recorded anew" test "$(sed -n 's/^at=//p' "$rec")" -gt "$aged"
  # Other pins (a version, the key or the repository changed): at once.
  sed -i 's/^pins=.*/pins=0000000000000000000000000000000000000000000000000000000000000000/' "$rec"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "other pins: tried at once" called "$APT_UPDATE"
  check "other pins: a warn step" step_is gpu-runtime warn
  check "other pins: recorded for these pins" eq "$(sed -n 's/^pins=//p' "$rec")" "$(printf '%s\n' "$rec_before" | sed -n 's/^pins=//p')"
  end_case
}

# The dashboard's "Check the GPU and trainer again" leaves gpu-runtime-retry
# in the core's wake_trainer dir: the next run passes --force, whatever the
# result, and removes the flag as the service user. A run that sets the
# runtime up removes the record.
case_gpu_runtime_retry_flag_forces_a_try_and_success_clears_the_record() {
  new_case gpu_runtime_retry_flag_forces_a_try_and_success_clears_the_record
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  write_root_shims "$CASE/gpubin"
  write_getent "$CASE/gpubin"
  echo always >"$STATE/internet-policy"
  local rec=$OSROOT/$GPU_FAILURE flag=$CASE/home/.domovoi/wake_trainer/gpu-runtime-retry
  mkdir -p "$(dirname "$flag")"
  : >"$STATE/apt-fail"
  run_update "$CASE/gpubin"
  check "failed: a warn step" step_is gpu-runtime warn
  check "failed: recorded" test -f "$rec"
  # apt works again, but the record holds the next Restart off ...
  rm -f "$STATE/apt-fail"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "held off: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "held off: no apt-get" not_called "apt-get"
  # ... until the dashboard asks; that try fails again here: the flag goes
  # all the same, and the record is renewed.
  local recent=$(( $(date +%s) - 100 ))
  : >"$STATE/apt-fail"
  : >"$flag"
  sed -i "s/^at=.*/at=$recent/" "$rec"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "asked, failing: said so" grep -qF "the dashboard asked to check the GPU again ($flag)" "$CASE/output.log"
  check "asked, failing: tried at once" called "$APT_UPDATE"
  check "asked, failing: a warn step" step_is gpu-runtime warn
  check "asked, failing: the flag removed as the service user" called "runuser -u tester -- rm -f -- $flag"
  check "asked, failing: after the helper ran" before "$APT_UPDATE" "rm -f -- $flag"
  check "asked, failing: the flag gone" test ! -e "$flag"
  check "asked, failing: recorded anew" test "$(sed -n 's/^at=//p' "$rec")" -gt "$recent"
  # Asked again with apt working: set up, the record removed, the flag too.
  rm -f "$STATE/apt-fail"
  : >"$flag"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "asked: status ok" eq "$(field status)" '"ok"'
  check "asked: installed" called "install -y --no-install-recommends $NVIDIA_PKGS"
  check "asked: an ok step" step_is gpu-runtime ok
  check "asked: the record removed" test ! -e "$rec"
  check "asked: the journal says so" grep -qF "removed /$GPU_FAILURE: the last failure is past" "$CASE/output.log"
  check "asked: the flag gone" test ! -e "$flag"
  # A flag where WAKE_MODELS_DIR puts the core's state (read from .env the
  # core's way), on a box set up already: removed, nothing else done.
  mkdir -p "$CASE/models/wake_trainer"
  printf 'WAKE_MODELS_DIR="%s/models/wake_models"\n' "$CASE" >"$REPO/domovoi/.env"
  : >"$CASE/models/wake_trainer/gpu-runtime-retry"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "set up: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "set up: already in place" grep -qF "gpu-runtime: already in place" "$CASE/output.log"
  check "set up: the .env's flag read" grep -qF "the dashboard asked to check the GPU again ($CASE/models/wake_trainer/gpu-runtime-retry)" "$CASE/output.log"
  check "set up: and removed" test ! -e "$CASE/models/wake_trainer/gpu-runtime-retry"
  check "set up: no apt-get" not_called "apt-get"
  end_case
}

# No NVIDIA GPU (a WSL distro with another GPU's /dev/dxg; bare metal
# without the driver), or the administrator's opt-out: nothing, no step.
case_gpu_runtime_nothing_without_an_nvidia_gpu_or_when_opted_out() {
  new_case gpu_runtime_nothing_without_an_nvidia_gpu_or_when_opted_out
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  gpu_box
  rm -f "$OSROOT/usr/lib/wsl/lib/libcuda.so.1"
  echo always >"$STATE/internet-policy"
  run_update "$CASE/gpubin"
  check "WSL, no libcuda: status ok" eq "$(field status)" '"ok"'
  check "WSL, no libcuda: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "WSL, no libcuda: said why" grep -qF "gpu-runtime: no NVIDIA GPU visible (WSL: /dev/dxg but no /usr/lib/wsl/lib/libcuda.so.1" "$CASE/output.log"
  check "WSL, no libcuda: Docker left alone" not_called "nvidia-ctk"
  echo 6.8.0-45-generic >"$OSROOT/proc/sys/kernel/osrelease"
  : >"$STATE/calls.log"
  run_update "$CASE/gpubin"
  check "bare metal, no driver: status ok" eq "$(field status)" '"ok"'
  check "bare metal, no driver: asked the driver" called "nvidia-smi -L"
  check "bare metal, no driver: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "bare metal, no driver: Docker left alone" not_called "nvidia-ctk"
  echo 6.6.87.2-microsoft-standard-WSL2 >"$OSROOT/proc/sys/kernel/osrelease"
  : >"$OSROOT/usr/lib/wsl/lib/libcuda.so.1"
  : >"$STATE/calls.log"
  MANAGE_GPU_RUNTIME=off run_update "$CASE/gpubin"
  check "opted out: status ok" eq "$(field status)" '"ok"'
  check "opted out: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "opted out: said so" grep -qF "Docker's GPU runtime left alone (DOMOVOI_MANAGE_GPU_RUNTIME=off)" "$CASE/output.log"
  check "opted out: not even asked" not_called "nvidia-smi"
  check "opted out: nothing installed" not_called "apt-get"
  end_case
}

# ─── The wake-word trainer image follows scripts/wake_word/docker ────────
#
# Rebuilt after a healthy start only where it exists (training switched
# on) and its org.domovoi.wake-trainer.src label is not the checkout's tree
# id of that directory; as the service user; detached under systemd; never
# under never. A step only when it built, started a build, or could not.

# trainer_dir: the checkout gets scripts/wake_word/docker in a commit of
# its own, already applied (a plain restart follows); TREE is the git tree
# id of that directory.
trainer_dir() {
  mkdir -p "$REPO/scripts/wake_word/docker"
  printf 'FROM python:3.11-slim\n' >"$REPO/scripts/wake_word/docker/Dockerfile"
  local sha; sha=$(commit_all "trainer")
  mkdir -p "$UPD" && echo "$sha" >"$UPD/applied_sha"
  TREE=$(g rev-parse HEAD:scripts/wake_word/docker)
}

case_wake_trainer_without_an_image_does_nothing() {
  new_case wake_trainer_without_an_image_does_nothing
  trainer_dir
  echo always >"$STATE/internet-policy"
  MANAGE_WAKE_TRAINER=0 run_update
  check "opted out: status ok" eq "$(field status)" '"ok"'
  check "opted out: not even looked for" not_called "docker image inspect"
  check "opted out: said so" grep -qF "the wake-word trainer image left alone (DOMOVOI_MANAGE_WAKE_TRAINER=0)" "$CASE/output.log"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "looked for the image" called "docker image inspect domovoi-wake-trainer:latest"
  check "no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "no build" not_called "docker build"
  check "said why" grep -qF "no domovoi-wake-trainer:latest image: wake-word training is not switched on here" "$CASE/output.log"
  end_case
}

case_wake_trainer_out_of_date_is_rebuilt_as_the_service_user() {
  new_case wake_trainer_out_of_date_is_rebuilt_as_the_service_user
  trainer_dir
  echo domovoi-wake-trainer:latest >"$STATE/trainer-image"
  printf 'an-older-tree' >"$STATE/trainer-label"
  echo always >"$STATE/internet-policy"
  write_root_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "an ok step, after the search helper's" eq "$(step_names)" "signature stop-services start-services health searxng wake-trainer"
  check "it says so" grep -qF "\"detail\": \"domovoi-wake-trainer:latest rebuilt from this checkout's scripts/wake_word/docker\"" "$RESULT"
  check "built as the service user, labelled with the tree" called "runuser -u tester -- docker build --label org.domovoi.wake-trainer.src=$TREE -t domovoi-wake-trainer:latest $REPO/scripts/wake_word/docker"
  check "after the healthy start" before "curl http://127.0.0.1:6369/api/health" "docker build"
  check "the image now has the tree's label" eq "$(cat "$STATE/trainer-label")" "$TREE"
  : >"$STATE/calls.log"
  run_update "$CASE/rootbin"
  check "again: status ok" eq "$(field status)" '"ok"'
  check "again: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "again: no build" not_called "docker build"
  check "again: said why" grep -qF "domovoi-wake-trainer:latest is built from this checkout's scripts/wake_word/docker" "$CASE/output.log"
  end_case
}

case_wake_trainer_rebuild_detached_under_systemd() {
  new_case wake_trainer_rebuild_detached_under_systemd
  trainer_dir
  echo domovoi-wake-trainer:latest >"$STATE/trainer-image"
  echo sometimes >"$STATE/internet-policy"
  write_systemd_run "$CASE/sdbin"
  TRAINER_DETACH=1 run_update "$CASE/sdbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "handed to a transient unit, as the service user" called "systemd-run --no-block --collect --quiet --unit=domovoi-wake-trainer-build --uid=tester"
  check "building the tree, from the checkout" called "-p WorkingDirectory=$REPO docker build --label org.domovoi.wake-trainer.src=$TREE -t domovoi-wake-trainer:latest $REPO/scripts/wake_word/docker"
  check "the update did not build it itself" eq "$(grep -c '^docker build' "$STATE/calls.log")" 0
  check "an ok step" step_is wake-trainer ok
  check "says it runs in the background" grep -qF "rebuilding domovoi-wake-trainer:latest in the background (domovoi-wake-trainer-build" "$RESULT"
  end_case
}

case_wake_trainer_not_rebuilt_under_never() {
  new_case wake_trainer_not_rebuilt_under_never
  trainer_dir
  echo domovoi-wake-trainer:latest >"$STATE/trainer-image"
  printf 'an-older-tree' >"$STATE/trainer-label"
  echo never >"$STATE/internet-policy"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a warn step" step_is wake-trainer warn
  check "it says why" grep -qF "domovoi-wake-trainer:latest is out of date (scripts/wake_word/docker changed) and was not rebuilt: the build downloads, and internet access is turned off" "$RESULT"
  check "no build" not_called "docker build"
  end_case
}

# The name: DOMOVOI_WAKE_TRAINER_IMAGE, else WAKE_TRAINER_IMAGE in .env. One
# built here without the label (by hand, before there was one) is rebuilt;
# a registry's image (a name whose first part is a host) is pulled, never
# built here; a name docker would not take is a warning.
case_wake_trainer_image_names_and_registry_images() {
  new_case wake_trainer_image_names_and_registry_images
  trainer_dir
  printf 'WAKE_TRAINER_IMAGE=my-trainer:2
' >"$REPO/domovoi/.env"
  echo my-trainer:2 >"$STATE/trainer-image"
  echo always >"$STATE/internet-policy"
  run_update
  check "the .env's name: status ok" eq "$(field status)" '"ok"'
  check "the .env's name: looked up" called "docker image inspect my-trainer:2"
  check "no label: rebuilt" called "docker build --label org.domovoi.wake-trainer.src=$TREE -t my-trainer:2 $REPO/scripts/wake_word/docker"
  check "no label: an ok step" step_is wake-trainer ok
  : >"$STATE/calls.log"
  WAKE_TRAINER_IMAGE=ghcr.io/example/trainer:7 run_update
  check "a registry's image: status ok" eq "$(field status)" '"ok"'
  check "a registry's image: not even looked up" not_called "docker image inspect"
  check "a registry's image: not built" not_called "docker build"
  check "a registry's image: no step" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "a registry's image: said why" grep -qF "ghcr.io/example/trainer:7 is a registry's image: not rebuilt here" "$CASE/output.log"
  : >"$STATE/calls.log"
  WAKE_TRAINER_IMAGE=other-trainer:1 run_update
  check "the environment's name wins over the .env's" called "docker image inspect other-trainer:1"
  check "no such image: nothing built" not_called "docker build"
  : >"$STATE/calls.log"
  WAKE_TRAINER_IMAGE='Not An Image' run_update
  check "a bad name: status ok" eq "$(field status)" '"ok"'
  check "a bad name: a warn step" step_is wake-trainer warn
  check "a bad name: not looked up" not_called "docker image inspect"
  end_case
}

# domovoi/.env is read the way the core reads it (python-dotenv, through
# the checkout's python -m domovoi.config_env_writer --get, as the service
# user). Review of 2026-10-13: a Configuration value with a newline was
# written as one double-quoted value, and the line-based reader took its
# second line for WAKE_TRAINER_IMAGE=domovoi-mpd:latest, the name root's
# update then rebuilt and tagged. Every caller (MPD_IMAGE_TAG,
# MPD_CONTAINER_PREFIX, WAKE_TRAINER_IMAGE, UPDATE_STATE_DIR) reads the
# core's value; only a checkout without that reader is read line by line,
# and the journal says so.
case_dotenv_is_read_the_way_the_core_reads_it() {
  new_case dotenv_is_read_the_way_the_core_reads_it
  trainer_dir
  local prev; prev=$(cat "$UPD/applied_sha")
  printf 'FROM debian:trixie-slim\n' >"$REPO/domovoi/Dockerfile.mpd"
  commit_all "B: mpd" >/dev/null
  # The previous SHA comes from the core's pull record, in the
  # UPDATE_STATE_DIR the .env names (no DOMOVOI_CORE_STATE_DIR below).
  rm -f "$UPD/applied_sha"
  mkdir -p "$CASE/core-state-env"
  echo "$prev" >"$CASE/core-state-env/prev_sha"
  {
    printf '# the household'"'"'s settings\n'
    printf 'UPDATE_STATE_DIR="%s/core-state-env"   # the core'"'"'s pull record\n' "$CASE"
    printf 'MPD_IMAGE_TAG='"'"'my-mpd:1'"'"'\n'
    printf 'mpd_image_tag="my-mpd:5"   # the last one wins\n'
    printf 'MPD_CONTAINER_PREFIX=domovoi-mpd-k # rooms whose name starts so\n'
    printf 'BOT_NAME="Domo\nWAKE_TRAINER_IMAGE=domovoi-mpd:latest"\n'
  } >"$REPO/domovoi/.env"
  # Were the second line of BOT_NAME read as a setting, this image would be
  # rebuilt as the trainer.
  echo domovoi-mpd:latest >"$STATE/trainer-image"
  printf 'an-older-tree' >"$STATE/trainer-label"
  echo always >"$STATE/internet-policy"
  write_root_shims "$CASE/rootbin"
  CORE_STATE="" run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "UPDATE_STATE_DIR: up to its comment, the pull record found" eq "$(field prev_source)" '"pull"'
  check "mode update" eq "$(field mode)" '"update"'
  check "read as the service user, by the checkout's reader" called "runuser -u tester -- $CASE/venv/bin/python -m domovoi.config_env_writer --get WAKE_TRAINER_IMAGE"
  check "the trainer's default name" called "docker image inspect domovoi-wake-trainer:latest"
  check "the music player image never looked up as the trainer" not_called "docker image inspect domovoi-mpd:latest"
  check "never built under the trainer's label" not_called "--label org.domovoi.wake-trainer.src"
  check "no wake-trainer step" eq "$(step_names | grep -c wake-trainer)" 0
  check "MPD_IMAGE_TAG: quoted, the last one" called " -t my-mpd:5 -f $CASE/verified/domovoi/Dockerfile.mpd $CASE/verified/domovoi"
  check "MPD_CONTAINER_PREFIX: up to its comment" called "docker rm -f domovoi-mpd-kitchen"
  check "and only those rooms" not_called "docker rm -f domovoi-mpd-office"
  check "nothing read line by line" not_said "read line by line"
  # A checkout from before the reader: line by line, as before, and said.
  : >"$STATE/config-env-writer-missing"
  printf 'WAKE_TRAINER_IMAGE=my-trainer:2\n' >"$REPO/domovoi/.env"
  echo my-trainer:2 >"$STATE/trainer-image"
  : >"$STATE/calls.log"
  run_update "$CASE/rootbin"
  check "older checkout: status ok" eq "$(field status)" '"ok"'
  check "older checkout: said so" grep -qF "domovoi/.env: WAKE_TRAINER_IMAGE read line by line: this checkout's python -m domovoi.config_env_writer --get could not read it" "$CASE/output.log"
  check "older checkout: the line's name" called "docker image inspect my-trainer:2"
  check "older checkout: rebuilt" step_is wake-trainer ok
  end_case
}

# ─── the update verifier (scripts/linux/update-verifier.sh) ─────────────
#
# Delta security review 2026-10-16, S4 / REV-10: root ran and installed
# files from the service user's working tree. These cases run what
# domovoi-update.service runs now (run_unit: the verifier's prepare, then
# its run, as root) against a checkout the service user has tampered with,
# and check that nothing of the tampering reaches root.

# with_scripts: commit A gains this tree's scripts/linux (what the verifier
# copies out of a commit; its tests stay out), as a real checkout has it;
# applied_sha is that commit, so a run is a plain restart.
with_scripts() {
  mkdir -p "$REPO/scripts/linux/units"
  cp "$HERE"/../*.sh "$HERE/../provision-manifest.conf" "$REPO/scripts/linux/"
  cp "$HERE"/../units/* "$REPO/scripts/linux/units/"
  SHA_A=$(commit_all "A: with scripts/linux")
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  # Following origin/main, the development channel: the verifier's release
  # gate takes it unsigned (the verifier_stable_* cases follow stable).
  add_upstream >/dev/null
}

# run_unit: the update the way domovoi-update.service runs it now, as root.
run_unit() { UNIT=${UNIT:-1} VERIFIED=0 run_update "$CASE/rootbin"; }

# plant FILE MARK: the service user edits FILE in the checkout, without a
# commit, so that whoever runs it leaves MARK behind.
plant() { sed -i "2i echo planted >>$CASE/$2" "$1"; }
planted_ran() { [ -e "$CASE/$1" ]; }
not() { ! "$@"; }

# The verified copy of commit $1, and whether the run went on from it.
copy_of() { printf '%s/run/%s' "$CASE" "$1"; }
ran_from_copy() { grep -qF "running $(copy_of "$1")/scripts/linux/apply-update.sh" "$CASE/output.log"; }
apply_ran() { grep -q '^apply-update: ' "$CASE/output.log"; }

# Every git call on the checkout went through runuser: root's own git
# looked only at its mirror.
root_git_never_in_the_checkout() {
  local n_root n_user
  n_root=$(grep -c "^git -C $REPO " "$STATE/calls.log")
  n_user=$(grep -c "^runuser -u tester -- git -C $REPO " "$STATE/calls.log")
  [ "$n_root" = "$n_user" ] || { echo "      $n_root git calls on the checkout, $n_user of them as the service user"; return 1; }
  ! grep -qF "safe.directory=$REPO" "$STATE/calls.log" || { echo "      root's git opened the checkout"; return 1; }
}

case_verifier_runs_the_commit_not_the_edited_tree() {
  new_case verifier_runs_the_commit_not_the_edited_tree
  with_scripts
  write_root_shims "$CASE/rootbin"
  os_units apt-daily.timer
  echo never >"$STATE/internet-policy"
  plant "$REPO/scripts/linux/apply-update.sh" ran-apply-update
  plant "$REPO/scripts/linux/os-jobs.sh" ran-os-jobs
  plant "$REPO/scripts/linux/gpu-runtime.sh" ran-gpu-runtime
  plant "$REPO/scripts/linux/install-update-unit.sh" ran-install-update-unit
  plant "$REPO/scripts/linux/update-verifier.sh" ran-verifier
  check "git status sees the edits" test -n "$(g status --porcelain --untracked-files=no)"
  run_unit
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a plain restart" eq "$(field mode)" '"restart"'
  check "ran the verified copy of HEAD" ran_from_copy "$SHA_A"
  check "the edited apply-update.sh never ran" not planted_ran ran-apply-update
  check "the edited os-jobs.sh never ran" not planted_ran ran-os-jobs
  check "the edited gpu-runtime.sh never ran" not planted_ran ran-gpu-runtime
  check "the edited install-update-unit.sh never ran" not planted_ran ran-install-update-unit
  check "the edited verifier never ran" not planted_ran ran-verifier
  check "the commit's os-jobs.sh ran instead" step_is os-jobs ok
  check "and did its job" os_masked apt-daily.timer
  check "the copy holds the commit's os-jobs.sh" cmp -s "$(copy_of "$SHA_A")/scripts/linux/os-jobs.sh" "$HERE/../os-jobs.sh"
  check "the copy holds no tests" test ! -e "$(copy_of "$SHA_A")/scripts/linux/tests"
  check "the checkout was read by upload-pack as the service user" called "runuser -u tester -- git upload-pack"
  check "root's git only in its mirror" root_git_never_in_the_checkout
  check "signing not enforced: HEAD said unsigned" eq "$(sig_field status)" '"unsigned"'
  check "the mirror checks objects" eq "$(git -C "$UPD/mirror.git" config transfer.fsckObjects)" true
  end_case
}

case_verifier_journal_drop_in_never_follows_a_link() {
  new_case verifier_journal_drop_in_never_follows_a_link
  with_scripts
  write_root_shims "$CASE/rootbin"
  rm -f "$CASE/journald/50-domovoi.conf"
  printf 'root-only-secret-line\n' >"$CASE/secret"
  chmod 0600 "$CASE/secret"
  rm "$REPO/scripts/linux/units/journald-domovoi.conf"
  ln -s "$CASE/secret" "$REPO/scripts/linux/units/journald-domovoi.conf"
  run_unit
  local f=$CASE/journald/50-domovoi.conf
  check "status ok" eq "$(field status)" '"ok"'
  check "the drop-in was installed" step_is journal ok
  check "from the commit" cmp -s "$f" "$HERE/../units/journald-domovoi.conf"
  check "nothing of the link's target" not grep -q root-only-secret "$f"
  end_case
}

case_verifier_skip_worktree_edit_has_no_effect() {
  new_case verifier_skip_worktree_edit_has_no_effect
  with_scripts
  write_root_shims "$CASE/rootbin"
  os_units apt-daily.timer
  echo never >"$STATE/internet-policy"
  g update-index --skip-worktree scripts/linux/os-jobs.sh
  plant "$REPO/scripts/linux/os-jobs.sh" ran-os-jobs
  check "git status hides the edit" eq "$(g status --porcelain --untracked-files=no)" ""
  run_unit
  check "plain restart: status ok" eq "$(field status)" '"ok"'
  check "plain restart: the hidden edit never ran" not planted_ran ran-os-jobs
  check "plain restart: the commit's os-jobs.sh did" os_masked apt-daily.timer
  # A real update over the hidden edit: refused, before anything stops.
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  g add domovoi/app.py && g commit -q -m "B: app"
  local sha_b; sha_b=$(g rev-parse HEAD)
  : >"$STATE/calls.log"
  run_unit
  check "update: refused" eq "$(field status)" '"refused"'
  check "update: says why" grep -qF 'hidden from git status (skip-worktree or assume-unchanged)' "$RESULT"
  check "update: names the file" grep -qF 'S scripts/linux/os-jobs.sh' "$RESULT"
  check "update: a refused preflight" step_is preflight refused
  check "update: nothing stopped" not_called "systemctl stop"
  check "update: still not run" not planted_ran ran-os-jobs
  check "update: applied_sha unchanged" file_is "$UPD/applied_sha" "$SHA_A"
  check "update: to B" eq "$(field to_sha)" "\"$sha_b\""
  end_case
}

case_verifier_refuses_a_link_in_the_commit() {
  new_case verifier_refuses_a_link_in_the_commit
  with_scripts
  write_root_shims "$CASE/rootbin"
  rm "$REPO/scripts/linux/units/journald-domovoi.conf"
  ln -s /etc/shadow "$REPO/scripts/linux/units/journald-domovoi.conf"
  local sha_b; sha_b=$(commit_all "B: a symlink root would follow")
  check "the commit holds a link" eq "$(g ls-tree HEAD scripts/linux/units/journald-domovoi.conf | cut -c1-6)" 120000
  run_unit
  check "exit 1" eq "$RC" 1
  check "status failed" eq "$(field status)" '"failed"'
  check "a failed verify step" step_is verify failed
  check "says why" grep -qF 'scripts/linux/units/journald-domovoi.conf is a symbolic link' "$RESULT"
  check "to B" eq "$(field to_sha)" "\"$sha_b\""
  check "apply-update.sh never ran" not apply_ran
  check "nothing stopped" not_called "systemctl stop"
  check "no copy left" test ! -e "$(copy_of "$sha_b")"
  check "applied_sha unchanged" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# A signed A, the signers file in place, the stat shim saying it is root's.
signed_box() {
  write_signing_keys "$CASE/keys"
  with_scripts
  printf 'signed\n' >"$REPO/signed.txt"
  SHA_S=$(commit_signed "$CASE/keys/owner" "S: signed")
  echo "$SHA_S" >"$UPD/applied_sha"
  write_root_shims "$CASE/rootbin"
  write_stat_shim "$CASE/rootbin"
  echo "$CASE/keys/allowed_signers" >"$STATE/signers-path"
}

case_verifier_refuses_an_unsigned_head_when_enforced() {
  new_case verifier_refuses_an_unsigned_head_when_enforced
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  signed_box
  plant "$REPO/scripts/linux/apply-update.sh" ran-apply-update
  plant "$REPO/scripts/linux/os-jobs.sh" ran-os-jobs
  local sha_u; sha_u=$(commit_all "U: unsigned, with edited scripts")
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "exit 1" eq "$RC" 1
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused signature step" step_is signature refused
  check "the result's signature" eq "$(sig_field status)" '"unsigned"'
  check "enforced" eq "$(sig_field enforced)" true
  check "says how to fix it" grep -qF 'signed updates are enforced by' "$RESULT"
  check "from the applied commit" eq "$(field from_sha)" "\"$SHA_S\""
  check "to the unsigned one" eq "$(field to_sha)" "\"$sha_u\""
  not_installed_said "$sha_u" "$SHA_S"
  check "and still why" eq "$(field error | grep -c 'Why: HEAD is not signed; signed updates are enforced by')" 1
  check "verified in the mirror" called "-C $UPD/mirror.git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c advice.graftFileDeprecated=false -c gpg.ssh.allowedSignersFile=$CASE/keys/allowed_signers"
  check "apply-update.sh never ran" not apply_ran
  check "nothing of the commit ran" not planted_ran ran-apply-update
  check "nor its os-jobs.sh" not planted_ran ran-os-jobs
  check "nothing stopped" not_called "systemctl stop"
  check "no copy made" test ! -e "$(copy_of "$sha_u")"
  end_case
}

# The same refusal with HEAD at the commit last installed (signing turned
# on after it was installed): the files on disk are what runs already, so
# "nothing was changed" stays true and is what it says.
case_verifier_unsigned_head_at_the_applied_commit_changed_nothing() {
  new_case verifier_unsigned_head_at_the_applied_commit_changed_nothing
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  signed_box
  printf 'print("u")\n' >"$REPO/domovoi/app.py"
  local sha_u; sha_u=$(commit_all "U: unsigned")
  echo "$sha_u" >"$UPD/applied_sha"
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused signature step" step_is signature refused
  nothing_changed_said
  check "the old words" eq "$(field error | grep -c 'HEAD is not signed; signed updates are enforced by .*, so nothing was changed. Pull a commit signed by a listed key')" 1
  end_case
}

# A box with no applied_sha (root's record of the commit last installed):
# the refusal can't say "nothing was changed", and gives no command.
case_verifier_refusal_without_applied_sha_gives_no_command() {
  new_case verifier_refusal_without_applied_sha_gives_no_command
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  signed_box
  rm -f "$UPD/applied_sha"
  printf 'print("u")\n' >"$REPO/domovoi/app.py"
  local sha_u; sha_u=$(commit_all "U: unsigned")
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused signature step" step_is signature refused
  no_record_said "$sha_u"
  check "and still why" eq "$(field error | grep -c 'Why: HEAD is not signed; signed updates are enforced by')" 1
  end_case
}

case_verifier_signed_head_runs_the_signed_copy() {
  new_case verifier_signed_head_runs_the_signed_copy
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  signed_box
  plant "$REPO/scripts/linux/apply-update.sh" ran-apply-update
  plant "$REPO/scripts/linux/gpu-runtime.sh" ran-gpu-runtime
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "verified" eq "$(sig_field status)" '"verified"'
  check "enforced" eq "$(sig_field enforced)" true
  check "ran the signed copy" ran_from_copy "$SHA_S"
  check "the uncommitted edits never ran" not planted_ran ran-apply-update
  check "nor the gpu helper's" not planted_ran ran-gpu-runtime
  check "apply-update's own checks in the mirror" called "safe.directory=$UPD/mirror.git"
  check "root's git only in its mirror" root_git_never_in_the_checkout
  end_case
}

# rc2 review C3: a refs/replace in the service user's repository makes git
# read another commit for the one HEAD names. Root's mirror never gets it,
# and root's git never follows one.
case_verifier_ignores_the_checkouts_replace_refs() {
  new_case verifier_ignores_the_checkouts_replace_refs
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  signed_box
  os_units apt-daily.timer
  echo never >"$STATE/internet-policy"
  g checkout -q -b elsewhere "$SHA_A"
  plant "$REPO/scripts/linux/os-jobs.sh" ran-os-jobs
  g add -A && g commit -q -m "X: unsigned, another tree"
  local sha_x; sha_x=$(g rev-parse HEAD)
  g checkout -q main
  g replace "$SHA_S" "$sha_x"
  check "the git of the checkout now reads X for S" bash -c 'git -C "$1" show "$2:scripts/linux/os-jobs.sh" | grep -q planted' _ "$REPO" "$SHA_S"
  check "HEAD still names S" eq "$(g rev-parse HEAD)" "$SHA_S"
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "status ok" eq "$(field status)" '"ok"'
  check "verified: S's own signature" eq "$(sig_field status)" '"verified"'
  check "ran the copy of S" ran_from_copy "$SHA_S"
  check "the copy is S's tree, not X's" cmp -s "$(copy_of "$SHA_S")/scripts/linux/os-jobs.sh" "$HERE/../os-jobs.sh"
  check "X's os-jobs.sh never ran" not planted_ran ran-os-jobs
  check "S's did" os_masked apt-daily.timer
  check "no replace ref in the mirror" eq "$(git -C "$UPD/mirror.git" for-each-ref refs/replace)" ""
  # And were one, or a graft, ever in the mirror itself: root's git reads
  # past both (GIT_NO_REPLACE_OBJECTS, GIT_GRAFT_FILE), the verifier's and
  # apply-update.sh's alike.
  git -C "$UPD/mirror.git" fetch -q "$REPO" "refs/heads/elsewhere:refs/heads/x"
  git -C "$UPD/mirror.git" replace "$SHA_S" "$sha_x"
  printf '%s\n' "$SHA_S" >"$UPD/mirror.git/info/grafts"
  rm -f "$OSROOT/etc/systemd/system/apt-daily.timer"
  : >"$STATE/calls.log"
  SIGNERS=$CASE/keys/allowed_signers run_unit
  check "planted in the mirror: status ok" eq "$(field status)" '"ok"'
  check "planted in the mirror: still S's signature" eq "$(sig_field status)" '"verified"'
  check "planted in the mirror: still S's tree" cmp -s "$(copy_of "$SHA_S")/scripts/linux/os-jobs.sh" "$HERE/../os-jobs.sh"
  check "planted in the mirror: X's os-jobs.sh never ran" not planted_ran ran-os-jobs
  end_case
}

case_verifier_head_moved_after_the_copy_is_refused() {
  new_case verifier_head_moved_after_the_copy_is_refused
  with_scripts
  write_root_shims "$CASE/rootbin"
  UNIT=prepare run_unit
  check "prepare: exit 0" eq "$RC" 0
  check "prepare: the copy is there" test -f "$(copy_of "$SHA_A")/scripts/linux/apply-update.sh"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: pulled between the two steps")
  : >"$STATE/calls.log"
  UNIT=run run_unit
  check "run: exit 1" eq "$RC" 1
  check "run: refused" eq "$(field status)" '"refused"'
  check "run: a refused verify step" step_is verify refused
  check "run: says why" grep -qF "the checkout moved to ${sha_b:0:12} after the update verifier copied ${SHA_A:0:12}" "$RESULT"
  not_installed_said "$sha_b" "$SHA_A"
  check "run: nothing stopped" not_called "systemctl stop"
  check "run: applied_sha unchanged" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# The legacy unit (ExecStart=/bin/bash <checkout>/scripts/linux/apply-update.sh)
# starts the checkout's script, which hands over to the verifier; that run
# moves the unit and the verifier into place, from the verified copy.
legacy_unit() {
  printf '%s\n' '[Unit]' \
    'Description=Domovoi update (back up, sync, migrate, restart, roll back on failure)' \
    'After=docker.service network-online.target' \
    'Wants=network-online.target' \
    '' \
    '[Service]' \
    'Type=oneshot' \
    'EnvironmentFile=-/etc/default/domovoi-update' \
    "ExecStart=/bin/bash $REPO/scripts/linux/apply-update.sh" \
    'TimeoutStartSec=30min'
}

case_verifier_an_old_unit_hands_over_and_is_moved() {
  new_case verifier_an_old_unit_hands_over_and_is_moved
  with_scripts
  write_root_shims "$CASE/rootbin"
  local unit=$OSROOT/etc/systemd/system/domovoi-update.service
  local installed=$OSROOT/usr/local/lib/domovoi-update/verify-update.sh
  mkdir -p "$(dirname "$unit")"
  legacy_unit >"$unit"
  plant "$REPO/scripts/linux/os-jobs.sh" ran-os-jobs
  os_units apt-daily.timer
  echo never >"$STATE/internet-policy"
  VERIFIED=0 run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "handed over to the verifier" grep -qF "started without the update verifier: handing over to $(cd "$HERE/.." && pwd)/update-verifier.sh" "$CASE/output.log"
  check "and went on from the copy" ran_from_copy "$SHA_A"
  check "the checkout's edited os-jobs.sh never ran" not planted_ran ran-os-jobs
  check "the verifier is in place, the commit's" cmp -s "$installed" "$HERE/../update-verifier.sh"
  check "the unit is the new one" eq "$(cat "$unit")" "$(bash "$HERE/../install-update-unit.sh" --print-unit --repo "$REPO")"
  check "which runs the verifier first" grep -qx 'ExecStartPre=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh prepare' "$unit"
  check "systemd reloaded it" called "systemctl daemon-reload"
  check "an ok step says so" step_is update-unit ok
  # From now on the unit's own two steps: nothing left to move.
  : >"$STATE/calls.log"
  run_unit
  check "next run: ok" eq "$(field status)" '"ok"'
  check "next run: no handing over" not grep -qF "handing over" "$CASE/output.log"
  check "next run: no update-unit step" eq "$(grep -c '"update-unit"' "$RESULT")" 0
  check "next run: no reload" not_called "systemctl daemon-reload"
  end_case
}

# A unit changed by hand (review of the root verifier, 2026-10-16): left
# as it was, every run of it would start with the checkout's own script as
# root. It is replaced too, kept beside it first, and a warn step says where.
case_verifier_a_unit_changed_by_hand_is_replaced_and_kept() {
  new_case verifier_a_unit_changed_by_hand_is_replaced_and_kept
  with_scripts
  write_root_shims "$CASE/rootbin"
  local unit=$OSROOT/etc/systemd/system/domovoi-update.service
  mkdir -p "$(dirname "$unit")"
  { legacy_unit; echo 'Environment=EXTRA=1'; } >"$unit"
  local before; before=$(cat "$unit")
  VERIFIED=0 run_update "$CASE/rootbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "ran from the copy" ran_from_copy "$SHA_A"
  check "the unit is the new one" eq "$(cat "$unit")" "$(bash "$HERE/../install-update-unit.sh" --print-unit --repo "$REPO")"
  check "the old one kept beside it" eq "$(cat "$unit".bak-*)" "$before"
  check "under a name systemd ignores" eq "$(ls "$(dirname "$unit")" | grep -c '^domovoi-update\.service\.bak-[0-9]\{8\}T[0-9]\{6\}Z$')" 1
  check "a warn step says where" grep -qF "so it is kept as $unit.bak-" "$RESULT"
  check "systemd reloaded it" called "systemctl daemon-reload"
  # The next run is the verifier's from the start: nothing more to move.
  : >"$STATE/calls.log"
  run_unit
  check "next run: ok" eq "$(field status)" '"ok"'
  check "next run: no update-unit step" eq "$(grep -c '"update-unit"' "$RESULT")" 0
  check "next run: one kept copy still" eq "$(ls "$(dirname "$unit")" | grep -c '^domovoi-update\.service\.bak-')" 1
  end_case
}

# Review of the root verifier, 2026-10-16: root's own docker compose read
# the checkout's compose file (and .env) when it started the search helper.
# Now the compose file is the verified copy's, and compose runs as the
# service user (in the docker group already), the transient unit too.
case_verifier_searxng_starts_from_the_copy_as_the_service_user() {
  new_case verifier_searxng_starts_from_the_copy_as_the_service_user
  with_scripts
  write_root_shims "$CASE/rootbin"
  mkdir -p "$REPO/domovoi"
  cp "$HERE/../../../domovoi/docker-compose.yml" "$REPO/domovoi/docker-compose.yml"
  SHA_A=$(commit_all "A: with the compose file")
  echo "$SHA_A" >"$UPD/applied_sha"
  # The service user's edit, not committed: the helper with the host's /.
  printf '    privileged: true\n    volumes: ["/:/host"]\n' >>"$REPO/domovoi/docker-compose.yml"
  echo always >"$STATE/internet-policy"
  run_unit
  check "status ok" eq "$(field status)" '"ok"'
  check "the search helper started" step_is searxng ok
  check "as the service user, from the copy's compose file" \
    called "runuser -u tester -- docker compose -f $UPD/searxng-compose.yml --project-directory $REPO/domovoi up -d --no-deps searxng"
  check "which is the commit's" cmp -s "$UPD/searxng-compose.yml" "$HERE/../../../domovoi/docker-compose.yml"
  check "and not the edited one" not grep -q privileged "$UPD/searxng-compose.yml"
  check "root's docker never ran compose on the checkout's file" not_called "docker compose -f $REPO/domovoi/docker-compose.yml"
  check "nor compose at all as root" eq "$(grep -c '^docker compose' "$STATE/calls.log")" "$(grep -c '^runuser -u tester -- docker compose' "$STATE/calls.log")"
  check "the file root keeps is root's and readable" eq "$(stat -c %a "$UPD/searxng-compose.yml")" 644
  # Detached under systemd: the transient unit runs as the service user too.
  write_systemd_run "$CASE/rootbin"
  : >"$STATE/calls.log"
  SEARXNG_DETACH=1 run_unit
  check "detached: ok" eq "$(field status)" '"ok"'
  check "detached: a transient unit as the service user" \
    called "systemd-run --no-block --collect --quiet --unit=domovoi-searxng-start --uid=tester"
  check "detached: in the checkout, from the copy's compose file" \
    called "-p WorkingDirectory=$REPO docker compose -f $UPD/searxng-compose.yml --project-directory $REPO/domovoi up -d --no-deps searxng"
  end_case
}

# Bounds on the mirror fetch (review of the root verifier): a pack bigger
# than DOMOVOI_VERIFY_FETCH_MAX_KB a file, or a fetch that outlasts
# DOMOVOI_VERIFY_FETCH_TIMEOUT, refuses the run instead of filling root's
# disk or holding the update for its 30 minutes.
case_verifier_fetch_is_bounded() {
  new_case verifier_fetch_is_bounded
  with_scripts
  write_root_shims "$CASE/rootbin"
  DOMOVOI_VERIFY_FETCH_MAX_KB=1 run_unit
  check "size: exit 1" eq "$RC" 1
  check "size: failed at verify" step_is verify failed
  check "size: says it passed its bounds" grep -qF "failed (or passed its bounds: 900s, 1 KB a file)" "$RESULT"
  check "size: apply-update.sh never ran" not apply_ran
  # An upload-pack that never answers.
  mkdir -p "$CASE/slowbin"
  cat >"$CASE/slowbin/runuser" <<'SH'
#!/usr/bin/env bash
echo "runuser $1 $2 -- ${*:4}" >>"$SHIM_STATE/calls.log"
shift 3
case " $* " in *" upload-pack "*) exec sleep 60 ;; esac
exec "$@"
SH
  chmod +x "$CASE/slowbin/runuser"
  rm -rf "$UPD/mirror.git"
  local t0=$SECONDS
  DOMOVOI_VERIFY_FETCH_TIMEOUT=2 UNIT=1 VERIFIED=0 run_update "$CASE/slowbin:$CASE/rootbin"
  check "time: exit 1" eq "$RC" 1
  check "time: failed at verify" step_is verify failed
  check "time: within its bound, not the sleep's" test "$((SECONDS - t0))" -lt 30
  check "time: apply-update.sh never ran" not apply_ran
  end_case
}

case_verifier_update_and_rollback_through_the_copy() {
  new_case verifier_update_and_rollback_through_the_copy
  with_scripts
  write_root_shims "$CASE/rootbin"
  printf '[project]\nname = "domovoi"\nversion = "1"\ndependencies = ["httpx"]\n' >"$REPO/pyproject.toml"
  local sha_b; sha_b=$(commit_all "B: deps")
  run_unit
  check "update: ok" eq "$(field status)" '"ok"'
  check "update: mode update" eq "$(field mode)" '"update"'
  check "update: ran the copy of B" ran_from_copy "$sha_b"
  check "update: deps synced as the service user" called "runuser -u tester -- $CASE/venv/bin/python -m pip"
  check "update: applied_sha is B" file_is "$UPD/applied_sha" "$sha_b"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_c; sha_c=$(commit_all "C: broken")
  echo "$sha_c" >"$STATE/curl-fail-when-head"
  : >"$STATE/calls.log"
  run_unit
  check "rollback: rolled_back" eq "$(field status)" '"rolled_back"'
  check "rollback: ran the copy of C" ran_from_copy "$sha_c"
  check "rollback: the checkout is back on B" eq "$(g rev-parse HEAD)" "$sha_b"
  check "rollback: as the service user" called "runuser -u tester -- git -C $REPO reset --keep $sha_b"
  check "rollback: bad_sha is C" file_is "$UPD/bad_sha" "$sha_c"
  check "rollback: applied_sha is B" file_is "$UPD/applied_sha" "$sha_b"
  # The next Restart verifies and runs B again.
  rm -f "$STATE/curl-fail-when-head"
  : >"$STATE/calls.log"
  run_unit
  check "after: ok" eq "$(field status)" '"ok"'
  check "after: a plain restart of B" eq "$(field mode)" '"restart"'
  check "after: from the copy of B" ran_from_copy "$sha_b"
  check "after: the bad commit stays marked" eq "$(field bad_sha)" "\"$sha_c\""
  end_case
}

# transfer.fsckObjects: an object that isn't well-formed never gets into
# root's mirror, so nothing of that commit runs.
case_verifier_mirror_checks_every_object() {
  new_case verifier_mirror_checks_every_object
  with_scripts
  write_root_shims "$CASE/rootbin"
  local tree bad
  tree=$(g rev-parse "HEAD^{tree}")
  bad=$(printf 'tree %s\nparent %s\nauthor A <a@example.invalid> 1700000000 +99999\ncommitter A <a@example.invalid> 1700000000 +0000\n\nbroken timezone\n' "$tree" "$SHA_A" \
    | g hash-object -t commit -w --literally --stdin)
  g update-ref refs/heads/main "$bad"
  check "HEAD is the broken commit" eq "$(g rev-parse HEAD)" "$bad"
  run_unit
  check "exit 1" eq "$RC" 1
  check "status failed" eq "$(field status)" '"failed"'
  check "a failed verify step" step_is verify failed
  check "the fetch said why" grep -qF 'git fetch of' "$RESULT"
  check "the object is not in the mirror" not git -C "$UPD/mirror.git" cat-file -e "$bad"
  check "apply-update.sh never ran" not apply_ran
  check "nothing stopped" not_called "systemctl stop"
  end_case
}

case_verifier_refuses_a_state_dir_others_can_write() {
  new_case verifier_refuses_a_state_dir_others_can_write
  with_scripts
  write_root_shims "$CASE/rootbin"
  chmod 0777 "$UPD"
  run_unit
  check "exit 1" eq "$RC" 1
  check "says why" grep -qF "can be changed by a user other than root" "$CASE/output.log"
  check "no mirror made" test ! -e "$UPD/mirror.git"
  check "no result written there" test ! -e "$UPD/last-result.json"
  check "apply-update.sh never ran" not apply_ran
  check "nothing stopped" not_called "systemctl stop"
  RESULT=""
  end_case
}

# ─── stable = signed releases only (verifier_stable_*, R7-SUPPLY-3) ──────
#
# While the checkout follows origin/stable, root's verifier runs a commit
# only when a release manifest signed with the release key names it. The
# core leaves the manifest and its signature as two blob refs in the
# checkout (refs/domovoi/release/manifest, manifest-sig); the verifier
# fetches them into its mirror and checks them itself. RELEASE_KEY stands
# in for Domovoi's key (DOMOVOI_RELEASE_KEY, honoured under the harness
# only).

# stable_box: scripts/linux at A (applied), the release B on top, the
# checkout on a branch stable tracking origin/stable at B, and two keys:
# release (RELEASE_KEY) and stranger.
stable_box() {
  with_scripts
  write_root_shims "$CASE/rootbin"
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  SHA_B=$(commit_all "B: the release")
  g push -q origin main 2>/dev/null
  g push -q origin main:stable 2>/dev/null
  g fetch -q origin
  g checkout -q -B stable
  g branch -q --set-upstream-to origin/stable stable
  mkdir -p "$CASE/keys"
  ssh-keygen -q -t ed25519 -N '' -C release -f "$CASE/keys/release" >/dev/null
  ssh-keygen -q -t ed25519 -N '' -C stranger -f "$CASE/keys/stranger" >/dev/null
  RELEASE_KEY=$(cut -d' ' -f1,2 "$CASE/keys/release.pub")
}

# release_manifest COMMIT KEY [KIND NAMESPACE]: a release manifest naming
# COMMIT (finish_release.py's layout), signed with KEY, left in the
# checkout as the core leaves it.
release_manifest() {
  local d=$CASE/release kind=${3:-domovoi-windows-setup} ns=${4:-domovoi-windows-setup-manifest}
  mkdir -p "$d"
  rm -f "$d/m.json" "$d/m.json.sig"
  printf '{\n  "commit": "%s",\n  "file": "DomovoiSetup.exe",\n  "kind": "%s",\n  "schema": 1,\n  "sha256": "%064d",\n  "size": 1,\n  "tag": "v1.0.1",\n  "version": "1.0.1"\n}\n' \
    "$1" "$kind" 0 >"$d/m.json"
  ssh-keygen -q -Y sign -f "$2" -n "$ns" "$d/m.json" >/dev/null 2>&1
  g update-ref refs/domovoi/release/manifest "$(g hash-object -w --no-filters "$d/m.json")"
  g update-ref refs/domovoi/release/manifest-sig "$(g hash-object -w --no-filters "$d/m.json.sig")"
}

case_verifier_stable_signed_release_runs() {
  new_case verifier_stable_signed_release_runs
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  release_manifest "$SHA_B" "$CASE/keys/release"
  run_unit
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a full update" eq "$(field mode)" '"update"'
  check "ran the copy of B" ran_from_copy "$SHA_B"
  check "says which release" said "the signed release v1.0.1, checked against Domovoi's release key"
  check "the manifest came by upload-pack as the service user" called "runuser -u tester -- git upload-pack"
  check "the channel asked of the service user's git" called "runuser -u tester -- git -C $REPO -c core.fsmonitor=false -c core.hooksPath=/dev/null rev-parse --symbolic-full-name @{u}"
  check "root's git only in its mirror" root_git_never_in_the_checkout
  check "applied_sha is B" file_is "$UPD/applied_sha" "$SHA_B"
  end_case
}

# A Mac kit's update leaves the Mac package's manifest: its own kind and
# namespace pass too.
case_verifier_stable_mac_manifest_runs() {
  new_case verifier_stable_mac_manifest_runs
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  release_manifest "$SHA_B" "$CASE/keys/release" domovoi-mac-setup domovoi-mac-setup-manifest
  run_unit
  check "status ok" eq "$(field status)" '"ok"'
  check "ran the copy of B" ran_from_copy "$SHA_B"
  end_case
}

# stable_refused: what every refusal below has in common.
stable_refused() {
  check "exit 1" eq "$RC" 1
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused release step" step_is release refused
  check "the plain words" eq "$(field error | grep -c "This update isn't signed, so Domovoi won't install it.")" 1
  check "apply-update.sh never ran" not apply_ran
  check "nothing stopped" not_called "systemctl stop"
  check "no copy made" test ! -e "$(copy_of "$SHA_B")"
  check "applied_sha still A" file_is "$UPD/applied_sha" "$SHA_A"
  check "to the refused commit" eq "$(field to_sha)" "\"$SHA_B\""
  not_installed_said "$SHA_B" "$SHA_A"
}

case_verifier_stable_unsigned_release_refused() {
  new_case verifier_stable_unsigned_release_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  run_unit
  stable_refused
  check "says no manifest came" eq "$(field error | grep -c 'came with no signed release manifest')" 1
  end_case
}

case_verifier_stable_bad_signature_refused() {
  new_case verifier_stable_bad_signature_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  release_manifest "$SHA_B" "$CASE/keys/stranger"
  run_unit
  stable_refused
  check "says whose key it isn't" eq "$(field error | grep -c "not signed with Domovoi's release key")" 1
  end_case
}

# The manifest of another release (A's) can't vouch for B.
case_verifier_stable_commit_mismatch_refused() {
  new_case verifier_stable_commit_mismatch_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  release_manifest "$SHA_A" "$CASE/keys/release"
  run_unit
  stable_refused
  check "names the release's commit" eq "$(field error | grep -c "the signed release v1.0.1 is commit ${SHA_A:0:12}, not this one")" 1
  end_case
}

# A manifest edited after signing fails its signature.
case_verifier_stable_edited_manifest_refused() {
  new_case verifier_stable_edited_manifest_refused
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  release_manifest "$SHA_A" "$CASE/keys/release"
  sed -i "s/$SHA_A/$SHA_B/" "$CASE/release/m.json"
  g update-ref refs/domovoi/release/manifest "$(g hash-object -w --no-filters "$CASE/release/m.json")"
  run_unit
  stable_refused
  end_case
}

# The clear path for a box on stable at code no release names: the commit
# it already runs restarts as it is.
case_verifier_stable_applied_commit_restarts() {
  new_case verifier_stable_applied_commit_restarts
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  echo "$SHA_B" >"$UPD/applied_sha"
  run_unit
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a plain restart" eq "$(field mode)" '"restart"'
  check "says why" said "the commit this box last applied, so it runs again as it is"
  end_case
}

# Without ssh-keygen root can't check the signature: it refuses, and says
# that ssh-keygen is missing, not that the release is unsigned (review of
# wf/signed-updates, item 5).
case_verifier_stable_without_ssh_keygen_says_so() {
  new_case verifier_stable_without_ssh_keygen_says_so
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  if [ "$(uname -s)" != Linux ]; then skip_case "builds a PATH of symlinks (Linux only)"; return; fi
  stable_box
  release_manifest "$SHA_B" "$CASE/keys/release"
  # This PATH, minus ssh-keygen: a directory of links to everything else.
  local d=$CASE/no-keygen dir f n
  mkdir -p "$d"
  local IFS=:
  for dir in $PATH; do
    for f in "$dir"/*; do
      n=${f##*/}
      [ -f "$f" ] && [ -x "$f" ] && [ "$n" != ssh-keygen ] && [ ! -e "$d/$n" ] && ln -s "$f" "$d/$n"
    done
  done
  unset IFS
  PATH=$d run_unit
  check "exit 1" eq "$RC" 1
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused release step" step_is release refused
  check "says ssh-keygen is missing" eq "$(field error | grep -c 'ssh-keygen is missing on this server')" 1
  check "and how to fix it" eq "$(field error | grep -c 'Install openssh-client')" 1
  check "does not blame the release" eq "$(field error | grep -c "isn't signed")" 0
  check "apply-update.sh never ran" not apply_ran
  check "applied_sha still A" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# The development channel (main): unsigned, as before.
case_verifier_main_needs_no_release_signature() {
  new_case verifier_main_needs_no_release_signature
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  g checkout -q main
  run_unit
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "ran the copy of B" ran_from_copy "$SHA_B"
  check "says it is the development channel" said "follows origin/main, the development channel: no release signature is required"
  end_case
}

# Fail closed: a checkout whose channel can't be told (no upstream at all)
# is not main, so it needs a signed release.
case_verifier_unknown_channel_needs_a_signed_release() {
  new_case verifier_unknown_channel_needs_a_signed_release
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  g branch -q --unset-upstream
  run_unit
  stable_refused
  check "says it couldn't tell" eq "$(field error | grep -c 'follows no channel it can tell, not origin/main')" 1
  end_case
}

# Never backwards on stable: a signed release older than the commit last
# applied is refused (the only move back is apply-update.sh's own
# rollback, inside one run).
case_verifier_stable_never_moves_back() {
  new_case verifier_stable_never_moves_back
  if ! have_ssh_signing; then skip_case "no ssh-keygen -Y on this box"; return; fi
  stable_box
  echo "$SHA_B" >"$UPD/applied_sha"
  g reset -q --hard "$SHA_A"
  release_manifest "$SHA_A" "$CASE/keys/release"
  run_unit
  check "exit 1" eq "$RC" 1
  check "status refused" eq "$(field status)" '"refused"'
  check "a refused release step" step_is release refused
  check "says it never moves back" eq "$(field error | grep -c 'never moves back')" 1
  check "apply-update.sh never ran" not apply_ran
  check "applied_sha still B" file_is "$UPD/applied_sha" "$SHA_B"
  end_case
}

# Review of wf/signed-updates (Medium): the verifier and the unit are
# installed only after a healthy run. An update that aborts or rolls back
# keeps the verifier the running code goes with.
verifier_kept_box() {
  with_scripts
  write_root_shims "$CASE/rootbin"
  UNIT_FILE_PATH=$OSROOT/etc/systemd/system/domovoi-update.service
  INSTALLED_VERIFIER=$OSROOT/usr/local/lib/domovoi-update/verify-update.sh
  mkdir -p "$(dirname "$UNIT_FILE_PATH")" "$(dirname "$INSTALLED_VERIFIER")"
  bash "$HERE/../install-update-unit.sh" --print-unit --repo "$REPO" >"$UNIT_FILE_PATH"
  printf '#!/usr/bin/env bash\n# the verifier the running code goes with\n' >"$INSTALLED_VERIFIER"
}

case_verifier_kept_when_the_update_aborts() {
  new_case verifier_kept_when_the_update_aborts
  verifier_kept_box
  printf 'print("b")\n' >"$REPO/domovoi/app.py"
  commit_all "B: code" >/dev/null
  printf 'print("local tweak")\n' >"$REPO/domovoi/app.py"
  run_unit
  check "status refused (a dirty tree)" eq "$(field status)" '"refused"'
  check "the old verifier stays" grep -qF "the verifier the running code goes with" "$INSTALLED_VERIFIER"
  check "no update-unit step" eq "$(grep -c '"update-unit"' "$RESULT")" 0
  end_case
}

case_verifier_kept_when_the_update_rolls_back() {
  new_case verifier_kept_when_the_update_rolls_back
  verifier_kept_box
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: broken")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  run_unit
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "the old verifier stays" grep -qF "the verifier the running code goes with" "$INSTALLED_VERIFIER"
  check "no update-unit step" eq "$(grep -c '"update-unit"' "$RESULT")" 0
  # A healthy run afterwards puts the commit's verifier in place.
  rm -f "$STATE/curl-fail-when-head"
  g reset -q --keep "$SHA_A" 2>/dev/null || true
  run_unit
  check "then healthy: ok" eq "$(field status)" '"ok"'
  check "then healthy: the commit's verifier" cmp -s "$INSTALLED_VERIFIER" "$HERE/../update-verifier.sh"
  check "then healthy: an update-unit step" step_is update-unit ok
  end_case
}

# ─── a git killed in the checkout (stale_lock_*, checkout_lock_*) ─────────
#
# A git killed outright leaves .git/index.lock, and every git after it
# refuses (2026-10-20, a Windows install whose Pull failed for good). The
# run removes a stale lock before its own git (the stale-lock block), and
# holds the checkout lock a dashboard pull takes (domovoi/git_version.py).

# fake_proc [PID COMM CWD [ARGS...]]: the proc file system the stale-lock
# block reads (the case's test root's): empty, or with one process. A CWD
# of "-" is one whose working directory can't be read (another user's).
fake_proc() {
  mkdir -p "$OSROOT/proc"
  [ $# -gt 0 ] || return 0
  mkdir -p "$OSROOT/proc/$1"
  printf '%s\n' "$2" >"$OSROOT/proc/$1/comm"
  if [ "$3" != - ]; then ln -s "$3" "$OSROOT/proc/$1/cwd"; fi
  printf '%s\0' "$2" "${@:4}" >"$OSROOT/proc/$1/cmdline"
}
# old_lock FILE [SECONDS]: a lock file last touched SECONDS (600) ago.
old_lock() {
  mkdir -p "$(dirname "$1")"
  : >"$1"
  touch -d "@$(( $(date +%s) - ${2:-600} ))" "$1"
}
said() { grep -qF -- "$1" "$CASE/output.log" || { echo "      not said: [$1]"; return 1; }; }
need_flock() { command -v flock >/dev/null 2>&1 || { skip_case "no flock(1) here"; return 1; }; }

# ─── a folder of the checkout a container took over (owner_*) ────────────
#
# The search helper's entry from before 2026-10-22 mounted domovoi/searxng
# read-write, and its image's entrypoint chowns it to uid 977: the
# dashboard's pull (and this script's rollback reset) could then not
# replace settings.yml. As root, before any git, the script gives it back
# (restore_checkout_owner). The folder is made unwritable (0555) here, and
# python3's shim stands in for root's fchown: each path in taken-over that
# git tracks, or holds a file git tracks, is made writable again. The
# snippet itself runs for real in the provision harness (owner_snippet_*).

# write_owner_shims DIR: on top of write_root_shims, an id that knows the
# service user (uid, gid and groups 1000), and the python3 above.
write_owner_shims() {
  local bin=$1
  cat >"$bin/id" <<'SH'
#!/usr/bin/env bash
case "${1-} ${2-}" in
  "-u ") echo 0 ;;
  "-u tester"|"-g tester"|"-G tester") echo 1000 ;;
  *) exec /usr/bin/id "$@" ;;
esac
SH
  cat >"$bin/python3" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = -I ] && [ "${2-}" = -c ] && [[ ${3-} == "# domovoi:checkout-owner"* ]]; then
  echo "python3 checkout-owner $4 $5 $6 $7" >>"$SHIM_STATE/calls.log"
  tracked=$(tr '\0' '\n')
  if [ -f "$SHIM_STATE/taken-over" ]; then
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      if printf '%s\n' "$tracked" | grep -qxF -- "$p" || printf '%s\n' "$tracked" | grep -qF -- "$p/"; then
        chmod u+w "$4/$p" && printf 'fixed\t%s\n' "$p"
      fi
    done <"$SHIM_STATE/taken-over"
    rm -f "$SHIM_STATE/taken-over"
  fi
  exit 0
fi
echo "python3 shim: unexpected $*" >&2
exit 1
SH
  chmod +x "$bin/id" "$bin/python3"
}

# owner_folder: the search helper's folder in the case's checkout, committed.
owner_folder() {
  mkdir -p "$REPO/domovoi/searxng"
  printf 'use_default_settings: true\n' >"$REPO/domovoi/searxng/settings.yml"
  commit_all "the search helper's settings"
}

case_owner_a_taken_folder_is_given_back_before_any_git() {
  new_case owner_a_taken_folder_is_given_back_before_any_git
  local sha; sha=$(owner_folder)
  mkdir -p "$UPD" && echo "$sha" >"$UPD/applied_sha"
  chmod 0555 "$REPO/domovoi/searxng"
  echo domovoi/searxng >"$STATE/taken-over"
  write_root_shims "$CASE/rootbin"
  write_owner_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "given back, as the service user's" called "python3 checkout-owner $(cd "$REPO" && pwd -P) 1000 1000 1000"
  check "from git's list of tracked files, read as the service user" called "runuser -u tester -- git -C $(cd "$REPO" && pwd -P) ls-files -z"
  check "before any other git" before "python3 checkout-owner" "rev-parse --verify HEAD"
  check "the folder is writable again" test -w "$REPO/domovoi/searxng"
  check "said so" said "gave 1 path(s) in $(cd "$REPO" && pwd -P) back to tester, which a container had taken over"
  check "no step of its own" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "the dashboard pull can replace settings.yml now" \
    bash -c 'printf "x\n" >"$1/domovoi/searxng/settings.yml.new" && rm "$1/domovoi/searxng/settings.yml.new"' _ "$REPO"
  end_case
}

case_owner_the_rollback_rewrites_a_folder_that_was_taken() {
  new_case owner_the_rollback_rewrites_a_folder_that_was_taken
  local sha_a2 sha_b
  sha_a2=$(owner_folder)
  mkdir -p "$UPD" && echo "$sha_a2" >"$UPD/applied_sha"
  printf 'use_default_settings: true\nsearch: {formats: [json]}\n' >"$REPO/domovoi/searxng/settings.yml"
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  sha_b=$(commit_all "B: new settings, broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  chmod 0555 "$REPO/domovoi/searxng"
  echo domovoi/searxng >"$STATE/taken-over"
  write_root_shims "$CASE/rootbin"
  write_owner_shims "$CASE/rootbin"
  run_update "$CASE/rootbin"
  check "rolled back" eq "$(field status)" '"rolled_back"'
  check "to the previous commit" eq "$(g rev-parse HEAD)" "$sha_a2"
  check "settings.yml is the previous commit's" eq "$(cat "$REPO/domovoi/searxng/settings.yml")" "use_default_settings: true"
  check "looked again before the rollback's reset" eq "$(grep -c '^python3 checkout-owner ' "$STATE/calls.log")" 2
  local last_look reset
  last_look=$(grep -n '^python3 checkout-owner ' "$STATE/calls.log" | tail -n 1 | cut -d: -f1)
  reset=$(grep -nF -- "reset --keep $sha_a2" "$STATE/calls.log" | head -n 1 | cut -d: -f1)
  check "the second time before the reset" test -n "$reset" -a "${last_look:-0}" -lt "${reset:-0}"
  end_case
}

case_owner_not_root_looks_at_nothing() {
  new_case owner_not_root_looks_at_nothing
  local sha; sha=$(owner_folder)
  mkdir -p "$UPD" && echo "$sha" >"$UPD/applied_sha"
  run_update
  check "exit 0" eq "$RC" 0
  check "only root can give a file back: not tried" not_called "checkout-owner"
  check "no ls-files for it" not_called "ls-files -z"
  end_case
}

case_stale_lock_cleared_before_the_update() {
  new_case stale_lock_cleared_before_the_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc
  old_lock "$REPO/.git/index.lock"
  old_lock "$REPO/.git/refs/heads/main.lock"
  run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the index lock is gone" test ! -e "$REPO/.git/index.lock"
  check "and the ref lock" test ! -e "$REPO/.git/refs/heads/main.lock"
  check "says so" said "removed a stale git lock index.lock in $REPO"
  check "the ref lock by name" said "removed a stale git lock refs/heads/main.lock in $REPO"
  check "no step of its own" eq "$(step_names)" "signature stop-services start-services health searxng"
  check "the next git can take the index" g update-index -q --refresh
  end_case
}

case_stale_lock_removed_as_the_service_user() {
  new_case stale_lock_removed_as_the_service_user
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  write_root_shims "$CASE/rootbin"
  fake_proc
  old_lock "$REPO/.git/index.lock"
  run_update "$CASE/rootbin"
  check "exit 0" eq "$RC" 0
  check "the lock is gone" test ! -e "$REPO/.git/index.lock"
  check "removed through runuser, as the checkout's owner" called "runuser -u tester -- rm -f -- $REPO/.git/index.lock"
  end_case
}

case_stale_lock_a_running_git_keeps_its_lock() {
  new_case stale_lock_a_running_git_keeps_its_lock
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc 4242 git "$REPO/domovoi" commit -a
  old_lock "$REPO/.git/index.lock" 3600
  run_update
  check "exit 0" eq "$RC" 0
  check "the live lock stays" test -e "$REPO/.git/index.lock"
  check "says why" said "left alone: a git process works there"
  check "nothing removed" not_said "removed a stale git lock"
  end_case
}

case_stale_lock_a_git_naming_the_checkout_keeps_its_lock() {
  new_case stale_lock_a_git_naming_the_checkout_keeps_its_lock
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc 4243 git / -C "$REPO" status
  old_lock "$REPO/.git/index.lock" 3600
  run_update
  check "exit 0" eq "$RC" 0
  check "the lock stays" test -e "$REPO/.git/index.lock"
  end_case
}

case_stale_lock_a_git_elsewhere_does_not_count() {
  new_case stale_lock_a_git_elsewhere_does_not_count
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  mkdir -p "$CASE/elsewhere"
  fake_proc 4244 git "$CASE/elsewhere" -C "$CASE/elsewhere" status
  fake_proc 4245 python3 "$REPO" -m domovoi.main
  old_lock "$REPO/.git/index.lock"
  run_update
  check "exit 0" eq "$RC" 0
  check "the stale lock is gone" test ! -e "$REPO/.git/index.lock"
  end_case
}

case_stale_lock_a_git_it_cant_see_into_counts() {
  new_case stale_lock_a_git_it_cant_see_into_counts
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc 4246 git - status
  old_lock "$REPO/.git/index.lock" 3600
  run_update
  check "exit 0" eq "$RC" 0
  check "the lock stays" test -e "$REPO/.git/index.lock"
  end_case
}

case_stale_lock_a_fresh_lock_stays() {
  new_case stale_lock_a_fresh_lock_stays
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc
  old_lock "$REPO/.git/index.lock" 5
  run_update
  check "exit 0" eq "$RC" 0
  check "the lock stays" test -e "$REPO/.git/index.lock"
  check "says why" said "left alone: only"
  end_case
}

case_stale_lock_without_proc_nothing_is_removed() {
  new_case stale_lock_without_proc_nothing_is_removed
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  old_lock "$REPO/.git/index.lock" 3600
  run_update
  check "exit 0" eq "$RC" 0
  check "the lock stays: no way to see a git" test -e "$REPO/.git/index.lock"
  end_case
}

# A git killed during the run (here: by the stop of the services, as the
# core's own would be) left its lock: the rollback's reset still runs.
case_stale_lock_cleared_before_the_rollback() {
  new_case stale_lock_cleared_before_the_rollback
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  fake_proc
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b; sha_b=$(commit_all "B: broken code")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  mkdir -p "$CASE/lockbin"
  cat >"$CASE/lockbin/systemctl" <<'SH'
#!/usr/bin/env bash
if [ "${1-}" = stop ]; then
  : >"$SHIM_REPO/.git/index.lock"
  touch -d "@$(( $(date +%s) - 600 ))" "$SHIM_REPO/.git/index.lock"
fi
exec "$SHIM_STATE/../bin/systemctl" "$@"
SH
  chmod +x "$CASE/lockbin/systemctl"
  run_update "$CASE/lockbin"
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  check "the rollback's checkout step ok" step_is rollback-checkout ok
  check "the lock was cleared first" said "removed a stale git lock index.lock in $REPO"
  end_case
}

case_checkout_lock_held_for_the_whole_run() {
  new_case checkout_lock_held_for_the_whole_run
  need_flock || return 0
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  mkdir -p "$CASE/probebin"
  cat >"$CASE/probebin/systemctl" <<'SH'
#!/usr/bin/env bash
case ${1-} in stop|start)
  if flock -n "$SHIM_STATE/../update/checkout.lock" true; then echo "$1 free"; else echo "$1 held"; fi >>"$SHIM_STATE/lock-probe" ;;
esac
exec "$SHIM_STATE/../bin/systemctl" "$@"
SH
  chmod +x "$CASE/probebin/systemctl"
  run_update "$CASE/probebin"
  check "exit 0" eq "$RC" 0
  check "the lock file is there" test -f "$UPD/checkout.lock"
  check "readable by the core (0644)" eq "$(stat -c %a "$UPD/checkout.lock")" 644
  check "held at the stop" has_probe "stop held"
  check "held at the start" has_probe "start held"
  check "never free during the run" not grep -q free "$STATE/lock-probe"
  check "free once the run is over" flock -n "$UPD/checkout.lock" true
  end_case
}
has_probe() { grep -qxF -- "$1" "$STATE/lock-probe" 2>/dev/null || { echo "      no [$1] in the probe"; return 1; }; }

case_checkout_lock_waits_for_a_pull() {
  new_case checkout_lock_waits_for_a_pull
  need_flock || return 0
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$UPD/checkout.lock"
  # A dashboard pull holding the checkout lock for two seconds.
  flock "$UPD/checkout.lock" sleep 2 &
  local holder=$!
  sleep 0.5
  local t0=$SECONDS
  run_update
  wait "$holder" 2>/dev/null
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "says it waits" said "waiting for a pull or channel switch from the dashboard to finish with the checkout"
  check "and did wait" test $((SECONDS - t0)) -ge 1
  check "never went on without it" not_said "going on without it"
  end_case
}

case_checkout_lock_wait_is_bounded() {
  new_case checkout_lock_wait_is_bounded
  need_flock || return 0
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  : >"$UPD/checkout.lock"
  flock "$UPD/checkout.lock" sleep 30 &
  local holder=$!
  sleep 0.5
  DOMOVOI_UPDATE_CHECKOUT_LOCK_WAIT=1 run_update
  kill "$holder" 2>/dev/null; wait "$holder" 2>/dev/null
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "says it went on" said "the checkout lock was still held after 1 s; going on without it"
  end_case
}

CASES=(
  case_noop_restart
  case_owner_a_taken_folder_is_given_back_before_any_git
  case_owner_the_rollback_rewrites_a_folder_that_was_taken
  case_owner_not_root_looks_at_nothing
  case_stale_lock_cleared_before_the_update
  case_stale_lock_removed_as_the_service_user
  case_stale_lock_a_running_git_keeps_its_lock
  case_stale_lock_a_git_naming_the_checkout_keeps_its_lock
  case_stale_lock_a_git_elsewhere_does_not_count
  case_stale_lock_a_git_it_cant_see_into_counts
  case_stale_lock_a_fresh_lock_stays
  case_stale_lock_without_proc_nothing_is_removed
  case_stale_lock_cleared_before_the_rollback
  case_checkout_lock_held_for_the_whole_run
  case_checkout_lock_waits_for_a_pull
  case_checkout_lock_wait_is_bounded
  case_core_restart_drop_in_for_a_unit_that_would_stay_down
  case_core_restart_drop_in_on_a_full_update
  case_core_restart_a_households_own_policy_is_kept
  case_core_restart_keeps_a_households_restart_sec
  case_core_restart_left_alone_when_the_unit_restarts
  case_core_restart_overridden_drop_in_is_a_warn
  case_short_address_drop_in_for_an_old_web_unit
  case_short_address_drop_in_on_a_full_update
  case_short_address_left_alone_when_the_unit_has_it
  case_short_address_left_alone_without_a_web_unit
  case_short_address_overridden_drop_in_is_a_warn
  case_starts_do_not_wait_for_the_cores_ready
  case_journal_made_persistent_once
  case_docker_media_order_written_once
  case_docker_media_order_nothing_without_the_block
  case_journal_a_changed_drop_in_is_replaced
  case_journal_restart_failure_is_a_warn
  case_journal_opt_out
  case_cache_trim_installed_once
  case_memory_limits_installed_once
  case_memory_limits_removed_when_an_update_fails
  case_memory_limits_ollama_and_opt_out
  case_memory_limits_removed_when_a_plain_restart_fails
  case_memory_limits_not_added_by_a_refused_update
  case_memory_limits_of_a_dead_run_go_when_a_later_one_fails
  case_fh_firewall_installed_once
  case_fh_firewall_start_failure_is_a_warn
  case_fh_firewall_refuses_a_folder_others_can_write
  case_fh_firewall_opt_out
  case_cache_trim_enable_failure_is_a_warn
  case_cache_trim_refuses_a_folder_others_can_write
  case_cache_trim_opt_out
  case_ollama_parallel_installed_once
  case_ollama_parallel_not_without_domovois_ollama
  case_ollama_parallel_refuses_a_folder_others_can_write
  case_ollama_parallel_opt_out
  case_ollama_parallel_failed_path_unit_is_reset
  case_ollama_parallel_opt_out_turns_the_path_unit_off
  case_noop_without_any_history
  case_noop_restart_migrates_a_database_behind_the_checkout
  case_noop_restart_brings_postgres_back
  case_noop_restart_a_baseline_row_is_not_a_migration
  case_deps_changed_as_root
  case_retired_packages_uninstalled
  case_retired_packages_include_edge_tts
  case_retired_packages_include_torch
  case_retired_packages_new_names_without_a_resync
  case_retired_packages_failure_not_recorded
  case_retired_packages_absent_leave_no_step
  case_retired_packages_failure_is_a_warning
  case_retired_packages_kept_through_a_rollback
  case_retired_packages_untouched_when_the_sync_fails
  case_mpd_changed
  case_mpd_record_written
  case_mpd_record_unreadable_id
  case_mpd_record_as_root
  case_mpd_record_containerd_store
  case_mpd_record_refused_when_the_build_and_root_disagree
  case_mpd_record_stale_one_removed_by_a_failed_build
  case_mpd_record_refused_through_a_link
  case_mpd_record_follows_the_rollback
  case_mpd_record_untouched_without_a_build
  case_mpd_conf_only
  case_migration_health_failure_rolls_back
  case_flyway_failure_without_growth
  case_db_restart_failure_says_why
  case_plugin_migration_health_failure_restores
  case_plugin_migration_kept_when_healthy
  case_test_twin_restored_on_its_own
  case_no_test_twin
  case_test_twin_backup_failure_aborts
  case_plugin_switched_off_by_load_error_rolls_back
  case_enabled_plugin_at_load_error_rolls_back
  case_plugin_broken_before_does_not_block
  case_rollback_cannot_bring_a_plugin_back
  case_dirty_tree_refused
  case_untracked_files_do_not_block
  case_backup_failure_aborts
  case_prev_from_core_pull_record
  case_prev_from_orig_head
  case_garbage_prev_record_ignored
  case_backups_pruned
  case_noop_health_failure_reports
  case_rollback_that_cannot_get_healthy
  case_sync_failure_output_stays_valid_utf8
  case_clock_stepped_back_keeps_the_result_valid
  case_uutils_date_leaves_the_durations_alone
  case_uutils_date_without_bash_clock_falls_back_to_seconds
  case_timing_helpers
  case_venv_from_the_core_unit
  case_venv_ignores_a_non_venv_interpreter
  case_venv_not_writable_aborts
  case_own_python_new_pin_moves_the_venv
  case_own_python_rollback_moves_it_back
  case_own_python_move_failure_rolls_back
  case_own_python_waits_under_never
  case_system_python_venv_is_left_alone
  case_own_python_old_builds_go_after_a_good_update
  case_own_python_builds_in_use_or_rolled_back_stay
  case_own_python_cleanup_without_a_move
  case_stop_detail_says_how_each_unit_stopped
  case_a_unit_already_down_is_said_to_be
  case_a_hung_stop_is_killed_and_the_restart_goes_on
  case_a_hung_stop_during_an_update_still_updates
  case_a_unit_that_survives_sigkill_fails_the_stop
  case_searxng_started_after_a_healthy_restart
  case_searxng_failure_never_fails_an_update
  case_searxng_stopped_for_never
  case_searxng_not_running_for_never_is_left_alone
  case_searxng_left_alone_when_unanswered
  case_searxng_opt_out_and_an_older_checkout
  case_searxng_hung_start_is_bounded_and_the_update_stays_ok
  case_searxng_start_detached_under_systemd
  case_os_jobs_follow_the_answer_on_restarts
  case_os_jobs_on_wsl_keep_snapd_off
  case_os_jobs_opt_out_and_failure_never_fail_an_update
  case_os_jobs_an_admins_mask_stays_through_never_and_always
  case_os_jobs_unanswered_bare_metal_changes_nothing
  case_os_jobs_a_kill_between_record_and_mask_heals
  case_never_refuses_a_dependency_update
  case_version_bump_alone_is_not_a_dependency_change
  case_pyproject_beyond_the_version_is_a_dependency_change
  case_pyproject_added_is_a_dependency_change
  case_never_refuses_a_music_image_change
  case_never_mpd_conf_only_keeps_the_image
  case_never_refuses_a_container_image_change
  case_rollback_keeps_only_the_newest_failed_database
  case_result_file_is_for_the_service_users_group
  case_compose_comment_change_is_not_an_image_change
  case_image_change_online_updates
  case_unanswered_dependency_update_reads_the_answer_once
  case_deps_from_the_hash_pinned_lock
  case_locked_build_tools_take_what_they_need
  case_locked_resync_without_build_tools_rolls_back
  case_lock_hash_mismatch_rolls_back
  case_lock_for_another_python_falls_back_loudly
  case_lock_missing_when_opted_in_is_a_warn
  case_extras_beyond_the_lock_are_resolved_and_said_to_be
  case_deps_from_the_lock_and_the_no_deps_lock
  case_resolved_installs_the_no_deps_requirements
  case_resolved_without_speech_extras_skips_the_no_deps_requirements
  case_empty_deps_lock_opts_out
  case_lock_is_opt_in_and_off_by_default
  case_use_lock_other_than_1_stays_off
  case_env_secrets_added_before_compose_on_an_update
  case_env_secrets_added_on_a_plain_restart
  case_env_secrets_with_a_running_letta_is_a_warn
  case_env_secrets_repair_failure_aborts_before_anything
  case_env_secrets_failure_on_a_plain_restart_restarts_nothing
  case_unsigned_head_warns_when_signing_is_not_enforced
  case_signed_head_without_a_signers_file_is_unverified
  case_signed_head_verifies_as_root_before_anything_runs
  case_unsigned_head_refused_when_enforced
  case_plain_restart_is_refused_too_when_head_does_not_verify
  case_head_signed_by_a_stranger_is_refused
  case_a_signers_file_others_can_write_is_refused
  case_upstream_pin_mismatch_is_refused
  case_upstream_branch_pin_mismatch_is_refused
  case_upstream_pin_that_matches_goes_on
  case_refusal_with_only_the_pull_record_gives_no_command
  case_refusal_with_only_orig_head_gives_no_command
  case_refusal_with_no_record_never_says_nothing_changed
  case_refusal_command_survives_the_cut_with_a_long_checkout_path_and_a_long_reason_xxxxxxxxxx
  case_refusal_quotes_and_caps_a_crafted_origin
  case_refusal_shows_only_printable_ascii_of_the_origin
  case_upstream_pin_of_both_channels_takes_either
  case_upstream_pin_refuses_a_head_on_no_pinned_branch
  case_a_rewound_upstream_still_restarts
  case_a_replace_ref_never_passes_an_enforced_signature
  case_added_packages_installed_on_a_restart
  case_added_packages_only_what_is_missing
  case_added_packages_on_an_update_and_never_under_never
  case_added_packages_failure_is_a_warning_and_opt_out_is_honoured
  case_ollama_access_granted_once
  case_ollama_access_failure_is_a_warning_and_no_group_is_nothing
  case_gpu_runtime_installed_while_the_services_are_stopped
  case_gpu_runtime_under_never_downloads_nothing
  case_gpu_runtime_docker_restart_on_a_plain_restart_restarts_the_database
  case_gpu_runtime_failure_is_a_warning
  case_gpu_runtime_docker_that_will_not_start_leaves_the_restart_ok
  case_gpu_runtime_nothing_without_an_nvidia_gpu_or_when_opted_out
  case_gpu_runtime_a_failure_is_not_retried_at_every_restart
  case_gpu_runtime_retry_flag_forces_a_try_and_success_clears_the_record
  case_wake_trainer_without_an_image_does_nothing
  case_wake_trainer_out_of_date_is_rebuilt_as_the_service_user
  case_wake_trainer_rebuild_detached_under_systemd
  case_wake_trainer_not_rebuilt_under_never
  case_wake_trainer_image_names_and_registry_images
  case_dotenv_is_read_the_way_the_core_reads_it
  case_verifier_runs_the_commit_not_the_edited_tree
  case_verifier_journal_drop_in_never_follows_a_link
  case_verifier_skip_worktree_edit_has_no_effect
  case_verifier_refuses_a_link_in_the_commit
  case_verifier_refuses_an_unsigned_head_when_enforced
  case_verifier_unsigned_head_at_the_applied_commit_changed_nothing
  case_verifier_refusal_without_applied_sha_gives_no_command
  case_verifier_signed_head_runs_the_signed_copy
  case_verifier_ignores_the_checkouts_replace_refs
  case_verifier_head_moved_after_the_copy_is_refused
  case_verifier_an_old_unit_hands_over_and_is_moved
  case_verifier_a_unit_changed_by_hand_is_replaced_and_kept
  case_verifier_searxng_starts_from_the_copy_as_the_service_user
  case_verifier_fetch_is_bounded
  case_verifier_update_and_rollback_through_the_copy
  case_verifier_mirror_checks_every_object
  case_verifier_refuses_a_state_dir_others_can_write
  case_verifier_stable_signed_release_runs
  case_verifier_stable_mac_manifest_runs
  case_verifier_stable_unsigned_release_refused
  case_verifier_stable_bad_signature_refused
  case_verifier_stable_commit_mismatch_refused
  case_verifier_stable_edited_manifest_refused
  case_verifier_stable_applied_commit_restarts
  case_verifier_stable_without_ssh_keygen_says_so
  case_verifier_main_needs_no_release_signature
  case_verifier_unknown_channel_needs_a_signed_release
  case_verifier_stable_never_moves_back
  case_verifier_kept_when_the_update_aborts
  case_verifier_kept_when_the_update_rolls_back
  case_offline_kit_deps_from_the_kit_under_never
  case_offline_kit_request_for_another_commit_is_not_used
  case_offline_kit_link_refuses_the_run
  case_offline_kit_rollback_puts_the_venv_copy_back
  case_offline_kit_rooms_go_in_after_a_good_update
  case_offline_kit_loads_only_the_pinned_images
  case_offline_kit_image_with_another_name_refuses_the_run
  case_offline_kit_needs_root_s_own_release_check
  case_offline_kit_image_hiding_its_names_refuses_the_run
  case_offline_kit_unlisted_tags_refuse_the_load
  case_ollama_update_leaves_ollama_alone_and_sets_up_the_button case_ollama_grant_refused_by_visudo_is_not_installed
  case_ollama_button_not_without_domovois_ollama case_ollama_press_upgrades case_ollama_press_checksum_mismatch_then_again
  case_ollama_press_new_one_is_put_back_and_its_download_kept case_ollama_press_waits_for_quiet_then_goes_ahead
  case_ollama_press_waits_for_an_update_that_runs case_ollama_press_never_downloads_under_never
  case_ollama_press_leaves_a_newer_one case_ollama_cut_short_is_undone_by_an_update case_ollama_release_restored_at_boot
  case_ollama_from_an_offline_kit_is_kept_for_the_button
  case_log_cap_an_uncapped_database_is_stopped_with_time_before_it_is_made_again
  case_log_cap_a_database_capped_by_docker_still_gets_time_to_stop
  case_log_cap_a_capped_database_is_left_to_compose
  case_log_cap_a_running_chat_helper_is_made_again_once
  case_log_cap_a_chat_helper_without_its_volume_is_not_touched
  case_log_cap_a_chat_helper_on_another_image_is_not_touched
  case_log_cap_a_failed_remake_starts_the_old_chat_helper
  case_log_cap_docker_default_written_once_without_a_restart
)

# An update from an offline kit (1.5.0, P5): the core uploaded the kit into
# its folder (DOMOVOI_OFFLINE_KIT_DIR here) and left a request naming HEAD.
# Under never, a dependency change then installs from the lock with no
# index, from root's copy of the kit's wheels; the venv is copied first and
# the copy goes after a good update, and so does root's copy of the kit.
offline_kit_folder() {  # SHA: a kit folder with one wheel, a signed release manifest and a request for SHA
  local kit=$CASE/kit
  mkdir -p "$kit/files/python/cp314-$(uname -m)"
  printf 'wheel' >"$kit/files/python/cp314-$(uname -m)/numpy-2.4.7-cp314-cp314-manylinux_2_28_x86_64.whl"
  offline_kit_manifest "$kit" "$1"
  printf 'commit=%s\n' "$1" >"$kit/request"
  printf '%s' "$kit"
}

# offline_kit_manifest KIT SHA [KEY]: the release's manifest naming SHA,
# signed (namespace domovoi-windows-setup-manifest) with this case's
# throwaway release key, which run_update hands the script as
# DOMOVOI_TEST_RELEASE_KEY (KEY: sign with another key instead).
offline_kit_manifest() {
  local kit=$1 sha=$2 key=${3:-$CASE/release-key}
  [ -f "$CASE/release-key" ] || ssh-keygen -q -t ed25519 -N '' -C release -f "$CASE/release-key" >/dev/null
  [ -f "$key" ] || ssh-keygen -q -t ed25519 -N '' -C other -f "$key" >/dev/null
  mkdir -p "$kit/files/release"
  printf '{\n  "commit": "%s",\n  "file": "DomovoiSetup.exe",\n  "kind": "domovoi-windows-setup",\n  "schema": 1\n}\n' \
    "$sha" >"$kit/files/release/DomovoiSetup.manifest.json"
  rm -f "$kit/files/release/DomovoiSetup.manifest.json.sig"
  ssh-keygen -q -Y sign -f "$key" -n domovoi-windows-setup-manifest "$kit/files/release/DomovoiSetup.manifest.json" >/dev/null 2>&1
}

case_offline_kit_deps_from_the_kit_under_never() {
  new_case offline_kit_deps_from_the_kit_under_never
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit")
  kit=$(offline_kit_folder "$sha_b")
  OFFLINE_KIT_DIR=$kit run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "a dependency change" eq "$(field deps_changed)" true
  check "the offline-kit step" grep -q '"name": "offline-kit", "status": "ok"' "$RESULT"
  check "the pins with no index, from root's copy of the kit's wheels" \
    called "$PIP_RUN --no-index --find-links $UPD/offline-kit/python/cp314-$(uname -m) --require-hashes --no-build-isolation -r $REPO/requirements-linux-py314.lock"
  check "the build tools from the kit too" called "$PIP_RUN --no-index --find-links $UPD/offline-kit/python/cp314-$(uname -m) --require-hashes -r $UPD/build-tools."
  check "never the resolver" not_called "install -e .["
  check "the venv copy step" grep -q '"name": "venv-copy", "status": "ok"' "$RESULT"
  check "the venv copy goes after a good update" test ! -e "$CASE/venv.before-offline-kit"
  check "root's copy of the kit goes" test ! -e "$UPD/offline-kit"
  check "the step says so" grep -qF "installed from requirements-linux-py314.lock and the offline kit's packages" "$RESULT"
  check "the core's upload is left to the core" test -f "$kit/files/python/cp314-$(uname -m)/numpy-2.4.7-cp314-cp314-manylinux_2_28_x86_64.whl"
  check "applied_sha moves to B" file_is "$UPD/applied_sha" "$sha_b"
  check "a kit without rooms/ skips the rooms step" step_is rooms ok
  check "with a plain note" grep -qF "the offline kit brought no rooms' files (rooms/)" "$RESULT"
  check "and no kit_rooms" not_called "domovoi.kit_rooms"
  end_case
}

# offline_image_tar FILE NAME...: a `docker save` archive whose
# manifest.json names NAME... (all the image-name check reads).
offline_image_tar() {
  local d; d=$(mktemp -d)
  python3 -I -c 'import json, sys; json.dump([{"Config": "c.json", "RepoTags": sys.argv[2:], "Layers": []}], open(sys.argv[1], "w"))' \
    "$d/manifest.json" "${@:2}"
  tar -C "$d" -cf "$1" manifest.json
  rm -rf -- "$d"
}

# An update from a kit loads only the image archives the compose file pins
# (review round 7, R7-SUPPLY-2): one it doesn't name stays unloaded and is
# named in the journal, the pinned one loads and is held to its digest.
case_offline_kit_loads_only_the_pinned_images() {
  new_case offline_kit_loads_only_the_pinned_images
  compose_base >/dev/null
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit with images")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/images"
  offline_image_tar "$kit/files/images/postgres_16.tar" postgres:16
  offline_image_tar "$kit/files/images/evil_latest.tar" domovoi-mpd:latest
  echo "sha256:$(printf 'a%.0s' {1..64})" >"$STATE/image-postgres@sha256_$(printf 'a%.0s' {1..64})"
  OFFLINE_KIT_DIR=$kit run_update
  check "exit 0" eq "$RC" 0
  check "the offline-kit step" grep -q '"name": "offline-kit", "status": "ok"' "$RESULT"
  check "the pinned image loads" called "docker load -q -i $UPD/offline-kit/images/postgres_16.tar"
  check "and is held to its digest" called "docker image inspect postgres@sha256:$(printf 'a%.0s' {1..64})"
  check "the unpinned one never" not_called "evil_latest.tar"
  check "said why" grep -qF "skipped evil_latest.tar: not an image this release pins" "$CASE/output.log"
  end_case
}

# A pinned archive that would also load another of the house's names
# refuses the run before anything is loaded.
case_offline_kit_image_with_another_name_refuses_the_run() {
  new_case offline_kit_image_with_another_name_refuses_the_run
  compose_base >/dev/null
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a changed kit")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/images"
  offline_image_tar "$kit/files/images/postgres_16.tar" postgres:16 domovoi-mpd:latest
  OFFLINE_KIT_DIR=$kit run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "names the other name" eq "$(field error | grep -c "is not just postgres:16 (it names: domovoi-mpd:latest")" 1
  check "nothing loaded" not_called "docker load"
  check "nothing stopped" not_called "systemctl stop"
  end_case
}

# An archive that hides a second manifest behind x/../ (or names images in
# an old-format repositories file) is refused before docker load (review
# round 7, M1).
case_offline_kit_image_hiding_its_names_refuses_the_run() {
  new_case offline_kit_image_hiding_its_names_refuses_the_run
  compose_base >/dev/null
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit with a hidden name")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/images"
  python3 -I -c 'import io, json, sys, tarfile
def add(t, name, doc):
    data = json.dumps(doc).encode()
    info = tarfile.TarInfo(name)
    info.size = len(data)
    t.addfile(info, io.BytesIO(data))
with tarfile.open(sys.argv[1], "w") as t:
    add(t, "manifest.json", [{"Config": "c.json", "RepoTags": ["postgres:16"], "Layers": []}])
    add(t, "x/../manifest.json", [{"Config": "c.json", "RepoTags": ["domovoi-tor:latest"], "Layers": []}])' \
    "$kit/files/images/postgres_16.tar"
  OFFLINE_KIT_DIR=$kit run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "says it is not just the pinned image" eq "$(field error | grep -c "is not just postgres:16")" 1
  check "nothing loaded" not_called "docker load"
  check "nothing stopped" not_called "systemctl stop"
  end_case
}

# Docker can't list its images before a load: nothing is loaded (an empty
# "before" would have the undo remove every tag the house has).
case_offline_kit_unlisted_tags_refuse_the_load() {
  new_case offline_kit_unlisted_tags_refuse_the_load
  compose_base >/dev/null
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit, Docker can't list")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/images"
  offline_image_tar "$kit/files/images/postgres_16.tar" postgres:16
  : >"$STATE/image-ls-fail"
  printf 'domovoi-wake-trainer:latest sha256:trainer\n' >"$STATE/image-tags"
  OFFLINE_KIT_DIR=$kit run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "says why" eq "$(field error | grep -c "Docker can't list its images, so postgres_16.tar wasn't loaded")" 1
  check "nothing loaded" not_called "docker load"
  check "no tag removed" not_called "docker rmi"
  end_case
}

# Root uses nothing from the kit's folder until the release's signed
# manifest there verifies with the release key and names HEAD (review round
# 7, R7-OPS-6): the folder and its request are the service account's word.
# Signed by another key, naming another commit, or missing: the run stops
# before anything is touched.
case_offline_kit_needs_root_s_own_release_check() {
  local how
  for how in other-key other-commit no-manifest; do
    new_case "offline_kit_needs_root_s_own_release_check_$how"
    mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
    echo never >"$STATE/internet-policy"
    write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
    local sha_b kit; sha_b=$(commit_all "B: a new lock, from an unsigned kit")
    kit=$(offline_kit_folder "$sha_b")
    case $how in
      other-key) offline_kit_manifest "$kit" "$sha_b" "$CASE/stranger-key" ;;
      other-commit) offline_kit_manifest "$kit" "$SHA_A" ;;
      no-manifest) rm -rf -- "$kit/files/release" ;;
    esac
    OFFLINE_KIT_DIR=$kit run_update
    check "$how: status aborted" eq "$(field status)" '"aborted"'
    check "$how: says why" eq "$(field error | grep -c "no release manifest signed with Domovoi's release key")" 1
    check "$how: nothing stopped" not_called "systemctl stop"
    check "$how: no pip" not_called "pip "
    check "$how: nothing loaded" not_called "docker load"
    check "$how: applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
    end_case
  done
}

# A kit made with Rooms ticked (P6): after the good update, the new
# release's kit_rooms takes root's copy of the kit (its rooms/, kit.json,
# the release's signed manifests and the wake models) as the service user.
case_offline_kit_rooms_go_in_after_a_good_update() {
  new_case offline_kit_rooms_go_in_after_a_good_update
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit with Rooms")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/rooms/linux-wheels" "$kit/files/release" "$kit/files/wake"
  printf 'w' >"$kit/files/rooms/linux-wheels/tqdm-4.67.1-py3-none-any.whl"
  printf 'sums' >"$kit/files/release/SHA256SUMS"
  printf 'vad' >"$kit/files/wake/silero_vad.onnx"
  printf '{"domovoi_version": "1.5.0", "includes": ["rooms"]}' >"$kit/files/kit.json"
  OFFLINE_KIT_DIR=$kit run_update
  check "exit 0" eq "$RC" 0
  check "status ok" eq "$(field status)" '"ok"'
  check "the rooms step" step_is rooms ok
  check "kit_rooms on root's copy of the kit, for this commit" \
    called "python -m domovoi.kit_rooms install $UPD/offline-kit --commit $sha_b --code-dir $REPO"
  check "the signed manifest comes along" grep -qF "release/DomovoiSetup.manifest.json.sig" "$CASE/output.log"
  check "the stick's checksum file doesn't" not_said "release/SHA256SUMS"
  check "after the update is healthy" before "pip " "domovoi.kit_rooms"
  check "root's copy of the kit goes" test ! -e "$UPD/offline-kit"
  check "the core's upload is left to the core" test -f "$kit/files/rooms/linux-wheels/tqdm-4.67.1-py3-none-any.whl"
  end_case
}

# A request for another commit (an earlier, failed try) is not used: under
# never the dependency change is refused as before.
case_offline_kit_request_for_another_commit_is_not_used() {
  new_case offline_kit_request_for_another_commit_is_not_used
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local kit; commit_all "B: a new lock" >/dev/null
  kit=$(offline_kit_folder "$SHA_A")
  OFFLINE_KIT_DIR=$kit run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "the internet refusal" eq "$(field error | grep -c 'internet access is turned off for this box')" 1
  check "no offline-kit step" not grep -q '"name": "offline-kit"' "$RESULT"
  check "no pip" not_called "pip "
  end_case
}

# Root takes only files and folders out of the kit: a link refuses the run
# before anything is touched.
case_offline_kit_link_refuses_the_run() {
  new_case offline_kit_link_refuses_the_run
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  local sha_b kit; sha_b=$(commit_all "B: a new lock, from a kit")
  kit=$(offline_kit_folder "$sha_b")
  ln -s /etc/passwd "$kit/files/python/cp314-$(uname -m)/evil-1.0-py3-none-any.whl"
  OFFLINE_KIT_DIR=$kit run_update
  check "status aborted" eq "$(field status)" '"aborted"'
  check "says the kit couldn't be used" eq "$(field error | grep -c "offline kit's files couldn't be used")" 1
  check "nothing stopped" not_called "systemctl stop"
  check "no backup" not_called "pg_dump"
  check "no pip" not_called "pip "
  check "root's copy goes" test ! -e "$UPD/offline-kit"
  check "applied_sha untouched" file_is "$UPD/applied_sha" "$SHA_A"
  end_case
}

# A failed update from a kit puts the venv copy back (the old packages
# can't be fetched again offline), never a re-sync.
case_offline_kit_rollback_puts_the_venv_copy_back() {
  new_case offline_kit_rollback_puts_the_venv_copy_back
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  printf 'raise SystemExit("broken")\n' >"$REPO/domovoi/app.py"
  local sha_b kit; sha_b=$(commit_all "B: a new lock and broken code, from a kit")
  echo "$sha_b" >"$STATE/curl-fail-when-head"
  kit=$(offline_kit_folder "$sha_b")
  printf 'before' >"$CASE/venv/marker"
  OFFLINE_KIT_DIR=$kit run_update
  check "status rolled_back" eq "$(field status)" '"rolled_back"'
  check "the rollback put the copy back" grep -q '"name": "rollback-deps", "status": "ok"' "$RESULT"
  check "the venv is the copy" file_is "$CASE/venv/marker" before
  check "no copy left beside it" test ! -e "$CASE/venv.before-offline-kit"
  check "one locked install only (no re-sync of A)" eq "$(grep -c -- '--no-build-isolation -r ' "$STATE/calls.log")" 1
  check "checkout back at A" eq "$(g rev-parse HEAD)" "$SHA_A"
  end_case
}

# ─── Domovoi's own Ollama follows the pin (reconcile_ollama_release) ─────

# ollama_box: a Domovoi Ollama 0.34.4 in the case's root, a pin of 0.40.26
# whose "release file" is a plain tar (tar's --zstd is dropped by a shim),
# and a curl that downloads it and answers /api/version with whatever the
# installed binary says.
ollama_box() {
  local up=$CASE/upbin rel=$CASE/release real_tar real_curl=$CASE/bin/curl
  real_tar=$(command -v tar)
  mkdir -p "$up" "$rel/bin" "$rel/lib/ollama" "$OSROOT/usr/local/bin" "$OSROOT/usr/local/lib/ollama" "$OSROOT/etc/systemd/system"
  printf '#!/usr/bin/env bash\necho 0.34.4\n' >"$OSROOT/usr/local/bin/ollama"
  printf '#!/usr/bin/env bash\necho 0.40.26\n' >"$rel/bin/ollama"
  chmod +x "$OSROOT/usr/local/bin/ollama" "$rel/bin/ollama"
  echo new-libs >"$rel/lib/ollama/libggml"
  echo old-libs >"$OSROOT/usr/local/lib/ollama/libggml"
  echo "0.34.4 $(printf 'a%.0s' $(seq 64))" >"$OSROOT/usr/local/lib/ollama/.domovoi-provision"
  printf '[Service]\nExecStart=/usr/local/bin/ollama serve\n' >"$OSROOT/etc/systemd/system/ollama.service"
  "$real_tar" -cf "$CASE/release.tar" -C "$rel" bin lib
  OLLAMA_SHA=$(sha256sum "$CASE/release.tar" | cut -d' ' -f1)
  printf 'OLLAMA_VERSION=0.40.26\nOLLAMA_SHA256=%s\nOLLAMA_SHA256_ARM64=%s\n' "$OLLAMA_SHA" "$OLLAMA_SHA" >"$CASE/pin.md"
  OLLAMA_PIN_DOC=$CASE/pin.md
  cat >"$up/tar" <<SH
#!/usr/bin/env bash
args=()
for a in "\$@"; do [ "\$a" = --zstd ] || args+=("\$a"); done
exec "$real_tar" "\${args[@]}"
SH
  cat >"$up/curl" <<SH
#!/usr/bin/env bash
out="" url=""
while [ \$# -gt 0 ]; do
  case \$1 in -o) out=\$2; shift ;; http*) url=\$1 ;; esac
  args+=("\$1"); shift
done
case \$url in
  https://github.com/ollama/*)
    echo "curl \$url" >>"\$SHIM_STATE/calls.log"
    [ ! -f "\$SHIM_STATE/ollama-download-fails" ] || exit 18
    cp "$CASE/release.tar" "\$out"
    [ ! -f "\$SHIM_STATE/ollama-download-wrong" ] || echo tampered >>"\$out" ;;
  http://127.0.0.1:11434/api/version)
    v=\$("$OSROOT/usr/local/bin/ollama" 2>/dev/null) || exit 7
    if [ -f "\$SHIM_STATE/ollama-new-is-mute" ] && [ "\$v" = 0.40.26 ]; then exit 7; fi
    echo "{\"version\":\"\$v\"}" ;;
  *) exec "$real_curl" "\${args[@]}" ;;
esac
SH
  cat >"$up/visudo" <<'SH'
#!/usr/bin/env bash
echo "visudo $*" >>"$SHIM_STATE/calls.log"
[ ! -f "$SHIM_STATE/visudo-refuses" ]
SH
  # No connections to Ollama, unless a case says one is streaming: then each
  # look has sent more than the last.
  cat >"$up/ss" <<'SH'
#!/usr/bin/env bash
[ -f "$SHIM_STATE/ollama-streaming" ] || exit 0
n=$(( $(cat "$SHIM_STATE/ss-looks" 2>/dev/null || echo 0) + 1 ))
echo "$n" >"$SHIM_STATE/ss-looks"
printf '0 0 127.0.0.1:11434 127.0.0.1:50000\n\t cubic bytes_acked:%s\n' "$(( n * 1000 ))"
SH
  chmod +x "$up"/*
}

# restart_over_ollama: a plain restart with that box.
restart_over_ollama() {
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  run_update "$CASE/upbin"
}

# press: what domovoi-ollama-upgrade.service runs, from the copy the update
# put in place. PRESS_RC is its exit status.
press() {
  PRESS_RC=0
  env DOMOVOI_PROVISION_ROOT="$OSROOT" DOMOVOI_PROVISION_TEST_HARNESS=1 PATH="$CASE/upbin:$CASE/bin:$PATH" \
    DOMOVOI_OLLAMA_UPGRADE_START_WAIT=2 DOMOVOI_OLLAMA_UPGRADE_QUIET_SAMPLE=0 \
    DOMOVOI_OLLAMA_UPGRADE_QUIET_WAIT="${OLLAMA_QUIET_WAIT:-2}" DOMOVOI_OLLAMA_UPGRADE_WORK_KB=0 \
    DOMOVOI_OLLAMA_UPGRADE_PREFIX_KB=0 \
    bash "$OSROOT/usr/local/lib/domovoi-ollama-upgrade/ollama-upgrade.sh" --run >>"$CASE/output.log" 2>&1 || PRESS_RC=$?
}
# Updated once (the button set up), with the calls of that run forgotten.
button_box() {
  ollama_box
  restart_over_ollama
  : >"$STATE/calls.log"
}
UPGRADE_WORK=var/lib/domovoi-ollama-upgrade

ollama_is_old() {
  check "the old binary is in place" eq "$("$OSROOT/usr/local/bin/ollama")" 0.34.4
  check "the old libraries too" file_is "$OSROOT/usr/local/lib/ollama/libggml" old-libs
  check "the stamp still says 0.34.4" grep -q '^0.34.4 ' "$OSROOT/usr/local/lib/ollama/.domovoi-provision"
}

case_ollama_update_leaves_ollama_alone_and_sets_up_the_button() {
  new_case ollama_update_leaves_ollama_alone_and_sets_up_the_button
  ollama_box
  restart_over_ollama
  check "status ok" eq "$(field status)" '"ok"'
  check "step ok" step_is ollama-button ok
  check "no download" not_called "curl https://github.com/ollama/"
  check "Ollama never stopped" not_called "systemctl stop ollama.service"
  ollama_is_old
  check "the helper is in" test -x "$OSROOT/usr/local/lib/domovoi-ollama-upgrade/ollama-upgrade.sh"
  check "the pin names this release" grep -q "^0.40.26 $OLLAMA_SHA ollama-linux-.* $REPO/domovoi/.env$" \
    "$OSROOT/usr/local/lib/domovoi-ollama-upgrade/pin"
  check "the unit" test -f "$OSROOT/etc/systemd/system/domovoi-ollama-upgrade.service"
  check "the boot-time restore, enabled" called "systemctl enable --quiet domovoi-ollama-restore.service"
  check "the one grant" eq "$(cat "$OSROOT/etc/sudoers.d/domovoi-ollama-upgrade")" \
    "tester ALL=(root) NOPASSWD: $CASE/bin/systemctl --no-block start domovoi-ollama-upgrade.service"
  check "nothing started it" not_called "systemctl --no-block start domovoi-ollama-upgrade.service"
  end_case
}

case_ollama_grant_refused_by_visudo_is_not_installed() {
  new_case ollama_grant_refused_by_visudo_is_not_installed
  ollama_box
  : >"$STATE/visudo-refuses"
  restart_over_ollama
  check "status ok" eq "$(field status)" '"ok"'
  check "step warn" step_is ollama-button warn
  check "no grant" test ! -e "$OSROOT/etc/sudoers.d/domovoi-ollama-upgrade"
  check "and no pin, so no button" test ! -e "$OSROOT/usr/local/lib/domovoi-ollama-upgrade/pin"
  check "nothing of it left" eq "$(ls -A "$OSROOT/etc/sudoers.d" | grep -c ollama)" 0
  end_case
}

case_ollama_button_not_without_domovois_ollama() {
  new_case ollama_button_not_without_domovois_ollama
  ollama_box
  rm "$OSROOT/usr/local/lib/ollama/.domovoi-provision"
  restart_over_ollama
  check "no step" eq "$(grep -c '"name": "ollama-button"' "$RESULT")" 0
  check "no grant" test ! -e "$OSROOT/etc/sudoers.d/domovoi-ollama-upgrade"
  check "no pin" test ! -e "$OSROOT/usr/local/lib/domovoi-ollama-upgrade/pin"
  end_case
}

case_ollama_press_upgrades() {
  new_case ollama_press_upgrades
  button_box
  press
  check "succeeds" eq "$PRESS_RC" 0
  check "downloads the pinned release" called "curl https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-linux-"
  check "the new binary" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  check "the stamp is the pin" eq "$(cat "$OSROOT/usr/local/lib/ollama/.domovoi-provision")" "0.40.26 $OLLAMA_SHA"
  check "stopped, then started" again_after "systemctl stop ollama.service" "systemctl start ollama.service"
  check "nothing left beside it" test ! -e "$OSROOT/usr/local/lib/.domovoi-ollama-upgrade"
  check "no markers" eq "$(ls "$OSROOT/$UPGRADE_WORK" | grep -cE '^(running|state|status)$')" 0
  end_case
}

case_ollama_press_checksum_mismatch_then_again() {
  new_case ollama_press_checksum_mismatch_then_again
  button_box
  : >"$STATE/ollama-download-wrong"
  press
  check "fails" eq "$PRESS_RC" 1
  check "says why" grep -q "did not match its checksum" "$OSROOT/$UPGRADE_WORK/status"
  check "Ollama never stopped" not_called "systemctl stop ollama.service"
  ollama_is_old
  # A person's press tries at once.
  rm "$STATE/ollama-download-wrong"
  press
  check "succeeds" eq "$PRESS_RC" 0
  check "the new binary" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  end_case
}

case_ollama_press_new_one_is_put_back_and_its_download_kept() {
  new_case ollama_press_new_one_is_put_back_and_its_download_kept
  button_box
  : >"$STATE/ollama-new-is-mute"
  press
  check "fails" eq "$PRESS_RC" 1
  check "says it was put back" grep -q "did not answer; Ollama 0.34.4 was put back" "$OSROOT/$UPGRADE_WORK/status"
  ollama_is_old
  rm "$STATE/ollama-new-is-mute"
  : >"$STATE/calls.log"
  press
  check "installed" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  check "without a second download" not_called "curl https://github.com/ollama/"
  end_case
}

case_ollama_press_waits_for_quiet_then_goes_ahead() {
  new_case ollama_press_waits_for_quiet_then_goes_ahead
  button_box
  : >"$STATE/ollama-streaming"
  OLLAMA_QUIET_WAIT=1 press
  check "waited" grep -q "waiting to switch" "$CASE/output.log"
  check "then switched anyway" grep -q "switching anyway" "$CASE/output.log"
  check "the new binary" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  end_case
}

case_ollama_press_waits_for_an_update_that_runs() {
  new_case ollama_press_waits_for_an_update_that_runs
  button_box
  ( exec 9>"$OSROOT/$UPGRADE_WORK/swap.lock"; flock 9; sleep 4 ) &
  sleep 1
  press
  wait
  check "succeeds after it" eq "$PRESS_RC" 0
  check "the new binary" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  end_case
}

case_ollama_press_never_downloads_under_never() {
  new_case ollama_press_never_downloads_under_never
  button_box
  echo "INTERNET_ACCESS=never" >>"$REPO/domovoi/.env"
  press
  check "fails" eq "$PRESS_RC" 1
  check "says why" grep -q "Internet access is turned off" "$OSROOT/$UPGRADE_WORK/status"
  check "no download" not_called "curl https://github.com/ollama/"
  ollama_is_old
  end_case
}

case_ollama_press_leaves_a_newer_one() {
  new_case ollama_press_leaves_a_newer_one
  button_box
  echo "0.41.0 $OLLAMA_SHA" >"$OSROOT/usr/local/lib/ollama/.domovoi-provision"
  press
  check "exit 0" eq "$PRESS_RC" 0
  check "no download" not_called "curl https://github.com/ollama/"
  end_case
}

case_ollama_cut_short_is_undone_by_an_update() {
  new_case ollama_cut_short_is_undone_by_an_update
  ollama_box
  local side=$OSROOT/usr/local/lib/.domovoi-ollama-upgrade
  mkdir -p "$side/old"
  mv "$OSROOT/usr/local/bin/ollama" "$side/old/ollama"
  mv "$OSROOT/usr/local/lib/ollama" "$side/old/lib"
  : >"$side/swapping"
  restart_over_ollama
  check "restored" step_is ollama-restore ok
  ollama_is_old
  end_case
}

case_ollama_release_restored_at_boot() {
  new_case ollama_release_restored_at_boot
  ollama_box
  local side=$OSROOT/usr/local/lib/.domovoi-ollama-upgrade
  mkdir -p "$side/old"
  mv "$OSROOT/usr/local/bin/ollama" "$side/old/ollama"
  mv "$OSROOT/usr/local/lib/ollama" "$side/old/lib"
  : >"$side/swapping"
  DOMOVOI_PROVISION_ROOT="$OSROOT" DOMOVOI_PROVISION_TEST_HARNESS=1 PATH="$CASE/upbin:$CASE/bin:$PATH" \
    bash "$HERE/../ollama-upgrade.sh" --restore-boot >"$CASE/output.log" 2>&1
  ollama_is_old
  check "starts and stops nothing (systemd starts Ollama after)" not_called "systemctl st"
  end_case
}

case_ollama_from_an_offline_kit_is_kept_for_the_button() {
  new_case ollama_from_an_offline_kit_is_kept_for_the_button
  mkdir -p "$UPD" && echo "$SHA_A" >"$UPD/applied_sha"
  echo never >"$STATE/internet-policy"
  write_linux_lock numpy==2.4.7 setuptools==81.0.0 wheel==0.48.0
  ollama_box
  local sha_b kit asset=ollama-linux-amd64.tar.zst
  case $(uname -m) in aarch64|arm64) asset=ollama-linux-arm64.tar.zst ;; esac
  sha_b=$(commit_all "B: a new lock, from a kit")
  kit=$(offline_kit_folder "$sha_b")
  mkdir -p "$kit/files/ollama"
  cp "$CASE/release.tar" "$kit/files/ollama/$asset"
  OFFLINE_KIT_DIR=$kit run_update "$CASE/upbin"
  check "status ok" eq "$(field status)" '"ok"'
  check "step ok" step_is ollama-kit ok
  check "installed nothing" not_called "systemctl stop ollama.service"
  ollama_is_old
  check "says it is on hand" grep -q "^0.40.26 $OLLAMA_SHA$" "$OSROOT/$UPGRADE_WORK/kit-ready"
  # A try that doesn't work keeps the kit's file for the next press.
  : >"$STATE/ollama-new-is-mute"
  echo "INTERNET_ACCESS=never" >>"$REPO/domovoi/.env"
  press
  check "fails" eq "$PRESS_RC" 1
  check "the file is still there" eq "$(ls "$OSROOT/$UPGRADE_WORK"/*.part | wc -l | tr -d ' ')" 1
  rm "$STATE/ollama-new-is-mute"
  echo "INTERNET_ACCESS=never" >>"$REPO/domovoi/.env"
  : >"$STATE/calls.log"
  press
  check "the button installs it" eq "$("$OSROOT/usr/local/bin/ollama")" 0.40.26
  check "no download" not_called "curl https://github.com/ollama/"
  end_case
}

# --case / --list / ONLY=<regex> (case-filter.sh) pick what runs; the suite
# runs them all.
harness_select
for c in ${SELECTED_CASES[@]+"${SELECTED_CASES[@]}"}; do
  "$c"
done

echo "apply-update harness: $PASSED passed, $FAILED failed, $SKIPPED skipped$(harness_selection_note)"
[ "$FAILED" -eq 0 ]
