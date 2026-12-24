#!/usr/bin/env bash
# Install Ubuntu packages on a GitHub-hosted runner so that a stuck mirror
# costs a few minutes, not the job (.github/workflows/ci.yml, the pytest
# shards: the apt step once sat silent past its 10-minute limit).
#
#   ci_apt.sh DEB_DIR PACKAGE...
#
# DEB_DIR holds the downloaded .deb files, and CI caches it (actions/cache,
# keyed on the runner image and the package list). With .debs in it they are
# installed with no network at all. Otherwise, or if that fails, apt is tried
# three times, every command under its own time limit; after the first try
# the runner's Azure mirror is swapped for archive.ubuntu.com. apt still
# checks the archive's signatures, whichever mirror serves it.
#
# For CI only: it edits the machine's apt settings.
set -uo pipefail

if [ "$#" -lt 2 ]; then
  echo "usage: ci_apt.sh DEB_DIR PACKAGE..." >&2
  exit 2
fi
debs=$1
shift

# Overridable for the script's own tests (domovoi/tests/test_ci_apt.py).
root=${CI_APT_ROOT-}
sudo_cmd=${CI_APT_SUDO-sudo}
cached_limit=${CI_APT_CACHED_LIMIT:-90}
update_limit=${CI_APT_UPDATE_LIMIT:-60}
install_limit=${CI_APT_INSTALL_LIMIT:-150}

opts=(-o Acquire::Retries=2 -o Acquire::http::Timeout=20 -o Acquire::https::Timeout=20
      -o DPkg::Lock::Timeout=60 -o Dpkg::Use-Pty=0)

# As root, under a time limit (killed outright 10 s after it), asking nothing.
limited() {
  local limit=$1
  shift
  $sudo_cmd timeout --kill-after=10 "$limit" \
    env DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 "$@"
}

# What a killed apt leaves half done, finished before the next try.
repair() {
  limited "$update_limit" dpkg --configure -a || true
}

# Leave DEB_DIR readable by the cache step: apt's own lock and partial folder
# are root's alone.
hand_back() {
  $sudo_cmd rm -rf "$debs/partial" "$debs/lock"
  $sudo_cmd chown -R "$(id -u):$(id -g)" "$debs"
}

mkdir -p "$debs"
debs=$(cd "$debs" && pwd)

# Rebuilding the manual-page index after an install can take minutes.
$sudo_cmd rm -f "$root/var/lib/man-db/auto-update"

if compgen -G "$debs/*.deb" >/dev/null; then
  echo "installing $* from the cached .deb files"
  # dpkg, not apt-get: apt-get --no-download refused these very files on a
  # runner with no package lists. The folder holds every .deb apt fetched, so
  # there is nothing left to resolve.
  if limited "$cached_limit" dpkg -i "$debs"/*.deb; then
    exit 0
  fi
  echo "::warning::the cached .deb files did not install; downloading again"
  repair
  $sudo_cmd rm -f "$debs"/*.deb
fi

# Only Ubuntu's own sources are refreshed where the image keeps them in one
# file: the other vendors' repositories on the runner have nothing we install.
update_opts=()
ubuntu_sources="$root/etc/apt/sources.list.d/ubuntu.sources"
if [ -f "$ubuntu_sources" ]; then
  update_opts=(-o "Dir::Etc::sourcelist=$ubuntu_sources" -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0)
fi

for attempt in 1 2 3; do
  if [ "$attempt" -gt 1 ]; then
    echo "::warning::apt try $((attempt - 1)) of 3 failed or ran out of time"
    for f in "$root/etc/apt/apt-mirrors.txt" "$root/etc/apt/sources.list" "$ubuntu_sources"; do
      if [ -f "$f" ]; then
        $sudo_cmd sed -i 's|azure\.archive\.ubuntu\.com|archive.ubuntu.com|g' "$f"
      fi
    done
    repair
  fi
  mkdir -p "$debs/partial"
  if limited "$update_limit" apt-get "${opts[@]}" "${update_opts[@]}" update \
    && limited "$install_limit" apt-get "${opts[@]}" -o "Dir::Cache::Archives=$debs/" \
      -o APT::Keep-Downloaded-Packages=true install -y --fix-broken --no-install-recommends "$@"; then
    hand_back
    exit 0
  fi
done
echo "::error::apt could not install $* in 3 tries"
exit 1
