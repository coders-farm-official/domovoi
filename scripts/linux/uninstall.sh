#!/usr/bin/env bash
# uninstall.sh: take Domovoi off this Linux server.
#
#   COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash /usr/local/lib/domovoi-update/verify-update.sh export /run/domovoi-update-install)
#   sudo bash "$COPY/scripts/linux/uninstall.sh"                      # asks; keep data is the default
#   sudo bash "$COPY/scripts/linux/uninstall.sh" --keep-data --yes
#   sudo bash "$COPY/scripts/linux/uninstall.sh" --remove-everything  # asks you to type it
# (root runs the verified copy, not the service user's checkout:
# docs/LINUX_HOST.md, "Uninstalling"; without the update unit,
# /opt/domovoi/scripts/linux/update-verifier.sh does the export.)
#
# Two ways (docs/LINUX_HOST.md, "Uninstalling, and reinstalling without
# losing your rooms"):
#
#   keep data (the default)  Domovoi stops and no longer starts with the
#       computer: its services, timers, sudo grants and helpers are removed
#       and its containers stopped. Kept, where they are: the server's
#       identity (~/.domovoi/server-identity.json of the service user, the
#       key every room is set up to trust), the database (Docker volumes),
#       the settings and secrets (the checkout's domovoi/.env, ~/.domovoi),
#       the program folder and the service user. Installing again on this
#       computer (install.sh, or provision.sh) picks all of it up, so the
#       rooms reconnect by themselves.
#   remove everything  also deletes the database volumes and containers,
#       ~/.domovoi (with the server's identity: every room must then be set
#       up again), the program folder and the install records. Asked for
#       by typing "remove everything" (or --yes).
#
# Never touched, either way: your media folders, Docker, Ollama and its
# models, other apt packages, and the service user's account itself (the
# last lines say how to remove those by hand).
#
# Everything is inside functions and main runs on the last line, so a
# script deleted while it runs (remove everything deletes the program
# folder it may be in) runs nothing it has not already read.

set -euo pipefail

SVC_USER=domovoi
CHECKOUT=/opt/domovoi
MODE=""
YES=0
DRY=0
ROOT=""
TTY=/dev/tty
HARNESS=0
HAVE_TTY=0
SVC_HOME=""
CONFIRM_PHRASE="remove everything"
# This house's Docker identity (domovoi/docker_names.py, the core writes it
# to ~/.domovoi/docker-names.txt): its suffix, and the bare-named objects it
# owns (the ones an older core made, which it adopted). Read before anything
# is removed; empty for a house from before 1.6.0.
HOUSE_SFX=""
HOUSE_OWN=" "
# 1 when some container or volume on this Docker is labelled for ANOTHER
# house: then the unlabelled domovoi-... ones may be that house's too, and
# only those this house owns are removed.
OTHER_HOUSE=0

# Domovoi's own units (scripts/linux/units, install-update-unit.sh, the
# vm guard), the order they are stopped in.
UNITS=(domovoi-web.service domovoi-core.service domovoi-db.service domovoi-update.service
  domovoi-cache-trim-now.path domovoi-cache-trim.timer domovoi-cache-trim.service domovoi-fh-firewall.service domovoi-docworker.socket domovoi-docworker-check.socket domovoi-vm-guard.service
  domovoi-ollama-parallel.path domovoi-ollama-parallel.service domovoi-ollama-restore.service
  domovoi-ollama-upgrade.service)
# Files that only wire Domovoi into the system: removed either way. The
# answers-at-once helper's request and state (/var/lib/domovoi-ollama-parallel)
# go too: a new install decides the number afresh.
INTEGRATION_FILES=(/etc/sudoers.d/domovoi-restart /etc/sudoers.d/domovoi-update /etc/sudoers.d/domovoi-ollama-upgrade
  /etc/systemd/system/docker.service.d/50-domovoi-media.conf
  /etc/systemd/journald.conf.d/50-domovoi.conf '/etc/systemd/system/domovoi-docworker@.service'
  /etc/domovoi/doc-sandbox.required /etc/domovoi/doc-sandbox.unsupported
  '/etc/systemd/system/domovoi-docworker-check@.service'
  # The memory limits (scripts/linux/memory-limits.sh). Ollama's unit stays.
  /etc/systemd/system/domovoi.slice /etc/systemd/system/ollama.service.d/60-domovoi-memory.conf
  '/etc/systemd/system/domovoi-docworker@.service.d/60-domovoi-memory.conf')
INTEGRATION_DIRS=(/usr/local/lib/domovoi-cache-trim /usr/local/lib/domovoi-fh-firewall /usr/local/lib/domovoi-update
  /usr/local/lib/domovoi-ollama-parallel /var/lib/domovoi-ollama-parallel
  /usr/local/lib/domovoi-ollama-upgrade /var/lib/domovoi-ollama-upgrade /usr/local/lib/.domovoi-ollama-upgrade
  /var/lib/domovoi-memory-limits /var/lib/domovoi-cache-trim)
# Domovoi's records and settings outside the home: kept with the data,
# removed with everything.
RECORD_PATHS=(/var/lib/domovoi-provision /var/lib/domovoi-update /etc/domovoi /etc/default/domovoi-update
  /usr/local/lib/domovoi-python)

say() { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die() { printf 'domovoi uninstall: %s\n' "$*" >&2; exit 1; }
usage_die() { printf 'domovoi uninstall: %s\n(--help lists the options)\n' "$*" >&2; exit 2; }

usage() {
  cat <<'EOF'
Take Domovoi off this computer.

  COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash /usr/local/lib/domovoi-update/verify-update.sh export /run/domovoi-update-install)
  sudo bash "$COPY/scripts/linux/uninstall.sh"

Options:
  --keep-data          (the default) stop Domovoi and take it out of the
                       computer's startup, and keep its data: the server's
                       identity, the database, the settings and the program
                       folder. Installing again picks them up, so your rooms
                       reconnect by themselves.
  --remove-everything  also delete the database, the server's identity (every
                       room must then be set up again), the settings and the
                       program folder. Asks you to type "remove everything".
  --yes, -y            ask nothing (with --remove-everything: no typing)
  --user USER          the service user (default domovoi)
  --checkout-dir DIR   the program folder (default /opt/domovoi)
  --dry-run            say what it would do; change nothing
  -h, --help           this text
Your media folders, Docker, Ollama and its models are never removed.
EOF
}

parse_args() {
  local opt val has
  while [ $# -gt 0 ]; do
    opt=$1 val="" has=0
    case $opt in
      --*=*) val=${opt#*=}; opt=${opt%%=*}; has=1 ;;
    esac
    case $opt in
      -h|--help) usage; exit 0 ;;
      -y|--yes) YES=1 ;;
      --dry-run) DRY=1 ;;
      --keep-data)
        [ "$MODE" != everything ] || usage_die "--keep-data and --remove-everything: give one of them"
        MODE=keep ;;
      --remove-everything)
        [ "$MODE" != keep ] || usage_die "--keep-data and --remove-everything: give one of them"
        MODE=everything ;;
      --user|--checkout-dir)
        if [ "$has" = 0 ]; then
          [ $# -ge 2 ] || usage_die "$opt needs a value"
          val=$2
          shift
        fi
        [ -n "$val" ] || usage_die "$opt needs a value"
        case $opt in
          --user)
            [[ $val =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || usage_die "--user takes a user name: $val"
            SVC_USER=$val ;;
          --checkout-dir)
            [[ $val == /?* ]] || usage_die "--checkout-dir takes an absolute path: $val"
            CHECKOUT=${val%/} ;;
        esac
        ;;
      *) usage_die "unknown option: $1" ;;
    esac
    shift
  done
}

# The test harness (domovoi/tests/test_linux_uninstall_script.py) points the
# script at a throwaway root folder and answers file, with systemctl,
# docker and runuser stubs on PATH. Only with
# DOMOVOI_UNINSTALL_TEST_HARNESS=1; never set these on a real box.
harness_setup() {
  if [ "${DOMOVOI_UNINSTALL_TEST_HARNESS:-}" = 1 ]; then
    HARNESS=1
    ROOT=${DOMOVOI_UNINSTALL_ROOT:?}
    TTY=${DOMOVOI_UNINSTALL_TTY:-none}
    unset DOMOVOI_UNINSTALL_ROOT DOMOVOI_UNINSTALL_TTY DOMOVOI_UNINSTALL_TEST_HARNESS
  elif [ -n "${DOMOVOI_UNINSTALL_ROOT:-}${DOMOVOI_UNINSTALL_TTY:-}" ]; then
    die "the DOMOVOI_UNINSTALL_* variables are for this script's tests only; unset them and run it again"
  else
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
    export PATH
  fi
}

open_tty() {
  [ "$YES" = 0 ] || return 0
  if [ "$TTY" != none ] && (: <"$TTY") 2>/dev/null; then
    exec 3<"$TTY"
    HAVE_TTY=1
  fi
}

ask() {
  printf '%s' "$1" >&2
  IFS= read -r -u 3 ANSWER || die "no answer (the terminal closed); nothing was changed"
  [ -t 3 ] || printf '\n' >&2
  ANSWER=${ANSWER#"${ANSWER%%[![:space:]]*}"}
  ANSWER=${ANSWER%"${ANSWER##*[![:space:]]}"}
}

svc_home() {
  local h=""
  if [ "$HARNESS" = 1 ]; then
    h=$(awk -F: -v u="$SVC_USER" '$1 == u {print $6}' "$ROOT/etc/passwd" 2>/dev/null) || h=""
  else
    h=$(getent passwd "$SVC_USER" 2>/dev/null | cut -d: -f6) || h=""
  fi
  printf '%s' "$h"
}

# A command as the service user (docker: that user is in the docker group).
as_svc() {
  if [ "$HARNESS" = 1 ]; then "$@"; return; fi
  runuser -u "$SVC_USER" -- env HOME="$SVC_HOME" "$@"
}

# The identity's fingerprint (public), read from the key file without
# reading anything else out of it.
fingerprint() {
  sed -n 's/^[[:space:]]*"fingerprint":[[:space:]]*"\(SHA256:[A-Za-z0-9+\/]*\)".*$/\1/p' "$1" 2>/dev/null | head -n 1
}

read_house() {
  local f k v
  [ -n "$SVC_HOME" ] || return 0
  f="$ROOT$SVC_HOME/.domovoi/docker-names.txt"
  [ -f "$f" ] || return 0
  while read -r k v _; do
    v=${v%$'\r'}
    case $k in
      suffix) [[ $v =~ ^[0-9a-f]{8}$ ]] && HOUSE_SFX=$v ;;
      own) [[ $v =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] && HOUSE_OWN+="$v " ;;
    esac
  done <"$f"
  return 0
}

# Whether any container or volume here is labelled for another house.
find_other_house() {
  local n h p
  command -v docker >/dev/null 2>&1 || return 0
  while IFS='|' read -r n h p; do
    h=${h%$'\r'}
    if [ -n "$h" ] && [ "$h" != "$HOUSE_SFX" ]; then OTHER_HOUSE=1; fi
  done < <(as_svc docker ps -a --format '{{.Names}}|{{.Label "org.domovoi.house"}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null
           as_svc docker volume ls --format '{{.Name}}|{{.Label "org.domovoi.house"}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null)
  return 0
}

# Whether a container or volume is THIS house's: NAME, its org.domovoi.house
# label, its compose project. Labelled: only with this house's suffix (never
# another house's on the same Docker). Unlabelled domovoi-... names: every
# one while no other house is labelled on this Docker (this house is the
# only one: its older plugins' objects too, as before 1.6.0), or with no
# identity file (a house from before 1.6.0); otherwise only the compose
# project "domovoi" (the database, the search helper) and the names this
# house recorded as its own.
ours() {
  local name=$1 house=$2 project=$3
  if [ -n "$house" ]; then
    [ -n "$HOUSE_SFX" ] && [ "$house" = "$HOUSE_SFX" ]
    return
  fi
  [[ $name =~ ^domovoi[-_] ]] || return 1
  [ "$project" = domovoi ] && return 0
  [ -z "$HOUSE_SFX" ] && return 0
  [ "$OTHER_HOUSE" = 0 ] && return 0
  case $HOUSE_OWN in *" $name "*) return 0 ;; esac
  return 1
}

# This house's containers and volumes (ours). Empty when Docker isn't there.
# Networks: only the compose project's own (domovoi_default and the like,
# labelled com.docker.compose.project=domovoi), only when removing
# everything and no other house is labelled on this Docker (remove_networks).
# Friend Houses' domovoi-fh (bridge domovoi-fh0) is never removed: it is
# shared by every house on this Docker, and another house's Tor may be on it
# (docs/LINUX_HOST.md, "Friend Houses' firewall").
containers() {
  local n h p
  command -v docker >/dev/null 2>&1 || return 0
  as_svc docker ps -a --format '{{.Names}}|{{.Label "org.domovoi.house"}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null |
    while IFS='|' read -r n h p; do
      [ -n "$n" ] && ours "$n" "$h" "$p" && printf '%s\n' "$n"
    done || true
  return 0
}
volumes() {
  local n h p
  command -v docker >/dev/null 2>&1 || return 0
  as_svc docker volume ls --format '{{.Name}}|{{.Label "org.domovoi.house"}}|{{.Label "com.docker.compose.project"}}' 2>/dev/null |
    while IFS='|' read -r n h p; do
      [ -n "$n" ] && ours "$n" "$h" "$p" && printf '%s\n' "$n"
    done || true
  return 0
}

check_system() {
  if [ "$HARNESS" = 0 ] && [ "$DRY" = 0 ] && [ "$(id -u)" != 0 ]; then
    die "run it as root: sudo bash $0"
  fi
  SVC_HOME=$(svc_home)
  if [ -n "$SVC_HOME" ] && ! [[ $SVC_HOME =~ ^/[A-Za-z0-9._/@+-]+$ ]]; then
    die "the home of $SVC_USER ($SVC_HOME) is not a plain path; remove Domovoi by hand (docs/LINUX_HOST.md)"
  fi
  read_house
  find_other_house
  case $CHECKOUT in
    /|/opt|/usr|/usr/*|/etc|/etc/*|/home|/root|/var|/bin|/sbin|/lib|/lib64|/boot) die "--checkout-dir $CHECKOUT is not a Domovoi program folder" ;;
  esac
  if [ -z "$SVC_HOME" ] && [ ! -d "$ROOT$CHECKOUT" ]; then
    die "there is no Domovoi here: no user $SVC_USER and no $CHECKOUT (give --user or --checkout-dir if it was installed with others)"
  fi
}

identity_file() { [ -n "$SVC_HOME" ] && printf '%s' "$SVC_HOME/.domovoi/server-identity.json"; }

plan() {
  local id fp vols
  id=$(identity_file)
  fp=""
  if [ -n "$id" ] && [ -f "$ROOT$id" ]; then fp=$(fingerprint "$ROOT$id"); fi
  vols=$(volumes | tr '\n' ' ')
  say ""
  if [ "$MODE" = keep ]; then
    say "Uninstall Domovoi and KEEP its data."
    say "  Stopped and taken out of the computer's startup: ${UNITS[*]%%.*}, Domovoi's containers."
    say "  Removed: Domovoi's service files, sudo grants and helpers."
    say "  Kept, where they are now:"
    if [ -n "$fp" ]; then
      say "    - the server's identity ($fp): $id"
      say "      Installing again on this computer uses it, so your rooms reconnect by themselves."
    else
      say "    - the server's identity: there is none yet (${id:-no home for $SVC_USER})"
    fi
    say "    - the database and other data: Docker volumes ${vols:-(none found)}"
    say "    - settings and secrets: $CHECKOUT/domovoi/.env and ${SVC_HOME:-~$SVC_USER}/.domovoi"
    say "    - the program folder $CHECKOUT, Domovoi's records in /var/lib and /etc, and the user $SVC_USER"
  else
    say "Uninstall Domovoi and REMOVE EVERYTHING of its data."
    say "  Stopped and removed: ${UNITS[*]%%.*}, Domovoi's containers, service files, sudo grants and helpers."
    say "  Deleted, for good:"
    say "    - the database and other data: Docker volumes ${vols:-(none found)}"
    if [ -n "$fp" ]; then
      say "    - the server's identity ($fp): $id"
      say "      Every room set up for this server must be set up again after a new install."
      say "      To keep it instead, stop here and download a backup first (Settings > System >"
      say "      About & updates > House identity backup), or uninstall with --keep-data."
    fi
    say "    - settings and secrets: $CHECKOUT/domovoi/.env and ${SVC_HOME:-~$SVC_USER}/.domovoi"
    say "    - the program folder $CHECKOUT and Domovoi's records: ${RECORD_PATHS[*]}"
  fi
  say "  Never touched: your media folders, Docker, Ollama and its models, other packages."
  [ "$DRY" = 0 ] || say "  Dry run: nothing is changed."
}

choose_mode() {
  [ -z "$MODE" ] || return 0
  if [ "$HAVE_TTY" = 0 ]; then
    # No one to ask, and no answer given: the default is the safe one.
    MODE=keep
    return 0
  fi
  cat >&2 <<'EOF'

How should Domovoi be uninstalled?
  1) Keep my data (recommended). Domovoi stops; its database, settings and the
     server's identity stay on this computer, so installing again later brings
     everything back and your rooms reconnect by themselves.
  2) Remove everything. Also deletes the database, the settings and the
     server's identity: every room must be set up again after a new install.
EOF
  while :; do
    ask "Answer 1 or 2 [1]: "
    case ${ANSWER,,} in
      ""|1|keep) MODE=keep; return ;;
      2|remove) MODE=everything; return ;;
    esac
    printf '%s\n' "Please answer 1 or 2." >&2
  done
}

confirm() {
  [ "$DRY" = 0 ] || return 0
  [ "$YES" = 0 ] || return 0
  if [ "$HAVE_TTY" = 0 ]; then
    if [ "$MODE" = everything ]; then
      usage_die "--remove-everything with no terminal to confirm at needs --yes; nothing was changed"
    fi
    usage_die "there is no terminal to confirm at: give --yes (with --keep-data, the default); nothing was changed"
  fi
  if [ "$MODE" = keep ]; then
    ask "Uninstall and keep the data? [Y/n] "
    case ${ANSWER,,} in
      ""|y|yes) return 0 ;;
    esac
    die "stopped; nothing was changed"
  fi
  ask "Type \"$CONFIRM_PHRASE\" to delete it all, or press Enter to stop: "
  [ "${ANSWER,,}" = "$CONFIRM_PHRASE" ] || die "stopped; nothing was changed"
}

# ─── doing it ────────────────────────────────────────────────────────────

# Ollama stays on the computer: an upgrade of it still running is stopped,
# and a switch it left half done is undone before its folders go.
settle_ollama_upgrade() {
  local side=/usr/local/lib/.domovoi-ollama-upgrade
  local helper=$ROOT/usr/local/lib/domovoi-ollama-upgrade/ollama-upgrade.sh
  systemctl stop domovoi-ollama-upgrade.service >/dev/null 2>&1 || true
  [ -e "$ROOT$side/swapping" ] || return 0
  if [ -f "$helper" ] && bash "$helper" --restore; then return 0; fi
  warn "the previous Ollama could not be put back; it is kept in $side/old"
  KEEP_OLLAMA_SIDE=1
}

stop_units() {
  local u
  settle_ollama_upgrade
  for u in "${UNITS[@]}"; do
    if [ -f "$ROOT/etc/systemd/system/$u" ] || systemctl cat "$u" >/dev/null 2>&1; then
      systemctl disable --now "$u" >/dev/null 2>&1 || systemctl stop "$u" >/dev/null 2>&1 || warn "could not stop $u"
      say "stopped $u"
    fi
  done
}

stop_containers() {
  local c
  for c in $(containers); do
    if [ "$MODE" = everything ]; then
      as_svc docker rm -f "$c" >/dev/null 2>&1 || warn "could not remove the container $c"
      say "removed the container $c"
    else
      # Stopped, not removed: a stopped container with restart
      # unless-stopped stays stopped across reboots.
      as_svc docker stop "$c" >/dev/null 2>&1 || warn "could not stop the container $c"
      say "stopped the container $c"
    fi
  done
}

remove_volumes() {
  local v
  for v in $(volumes); do
    as_svc docker volume rm "$v" >/dev/null 2>&1 || warn "could not remove the Docker volume $v"
    say "deleted the Docker volume $v"
  done
}

# The compose project's networks, emptied by stop_containers. Only while no
# other house is labelled on this Docker (another house's compose project
# may share the name), never domovoi-fh, and Docker itself refuses a network
# something is still attached to.
remove_networks() {
  local n
  command -v docker >/dev/null 2>&1 || return 0
  [ "$OTHER_HOUSE" = 0 ] || return 0
  for n in $(as_svc docker network ls --filter label=com.docker.compose.project=domovoi --format '{{.Name}}' 2>/dev/null); do
    n=${n%$'\r'}
    case $n in ''|domovoi-fh|domovoi-fh[-_]*) continue ;; esac
    if as_svc docker network rm "$n" >/dev/null 2>&1; then
      say "removed the Docker network $n"
    else
      warn "could not remove the Docker network $n (something may still use it)"
    fi
  done
}

remove_path() {
  local p=$1
  [ -e "$ROOT$p" ] || [ -L "$ROOT$p" ] || return 0
  rm -rf --one-file-system -- "$ROOT$p"
  say "removed $p"
}

remove_integration() {
  local u p
  for u in "${UNITS[@]}"; do
    remove_path "/etc/systemd/system/$u"
    remove_path "/etc/systemd/system/$u.d"
  done
  for p in "${INTEGRATION_FILES[@]}" "${INTEGRATION_DIRS[@]}"; do
    if [ "${KEEP_OLLAMA_SIDE:-0}" = 1 ] && [ "$p" = /usr/local/lib/.domovoi-ollama-upgrade ]; then continue; fi
    remove_path "$p"
  done
  systemctl daemon-reload >/dev/null 2>&1 || true
}

remove_data() {
  local p
  remove_volumes
  remove_networks
  if [ -n "$SVC_HOME" ]; then remove_path "$SVC_HOME/.domovoi"; fi
  # The program folder, only if it is one (a checkout with provision.sh).
  if [ -f "$ROOT$CHECKOUT/scripts/linux/provision.sh" ]; then
    remove_path "$CHECKOUT"
  elif [ -e "$ROOT$CHECKOUT" ]; then
    warn "$CHECKOUT doesn't look like Domovoi's program folder (no scripts/linux/provision.sh); left as it is"
  fi
  for p in "${RECORD_PATHS[@]}"; do remove_path "$p"; done
}

closing() {
  local id fp
  say ""
  if [ "$MODE" = keep ]; then
    id=$(identity_file)
    fp=""
    if [ -n "$id" ] && [ -f "$ROOT$id" ]; then fp=$(fingerprint "$ROOT$id"); fi
    say "Domovoi is uninstalled and its data was kept."
    if [ -n "$fp" ]; then
      say "  The server's identity $fp is still in $id."
    fi
    say "  The database is in Docker's volumes; the settings in $CHECKOUT/domovoi/.env and ${SVC_HOME:-~$SVC_USER}/.domovoi."
    say "To install again with all of it: run the same install command as before"
    say "(docs/LINUX_HOST.md, Install). To delete the kept data later:"
    say "  V=$CHECKOUT/scripts/linux/update-verifier.sh   # the update unit's own verifier is gone now"
    say "  COPY=\$(sudo DOMOVOI_REPO_DIR=$CHECKOUT bash \"\$V\" export /run/domovoi-update-install)"
    say "  sudo bash \"\$COPY/scripts/linux/uninstall.sh\" --remove-everything"
  else
    say "Domovoi is uninstalled and its data deleted."
  fi
  say "Left on this computer on purpose: your media folders, Docker, Ollama and its models"
  say "(sudo systemctl disable --now ollama; sudo rm -rf /usr/local/bin/ollama /usr/share/ollama),"
  say "and the user $SVC_USER (sudo userdel -r $SVC_USER)."
}

main() {
  harness_setup
  parse_args "$@"
  open_tty
  check_system
  choose_mode
  plan
  confirm
  if [ "$DRY" = 1 ]; then
    say ""
    say "Dry run finished: nothing was changed."
    return 0
  fi
  say ""
  stop_units
  stop_containers
  remove_integration
  if [ "$MODE" = everything ]; then remove_data; fi
  closing
}

main "$@"; exit $?
