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
  # The NDK, by content. A folder already in WORK is used only if this
  # script unpacked it from the pinned zip (its stamp); a canonical run in CI
  # starts from an empty WORK anyway.
  if [ "$(cat "$WORK/ndk/.verified" 2>/dev/null)" != "$NDK_SHA256" ]; then
    rm -rf "$WORK/ndk"
    mkdir -p "$WORK/dl" "$WORK/ndk"
    curl -fsSL --retry 3 -o "$WORK/dl/$NDK_ZIP" "$NDK_URL"
    echo "$NDK_SHA256  $WORK/dl/$NDK_ZIP" | sha256sum -c --quiet - || die "$NDK_ZIP is not the pinned file"
    unzip -q "$WORK/dl/$NDK_ZIP" -d "$WORK/ndk"
    rm -f "$WORK/dl/$NDK_ZIP"
    echo "$NDK_SHA256" > "$WORK/ndk/.verified"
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
  # The pin first, so nothing from an unpinned toolchain runs.
  rust_manifest_line > /dev/null
  local vv
  vv=$(rustc -vV)
  echo "$vv" | grep -qx "release: $RUST_VERSION" || die "rustc is not $RUST_VERSION: $vv"
  echo "$vv" | grep -qx "commit-hash: $RUST_COMMIT" || die "rustc's commit is not $RUST_COMMIT: $vv"
}

# "rust manifest: <digest> (pinned)", or "(UNPINNED)" while pins.sh says
# unpinned (compare.py fails such a build); a digest that differs from the
# pin stops here. The digest is of what the release manifest says about
# every component (package, target, hash, xz_hash: one sorted line each),
# not of the file: each rustup writes its own copy of the manifest, and only
# those values are the release's.
rust_manifest_line() {
  local f got n
  f=$RUSTUP_HOME/toolchains/$RUST_VERSION-x86_64-unknown-linux-gnu/lib/rustlib/multirust-channel-manifest.toml
  [ -f "$f" ] || die "no release manifest in the toolchain ($f)"
  manifest_components "$f" > "$WORK/rust-components.txt"
  n=$(wc -l < "$WORK/rust-components.txt")
  [ "$n" -ge 10 ] || die "the release manifest lists only $n component hashes ($f)"
  got=$(sha256sum "$WORK/rust-components.txt" | cut -d' ' -f1)
  if [ "$RUST_MANIFEST_SHA256" = unpinned ]; then
    echo "::warning::the Rust release manifest is not pinned yet: its component digest is $got ($n lines; pins.sh RUST_MANIFEST_SHA256)" >&2
    echo "rust manifest: $got (UNPINNED)"
  else
    [ "$got" = "$RUST_MANIFEST_SHA256" ] || die "the Rust release manifest's component digest is $got, not the pinned $RUST_MANIFEST_SHA256"
    echo "rust manifest: $got (pinned)"
  fi
}

# "<package> <target> <kind> <value>", sorted, from a release manifest: every
# key ending in "hash" in a target section (hash, xz_hash, zst_hash, and any
# later kind), so an added download format changes the digest.
#
# This reads rustup's own rewrite of the manifest (it writes its parsed
# struct back out, dropping unknown keys), never the server's bytes. Every
# line must be one of the six shapes rustup writes, or the build stops: an
# empty line; a header of bare segments; a pkg target header whose target is
# in double quotes (rustup quotes a target with a dot or "*" in it); a bare
# key = "plain string"; a bare key = true|false; a bare key = a one-line list
# of plain strings. With no indentation, no quoted or escaped keys, no
# multi-line values and "target" always bare, what this awk reads is what a
# TOML reader reads. Hash values must be hex.
MANIFEST_LINE='^$|^\[\[?[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)*\]\]?$|^\[\[?pkg\.[A-Za-z0-9_-]+\.target\."[A-Za-z0-9_.*-]+"(\.[A-Za-z0-9_-]+)?\]\]?$|^[A-Za-z0-9_-]+ = "[^"\\]*"$|^[A-Za-z0-9_-]+ = (true|false)$|^[A-Za-z0-9_-]+ = \[("[^"\\]*"(, "[^"\\]*")*)?\]$'
manifest_components() {
  local bad
  bad=$(grep -Evn "$MANIFEST_LINE" "$1" | head -3) || true
  [ -z "$bad" ] || die "the release manifest has lines rustup doesn't write (not rustup's own copy): $bad"
  if grep -E '^[A-Za-z0-9_-]*hash = ' "$1" | grep -Evq '^[a-z_]*hash = "[0-9a-f]*"$'; then
    die "the release manifest has a hash that isn't hex: not rustup's own copy"
  fi
  awk '
    /^\[pkg\.[^]]+\.target\.[^]]+\]$/ {
      sec = substr($0, 6, length($0) - 6); i = index(sec, ".target.")
      pkg = substr(sec, 1, i - 1); tgt = substr(sec, i + 8); gsub(/"/, "", tgt); next
    }
    /^\[/ { pkg = ""; next }
    pkg != "" && $1 ~ /hash$/ && $2 == "=" { v = $3; gsub(/"/, "", v); if (v != "") print pkg, tgt, $1, v }
  ' "$1" | LC_ALL=C sort
}

build() {
  # The record names a commit: the sources must be that commit's, nothing
  # more (WORK is outside git's view: untracked files don't count).
  git -C "$repo" rev-parse --verify HEAD >/dev/null 2>&1 || die "$repo is not a git checkout: the record must name a commit"
  [ -z "$(git -C "$repo" status --porcelain --untracked-files=no)" ] \
    || die "the checkout has local changes not in commit $(git -C "$repo" rev-parse HEAD): a canonical build is of a commit"
  check_rust
  [ "$(cat "$WORK/ndk/.verified" 2>/dev/null)" = "$NDK_SHA256" ] || die "no verified NDK in $WORK: run fetch first"
  # Nothing from the network from here on: cargo works from what fetch
  # checked into $CARGO_HOME (with --locked in build-android.sh, that is
  # --frozen), and the calls build never clones.
  export CARGO_NET_OFFLINE=true DC_NO_FETCH=1
  local out=$WORK/out
  rm -rf "$out"
  mkdir -p "$out"
  # The scripts' own comparison with the recorded hashes is compare.py's
  # job here (a build of new bytes, to be recorded, must still finish), so
  # only that is skipped (DOMOVOI_NO_COMPARE); any other failure stops.
  for lib in "${LIBS[@]}"; do
    ABIS="${ABIS[*]}" DOMOVOI_TOR_OUT="$out/tor" DOMOVOI_CALLS_OUT="$out/calls" DOMOVOI_NO_COMPARE=1 \
      bash "$repo/native/domovoi-$lib/build-android.sh" > "$out/build-$lib.log" 2>&1 \
      || { tail -40 "$out/build-$lib.log" >&2; die "build-android.sh ($lib) failed"; }
    for abi in "${ABIS[@]}"; do
      [ -f "$out/$lib/jniLibs/$abi/libdomovoi_$lib.so" ] \
        || { tail -40 "$out/build-$lib.log" >&2; die "$lib: no library for $abi"; }
    done
  done
  ( cd "$out" && find tor calls -name '*.so' | LC_ALL=C sort | xargs sha256sum ) > "$out/SHA256SUMS"
  # The canonical lines, under each library's own BUILD-INFO.txt (which the
  # script wrote beside its files, in the form sbom.py reads) and in one
  # BUILD-INFO.txt for the whole build.
  local canon
  canon=$(
    echo "canonical: native/canonical/build.sh (native/canonical/README.md)"
    echo "builder: $BUILDER ($(. /etc/os-release && echo "$PRETTY_NAME"), $(uname -srm))"
    [ -z "${GITHUB_RUN_ID:-}" ] || echo "run: ${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-}/actions/runs/$GITHUB_RUN_ID"
    echo "commit: $(git -C "$repo" rev-parse HEAD)"
    echo "rustc -vV:"; rustc -vV | sed 's/^/  /'
    rust_manifest_line
    echo "cargo-ndk: $(cargo ndk --version | head -1)"
    echo "NDK zip: $NDK_ZIP, SHA-256 $NDK_SHA256"
  )
  for lib in "${LIBS[@]}"; do
    [ -f "$out/$lib/BUILD-INFO.txt" ] || die "$lib: the build wrote no BUILD-INFO.txt"
    echo "$canon" >> "$out/$lib/BUILD-INFO.txt"
  done
  {
    echo "libdomovoi_tor.so and libdomovoi_calls.so, built by native/canonical/build.sh"
    echo "$canon"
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
