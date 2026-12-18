#!/usr/bin/env bash
# Builds libdomovoi_calls for this computer (a Mac or Linux), as a static
# library, and the interop test's phone, dc-peer, into
# native/domovoi-calls/target/host/. For the tests only (tests/interop.sh
# runs it); the phones' builds are build-android.sh and build-ios.sh.
#
#   bash native/domovoi-calls/build-host.sh
#
# Environment: CC (default cc), DC_HOST_OUT (default target/host),
# DC_HOST_CFLAGS (more flags for every file and the link, e.g.
# -fsanitize=address,undefined or -fsanitize=thread), DC_HOST_NO_PEER=1 (the
# library only: tests/unit.sh, which builds its own program).
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=sources.sh
source "$here/sources.sh"
out=${DC_HOST_OUT:-$here/target/host}
cc=${CC:-cc}

case "$(uname -s)" in
  Darwin) platform=macos ;;
  Linux) platform=linux ;;
  *) dc_die "build-host.sh: a Mac or Linux" ;;
esac
case "$(uname -m)" in
  arm64 | aarch64) arch=arm64 ;;
  x86_64) arch=x86_64 ;;
  *) arch=other ;;
esac

# gcc (Linux hosts, e.g. gcc 13): see dc_compile in sources.sh. clang, Apple
# clang and the phone toolchains are left exactly as they were.
if "$cc" --version 2>/dev/null | head -1 | grep -qv -i clang && "$cc" --version 2>/dev/null | grep -qi 'free software foundation\|gcc'; then
  export DC_HOST_GCC=1
fi

dc_sources "$here"
rm -rf "$out"
mkdir -p "$out"
dc_compile "$here" "$out" "$platform" "$arch" "$cc" -O2 -g0 -fPIC -fvisibility=hidden -DNDEBUG ${DC_HOST_CFLAGS:-} $(dc_prefix_maps "$here" "$out")
rm -f "$out/libdomovoi_calls.a"
# shellcheck disable=SC2046
ar rcs "$out/libdomovoi_calls.a" $(cat "$out/objects.txt")
if [ "${DC_HOST_NO_PEER:-0}" = 1 ]; then
  echo "built $out/libdomovoi_calls.a"
  exit 0
fi
libs="-lm -lpthread"
[ "$platform" = linux ] && libs="$libs -ldl -lrt"
# shellcheck disable=SC2086
"$cc" -O2 ${DC_HOST_CFLAGS:-} -I"$here/include" "$here/tests/dc_peer.c" "$out/libdomovoi_calls.a" $libs -o "$out/dc-peer"
echo "built $out/libdomovoi_calls.a and $out/dc-peer"
