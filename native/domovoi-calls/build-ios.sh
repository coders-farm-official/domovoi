#!/usr/bin/env bash
# Builds calls from away's native library (the direct link, libsodium,
# libopus 1.5.2, libuv, libudx) as static libraries for the iPhone and the
# Simulator, packages them with the C header as DomovoiCalls.xcframework
# (module DomovoiCallsFFI), and zips that (DomovoiCalls.xcframework.zip,
# reproducibly), into native/domovoi-calls/target/ios/. The xcframework
# isn't in git: the local package ios/Vendor/domovoi-calls fetches the
# published zip (the domovoi-calls-<version> release of
# coders-farm-official/domovoi-models) and SwiftPM checks it against the
# checksum in its Package.swift. This script holds its build to
# ios/Vendor/domovoi-calls/SHA256SUMS. See README.md beside this file.
#
#   bash native/domovoi-calls/build-ios.sh            # build, compare with SHA256SUMS
#   bash native/domovoi-calls/build-ios.sh --install  # ...and record this build as the new
#                                                     # SHA256SUMS, BUILD-INFO.txt and
#                                                     # Package.swift checksum (a new release)
#
# To build the app against this build instead of the release:
#   DOMOVOI_CALLS_XCFRAMEWORK=../../../native/domovoi-calls/target/ios/DomovoiCalls.xcframework.zip
# (relative to ios/Vendor/domovoi-calls; ios/Vendor/README.md says more).
#
# Environment:
#   DOMOVOI_CALLS_IOS_OUT  where DomovoiCalls.xcframework(.zip) and the build's
#                          SHA256SUMS go (default: native/domovoi-calls/target/ios)
#   DC_NO_FETCH=1          never clone a missing source (sources.sh)
#
# Runs on a Mac with Xcode (xcrun clang, ld, libtool, lipo, xcodebuild).
set -euo pipefail

# ── Pins ─────────────────────────────────────────────────────────────────
# The app's deployment target (ios/project.yml), as native/domovoi-tor's.
IOS_DEPLOYMENT_TARGET=18.0
export SOURCE_DATE_EPOCH=1764201600   # 2025-11-27T00:00:00Z
export ZERO_AR_DATE=1                 # Apple's ar/libtool: no member dates
export LC_ALL=C TZ=UTC

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
# shellcheck source=sources.sh
source "$here/sources.sh"
out=${DOMOVOI_CALLS_IOS_OUT:-$here/target/ios}
record=$repo/ios/Vendor/domovoi-calls
install=no
[ "${1:-}" = "--install" ] && install=yes
# Before the long build: --install records the source commit, so it needs a clean one.
[ "$install" = yes ] && dc_source_line "$here" strict >/dev/null
die() { echo "build-ios.sh: $*" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || die "needs a Mac with Xcode"
command -v xcodebuild >/dev/null || die "needs Xcode (xcodebuild)"
grep -q "IPHONEOS_DEPLOYMENT_TARGET: \"$IOS_DEPLOYMENT_TARGET\"" "$repo/ios/project.yml" \
  || die "ios/project.yml's IPHONEOS_DEPLOYMENT_TARGET is not $IOS_DEPLOYMENT_TARGET: change the pin here to match"
dc_sources "$here"

built=$(mktemp -d)
trap 'rm -rf "$built"' EXIT
# The API: every DC_API function the header declares.
grep -oE 'DC_API [^(]*[ *]dc_[a-z_0-9]+\(' "$here/include/domovoi_calls.h" | sed -E 's/.*[ *](dc_[a-z_0-9]+)\($/_\1/' \
  | LC_ALL=C sort -u > "$built/exports.txt"
[ "$(wc -l < "$built/exports.txt")" -gt 20 ] || die "couldn't read the API from include/domovoi_calls.h"

# One slice: every source compiled, then linked into ONE relocatable object
# exporting only the dc_* API (ld -r turns every other symbol, all hidden
# at compile time, into a local one), so libsodium's, libuv's and libopus's
# names can't clash with anything else the app links. Then a static
# library of that object, stripped of local symbols and debug info.
slice() { # name target sdk arch
  local name=$1 target=$2 sdk=$3 arch=$4 obj
  echo "== $name"
  obj=$here/target/ios-obj/$name
  rm -rf "$obj"
  local sysroot cc
  sysroot=$(xcrun --sdk "$sdk" --show-sdk-path)
  cc="$(xcrun --sdk "$sdk" -f clang) -target $target -isysroot $sysroot"
  # shellcheck disable=SC2046
  dc_compile "$here" "$obj" ios "$arch" "$cc" -O2 -g0 -fPIC -fvisibility=hidden -ffunction-sections \
    -fdata-sections -fno-ident -DNDEBUG $(dc_prefix_maps "$here" "$obj")
  mkdir -p "$built/$name"
  # shellcheck disable=SC2046
  xcrun --sdk "$sdk" ld -r -arch "$([ "$arch" = arm64 ] && echo arm64 || echo x86_64)" \
    -exported_symbols_list "$built/exports.txt" -o "$built/$name/domovoi_calls.o" $(cat "$obj/objects.txt")
  # No batched UDP system calls: Apple's sendmsg_x and recvmsg_x (the libuv
  # patch, native/domovoi-calls/patches/, removes them) and Linux's
  # sendmmsg/recvmmsg (which a Mac doesn't have) must not be imported.
  if xcrun --sdk "$sdk" nm -u "$built/$name/domovoi_calls.o" | grep -E '^_(sendmsg_x|recvmsg_x|sendmmsg|recvmmsg)$'; then
    die "$name imports a batched UDP system call (see sources.sh, dc_patch_udp)"
  fi
  xcrun --sdk "$sdk" libtool -static -D -o "$built/$name/libdomovoi_calls.a" "$built/$name/domovoi_calls.o" 2>/dev/null
  xcrun --sdk "$sdk" strip -S -x "$built/$name/libdomovoi_calls.a" -o "$built/$name/libdomovoi_calls.stripped.a" 2>/dev/null
  mv "$built/$name/libdomovoi_calls.stripped.a" "$built/$name/libdomovoi_calls.a"
}

slice device "arm64-apple-ios$IOS_DEPLOYMENT_TARGET" iphoneos arm64
slice sim-arm64 "arm64-apple-ios$IOS_DEPLOYMENT_TARGET-simulator" iphonesimulator arm64
slice sim-x86_64 "x86_64-apple-ios$IOS_DEPLOYMENT_TARGET-simulator" iphonesimulator x86_64
mkdir -p "$built/ios" "$built/sim" "$built/headers/DomovoiCallsFFI"
cp "$built/device/libdomovoi_calls.a" "$built/ios/"
lipo -create "$built/sim-arm64/libdomovoi_calls.a" "$built/sim-x86_64/libdomovoi_calls.a" -output "$built/sim/libdomovoi_calls.a"
# The header and module map in Headers/DomovoiCallsFFI/, not at the root of
# Headers/: Xcode copies every static xcframework's Headers/ into one
# Products/include/, so two of them each with a root module.modulemap (this
# and DomovoiTor's) fail the app's build ("Multiple commands produce
# .../include/module.modulemap"). Clang finds a module's map in the include
# folder's subfolder named after the module, so `import DomovoiCallsFFI` is
# unchanged.
cp "$here/include/domovoi_calls.h" "$here/include/module.modulemap" "$built/headers/DomovoiCallsFFI/"

xcodebuild -create-xcframework \
  -library "$built/ios/libdomovoi_calls.a" -headers "$built/headers" \
  -library "$built/sim/libdomovoi_calls.a" -headers "$built/headers" \
  -output "$built/DomovoiCalls.xcframework" >/dev/null
# xcodebuild lists the two slices in either order from one run to the next;
# written out here, in a fixed one, so the bytes don't change.
cat > "$built/DomovoiCalls.xcframework/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>AvailableLibraries</key>
	<array>
		<dict>
			<key>BinaryPath</key>
			<string>libdomovoi_calls.a</string>
			<key>HeadersPath</key>
			<string>Headers</string>
			<key>LibraryIdentifier</key>
			<string>ios-arm64</string>
			<key>LibraryPath</key>
			<string>libdomovoi_calls.a</string>
			<key>SupportedArchitectures</key>
			<array>
				<string>arm64</string>
			</array>
			<key>SupportedPlatform</key>
			<string>ios</string>
		</dict>
		<dict>
			<key>BinaryPath</key>
			<string>libdomovoi_calls.a</string>
			<key>HeadersPath</key>
			<string>Headers</string>
			<key>LibraryIdentifier</key>
			<string>ios-arm64_x86_64-simulator</string>
			<key>LibraryPath</key>
			<string>libdomovoi_calls.a</string>
			<key>SupportedArchitectures</key>
			<array>
				<string>arm64</string>
				<string>x86_64</string>
			</array>
			<key>SupportedPlatform</key>
			<string>ios</string>
			<key>SupportedPlatformVariant</key>
			<string>simulator</string>
		</dict>
	</array>
	<key>CFBundlePackageType</key>
	<string>XFWK</string>
	<key>XCFrameworkFormatVersion</key>
	<string>1.0</string>
</dict>
</plist>
PLIST

# The zip SwiftPM downloads, the same bytes from every build: fixed dates
# (UTC) and modes, a sorted list, no extra attributes (zip -X).
find "$built/DomovoiCalls.xcframework" -type d -exec chmod 755 {} +
find "$built/DomovoiCalls.xcframework" -type f -exec chmod 644 {} +
find "$built/DomovoiCalls.xcframework" -exec env TZ=UTC touch -h -t 202511270000.00 {} +
( cd "$built" && find DomovoiCalls.xcframework | LC_ALL=C sort | TZ=UTC zip -X -9 -q -@ DomovoiCalls.xcframework.zip )

sums() {
  ( cd "$1" && find DomovoiCalls.xcframework -type f | LC_ALL=C sort | xargs shasum -a 256
    shasum -a 256 DomovoiCalls.xcframework.zip )
}
sums "$built" > "$built/SHA256SUMS"
cat "$built/SHA256SUMS"
( cd "$built" && find DomovoiCalls.xcframework -name '*.a' | LC_ALL=C sort | while read -r a; do
    printf '%s: %s bytes (%s)\n' "$a" "$(stat -f %z "$a")" "$(lipo -archs "$a")"
  done
  printf 'DomovoiCalls.xcframework.zip: %s bytes\n' "$(stat -f %z DomovoiCalls.xcframework.zip)" )

mkdir -p "$out"
rm -rf "$out/DomovoiCalls.xcframework"
cp -R "$built/DomovoiCalls.xcframework" "$out/"
cp "$built/DomovoiCalls.xcframework.zip" "$built/SHA256SUMS" "$out/"
echo "built into $out"
zipsum=$(awk '$2 == "DomovoiCalls.xcframework.zip" { print $1 }' "$built/SHA256SUMS")
if [ "$install" = yes ]; then
  cp "$built/SHA256SUMS" "$record/SHA256SUMS"
  {
    echo "DomovoiCalls.xcframework (libdomovoi_calls.a) $DC_VERSION, built by native/domovoi-calls/build-ios.sh"
    dc_source_line "$here" strict
    echo "Xcode: $(xcodebuild -version | tr '\n' ' ' | sed 's/ $//')"
    echo "clang: $(xcrun clang --version | head -1)"
    echo "targets: arm64-apple-ios; arm64 and x86_64 Simulator (one universal Simulator library)"
    echo "IPHONEOS_DEPLOYMENT_TARGET: $IOS_DEPLOYMENT_TARGET"
    for spec in "${DC_PINS[@]}"; do
      IFS='|' read -r name _url commit desc <<<"$spec"
      echo "$name: $commit ($desc)"
    done
    echo "patch: libuv src/unix/udp.c, $DC_UDP_PATCH (no sendmsg_x/recvmsg_x): git blob $DC_UDP_C_PRISTINE becomes $DC_UDP_C_PATCHED; patch file git blob $(git hash-object "$here/$DC_UDP_PATCH")"
  } > "$record/BUILD-INFO.txt"
  sed -i '' -E "s/^let checksum = \"[0-9a-f]{64}\"/let checksum = \"$zipsum\"/" "$record/Package.swift"
  grep -q "^let checksum = \"$zipsum\"" "$record/Package.swift" || die "couldn't set the checksum in $record/Package.swift"
  echo "recorded in $record (SHA256SUMS, BUILD-INFO.txt, Package.swift): publish it as a new release (README.md, \"Releases\")"
elif [ ! -f "$record/SHA256SUMS" ]; then
  echo "no $record/SHA256SUMS yet: nothing to compare with (--install records one)"
elif diff "$record/SHA256SUMS" "$built/SHA256SUMS"; then
  echo "same as the published xcframework ($record/SHA256SUMS)"
else
  die "differs from $record/SHA256SUMS"
fi
