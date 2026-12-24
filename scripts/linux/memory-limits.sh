#!/usr/bin/env bash
# memory-limits.sh: a house must never be able to take the whole computer
# down (docs/LINUX_HOST.md, "Memory limits"). provision.sh and apply-update.sh
# both run it, as root.
#
#   memory-limits.sh apply  [--units DIR] [--proc DIR] [--cgroup DIR] [--ollama-url URL]
#   memory-limits.sh check  (the same options)
#   memory-limits.sh render (the same options)
#   memory-limits.sh remove [--units DIR] [--cgroup DIR]
#
# --ollama-url is domovoi/.env's OLLAMA_URL (nothing: the core's default,
# this computer on port 11434).
#
# What it writes, all in DIR (/etc/systemd/system):
#   * domovoi.slice: one memory limit for the house's services together,
#     sized from this computer's memory, so what is left over stays for the
#     system and the desktop;
#   * a drop-in (<unit>.d/60-domovoi-memory.conf) for Ollama, the core, the
#     dashboard and the document workers: which slice, who the kernel ends
#     first when memory runs out (Ollama, then document jobs, then the core,
#     then the dashboard; sshd and the desktop after all of them), and a
#     restart delay that grows while a service keeps failing.
# Which Ollama (the core's OLLAMA_URL decides):
#   * this computer, port 11434, and ollama.service runs
#     /usr/local/bin/ollama serve: the one Domovoi uses as its own. It gets
#     the drop-in.
#   * this computer, but run another way (a distro or snap package, another
#     port): Domovoi does not touch it; instead the core and dashboard get
#     score 0, so the kernel ends the biggest (the model) and not the core.
#   * another computer: no local Ollama is touched, stock unit or not.
# A name is looked up; one that doesn't resolve counts as "run another way"
# (nothing touched, and the core is not ranked above a local model).
# A drop-in that no longer applies is taken out and Ollama restarted.
#
# The limit: MemTotal less a reserve of one eighth of it, at least 2 GB, at
# most 4 GB (never more than a quarter); swap for the house: half of
# MemTotal, at most 4 GB (Ubuntu's usual swap file). Inside a virtual machine that its host already
# caps (WSL, the Mac's Lima VM) there is no limit, only the order and the
# delays: the computer is safe there already, and a second, tighter cap
# would only take memory away from the house.
#
# apply prints "installed" (something changed), "in place", or why it could
# not, and exits 3 then. It reloads systemd after a change and restarts
# Ollama when Ollama's drop-in changed and it is running. The core and the
# dashboard move into the slice at their next restart. remove does the same
# the other way, and also writes "max" to the live slice's memory.max and
# memory.swap.max (the kernel's "no limit"), so nothing waits for a reboot.
set -u

UNITS=/etc/systemd/system
PROC=/proc
CGROUP=/sys/fs/cgroup
OLLAMA_URL_GIVEN=""
SLICE=domovoi.slice
DROPIN=60-domovoi-memory.conf
# Only these may have a drop-in of ours.
ALL_UNITS=(ollama.service domovoi-core.service domovoi-web.service domovoi-docworker@.service)

mem_total_mib() {
  awk '/^MemTotal:/ {printf "%d", $2 / 1024}' "$PROC/meminfo" 2>/dev/null
}

# A VM the host caps already: WSL, or the Mac's (provision.sh --vm-guard).
capped_vm() {
  local f k
  for f in "$PROC/sys/kernel/osrelease" "$PROC/version"; do
    k=$(cat "$f" 2>/dev/null) || continue
    case ${k,,} in *microsoft*) return 0 ;; esac
  done
  [ -f "$UNITS/domovoi-vm-guard.service" ]
}

# limit_mib TOTAL: prints "MAX SWAP" in MiB; nothing for a computer too
# small (or a memory size that can't be read) to set a limit from.
limit_mib() {
  local total=$1 reserve swap
  [[ "$total" =~ ^[0-9]+$ ]] && [ "$total" -ge 3000 ] || return 1
  reserve=$((total / 8))
  [ "$reserve" -ge 2048 ] || reserve=2048
  [ "$reserve" -le 4096 ] || reserve=4096
  [ "$reserve" -le $((total / 4)) ] || reserve=$((total / 4))
  swap=$((total / 2))
  [ "$swap" -le 4096 ] || swap=4096
  printf '%s %s\n' "$((total - reserve))" "$swap"
}

slice_text() {
  local limits
  cat <<'EOF'
# Written by scripts/linux/memory-limits.sh (docs/LINUX_HOST.md, "Memory
# limits"). Change it with a later drop-in, such as
# domovoi.slice.d/90-local.conf: every update writes this file again.
[Unit]
Description=Domovoi (memory limit)

[Slice]
MemoryAccounting=yes
EOF
  if capped_vm; then
    echo "# No limit: this virtual machine's host already caps it."
  elif limits=$(limit_mib "$(mem_total_mib)"); then
    echo "MemoryMax=${limits% *}M"
    echo "MemorySwapMax=${limits#* }M"
  else
    echo "# No limit: too little memory, or its size can't be read."
  fi
}

# Is ADDRESS one of this computer's own?
own_address() {
  local a
  case $1 in localhost|*.localhost|127.*|::1|0.0.0.0|::) return 0 ;; esac
  for a in $(hostname -I 2>/dev/null); do
    [ "$1" != "${a,,}" ] || return 0
  done
  return 1
}

# Is HOST this computer? 0 yes, 1 another computer, 2 can't tell (a name
# that doesn't resolve now).
this_host() {
  local h=$1 a found=1
  if [ -z "$h" ] || own_address "$h"; then return 0; fi
  a=$(hostname 2>/dev/null) || a=""
  a=${a,,}
  if [ -n "$a" ] && { [ "$h" = "$a" ] || [ "$h" = "$a.local" ]; }; then return 0; fi
  # An address as it stands (IPv4, or anything with a colon).
  if [[ $h =~ ^[0-9.]+$ ]] || [[ $h == *:* ]]; then return 1; fi
  # A name (house.lan, a VPN name): what it resolves to.
  while read -r a _; do
    [ -n "$a" ] || continue
    found=0
    own_address "${a,,}" && return 0
  done < <(timeout 5 getent ahosts "$h" 2>/dev/null)
  if [ "$found" = 0 ]; then return 1; fi
  return 2
}

# Where the core's Ollama is: "own" (Domovoi's ollama.service), "other"
# (on this computer, run some other way) or "remote".
ollama_kind() {
  local url=${OLLAMA_URL_GIVEN,,} scheme="" host port=""
  case $url in *://*) scheme=${url%%://*}; url=${url#*://} ;; esac
  url=${url%%/*}
  url=${url##*@}
  case $url in
    \[*\]*) host=${url#[}; host=${host%%]*}
      case $url in *]:*) port=${url##*]:} ;; esac ;;
    *:*:*) host=$url ;;
    *:*) host=${url%:*}; port=${url##*:} ;;
    *) host=$url ;;
  esac
  if [ -z "$port" ]; then
    case $scheme in http) port=80 ;; https) port=443 ;; *) port=11434 ;; esac
  fi
  local here=0
  this_host "$host" || here=$?
  if [ "$here" = 1 ]; then echo remote; return; fi
  if [ "$here" = 0 ] && [ "$port" = 11434 ] \
    && grep -qx 'ExecStart=/usr/local/bin/ollama serve' "$UNITS/ollama.service" 2>/dev/null; then
    echo own
  else
    echo other
  fi
}

# dropin_text UNIT
dropin_text() {
  printf '# Written by scripts/linux/memory-limits.sh (docs/LINUX_HOST.md, "Memory limits").\n'
  printf '[Service]\nSlice=%s\n' "$SLICE"
  case $1 in
    # OOMPolicy=continue: the model's runner is ended alone, the server
    # stays up (no restart loop). The delay grows while it keeps failing.
    ollama.service)
      printf 'OOMScoreAdjust=800\nOOMPolicy=continue\nRestartSteps=5\nRestartMaxDelaySec=60\n' ;;
    domovoi-docworker@.service) printf 'OOMScoreAdjust=500\n' ;;
    domovoi-core.service) printf 'OOMScoreAdjust=%s\nRestartSteps=5\nRestartMaxDelaySec=30\n' "$(score 300)" ;;
    domovoi-web.service) printf 'OOMScoreAdjust=%s\nRestartSteps=5\nRestartMaxDelaySec=30\n' "$(score 100)" ;;
  esac
}

# score N: the core's and dashboard's score. 0 beside a local Ollama we
# can't put ahead of them: then size decides, and the model is the biggest.
score() { if [ "$KIND" = other ]; then echo 0; else echo "$1"; fi; }

# Is UNIT ours to limit? Ollama only when it is the one Domovoi uses.
applies() { [ "$1" != ollama.service ] || [ "$KIND" = own ]; }

# same FILE TEXT
same() { [ -f "$1" ] && [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }

sync_path() { sync "$1" 2>/dev/null || sync; }

# put FILE TEXT: written in one step when it differs.
put() {
  same "$1" "$2" && return 1
  # Synced before the rename and after: an empty unit file left by a power
  # cut would be a masked unit, and the services in it would not start.
  if ! { mkdir -p "${1%/*}" && printf '%s\n' "$2" >"$1.new" && chmod 0644 "$1.new" && sync_path "$1.new" \
      && mv -f "$1.new" "$1" && sync_path "${1%/*}"; }; then
    rm -f "$1.new"
    printf '%s\n' "$1 could not be written, so Domovoi's memory use is not limited"
    exit 3
  fi
  return 0
}

reload() { command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >/dev/null 2>&1; }
restart_ollama() { systemctl try-restart ollama.service >/dev/null 2>&1 || true; }

# The live slice, unlimited at once; never over a limit the household set
# in a drop-in of its own (domovoi.slice.d).
unlimit_live() {
  local pair f
  for pair in memory.max:MemoryMax memory.swap.max:MemorySwapMax; do
    ! grep -qs "^${pair#*:}=" "$UNITS/$SLICE.d/"*.conf || continue
    f=$CGROUP/$SLICE/${pair%:*}
    [ ! -f "$f" ] || echo max >"$f" 2>/dev/null || true
  done
}

# drop_dropin UNIT: our drop-in out, its folder too when empty. 1: none.
drop_dropin() {
  [ -e "$UNITS/$1.d/$DROPIN" ] || return 1
  rm -f "$UNITS/$1.d/$DROPIN"
  rmdir "$UNITS/$1.d" 2>/dev/null || true
}

do_apply() {
  local u changed=0 ollama=0
  put "$UNITS/$SLICE" "$(slice_text)" && changed=1
  for u in "${ALL_UNITS[@]}"; do
    if ! applies "$u"; then
      if drop_dropin "$u"; then changed=1; ollama=1; fi
      continue
    fi
    if put "$UNITS/$u.d/$DROPIN" "$(dropin_text "$u")"; then
      changed=1
      [ "$u" != ollama.service ] || ollama=1
    fi
  done
  if [ "$changed" = 0 ]; then echo "in place"; return 0; fi
  if ! reload; then
    echo "the files are written but systemd did not reload: they apply after the next boot"
    return 3
  fi
  grep -q '^MemoryMax=' "$UNITS/$SLICE" 2>/dev/null || unlimit_live
  # try-restart: only an Ollama that is running. A failure is not ours to
  # report here: the unit restarts by itself.
  [ "$ollama" = 0 ] || restart_ollama
  echo installed
}

do_check() {
  local u
  same "$UNITS/$SLICE" "$(slice_text)" || return 1
  for u in "${ALL_UNITS[@]}"; do
    if ! applies "$u"; then
      [ ! -e "$UNITS/$u.d/$DROPIN" ] || return 1
      continue
    fi
    same "$UNITS/$u.d/$DROPIN" "$(dropin_text "$u")" || return 1
  done
}

do_render() {
  local u
  slice_text
  for u in "${ALL_UNITS[@]}"; do
    applies "$u" || continue
    echo "# $u.d/$DROPIN"
    dropin_text "$u"
  done
}

do_remove() {
  local u removed=0 ollama=0
  if [ -e "$UNITS/$SLICE" ]; then rm -f "$UNITS/$SLICE"; removed=1; fi
  for u in "${ALL_UNITS[@]}"; do
    if drop_dropin "$u"; then
      removed=1
      [ "$u" != ollama.service ] || ollama=1
    fi
  done
  if [ "$removed" = 0 ]; then echo "in place"; return 0; fi
  reload || true
  unlimit_live
  [ "$ollama" = 0 ] || restart_ollama
  echo removed
}

main() {
  local action=${1:-}
  [ $# -gt 0 ] && shift
  while [ $# -gt 1 ]; do
    case $1 in
      --units) UNITS=$2 ;;
      --proc) PROC=$2 ;;
      --cgroup) CGROUP=$2 ;;
      --ollama-url) OLLAMA_URL_GIVEN=$2 ;;
      *) echo "unknown option $1"; return 2 ;;
    esac
    shift 2
  done
  KIND=$(ollama_kind)
  case $action in
    apply) do_apply ;;
    check) do_check ;;
    render) do_render ;;
    remove) do_remove ;;
    *) echo "usage: memory-limits.sh apply|check|render|remove"; return 2 ;;
  esac
}

main "$@"
