#!/usr/bin/env bash
# Writes the licence notice for everything built into libdomovoi_calls
# (both platforms build the same sources): each pinned library's own licence
# files, at its pin, after a table of what is in the binaries and under
# which licence. Standard tools only; the same bytes on every machine.
#
#   bash native/domovoi-calls/third_party_licences.sh [OUT]
#
# OUT defaults to native/domovoi-calls/THIRD-PARTY-LICENSES.txt (committed;
# release-assets.sh publishes it beside the binaries). When an app starts
# shipping the library, the same file goes into its licences: Android's
# android/licences/domovoi-calls/THIRD-PARTY-LICENSES.txt (and its line in
# android/licences/SHA256SUMS), the iPhone's
# ios/licences/notices/domovoi-calls/THIRD-PARTY-LICENSES.txt (and its
# LicenceRule). Run it again after any pin moves (sources.sh).
set -euo pipefail
export LC_ALL=C

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=sources.sh
source "$here/sources.sh"
out=${1:-$here/THIRD-PARTY-LICENSES.txt}
dc_sources "$here"

# name | licence | its files, in order
NOTICES=(
  "libsodium|ISC|LICENSE"
  "opus|BSD-3-Clause|COPYING LICENSE_PLEASE_READ.txt"
  "libuv|MIT (and, for parts of it, the licences in LICENSE-extra)|LICENSE LICENSE-extra"
  "libudx|Apache-2.0|LICENSE NOTICE"
)

{
  echo "libdomovoi_calls (calls from away's native library, Domovoi's native/domovoi-calls)"
  echo "=================================================================================="
  echo
  echo "Domovoi's own code in it (src/, include/) is MIT, the Domovoi repository's"
  echo "LICENSE. Built into it, unmodified except as said below, from these exact"
  echo "commits:"
  echo
  for spec in "${DC_PINS[@]}"; do
    IFS='|' read -r name url commit desc <<<"$spec"
    printf '  %-10s %s\n             %s at %s\n' "$name" "$desc" "$url" "$commit"
  done
  echo
  echo "The one change: the iPhone's build compiles libuv's src/unix/udp.c with a"
  echo "small patch (native/domovoi-calls/patches/libuv-darwin-no-sendmsg_x.patch)"
  echo "that takes out its use of Apple's undeclared sendmsg_x and recvmsg_x system"
  echo "calls, so it sends with sendmsg one datagram at a time. Android's build"
  echo "compiles every library as pinned."
  echo
  echo "Every one is permissive (ISC, BSD-3-Clause, MIT, Apache-2.0). Their own"
  echo "licence files follow, each as the project ships it."
  for spec in "${NOTICES[@]}"; do
    IFS='|' read -r name licence files <<<"$spec"
    var=DC_SRC_$(echo "$name" | tr '[:lower:]' '[:upper:]')
    for f in $files; do
      echo
      echo "------------------------------------------------------------------------------"
      echo "$name ($licence): $f"
      echo "------------------------------------------------------------------------------"
      echo
      # As the file is, CRs dropped and one final newline (the notice is LF text).
      tr -d '\r' < "${!var}/$f" | sed -e '$a\'
    done
  done
} > "$out"
echo "wrote $out ($(wc -c < "$out" | tr -d ' ') bytes)"
