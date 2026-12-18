#!/usr/bin/env bash
# update-verifier.sh: the only way root takes code from the Domovoi checkout.
#
# Installed by install-update-unit.sh, root-owned, as
# /usr/local/lib/domovoi-update/verify-update.sh, and run by
# domovoi-update.service (docs/LINUX_HOST.md, "Updates from the dashboard"):
#
#   ExecStartPre=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh prepare
#   ExecStart=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh run
#
# The checkout belongs to the service user, and so does everything that
# runs as that user: the core, the dashboard, every plugin. Before this
# existed, root ran the checkout's own scripts/linux/apply-update.sh, its
# helpers (os-jobs.sh, gpu-runtime.sh) and installed its files (the
# journald drop-in, through a symlink if one was planted), straight from the
# working tree, after a signature check of HEAD that an uncommitted (or a
# skip-worktree'd) edit never touched (delta security review 2026-10-16,
# S4 / REV-10). Now:
#
#   prepare  fetches HEAD from the checkout into a bare mirror only root can
#            write ($DOMOVOI_UPDATE_DIR/mirror.git), with every object
#            checked as it arrives (transfer.fsckObjects). The fetch's other
#            end, git upload-pack, runs as the service user: root reads
#            nothing of the checkout itself, not its files, not its object
#            store, not its config. While signed updates are enforced (the
#            root-owned allowed-signers file exists), the commit must verify
#            there, or the run is refused before root runs anything of it
#            (last-result.json says so, as apply-update.sh's own refusals
#            do). A refusal leaves the checkout where the pull put it, and
#            the services start from its files at their next restart: when
#            that is not the commit last applied, the error says so, with the
#            command that moves them back; without applied_sha it says only
#            what is known (refusal). Unless the checkout follows origin/main (the
#            development channel), the commit must also be the one last
#            applied, or come after it and be one a signed Domovoi release
#            names, checked with the release key (release_gate /
#            vx_release_gate: stable = signed releases only), or the run is
#            refused the same way. Then the files root runs or installs (scripts/linux: this
#            script, apply-update.sh, os-jobs.sh, gpu-runtime.sh,
#            install-update-unit.sh, the units and drop-ins, the pin
#            manifest; and docs/LINUX_HOST.md, whose Ollama pin provision.sh
#            reads) are written out of the mirror with git archive into
#            /run/domovoi-update/<sha>: plain files only (a symbolic link or
#            a submodule there refuses the run), root-owned, 0755
#            directories. Without the signers file there is no signature to
#            check, and the copy is simply the commit HEAD names: an edit
#            in the working tree, committed or not, hidden or not, changes
#            nothing root runs until it is a commit.
#   run      runs that copy's apply-update.sh, telling it which commit it is
#            (DOMOVOI_VERIFIED_SHA; it refuses to go on when HEAD has moved
#            since), where the copy is (DOMOVOI_VERIFIED_DIR) and where the
#            mirror is (DOMOVOI_VERIFIED_MIRROR: its signature and branch
#            checks run there, by root's own git, rather than in the
#            service user's repository).
#   relaunch both, in one go: what apply-update.sh does when it is started
#            the old way (a unit from before this script, or by hand), so
#            even that run, and every one after it, runs from the copy.
#   export   prepare without the update: prints the copy's directory (under
#            /run/domovoi-update, or the directory given) for an
#            administrator who wants to run provision.sh or
#            install-update-unit.sh from verified files.
#
# Settings, from the unit's environment (Environment=DOMOVOI_REPO_DIR and
# /etc/default/domovoi-update): DOMOVOI_REPO_DIR (the checkout, required),
# DOMOVOI_USER (else domovoi-core.service's User=, else the checkout's
# owner), DOMOVOI_UPDATE_DIR, DOMOVOI_ALLOWED_SIGNERS,
# DOMOVOI_REVOKED_SIGNERS. Every file this reads or writes as root lives in
# a directory only root can write; it stops when one isn't.
#
# /run is mounted noexec on Ubuntu: everything in the copy is run through
# bash (bash FILE), never executed directly.
#
# DOMOVOI_PROVISION_ROOT with DOMOVOI_PROVISION_TEST_HARNESS=1 is for the
# test harnesses only (scripts/linux/tests): the default paths go under that
# root, DOMOVOI_UPDATE_RUN_DIR may move the copies, and files owned by the
# harness's own user count as root's. Never set them on a host.

set -euo pipefail
umask 022

# Every git this script runs, the service user's upload-pack included,
# reads objects as they are: no refs/replace and no grafts (rc2 review C3),
# as apply-update.sh, provision.sh and install-update-unit.sh do. vx_git
# pins the same again for root's own git.
export GIT_NO_REPLACE_OBJECTS=1 GIT_GRAFT_FILE=/dev/null
# And without the hint git prints for that graft file, in every git it
# starts (the service user's included): one config entry, from the environment.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=advice.graftFileDeprecated GIT_CONFIG_VALUE_0=false

PROG=update-verifier

ROOT=""
HARNESS=0
if [ -n "${DOMOVOI_PROVISION_ROOT:-}" ] || [ -n "${DOMOVOI_PROVISION_TEST_HARNESS:-}" ]; then
  if [ "${DOMOVOI_PROVISION_TEST_HARNESS:-}" != 1 ] || [[ ${DOMOVOI_PROVISION_ROOT:-} != /?* ]] \
      || [ ! -d "$DOMOVOI_PROVISION_ROOT" ] || [ "$(cd "$DOMOVOI_PROVISION_ROOT" && pwd -P)" = / ]; then
    printf '%s: DOMOVOI_PROVISION_ROOT and DOMOVOI_PROVISION_TEST_HARNESS are for the test harnesses only, and only together\n' "$PROG" >&2
    exit 2
  fi
  ROOT=${DOMOVOI_PROVISION_ROOT%/}
  HARNESS=1
fi

INSTALLED_PATH=$ROOT/usr/local/lib/domovoi-update/verify-update.sh
RUN_DIR=$ROOT/run/domovoi-update
if [ "$HARNESS" = 1 ] && [ -n "${DOMOVOI_UPDATE_RUN_DIR:-}" ]; then RUN_DIR=${DOMOVOI_UPDATE_RUN_DIR%/}; fi
UPDATE_DIR=${DOMOVOI_UPDATE_DIR:-$ROOT/var/lib/domovoi-update}
UPDATE_DIR=${UPDATE_DIR%/}
REPO=${DOMOVOI_REPO_DIR:-}
REPO=${REPO%/}
SVC_USER=${DOMOVOI_USER:-}
SIGNERS=${DOMOVOI_ALLOWED_SIGNERS:-$ROOT/etc/domovoi/allowed_signers}
REVOKED=${DOMOVOI_REVOKED_SIGNERS:-}
RESULT_FILE=$UPDATE_DIR/last-result.json
POINTER=$RUN_DIR/verified
STARTED_AT=""
START_S=0

log() { printf '%s: %s\n' "$PROG" "$*" >&2; }
die() { log "$*"; exit 1; }

# >>> verified-copy block >>>
# The same text in scripts/linux/provision.sh, character for character
# (domovoi/tests/test_update_verifier.py holds the two together): provision.sh
# runs alone inside the Windows installer's distro, with no copy of this file
# beside it, and needs the same copy before it reads anything of a checkout.
#
# The caller sets VX_REPO (the checkout), VX_USER (the service user, who owns
# it), VX_MIRROR (a bare repository only root can write), VX_SIGNERS (the
# allowed-signers file; signed updates are enforced while it exists),
# VX_REVOKED (a revocation file, or empty), VX_ROOT_UIDS (the owners that
# count as root: 0, and under a test harness its own user) and VX_TOP (where
# the walk up a path for anyone else's write access stops: /, or the
# harness's case directory). A vx_ function that fails returns 1 with the
# reason in VX_ERROR. The fetch is bounded: VX_FETCH_TIMEOUT seconds and
# VX_FETCH_MAX_KB per file it writes (ulimit -f), so a checkout that offers a
# huge pack can't fill root's disk or hold the update for its whole 30 min.

# What root runs, installs or hands to Docker: scripts/linux, the doc whose
# Ollama pin provision.sh reads, the compose file the update starts the
# search helper from (and provision.sh takes the Postgres pin from), and
# the music player's Dockerfile provision.sh builds it from (it COPYs
# nothing, so the file is the whole build input).
VX_PATHS=(scripts/linux docs/LINUX_HOST.md domovoi/docker-compose.yml domovoi/Dockerfile.mpd)
VX_FETCH_TIMEOUT=${VX_FETCH_TIMEOUT:-900}
VX_FETCH_MAX_KB=${VX_FETCH_MAX_KB:-2097152}
VX_SKIP=scripts/linux/tests/
VX_ERROR=""
VX_SHA=""
VX_DIR=""
VX_SIG_STATUS=""
VX_SIG_SIGNER=""
VX_SIG_KEY=""
VX_SIG_DETAIL=""
VX_SIG_ENFORCED=0

# git as root, in the mirror only, with nothing from the environment or the
# system's config deciding what it runs (the mirror's own config is root's).
# No replacement objects and no grafts (rc2 review C3): a refs/replace or an
# info/grafts entry could make git read another commit or tree than the one
# a SHA names, and verify or copy that. The fetch never brings refs/replace
# in, and the mirror has no alternates: its objects are its own. The one
# config entry the environment gives every git it starts (the service
# user's upload-pack too) silences the grafts hint GIT_GRAFT_FILE brings.
# vx_git --timeout SECONDS ...: bounded by timeout(1).
vx_git() {
  local -a pre=()
  if [ "${1-}" = --timeout ]; then pre=(timeout "$2"); shift 2; fi
  ${pre[@]+"${pre[@]}"} env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE -u GIT_OBJECT_DIRECTORY \
    -u GIT_ALTERNATE_OBJECT_DIRECTORIES -u GIT_NAMESPACE -u GIT_CONFIG -u GIT_CONFIG_PARAMETERS \
    -u GIT_EXEC_PATH -u GIT_TEMPLATE_DIR -u GIT_REPLACE_REF_BASE \
    -u GIT_SSH -u GIT_SSH_COMMAND -u GIT_ASKPASS -u GIT_PROXY_COMMAND -u GIT_EXTERNAL_DIFF \
    GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=advice.graftFileDeprecated GIT_CONFIG_VALUE_0=false \
    GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="${GIT_CONFIG_GLOBAL:-/dev/null}" \
    GIT_NO_REPLACE_OBJECTS=1 GIT_GRAFT_FILE=/dev/null GIT_TERMINAL_PROMPT=0 \
    git -C "$VX_MIRROR" -c core.hooksPath=/dev/null -c core.fsmonitor=false -c advice.graftFileDeprecated=false "$@"
}

vx_root_uid() {
  local u
  for u in $VX_ROOT_UIDS; do [ "$1" = "$u" ] && return 0; done
  return 1
}

# vx_root_only PATH: PATH and every directory above it (to VX_TOP) belong to
# root, and no one else can write them. Root writes there by rename, and a
# directory anyone else could write would let them swap a file or a link in
# between root's steps. Above PATH itself a sticky directory (/tmp) is
# fine: no one else can rename or remove root's entry in it.
vx_root_only() {
  local p st mode first=1
  p=$(readlink -f -- "$1" 2>/dev/null) || p=""
  if [ -z "$p" ] || [ ! -e "$p" ]; then VX_ERROR="$1 is not there"; return 1; fi
  while :; do
    st=$(stat -c '%u %a' -- "$p" 2>/dev/null) || st=""
    if ! [[ $st =~ ^([0-9]+)\ ([0-7]{3,4})$ ]] || ! vx_root_uid "${BASH_REMATCH[1]}"; then
      VX_ERROR="$p can be changed by a user other than root (owner and mode: ${st:-unknown})"
      return 1
    fi
    mode=$((8#${BASH_REMATCH[2]}))
    if (( mode & 8#022 )) && { [ "$first" = 1 ] || ! (( mode & 8#1000 )); }; then
      VX_ERROR="$p can be changed by a user other than root (owner and mode: $st)"
      return 1
    fi
    first=0
    if [ "$p" = / ] || [ "$p" = "$VX_TOP" ]; then break; fi
    p=$(dirname -- "$p")
  done
}

# The mirror: a bare repository, created on first use. Its config has
# transfer.fsckObjects, so every object a fetch brings in is checked (its
# hash, and that it is well-formed) before it is kept.
vx_mirror() {
  if [ -L "$VX_MIRROR" ] || { [ -e "$VX_MIRROR" ] && [ ! -d "$VX_MIRROR" ]; }; then
    VX_ERROR="$VX_MIRROR is not a directory"; return 1
  fi
  if [ ! -d "$VX_MIRROR" ]; then
    mkdir -m 0700 -- "$VX_MIRROR" || { VX_ERROR="can't create $VX_MIRROR"; return 1; }
  fi
  vx_root_only "$VX_MIRROR" || return 1
  if [ ! -f "$VX_MIRROR/HEAD" ]; then
    vx_git -c init.defaultBranch=main init -q --bare >/dev/null || { VX_ERROR="git init --bare $VX_MIRROR failed"; return 1; }
  fi
  vx_git config transfer.fsckObjects true && vx_git config fetch.fsckObjects true \
    && vx_git config gc.autoDetach false && vx_git config core.logAllRefUpdates false \
    || { VX_ERROR="can't configure $VX_MIRROR"; return 1; }
}

# HEAD of the checkout into the mirror (refs/domovoi/head), and the
# branches the checkout last fetched (refs/remotes/origin/*), which the
# branch pin is checked against. git upload-pack, the side that reads the
# checkout, runs as the service user; root's side only takes in its pack.
# Sets VX_SHA.
vx_fetch() {
  local up out
  VX_SHA=""
  if [ "$VX_USER" = root ]; then up="git upload-pack"; else up="runuser -u $VX_USER -- git upload-pack"; fi
  # A subshell, so the file-size limit stays with the fetch (and the pack
  # writers it starts); timeout ends it, and what it started, when it hangs.
  if ! out=$( (ulimit -f "$VX_FETCH_MAX_KB" && vx_git --timeout "$VX_FETCH_TIMEOUT" -c protocol.file.allow=always \
      fetch --quiet --no-tags --no-recurse-submodules --no-write-fetch-head --no-auto-gc --prune \
      --upload-pack="$up" "$VX_REPO" \
      '+HEAD:refs/domovoi/head' '+refs/remotes/origin/*:refs/remotes/origin/*') 2>&1); then
    VX_ERROR="git fetch of $VX_REPO into $VX_MIRROR failed (or passed its bounds: ${VX_FETCH_TIMEOUT}s, ${VX_FETCH_MAX_KB} KB a file): $(printf '%s\n' "$out" | tail -n 3 | tr '\n' ' ' | cut -c1-400)"
    return 1
  fi
  vx_git gc --auto --quiet >/dev/null 2>&1 || true
  VX_SHA=$(vx_git rev-parse -q --verify 'refs/domovoi/head^{commit}' 2>/dev/null) || VX_SHA=""
  if ! [[ $VX_SHA =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then
    VX_ERROR="HEAD of $VX_REPO is not a commit"; VX_SHA=""; return 1
  fi
}

# Why VX_SIGNERS can't be trusted, printed; nothing when it can.
vx_signers_problem() {
  local st
  if [ -L "$VX_SIGNERS" ]; then printf '%s is a symlink' "$VX_SIGNERS"; return 0; fi
  if [ ! -f "$VX_SIGNERS" ]; then printf '%s is not a regular file' "$VX_SIGNERS"; return 0; fi
  st=$(stat -c '%u %a' -- "$VX_SIGNERS" 2>/dev/null) || st=""
  if ! [[ $st =~ ^([0-9]+)\ ([0-7]{3,4})$ ]] || ! vx_root_uid "${BASH_REMATCH[1]}"; then
    printf '%s is not owned by root' "$VX_SIGNERS"; return 0
  fi
  if (( 8#${BASH_REMATCH[2]} & 8#022 )); then
    printf '%s can be written by a user other than root (mode %s)' "$VX_SIGNERS" "${BASH_REMATCH[2]}"
  fi
}

# VX_SHA's signature, in the mirror, into VX_SIG_*. Not enforced (no
# signers file): status 0, VX_SIG_ENFORCED=0, nothing checked. Enforced:
# status 0 only for a signature by a listed key.
vx_verify() {
  local problem err mark info
  # Only an SSH signature by a key in the signers file can pass: the OpenPGP and
  # X.509 programs are "false", so root's own GnuPG keyring is never consulted (R8M-ROOT-4).
  local -a cfg=(-c "gpg.ssh.allowedSignersFile=$VX_SIGNERS" -c gpg.ssh.program=ssh-keygen
                -c gpg.program=false -c gpg.openpgp.program=false -c gpg.x509.program=false)
  VX_SIG_STATUS="" VX_SIG_SIGNER="" VX_SIG_KEY="" VX_SIG_DETAIL="" VX_SIG_ENFORCED=0
  if [ ! -e "$VX_SIGNERS" ] && [ ! -L "$VX_SIGNERS" ]; then return 0; fi
  VX_SIG_ENFORCED=1
  problem=$(vx_signers_problem)
  if [ -n "$problem" ]; then
    VX_SIG_STATUS=unverified
    VX_SIG_DETAIL="the allowed-signers file cannot be trusted: $problem"
    VX_ERROR=$VX_SIG_DETAIL
    return 1
  fi
  if [ -n "$VX_REVOKED" ]; then cfg+=(-c "gpg.ssh.revocationFile=$VX_REVOKED"); fi
  if err=$(vx_git "${cfg[@]}" verify-commit "$VX_SHA" 2>&1 >/dev/null); then
    info=$(vx_git "${cfg[@]}" log -1 --format='%GS%n%GK' "$VX_SHA" 2>/dev/null) || info=""
    VX_SIG_SIGNER=$(printf '%s\n' "$info" | sed -n 1p)
    VX_SIG_KEY=$(printf '%s\n' "$info" | sed -n 2p)
    VX_SIG_STATUS=verified
    VX_SIG_DETAIL="HEAD is signed by ${VX_SIG_SIGNER:-an allowed key}${VX_SIG_KEY:+ ($VX_SIG_KEY)}, listed in $VX_SIGNERS"
    return 0
  fi
  mark=$(vx_git "${cfg[@]}" log -1 --format='%G?' "$VX_SHA" 2>/dev/null) || mark=""
  if [ "$mark" = N ]; then
    VX_SIG_STATUS=unsigned
    VX_SIG_DETAIL="HEAD is not signed"
  else
    VX_SIG_STATUS=unverified
    VX_SIG_DETAIL="the signature on HEAD is not by a key in $VX_SIGNERS: $(printf '%s\n' "$err" | tail -n 2 | tr '\n' ' ' | sed 's/[[:space:]]*$//' | cut -c1-200)"
  fi
  VX_ERROR=$VX_SIG_DETAIL
  return 1
}

# vx_export PARENT: VX_SHA's own copy of the files root runs or installs,
# written out of the mirror into PARENT/VX_SHA (VX_DIR). Plain files only:
# the commit may hold no symbolic link and no submodule there (root would
# follow a link wherever it pointed). Root-owned, directories 0755, nothing
# writable by anyone else.
vx_export() {
  local parent=$1 p stage list entry mode path odd
  local -a want=()
  VX_DIR=""
  for p in "${VX_PATHS[@]}"; do
    if vx_git cat-file -e "$VX_SHA:$p" 2>/dev/null; then want+=("$p"); fi
  done
  case " ${want[*]-} " in
    *" scripts/linux "*) ;;
    *) VX_ERROR="commit $VX_SHA has no scripts/linux"; return 1 ;;
  esac
  vx_root_only "$parent" || return 1
  stage=$(mktemp -d "$parent/.stage-XXXXXX") || { VX_ERROR="can't write in $parent"; return 1; }
  list=$stage.list
  if ! vx_git ls-tree -r -z --full-tree "$VX_SHA" -- "${want[@]}" >"$list"; then
    rm -rf -- "$stage" "$list"; VX_ERROR="git ls-tree $VX_SHA failed"; return 1
  fi
  odd=""
  while IFS= read -r -d '' entry; do
    mode=${entry%% *}
    path=${entry#*$'\t'}
    case $path in "$VX_SKIP"*) continue ;; esac
    case $mode in
      100644|100755) ;;
      120000) odd="$path is a symbolic link"; break ;;
      160000) odd="$path is a submodule"; break ;;
      *) odd="$path has mode $mode"; break ;;
    esac
  done <"$list"
  rm -f -- "$list"
  if [ -n "$odd" ]; then
    rm -rf -- "$stage"
    VX_ERROR="commit $VX_SHA: $odd; the copy root runs from holds plain files only"
    return 1
  fi
  if ! vx_git -c tar.umask=0022 archive --format=tar "$VX_SHA" -- "${want[@]}" ":(exclude)${VX_SKIP%/}" \
      | tar -x --no-same-owner --no-same-permissions -C "$stage" -f -; then
    rm -rf -- "$stage"; VX_ERROR="git archive of $VX_SHA into $stage failed"; return 1
  fi
  odd=$(find "$stage" -mindepth 1 ! -type f ! -type d -print -quit 2>/dev/null) || odd="?"
  if [ -n "$odd" ]; then
    rm -rf -- "$stage"; VX_ERROR="the copy of $VX_SHA holds something other than plain files ($odd)"; return 1
  fi
  chmod -R u+rwX,go-w,go+rX "$stage" && chmod 0755 "$stage" || { rm -rf -- "$stage"; VX_ERROR="can't set the modes in $stage"; return 1; }
  if [ -e "$parent/$VX_SHA" ] || [ -L "$parent/$VX_SHA" ]; then rm -rf -- "${parent:?}/$VX_SHA"; fi
  mv -T -- "$stage" "$parent/$VX_SHA" || { rm -rf -- "$stage"; VX_ERROR="can't move the copy to $parent/$VX_SHA"; return 1; }
  VX_DIR=$parent/$VX_SHA
  vx_root_only "$VX_DIR" || return 1
}

# Stable = signed releases only (security review round 7, R7-SUPPLY-3;
# owner decision 2026-11-30). Unless the checkout follows exactly
# origin/main (the development channel, unsigned by choice), VX_SHA runs
# only when it is the commit the box last applied, or a commit that comes
# after it (never backwards) and that a signed Domovoi release names: the
# release's manifest (DomovoiSetup.manifest.json, or the Mac package's
# after an update from a Mac kit), signed with Domovoi's release key
# (VX_RELEASE_KEY: the key install.sh and domovoi/offline_kit/sshsig.py
# pin; domovoi/tests/test_signed_stable_updates.py holds them equal), must
# name VX_SHA as its commit. The core leaves the manifest and its signature
# as two blob refs in the checkout (refs/domovoi/release/manifest and
# manifest-sig; git_version.pull, kit_update); they come into the mirror by
# git upload-pack as the service user, like HEAD, and the signature is
# checked here, against the key in this file: where the bytes came from is
# not trusted. A channel that can't be told is not main: it needs a signed
# release. The channel is the service user's word (its checkout's
# upstream, read by git as that user), as the branch pin's is; that user
# is root-equivalent through the docker group already, and what this
# bounds is the repository on GitHub moving stable to a commit no release
# signed. VX_RG_NOTE says what passed; VX_ERROR why not.
VX_RELEASE_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILvBNVEbpKFujjOMo0O6hZ68A2HQDzuCPFbKabVts6fS'
VX_RELEASE_SIGNER=domovoi-release
# namespace kind, one per manifest a release signs.
VX_RELEASE_MANIFESTS=("domovoi-windows-setup-manifest domovoi-windows-setup"
                      "domovoi-mac-setup-manifest domovoi-mac-setup")
VX_RELEASE_REFS=refs/domovoi/release
VX_RELEASE_MAX_BYTES=65536
VX_UNSIGNED="This update isn't signed, so Domovoi won't install it."
VX_RG_NOTE=""

# The checkout's upstream (refs/remotes/origin/main, say), read by git as
# the service user, from that user's own config: root's git never opens the
# checkout (R7-OPS-1). Nothing when it has none or git can't say.
vx_upstream() {
  local -a pre=()
  if [ "$VX_USER" != root ]; then pre=(runuser -u "$VX_USER" --); fi
  # As the service user (above): its checkout, its config, its word.
  ${pre[@]+"${pre[@]}"} git -C "$VX_REPO" -c core.fsmonitor=false -c core.hooksPath=/dev/null \
    rev-parse --symbolic-full-name '@{u}' 2>/dev/null | head -n 1 | tr -d '\r' || true
}

# vx_manifest_field FILE KEY: the one "KEY": "value" line's value, or
# nothing. finish_release.py writes one key per line (json.dumps indent=2;
# test_signed_stable_updates.py holds it to that); install.sh reads it so.
vx_manifest_field() {
  [ "$(grep -c "\"$2\"" "$1")" = 1 ] || return 0
  sed -n "s/^[[:space:]]*\"$2\":[[:space:]]*\"\\([^\"]*\\)\",\\{0,1\\}[[:space:]]*\$/\\1/p" "$1"
}

# vx_release_blob NAME OUT: the mirror's blob refs/domovoi/release/NAME into
# OUT, when it is a blob and not too large.
vx_release_blob() {
  local ref=$VX_RELEASE_REFS/$1 size
  [ "$(vx_git cat-file -t "$ref" 2>/dev/null)" = blob ] || return 1
  size=$(vx_git cat-file -s "$ref" 2>/dev/null) || return 1
  [[ $size =~ ^[0-9]+$ ]] && [ "$size" -le "$VX_RELEASE_MAX_BYTES" ] || return 1
  vx_git cat-file blob "$ref" >"$2" 2>/dev/null
}

# vx_release_gate APPLIED: whether VX_SHA may run (above). APPLIED is the
# commit the box last applied, or nothing.
vx_release_gate() {
  local applied=${1-} up up_cmd out work pair ns kind tag commit ok=0 why
  VX_RG_NOTE="" VX_ERROR=""
  up=$(vx_upstream)
  if [ "$up" = refs/remotes/origin/main ]; then
    VX_RG_NOTE="the checkout follows origin/main, the development channel: no release signature is required"
    return 0
  fi
  if [ -n "$applied" ] && [ "$applied" = "$VX_SHA" ]; then
    VX_RG_NOTE="the commit this box last applied, so it runs again as it is"
    return 0
  fi
  # The manifest's signature is checked with ssh-keygen (openssh-client,
  # which provision.sh installs). Without it nothing can be checked: say
  # that, not "not signed", which would blame the release.
  if ! command -v ssh-keygen >/dev/null 2>&1; then
    VX_ERROR="ssh-keygen is missing on this server, so the signed release can't be checked and the update was not installed. Nothing was changed. Install openssh-client (sudo apt-get install openssh-client), then restart again. docs/LINUX_HOST.md, Release channels"
    return 1
  fi
  if [ -n "$applied" ] && ! vx_git merge-base --is-ancestor "$applied" "$VX_SHA" 2>/dev/null; then
    VX_ERROR="$VX_UNSIGNED (commit $VX_SHA does not come after $applied, the commit this box last applied: on the signed release channel an update never moves back. Nothing was changed. docs/LINUX_HOST.md, Release channels)"
    return 1
  fi
  if [ "$VX_USER" = root ]; then up_cmd="git upload-pack"; else up_cmd="runuser -u $VX_USER -- git upload-pack"; fi
  if ! out=$( (ulimit -f "$VX_FETCH_MAX_KB" && vx_git --timeout "$VX_FETCH_TIMEOUT" -c protocol.file.allow=always \
      fetch --quiet --no-tags --no-recurse-submodules --no-write-fetch-head --no-auto-gc --prune \
      --upload-pack="$up_cmd" "$VX_REPO" "+$VX_RELEASE_REFS/*:$VX_RELEASE_REFS/*") 2>&1); then
    VX_ERROR="$VX_UNSIGNED (the signed release manifest could not be read from $VX_REPO: $(printf '%s\n' "$out" | tail -n 2 | tr '\n' ' ' | cut -c1-200))"
    return 1
  fi
  work=$(mktemp -d "${VX_MIRROR%/}.release-XXXXXX") || { VX_ERROR="$VX_UNSIGNED (can't write beside $VX_MIRROR)"; return 1; }
  if ! vx_release_blob manifest "$work/m.json" || ! vx_release_blob manifest-sig "$work/m.json.sig"; then
    rm -rf -- "$work"
    VX_ERROR="$VX_UNSIGNED (commit $VX_SHA came with no signed release manifest, and this house follows ${up:-no channel it can tell}, not origin/main: only signed releases install there. Nothing was changed. docs/LINUX_HOST.md, Release channels)"
    return 1
  fi
  why="its manifest is not signed with Domovoi's release key"
  for pair in "${VX_RELEASE_MANIFESTS[@]}"; do
    ns=${pair% *} kind=${pair#* }
    printf '%s namespaces="%s" %s\n' "$VX_RELEASE_SIGNER" "$ns" "$VX_RELEASE_KEY" >"$work/allowed_signers"
    if ssh-keygen -Y verify -f "$work/allowed_signers" -I "$VX_RELEASE_SIGNER" -n "$ns" \
        -s "$work/m.json.sig" <"$work/m.json" >/dev/null 2>&1; then
      tag=$(vx_manifest_field "$work/m.json" tag)
      commit=$(vx_manifest_field "$work/m.json" commit)
      if [ "$(vx_manifest_field "$work/m.json" kind)" != "$kind" ]; then
        why="its signed manifest is for something else"
      elif [ "$commit" != "$VX_SHA" ]; then
        why="the signed release $tag is commit ${commit:0:12}, not this one"
      else
        ok=1
        VX_RG_NOTE="the signed release $tag, checked against Domovoi's release key"
      fi
      break
    fi
  done
  rm -rf -- "$work"
  if [ "$ok" = 1 ]; then return 0; fi
  VX_ERROR="$VX_UNSIGNED (commit $VX_SHA: $why; this house follows ${up:-no channel it can tell}, not origin/main, so only signed releases install. Nothing was changed. docs/LINUX_HOST.md, Release channels)"
  return 1
}
# <<< verified-copy block <<<

# ─── The result an update the verifier refuses leaves behind ─────────────

json_str() {
  local s
  s=$(printf '%s' "$1" | tr -d '\000-\010\013\014\016-\037')
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\r'/\\r}
  s=${s//$'\t'/\\t}
  printf '"%s"' "$s"
}
json_str_or_null() { if [ -n "$1" ]; then json_str "$1"; else printf 'null'; fi; }

# A SHA read from a file of root's update dir, or nothing.
read_sha() {
  local s
  [ -f "$1" ] && [ ! -L "$1" ] || return 0
  s=$(head -c 200 "$1" 2>/dev/null | tr -d '[:space:]') || s=""
  if [[ $s =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then printf '%s' "$s"; fi
}

# write_refusal STATUS STEP STEP_STATUS ERROR: last-result.json for a run
# that never got to apply-update.sh, in its shape, so the core's Version
# card says why (and keeps the bad_sha it had).
write_refusal() {
  local status=$1 step=$2 step_status=$3 err=$4 sig=null dur group tmp keep=$VX_ERROR
  [ -d "$UPDATE_DIR" ] && [ ! -L "$UPDATE_DIR" ] || return 0
  # Only where root alone writes: a directory someone else can write gets
  # nothing (the journal says why).
  if ! vx_root_only "$UPDATE_DIR"; then VX_ERROR=$keep; return 0; fi
  VX_ERROR=$keep
  dur=$(( $(date +%s) - START_S ))
  [ "$dur" -ge 0 ] || dur=0
  if [ -n "$VX_SIG_STATUS" ]; then
    sig=$(printf '{"status": %s, "signer": %s, "key": %s, "enforced": %s, "allowed_signers": %s}' \
      "$(json_str "$VX_SIG_STATUS")" "$(json_str_or_null "$VX_SIG_SIGNER")" "$(json_str_or_null "$VX_SIG_KEY")" \
      "$([ "$VX_SIG_ENFORCED" = 1 ] && echo true || echo false)" "$(json_str "$SIGNERS")")
  fi
  tmp=$(mktemp "$UPDATE_DIR/.last-result.json.XXXXXX") || return 0
  {
    printf '{\n'
    printf '  "status": %s,\n' "$(json_str "$status")"
    printf '  "mode": null,\n'
    printf '  "from_sha": %s,\n' "$(json_str_or_null "$(read_sha "$UPDATE_DIR/applied_sha")")"
    printf '  "to_sha": %s,\n' "$(json_str_or_null "$VX_SHA")"
    printf '  "prev_source": null,\n'
    printf '  "bad_sha": %s,\n' "$(json_str_or_null "$(read_sha "$UPDATE_DIR/bad_sha")")"
    printf '  "started_at": %s,\n' "$(json_str "$STARTED_AT")"
    printf '  "finished_at": %s,\n' "$(json_str "$(date -u +%Y-%m-%dT%H:%M:%SZ)")"
    printf '  "duration_sec": %d.000,\n' "$dur"
    printf '  "deps_changed": false,\n'
    printf '  "mpd_changed": false,\n'
    printf '  "signature": %s,\n' "$sig"
    printf '  "migrations_before": null,\n  "migrations_after": null,\n'
    printf '  "plugin_migrations_before": null,\n  "plugin_migrations_after": null,\n'
    printf '  "backup": null,\n  "test_backup": null,\n'
    printf '  "db_restored": false,\n  "test_db_restored": false,\n'
    printf '  "error": %s,\n' "$(json_str "$err")"
    printf '  "steps": [{"name": %s, "status": %s, "duration_sec": %d.000, "detail": %s}]\n' \
      "$(json_str "$step")" "$(json_str "$step_status")" "$dur" "$(json_str "$err")"
    printf '}\n'
  } >"$tmp" || { rm -f "$tmp"; return 0; }
  # The core reads it as the service user, and no other account may: the
  # same 0640 to that user's group as apply-update.sh's results.
  group=$(id -gn "$SVC_USER" 2>/dev/null) || group=""
  if [ -n "$group" ] && chgrp -- "$group" "$tmp" 2>/dev/null; then chmod 0640 "$tmp"; else chmod 0644 "$tmp"; fi
  mv -f "$tmp" "$RESULT_FILE" || rm -f "$tmp"
}

# ─── Stable = signed releases only (R7-SUPPLY-3) ─────────────────────────
#
# The gate is the verified-copy block's vx_release_gate (shared with
# provision.sh, which runs it on every re-run of an installed house). Here:
# before every run, against the commit root last applied.

if [ "$HARNESS" = 1 ] && [ -n "${DOMOVOI_RELEASE_KEY:-}" ]; then VX_RELEASE_KEY=$DOMOVOI_RELEASE_KEY; fi

# Whether VX_SHA may run; VX_ERROR says why not.
release_gate() {
  vx_release_gate "$(read_sha "$UPDATE_DIR/applied_sha")" || return 1
  log "$VX_SHA: $VX_RG_NOTE"
}

# ─── Settings ────────────────────────────────────────────────────────────

settings() {
  if [ "$HARNESS" = 1 ]; then
    VX_ROOT_UIDS="0 $EUID"
    VX_TOP=$(dirname "$ROOT")
  else
    [ "$EUID" = 0 ] || die "this runs as root (domovoi-update.service runs it)"
    VX_ROOT_UIDS=0
    VX_TOP=/
    # Root runs what it finds on PATH: take it from no one's shell setup.
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
    export PATH
  fi
  if [ -z "$REPO" ]; then die "DOMOVOI_REPO_DIR is not set: domovoi-update.service sets it to the checkout (Environment=DOMOVOI_REPO_DIR=...)"; fi
  if ! [[ $REPO =~ ^/[A-Za-z0-9._/@+-]+$ ]] || [[ $REPO/ == *//* || $REPO/ == */./* || $REPO/ == */../* ]]; then
    die "DOMOVOI_REPO_DIR must be an absolute, plain path (letters, digits and . _ / @ + -): $REPO"
  fi
  [ -d "$REPO" ] || die "no checkout at $REPO (DOMOVOI_REPO_DIR)"
  [[ $UPDATE_DIR == /?* ]] || die "DOMOVOI_UPDATE_DIR must be an absolute path: $UPDATE_DIR"
  if [ -z "$SVC_USER" ] && command -v systemctl >/dev/null 2>&1; then
    SVC_USER=$(systemctl show -p User --value domovoi-core.service 2>/dev/null || true)
  fi
  if [ -z "$SVC_USER" ]; then SVC_USER=$(stat -c %U "$REPO" 2>/dev/null || true); fi
  [[ $SVC_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "can't tell the service user (set DOMOVOI_USER in /etc/default/domovoi-update): '${SVC_USER}'"
  VX_REPO=$REPO
  VX_USER=$SVC_USER
  VX_MIRROR=$UPDATE_DIR/mirror.git
  VX_SIGNERS=$SIGNERS
  VX_REVOKED=$REVOKED
  # The fetch's bounds (see the block): DOMOVOI_VERIFY_FETCH_TIMEOUT seconds,
  # DOMOVOI_VERIFY_FETCH_MAX_KB per file it writes.
  VX_FETCH_TIMEOUT=${DOMOVOI_VERIFY_FETCH_TIMEOUT:-900}
  VX_FETCH_MAX_KB=${DOMOVOI_VERIFY_FETCH_MAX_KB:-2097152}
  [[ $VX_FETCH_TIMEOUT =~ ^[1-9][0-9]*$ ]] || die "DOMOVOI_VERIFY_FETCH_TIMEOUT is not a number of seconds: $VX_FETCH_TIMEOUT"
  [[ $VX_FETCH_MAX_KB =~ ^[1-9][0-9]*$ ]] || die "DOMOVOI_VERIFY_FETCH_MAX_KB is not a number of KB: $VX_FETCH_MAX_KB"
}

# use_dir DIR: make DIR (0700, root's) when it is missing, and name it from
# then on by its resolved path, the one every check and write uses.
use_dir() {
  local d=$1
  [ -d "$d" ] || install -d -m 0700 "$d" || refuse failed verify failed "can't create $d"
  d=$(cd "$d" && pwd -P) || refuse failed verify failed "can't read $1"
  RUN_DIR=$d
  POINTER=$RUN_DIR/verified
}

# refusal WHY SUFFIX TAIL [AS_IS]: the error of a refused run. Root changed
# nothing, but the checkout is the service user's and a pull moves it
# before this runs, and the core and the dashboard start from its files at
# their next restart (a reboot or a crash as much as a Restart). Root's own
# applied_sha (in its update dir) names the commit last installed:
#   - HEAD (VX_SHA) is that commit: AS_IS when given, else WHY SUFFIX TAIL,
#     as before ("nothing was changed");
#   - HEAD is another: the files are a commit that was never installed, and
#     the error says so first, with the command that moves them back (the
#     checkout's path named once, single-quoted, the SHA followed by a
#     space, never a full stop), so the core's cut of the error to 500 characters
#     (git_version.py, _ERROR_MAX_CHARS) keeps it, then WHY and TAIL;
#   - no applied_sha: no command and no "nothing was changed", only what is
#     known, then WHY and TAIL.
refusal() {
  local why=$1 suffix=$2 tail=$3 as_is=${4-} applied
  applied=$(read_sha "$UPDATE_DIR/applied_sha")
  if [ -n "$applied" ] && [ -n "$VX_SHA" ] && [ "$applied" != "$VX_SHA" ]; then
    printf "Not installed. The files on disk are at %s, a commit that was not installed, and Domovoi's services will start from them at their next restart (a reboot or a crash too). To move them back to %s, the commit last installed, run: sudo -u %s git -C '%s' reset --keep %s (Why: %s%s)" \
      "${VX_SHA:0:12}" "${applied:0:12}" "$SVC_USER" "$REPO" "$applied" "$why" "$tail"
  elif [ -z "$applied" ]; then
    printf "Not installed. Root ran nothing, and this box has no record of the commit it last installed (git reflog shows recent moves). The files on disk are at %s, and Domovoi's services will start from them at their next restart. Why: %s%s" "${VX_SHA:0:12}" "$why" "$tail"
  elif [ -n "$as_is" ]; then
    printf '%s' "$as_is"
  else
    printf '%s%s%s' "$why" "$suffix" "$tail"
  fi
}

# One verifier at a time (the update unit, a by-hand export).
lock() {
  command -v flock >/dev/null 2>&1 || return 0
  exec 7>"$UPDATE_DIR/.verify.lock"
  flock -w 600 7 || die "another verifier run holds $UPDATE_DIR/.verify.lock"
}

# STEP NAME for the result when a part of the copy fails: the signature
# keeps its own step, as apply-update.sh records it.
refuse() {
  local status=$1 step=$2 step_status=$3 err=$4
  log "refused: $err"
  if [ "$WRITE_RESULT" = 1 ]; then write_refusal "$status" "$step" "$step_status" "$err"; fi
  exit 1
}

# The copy of HEAD, into $1. Sets VX_SHA and VX_DIR.
make_copy() {
  local parent=$1
  # Created when missing, never re-moded: a directory someone opened up is
  # refused below rather than quietly closed again.
  [ -d "$UPDATE_DIR" ] || install -d -m 0755 "$UPDATE_DIR" || refuse failed verify failed "can't create $UPDATE_DIR"
  vx_root_only "$UPDATE_DIR" || refuse failed verify failed "$VX_ERROR: root keeps the update's state and the verified mirror there"
  lock
  vx_mirror || refuse failed verify failed "$VX_ERROR"
  vx_fetch || refuse failed verify failed "$VX_ERROR"
  if ! vx_verify; then
    refuse refused signature refused "$(refusal "$VX_SIG_DETAIL; signed updates are enforced by $SIGNERS" ", so nothing was changed" ". Pull a commit signed by a listed key, or remove that file to turn enforcement off (docs/LINUX_HOST.md, Signed updates).")"
  fi
  # Stable = signed releases only, before anything of the commit is copied.
  # VX_ERROR says "Nothing was changed." itself (the verified-copy block,
  # shared with provision.sh): kept when the checkout is where it was.
  if ! release_gate; then
    refuse refused release refused "$(refusal "${VX_ERROR//Nothing was changed. /}" "" "" "$VX_ERROR")"
  fi
  vx_export "$parent" || refuse failed verify failed "$VX_ERROR"
  [ -f "$VX_DIR/scripts/linux/apply-update.sh" ] \
    || refuse failed verify failed "commit $VX_SHA has no scripts/linux/apply-update.sh: there is no update to run"
  if [ "$VX_SIG_ENFORCED" = 1 ]; then
    log "$VX_SHA: $VX_SIG_DETAIL"
  else
    log "$VX_SHA: signed updates are not enforced (no $SIGNERS): the copy is the commit HEAD names, and nothing checks who made it"
  fi
  log "the verified copy of $VX_SHA is $VX_DIR"
}

# Copies of other commits, from earlier runs that were not cleaned up (a
# run by hand; the unit's RuntimeDirectory= removes its own at the end).
prune_copies() {
  local d
  for d in "$RUN_DIR"/*; do
    [ -d "$d" ] && [ ! -L "$d" ] || continue
    case ${d##*/} in "$VX_SHA") continue ;; esac
    [[ ${d##*/} =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || continue
    rm -rf -- "$d"
  done
}

cmd_prepare() {
  use_dir "$RUN_DIR"
  rm -f -- "$POINTER"
  make_copy "$RUN_DIR"
  prune_copies
  printf '%s\n' "$VX_SHA" >"$POINTER.tmp" && mv -f "$POINTER.tmp" "$POINTER" \
    || refuse failed verify failed "can't write $POINTER"
}

cmd_run() {
  local sha dir
  RUN_DIR=$(cd "$RUN_DIR" 2>/dev/null && pwd -P) || die "no $RUN_DIR: the prepare step did not run"
  POINTER=$RUN_DIR/verified
  vx_root_only "$RUN_DIR" || die "$VX_ERROR"
  [ -f "$POINTER" ] && [ ! -L "$POINTER" ] || die "no verified copy to run ($POINTER): the prepare step did not finish"
  sha=$(tr -d '[:space:]' <"$POINTER")
  rm -f -- "$POINTER"
  [[ $sha =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || die "$POINTER does not name a commit"
  dir=$RUN_DIR/$sha
  vx_root_only "$dir" || die "$VX_ERROR"
  [ -f "$dir/scripts/linux/apply-update.sh" ] && [ ! -L "$dir/scripts/linux/apply-update.sh" ] \
    || die "the verified copy $dir has no scripts/linux/apply-update.sh"
  cd /
  # The verifier's lock (relaunch held it through prepare) is not the
  # update's: apply-update.sh takes its own.
  exec 7>&-
  log "running $dir/scripts/linux/apply-update.sh (the verified copy of $sha)"
  exec env DOMOVOI_REPO_DIR="$REPO" DOMOVOI_USER="$SVC_USER" DOMOVOI_VERIFIED_SHA="$sha" \
    DOMOVOI_VERIFIED_DIR="$dir" DOMOVOI_VERIFIED_MIRROR="$VX_MIRROR" \
    bash "$dir/scripts/linux/apply-update.sh"
}

usage() {
  cat <<'EOF'
Usage: verify-update.sh prepare|run|relaunch|export [DIR]

  prepare    fetch HEAD of $DOMOVOI_REPO_DIR into root's mirror, verify it,
             and write the files root runs into /run/domovoi-update/<sha>
  run        run that copy's apply-update.sh
  relaunch   prepare, then run
  export     prepare without the update; print the copy's directory
             (under DIR, default /run/domovoi-update)
EOF
}

main() {
  local cmd=${1:-}
  WRITE_RESULT=0
  STARTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  START_S=$(date +%s)
  case $cmd in
    prepare|relaunch)
      WRITE_RESULT=1
      settings
      cmd_prepare
      if [ "$cmd" = relaunch ]; then cmd_run; fi
      ;;
    run)
      settings
      cmd_run
      ;;
    export)
      settings
      if [ -n "${2:-}" ]; then
        [[ $2 == /?* ]] || die "export DIR must be an absolute path"
        use_dir "${2%/}"
      else
        use_dir "$RUN_DIR"
      fi
      make_copy "$RUN_DIR"
      printf '%s\n' "$VX_DIR"
      ;;
    -h|--help) usage ;;
    *) usage >&2; exit 2 ;;
  esac
}

main "$@"; exit $?
