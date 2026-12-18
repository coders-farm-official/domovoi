#!/bin/bash
# TEMPORARY (branch wf/native-repro-diag, never merged): do the phone's
# native libraries (libdomovoi_tor.so, libdomovoi_calls.so) come out the
# same on Linux as the published ones, which were built on a Mac?
#
# It builds both with the scripts' own pins (rustc 1.100.1, cargo-ndk 4.1.2,
# NDK r29) twice, in two checkout paths (A: the workspace, B: a copy
# elsewhere, with its own target dirs), then compares A, B and the
# published files (coders-farm-official/domovoi-models releases):
#   A == B        builds on Linux are deterministic and path-independent;
#   A == published the Mac's bytes reproduce on Linux.
# For each mismatch it keeps diffoscope's report, the section headers and
# any build path left in the file. Everything goes to out/.
set -uo pipefail
WS=$(pwd)
OUT=$WS/out
mkdir -p "$OUT"
RESULTS=$OUT/results.txt
: > "$RESULTS"
note() { echo "$*" | tee -a "$RESULTS"; }

TOR_REL=$(sed -n 's/^val domovoiTorRelease = "\(.*\)"$/\1/p' android/app/build.gradle.kts)
CALLS_REL=$(sed -n 's/^val domovoiCallsRelease: String? = "\(.*\)"$/\1/p' android/app/build.gradle.kts)
ABIS=(arm64-v8a armeabi-v7a x86_64 x86)
note "commit $(git rev-parse HEAD); tor release $TOR_REL; calls release $CALLS_REL"
note "rustc: $(rustc --version)"
note "cargo-ndk: $(cargo ndk --version | head -1)"
note "NDK: $ANDROID_NDK_HOME"

build_in() {  # build_in <label> <checkout>
  local label=$1 dir=$2
  echo "======== build $label in $dir"
  ( cd "$dir" && bash native/domovoi-tor/build-android.sh ) > "$OUT/build-$label-tor.log" 2>&1
  note "build $label tor: exit $? ($(tail -1 "$OUT/build-$label-tor.log"))"
  ( cd "$dir" && bash native/domovoi-calls/build-android.sh ) > "$OUT/build-$label-calls.log" 2>&1
  note "build $label calls: exit $? ($(tail -1 "$OUT/build-$label-calls.log"))"
  mkdir -p "$OUT/$label"
  for abi in "${ABIS[@]}"; do
    for lib in tor calls; do
      f=$dir/native/domovoi-$lib/target/android/jniLibs/$abi/libdomovoi_$lib.so
      [ -f "$f" ] && cp "$f" "$OUT/$label/libdomovoi_$lib-$abi.so"
    done
  done
}

# A: here. B: a copy at another path, nothing built yet.
B=/tmp/elsewhere/deeper/domovoi
mkdir -p "$(dirname "$B")"
git worktree add --quiet --detach "$B" HEAD
( cd "$B" && git submodule update --init --quiet native/domovoi-calls )
build_in A "$WS"
build_in B "$B"

echo "======== published"
mkdir -p "$OUT/published"
for abi in "${ABIS[@]}"; do
  curl -fsSL -o "$OUT/published/libdomovoi_tor-$abi.so" \
    "https://github.com/coders-farm-official/domovoi-models/releases/download/$TOR_REL/libdomovoi_tor-$abi.so" \
    || note "couldn't fetch the published tor $abi"
  curl -fsSL -o "$OUT/published/libdomovoi_calls-$abi.so" \
    "https://github.com/coders-farm-official/domovoi-models/releases/download/$CALLS_REL/libdomovoi_calls-$abi.so" \
    || note "couldn't fetch the published calls $abi"
done
# The published files must be the ones the repository records.
for lib in tor calls; do
  while read -r sum path; do
    abi=$(basename "$(dirname "$path")")
    got=$(sha256sum "$OUT/published/libdomovoi_$lib-$abi.so" 2>/dev/null | cut -d' ' -f1)
    [ "$got" = "$sum" ] || note "WARNING: published $lib $abi is $got, the repository records $sum"
  done < "android/native/domovoi-$lib/SHA256SUMS"
done

echo "======== compare"
sudo apt-get install -y -q --no-install-recommends diffoscope binutils > /dev/null 2>&1 || note "no diffoscope"
note ""
note "lib abi | A==B | A==published"
for lib in tor calls; do
  for abi in "${ABIS[@]}"; do
    a=$OUT/A/libdomovoi_$lib-$abi.so b=$OUT/B/libdomovoi_$lib-$abi.so p=$OUT/published/libdomovoi_$lib-$abi.so
    ab=$( [ -f "$a" ] && cmp -s "$a" "$b" && echo same || echo DIFF )
    ap=$( [ -f "$a" ] && cmp -s "$a" "$p" && echo same || echo DIFF )
    note "$lib $abi | $ab | $ap"
    for pair in "B:$b" "published:$p"; do
      other=${pair%%:*} f=${pair#*:}
      [ -f "$a" ] && [ -f "$f" ] && ! cmp -s "$a" "$f" || continue
      timeout 900 diffoscope --text "$OUT/diffoscope-$lib-$abi-A-vs-$other.txt" \
        --max-report-size 4000000 "$a" "$f" > /dev/null 2>&1 || true
      readelf -SW "$a" > "$OUT/sections-$lib-$abi-A.txt" 2>&1
      readelf -SW "$f" > "$OUT/sections-$lib-$abi-$other.txt" 2>&1
    done
  done
done
note ""
note "build paths left in the files (the workspace, the copy, home folders, the Mac's):"
for f in "$OUT"/A/*.so "$OUT"/B/*.so "$OUT"/published/*.so; do
  hits=$(strings -n 8 "$f" | grep -E "$WS|/tmp/elsewhere|/home/|/Users/|/rustc/|\.cargo/registry|\.rustup/" | sort -u | head -20)
  [ -z "$hits" ] || { note "-- $(basename "$(dirname "$f")")/$(basename "$f"):"; echo "$hits" | sed 's/^/   /' | tee -a "$RESULTS"; }
done
echo; echo "======== results"; cat "$RESULTS"

# The reports in the log too (arm64-v8a and armeabi-v7a, A against the
# published file), so reading them needs no download.
for lib in tor calls; do
  for abi in arm64-v8a armeabi-v7a; do
    r=$OUT/diffoscope-$lib-$abi-A-vs-published.txt
    [ -f "$r" ] || continue
    echo; echo "======== diffoscope $lib $abi (A vs published): $(wc -l < "$r") lines; sections that differ:"
    grep -E '^[│├└ ]*(├──|──) ' "$r" | head -60
    echo "-------- first 150 lines"
    head -150 "$r" | cut -c1-200
    echo "-------- section headers (A, then published)"
    diff <(awk '/^ *\[/{print $2, $3, $6}' "$OUT/sections-$lib-$abi-A.txt") \
         <(awk '/^ *\[/{print $2, $3, $6}' "$OUT/sections-$lib-$abi-published.txt") | head -40
  done
done

# What each side's compilers recorded, and the strings only one side has.
for lib in tor calls; do
  for abi in arm64-v8a armeabi-v7a; do
    a=$OUT/A/libdomovoi_$lib-$abi.so p=$OUT/published/libdomovoi_$lib-$abi.so
    echo; echo "======== .comment $lib $abi: A (Linux)"; readelf -p .comment "$a" | sed -n '3,$p'
    echo "======== .comment $lib $abi: published (Mac)"; readelf -p .comment "$p" | sed -n '3,$p'
    echo "======== strings only in one ($lib $abi; < Linux, > Mac), first 80"
    diff <(strings -n 6 "$a" | LC_ALL=C sort -u) <(strings -n 6 "$p" | LC_ALL=C sort -u) | grep '^[<>]' | head -80
  done
done

# Security's asks 2 and 3: the crates each side compiled in (under the
# remapped /cargo/registry prefix), and the features cargo resolves for the
# Android target here.
for abi in arm64-v8a armeabi-v7a; do
  for side in A published; do
    strings -n 6 "$OUT/$side/libdomovoi_tor-$abi.so" \
      | grep -oE '/cargo/registry/src/[^/]+/[A-Za-z0-9_.+-]+-[0-9][A-Za-z0-9_.+-]*' \
      | sed 's#.*/##' | LC_ALL=C sort -u > "$OUT/crates-$side-$abi.txt"
  done
  echo; echo "======== crates tor $abi: $(wc -l < "$OUT/crates-A-$abi.txt") Linux, $(wc -l < "$OUT/crates-published-$abi.txt") Mac; only one side (< Linux, > Mac):"
  diff "$OUT/crates-A-$abi.txt" "$OUT/crates-published-$abi.txt" | grep '^[<>]' || echo "(none)"
done
echo; echo "======== cargo tree -e features --target aarch64-linux-android (Linux), first 400 lines"
( cd native/domovoi-tor && cargo tree --locked --target aarch64-linux-android -e features --prefix none 2>&1 | LC_ALL=C sort -u | head -400 )
