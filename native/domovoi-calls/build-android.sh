#!/usr/bin/env bash
# Builds calls from away's native library (libdomovoi_calls.so: the direct
# link, libsodium, libopus 1.5.2, libuv, libudx, plus the JNI calls the app
# makes) for every ABI the Android app ships, into
# native/domovoi-calls/target/android/jniLibs/<abi>/, and holds them to
# android/native/domovoi-calls/SHA256SUMS. The libraries aren't in git: the
# app's Gradle build fetches the published ones (the domovoi-calls-<version>
# release of coders-farm-official/domovoi-models) and checks them against
# the same SHA256SUMS, or, with -Pdomovoi.calls.fromSource, takes this
# script's. F-Droid runs this from its build line and never downloads; see
# README.md beside this file.
#
#   bash native/domovoi-calls/build-android.sh            # build, compare with SHA256SUMS
#   (the Android hashes are recorded from native/canonical/build.sh's two
#   builders, never from one machine: native/canonical/README.md)
#
# Environment:
#   ANDROID_NDK_HOME  the NDK below (default: $ANDROID_HOME/ndk/<revision>,
#                     or ~/Library/Android/sdk/ndk/<revision>)
#   ABIS              which ABIs (default: all four the app ships)
#   DOMOVOI_CALLS_OUT where jniLibs/<abi>/ and the build's SHA256SUMS go
#                     (default: native/domovoi-calls/target/android, what
#                     -Pdomovoi.calls.fromSource reads by default)
#   DC_NO_FETCH=1     never clone a missing source (sources.sh)
#   DOMOVOI_NO_COMPARE=1  write the libraries and BUILD-INFO.txt, don't compare
#                     (the canonical build compares, compare.py)
set -euo pipefail

# ── Pins ─────────────────────────────────────────────────────────────────
NDK_REVISION=29.0.14206865    # NDK r29, as native/domovoi-tor's
ANDROID_API=26                # the app's minSdk
ALL_ABIS=(arm64-v8a armeabi-v7a x86_64 x86)
export SOURCE_DATE_EPOCH=1764201600   # 2025-11-27T00:00:00Z
export LC_ALL=C TZ=UTC

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
# shellcheck source=sources.sh
source "$here/sources.sh"
out=${DOMOVOI_CALLS_OUT:-$here/target/android}
record=$repo/android/native/domovoi-calls
install=no
[ "${1:-}" = "--install" ] && install=yes
# Before the long build: --install records the source commit, so it needs a clean one.
[ "$install" = yes ] && dc_source_line "$here" strict >/dev/null
die() { echo "build-android.sh: $*" >&2; exit 1; }
# The Android hashes in android/native/ are the canonical ones: built on Linux
# by two unlike builders and recorded by native/canonical/build.sh record
# (native/canonical/README.md). A build here still compares with them.
[ "$install" = yes ] && die "--install doesn't record Android libraries any more: native/canonical/build.sh builds them on Linux, and the hashes both of its builders agree on are recorded (native/canonical/README.md, \"Recording new hashes\")"

ndk=${ANDROID_NDK_HOME:-}
if [ -z "$ndk" ]; then
  for c in "${ANDROID_HOME:-}/ndk/$NDK_REVISION" "${ANDROID_SDK_ROOT:-}/ndk/$NDK_REVISION" "$HOME/Library/Android/sdk/ndk/$NDK_REVISION" "$HOME/Android/Sdk/ndk/$NDK_REVISION"; do
    [ -d "$c" ] && { ndk=$c; break; }
  done
fi
[ -n "$ndk" ] && [ -f "$ndk/source.properties" ] || die "needs NDK $NDK_REVISION (set ANDROID_NDK_HOME)"
grep -q "Pkg.Revision = $NDK_REVISION" "$ndk/source.properties" || die "$ndk is not NDK $NDK_REVISION"
case "$(uname -s)" in
  Darwin) host=darwin-x86_64 ;;
  Linux) host=linux-x86_64 ;;
  *) die "a Mac or Linux" ;;
esac
bin=$ndk/toolchains/llvm/prebuilt/$host/bin
[ -x "$bin/clang" ] || die "no clang in $bin"

read -r -a abis <<< "$(echo "${ABIS:-${ALL_ABIS[*]}}" | tr ',' ' ')"
dc_sources "$here"

built=$(mktemp -d)
trap 'rm -rf "$built"' EXIT
cat > "$built/exports.map" <<'MAP'
{
  global:
    Java_com_domovoi_app_calls_direct_NativeCalls_*;
    dc_*;
  local:
    *;
};
MAP
for abi in "${abis[@]}"; do
  case "$abi" in
    arm64-v8a) triple=aarch64-linux-android; arch=arm64 ;;
    armeabi-v7a) triple=armv7a-linux-androideabi; arch=armv7 ;;
    x86_64) triple=x86_64-linux-android; arch=x86_64 ;;
    x86) triple=i686-linux-android; arch=x86 ;;
    *) die "unknown ABI $abi" ;;
  esac
  echo "== $abi"
  # The objects are built in the same place every time (the prefix maps
  # name it /build), so no path of this machine is in them.
  obj=$here/target/android-obj/$abi
  rm -rf "$obj"
  cc="$bin/clang --target=$triple$ANDROID_API"
  # shellcheck disable=SC2046
  dc_compile "$here" "$obj" android "$arch" "$cc" -O2 -g0 -fPIC -fvisibility=hidden -ffunction-sections \
    -fdata-sections -fno-ident -DNDEBUG $(dc_prefix_maps "$here" "$obj")
  mkdir -p "$built/jniLibs/$abi"
  # 16 KB pages (Android 15+; the app's checkNativeAlignment), only the API
  # exported, a content-derived build id.
  # shellcheck disable=SC2046
  $cc -shared -o "$built/jniLibs/$abi/libdomovoi_calls.so" $(cat "$obj/objects.txt") \
    -Wl,-soname,libdomovoi_calls.so -Wl,--version-script="$built/exports.map" -Wl,--gc-sections \
    -Wl,-z,max-page-size=16384 -Wl,-z,noexecstack -Wl,-z,relro -Wl,-z,now -Wl,--build-id=sha1 \
    -Wl,--hash-style=gnu -lm -ldl -s
  "$bin/llvm-strip" --strip-all --remove-section=.comment "$built/jniLibs/$abi/libdomovoi_calls.so"
done

( cd "$built" && find jniLibs -name '*.so' | LC_ALL=C sort | xargs shasum -a 256 ) > "$built/SHA256SUMS"
cat "$built/SHA256SUMS"
( cd "$built" && for abi in "${abis[@]}"; do
    printf '%s: %s bytes\n' "$abi" "$(wc -c < "jniLibs/$abi/libdomovoi_calls.so" | tr -d ' ')"
  done )
mkdir -p "$out"
for abi in "${abis[@]}"; do
  mkdir -p "$out/jniLibs/$abi"
  cp "$built/jniLibs/$abi/libdomovoi_calls.so" "$out/jniLibs/$abi/"
done
cp "$built/SHA256SUMS" "$out/SHA256SUMS"
echo "built into $out"
# What built these, beside them in the output folder: the canonical build
# (native/canonical/build.sh) records it with the hashes. sbom.py reads the
# C libraries' lines from the recorded copy.
{
  echo "libdomovoi_calls.so $DC_VERSION, built by native/domovoi-calls/build-android.sh"
  dc_source_line "$here"
  echo "NDK: $NDK_REVISION ($("$bin/clang" --version | head -1))"
  echo "API: $ANDROID_API"
  for spec in "${DC_PINS[@]}"; do
    IFS='|' read -r name _url commit desc <<<"$spec"
    echo "$name: $commit ($desc)"
  done
} > "$out/BUILD-INFO.txt"
# DOMOVOI_NO_COMPARE=1: as native/domovoi-tor/build-android.sh.
if [ "${DOMOVOI_NO_COMPARE:-0}" = 1 ]; then
  echo "not compared with $record/SHA256SUMS (DOMOVOI_NO_COMPARE=1)"
elif [ ! -f "$record/SHA256SUMS" ]; then
  die "no $record/SHA256SUMS to compare with"
elif diff <(grep -E "$(printf '%s/|' "${abis[@]}" | sed 's/|$//')" "$record/SHA256SUMS") "$built/SHA256SUMS"; then
  echo "same as the published libraries ($record/SHA256SUMS)"
else
  die "differs from $record/SHA256SUMS"
fi
