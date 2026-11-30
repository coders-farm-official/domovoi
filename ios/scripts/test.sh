#!/usr/bin/env bash
# test.sh — the whole iOS test run, holding the Mac lock: the packages' tests
# in a Simulator, then the app and the UI tests in a Simulator, then shut the
# Simulator down. Every run keeps its result bundles and logs in a run folder
# that pack-results.sh bundles up.
#
# Runs ON THE MAC, as the build user. From this PC:
#   ./remote.sh -- domovoi/ios/scripts/test.sh
#
# The packages run with `xcodebuild test` on the iOS Simulator, not with
# `swift test` on macOS: the macOS test process reaches the login keychain,
# which over SSH hangs or raises a prompt nobody can answer. The Simulator
# wants the build user logged in at the Mac's screen; Apple calls running
# screen-based code from an SSH session a bad idea, and a LaunchAgent in that
# session is the fallback if it proves flaky. --packages-macos is the old
# `swift test` path, for a person at the Mac's screen.
set -euo pipefail

say() { printf '%s\n' "$*" >&2; }
die() { say "test.sh: $*"; exit 1; }

usage() {
	cat <<'USAGE'
usage: test.sh [--packages-only | --app-only] [--only-testing ID]... [--skip-testing ID]...
               [--destination DEST] [--test-timeout SECONDS] [--packages-macos]
               [--run-id ID] [--seed] [--no-lock] [--lock-wait SECONDS] [--keep-simulator] [--help]

Runs, in this order, holding the Mac lock (mac-lock.sh):
  1. `xcodebuild test -scheme <package>` for each package under ios/Packages
     that has tests (DomovoiKit), on the Simulator destination;
  2. `xcodebuild test` for Domovoi, DomovoiTests and DomovoiUITests on the
     same destination, with CODE_SIGNING_ALLOWED=NO;
  3. the app's log from the Simulator (`log show`, since the run started);
  4. `xcrun simctl shutdown all`, so nothing is left running on the owner's Mac.
Every test has a time limit (-test-timeouts-enabled YES), so one hung test
fails instead of holding the Mac lock for good.

Options
  --packages-only        stop after step 1.
  --app-only             skip step 1.
  --only-testing ID      run only this test; repeatable. ID is
                         Target[/Class[/method]], and the target picks the
                         step: DomovoiKitTests/... goes to the DomovoiKit
                         package, DomovoiTests/... and DomovoiUITests/... to
                         the app. A step with none of the IDs is skipped.
  --skip-testing ID      leave this test out; repeatable, same IDs.
  --destination DEST     an xcodebuild -destination string. Prefer id=<UDID>
                         (`xcrun simctl list devices`): a bare name resolves to
                         the newest OS, which that device may not have.
                         Default: "platform=iOS Simulator,name=iPhone 16"
  --test-timeout SECONDS each test's time limit. Default: 120. Xcode rounds
                         it up to whole minutes.
  --packages-macos       step 1 with `swift test` on macOS instead (a person at
                         the Mac only: over SSH it hangs on the keychain).
  --run-id ID            the run folder's name. Default: the date and time.
  --no-lock              do not take the Mac lock (the caller holds it).
  --lock-wait SECONDS    how long to wait for the Mac lock. Default: 1200.
  --seed                 before the app's tests, run seed-sim.sh on the
                         destination Simulator (permissions, photos, Face ID);
                         needs --destination id=<UDID>.
  --keep-simulator       do not shut the Simulator down at the end.
  --help                 this text.

Results: $DOMOVOI_TEST_RESULTS/<run-id>/ (default ~/domovoi-test-results),
with <step>.xcresult and <step>-xcodebuild.log for each step (DomovoiKit, app),
app.log (the app's own log) and run.txt (commit, arguments, exit codes), and a `latest` link to
the newest run. The newest $DOMOVOI_TEST_RESULTS_KEEP runs (default 10) are
kept. pack-results.sh bundles one run; fetch-results.sh brings it to the PC.

Examples
  test.sh --destination id=<UDID>
  test.sh --only-testing DomovoiKitTests/PairingTests
  test.sh --only-testing DomovoiUITests/LaunchUITests --keep-simulator

Environment
  DOMOVOI_SIM_DESTINATION    same as --destination.
  DOMOVOI_DERIVED_DATA       where to put build products.
  DOMOVOI_TEST_RESULTS       where run folders go.
  DOMOVOI_TEST_RESULTS_KEEP  how many run folders to keep.
  DOMOVOI_MAC_LOCK           the lock file (mac-lock.sh --help).
USAGE
}

orig_args=("$@")
destination="${DOMOVOI_SIM_DESTINATION:-platform=iOS Simulator,name=iPhone 16}"
packages=1
app=1
shutdown_at_end=1
seed=0
packages_macos=0
take_lock=1
lock_wait="${DOMOVOI_MAC_LOCK_WAIT:-1200}"
test_timeout=120
run_id=""
only=()
skip=()

while [ $# -gt 0 ]; do
	case "$1" in
		--help|-h) usage; exit 0 ;;
		--packages-only) app=0; shift ;;
		--app-only) packages=0; shift ;;
		--keep-simulator) shutdown_at_end=0; shift ;;
		--packages-macos) packages_macos=1; shift ;;
		--no-lock) take_lock=0; shift ;;
		--seed) seed=1; shift ;;
		--destination) [ $# -ge 2 ] || die "--destination needs a value"; destination="$2"; shift 2 ;;
		--destination=*) destination="${1#--destination=}"; shift ;;
		--only-testing) [ $# -ge 2 ] || die "--only-testing needs an ID"; only+=("$2"); shift 2 ;;
		--only-testing=*|-only-testing:*) only+=("${1#*[=:]}"); shift ;;
		--skip-testing) [ $# -ge 2 ] || die "--skip-testing needs an ID"; skip+=("$2"); shift 2 ;;
		--skip-testing=*|-skip-testing:*) skip+=("${1#*[=:]}"); shift ;;
		--test-timeout) [ $# -ge 2 ] || die "--test-timeout needs seconds"; test_timeout="$2"; shift 2 ;;
		--test-timeout=*) test_timeout="${1#--test-timeout=}"; shift ;;
		--run-id) [ $# -ge 2 ] || die "--run-id needs a value"; run_id="$2"; shift 2 ;;
		--run-id=*) run_id="${1#--run-id=}"; shift ;;
		--lock-wait) [ $# -ge 2 ] || die "--lock-wait needs seconds"; lock_wait="$2"; shift 2 ;;
		--lock-wait=*) lock_wait="${1#--lock-wait=}"; shift ;;
		*) die "unknown option: $1 (try --help)" ;;
	esac
done

case "$test_timeout" in ''|*[!0-9]*) die "--test-timeout takes seconds, not '$test_timeout'" ;; esac
case "$run_id" in */*|.*) die "--run-id is a plain folder name, not '$run_id'" ;; esac
if [ "$seed" -eq 1 ]; then
	case "$destination" in *id=*) ;; *) die "--seed needs --destination id=<UDID>" ;; esac
fi

ios_dir="$(cd "$(dirname "$0")/.." && pwd)"

cd "$ios_dir"
command -v xcodebuild >/dev/null 2>&1 || die "xcodebuild is not on PATH. Xcode is not set up for this user yet; see design-notes/IOS-SESSION-START.md, part A2."

# ---- which step each --only-testing / --skip-testing ID belongs to ------------

app_targets="DomovoiTests DomovoiUITests"
step_of() { # ID -> "app" or a package name
	local target="${1%%/*}" package
	for t in $app_targets; do [ "$target" = "$t" ] && { echo app; return 0; }; done
	for package in Packages/*/; do
		[ -d "$package/Tests/$target" ] && { basename "$package"; return 0; }
	done
	die "unknown test target '$target' in '$1' (app: $app_targets; packages: $(ls -d Packages/*/Tests/*/ 2>/dev/null | cut -d/ -f4 | tr '\n' ' '))"
}
for id in ${only[@]+"${only[@]}"} ${skip[@]+"${skip[@]}"}; do step_of "$id" >/dev/null; done

# Prints the -only-testing/-skip-testing arguments for one step, one per line.
filters_for() { # step
	local id
	for id in ${only[@]+"${only[@]}"}; do [ "$(step_of "$id")" = "$1" ] && printf -- '-only-testing:%s\n' "$id"; done
	for id in ${skip[@]+"${skip[@]}"}; do [ "$(step_of "$id")" = "$1" ] && printf -- '-skip-testing:%s\n' "$id"; done
	return 0
}
# A step runs unless --only-testing was given and names none of its tests.
wanted() { # step
	[ ${#only[@]} -eq 0 ] && return 0
	local id
	for id in "${only[@]}"; do [ "$(step_of "$id")" = "$1" ] && return 0; done
	return 1
}

# Take the Mac lock by running this same script again under mac-lock.sh,
# which sets DOMOVOI_MAC_LOCK_HELD for it. (After the checks above, so a
# typo fails at once instead of after the wait.)
if [ "$take_lock" -eq 1 ] && [ -z "${DOMOVOI_MAC_LOCK_HELD:-}" ]; then
	exec "$ios_dir/scripts/mac-lock.sh" run --label "test.sh ${orig_args[*]:-}" --wait "$lock_wait" \
		-- "$ios_dir/scripts/test.sh" ${orig_args[@]+"${orig_args[@]}"}
fi

# ---- the run folder ----------------------------------------------------------

results_root="${DOMOVOI_TEST_RESULTS:-$HOME/domovoi-test-results}"
[ -n "$run_id" ] || run_id="$(date +%Y%m%d-%H%M%S)"
run_dir="$results_root/$run_id"
[ ! -e "$run_dir" ] || die "$run_dir already exists; pick another --run-id"
mkdir -p "$run_dir"
ln -sfn "$run_id" "$results_root/latest"
started_epoch=$(date +%s)
started_log=$(date '+%Y-%m-%d %H:%M:%S')
{
	echo "started: $(date -u +%Y-%m-%dT%H:%M:%SZ)"
	echo "commit: $(git -C "$ios_dir" rev-parse HEAD 2>/dev/null || echo unknown)"
	echo "destination: $destination"
	echo "arguments: ${orig_args[*]:-}"
} > "$run_dir/run.txt"
say "test.sh: results in $run_dir"

# Keep the newest runs only. Only folders named like a run id are touched.
keep="${DOMOVOI_TEST_RESULTS_KEEP:-10}"
case "$keep" in ''|*[!0-9]*) keep=10 ;; esac
ls -1t "$results_root" 2>/dev/null | grep -E '^[0-9]{8}-[0-9]{6}' | tail -n +$(( keep + 1 )) | while read -r old; do
	rm -rf "${results_root:?}/$old"
done || true

timeouts=(-test-timeouts-enabled YES -maximum-test-execution-time-allowance "$test_timeout" -default-test-execution-time-allowance "$test_timeout")
status=0
record_step() { echo "$1: exit $2" >> "$run_dir/run.txt"; [ "$2" -eq 0 ] || status=$2; }

# ---- 1. the packages ---------------------------------------------------------

if [ "$packages" -eq 1 ]; then
	for package in Packages/*/; do
		name="$(basename "$package")"
		if [ ! -d "$package/Tests" ]; then
			say "test.sh: $name has no tests yet, skipping"
			continue
		fi
		wanted "$name" || { say "test.sh: $name: no --only-testing ID for it, skipping"; continue; }
		filters=()
		while IFS= read -r f; do [ -n "$f" ] && filters+=("$f"); done < <(filters_for "$name")
		step=0
		if [ "$packages_macos" -eq 1 ]; then
			say "test.sh: swift test in $name (macOS)"
			swift_filters=()
			for f in ${filters[@]+"${filters[@]}"}; do
				id="${f#*:}"; id="${id/\//.}"   # Target/Class/method -> Target.Class/method
				case "$f" in -only-testing:*) swift_filters+=(--filter "$id") ;; -skip-testing:*) swift_filters+=(--skip "$id") ;; esac
			done
			( cd "$package" && swift test ${swift_filters[@]+"${swift_filters[@]}"} ) 2>&1 | tee "$run_dir/$name-swift-test.log" || step=$?
		else
			say "test.sh: xcodebuild test -scheme $name on $destination"
			dd=()
			[ -z "${DOMOVOI_DERIVED_DATA:-}" ] || dd=(-derivedDataPath "$DOMOVOI_DERIVED_DATA/$name")
			( cd "$package" && xcodebuild test -scheme "$name" -destination "$destination" \
				-resultBundlePath "$run_dir/$name.xcresult" ${dd[@]+"${dd[@]}"} "${timeouts[@]}" \
				${filters[@]+"${filters[@]}"} CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO ) 2>&1 \
				| tee "$run_dir/$name-xcodebuild.log" || step=$?
		fi
		record_step "$name" "$step"
	done
fi

# ---- 2. the app, 3. its log, 4. shut down --------------------------------------

simulator_udid() {
	case "$destination" in
		*id=*) printf '%s\n' "$destination" | sed -n 's/.*id=\([0-9A-Fa-f-]*\).*/\1/p'; return 0 ;;
	esac
	xcrun simctl list devices booted 2>/dev/null | grep -Eo '[0-9A-F]{8}-([0-9A-F]{4}-){3}[0-9A-F]{12}' | head -n 1
}

if [ "$app" -eq 1 ] && wanted app; then
	if [ "$seed" -eq 1 ]; then
		udid="$(simulator_udid)"
		say "test.sh: seeding $udid"
		"$ios_dir/scripts/seed-sim.sh" "$udid" --no-lock 2>&1 | tee "$run_dir/seed-sim.log" || die "seed-sim.sh failed"
	fi
	# Built from source into ~/tools, not installed by Homebrew: the build
	# user is a standard account and there is no Homebrew on this Mac.
	# remote.sh puts that directory first on PATH.
	command -v xcodegen >/dev/null 2>&1 || die "xcodegen is not on PATH. It is built from source at ~/tools/XcodeGen/.build/release; run this through remote.sh, which puts that on PATH, or add it yourself."
	say "test.sh: generating Domovoi.xcodeproj from project.yml"
	xcodegen generate --spec project.yml --project .

	args=(-project Domovoi.xcodeproj -scheme Domovoi -configuration Debug)
	[ -z "${DOMOVOI_DERIVED_DATA:-}" ] || args+=(-derivedDataPath "$DOMOVOI_DERIVED_DATA")
	filters=()
	while IFS= read -r f; do [ -n "$f" ] && filters+=("$f"); done < <(filters_for app)

	step=0
	say "test.sh: xcodebuild test on $destination"
	xcodebuild test "${args[@]}" -destination "$destination" -resultBundlePath "$run_dir/app.xcresult" \
		"${timeouts[@]}" ${filters[@]+"${filters[@]}"} CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO 2>&1 \
		| tee "$run_dir/app-xcodebuild.log" || step=$?
	record_step app "$step"

	# The app's own log, from the Simulator's unified log, before it shuts
	# down. UI tests launch the app with OS_ACTIVITY_MODE=disable unless
	# DOMOVOI_UI_OSLOG=keep, which silences most of it.
	udid="$(simulator_udid)"
	if [ -n "$udid" ]; then
		xcrun simctl spawn "$udid" log show --style compact --start "$started_log" \
			--predicate 'process == "Domovoi"' > "$run_dir/app.log" 2>&1 \
			|| say "test.sh: could not read the app's log from $udid"
	fi
fi

if [ "$shutdown_at_end" -eq 1 ]; then
	say "test.sh: shutting the Simulator down"
	xcrun simctl shutdown all || true
fi

echo "finished: $(date -u +%Y-%m-%dT%H:%M:%SZ) ($(( $(date +%s) - started_epoch ))s), exit $status" >> "$run_dir/run.txt"
[ "$status" -eq 0 ] || { say "test.sh: FAILED (exit $status); results in $run_dir"; exit "$status"; }
say "test.sh: green; results in $run_dir"
