#!/usr/bin/env bash
# The unit tests that need no house (tests/unit_test.c): the STUN lookup's
# lifetime and deadline, the public-address rule for STUN servers and
# nativeLinkSend's range check. Builds the library for this computer
# (build-host.sh) and runs the tests against it.
#
#   bash native/domovoi-calls/tests/unit.sh
#   DC_HOST_CFLAGS="-fsanitize=address,undefined" bash native/domovoi-calls/tests/unit.sh
#   DC_HOST_CFLAGS="-fsanitize=thread" bash native/domovoi-calls/tests/unit.sh
#
# DC_HOST_OUT (default target/host-unit) is where it builds.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
out=${DC_HOST_OUT:-$here/target/host-unit}
export DC_HOST_OUT=$out
# The library is built with getaddrinfo renamed to dc_test_getaddrinfo (the
# one test program defines it: slow, scripted name lookups; never in a phone
# build), without dc-peer.
user_flags=${DC_HOST_CFLAGS:-}
DC_HOST_CFLAGS="$user_flags -Dgetaddrinfo=dc_test_getaddrinfo -DIDLE_MS=300 -DDC_UNIT_TEST" DC_HOST_NO_PEER=1 bash "$here/build-host.sh"
libs="-lm -lpthread"
[ "$(uname -s)" = Linux ] && libs="$libs -ldl -lrt"
# shellcheck disable=SC2086
"${CC:-cc}" -O1 -g $user_flags -I"$here/include" "$here/tests/unit_test.c" "$out/libdomovoi_calls.a" $libs -o "$out/unit-test"
"$out/unit-test"
