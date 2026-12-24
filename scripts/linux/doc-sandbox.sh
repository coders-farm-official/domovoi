#!/usr/bin/env bash
# doc-sandbox.sh: the locked-down document worker (DOC-2; docs/LINUX_HOST.md,
# "The document worker"). Installs domovoi-docworker.socket and its template
# service, rewritten for this box's paths and service user, starts the
# socket, and checks as that user that a job is really taken. provision.sh
# and apply-update.sh both run it, as root.
#
#   doc-sandbox.sh install --repo DIR --venv DIR --user NAME
#   doc-sandbox.sh remove
#   doc-sandbox.sh render UNIT --repo DIR --venv DIR --user NAME
#
# install exits 0 when the worker is in place and answered, and leaves the
# root-owned marker that makes the core and dashboard use nothing else
# (domovoi/doc_sandbox). Otherwise it takes the marker away, turns the socket
# off (documents are then read by the service user, as before) and exits 3
# with the reason on the last line.
set -u

SOCKET=domovoi-docworker.socket
TEMPLATE=domovoi-docworker@.service
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
UNITS=/etc/systemd/system
REPO="" VENV="" SVC=""
NO_PIDS=0
FAIL_OFF=0

die() {
  if [ "$FAIL_OFF" = 1 ]; then turn_off; fi
  printf '%s\n' "$*"
  exit 3
}

# render UNIT: the shipped unit with this box's paths and user. The venv
# before the checkout: it may be inside it.
render() {
  local group
  group=$(id -gn "$SVC" 2>/dev/null) || group=$SVC
  sed -e "s|/opt/domovoi/\.venv|@VENV@|g" -e "s|/opt/domovoi|$REPO|g" -e "s|@VENV@|$VENV|g" \
      -e "s|^SocketUser=domovoi\$|SocketUser=$SVC|" \
      -e "s|^SupplementaryGroups=domovoi\$|SupplementaryGroups=$group|" "$HERE/units/$1" \
    | if [ "$NO_PIDS" = 1 ]; then sed -e '/^PrivatePIDs=/d'; else cat; fi
}

as_svc() {
  if [ "$(id -u)" = 0 ] && [ "$SVC" != root ]; then runuser -u "$SVC" -- "$@"; else "$@"; fi
}

# The socket unit removes its own socket file when stopped (RemoveOnStop=).
turn_off() {
  rm -f /etc/domovoi/doc-sandbox.required
  systemctl disable --now "$SOCKET" >/dev/null 2>&1 || true
}

# Writes the units, starts the socket and sends one job through. Sets CHANGED
# and WHY; returns 0 when the job went through.
try_units() {
  local u text have
  for u in "$SOCKET" "$TEMPLATE"; do
    text=$(render "$u") && [ -n "$text" ] || die "$u could not be written"
    have=$(cat "$UNITS/$u" 2>/dev/null) || have=""
    [ "$text" != "$have" ] || continue
    # Replaced in one step. A failed write leaves a .new file that systemd
    # ignores and the next run overwrites.
    printf '%s\n' "$text" >"$UNITS/$u.new" && chmod 0644 "$UNITS/$u.new" \
      && mv -f "$UNITS/$u.new" "$UNITS/$u" || die "$u could not be written"
    CHANGED=1
  done
  systemctl daemon-reload || die "systemd did not reload"
  # A changed socket unit is only read by a socket started again.
  if [ "$CHANGED" = 1 ]; then systemctl stop "$SOCKET" >/dev/null 2>&1 || true; fi
  systemctl reset-failed "$SOCKET" >/dev/null 2>&1 || true
  systemctl enable --now "$SOCKET" >/dev/null 2>&1 || die "$SOCKET could not be started"
  WHY=$(cd "$REPO" && as_svc "$VENV/bin/python" -m domovoi.doc_sandbox 2>/dev/null)
}

install_units() {
  CHANGED=0 WHY=""
  FAIL_OFF=1
  [ -x "$VENV/bin/python" ] || die "there is no Python in $VENV"
  [ -f "$REPO/domovoi/doc_sandbox/serve.py" ] || die "this code has no document worker"
  if ! try_units; then
    # A system that can't give each job its own process numbers still gets
    # the rest of the lock.
    NO_PIDS=1
    try_units || die "it did not work on this system: ${WHY:-the check could not run}"
  fi
  mkdir -p /etc/domovoi && : >/etc/domovoi/doc-sandbox.required \
    && chmod 0644 /etc/domovoi/doc-sandbox.required || die "/etc/domovoi could not be written"
  if [ "$CHANGED" = 1 ]; then echo "installed"; else echo "in place"; fi
}

remove_units() {
  turn_off
  rm -f /etc/systemd/system/domovoi-docworker.socket /etc/systemd/system/domovoi-docworker@.service
  systemctl daemon-reload >/dev/null 2>&1 || true
}

main() {
  local action=${1:-} unit="" v
  [ $# -gt 0 ] && shift
  if [ "$action" = remove ]; then remove_units; return 0; fi
  if [ "$action" = render ]; then unit=${1:-}; shift; fi
  while [ $# -gt 1 ]; do
    case $1 in
      --repo) REPO=$2 ;;
      --venv) VENV=$2 ;;
      --user) SVC=$2 ;;
      *) die "unknown option $1" ;;
    esac
    shift 2
  done
  for v in "$REPO" "$VENV" "$SVC"; do
    case $v in
      ''|*[!A-Za-z0-9_./-]*) die "the checkout, venv or user name has characters a unit file can't hold" ;;
    esac
  done
  case $action in
    render) render "$unit" ;;
    install) install_units ;;
    *) die "usage: doc-sandbox.sh install|remove|render" ;;
  esac
}

main "$@"
