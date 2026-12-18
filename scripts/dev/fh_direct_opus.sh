#!/usr/bin/env bash
# fh_direct_opus.sh: build the call codec, libopus compiled to plain
# WebAssembly, for the fast-transfer helper (calls from away, CALLS.md 4.4).
#
#   scripts/dev/fh_direct_opus.sh OUT.wasm
#
# scripts/dev/fh_direct_vendor.sh calls this, so CI's fh-direct job and the
# release's both build the same opus.wasm into node_modules.tar, which the
# pin in domovoi/fh_direct/vendor.json then covers.
#
# What it does, stopping at the first failure:
#   1. emsdk at a pinned commit, the pinned Emscripten installed from it;
#   2. libopus's official release tarball, held to the SHA-256 xiph
#      publishes (downloads.xiph.org/releases/opus/SHA256SUMS.txt and the
#      release announcement);
#   3. libopus built as a static library: float, no intrinsics, no DNN
#      features (DRED, OSCE, deep PLC), no programs or tests;
#   4. linked with domovoi/fh_direct/opus/shim.c (fixed-signature encoder
#      settings) into a STANDALONE_WASM module: no JavaScript glue, fixed
#      memory (no growth), exporting only what src/opus.js calls;
#   5. the module's imports held to the loader's list.
# Reproducible: the same flags and versions give the same bytes (no debug
# info, source paths mapped, SOURCE_DATE_EPOCH fixed).
#
# To bump libopus: change OPUS_VERSION and OPUS_SHA256 together (from
# xiph's SHA256SUMS.txt and the release announcement), run CI, and commit
# the new vendor pin it prints. To bump Emscripten: EMSDK_VERSION and
# EMSDK_COMMIT (the emsdk tag's commit) together.
#
# Linux (the CI runners): needs git, curl, cmake, make, python3 and node.
set -euo pipefail
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1767225600

OPUS_VERSION=1.5.2
OPUS_SHA256=65c1d2f78b9f2fb20082c38cbe47c951ad5839345876e46941612ee87f9a7ce1
OPUS_URL=https://downloads.xiph.org/releases/opus/opus-$OPUS_VERSION.tar.gz
EMSDK_VERSION=7.0.4
EMSDK_COMMIT=99d0465494c73df3359db63d2205aefadf8eccfd

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${1:?usage: fh_direct_opus.sh OUT.wasm}
case $OUT in /*) ;; *) OUT=$PWD/$OUT ;; esac
WORK=${FH_OPUS_WORK:-$(mktemp -d)}
mkdir -p "$WORK" "$(dirname "$OUT")"

# 1. Emscripten, pinned.
if [ ! -d "$WORK/emsdk/.git" ]; then
  git clone --quiet https://github.com/emscripten-core/emsdk.git "$WORK/emsdk"
fi
git -C "$WORK/emsdk" -c advice.detachedHead=false checkout --quiet "$EMSDK_COMMIT"
[ "$(git -C "$WORK/emsdk" rev-parse HEAD)" = "$EMSDK_COMMIT" ] || { echo "::error::emsdk isn't at $EMSDK_COMMIT"; exit 1; }
"$WORK/emsdk/emsdk" install "$EMSDK_VERSION" >/dev/null
"$WORK/emsdk/emsdk" activate "$EMSDK_VERSION" >/dev/null
# shellcheck disable=SC1091
source "$WORK/emsdk/emsdk_env.sh" >/dev/null 2>&1

# 2. libopus, held to its published SHA-256.
curl -fsSL --retry 3 -o "$WORK/opus.tar.gz" "$OPUS_URL"
echo "$OPUS_SHA256  $WORK/opus.tar.gz" | sha256sum -c --quiet - \
  || { echo "::error::opus-$OPUS_VERSION.tar.gz doesn't match its published SHA-256"; exit 1; }
rm -rf "$WORK/opus-$OPUS_VERSION" "$WORK/build"
tar -C "$WORK" -xzf "$WORK/opus.tar.gz"
SRC=$WORK/opus-$OPUS_VERSION

# 3. The static library.
CFLAGS="-O2 -DNDEBUG -ffile-prefix-map=$SRC=opus -ffile-prefix-map=$WORK=work -ffile-prefix-map=$ROOT=domovoi"
emcmake cmake -S "$SRC" -B "$WORK/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS_RELEASE="$CFLAGS" \
  -DOPUS_BUILD_SHARED_LIBRARY=OFF -DOPUS_BUILD_TESTING=OFF -DOPUS_BUILD_PROGRAMS=OFF \
  -DOPUS_STACK_PROTECTOR=OFF -DOPUS_FORTIFY_SOURCE=OFF -DOPUS_DISABLE_INTRINSICS=ON \
  -DOPUS_DRED=OFF -DOPUS_OSCE=OFF -DOPUS_DEEP_PLC=OFF >/dev/null
cmake --build "$WORK/build" --target opus -j 2 >/dev/null

# 4. The module: only what src/opus.js calls (opus.js EXPORTS).
EXPORTS=_malloc,_free,_opus_get_version_string,_opus_encoder_get_size,_opus_encoder_init,_domovoi_opus_encoder_set
EXPORTS=$EXPORTS,_opus_encode,_opus_decoder_get_size,_opus_decoder_init,_opus_decode
# shellcheck disable=SC2086
emcc $CFLAGS -I "$SRC/include" "$ROOT/domovoi/fh_direct/opus/shim.c" "$WORK/build/libopus.a" -o "$OUT" \
  -sSTANDALONE_WASM --no-entry -sFILESYSTEM=0 -sASSERTIONS=0 \
  -sALLOW_MEMORY_GROWTH=0 -sINITIAL_MEMORY=16MB -sSTACK_SIZE=1MB \
  -sEXPORTED_FUNCTIONS="$EXPORTS"

# 5. Its imports: only those the loader gives (src/opus.js IMPORTS).
node -e '
  const mod = new WebAssembly.Module(require("fs").readFileSync(process.argv[1]))
  const { IMPORTS } = require(process.argv[2])
  const bad = WebAssembly.Module.imports(mod).filter(i => !(IMPORTS[i.module] && i.name in IMPORTS[i.module]))
  if (bad.length) { console.error("::error::opus.wasm imports what the loader does not give: " + JSON.stringify(bad)); process.exit(1) }
  console.log("opus.wasm imports: " + JSON.stringify(WebAssembly.Module.imports(mod).map(i => i.module + "." + i.name)))
' "$OUT" "$ROOT/domovoi/fh_direct/src/opus.js"
sha256sum "$OUT"
