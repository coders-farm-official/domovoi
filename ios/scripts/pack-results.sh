#!/usr/bin/env bash
# pack-results.sh — bundle one test.sh run into a single tarball: its result
# bundles (.xcresult), the screenshots and other attachments exported from
# them, the xcodebuild logs, the app's own log and any crash report the app
# left during the run.
#
# Runs ON THE MAC, as the account that ran test.sh. From the PC, use
# fetch-results.sh, which runs this through remote.sh and copies the tarball
# back.
set -euo pipefail

say() { printf '%s\n' "$*" >&2; }
die() { say "pack-results.sh: $*"; exit 1; }

usage() {
	cat <<'USAGE'
usage: pack-results.sh [--run ID|latest|PATH] [--output FILE | --stdout] [--no-xcresult]
       pack-results.sh --list

Packs one run folder of test.sh into domovoi-results-<run-id>.tar.gz, with
one top-level folder of that name:
  run.txt, *-xcodebuild.log, app.log    as test.sh wrote them;
  <step>.xcresult                       the result bundles (open in Xcode);
  attachments/<step>/                   screenshots and other attachments,
                                        exported with xcresulttool, and its
                                        manifest.json saying which test made each;
  crashes/                              Domovoi*.ips crash reports newer than
                                        the run's start, if any.

Options
  --run ID|latest|PATH  which run: a run id, `latest` (the default) or a path.
  --output FILE         where to write the tarball.
                        Default: ./domovoi-results-<run-id>.tar.gz
  --stdout              write the tarball to stdout (fetch-results.sh uses it).
  --no-xcresult         leave the .xcresult bundles out (the attachments and
                        logs stay); they are the bulk of the size.
  --list                list the runs, newest first, and exit.
  --help                this text.

Environment
  DOMOVOI_TEST_RESULTS  where test.sh puts run folders. Default: ~/domovoi-test-results
USAGE
}

root="${DOMOVOI_TEST_RESULTS:-$HOME/domovoi-test-results}"
run="latest"
output=""
to_stdout=0
xcresult=1

while [ $# -gt 0 ]; do
	case "$1" in
		--help|-h) usage; exit 0 ;;
		--list)
			[ -d "$root" ] || die "no runs yet ($root does not exist)"
			ls -1t "$root" | grep -E '^[0-9A-Za-z]' | grep -v '^latest$' || true
			exit 0 ;;
		--run) [ $# -ge 2 ] || die "--run needs a value"; run="$2"; shift 2 ;;
		--run=*) run="${1#--run=}"; shift ;;
		--output) [ $# -ge 2 ] || die "--output needs a file"; output="$2"; shift 2 ;;
		--output=*) output="${1#--output=}"; shift ;;
		--stdout) to_stdout=1; shift ;;
		--no-xcresult) xcresult=0; shift ;;
		*) die "unknown option: $1 (try --help)" ;;
	esac
done

case "$run" in
	*/*) run_dir="$run" ;;
	*) run_dir="$root/$run" ;;
esac
[ -d "$run_dir" ] || die "no run folder at $run_dir (pack-results.sh --list shows the runs)"
run_dir="$(cd "$run_dir" && pwd -P)"
run_id="$(basename "$run_dir")"
name="domovoi-results-$run_id"
[ -f "$run_dir/run.txt" ] || say "pack-results.sh: $run_dir has no run.txt; packing it anyway"

staging="$(mktemp -d "${TMPDIR:-/tmp}/domovoi-pack.XXXXXX")"
trap 'rm -rf "$staging"' EXIT
top="$staging/$name"
mkdir -p "$top"

for f in "$run_dir"/*.txt "$run_dir"/*.log; do
	[ -f "$f" ] && cp "$f" "$top/"
done

for bundle in "$run_dir"/*.xcresult; do
	[ -d "$bundle" ] || continue
	step="$(basename "$bundle" .xcresult)"
	mkdir -p "$top/attachments/$step"
	xcrun xcresulttool export attachments --path "$bundle" --output-path "$top/attachments/$step" >/dev/null 2>&1 \
		|| say "pack-results.sh: could not export the attachments of $step.xcresult (it is still packed whole)"
	rmdir "$top/attachments/$step" 2>/dev/null || true
	# A link, followed by tar -h, so a large bundle is not copied first.
	[ "$xcresult" -eq 0 ] || ln -s "$bundle" "$top/$step.xcresult"
done
rmdir "$top/attachments" 2>/dev/null || true

if [ -f "$run_dir/run.txt" ] && [ -d "$HOME/Library/Logs/DiagnosticReports" ]; then
	find "$HOME/Library/Logs/DiagnosticReports" -maxdepth 1 -name 'Domovoi*' -newer "$run_dir/run.txt" 2>/dev/null \
		| while read -r crash; do mkdir -p "$top/crashes"; cp "$crash" "$top/crashes/"; done
fi

if [ "$to_stdout" -eq 1 ]; then
	[ ! -t 1 ] || die "--stdout would write a tarball to a terminal; redirect it"
	tar -czhf - -C "$staging" "$name"
	say "pack-results.sh: sent $name"
else
	[ -n "$output" ] || output="./$name.tar.gz"
	tar -czhf "$output" -C "$staging" "$name"
	say "pack-results.sh: wrote $output ($(du -h "$output" | cut -f1 | tr -d ' '))"
fi
