#!/usr/bin/env bash
# Builds the phone app's two native libraries, libdomovoi_tor.so (away
# chat's Tor: native/domovoi-tor) and libdomovoi_calls.so (calls:
# native/domovoi-calls), for every ABI the app ships, the canonical way: on
# Linux, from tools pinned by content (pins.sh), with the network used only
# to fetch and check those tools and the sources, never while building.
# README.md beside this file says why and what checks the result.
#
#   bash native/canonical/build.sh fetch   # network: the NDK zip (SHA-256),
#                                          # the Rust toolchain, cargo-ndk,
#                                          # the Tor crate's dependencies
#   bash native/canonical/build.sh build   # no network needed (the container
#                                          # builder runs it with none)
#   bash native/canonical/build.sh all     # both
#
# Environment:
#   WORK         where the tools, caches and the output go
#                (default: native/canonical/work; outside the sources' trees)
#   BUILDER      a name for BUILD-INFO.txt (runner, container, ...)
#
# Output: $WORK/out/<lib>/jniLibs/<abi>/libdomovoi_<lib>.so, one
# $WORK/out/SHA256SUMS over all eight (paths "tor/jniLibs/<abi>/...") and
# $WORK/out/BUILD-INFO.txt. compare.py checks them against
# android/native/domovoi-{tor,calls}/SHA256SUMS.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd "$here/../.." && pwd -P)
# shellcheck source=pins.sh
. "$here/pins.sh"
die() { echo "canonical/build.sh: $*" >&2; exit 1; }

[ "$(uname -s)" = Linux ] || die "the canonical libraries are built on Linux only (README.md)"
[ "$(uname -m)" = x86_64 ] || die "the NDK pinned here is the linux-x86_64 one"

WORK=${WORK:-$here/work}
mkdir -p "$WORK"
WORK=$(cd "$WORK" && pwd -P)
BUILDER=${BUILDER:-unnamed}
export RUSTUP_HOME=$WORK/rustup
export CARGO_HOME=$WORK/cargo
export PATH=$CARGO_HOME/bin:$PATH
NDK=$WORK/ndk/android-ndk-r29
export ANDROID_NDK_HOME=$NDK

fetch() {
  for t in curl unzip sha256sum git; do command -v "$t" >/dev/null || die "needs $t"; done
  # The NDK, by content.
  if [ ! -f "$NDK/source.properties" ]; then
    mkdir -p "$WORK/dl" "$WORK/ndk"
    curl -fsSL --retry 3 -o "$WORK/dl/$NDK_ZIP" "$NDK_URL"
    echo "$NDK_SHA256  $WORK/dl/$NDK_ZIP" | sha256sum -c --quiet - || die "$NDK_ZIP is not the pinned file"
    unzip -q "$WORK/dl/$NDK_ZIP" -d "$WORK/ndk"
    rm -f "$WORK/dl/$NDK_ZIP"
  fi
  grep -q "^Pkg.Revision = $NDK_REVISION\$" "$NDK/source.properties" || die "the NDK unpacked is not $NDK_REVISION"

  # Rust: rustup (the runner's, or the container's Debian package) installs
  # the toolchain into $WORK and checks each component's SHA-256 against
  # the release manifest; the commit hash is checked below.
  command -v rustup >/dev/null || die "needs rustup"
  rustup toolchain install "$RUST_VERSION" --profile minimal --no-self-update \
    --target "$(IFS=,; echo "${RUST_TARGETS[*]}")"
  rustup default "$RUST_VERSION"
  check_rust

  # cargo-ndk, with its own lock file.
  if ! cargo ndk --version 2>/dev/null | grep -q "^cargo-ndk $CARGO_NDK_VERSION\b"; then
    cargo install cargo-ndk --version "$CARGO_NDK_VERSION" --locked
  fi

  # The sources: the calls library's submodules, at their pins.
  git -C "$repo" submodule update --init native/domovoi-calls
  # The Tor crate's dependencies, each checked against Cargo.lock.
  (cd "$repo/native/domovoi-tor" && cargo fetch --locked)
  echo "fetched into $WORK"
}

check_rust() {
  local vv
  vv=$(rustc -vV)
  echo "$vv" | grep -qx "release: $RUST_VERSION" || die "rustc is not $RUST_VERSION: $vv"
  echo "$vv" | grep -qx "commit-hash: $RUST_COMMIT" || die "rustc's commit is not $RUST_COMMIT: $vv"
}

build() {
  check_rust
  [ -f "$NDK/source.properties" ] || die "no NDK in $WORK: run fetch first"
  # Nothing from the network from here on: cargo works from what fetch
  # checked into $CARGO_HOME (with --locked in build-android.sh, that is
  # --frozen), and the calls build never clones.
  export CARGO_NET_OFFLINE=true DC_NO_FETCH=1
  local out=$WORK/out
  rm -rf "$out"
  mkdir -p "$out"
  # Each script compares with the hashes the repository records and stops
  # on a difference; here that comparison is compare.py's job (a build of
  # new bytes, to be recorded, must still finish), so its verdict is only
  # logged.
  for lib in "${LIBS[@]}"; do
    ABIS="${ABIS[*]}" DOMOVOI_TOR_OUT="$out/tor" DOMOVOI_CALLS_OUT="$out/calls" \
      bash "$repo/native/domovoi-$lib/build-android.sh" > "$out/build-$lib.log" 2>&1 \
      || echo "build-android.sh ($lib): $(tail -1 "$out/build-$lib.log")"
    for abi in "${ABIS[@]}"; do
      [ -f "$out/$lib/jniLibs/$abi/libdomovoi_$lib.so" ] \
        || { tail -40 "$out/build-$lib.log" >&2; die "$lib: no library for $abi"; }
    done
  done
  ( cd "$out" && find tor calls -name '*.so' | LC_ALL=C sort | xargs sha256sum ) > "$out/SHA256SUMS"
  {
    echo "libdomovoi_tor.so and libdomovoi_calls.so, built by native/canonical/build.sh"
    echo "builder: $BUILDER ($(. /etc/os-release && echo "$PRETTY_NAME"), $(uname -srm))"
    echo "source: commit $(git -C "$repo" rev-parse HEAD)"
    echo "rustc -vV:"; rustc -vV | sed 's/^/  /'
    echo "cargo-ndk: $(cargo ndk --version | head -1)"
    echo "NDK: $NDK_REVISION ($NDK_ZIP, SHA-256 $NDK_SHA256)"
    echo "calls sources: $(git -C "$repo" submodule status native/domovoi-calls | awk '{print $2"@"$1}' | tr '\n' ' ')"
  } > "$out/BUILD-INFO.txt"
  cat "$out/SHA256SUMS"
  echo "built into $out"
}

case "${1:-}" in
  fetch) fetch ;;
  build) build ;;
  all) fetch; build ;;
  *) die "usage: build.sh fetch|build|all" ;;
esac
