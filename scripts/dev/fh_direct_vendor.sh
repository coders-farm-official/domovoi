#!/usr/bin/env bash
# fh_direct_vendor.sh: make the fast-transfer helper's vendored
# dependencies, domovoi-fh-direct-modules.tar, from its lockfile.
#
#   scripts/dev/fh_direct_vendor.sh [OUT]
#
# OUT defaults to domovoi/fh_direct/node_modules.tar, where the core's image
# build (domovoi/friend_houses/direct_runtime.py) and CI look for it. The
# ONE way the tar is made: CI's fh-direct job and the release workflow's
# fh-direct job both run this script, so the two can't drift
# (domovoi/tests/test_fh_direct_vendor.py checks both call it).
#
# In order, stopping at the first failure:
#   1. the lockfile check (scripts/dev/fh_direct_lockcheck.py): permissive
#      licences, nothing banned, every package from the npm registry with a
#      sha512 integrity hash, no install scripts;
#   2. npm ci --ignore-scripts: exactly the lockfile, integrity hashes
#      checked, no package's own scripts run;
#   3. nothing banned in node_modules at any depth (hyperswarm, hyperdht,
#      dht-rpc, blind-relay, @hyperswarm/dht: TRANSPORT.md 1.2), and no
#      codec package; then the call codec, libopus built from its release
#      (scripts/dev/fh_direct_opus.sh), into node_modules/.libopus/;
#   4. a byte-for-byte reproducible tar: names sorted, one fixed time, owner
#      and group 0, modes normalised, and npm's own bookkeeping file
#      (node_modules/.package-lock.json, which differs between npm
#      versions) left out;
#   5. the tar against domovoi/fh_direct/vendor.json, the SHA-256 every
#      house trusts (domovoi/friend_houses/direct_vendor.py check): a stale
#      or different pin fails; no pin yet is a warning that prints the pin
#      to commit.
# Linux with GNU tar (the CI runners); a Windows box makes other bytes.
set -euo pipefail
export LC_ALL=C

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
HELPER=$ROOT/domovoi/fh_direct
OUT=${1:-$HELPER/node_modules.tar}
case $OUT in /*) ;; *) OUT=$PWD/$OUT ;; esac

python3 -I "$ROOT/scripts/dev/fh_direct_lockcheck.py"

(cd "$HELPER" && npm ci --ignore-scripts --no-audit --no-fund)

for p in hyperswarm hyperdht dht-rpc blind-relay @hyperswarm/dht; do
  if [ -n "$(find "$HELPER/node_modules" -type d -path "*/node_modules/$p")" ]; then
    echo "::error::$p is in node_modules"
    exit 1
  fi
done

# The call codec: libopus built from its release by our own script (no
# package carries it), into node_modules/.libopus/, so the tar and its pin
# cover it. No codec package may be in the tree.
for codec in opusscript @evan/opus @discordjs/opus; do
  if [ -e "$HELPER/node_modules/$codec" ]; then
    echo "::error::$codec is in node_modules: the codec is our own libopus build"
    exit 1
  fi
done
rm -rf "$HELPER/node_modules/.libopus"
bash "$ROOT/scripts/dev/fh_direct_opus.sh" "$HELPER/node_modules/.libopus/opus.wasm"

rm -f "$HELPER/node_modules/.package-lock.json"
tar --sort=name --mtime='UTC 2026-01-01' --owner=0 --group=0 --numeric-owner \
  --mode='u+rwX,go+rX,go-w' --format=gnu \
  -C "$HELPER" -cf "$OUT" node_modules
sha256sum "$OUT"
# The tar carries our opus.wasm, and no codec package. The listing is read
# whole first: `tar -tf | grep -q` stops reading at the first match, tar
# then dies on the closed pipe ("stdout: write error"), and pipefail turns
# a found file into a failure.
listing=$(tar -tf "$OUT")
grep -qx 'node_modules/.libopus/opus.wasm' <<<"$listing" \
  || { echo "::error::the tar has no node_modules/.libopus/opus.wasm"; exit 1; }
if grep -Eq '^node_modules/(opusscript|@evan/opus|@discordjs/opus)/' <<<"$listing"; then
  echo "::error::a codec package is in the tar"
  exit 1
fi

python3 -I "$ROOT/domovoi/friend_houses/direct_vendor.py" check "$OUT"
