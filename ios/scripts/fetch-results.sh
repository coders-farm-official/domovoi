#!/usr/bin/env bash
# fetch-results.sh — bring one test.sh run from the Mac to this PC as a
# single tarball: result bundles, screenshots, logs, crash reports.
#
# Run from THIS PC (Git Bash). It goes through remote.sh, so the address,
# key, user and port are remote.sh's (DOMOVOI_MAC_HOST and the rest), and
# runs pack-results.sh on the Mac with its output streamed back over the
# same SSH connection: nothing is left behind on the Mac.
set -euo pipefail

say() { printf '%s\n' "$*" >&2; }
die() { say "fetch-results.sh: $*"; exit 1; }

usage() {
	cat <<'USAGE'
usage: fetch-results.sh [--run ID|latest] [--to DIR] [--mac-repo PATH] [--no-xcresult] [--extract]
       fetch-results.sh --list

Runs pack-results.sh on the Mac (through remote.sh) and saves the tarball as
DIR/domovoi-results-<run-id>.tar.gz, checking that it is whole.

Options
  --run ID|latest   which run (pack-results.sh --list on the Mac, or --list
                    here). Default: latest.
  --to DIR          where to save it. Default: the current folder.
  --mac-repo PATH   the Domovoi checkout on the Mac, relative to the build
                    user's home. Default: domovoi.
  --no-xcresult     leave the .xcresult bundles out: screenshots, logs and
                    crash reports only, much smaller.
  --extract         also unpack it next to the tarball.
  --list            list the runs on the Mac and exit.
  --help            this text.

Environment
  DOMOVOI_MAC_HOST and the rest   as remote.sh.
  DOMOVOI_MAC_REPO                same as --mac-repo.

Examples
  DOMOVOI_MAC_HOST=192.168.1.40 ios/scripts/fetch-results.sh --to results/
  DOMOVOI_MAC_HOST=192.168.1.40 ios/scripts/fetch-results.sh --run 20261130-101500 --no-xcresult --extract
USAGE
}

run="latest"
to="."
mac_repo="${DOMOVOI_MAC_REPO:-domovoi}"
pack_args=()
extract=0
list=0

while [ $# -gt 0 ]; do
	case "$1" in
		--help|-h) usage; exit 0 ;;
		--list) list=1; shift ;;
		--run) [ $# -ge 2 ] || die "--run needs a value"; run="$2"; shift 2 ;;
		--run=*) run="${1#--run=}"; shift ;;
		--to) [ $# -ge 2 ] || die "--to needs a folder"; to="$2"; shift 2 ;;
		--to=*) to="${1#--to=}"; shift ;;
		--mac-repo) [ $# -ge 2 ] || die "--mac-repo needs a path"; mac_repo="$2"; shift 2 ;;
		--mac-repo=*) mac_repo="${1#--mac-repo=}"; shift ;;
		--no-xcresult) pack_args+=(--no-xcresult); shift ;;
		--extract) extract=1; shift ;;
		*) die "unknown option: $1 (try --help)" ;;
	esac
done

case "$run" in
	''|*[!A-Za-z0-9._-]*|.*) die "--run takes a run id or latest, not '$run'" ;;
esac

here="$(cd "$(dirname "$0")" && pwd)"
remote="$here/remote.sh"
pack="$mac_repo/ios/scripts/pack-results.sh"

if [ "$list" -eq 1 ]; then
	exec "$remote" --quiet -- "$pack" --list
fi

mkdir -p "$to"
part="$to/domovoi-results-$run.tar.gz.part"
say "fetch-results.sh: packing run '$run' on the Mac"
"$remote" --quiet -- "$pack" --run "$run" --stdout ${pack_args[@]+"${pack_args[@]}"} > "$part" \
	|| { rm -f "$part"; die "packing or copying failed"; }

# The tarball names its own run: one top-level folder, domovoi-results-<id>.
top="$(tar -tzf "$part" 2>/dev/null | head -n 1 | cut -d/ -f1)" || true
case "$top" in
	domovoi-results-*) ;;
	*) rm -f "$part"; die "what came back is not a whole results tarball" ;;
esac
tar -tzf "$part" >/dev/null 2>&1 || { rm -f "$part"; die "the tarball is truncated" ; }
out="$to/$top.tar.gz"
mv -f "$part" "$out"
say "fetch-results.sh: saved $out ($(du -h "$out" | cut -f1 | tr -d ' '))"

if [ "$extract" -eq 1 ]; then
	tar -xzf "$out" -C "$to"
	say "fetch-results.sh: unpacked into $to/$top"
fi
