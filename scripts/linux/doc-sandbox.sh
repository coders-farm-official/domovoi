#!/usr/bin/env bash
# doc-sandbox.sh: the locked-down document worker (DOC-2; docs/LINUX_HOST.md,
# "The document worker"). Installs domovoi-docworker.socket and its template
# service, rewritten for this box's paths and service user, and checks as
# that user that real jobs of every kind go through, over a socket of the
# check's own. provision.sh and apply-update.sh both run it, as root.
#
#   doc-sandbox.sh install --repo DIR --venv DIR --user NAME
#   doc-sandbox.sh remove
#   doc-sandbox.sh render UNIT --repo DIR --venv DIR --user NAME
#
# install exits 0 when the jobs went through, and leaves the root-owned
# marker that makes the core and dashboard use nothing else
# (domovoi/doc_sandbox). When they can't on this system it takes the marker
# away, turns the socket off (documents are then read by the service user, as
# before) and exits 3. When an earlier worker can't be stopped, nothing was
# proven either way: with a marker it stays and it exits 4; without one the
# socket stays off and it exits 3. The reason is the last line. On success
# the last line is "installed", "in place", or "shared" when the jobs only
# went through without being kept apart from each other.
set -u

SOCKET=domovoi-docworker.socket
TEMPLATE=domovoi-docworker@.service
CHECK_SOCKET=domovoi-docworker-check.socket
CHECK_TEMPLATE=domovoi-docworker-check@.service
CHECK_PATH=/run/domovoi-docworker-check.sock
# While it is there a job waits for the check instead of failing
# (domovoi/doc_sandbox, CHECKING_PATH).
CHECKING=/run/domovoi-docworker.checking
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
UNITS=/etc/systemd/system
REPO="" VENV="" SVC=""
NO_PIDS=0
OWN_USER=-1
FAIL_OFF=0
RETRY_PAUSE=5

die() {
  if [ "$FAIL_OFF" = 1 ]; then turn_off; fi
  printf '%s\n' "$*"
  exit 3
}

systemd_version() {
  systemctl --version 2>/dev/null | sed -n '1s/^systemd \([0-9][0-9]*\).*/\1/p'
}

# render UNIT: the shipped unit with this box's paths and user. The venv
# before the checkout: it may be inside it. Below systemd 257 (no
# PrivatePIDs=) each instance gets a user of its own, named after its
# connection; 257's instance names are too long for a user name.
render() {
  local group version
  if [ "$OWN_USER" = -1 ]; then
    version=${DOC_SANDBOX_SYSTEMD:-$(systemd_version)}
    if [ -n "$version" ] && [ "$version" -lt 257 ]; then OWN_USER=1; else OWN_USER=0; fi
  fi
  group=$(id -gn "$SVC" 2>/dev/null) || group=$SVC
  sed -e "s|/opt/domovoi/\.venv|@VENV@|g" -e "s|/opt/domovoi|$REPO|g" -e "s|@VENV@|$VENV|g" \
      -e "s|^SocketUser=domovoi\$|SocketUser=$SVC|" \
      -e "s|^SupplementaryGroups=domovoi\$|SupplementaryGroups=$group|" "$HERE/units/$1" \
    | if [ "$NO_PIDS" = 1 ]; then sed -e '/^PrivatePIDs=/d'; else cat; fi \
    | if [ "$OWN_USER" = 1 ]; then sed -e 's/^DynamicUser=yes$/DynamicUser=yes\nUser=dj-%i/'; else cat; fi
}

as_svc() {
  if [ "$(id -u)" = 0 ] && [ "$SVC" != root ]; then runuser -u "$SVC" -- "$@"; else "$@"; fi
}

# Every running worker instance, stopped with all its processes: one left
# over could interfere with the check, and after turning off must not stay.
stop_instances() {
  systemctl stop 'domovoi-docworker@*.service' 'domovoi-docworker-check@*.service' >/dev/null 2>&1 || true
  [ -z "$(systemctl list-units --no-legend --plain --state=active,activating,deactivating,reloading \
      'domovoi-docworker@*' 'domovoi-docworker-check@*' 2>/dev/null)" ]
}

# The socket units remove their own socket files when stopped (RemoveOnStop=).
turn_off() {
  rm -f /etc/domovoi/doc-sandbox.required
  systemctl disable --now "$SOCKET" >/dev/null 2>&1 || true
  systemctl stop "$CHECK_SOCKET" >/dev/null 2>&1 || true
  stop_instances || true
}

# Nothing was proven either way: the lock stays as it was.
fighting() {
  systemctl stop "$CHECK_SOCKET" >/dev/null 2>&1 || true
  if [ -f /etc/domovoi/doc-sandbox.required ]; then
    systemctl enable --now "$SOCKET" >/dev/null 2>&1 || true
    printf '%s\n' "an earlier document worker could not be stopped, so the lock was not checked again; restart Domovoi once more"
    exit 4
  fi
  die "an earlier document worker could not be stopped, so the locked-down account was not set up; restart Domovoi once more"
}

# put UNIT TEXT: the unit file, replaced in one step when it differs. A
# failed write leaves a .new file that systemd ignores and the next run
# overwrites.
put() {
  local have
  have=$(cat "$UNITS/$1" 2>/dev/null) || have=""
  [ "$2" != "$have" ] || return 0
  printf '%s\n' "$2" >"$UNITS/$1.new" && chmod 0644 "$UNITS/$1.new" \
    && mv -f "$UNITS/$1.new" "$UNITS/$1" || { WHY="$1 could not be written"; return 1; }
  CHANGED=1
}

# Writes the units and runs real jobs through the check's own socket, which
# nothing else connects to. Sets WHY; returns 0 when they all went through.
try_units() {
  local socket_text unit_text rc=0
  socket_text=$(render "$SOCKET") && unit_text=$(render "$TEMPLATE") && [ -n "$socket_text" ] \
    && [ -n "$unit_text" ] || die "the units could not be written"
  put "$SOCKET" "$socket_text" && put "$TEMPLATE" "$unit_text" || return 1
  put "$CHECK_SOCKET" "${socket_text//\/run\/domovoi-docworker.sock/$CHECK_PATH}" \
    && put "$CHECK_TEMPLATE" "$unit_text" || return 1
  systemctl daemon-reload || { WHY="systemd did not reload"; return 1; }
  : >"$CHECKING" && chmod 0644 "$CHECKING"
  # Stopped for the check (a changed socket unit is only read by a socket
  # started again).
  systemctl stop "$SOCKET" "$CHECK_SOCKET" >/dev/null 2>&1 || true
  stop_instances || fighting
  systemctl reset-failed "$SOCKET" "$CHECK_SOCKET" >/dev/null 2>&1 || true
  if ! systemctl start "$CHECK_SOCKET" >/dev/null 2>&1; then
    WHY="$CHECK_SOCKET could not be started"
    return 1
  fi
  WHY=$(cd "$REPO" && as_svc timeout 120 env "DOMOVOI_DOCWORKER_SOCKET=$CHECK_PATH" \
      "$VENV/bin/python" -m domovoi.doc_sandbox 2>/dev/null) || rc=$?
  systemctl stop "$CHECK_SOCKET" >/dev/null 2>&1 || true
  stop_instances || fighting
  if [ "$rc" = 0 ]; then
    systemctl enable --now "$SOCKET" >/dev/null 2>&1 && return 0
    WHY="$SOCKET could not be started"
  fi
  return 1
}

# One failure can be a busy or full moment: tried again before giving up.
try_thrice() {
  local i
  for i in 1 2 3; do
    try_units && return 0
    [ "$i" = 3 ] || sleep "$RETRY_PAUSE"
  done
  return 1
}

install_units() {
  local shared=0
  CHANGED=0 WHY=""
  trap 'rm -f /run/domovoi-docworker.checking' EXIT
  FAIL_OFF=1
  [ -x "$VENV/bin/python" ] || die "there is no Python in $VENV"
  [ -f "$REPO/domovoi/doc_sandbox/serve.py" ] || die "this code has no document worker"
  render "$TEMPLATE" >/dev/null  # sets OWN_USER in this shell
  if ! try_thrice; then
    # A system that can't give each job its own process numbers (or user)
    # still gets the rest of the lock.
    NO_PIDS=1
    OWN_USER=0
    if ! try_units; then
      mkdir -p /etc/domovoi && : >/etc/domovoi/doc-sandbox.unsupported
      die "it did not work on this system: ${WHY:-the check could not run}"
    fi
    shared=1
  fi
  rm -f /etc/domovoi/doc-sandbox.unsupported
  # Rewritten each time: failures noted before this moment no longer count.
  mkdir -p /etc/domovoi && : >/etc/domovoi/doc-sandbox.required \
    && chmod 0644 /etc/domovoi/doc-sandbox.required || die "/etc/domovoi could not be written"
  if [ "$shared" = 1 ]; then echo "shared"
  elif [ "$CHANGED" = 1 ]; then echo "installed"
  else echo "in place"; fi
}

remove_units() {
  turn_off
  rm -f /etc/systemd/system/domovoi-docworker.socket /etc/systemd/system/domovoi-docworker@.service
  rm -f /etc/systemd/system/domovoi-docworker-check.socket /etc/systemd/system/domovoi-docworker-check@.service
  rm -f /etc/domovoi/doc-sandbox.unsupported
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
