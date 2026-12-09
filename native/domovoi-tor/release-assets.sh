#!/usr/bin/env bash
# Gathers one release of away chat's Tor binaries for
# coders-farm-official/domovoi-models (README.md beside this file,
# "Releases"), from what build-android.sh and build-ios.sh built into
# native/domovoi-tor/target/, after checking every file against the hashes
# the repository records. Publishes nothing: it prints the `gh release
# create` line for whoever publishes (the owner says yes to each release).
#
#   bash native/domovoi-tor/release-assets.sh OUT
#   DTOR_RELEASE_SUFFIX=-pq1 bash native/domovoi-tor/release-assets.sh OUT
#
# The tag is domovoi-tor-arti-<arti-client version>. A rebuild with the same
# Arti (our own changes to the crate, or another dependency's fix) can't
# reuse that tag, whose assets are already published and pinned: it gets a
# suffix, DTOR_RELEASE_SUFFIX (`-pq1`, `-pq2`, ...: a dash, then lowercase
# letters and digits), as domovoi-tor-arti-0.49.0-pq1.
#
# Into OUT:
#   libdomovoi_tor-<abi>.so            the four Android libraries
#   DomovoiTor.xcframework.zip         the iPhone's, as SwiftPM downloads it
#   SHA256SUMS                         every asset's SHA-256
#   BUILD-INFO.txt                     what built them (both platforms)
#   THIRD-PARTY-LICENSES-android.txt   the licence notices of every crate
#   THIRD-PARTY-LICENSES-ios.txt       built into each
#   NOTES.md                           the release's notes
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
out=${1:?usage: release-assets.sh OUT}
die() { echo "release-assets.sh: $*" >&2; exit 1; }

arti=$(grep -A1 '^name = "arti-client"' "$here/Cargo.lock" | sed -n 's/^version = "\(.*\)"/\1/p')
suffix=${DTOR_RELEASE_SUFFIX:-}
[ -z "$suffix" ] || [[ "$suffix" =~ ^-[a-z0-9]+$ ]] || die "DTOR_RELEASE_SUFFIX must be a dash, then lowercase letters and digits (e.g. -pq1), not '$suffix'"
tag="domovoi-tor-arti-$arti$suffix"
android=$repo/android/native/domovoi-tor
ios=$repo/ios/Vendor/domovoi-tor
grep -q "\"$tag\"" "$repo/android/app/build.gradle.kts" || die "android/app/build.gradle.kts doesn't name $tag (domovoiTorRelease)"
grep -q "/$tag\"" "$ios/Package.swift" || die "ios/Vendor/domovoi-tor/Package.swift doesn't name $tag (release)"

mkdir -p "$out"
want() { awk -v p="$2" '$2 == p { print $1 }' "$1"; }
for abi in arm64-v8a armeabi-v7a x86_64 x86; do
  src=$here/target/android/jniLibs/$abi/libdomovoi_tor.so
  [ -f "$src" ] || die "no $src: run build-android.sh"
  [ "$(shasum -a 256 "$src" | cut -d' ' -f1)" = "$(want "$android/SHA256SUMS" "jniLibs/$abi/libdomovoi_tor.so")" ] \
    || die "$src isn't the library android/native/domovoi-tor/SHA256SUMS records"
  cp "$src" "$out/libdomovoi_tor-$abi.so"
done
zip=$here/target/ios/DomovoiTor.xcframework.zip
[ -f "$zip" ] || die "no $zip: run build-ios.sh"
zipsum=$(shasum -a 256 "$zip" | cut -d' ' -f1)
[ "$zipsum" = "$(want "$ios/SHA256SUMS" DomovoiTor.xcframework.zip)" ] || die "$zip isn't the one ios/Vendor/domovoi-tor/SHA256SUMS records"
grep -q "^let checksum = \"$zipsum\"" "$ios/Package.swift" || die "Package.swift's checksum isn't $zipsum"
cp "$zip" "$out/"
{
  echo "== Android (android/native/domovoi-tor/BUILD-INFO.txt)"
  cat "$android/BUILD-INFO.txt"
  echo
  echo "== iPhone (ios/Vendor/domovoi-tor/BUILD-INFO.txt)"
  cat "$ios/BUILD-INFO.txt"
} > "$out/BUILD-INFO.txt"
cp "$repo/android/licences/domovoi-tor/THIRD-PARTY-LICENSES.txt" "$out/THIRD-PARTY-LICENSES-android.txt"
cp "$repo/ios/licences/notices/domovoi-tor/THIRD-PARTY-LICENSES.txt" "$out/THIRD-PARTY-LICENSES-ios.txt"
( cd "$out" && ls libdomovoi_tor-*.so DomovoiTor.xcframework.zip BUILD-INFO.txt THIRD-PARTY-LICENSES-*.txt \
    | LC_ALL=C sort | xargs shasum -a 256 ) > "$out/SHA256SUMS"

so_rows=$(for abi in arm64-v8a armeabi-v7a x86_64 x86; do
  printf '| `libdomovoi_tor-%s.so` | Android, %s | `%s` |\n' "$abi" "$abi" "$(want "$out/SHA256SUMS" "libdomovoi_tor-$abi.so")"
done)
cat > "$out/NOTES.md" <<NOTES
Away chat's Tor for the Domovoi phone apps: [Arti](https://gitlab.torproject.org/tpo/core/arti) (arti-client $arti, the Tor Project's Tor in Rust) as an embedded onion client, and ML-KEM-768 ([libcrux-ml-kem](https://github.com/cryspen/libcrux), FIPS 203) for away chat's hybrid handshake, built from the Domovoi repository's \`native/domovoi-tor\` crate by its own build scripts.

**Why this release exists:** the built libraries are kept out of the Domovoi repository's history. The repository holds only their SHA-256 hashes, what built them, and the build scripts. The Android app's Gradle build downloads the library for each ABI it packages from here and stops on any hash other than the one in \`android/native/domovoi-tor/SHA256SUMS\`. The iPhone app's Swift package (\`ios/Vendor/domovoi-tor\`) downloads the xcframework zip and SwiftPM refuses it unless it matches the checksum in its \`Package.swift\`. So a different file here would fail the build.

| File | What | SHA-256 |
|---|---|---|
$so_rows
| \`DomovoiTor.xcframework.zip\` | iPhone and Simulator (static libraries, module \`DomovoiTorFFI\`) | \`$zipsum\` |

\`SHA256SUMS\` lists every asset, and \`BUILD-INFO.txt\` says what built them (Rust, cargo-ndk, the NDK, Xcode, deployment targets). The builds are reproducible: \`bash native/domovoi-tor/build-android.sh\` and \`bash native/domovoi-tor/build-ios.sh\` at the same commit, with the pinned toolchain, give the same bytes and say so. F-Droid builds the Android library from source this way and never downloads it.

Arti changes only for a reason (a security fix or a feature away chat needs), not with every Arti release.

**Licence:** Arti is MIT OR Apache-2.0. Every crate built into the libraries is listed, with its own licence files, in \`THIRD-PARTY-LICENSES-android.txt\` and \`THIRD-PARTY-LICENSES-ios.txt\` (the same notices the apps show). Nearly all are MIT or Apache-2.0. ring is Apache-2.0 AND ISC, SQLite is public domain, Zstandard is BSD-3-Clause, and the Unicode tables are Unicode-3.0. A few crates are ISC, Zlib, BSD or CC0. One is under the Unlicense alone (async_executors 0.7.0). One is MPL-2.0, option-ext 0.2.0, compiled in unmodified; its source is https://crates.io/crates/option-ext/0.2.0.
NOTES

echo "== $out"
ls -l "$out"
cat "$out/SHA256SUMS"
cat <<CMD

Publish (the owner's yes first; never from CI):
  gh release create $tag -R coders-farm-official/domovoi-models \\
    --title "Away chat's Tor (arti-client $arti${suffix:+, rebuild ${suffix#-}}), built for the Domovoi apps" \\
    --notes-file "$out/NOTES.md" \\
    $(cd "$out" && ls libdomovoi_tor-*.so DomovoiTor.xcframework.zip SHA256SUMS BUILD-INFO.txt THIRD-PARTY-LICENSES-*.txt | LC_ALL=C sort | sed "s|^|\"$out/|; s|\$|\"|" | tr '\n' ' ')
CMD
