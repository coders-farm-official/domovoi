#!/usr/bin/env bash
# The interop test with the iPhone's build: tests/dc_peer.c linked against
# the Simulator slice of build-ios.sh's DomovoiCalls.xcframework, run inside
# the iOS Simulator (xcrun simctl spawn) against the house's helper code on
# this Mac. The Simulator shares the Mac's network, so the house is at
# 127.0.0.1.
#
#   bash native/domovoi-calls/tests/simulator.sh SIMULATOR_UDID [--modules-tar TAR]
#
# The simulator must be booted (xcrun simctl boot UDID). Build the
# xcframework first (build-ios.sh). Any further arguments go to interop.sh.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
udid=${1:?usage: simulator.sh SIMULATOR_UDID [interop.sh arguments]}
shift
lib=$here/target/ios/DomovoiCalls.xcframework/ios-arm64_x86_64-simulator/libdomovoi_calls.a
[ -f "$lib" ] || { echo "simulator.sh: no $lib: run build-ios.sh" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
arch=$([ "$(uname -m)" = arm64 ] && echo arm64 || echo x86_64)
xcrun -sdk iphonesimulator clang -target "$arch-apple-ios18.0-simulator" -O2 -I"$here/include" \
  "$here/tests/dc_peer.c" "$lib" -o "$work/dc-peer"
codesign -s - -f "$work/dc-peer" >/dev/null 2>&1
cat > "$work/peer.sh" <<PEER
#!/bin/sh
[ -n "\${DC_PEER_KIND:-}" ] && export SIMCTL_CHILD_DC_PEER_KIND="\$DC_PEER_KIND"
exec xcrun simctl spawn "$udid" "$work/dc-peer" "\$@"
PEER
chmod +x "$work/peer.sh"
bash "$here/tests/interop.sh" --peer "$work/peer.sh" "$@"
