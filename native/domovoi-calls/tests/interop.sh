#!/usr/bin/env bash
# The interop test: libdomovoi_calls (the phone's side, through
# tests/dc_peer.c) against the house's own fast-transfer helper code
# (domovoi/fh_direct: link.js, pq.js, probe.js, call.js, opus.js and the
# house's opus.wasm) on loopback. tests/interop.js says what it checks.
#
#   bash native/domovoi-calls/tests/interop.sh [--modules-tar TAR] [--peer CMD]
#
# --peer CMD runs the phone's side through CMD (same arguments and output as
# dc-peer) instead of this machine's build: tests/simulator.sh and
# tests/emulator.sh use it to run the iPhone and Android builds in the iOS
# Simulator and on an Android emulator. INTEROP_NAT=1 (the peer reaches the
# house through a NAT) and INTEROP_JNI=1 (the peer is JniPeer) pass through.
#
# The helper runs from a scratch copy of domovoi/fh_direct (never the repo
# tree). Its node_modules come from:
#   --modules-tar TAR  the vendored tar a release (or CI's fh-direct job,
#                      artifact domovoi-fh-direct-modules) carries, checked
#                      against domovoi/fh_direct/vendor.json's SHA-256 first;
#                      it holds the house's opus.wasm
#   otherwise          `npm ci --ignore-scripts` from the lockfile, with the
#                      codec from FH_OPUS_WASM (a file) or, when that is
#                      unset, built by scripts/dev/fh_direct_opus.sh (Linux:
#                      git, curl, cmake, make, python3; as CI's fh-direct job)
#
# Needs node (>= 20) and a C compiler (build-host.sh). Linux or a Mac. CI can
# run it as it is; no workflow runs it yet.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
die() { echo "interop.sh: $*" >&2; exit 1; }
# Paths handed to node: C:/ ones on Windows (Git Bash).
windows=
case $(uname -s) in MINGW* | MSYS*) windows=1 ;; esac
hp() { if [ -n "$windows" ]; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
tar_file=
peer=
while [ $# -gt 0 ]; do
  case $1 in
    --modules-tar) tar_file=$2; shift 2 ;;
    --peer) peer=$2; shift 2 ;;
    *) die "unknown argument $1" ;;
  esac
done
command -v node >/dev/null || die "needs node"
sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fh=$work/fh_direct
mkdir -p "$fh"
cp -R "$repo/domovoi/fh_direct/src" "$repo/domovoi/fh_direct/package.json" "$repo/domovoi/fh_direct/package-lock.json" "$fh/"
if [ -n "$tar_file" ]; then
  want=$(node -p "require('$(hp "$repo/domovoi/fh_direct/vendor.json")').sha256")
  [ "$(sha256 "$tar_file")" = "$want" ] || die "$tar_file isn't the vendored tar domovoi/fh_direct/vendor.json pins"
  tar -C "$fh" -xf "$tar_file"
else
  (cd "$fh" && npm ci --ignore-scripts --no-audit --no-fund >/dev/null)
  mkdir -p "$fh/node_modules/.libopus"
  if [ -n "${FH_OPUS_WASM:-}" ]; then
    cp "$FH_OPUS_WASM" "$fh/node_modules/.libopus/opus.wasm"
  else
    bash "$repo/scripts/dev/fh_direct_opus.sh" "$fh/node_modules/.libopus/opus.wasm"
  fi
fi
[ -f "$fh/node_modules/.libopus/opus.wasm" ] || die "no opus.wasm in the helper's node_modules"

if [ -z "$peer" ]; then
  [ -z "$windows" ] || die "no host build on Windows: run tests/emulator.sh"
  bash "$here/build-host.sh"
  peer=$here/target/host/dc-peer
fi
cd "$work"
node "$(hp "$here/tests/interop.js")" "$(hp "$fh")" "$(hp "$peer")"
