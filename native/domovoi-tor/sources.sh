# Sourced by build-android.sh and build-ios.sh.

# dt_source_line HERE [strict]: the BUILD-INFO line naming the source this
# build came from: the repository commit and the git hashes of what is
# compiled in that is ours: src/, include/ (the header ships in the
# xcframework and is read by a test) and vendor/ (the patched sysinfo) as
# trees, Cargo.toml and Cargo.lock as files (R8-DAC2-6). The upstream crates
# are pinned by Cargo.lock's checksums, not named here. Anyone can check out
# that commit, run the build, and compare the SHA-256s. strict (--install):
# any of these with changes not in that commit stops the build, since the
# line would name source it wasn't built from.
DT_COMPILED=(src include vendor Cargo.toml Cargo.lock)
dt_source_line() {
  local here=$1 strict=${2:-} root commit rel p desc="" dirty="" paths=()
  if ! root=$(git -C "$here" rev-parse --show-toplevel 2>/dev/null); then
    [ "$strict" = strict ] && { echo "--install needs a git checkout, to record the source commit in BUILD-INFO.txt" >&2; return 1; }
    echo "source: domovoi-tor, not built from a git checkout"
    return
  fi
  rel=native/domovoi-tor
  commit=$(git -C "$root" rev-parse HEAD)
  for p in "${DT_COMPILED[@]}"; do
    paths+=("$rel/$p")
    desc+="${desc:+, }$p $(git -C "$root" rev-parse "HEAD:$rel/$p")"
  done
  if [ -n "$(git -C "$root" status --porcelain --ignored=no -- "${paths[@]}")" ]; then
    [ "$strict" = strict ] && { echo "native/domovoi-tor (${DT_COMPILED[*]}) has changes not in commit $commit: commit them first, so BUILD-INFO.txt names the source" >&2; return 1; }
    dirty=", with local changes not in that commit"
  fi
  echo "source: domovoi-tor at commit $commit (native/domovoi-tor $desc$dirty)"
}
