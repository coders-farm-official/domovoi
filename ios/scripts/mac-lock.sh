#!/usr/bin/env bash
# mac-lock.sh — the one lock every session takes before heavy work on the
# Mac (Simulator runs, UI tests, big builds), so two sessions never fight
# over one Simulator or the Mac's cores.
#
# Runs ON THE MAC, in any account that shares it (the build user over SSH,
# the owner in his own account). test.sh takes it by itself; wrap anything
# else heavy in it:
#     ios/scripts/mac-lock.sh run --label "ui shots" -- ios/scripts/test.sh --app-only
#
# The lock is one file, /Users/Shared/.domovoi-mac-busy, taken with an
# exclusive create (bash noclobber, O_EXCL), so it interoperates with the
# older private lock scripts that used the same file and the same trick.
#
# Sharing it between accounts: /Users/Shared is world-writable with the
# sticky bit (drwxrwxrwt), so any account can create the file but only the
# account that created it can delete or rename it. So:
#   - the file is created mode 0666 (umask 000 for that one write), which
#     lets every account read it and, when it is stale, write over it;
#   - an account that takes over another account's stale lock writes its own
#     record into the same file, and at release, unable to delete it, leaves
#     a "state=free" record, which the next run of any account takes at once;
#   - takeovers and releases are serialised by a kernel lock (lockf(1), BSD
#     flock) on /Users/Shared/.domovoi-mac-busy.guard, which the kernel drops
#     when its holder dies, so the guard itself can never go stale.
# Nothing in macOS's settings is changed for any of this.
set -uo pipefail

LOCK="${DOMOVOI_MAC_LOCK:-/Users/Shared/.domovoi-mac-busy}"
GUARD="$LOCK.guard"
EVENTS="$LOCK.log"
TAG="domovoi-mac-lock 1"
EX_TIMEOUT=99
EX_CANTLOCK=98
EX_USAGE=64

me="mac-lock.sh"
say() { printf '%s: %s\n' "$me" "$*" >&2; }
die() { say "$*"; exit "$EX_USAGE"; }

usage() {
	cat <<'USAGE'
usage: mac-lock.sh run [--label LABEL] [--wait SECONDS] [--max-age SECONDS]
                       [--poll SECONDS] -- COMMAND [ARG ...]
       mac-lock.sh status
       mac-lock.sh clear --stale-only | --force
       mac-lock.sh --help

run     Waits for the Mac lock, runs COMMAND holding it, and releases it when
        COMMAND ends or this script gets INT, TERM or HUP (COMMAND is sent
        TERM first). Exits with COMMAND's status, 99 if the wait ran out,
        98 if the lock file cannot be created, 64 on a usage error.
        The lock records pid, host, user, label and start time.
          --label LABEL     what the lock says it is for. Default: COMMAND.
          --wait SECONDS    how long to wait for it. Default: 1200.
          --max-age SECONDS a lock older than this is stale. Default: 7200.
          --poll SECONDS    how often to look again. Default: 10.
        A lock is STALE, and is taken over (and logged), when its process and
        its command are both gone from this host, when it is older than
        --max-age, or when it is a bare-label lock from the older private
        scripts (no pid to check) older than --max-age.
        Nested runs are free: COMMAND gets DOMOVOI_MAC_LOCK_HELD, and a
        mac-lock.sh run inside it that sees its own parent's lock runs at once.

status  Prints the lock and whether it is free, held or stale.
        Exit 0 free, 1 held, 2 stale.

clear --stale-only
        Removes the lock only if it is stale (or neutralises it, when another
        account owns the file). Exit 0 cleared or already free, 1 held.
clear --force
        Removes even a live lock. It does NOT stop the run that holds it; use
        it only when you know that run is gone or stuck.

Environment
  DOMOVOI_MAC_LOCK          the lock file. Default: /Users/Shared/.domovoi-mac-busy
  DOMOVOI_MAC_LOCK_WAIT     same as --wait.
  DOMOVOI_MAC_LOCK_MAX_AGE  same as --max-age.

Files next to the lock: .guard (the kernel lock that serialises takeovers;
never delete it while a run is waiting) and .log (one line per takeover,
clear or time-out).
USAGE
}

now() { date +%s; }
this_host() { hostname 2>/dev/null || uname -n; }
iso_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }
# The start time of a process, or nothing if there is none. ps sees every
# account's processes (kill -0 does not: it fails with EPERM for another
# account's live process), and comparing start times catches a reused pid.
proc_start() {
	case "${1:-}" in ''|*[!0-9]*) return 0 ;; esac
	ps -o lstart= -p "$1" 2>/dev/null | sed 's/^ *//;s/ *$//'
}

log_event() {
	( umask 000; printf '%s %s@%s pid %s: %s\n' "$(iso_now)" "$(id -un)" "$(this_host)" "$$" "$*" >> "$EVENTS" ) 2>/dev/null || true
}

# ---- reading the lock --------------------------------------------------------

L_EXISTS=0 L_STATE="" L_REASON="" L_CONTENT="" L_AGE=0 L_TOKEN="" L_LABEL="" L_DESC=""

field() { printf '%s\n' "$L_CONTENT" | sed -n "s/^$1=//p" | head -n 1; }

# Sets L_STATE to free, released, live or stale, with L_REASON and L_DESC.
inspect() {
	L_EXISTS=0 L_STATE=free L_REASON="" L_CONTENT="" L_AGE=0 L_TOKEN="" L_LABEL="" L_DESC="no lock"
	[ -e "$LOCK" ] || return 0
	L_CONTENT="$(cat "$LOCK" 2>/dev/null)" || L_CONTENT=""
	[ -e "$LOCK" ] || { L_CONTENT=""; return 0; }
	L_EXISTS=1
	local t mtime owner mode first started host pid pstart cpid cstart alive
	t=$(now)
	mtime=$(stat -f %m "$LOCK" 2>/dev/null || echo "$t")
	owner=$(stat -f %Su "$LOCK" 2>/dev/null || echo "?")
	mode=$(stat -f %Lp "$LOCK" 2>/dev/null || echo "?")
	first=$(printf '%s\n' "$L_CONTENT" | head -n 1)

	if [ "$first" = "$TAG" ]; then
		if [ "$(field state)" = "free" ]; then
			L_STATE=released
			L_REASON="released by $(field released_by) at $(field released_at)"
			L_DESC="a released record (file owned by $owner, mode $mode)"
			return 0
		fi
		L_TOKEN=$(field token)
		L_LABEL=$(field label)
		started=$(field started)
		case "$started" in ''|*[!0-9]*) started=$mtime ;; esac
		L_AGE=$(( t - started )); [ "$L_AGE" -ge 0 ] || L_AGE=0
		host=$(field host)
		pid=$(field pid); pstart=$(field pid_start)
		cpid=$(field cmd_pid); cstart=$(field cmd_start)
		L_DESC="'$L_LABEL' by $(field user)@$host pid $pid, started $(field started_at) (${L_AGE}s ago; file owned by $owner, mode $mode)"
		if [ "$L_AGE" -gt "$max_age" ]; then
			L_STATE=stale; L_REASON="older than the max age (${L_AGE}s > ${max_age}s)"; return 0
		fi
		if [ "$host" = "$(this_host)" ]; then
			alive=0
			if [ -n "$pid" ] && [ -n "$(proc_start "$pid")" ]; then
				{ [ -z "$pstart" ] || [ "$(proc_start "$pid")" = "$pstart" ]; } && alive=1
			fi
			if [ "$alive" -eq 0 ] && [ -n "$cpid" ] && [ -n "$(proc_start "$cpid")" ]; then
				{ [ -z "$cstart" ] || [ "$(proc_start "$cpid")" = "$cstart" ]; } && alive=1
			fi
			if [ "$alive" -eq 0 ]; then
				L_STATE=stale; L_REASON="its process (pid $pid${cpid:+, command pid $cpid}) is gone"; return 0
			fi
		fi
		L_STATE=live
		return 0
	fi

	# The older private scripts wrote a bare label: no pid, so age is all
	# there is to go on. An empty file is a lock being written right now.
	L_LABEL=$(printf '%s' "$first" | cut -c1-120)
	L_AGE=$(( t - mtime )); [ "$L_AGE" -ge 0 ] || L_AGE=0
	if [ -z "$L_CONTENT" ]; then
		L_DESC="an empty lock, probably being written (${L_AGE}s old; file owned by $owner, mode $mode)"
	else
		L_DESC="legacy lock '$L_LABEL' (no pid; ${L_AGE}s old by mtime; file owned by $owner, mode $mode)"
	fi
	if [ "$L_AGE" -gt "$max_age" ]; then
		L_STATE=stale; L_REASON="legacy lock older than the max age (${L_AGE}s > ${max_age}s)"
	else
		L_STATE=live
	fi
}

# ---- the guard: a kernel lock around every takeover and release --------------

guard_on=0
guard_take() {
	guard_on=0
	command -v lockf >/dev/null 2>&1 || return 0
	( umask 000; : >> "$GUARD" ) 2>/dev/null
	# Read-only is enough for flock, so a guard file another account made
	# 0644 still works.
	# (No 2>/dev/null on the exec itself: that would silence stderr for good.)
	[ -r "$GUARD" ] || return 0
	exec 9<"$GUARD" || return 0
	if lockf -s -t 30 9; then guard_on=1; else exec 9<&-; fi
}
guard_drop() {
	[ "$guard_on" -eq 1 ] && exec 9<&-
	guard_on=0
}

# ---- taking and releasing -----------------------------------------------------

token="" held=0 label="" started_at="" started=0
record() {
	printf '%s\n' "$TAG" "token=$token" "pid=$$" "pid_start=$(proc_start $$)" \
		"host=$(this_host)" "user=$(id -un)" "label=$label" \
		"started=$started" "started_at=$started_at"
}
free_record() {
	printf '%s\n' "$TAG" "state=free" "released_by=$(id -un)@$(this_host) pid $$" "released_at=$(iso_now)"
}
ours() { [ -e "$LOCK" ] && [ "$(sed -n 's/^token=//p' "$LOCK" 2>/dev/null | head -n 1)" = "$token" ]; }

try_create() {
	started=$(now); started_at=$(iso_now)
	( umask 000; set -C; record > "$LOCK" ) 2>/dev/null || return 1
	chmod 0666 "$LOCK" 2>/dev/null
	ours
}

# Called with the guard held. Removes or overwrites a stale (or released)
# lock, after checking it is still the same one.
take_over() { # $1 = content seen, $2 = why
	local seen="$1" why="$2"
	inspect
	[ "$L_STATE" = stale ] || [ "$L_STATE" = released ] || return 1
	[ "$L_CONTENT" = "$seen" ] || return 1
	if rm -f "$LOCK" 2>/dev/null && [ ! -e "$LOCK" ]; then
		try_create || return 1
	elif [ -w "$LOCK" ]; then
		# Another account's file in the sticky /Users/Shared: write over it.
		started=$(now); started_at=$(iso_now)
		record > "$LOCK" 2>/dev/null || return 1
		ours || return 1
	else
		return 2
	fi
	if [ "$L_STATE" = stale ]; then
		say "took over a stale lock: $why. It was: $L_DESC"
		log_event "took over stale lock ($why): $L_DESC; now '$label'"
	fi
	return 0
}

release() {
	[ "$held" -eq 1 ] || return 0
	held=0
	guard_take
	if ours; then
		rm -f "$LOCK" 2>/dev/null
		if [ -e "$LOCK" ] && ours; then
			# Not ours to delete (another account made the file): mark it free.
			free_record > "$LOCK" 2>/dev/null || say "could not release $LOCK"
		fi
	else
		inspect
		say "the lock is no longer ours (it is now $L_DESC); leaving it alone"
	fi
	guard_drop
}

# ---- commands -----------------------------------------------------------------

max_age="${DOMOVOI_MAC_LOCK_MAX_AGE:-7200}"
wait_for="${DOMOVOI_MAC_LOCK_WAIT:-1200}"
poll=10

cmd_status() {
	inspect
	printf 'lock:   %s\n' "$LOCK"
	case "$L_STATE" in
		free)     printf 'state:  free\n'; return 0 ;;
		released) printf 'state:  free (%s)\n' "$L_DESC"; return 0 ;;
		live)     printf 'state:  held\nholder: %s\n' "$L_DESC"; return 1 ;;
		stale)    printf 'state:  STALE (%s)\nholder: %s\n' "$L_REASON" "$L_DESC"
		          [ -w "$LOCK" ] || printf 'note:   not writable by %s; its owner can run: mac-lock.sh clear --stale-only\n' "$(id -un)"
		          return 2 ;;
	esac
}

cmd_clear() {
	local mode="${1:-}"
	case "$mode" in
		--stale-only|--force) ;;
		*) die "clear needs --stale-only or --force (try --help)" ;;
	esac
	guard_take
	inspect
	case "$L_STATE" in
		free|released) guard_drop; say "nothing to clear"; return 0 ;;
		live)
			if [ "$mode" != --force ]; then
				guard_drop; say "held, not stale: $L_DESC"; return 1
			fi
			say "--force: clearing a LIVE lock; the run that holds it keeps running: $L_DESC" ;;
	esac
	local desc="$L_DESC" why="${L_REASON:-forced}"
	if rm -f "$LOCK" 2>/dev/null && [ ! -e "$LOCK" ]; then
		:
	elif [ -w "$LOCK" ]; then
		free_record > "$LOCK" 2>/dev/null || { guard_drop; say "could not write $LOCK"; return 1; }
	else
		guard_drop
		say "cannot clear: $LOCK belongs to $(stat -f %Su "$LOCK") and is not writable here; that account can run: mac-lock.sh clear $mode"
		return 1
	fi
	guard_drop
	log_event "cleared ($mode, $why): $desc"
	say "cleared: $desc"
	return 0
}

child=0
on_signal() { # $1 = name, $2 = number
	say "got $1; stopping the command and releasing the lock"
	if [ "$child" -gt 0 ]; then
		kill -TERM "$child" 2>/dev/null
		wait "$child" 2>/dev/null
	fi
	release
	exit $(( 128 + $2 ))
}

cmd_run() {
	label=""
	while [ $# -gt 0 ]; do
		case "$1" in
			--label) [ $# -ge 2 ] || die "--label needs a value"; label="$2"; shift 2 ;;
			--label=*) label="${1#--label=}"; shift ;;
			--wait) [ $# -ge 2 ] || die "--wait needs seconds"; wait_for="$2"; shift 2 ;;
			--wait=*) wait_for="${1#--wait=}"; shift ;;
			--max-age) [ $# -ge 2 ] || die "--max-age needs seconds"; max_age="$2"; shift 2 ;;
			--max-age=*) max_age="${1#--max-age=}"; shift ;;
			--poll) [ $# -ge 2 ] || die "--poll needs seconds"; poll="$2"; shift 2 ;;
			--poll=*) poll="${1#--poll=}"; shift ;;
			--) shift; break ;;
			*) die "unknown option for run: $1 (try --help)" ;;
		esac
	done
	[ $# -gt 0 ] || die "run needs a command after -- (try --help)"
	for n in "$wait_for" "$max_age" "$poll"; do
		case "$n" in ''|*[!0-9]*) die "not a number of seconds: '$n'" ;; esac
	done
	[ "$poll" -ge 1 ] || poll=1
	[ -n "$label" ] || label="$*"
	label=$(printf '%s' "$label" | tr '\n\r' '  ' | cut -c1-200)

	# A nested run under our own parent's lock: no second lock.
	if [ -n "${DOMOVOI_MAC_LOCK_HELD:-}" ]; then
		inspect
		if [ -n "$L_TOKEN" ] && [ "$L_TOKEN" = "$DOMOVOI_MAC_LOCK_HELD" ]; then
			say "already held by this run's parent ('$L_LABEL'); running without taking it again"
			exec "$@"
		fi
	fi

	token="$(this_host)-$$-$(now)-$RANDOM$RANDOM"
	local t0 deadline waited_note=0 next_note=0 stuck_note=0 create_fails=0 rc
	t0=$(now); deadline=$(( t0 + wait_for ))
	while :; do
		if try_create; then held=1; break; fi
		inspect
		case "$L_STATE" in
			free)
				# Gone between the two looks: try again at once, unless the
				# file cannot be made here at all.
				create_fails=$(( create_fails + 1 ))
				if [ "$create_fails" -ge 5 ]; then
					say "cannot create $LOCK as $(id -un) (is its folder writable?)"
					exit "$EX_CANTLOCK"
				fi
				continue ;;
			stale|released)
				local seen="$L_CONTENT" why="$L_REASON"
				guard_take
				take_over "$seen" "$why"; rc=$?
				guard_drop
				if [ "$rc" -eq 0 ]; then held=1; break; fi
				if [ "$rc" -eq 2 ] && [ "$stuck_note" -eq 0 ]; then
					stuck_note=1
					say "the lock is stale ($why) but $LOCK belongs to $(stat -f %Su "$LOCK" 2>/dev/null) and is not writable by $(id -un); that account can run: mac-lock.sh clear --stale-only"
				fi ;;
		esac
		if [ "$(now)" -ge "$deadline" ]; then
			inspect
			say "TIMED OUT after ${wait_for}s waiting for the lock: $L_DESC"
			log_event "'$label' timed out after ${wait_for}s waiting for: $L_DESC"
			exit "$EX_TIMEOUT"
		fi
		if [ "$(now)" -ge "$next_note" ]; then
			if [ "$waited_note" -eq 0 ]; then say "waiting for the lock (up to ${wait_for}s): $L_DESC"; else say "still waiting: $L_DESC"; fi
			waited_note=1; next_note=$(( $(now) + 300 ))
		fi
		sleep "$poll"
	done

	trap 'on_signal INT 2' INT
	trap 'on_signal TERM 15' TERM
	trap 'on_signal HUP 1' HUP
	trap 'release' EXIT
	say "lock taken after $(( $(now) - t0 ))s: '$label'"

	# The command records its own pid (and start time) in the lock, so a
	# lock whose wrapper was killed with -9 stays held while the command
	# itself still runs. It runs in the background so the traps above fire
	# at once; stdin is passed through explicitly because a background job
	# would otherwise read /dev/null.
	export DOMOVOI_MAC_LOCK_HELD="$token"
	exec 3<&0
	# shellcheck disable=SC2016
	/bin/sh -c 'printf "cmd_pid=%s\ncmd_start=%s\n" "$$" "$(ps -o lstart= -p $$ | sed "s/^ *//;s/ *\$//")" >> "$1" 2>/dev/null; shift; exec "$@"' \
		mac-lock-cmd "$LOCK" "$@" <&3 3<&- &
	child=$!
	exec 3<&-
	rc=0
	wait "$child" || rc=$?
	child=0
	release
	trap - INT TERM HUP EXIT
	say "released after $(( $(now) - started ))s; command exit $rc"
	exit "$rc"
}

[ $# -gt 0 ] || { usage >&2; exit "$EX_USAGE"; }
sub="$1"; shift
case "$sub" in
	--help|-h|help) usage; exit 0 ;;
	run) cmd_run "$@" ;;
	status) [ $# -eq 0 ] || die "status takes no arguments"; cmd_status ;;
	clear) cmd_clear "$@" ;;
	*) die "unknown command: $sub (try --help)" ;;
esac
