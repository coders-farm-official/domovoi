#!/usr/bin/env bash
# Gathers one release of calls from away's native library for
# coders-farm-official/domovoi-models (README.md beside this file,
# "Releases"), from what build-android.sh and build-ios.sh built into
# native/domovoi-calls/target/, after checking every file against the hashes
# the repository records. Publishes nothing: it prints the `gh release
# create` line for whoever publishes (the owner says yes to each release),
# and what to change in the repository once it is published.
#
#   bash native/domovoi-calls/release-assets.sh OUT
#
# A release of one platform's build of the same sources is named with a
# suffix, as Android's canonical Linux build is domovoi-calls-1.0.2-linux1:
#   DC_RELEASE_SUFFIX=-apple1 DC_RELEASE_PLATFORMS=ios bash native/domovoi-calls/release-assets.sh OUT
# DC_RELEASE_PLATFORMS=ios gathers only the iPhone's xcframework (the Android
# libraries are the -linux release's, built only by CI), and the tag becomes
# domovoi-calls-<DC_VERSION><DC_RELEASE_SUFFIX>.
#
# Into OUT:
#   libdomovoi_calls-<abi>.so     the four Android libraries
#   DomovoiCalls.xcframework.zip  the iPhone's, as SwiftPM downloads it
#   SHA256SUMS                    every asset's SHA-256
#   BUILD-INFO.txt                what built them (both platforms)
#   THIRD-PARTY-LICENSES.txt      the licence notices of what is built in
#   NOTES.md                      the release's notes
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
out=${1:?usage: release-assets.sh OUT}
die() { echo "release-assets.sh: $*" >&2; exit 1; }
DC_VERSION=$(sed -n 's/^DC_VERSION=//p' "$here/sources.sh")
suffix=${DC_RELEASE_SUFFIX:-}
platforms=${DC_RELEASE_PLATFORMS:-all}
case $platforms in all | ios) ;; *) die "DC_RELEASE_PLATFORMS is all or ios" ;; esac
# The name says what it holds: an iOS-only release is -apple<N>, and a full
# (all-platform) release has no suffix. Anything else is refused.
case $platforms in
  ios) [[ $suffix =~ ^-apple[0-9]+$ ]] || die "an iOS-only release needs DC_RELEASE_SUFFIX=-apple<N>, not '$suffix'" ;;
  all) [ -z "$suffix" ] || die "DC_RELEASE_SUFFIX is only for an iOS-only release (DC_RELEASE_PLATFORMS=ios)" ;;
esac
tag="domovoi-calls-$DC_VERSION$suffix"
android=$repo/android/native/domovoi-calls
ios=$repo/ios/Vendor/domovoi-calls
grep -qF "/$tag\"" "$ios/Package.swift" || die "ios/Vendor/domovoi-calls/Package.swift doesn't name $tag (release)"
[ "$platforms" = ios ] || grep -q "domovoi-calls $DC_VERSION\|libdomovoi_calls.so $DC_VERSION" "$android/BUILD-INFO.txt" \
  || die "android/native/domovoi-calls/BUILD-INFO.txt isn't $DC_VERSION's: build-android.sh --install"

mkdir -p "$out"
want() { awk -v p="$2" '$2 == p { print $1 }' "$1"; }
for abi in arm64-v8a armeabi-v7a x86_64 x86; do
  [ "$platforms" = ios ] && break
  src=$here/target/android/jniLibs/$abi/libdomovoi_calls.so
  [ -f "$src" ] || die "no $src: run build-android.sh"
  [ "$(shasum -a 256 "$src" | cut -d' ' -f1)" = "$(want "$android/SHA256SUMS" "jniLibs/$abi/libdomovoi_calls.so")" ] \
    || die "$src isn't the library android/native/domovoi-calls/SHA256SUMS records"
  cp "$src" "$out/libdomovoi_calls-$abi.so"
done
zip=$here/target/ios/DomovoiCalls.xcframework.zip
[ -f "$zip" ] || die "no $zip: run build-ios.sh"
zipsum=$(shasum -a 256 "$zip" | cut -d' ' -f1)
[ "$zipsum" = "$(want "$ios/SHA256SUMS" DomovoiCalls.xcframework.zip)" ] || die "$zip isn't the one ios/Vendor/domovoi-calls/SHA256SUMS records"
grep -q "^let checksum = \"$zipsum\"" "$ios/Package.swift" || die "Package.swift's checksum isn't $zipsum"
cp "$zip" "$out/"
if [ "$platforms" = ios ]; then
  cp "$ios/BUILD-INFO.txt" "$out/BUILD-INFO.txt"
else
  {
    echo "== Android (android/native/domovoi-calls/BUILD-INFO.txt)"
    cat "$android/BUILD-INFO.txt"
    echo
    echo "== iPhone (ios/Vendor/domovoi-calls/BUILD-INFO.txt)"
    cat "$ios/BUILD-INFO.txt"
  } > "$out/BUILD-INFO.txt"
fi
cp "$here/THIRD-PARTY-LICENSES.txt" "$out/THIRD-PARTY-LICENSES.txt"
( cd "$out" && ls $([ "$platforms" = ios ] || echo 'libdomovoi_calls-*.so') DomovoiCalls.xcframework.zip BUILD-INFO.txt THIRD-PARTY-LICENSES.txt \
    | LC_ALL=C sort | xargs shasum -a 256 ) > "$out/SHA256SUMS"

so_rows=$(for abi in arm64-v8a armeabi-v7a x86_64 x86; do
  printf '| `libdomovoi_calls-%s.so` | Android, %s | `%s` |\n' "$abi" "$abi" "$(want "$out/SHA256SUMS" "libdomovoi_calls-$abi.so")"
done)
cat > "$out/NOTES.md" <<NOTES
Calls from away's native library for the Domovoi phone apps, $DC_VERSION: the phone's side of the house's direct link (UDX, secret-stream's Noise XX with the call's psk mixed in, its unordered messages) and the call codec (libopus 1.5.2: 16 kHz mono, 20 ms, 24 kbit/s, in-band FEC and DTX), built from the Domovoi repository's \`native/domovoi-calls\` by its own build scripts.

**Why this release exists:** the built libraries are kept out of the Domovoi repository's history. The repository holds only their SHA-256 hashes, what built them, and the build scripts. The Android app's Gradle build downloads the library for each ABI it packages from here and stops on any hash other than the one in \`android/native/domovoi-calls/SHA256SUMS\`. The iPhone app's Swift package (\`ios/Vendor/domovoi-calls\`) downloads the xcframework zip and SwiftPM refuses it unless it matches the checksum in its \`Package.swift\`.

| File | What | SHA-256 |
|---|---|---|
$so_rows
| \`DomovoiCalls.xcframework.zip\` | iPhone and Simulator (static libraries, module \`DomovoiCallsFFI\`) | \`$zipsum\` |

\`SHA256SUMS\` lists every asset, and \`BUILD-INFO.txt\` says what built them (the NDK, Xcode, the deployment targets, and the exact commit of each library inside). The builds are reproducible: \`bash native/domovoi-calls/build-android.sh\` and \`bash native/domovoi-calls/build-ios.sh\` at the same commit, with the pinned toolchain, give the same bytes and say so. F-Droid builds the Android library from source this way and never downloads it.

**What is inside, and its licence:** Domovoi's own code (MIT), libsodium 1.0.21 (ISC), libopus 1.5.2 (BSD-3-Clause), libuv 1.51.0 (MIT) and libudx (Apache-2.0), each at the commit the house's own fast-transfer helper uses. The Android libraries compile every one of them unmodified. The iPhone's libuv carries one small patch to src/unix/udp.c (native/domovoi-calls/patches/): Apple's builds send with sendmsg and never call the undeclared sendmsg_x or recvmsg_x system calls, which App Review's scanners can flag as private API. Every licence text is in \`THIRD-PARTY-LICENSES.txt\`.
NOTES
if [ "$platforms" = ios ]; then
cat > "$out/NOTES.md" <<NOTES
The iPhone's build of calls from away's native library for the Domovoi apps, $DC_VERSION$suffix: the same sources as \`domovoi-calls-$DC_VERSION\` (the library's own version string is still $DC_VERSION; the repository's \`native/domovoi-calls/src\` and \`include\` are byte for byte the same), with one change to the build: libuv's \`src/unix/udp.c\` is compiled with a small patch (\`native/domovoi-calls/patches/libuv-darwin-no-sendmsg_x.patch\`), so the iPhone never imports Apple's undeclared \`sendmsg_x\` and \`recvmsg_x\`, which App Review's scanners can flag as private API. It sends one datagram per \`sendmsg\` and never batch-receives (libudx always read with \`recvmsg\`). The build stops if a slice imports \`_sendmsg_x\`, \`_recvmsg_x\`, \`_sendmmsg\` or \`_recvmmsg\`. \`domovoi-calls-$DC_VERSION\` linked the first two.

**Only the iPhone:** this release holds no Android library. Android's are \`domovoi-calls-$DC_VERSION-linux1\`, built by CI, and compile libuv untouched.

| File | What | SHA-256 |
|---|---|---|
| \`DomovoiCalls.xcframework.zip\` | iPhone and Simulator (static libraries, module \`DomovoiCallsFFI\`) | \`$zipsum\` |

\`SHA256SUMS\` lists every asset, and \`BUILD-INFO.txt\` says what built it (Xcode, the deployment target, the source commit named by \`source:\`, each library's commit, and the patch's git blob ids). The build is reproducible: \`bash native/domovoi-calls/build-ios.sh\` at the \`$tag-src\` commit, with the pinned toolchain, gives the same bytes and says so. The iPhone app's Swift package (\`ios/Vendor/domovoi-calls\`) downloads the xcframework zip and SwiftPM refuses it unless it matches the checksum in its \`Package.swift\`.

**What is inside, and its licence:** Domovoi's own code (MIT), libsodium 1.0.21 (ISC), libopus 1.5.2 (BSD-3-Clause), libuv 1.51.0 (MIT, with the patch above) and libudx (Apache-2.0), each at the commit the house's own fast-transfer helper uses. Every licence text is in \`THIRD-PARTY-LICENSES.txt\`.
NOTES
fi

echo "== $out"
ls -l "$out"
cat "$out/SHA256SUMS"
cat <<CMD

Publish (the owner's yes first; never from CI):
  gh release create $tag -R coders-farm-official/domovoi-models \\
    --title "Calls from away's native library $DC_VERSION$suffix, built for the Domovoi apps" \\
    --notes-file "$out/NOTES.md" \\
    $(cd "$out" && ls $([ "$platforms" = ios ] || echo 'libdomovoi_calls-*.so') DomovoiCalls.xcframework.zip SHA256SUMS BUILD-INFO.txt THIRD-PARTY-LICENSES.txt | LC_ALL=C sort | sed "s|^|\"$out/|; s|\$|\"|" | tr '\n' ' ')

Tag the source commit that BUILD-INFO.txt's source: line names (the owner pushes it):
  git tag $tag-src <that commit> && git push origin $tag-src

$([ "$platforms" = ios ] && echo "Then ios/Vendor/domovoi-calls/Package.swift names $tag (published = true); Android is untouched." || echo "Then, in one change: android/app/build.gradle.kts, domovoiCallsRelease = \"$tag\";
ios/Vendor/domovoi-calls/Package.swift, published = true.")
CMD
