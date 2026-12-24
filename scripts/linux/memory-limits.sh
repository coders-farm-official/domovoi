#!/usr/bin/env bash
# memory-limits.sh: a house must never be able to take the whole computer
# down (docs/LINUX_HOST.md, "Memory limits"). provision.sh and apply-update.sh
# both run it, as root.
#
#   memory-limits.sh apply  [--units DIR] [--proc DIR]
#   memory-limits.sh check  [--units DIR] [--proc DIR]
#   memory-limits.sh render [--units DIR] [--proc DIR]
#   memory-limits.sh remove [--units DIR]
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
# Ollama's drop-in only goes in when its unit is Domovoi's own.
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
# dashboard move into the slice at their next restart.
set -u

UNITS=/etc/systemd/system
PROC=/proc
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
    domovoi-core.service) printf 'OOMScoreAdjust=300\nRestartSteps=5\nRestartMaxDelaySec=30\n' ;;
    domovoi-web.service) printf 'OOMScoreAdjust=100\nRestartSteps=5\nRestartMaxDelaySec=30\n' ;;
  esac
}

# Is UNIT ours to limit? An Ollama the household set up itself is theirs.
applies() {
  [ "$1" != ollama.service ] || grep -qx 'ExecStart=/usr/local/bin/ollama serve' "$UNITS/ollama.service" 2>/dev/null
}

# same FILE TEXT
same() { [ -f "$1" ] && [ "$(cat "$1" 2>/dev/null)" = "$2" ]; }

# put FILE TEXT: written in one step when it differs.
put() {
  same "$1" "$2" && return 1
  if ! { mkdir -p "${1%/*}" && printf '%s\n' "$2" >"$1.new" && chmod 0644 "$1.new" && mv -f "$1.new" "$1"; }; then
    rm -f "$1.new"
    printf '%s\n' "$1 could not be written, so Domovoi's memory use is not limited"
    exit 3
  fi
  return 0
}

reload() { command -v systemctl >/dev/null 2>&1 && systemctl daemon-reload >/dev/null 2>&1; }

do_apply() {
  local u changed=0 ollama=0
  put "$UNITS/$SLICE" "$(slice_text)" && changed=1
  for u in "${ALL_UNITS[@]}"; do
    applies "$u" || continue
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
  # try-restart: only an Ollama that is running. A failure is not ours to
  # report here: the unit restarts by itself.
  [ "$ollama" = 0 ] || systemctl try-restart ollama.service >/dev/null 2>&1 || true
  echo installed
}

do_check() {
  local u
  same "$UNITS/$SLICE" "$(slice_text)" || return 1
  for u in "${ALL_UNITS[@]}"; do
    applies "$u" || continue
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
  local u removed=0
  if [ -e "$UNITS/$SLICE" ]; then rm -f "$UNITS/$SLICE"; removed=1; fi
  for u in "${ALL_UNITS[@]}"; do
    if [ -e "$UNITS/$u.d/$DROPIN" ]; then
      rm -f "$UNITS/$u.d/$DROPIN"
      rmdir "$UNITS/$u.d" 2>/dev/null || true
      removed=1
    fi
  done
  if [ "$removed" = 1 ]; then reload || true; echo removed; else echo "in place"; fi
}

main() {
  local action=${1:-}
  [ $# -gt 0 ] && shift
  while [ $# -gt 1 ]; do
    case $1 in
      --units) UNITS=$2 ;;
      --proc) PROC=$2 ;;
      *) echo "unknown option $1"; return 2 ;;
    esac
    shift 2
  done
  case $action in
    apply) do_apply ;;
    check) do_check ;;
    render) do_render ;;
    remove) do_remove ;;
    *) echo "usage: memory-limits.sh apply|check|render|remove"; return 2 ;;
  esac
}

main "$@"
