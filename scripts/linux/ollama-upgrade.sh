#!/usr/bin/env bash
# ollama-upgrade.sh VERSION SHA256 ASSET [FILE]: move Domovoi's own Ollama
# to the release docs/LINUX_HOST.md pins, without ever leaving the box
# without a working Ollama.
#
# `--run` is what an admin's Update button starts (the AI engine card on the
# Models page: domovoi-ollama-upgrade.service). It takes nothing from the
# request: VERSION, SHA256, ASSET and the server's .env come from the `pin`
# file beside this copy, which root's update wrote from the release it
# installed. A Domovoi update never upgrades Ollama itself.
#
# `--restore` only puts the old one back after a swap that was cut short
# (nothing to download). `--restore-boot` is the same for
# domovoi-ollama-restore.service, which runs before ollama.service at boot
# and so moves the files and starts nothing itself.
#
# Run as root, from the root-owned copy in
# /usr/local/lib/domovoi-ollama-upgrade. ASSET is the release file
# (ollama-linux-amd64.tar.zst or -arm64). A copy already in the work folder
# (an offline kit's, or an earlier try's) that matches SHA256 is used as it
# is; otherwise the release asset is downloaded from GitHub. Either way
# nothing is unpacked unless its SHA-256 is SHA256.
#
# The old Ollama keeps answering while the new one is downloaded, checked
# and unpacked beside it. The swap waits for a quiet moment, and never runs
# while Domovoi's update does (they share the `swap.lock`). Only then is
# ollama.service stopped, the two swapped, and the new one started; if it
# does not answer with VERSION the old one is put back. A run cut short in
# the middle of the swap is undone at boot or by the next run or update.
#
# For the card: `running` (this process), `state` (the step it is at) and
# `status` (why the last try did not work; a try that succeeds removes it).
set -euo pipefail
umask 022
# systemd's transient unit sets no HOME, which the new binary's check needs.
export HOME=${HOME:-/root}

ROOT=""
if [ "${DOMOVOI_PROVISION_TEST_HARNESS:-}" = 1 ] && [[ ${DOMOVOI_PROVISION_ROOT:-} == /?* ]]; then
  ROOT=${DOMOVOI_PROVISION_ROOT%/}
fi
BOOT=0
PREFIX=$ROOT/usr/local
BIN=$PREFIX/bin/ollama
LIB=$PREFIX/lib/ollama
STAMP=$LIB/.domovoi-provision
# Staging and the old copy sit beside the live one: moves, never copies.
SIDE=$PREFIX/lib/.domovoi-ollama-upgrade
NEW=$SIDE/new
OLD=$SIDE/old
SWAPPING=$SIDE/swapping
WORK=$ROOT/var/lib/domovoi-ollama-upgrade
STATUS=$WORK/status
# Written while a run is at work: its process number (the dashboard's "being
# installed now").
RUNNING=$WORK/running
STATE=$WORK/state
PIN=$PREFIX/lib/domovoi-ollama-upgrade/pin
# How long the swap waits for Domovoi's update to finish.
UPDATE_WAIT=${DOMOVOI_OLLAMA_UPGRADE_UPDATE_WAIT:-3600}
UNIT=ollama.service
API=http://127.0.0.1:11434
START_WAIT=${DOMOVOI_OLLAMA_UPGRADE_START_WAIT:-180}
# Before the swap: how long at most it waits for a quiet moment, and how long
# each look at Ollama's connections lasts.
QUIET_WAIT=${DOMOVOI_OLLAMA_UPGRADE_QUIET_WAIT:-600}
QUIET_SAMPLE=${DOMOVOI_OLLAMA_UPGRADE_QUIET_SAMPLE:-5}
# Free space asked for before anything is downloaded or unpacked (KiB): the
# download (about 2 GB) and the unpacked release with its GPU libraries.
NEED_WORK_KB=${DOMOVOI_OLLAMA_UPGRADE_WORK_KB:-3145728}
NEED_PREFIX_KB=${DOMOVOI_OLLAMA_UPGRADE_PREFIX_KB:-7340032}

log() { printf 'ollama-upgrade: %s\n' "$*"; }
# fail WHY: WHY is one plain sentence, shown on the dashboard's Version card.
fail() {
  log "failed: $*"
  printf '%s\n' "$*" >"$STATUS" 2>/dev/null || true
  exit 1
}
# The release itself would not check, run or serve: its verified download is
# kept, so another press does not fetch it again.
fail_keep() {
  rm -rf -- "${NEW:?}"
  fail "$@"
}
# What the card says it is doing.
phase() { printf '%s\n' "$1" >"$STATE" 2>/dev/null || true; }
# A try that got as far as the download leaves nothing big behind.
fail_clean() {
  rm -rf -- "${NEW:?}"
  rm -f -- "${WORK:?}"/*.part
  fail "$@"
}
served() {
  curl -fsS --max-time 5 "$API/api/version" 2>/dev/null | sed -n 's/.*"version":"\([^"]*\)".*/\1/p'
}

# What Ollama's established connections have sent so far, one line each.
traffic() {
  ss -Htin state established '( sport = :11434 )' 2>/dev/null \
    | awk '/^[^ \t]/ { peer = $NF; next }
           match($0, /bytes_acked:[0-9]+/) { print peer, substr($0, RSTART + 12, RLENGTH - 12) }' | sort
}
# Is Ollama pulling a model (a partial blob written in the last minute) or
# sending a reply (a connection open across the sample that sent more)?
busy() {
  local home a b
  home=$(getent passwd ollama 2>/dev/null | cut -d: -f6) || home=""
  if [ -n "$(find "$ROOT${home:-/usr/share/ollama}/.ollama/models/blobs" -maxdepth 1 -name '*-partial*' \
              -newermt '-60 seconds' -print -quit 2>/dev/null)" ]; then return 0; fi
  a=$(traffic) || a=""
  sleep "$QUIET_SAMPLE"
  b=$(traffic) || b=""
  [ -n "$(awk 'NR == FNR { was[$1] = $2; next } ($1 in was) && $2 > was[$1] { print "yes"; exit }' \
          <(printf '%s\n' "$a") <(printf '%s\n' "$b"))" ]
}
# Never forever: after QUIET_WAIT the swap goes ahead.
wait_for_quiet() {
  local end=$(( $(date +%s) + QUIET_WAIT ))
  while busy; do
    phase waiting
    if [ "$(date +%s)" -ge "$end" ]; then log "Ollama is still busy after ${QUIET_WAIT}s: switching anyway"; return 0; fi
    log "Ollama is downloading a model or answering: waiting to switch"
    sleep 5
  done
}

# Put the old Ollama back after a swap that did not finish: whatever of it
# was moved aside returns, over whatever of the new one is in its place.
restore_old() {
  [ -e "$SWAPPING" ] || return 0
  [ "$BOOT" = 1 ] || systemctl stop "$UNIT" >/dev/null 2>&1 || true
  if [ -d "$OLD/lib" ]; then rm -rf -- "${LIB:?}" && mv -- "$OLD/lib" "$LIB"; fi
  if [ -e "$OLD/ollama" ]; then mv -f -- "$OLD/ollama" "$BIN"; fi
  [ "$BOOT" = 1 ] || systemctl start "$UNIT" >/dev/null 2>&1 || true
  rm -f -- "$SWAPPING"
  [ -s "$STATUS" ] || printf '%s\n' "The switch to the new Ollama did not finish; the previous one was put back." >"$STATUS" 2>/dev/null || true
  log "the previous Ollama is back"
}

# Status 75 (try again later) when another run holds it.
lock() {
  command -v flock >/dev/null 2>&1 || return 0
  exec 8>"$WORK/lock"
  if ! flock -n 8; then log "another upgrade is running"; exit 75; fi
}

main() {
  local version=${1:-} sha=${2:-} asset=${3:-} file=${4:-} stamp_v dest got v i free_work free_prefix need_work
  local -a check=()
  local envfile=""
  if [ "$version" = --run ]; then
    [ -f "$PIN" ] && [ ! -L "$PIN" ] || { log "no $PIN: nothing to do"; exit 1; }
    read -r version sha asset envfile <"$PIN" || true
    file=""
  fi
  if [ "$version" = --restore ] || [ "$version" = --restore-boot ]; then
    if [ "$version" = --restore-boot ]; then BOOT=1; fi
    install -d -m 0755 "$WORK" "$SIDE"
    lock
    restore_old
    exit 0
  fi
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] && [[ $sha =~ ^[0-9a-f]{64}$ ]] \
    && [[ $asset =~ ^ollama-linux-(amd64|arm64)\.tar\.zst$ ]] \
    || { log "usage: ollama-upgrade.sh VERSION SHA256 ASSET [FILE]"; exit 2; }
  install -d -m 0755 "$WORK" "$SIDE"
  lock
  # A new try: the last one's reason goes.
  rm -f -- "${STATUS:?}"
  printf '%s\n' "$$" >"$RUNNING"
  phase downloading
  trap 'rm -f -- "${RUNNING:?}" "${STATE:?}"' EXIT
  restore_old
  [ -f "$STAMP" ] || fail "Ollama here was not installed by Domovoi, so it was left as it is."
  if [ "$(cat "$STAMP")" = "$version $sha" ]; then
    rm -rf -- "${SIDE:?}" "${STATUS:?}"
    rm -f -- "${WORK:?}"/*.part
    log "Ollama $version is already installed"
    exit 0
  fi
  stamp_v=$(cut -d' ' -f1 "$STAMP")
  if [ "$stamp_v" != "$version" ] \
    && [ "$(printf '%s\n%s\n' "$stamp_v" "$version" | sort -V | tail -n 1)" = "$stamp_v" ]; then
    rm -f -- "${STATUS:?}"
    log "Ollama $stamp_v is newer than $version: left as it is"
    exit 0
  fi
  grep -qx 'ExecStart=/usr/local/bin/ollama serve' "$ROOT/etc/systemd/system/$UNIT" 2>/dev/null \
    || fail "There is no Domovoi ollama.service here, so Ollama was left as it is."
  systemctl is-active --quiet "$UNIT" || fail "Ollama is not running, so it was not upgraded."
  # Before 2 GB is fetched: another program on the port stops it anyway.
  v=$(served) || v=""
  if [ -n "$v" ] && [ "$v" != "$stamp_v" ]; then
    rm -rf -- "${NEW:?}"
    rm -f -- "${WORK:?}"/*.part
    fail "Another Ollama is using Domovoi's port 11434 (it reports version $v), so Ollama was not upgraded."
  fi
  # Named by release, so a partial file is never resumed as another's.
  dest=$WORK/$version-$asset.part
  for v in "${WORK:?}"/*.part; do [ "$v" = "$dest" ] || rm -f -- "$v"; done
  free_work=$(df -Pk "$WORK" | awk 'NR==2 {print $4}')
  free_prefix=$(df -Pk "$SIDE" | awk 'NR==2 {print $4}')
  # On one disk (the usual case) the two add up.
  need_work=$NEED_WORK_KB
  if [ "$(df -Pk "$WORK" | awk 'NR==2 {print $1}')" = "$(df -Pk "$SIDE" | awk 'NR==2 {print $1}')" ]; then
    need_work=$(( NEED_WORK_KB + NEED_PREFIX_KB ))
  fi
  # What is already downloaded needs no more room.
  if [ -f "$dest" ]; then need_work=$(( need_work - $(du -k "$dest" | cut -f1) )); fi
  [ "${free_work:-0}" -ge "$need_work" ] && [ "${free_prefix:-0}" -ge "$NEED_PREFIX_KB" ] \
    || fail "Not enough free disk space to upgrade Ollama (about $(( (NEED_WORK_KB + NEED_PREFIX_KB) / 1048576 )) GB is needed); Ollama $stamp_v is still running."

  if [ -n "$file" ]; then
    cp -- "$file" "$dest" || fail_clean "Ollama $version could not be copied from the offline kit; Ollama $stamp_v is still running."
  else
    log "downloading Ollama $version ($asset)"
    # -C - resumes what an earlier run left.
    if ! { [ -f "$dest" ] && [ "$(sha256sum "$dest" | cut -d' ' -f1)" = "$sha" ]; }; then
      if [ -n "$envfile" ] && grep -qE "^[[:space:]]*INTERNET_ACCESS[[:space:]]*=[[:space:]]*[\"']?never" "$envfile" 2>/dev/null; then
        fail "Internet access is turned off, so Ollama $version was not downloaded; Ollama $stamp_v is still running."
      fi
      got=0
      curl -fL --proto '=https' --proto-redir '=https' --max-filesize 4294967296 --retry 5 --retry-delay 5 --connect-timeout 30 --speed-limit 1024 --speed-time 300 -sS -C - \
        -o "$dest" "https://github.com/ollama/ollama/releases/download/v$version/$asset" || got=$?
      # 22 (an HTTP error, "range not satisfiable" too) and 33 (no resume):
      # what is there can't be continued.
      case $got in
        0) ;;
        22|33) rm -f -- "${dest:?}" ;;&
        *) fail "The download of Ollama $version did not finish; Ollama $stamp_v is still running." ;;
      esac
    fi
  fi
  got=$(sha256sum "$dest" | cut -d' ' -f1)
  if [ "$got" != "$sha" ]; then
    rm -f -- "${dest:?}"
    if [ -n "$file" ]; then fail "The offline kit's Ollama $version did not match its checksum; Ollama $stamp_v is still running."; fi
    fail_keep "The Ollama $version file did not match its checksum and was deleted; Ollama $stamp_v is still running."
  fi

  phase unpacking
  rm -rf -- "${NEW:?}" "${OLD:?}"
  install -d -m 0755 "$NEW" "$OLD"
  tar --no-same-owner --zstd -xf "$dest" -C "$NEW" || fail_clean "Ollama $version could not be unpacked (is the disk full?); Ollama $stamp_v is still running."
  [ -x "$NEW/bin/ollama" ] && [ -d "$NEW/lib/ollama" ] \
    || fail_clean "The Ollama $version file does not hold the expected files; Ollama $stamp_v is still running."
  # As Ollama's own account, never as root, where there is one.
  if [ -z "$ROOT" ] && id -u ollama >/dev/null 2>&1 && command -v runuser >/dev/null 2>&1; then check=(runuser -u ollama --); fi
  timeout 120 ${check[@]+"${check[@]}"} "$NEW/bin/ollama" --version >/dev/null 2>&1 \
    || fail_keep "Ollama $version does not run on this computer; Ollama $stamp_v is still running."
  printf '%s %s\n' "$version" "$sha" >"$NEW/lib/ollama/.domovoi-provision"

  # Another program holding the port (the Ollama app on Windows, on WSL)
  # would answer for either one: nothing is swapped then.
  v=$(served) || v=""
  if [ -n "$v" ] && [ "$v" != "$stamp_v" ]; then
    fail_clean "Another Ollama is using Domovoi's port 11434 (it reports version $v), so Ollama was not upgraded."
  fi

  wait_for_quiet
  # Never while Domovoi's update runs (it holds this while it does).
  if command -v flock >/dev/null 2>&1; then
    exec 6>"$WORK/swap.lock"
    if ! flock -n 6; then
      phase waiting-update
      flock -w "$UPDATE_WAIT" 6 || fail "Domovoi's own update did not finish, so Ollama was not switched; Ollama $stamp_v is still running."
    fi
  fi
  phase switching
  log "switching to Ollama $version (voice answers pause while it restarts)"
  trap 'restore_old; rm -f -- "${RUNNING:?}" "${STATE:?}"' EXIT
  # On disk before the old one moves, so a power cut finds whole files.
  sync
  : >"$SWAPPING"
  systemctl stop "$UNIT" || fail_clean "Ollama could not be stopped, so it was not upgraded."
  mv -- "$BIN" "$OLD/ollama"
  mv -- "$LIB" "$OLD/lib"
  mv -- "$NEW/bin/ollama" "$BIN"
  mv -- "$NEW/lib/ollama" "$LIB"
  systemctl start "$UNIT" || fail_keep "Ollama $version did not start; Ollama $stamp_v was put back."
  v=""
  for i in $(seq 1 "$START_WAIT"); do
    v=$(served) || v=""
    [ "$v" != "$version" ] || break
    sleep 1
  done
  if [ "$v" != "$version" ]; then
    fail_keep "Ollama $version did not answer; Ollama $stamp_v was put back."
  fi
  sync
  rm -f -- "${SWAPPING:?}"
  trap - EXIT
  rm -rf -- "${SIDE:?}" "${dest:?}" "${STATUS:?}" "${RUNNING:?}" "${STATE:?}" "${WORK:?}/kit-ready"
  log "Ollama $version is running (was $stamp_v)"
}

main "$@"
