#!/usr/bin/env bash
# provision.sh: take a fresh Ubuntu 26.04 box to a running Domovoi server,
# unattended. The same script builds a bare-metal Linux host (the Beelink
# procedure in docs/LINUX_HOST.md) and the private WSL2 distro the Windows
# installer imports from Ubuntu's official .wsl image. Bare metal can also
# be Debian 13 or an Ubuntu-based Linux Mint 22 / Pop!_OS 24.04 (preflight,
# detect_platform; docs/LINUX_HOST.md, Which distro).
#
#   sudo bash provision.sh --internet always --timezone Europe/Berlin   # bare metal
#   sudo bash provision.sh --internet never \
#       --media music='C:\Users\Public\Domovoi\Music'          # inside WSL
#   sudo bash provision.sh --dry-run ...                      # say what it would do
#
# What it does, in order (each is a step with an id, see STEP_IDS):
#   preflight    root, x86_64 or aarch64, a supported system (Ubuntu 26.04,
#                Debian 13, an Ubuntu derivative on 24.04 or 26.04; others
#                stop here; on aarch64 the box's python3 must be the lock's,
#                as on Ubuntu 26.04), systemd as PID 1, waits for cloud-init
#   apt          the LINUX_HOST.md "Install" prerequisites (+ curl, gnupg,
#                zstd, tzdata, sudo, which this script needs)
#   user         the service user (default domovoi): created with password
#                login locked, or an existing one left as it is (an
#                existing account in sudo, admin or wheel is refused)
#   wsl-config   WSL only: /etc/wsl.conf (systemd, default user, interop off,
#                no automount, fstab on) and the units MS Learn says to mask
#   media        --media folders: on WSL one drvfs line per folder in
#                /etc/fstab, mounted at /srv/media/<name>; on bare metal the
#                directories themselves
#   checkout     git clone of --repo-url at --ref (default: stable, the
#                latest release, which the checkout then follows; no stable
#                branch stops the run, never a fall back to main), as the
#                service user, into
#                a directory beside --checkout-dir that is renamed into place
#                only once the ref is checked out (and HEAD verified when
#                /etc/domovoi/allowed_signers exists: docs/LINUX_HOST.md
#                "Signed updates"); an existing checkout is never moved
#   docker       Docker's key (exactly one key, the manifest's fingerprint)
#                and apt repository (Docker's Debian one on Debian, the
#                suite this system is or is based on); docker-ce at the
#                manifest's versions for that suite
#                when it is not installed yet (not held: apt upgrade moves
#                it later, as on the Beelink); the service user in the
#                docker group. The apt source names this machine's own
#                architecture (dpkg --print-architecture: amd64, arm64)
#   vm-guard     only with --vm-guard CIDR (a VM whose host shares its
#                loopback with it: the macOS host's Lima VM): an nftables
#                table, loaded at every boot by domovoi-vm-guard.service,
#                that drops this machine's and its containers' traffic to
#                CIDR except to the Ollama at --ollama-url and to DNS at
#                --vm-guard-dns; with --vm-guard-lan IFACE also the
#                household's way in: new connections arriving on IFACE
#                (the host's redirect from its LAN) reach only Domovoi's
#                LAN ports
#   gpu-runtime  x86_64 only (the NVIDIA pins are amd64 packages), and
#                only where an NVIDIA GPU is visible (WSL: /dev/dxg and
#                /usr/lib/wsl/lib/libcuda.so.1; bare metal: the driver's
#                nvidia-smi lists one): scripts/linux/gpu-runtime.sh adds
#                NVIDIA's apt repository (its key checked like Docker's), the
#                NVIDIA Container Toolkit at the manifest's versions (not
#                held) and the nvidia runtime in Docker's daemon.json, then
#                restarts Docker, so containers (the wake-word trainer) can
#                use the GPU. Never a driver. The update unit runs the same
#                helper, so a box installed before it gets it at its next
#                update. DOMOVOI_MANAGE_GPU_RUNTIME=0 in
#                /etc/default/domovoi-update skips it
#   venv         the venv and the three hash-checked installs from
#                requirements-linux-py314.lock (LINUX_HOST.md "Install").
#                Built from this box's python3 when that is the lock's
#                Python (Ubuntu 26.04); elsewhere from the CPython the
#                manifest pins, which scripts/linux/python-runtime.sh
#                installs with uv under /usr/local/lib/domovoi-python (uv
#                and CPython each checked against their SHA-256); a new pin
#                moves the venv onto it (python -m venv --upgrade)
#   env          domovoi/.env: python -m domovoi.env_bootstrap [--internet],
#                then the hardware tier's keys (its vision model included),
#                the WSL keys and the media paths, through the repo's own
#                .env writer. A key is
#                written only when it is absent or still holds what this
#                script last wrote there (kept in
#                /var/lib/domovoi-provision/env-written); one the household
#                changed (Settings, or by hand) is left alone, with a warning.
#                With --ollama-url also OLLAMA_KEEP_ALIVE (shorter on the
#                floor tier: the models hold the host's memory) and
#                LETTA_OLLAMA_BASE_URL (that Ollama by IP address, which
#                containers can reach where they can't resolve its name)
#   ollama       (skipped with --ollama-url: Ollama runs elsewhere, the Mac
#                host's own, and the models step pulls through that URL)
#                the Ollama release LINUX_HOST.md pins (version and SHA-256
#                read from that file, the x86_64 or the aarch64 tarball's),
#                its systemd unit as the doc gives it.
#                Ollama runs on every GPU it finds (inside WSL too: WSL
#                hands NVIDIA cards through) and on the CPU without one; no
#                CUDA_VISIBLE_DEVICES pin. The GPUs it found go in the final
#                line ("gpu"); the tier stays a question of memory alone.
#                Also the answers-at-once helper (scripts/linux/ollama-parallel.py
#                as root's /usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py,
#                domovoi-ollama-parallel.{service,path}, the path unit enabled,
#                /var/lib/domovoi-ollama-parallel/request the service user's):
#                the core sets OLLAMA_NUM_PARALLEL through it at runtime;
#                DOMOVOI_MANAGE_OLLAMA_PARALLEL=0 leaves it alone
#   models       the tier's two Ollama models and its vision model (pictures
#                in chat, about 1.9 GB; --no-vision-model: not pulled), each
#                checked against the manifest digest after the pull. An
#                Ollama at --ollama-url older than OLLAMA_MIN_VERSION stops
#                the run first
#                (--skip-models: no; --no-ai-models, AI chat and questions
#                left out: no, and AI_FEATURES=false in domovoi/.env; the
#                env and ollama steps run either way, see "AI chat and
#                questions" below)
#   whisper      the Whisper model at the manifest's Hugging Face revision,
#                model.bin checked against its SHA-256; the small files
#                beside it (config.json, tokenizer.json, vocabulary.*) come
#                from that revision but are not hashed  (--skip-models: no)
#   piper        the three Piper voices (SHIPPED_VOICES), each checked against
#                PIPER_PINS; a configured voice outside them is left to the core;
#                and voice ID's speaker model (domovoi/clients/speaker_encoder.py,
#                MODEL_URL), checked against MODEL_SHA256, into the same folder
#   phone-app    the Android app phones install from this server: the APKs
#                android/release.json names (about 100 MB), from the
#                project's GitHub release, each kept only if its pinned
#                size, SHA-256 and release-key signature check out
#                (domovoi/android_app.py fetch and check_apk), into the
#                core's cache. Like the voices, fetched whatever the
#                internet answer. Never fatal: when it can't (no internet),
#                the install finishes, the step and the finish step say
#                "The phone app couldn't be downloaded: ...", and the
#                final line's "phone_app" is false; a re-run tries again,
#                and skips it once it is here
#   images      the database images the compose file pins, and docker build of
#                domovoi-mpd exactly as the core builds it: only when the tag
#                names no image, or this script built the image it names and
#                Dockerfile.mpd changed since (an image the core or the update
#                unit built is theirs to keep current). Each build is recorded
#                in /var/lib/domovoi-provision/mpd-image.json for the core's
#                container guard; a build that moved the tag removes the rooms'
#                players still on the old image and restarts a running core,
#                which recreates them on the new one, as an update does
#   searxng      the search helper, started for always/sometimes, off for never
#   os-jobs      the system's own background jobs follow the internet answer:
#                scripts/linux/os-jobs.sh masks the updaters, news and
#                crash-report timers (on Debian: the apt timers that run
#                unattended-upgrades) for never and puts them back for
#                always/sometimes; on WSL it disables and masks wsl-pro and
#                snapd whatever the answer. The update unit runs the same
#                helper after every healthy restart or update, so an answer
#                changed later in Settings follows there
#   units        the three shipped units from scripts/linux/units/, the
#                restart sudoers grant, sleep targets masked, and the
#                journal kept on disk (scripts/linux/units/journald-domovoi.conf
#                as /etc/systemd/journald.conf.d/50-domovoi.conf, then
#                systemd-journald restarted; DOMOVOI_MANAGE_JOURNAL=0 in
#                /etc/default/domovoi-update leaves the journal alone), and
#                the file-cache trim (scripts/linux/cache-trim.py as root's
#                /usr/local/lib/domovoi-cache-trim/cache-trim.py, its
#                domovoi-cache-trim.service and .timer, the timer enabled;
#                it trims inside WSL only; DOMOVOI_MANAGE_CACHE_TRIM=0
#                leaves it alone), and Friend Houses' firewall
#                (scripts/linux/fh-firewall.sh as root's
#                /usr/local/lib/domovoi-fh-firewall/fh-firewall.sh and
#                domovoi-fh-firewall.service, enabled and started: the Tor
#                container's network reaches the internet only;
#                DOMOVOI_MANAGE_FH_FIREWALL=0 leaves it alone); the locked-down
#                document worker (scripts/linux/doc-sandbox.sh); on WSL with media folders, Docker
#                ordered after their mounts
#                (docker.service.d/50-domovoi-media.conf, Wants= and
#                After=, a daemon-reload, never a Docker restart)
#   timezone     bare metal: --timezone, through timedatectl. WSL: the zone
#                follows Windows (WSL rewrites /etc/localtime and
#                /etc/timezone at every distro start), so --timezone is
#                ignored with a warning; the step only checks that the two
#                files name the same zone, and when they don't writes
#                /etc/timezone from /etc/localtime and restarts core and web
#   start        enable and start domovoi-db, domovoi-core, domovoi-web; wait
#                for /v1/health and /api/health
#   update-unit  scripts/linux/install-update-unit.sh (the dashboard's update
#                button), with DOMOVOI_USE_LOCK=1 in
#                /etc/default/domovoi-update: a box installed from the
#                hash-pinned lock re-syncs from it on every update too; and
#                DOMOVOI_UPSTREAM_BRANCH="stable main" there, so updates
#                follow one of the two release channels and nothing else
#   finish       result, setup-code presence (never its content), the GPUs;
#                then, for a person at the terminal only, the setup code on
#                the terminal's own device (show_setup_code)
#
# Nothing of the checkout runs or is read as root but its commit's own
# files: right after the checkout step, every run (a re-run too, when that
# step is skipped), HEAD is fetched into the update unit's root-owned mirror
# (/var/lib/domovoi-update/mirror.git, every object checked), its signature
# verified there while /etc/domovoi/allowed_signers exists, and
# scripts/linux and docs/LINUX_HOST.md written out of it into
# /run/domovoi-provision/<sha> (plain files, root's; removed when the run
# ends). The pin manifest, the Ollama pin, gpu-runtime.sh, os-jobs.sh, the
# units, the journald drop-in and install-update-unit.sh are read from
# there (delta security review 2026-10-16, S4: on a re-run the working
# tree is the service user's, and so is every edit in it). The code that
# makes the copy is the verified-copy block below, the same text as
# scripts/linux/update-verifier.sh's, the update unit's verifier.
#
# Idempotent and resumable. Each finished step leaves a marker in
# /var/lib/domovoi-provision/steps/<id> holding a hash of that step's inputs
# (options, pins, the repo files it installs from). A step is skipped when
# its marker matches and a quick check says its result is still there; a
# killed run starts again at the first step without a matching marker, and
# a changed input re-runs only the steps it feeds. A second run on a
# finished box skips every step and restarts nothing.
#
# AI chat and questions (owner decision 2026-10-21: optional, included by
# default). --ai-models includes them, --no-ai-models leaves them out; the
# answer goes into domovoi/.env as AI_FEATURES=true|false (a managed key,
# like the models'), and No skips the models step only: Whisper, the Piper
# voices and Ollama itself are installed either way, so turning AI on
# later in Settings (Models) needs no root. With neither option: a box
# whose domovoi/.env already has AI_FEATURES keeps that answer, else the
# one question this script asks, only when stdin is a terminal and not in
# a dry run ("Include AI chat and questions? ... [Y/n]", on stderr; Enter
# or yes includes them, n or no leaves them out, anything else asks again,
# end of input includes them), else yes. On a box set up before, the
# household's saved answer wins over an option: AI_FEATURES, once changed
# in Settings or by hand, is kept like any managed key, and after the env
# step the run follows what domovoi/.env holds, read as the core reads it
# (blank or unknown is on): the models step pulls only when that is on,
# and the final line's "ai" is that value, not the option's.
#
# Machine-readable progress for the Windows installer's UI: every line on
# stdout that starts with "@@DOMOVOI " is one JSON object:
#   {"v":1,"step":"venv","index":10,"total":24,"state":"start","percent":25,
#    "message":"Installing Python packages"}
# state is start, progress, done, skip or fail (plan in a dry run); the
# percent never goes down; progress lines of a download add "bytes" and
# "bytes_total" (null when the size is unknown). Every run ends with exactly
# one line that has "step":"finish", "final":true and "result" (ok, failed,
# rerun_after_restart, dry_run, usage_error, busy, help, or stopped: a run
# given --stop-before STEP that got there, exit 0, STEP not run),
# "restart_required" (WSL: /etc/wsl.conf changed and takes effect only after
# `wsl --terminate <distro>`; this script never restarts the distro itself),
# "exit_code", "failed_step", "message" (why, for anything but ok) and
# "gpu": the names of the GPUs Ollama found at its last start, a JSON list,
# [] when it runs on the CPU alone, null when that is unknown (no Ollama
# start in this boot's journal yet, or a run that stopped before it), and
# "ai": true when AI chat and questions are included, false when they are
# left out, null when the run stopped before that was settled; and
# "phone_app": true when the Android app is on this server for phones,
# false when the phone-app step couldn't download it (the install is still
# ok: a warning), null when unknown (no app release yet, or a run that
# stopped before that step).
# Only a SIGKILL leaves no final line. Everything else on stdout and stderr
# is for people. A run that got past the run lock keeps the same final
# object in /var/lib/domovoi-provision/result.json (a refused one leaves
# that file to the run that holds the lock).
#
# Exit codes: 0 done (or dry run, --help, or stopped before the step
# --stop-before named), 1 a step failed (or not
# root), 2 bad usage, 3 WSL without systemd as PID 1: /etc/wsl.conf was
# written, terminate the distro and run this again, 4 another run of this
# script holds the run lock (busy): wait for it, then run this again.
#
# Pins. Whatever the repository pins is read from the checkout at the commit
# being installed, never copied: the lock, the compose images, the MPD
# image's base, PIPER_PINS, the Ollama release in docs/LINUX_HOST.md. The
# few with no home in the repo (docker-ce versions and key, the NVIDIA
# Container Toolkit's versions and key, the Whisper revision and model.bin
# SHA-256, the tier models and their digests, uv and the CPython for a box
# whose python3 is not the lock's) are in
# scripts/linux/provision-manifest.conf, read from the same checkout.
# Checked against a pin, and a mismatch stops the run: every Python package
# (the lock's hashes), the Ollama tarball (SHA-256), uv and CPython where
# they are installed (SHA-256), Docker's apt key and
# NVIDIA's (fingerprints; apt then checks the packages against the index
# that key signs), the compose images and the MPD image's base (digests),
# each Ollama model (digest),
# Whisper's model.bin and the Piper voice (SHA-256), the phone app's APKs
# (android/release.json: size, SHA-256 and the release key's signature).
# Not hashed by this
# script: the system's own packages (apt checks them against Ubuntu's or
# Debian's signed archive, at whatever version it serves), what Dockerfile.mpd installs
# with apt inside the image build, and Whisper's small files beside
# model.bin (config.json, tokenizer.json, vocabulary.*), which come from
# the pinned Hugging Face revision over HTTPS.
#
# DOMOVOI_PROVISION_ROOT is for the tests only
# (scripts/linux/tests/test-provision.sh): a directory put in front of every
# system path this reads or writes (/etc, /var, /proc, /usr/local, ...). It
# takes effect only together with DOMOVOI_PROVISION_TEST_HARNESS=1; either one
# without the other makes the script refuse to run. Never set them on a host.
# With both set, DOMOVOI_PROVISION_TEST_TTY=1 has the script take its stdin
# for a terminal (the AI question), which a hermetic test can't give it.

set -Eeuo pipefail

# Every git this script runs reads objects as they are: no refs/replace and
# no grafts, so HEAD's signature check sees the commit it names (rc2 review
# C3; the checkout's .git is the service user's).
export GIT_NO_REPLACE_OBJECTS=1 GIT_GRAFT_FILE=/dev/null
# And without the hint git prints for that graft file, in every git it
# starts (the service user's included): one config entry, from the environment.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=advice.graftFileDeprecated GIT_CONFIG_VALUE_0=false
umask 022

PROG=provision
PROGRESS_PREFIX='@@DOMOVOI '
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

# ─── Output and the final line ───────────────────────────────────────────
# First of all, so that every way out of this script (a usage error, a
# refused harness variable, not root, the run lock) ends with one final
# progress line.

log() { printf '%s: %s\n' "$PROG" "$*"; }
WARNINGS=0
warn() { WARNINGS=$((WARNINGS + 1)); printf '%s: WARNING: %s\n' "$PROG" "$*"; }

json_str() {
  local s=$1
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  s=${s//$'\r'/\\r}
  s=${s//$'\t'/\\t}
  s=$(printf '%s' "$s" | LC_ALL=C tr -d '\000-\010\013\014\016-\037\177')
  printf '"%s"' "$s"
}

STEP_IDS=(preflight apt user wsl-config media checkout docker vm-guard gpu-runtime venv env ollama models whisper piper phone-app images searxng os-jobs units timezone start update-unit finish)
declare -A STEP_WEIGHT=(
  [preflight]=1 [apt]=6 [user]=1 [wsl-config]=1 [media]=1 [checkout]=3 [docker]=6 [vm-guard]=1 [gpu-runtime]=1
  [venv]=15 [env]=1 [ollama]=8 [models]=25 [whisper]=4 [piper]=1 [phone-app]=2 [images]=6
  [searxng]=4 [os-jobs]=1 [units]=1 [timezone]=1 [start]=6 [update-unit]=2 [finish]=2
)
declare -A STEP_TITLE=(
  [preflight]="Checking this machine"
  [apt]="Installing system packages"
  [user]="Creating the service user"
  [wsl-config]="Configuring the WSL distro"
  [media]="Connecting the media folders"
  [checkout]="Getting the Domovoi code"
  [docker]="Installing Docker Engine"
  [vm-guard]="Limiting what this VM reaches on its host"
  [gpu-runtime]="Setting up the GPU for containers"
  [venv]="Installing Python packages"
  [env]="Writing the settings file"
  [ollama]="Installing Ollama"
  [models]="Downloading the AI models"
  [whisper]="Downloading the speech recognition model"
  [piper]="Downloading the voices and wake words"
  [phone-app]="Downloading the phone app"
  [images]="Getting the container images"
  [searxng]="Setting up the search helper"
  [os-jobs]="Setting Ubuntu's background jobs"
  [units]="Installing the services"
  [timezone]="Setting the time zone"
  [start]="Starting Domovoi"
  [update-unit]="Installing the updater"
  [finish]="Finishing"
)
STEP_TOTAL=${#STEP_IDS[@]}
STEP_ID=""
STEP_INDEX=0
STEP_W=0
CUM_PCT=0
LAST_PCT=0
FINAL_EMITTED=0
FAILED_STEP=""
RESTART_REQUIRED=false
LAST_ERR=""
WATCH_PID=""
LOCK_PID=""
CLONE_TMP_ACTIVE=""
COPY_ACTIVE=""
TMP_DIR=""
DRY_RUN=0
WSL=0
TIER_EFF=""
HEAD_SHA=""
# The GPUs Ollama found (detect_gpus): a JSON list of names, [] for the
# CPU alone, null while unknown.
GPU_JSON=null
# AI chat and questions (see the top of this file): yes or no once
# settled (decide_ai), empty before; AI_WHY says where the answer came from.
AI=""
AI_WHY=""
# THE ONE RULE for AI's memory (owner, 2026-12-24): AI chat and questions
# need a computer with at least this much memory. "GB:MiB": what people are
# told, then the cut-off on the memory as the system reports it. MemTotal
# reads under the label: a 16 GB PC shows about 15,700 MiB, and one whose
# graphics chip borrows 2 GB about 13,900; a 12 GB one never passes 12,288.
# This line is the only copy: the server (domovoi/ai_memory.py) reads it
# from this file. Windows Setup and the Mac installer refuse to install at
# all under 16 GB, so their computers are never under this line
# (domovoi/tests/test_ai_memory.py holds them to that).
AI_MIN_MEM=16:13000
# --ai-any-memory: include AI on a computer under the line all the same.
AI_ANY_MEMORY=0
# 1 when the answer was "no" because of the memory.
AI_SHORT=0
# 1 when AI came from domovoi/.env (no option, no question): the household's
# answer, which the env step then never records as the script's own.
AI_FROM_ENV=0
AI_UNSETTLED=0
# 1 when the .env, after the env step, said otherwise than the option.
AI_OVERRIDDEN=0
AI_FLAG_NAME=""
# 1 once this run is past its checks and holds the run lock: only then is
# result.json its to write, and the restart question worth asking.
STARTED=0
DASHBOARD_URL=http://localhost:6369

# emit STATE MESSAGE [EXTRA]: one progress line. EXTRA is more JSON fields,
# already encoded, without the surrounding braces.
emit() {
  local state=$1 msg=$2 extra=${3-} pct
  case $state in
    done|skip) pct=$((CUM_PCT + STEP_W)) ;;
    progress) pct=${PROGRESS_PCT:-$CUM_PCT} ;;
    *) pct=$CUM_PCT ;;
  esac
  # Never backwards: a step's second wait (the dashboard after the core)
  # starts below where its first one got to.
  if [ "$state" != fail ]; then
    [ "$pct" -ge "$LAST_PCT" ] || pct=$LAST_PCT
    LAST_PCT=$pct
  fi
  printf '%s{"v":1,"step":"%s","index":%d,"total":%d,"state":"%s","percent":%d,"message":%s%s}\n' \
    "$PROGRESS_PREFIX" "$STEP_ID" "$STEP_INDEX" "$STEP_TOTAL" "$state" "$pct" "$(json_str "$msg")" "${extra:+,$extra}"
}

# emit_frac PERMILLE MESSAGE [EXTRA]: a progress line PERMILLE/1000 of the
# way through the current step.
emit_frac() {
  local f=$1 pct
  [ "$f" -le 999 ] || f=999
  [ "$f" -ge 0 ] || f=0
  pct=$((CUM_PCT + STEP_W * f / 1000))
  PROGRESS_PCT=$pct emit progress "$2" "${3-}"
}

# emit_bytes N TOTAL MESSAGE: a download's progress (TOTAL 0 = unknown).
emit_bytes() {
  local n=$1 total=$2 f=0 t=null
  if [ "$total" -gt 0 ] 2>/dev/null; then
    f=$((n * 1000 / total))
    t=$total
  fi
  emit_frac "$f" "$3" "\"bytes\":$n,\"bytes_total\":$t"
}

# final_line RESULT EXIT_CODE MESSAGE: the last progress line. A run that
# holds the run lock also keeps it in result.json.
final_line() {
  local result=$1 code=$2 msg=$3 fs=null head=null state=done pct=$LAST_PCT obj
  [ -z "$FAILED_STEP" ] || fs=$(json_str "$FAILED_STEP")
  if [ -n "$HEAD_SHA" ]; then head=$(json_str "$HEAD_SHA"); fi
  case $result in failed|usage_error|busy) state=fail ;; esac
  [ "$result" != ok ] || pct=100
  STEP_ID=finish
  STEP_INDEX=$STEP_TOTAL
  obj=$(printf '{"v":1,"step":"finish","index":%d,"total":%d,"state":"%s","percent":%d,"message":%s,"final":true,"result":"%s","restart_required":%s,"exit_code":%d,"failed_step":%s,"head":%s,"tier":%s,"wsl":%s,"gpu":%s,"ai":%s,"phone_app":%s,"warnings":%d,"dashboard":"%s"}' \
    "$STEP_TOTAL" "$STEP_TOTAL" "$state" "$pct" "$(json_str "$msg")" "$result" \
    "$RESTART_REQUIRED" "$code" "$fs" "$head" "$(json_str "$TIER_EFF")" \
    "$([ "$WSL" = 1 ] && echo true || echo false)" "$GPU_JSON" \
    "$(case $AI in yes) echo true ;; no) echo false ;; *) echo null ;; esac)" \
    "$(case ${PHONE_APP:-} in yes) echo true ;; no) echo false ;; *) echo null ;; esac)" "$WARNINGS" "$DASHBOARD_URL")
  printf '%s%s\n' "$PROGRESS_PREFIX" "$obj"
  FINAL_EMITTED=1
  if [ "$STARTED" = 1 ] && [ "$DRY_RUN" = 0 ] && [ -d "$STATE_DIR" ]; then
    printf '%s\n' "$obj" >"$RESULT_FILE.tmp" && mv -f "$RESULT_FILE.tmp" "$RESULT_FILE" || true
  fi
}

# ─── Failure and exit ────────────────────────────────────────────────────

trap 'LAST_ERR="line $LINENO: $BASH_COMMAND (exit $?)"' ERR

# die MESSAGE: stop the run. The message also goes to a file, so a die in a
# subshell still names the cause in the final line.
die() {
  printf '%s: FATAL: %s\n' "$PROG" "$1" >&2
  if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then printf '%s' "$1" >"$TMP_DIR/fail-message"; fi
  exit 1
}

stop_watch() {
  if [ -n "$WATCH_PID" ]; then
    kill "$WATCH_PID" 2>/dev/null || true
    wait "$WATCH_PID" 2>/dev/null || true
    WATCH_PID=""
  fi
}

# The run lock's holder (take_lock) goes with this shell; ending it here
# frees the lock at once rather than at its next look at this shell.
release_lock() {
  if [ -n "$LOCK_PID" ]; then
    kill "$LOCK_PID" 2>/dev/null || true
    wait "$LOCK_PID" 2>/dev/null || true
    LOCK_PID=""
  fi
}

on_exit() {
  local rc=$? msg=""
  set +e
  trap - ERR
  stop_watch
  if [ "$FINAL_EMITTED" = 0 ]; then
    # Every deliberate exit writes its own final line first; anything else
    # (a failed command under set -e, a signal) is a failure.
    [ "$rc" != 0 ] || rc=1
    if [ -n "$TMP_DIR" ] && [ -s "$TMP_DIR/fail-message" ]; then msg=$(cat "$TMP_DIR/fail-message"); fi
    [ -n "$msg" ] || msg=${LAST_ERR:-"stopped (exit $rc)"}
    if [ -n "$STEP_ID" ] && [ "$STEP_ID" != finish ]; then
      FAILED_STEP=$STEP_ID
      emit fail "$msg"
    fi
    if [ "$STARTED" = 1 ]; then compute_restart_required; fi
    final_line failed "$rc" "$msg"
  fi
  # A clone that never reached its place (do_checkout): the next run starts
  # it again from nothing.
  if [ -n "$CLONE_TMP_ACTIVE" ]; then rm -rf -- "$CLONE_TMP_ACTIVE"; fi
  # The verified copy this run read the checkout from.
  if [ -n "$COPY_ACTIVE" ]; then rm -rf -- "$COPY_ACTIVE"; fi
  # What an offline kit's step had copied off the stick.
  if [ -n "${OFFLINE_KIT:-}" ] && [ -n "${KIT_STAGE:-}" ] && [ -d "$KIT_STAGE" ]; then rm -rf -- "$KIT_STAGE"; fi
  if [ -n "$TMP_DIR" ]; then rm -rf "$TMP_DIR"; fi
  release_lock
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# refuse CODE RESULT MESSAGE: stop before doing anything, saying why.
refuse() {
  printf '%s: %s\n' "$PROG" "$3" >&2
  final_line "$2" "$1" "$3"
  exit "$1"
}

# ─── The test harness's root ─────────────────────────────────────────────

ROOT=""
RELEASE_KEY_TEST=""
if [ -n "${DOMOVOI_PROVISION_ROOT:-}" ] || [ -n "${DOMOVOI_PROVISION_TEST_HARNESS:-}" ]; then
  if [ "${DOMOVOI_PROVISION_TEST_HARNESS:-}" != 1 ] || [[ ${DOMOVOI_PROVISION_ROOT:-} != /* ]] \
      || [ ! -d "$DOMOVOI_PROVISION_ROOT" ] || [ "$(cd "$DOMOVOI_PROVISION_ROOT" && pwd -P)" = / ]; then
    refuse 2 usage_error "DOMOVOI_PROVISION_ROOT and DOMOVOI_PROVISION_TEST_HARNESS are for its test harness only, and only together; unset both and run it again"
  fi
  ROOT=${DOMOVOI_PROVISION_ROOT%/}
  SVC_PATH=$PATH
  # Its own throwaway release key, for the offline-kit cases (kit_release_check).
  if [ -n "${DOMOVOI_TEST_RELEASE_KEY:-}" ]; then RELEASE_KEY_TEST=$DOMOVOI_TEST_RELEASE_KEY; fi
else
  # Root runs what it finds on PATH: take it from no one's shell setup.
  PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
  export PATH
  SVC_PATH=$PATH
fi
# Domovoi's release key (windows/installer/release-signing.pub; install.sh
# and apply-update.sh carry the same line): an offline kit's signed release
# manifest is held to it before anything from the kit is used
# (kit_release_check). The test harness alone may name its own, above.
# Harness variables, all three needed: DOMOVOI_PROVISION_TEST_HARNESS=1,
# DOMOVOI_PROVISION_ROOT, then DOMOVOI_TEST_RELEASE_KEY.
RELEASE_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILvBNVEbpKFujjOMo0O6hZ68A2HQDzuCPFbKabVts6fS'
RELEASE_KEY=${RELEASE_KEY_TEST:-$RELEASE_KEY}
export LANG=C.UTF-8 DEBIAN_FRONTEND=noninteractive
# Ubuntu's needrestart would otherwise restart services (docker, ollama) in
# the middle of a run when apt upgrades a library they use.
export NEEDRESTART_MODE=l NEEDRESTART_SUSPEND=1

# ─── Paths (system paths carry the test harness's root) ──────────────────

STATE_DIR=$ROOT/var/lib/domovoi-provision
STEP_DIR=$STATE_DIR/steps
RESULT_FILE=$STATE_DIR/result.json
LOCK_FILE=$STATE_DIR/lock
PENDING_FILE=$STATE_DIR/wsl-conf-pending
UNITS_CHANGED_FILE=$STATE_DIR/units-changed
# The env step's own record: what it last wrote into domovoi/.env (KEY=VALUE
# lines), the .env's hash when it last changed it (the start step's input),
# and a note that it is creating the .env (a run killed then still owns it).
ENV_RECORD=$STATE_DIR/env-written
ENV_STAMP=$STATE_DIR/env-stamp
ENV_CREATING=$STATE_DIR/env-creating
# A new install took the smaller routing model for its card (router_small).
ROUTER_SMALL_MARK=$STATE_DIR/router-small
# Present while the podcast episodes could not be moved into their Windows
# folder (move_podcasts): the env step then runs again on the next run.
PODCASTS_HELD=$STATE_DIR/podcasts-move-held
# The images step's record of the music player image it last built (the
# image ID, the tag, Dockerfile.mpd's hash, when): root's, 0644, read by the
# core's container guard as the evidence that the new image is Domovoi's own
# build (domovoi/container_guard/engine.py, provision_evidence) and by the
# next run to tell whether Dockerfile.mpd changed since.
MPD_RECORD=$STATE_DIR/mpd-image.json
# The settings domovoi-update.service reads (docs/LINUX_HOST.md, Updates
# from the dashboard): this script writes DOMOVOI_USE_LOCK there and reads
# DOMOVOI_MANAGE_OS_JOBS and DOMOVOI_MANAGE_GPU_RUNTIME.
UPDATE_DEFAULTS=$ROOT/etc/default/domovoi-update
CACHE_DIR=$ROOT/var/cache/domovoi-provision
PROC=$ROOT/proc
OS_RELEASE=$ROOT/etc/os-release
WSL_CONF=$ROOT/etc/wsl.conf
FSTAB=$ROOT/etc/fstab
UNIT_DIR=$ROOT/etc/systemd/system
SUDOERS_DIR=$ROOT/etc/sudoers.d
APT_KEYRING=$ROOT/etc/apt/keyrings/docker.asc
APT_SOURCE=$ROOT/etc/apt/sources.list.d/docker.sources
SIGNERS_FILE=$ROOT/etc/domovoi/allowed_signers
ZONEINFO=$ROOT/usr/share/zoneinfo
LOCALTIME=$ROOT/etc/localtime
OLLAMA_PREFIX=$ROOT/usr/local
OLLAMA_BIN=$OLLAMA_PREFIX/bin/ollama
OLLAMA_STAMP=$OLLAMA_PREFIX/lib/ollama/.domovoi-provision
# As the box sees them (fstab lines, .env values): no harness root.
MEDIA_BASE=/srv/media
SYSTEMCTL_PATH=/usr/bin/systemctl
OLLAMA_API=http://127.0.0.1:11434
# --ollama-url: an Ollama this script doesn't install or run (the macOS
# host's, reached from its Lima VM at host.lima.internal). 1 when given.
OLLAMA_EXTERNAL=0
# The oldest Ollama Domovoi runs on: Qwen3-VL, every tier's vision model,
# needs 0.12.7 (ollama.com/library/qwen3-vl, read 2026-10-28). The same
# value as MIN_OLLAMA_VERSION in domovoi/clients/ollama.py (a test holds
# the two together); checked against an Ollama at --ollama-url, which this
# script doesn't pin (the pinned one is newer).
OLLAMA_MIN_VERSION=0.12.7
# OLLAMA_KEEP_ALIVE written with --ollama-url, by tier. An outside Ollama
# is the host's (the Mac's Metal one): there the models hold the host's own
# memory, about 5.3 GB on a 16 GB Mac for the floor tier (mac-installer
# Phase 0, S5), and a load from its SSD onto the GPU takes seconds, not the
# CPU host's 54 s. So the floor tier lets them go after half an hour;
# standard keeps the core's own default. Without --ollama-url nothing is
# written and the core's default (24h, domovoi/config.py) holds.
EXTERNAL_KEEP_ALIVE_FLOOR=30m
EXTERNAL_KEEP_ALIVE_STANDARD=24h
# --host-stt-url URL / --host-stt-model NAME: a speech-to-text service on
# the host (a Mac host's Metal Whisper, whisper.cpp's server, reached from
# its Lima VM at host.lima.internal:6371; mac-installer PHASE8A-STT.md).
# The core hears turns there first, its own Whisper (still installed and
# loaded) when it doesn't answer: WHISPER_REMOTE_URL / WHISPER_REMOTE_MODEL
# in .env, and with --vm-guard one more accept rule in the OUTPUT chain only
# (this machine's own processes, the core; never the forward chain, so
# plugins' containers can't reach it). Without the option nothing of this
# is written: a Linux or Windows box is exactly as before.
HOST_STT_URL=""
HOST_STT_MODEL=small.en
# --host-stt-shares-gpu: with --host-stt-url, that service runs on the same
# graphics chip as the AI models at --ollama-url (a Mac: whisper-server and
# Ollama both on Metal). WHISPER_REMOTE_SHARES_GPU=true in .env, which the
# core reads to route around the contention; false with --host-stt-url
# alone. Set by the Mac helper only.
HOST_STT_SHARES_GPU=0
# --vm-guard CIDR and --vm-guard-dns IP (repeatable): see the vm-guard step.
VM_GUARD_NET=""
VM_GUARD_DNS=()
# --vm-guard-lan IFACE: the interface the host's LAN redirect delivers on
# (Lima's vzNAT: lima0). New connections from it reach only these TCP ports:
# the short address (80; the host redirects it only while nothing on the
# host itself uses it), the dashboard, the core, the rooms' streams and the
# plugin ports, the same
# list the Windows installer's firewall rules and the Mac's pf redirect carry
# (windows/common/Ports.cs, mac/Sources/DomovoiMacKit/PfAnchor.swift;
# domovoi/tests/test_lan_port_parity.py keeps the three equal).
VM_GUARD_LAN_IF=""
VM_GUARD_LAN_PORTS="80, 6369, 6370, 7676, 8050-8099, 8096, 9467"
VM_GUARD_FILE=$ROOT/etc/domovoi/vm-guard.nft
VM_GUARD_UNIT=domovoi-vm-guard.service
# This machine's architecture, as the kernel names it (x86_64, aarch64).
MACHINE_ARCH=$(uname -m)
CORE_HEALTH_URL=http://127.0.0.1:6370/v1/health
WEB_HEALTH_URL=http://127.0.0.1:6369/api/health
LOCK_NAME=requirements-linux-py314.lock
# faster-whisper, installed without its declared dependencies
# (requirements-no-deps.in says why).
NODEPS_LOCK_NAME=requirements-linux-py314-no-deps.lock

# ─── Options ─────────────────────────────────────────────────────────────

REPO_URL=https://github.com/coders-farm-official/domovoi
# The release channel (docs/LINUX_HOST.md, Release channels): stable moves
# only to a release's commit, main carries every change. New installs
# follow stable. Before the first release origin has no stable branch, and
# the defaults then take main instead, saying so (checkout_ref).
REF=stable
TRACK_BRANCH=stable
REF_GIVEN=0
CHECKOUT=/opt/domovoi
SVC_USER=domovoi
INTERNET=""
TIER=auto
TIMEZONE=""
LAN_IP=""
MEDIA_ARGS=()
WSL_OPT=auto
SKIP_MODELS=0
PULL_VISION=1
# --keep-ollama: what Domovoi's Windows Setup passes when it only updates.
KEEP_OLLAMA=0
# --ai-models / --no-ai-models: yes or no; empty, neither was given.
AI_FLAG=""
DRY_RUN=0
HEALTH_TIMEOUT=900
ALLOWED_SIGNERS=""
KEEP_DOWNLOADS=0
STOP_BEFORE=""
# --restore-identity FILE: a house identity backup (docs/SECURITY_PRIVACY.md,
# "Keeping the house identity"), made this install's identity right before
# the start step, after the backup is checked (format and key pair) by
# python -m domovoi.server_identity as the service user. A different
# identity already here is never replaced: the run stops instead.
RESTORE_IDENTITY=""
# --offline-kit DIR: install from an offline kit (docs/OFFLINE_KIT.md): the
# folder of a kit, as scripts/linux/install.sh --kit hands it on. Empty: online.
OFFLINE_KIT=""

usage() {
  cat <<'EOF'
Usage: sudo bash provision.sh [options]

Takes a fresh Ubuntu 26.04 box (bare metal, or the Windows installer's WSL2
distro) to a running Domovoi server; on bare metal also Debian 13, or
Linux Mint 22 / Pop!_OS 24.04 (Ubuntu-based). Safe to run again: finished
steps are skipped, a killed run resumes, a changed option re-runs what it
feeds.

  --repo-url URL        the repository to clone (default:
                        https://github.com/coders-farm-official/domovoi; a
                        local path or git bundle works too)
  --ref REF             a branch, tag or full commit SHA to install (default:
                        stable, the latest release; without a stable
                        branch the run stops). Read by its
                        shape: a full SHA is that commit, v<digit>... and
                        tags/NAME a tag, refs/heads/NAME a branch; stable and
                        main are always the branches; any other name is the
                        tag of that name when there is one, else the branch
  --track-branch NAME   for a tag or SHA: the branch the checkout follows for
                        updates (default: stable, which must exist). REF must
                        be on its history, or newer than it on the same line
                        (then updates resume with the next release that
                        includes REF)
  --checkout-dir DIR    where the checkout goes (default: /opt/domovoi)
  --user NAME           the service user (default: domovoi). Created with no
                        password login; an existing account is used as it
                        is, and one in sudo, admin or wheel is refused
  --internet ANSWER     always | sometimes | never: the household's internet
                        answer, written into a NEW domovoi/.env (python -m
                        domovoi.env_bootstrap --internet). Required on WSL.
  --tier TIER           auto | floor | standard: the hardware tier's models
                        (default: auto, from this box's MemTotal)
  --timezone ZONE       bare metal: an IANA zone (America/New_York) to set
                        with timedatectl. Ignored on WSL, with a warning:
                        there the zone follows Windows (WSL sets it at
                        every distro start)
  --ollama-url URL      use the Ollama at URL (http://HOST:PORT) instead of
                        installing one: the ollama step is skipped, the
                        models step pulls and checks the tier's models
                        through URL (which must be Ollama 0.12.7 or newer),
                        and OLLAMA_URL=URL goes in .env, with
                        OLLAMA_KEEP_ALIVE (30m on the floor tier, else 24h)
                        and LETTA_OLLAMA_BASE_URL (URL by IP address, for
                        containers). A macOS host's Lima VM passes
                        http://host.lima.internal:11434
  --host-stt-url URL    a speech-to-text service on the host (whisper.cpp's
                        server, http://HOST:PORT; a Mac host passes
                        http://host.lima.internal:6371): WHISPER_REMOTE_URL
                        in .env, so the core hears turns there first and its
                        own Whisper when it doesn't answer; with --vm-guard
                        this machine (not its containers) may reach it
  --host-stt-model NAME with --host-stt-url: the model it runs, for the
                        records (default small.en)
  --host-stt-shares-gpu with --host-stt-url: that service shares the graphics
                        chip with the AI models (a Mac's Metal):
                        WHISPER_REMOTE_SHARES_GPU=true in .env (false
                        without it)
  --vm-guard CIDR       VM mode (a Lima VM on a Mac): drop this machine's
                        and its containers' connections to CIDR, the host's
                        side of the VM network (Lima: 192.168.5.0/24),
                        except to the Ollama at --ollama-url (needed) and
                        to DNS at --vm-guard-dns. An nftables table, loaded
                        at every boot by domovoi-vm-guard.service
  --vm-guard-dns IP     with --vm-guard: a DNS server inside CIDR this
                        machine may still reach on port 53 (repeatable;
                        Lima: 192.168.5.3)
  --vm-guard-lan IFACE  with --vm-guard: the interface the host's redirect
                        from its home network arrives on (Lima's vzNAT:
                        lima0). New connections from it reach only
                        Domovoi's LAN ports (TCP 80, 6369, 6370, 7676,
                        8050-8099, 8096, 9467); replies, ICMP and DHCP pass
  --lan-ip IP           write MPD_HTTP_BASE=http://IP (default: the repo's
                        "auto", which finds this host's LAN address itself)
  --media NAME=PATH     a media folder (repeatable). On WSL PATH is a Windows
                        folder (C:\Users\Public\Domovoi\Music), mounted alone
                        at /srv/media/NAME through /etc/fstab; on bare metal a
                        Linux path outside other users' homes. music,
                        pictures, documents, audiobooks, podcasts and
                        videos set MUSIC_DIR, PICTURES_DIR, ... VIDEOS_DIR
                        in .env.
                        The .env keys this script sets (models, Whisper,
                        MPD_HTTP_BASE, media folders) are written only while
                        they still hold what it last wrote: a value changed
                        in Settings or by hand is kept, with a warning.
  --wsl, --no-wsl       force WSL mode on or off (default: detected from the
                        kernel, the rule domovoi/host_kind.py uses)
  --ai-models           include AI chat and questions (the default): pull
                        the tier's AI models, about 6.4 GB (about 9.1 GB on
                        a box with 24 GB of memory or more), and write
                        AI_FEATURES=true in domovoi/.env
  --no-ai-models        leave AI chat and questions out: no AI models are
                        pulled, and AI_FEATURES=false. Voice commands,
                        music, timers and everything else work either way;
                        speech recognition, the voices and the wake word
                        are installed as usual. Ollama itself is installed
                        too, so AI can be turned on later on the dashboard
                        (Settings, Models), which downloads the models then.
                        With neither option: a box set up before keeps the
                        answer in its domovoi/.env; otherwise the script
                        asks once when run from a terminal (Enter: yes),
                        and takes yes when it can't ask. Either option
                        leaves an answer changed in Settings as it is, and
                        the models are pulled only when that answer is on
  --ai-any-memory       include AI chat and questions on a computer with
                        less memory than they need (AI_MIN_MEM, 16 GB
                        today). The models may not fit and answers may be
                        very slow. Without it such a computer installs
                        without AI (and --ai-models stops the run). Not
                        needed when --ollama-url points to another computer
  --no-vision-model     don't pull the tier's vision model, which reads
                        pictures in chat (about 1.9 GB, part of the sizes
                        above). It is still the one configured: chat then
                        says it isn't installed, and an admin can install
                        it later on the dashboard (Settings, Models)
  --skip-models         no Ollama pulls and no Whisper download (tests)
  --allowed-signers F   install F as /etc/domovoi/allowed_signers first, so
                        HEAD and every later update must verify against it
  --health-timeout SEC  how long the first start may take (default: 900)
  --restore-identity F  make the house identity backup F (Settings > System >
                        About & updates > House identity backup) this
                        server's identity before Domovoi first starts, so the
                        rooms set up for it trust this install. Checked
                        first; never replaces a different identity already
                        here
  --keep-ollama         keep an Ollama Domovoi installed here that still runs
                        and is new enough: an update must not move it (the
                        Models page's button does). A missing, broken or too
                        old one gets the pinned release
  --keep-downloads      keep the Ollama tarball in /var/cache/domovoi-provision
  --offline-kit DIR     install from the offline kit at DIR (a USB stick
                        made by an online Domovoi server; docs/OFFLINE_KIT.md)
                        instead of the internet: every step takes its files
                        from DIR, checked against the same pins as online,
                        and none reaches the internet. Ubuntu 26.04 only.
                        scripts/linux/install.sh --kit checks the kit and
                        passes this; --ref defaults to the kit's commit
  --stop-before STEP    run the steps before STEP (one of the step ids at the
                        top of this file, apt to update-unit) and stop there,
                        exit 0, result "stopped". The Windows installer stops
                        before "start" to check the PC's ports, then runs
                        this again without it
  --dry-run             say what each step would do; change nothing
  -h, --help            this text

Progress for programs: lines starting with "@@DOMOVOI " are JSON objects;
see the comment at the top of this file. Exit codes: 0 done, 1 failed,
2 bad usage, 3 restart the WSL distro and run again, 4 another run is busy.
EOF
}

# A dotted-quad IPv4 address (each part 0-255, no leading zeros), and one
# with a /0-/32 prefix.
valid_ipv4() {
  local IFS=. p
  local -a parts
  [[ $1 =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || return 1
  read -r -a parts <<<"$1"
  for p in "${parts[@]}"; do
    [[ $p =~ ^(0|[1-9][0-9]*)$ ]] && [ "$p" -le 255 ] || return 1
  done
}
valid_ipv4_cidr() {
  local ip=${1%/*} len=${1##*/}
  [ "$ip" != "$1" ] && valid_ipv4 "$ip" && [[ $len =~ ^(0|[1-9][0-9]?)$ ]] && [ "$len" -le 32 ]
}

usage_error() {
  printf '%s: %s\n\n' "$PROG" "$1" >&2
  usage >&2
  final_line usage_error 2 "$1"
  exit 2
}

while [ $# -gt 0 ]; do
  opt=$1
  val=""
  has_val=0
  case $opt in
    --*=*) val=${opt#*=}; opt=${opt%%=*}; has_val=1 ;;
  esac
  case $opt in
    --repo-url|--ref|--track-branch|--checkout-dir|--user|--internet|--tier|--timezone|--lan-ip|--ollama-url|--host-stt-url|--host-stt-model|--vm-guard|--vm-guard-dns|--vm-guard-lan|--media|--health-timeout|--allowed-signers|--stop-before|--offline-kit|--restore-identity)
      if [ "$has_val" = 0 ]; then
        [ $# -ge 2 ] || usage_error "$opt needs a value"
        val=$2
        shift 2
      else
        shift
      fi
      [ -n "$val" ] || usage_error "$opt needs a value"
      case $opt in
        --repo-url) REPO_URL=$val ;;
        --ref) REF=$val; REF_GIVEN=1 ;;
        --track-branch) TRACK_BRANCH=$val ;;
        --checkout-dir) CHECKOUT=${val%/} ;;
        --user) SVC_USER=$val ;;
        --internet) INTERNET=$val ;;
        --tier) TIER=$val ;;
        --timezone) TIMEZONE=$val ;;
        --lan-ip) LAN_IP=$val ;;
        --ollama-url)
          case $val in
            http://?*|https://?*) ;;
            *) usage_error "--ollama-url takes http://HOST:PORT, not: $val" ;;
          esac
          OLLAMA_API=${val%/}; OLLAMA_EXTERNAL=1 ;;
        --host-stt-url)
          [[ $val =~ ^http://[A-Za-z0-9.-]+:[0-9]+/?$ ]] || usage_error "--host-stt-url takes http://HOST:PORT, not: $val"
          HOST_STT_URL=${val%/} ;;
        --host-stt-model)
          [[ $val =~ ^[A-Za-z0-9._-]+$ ]] || usage_error "--host-stt-model takes a model name (small.en), not: $val"
          HOST_STT_MODEL=$val ;;
        --vm-guard)
          valid_ipv4_cidr "$val" || usage_error "--vm-guard takes an IPv4 network, A.B.C.D/N, not: $val"
          VM_GUARD_NET=$val ;;
        --vm-guard-dns)
          valid_ipv4 "$val" || usage_error "--vm-guard-dns takes an IPv4 address, not: $val"
          VM_GUARD_DNS+=("$val") ;;
        --vm-guard-lan)
          [[ $val =~ ^[a-z][a-z0-9_.-]{0,14}$ ]] || usage_error "--vm-guard-lan takes an interface name (lima0), not: $val"
          VM_GUARD_LAN_IF=$val ;;
        --media) MEDIA_ARGS+=("$val") ;;
        --health-timeout) HEALTH_TIMEOUT=$val ;;
        --allowed-signers) ALLOWED_SIGNERS=$val ;;
        --stop-before) STOP_BEFORE=$val ;;
        --offline-kit) OFFLINE_KIT=$val ;;
        --restore-identity) RESTORE_IDENTITY=$val ;;
      esac
      ;;
    --wsl|--no-wsl|--skip-models|--no-vision-model|--ai-models|--no-ai-models|--ai-any-memory|--host-stt-shares-gpu|--dry-run|--keep-downloads|--keep-ollama|-h|--help)
      [ "$has_val" = 0 ] || usage_error "$opt takes no value"
      case $opt in
        --wsl) WSL_OPT=yes ;;
        --no-wsl) WSL_OPT=no ;;
        --skip-models) SKIP_MODELS=1 ;;
        --ai-models|--no-ai-models)
          a=yes; [ "$opt" = --ai-models ] || a=no
          [ -z "$AI_FLAG" ] || [ "$AI_FLAG" = "$a" ] || usage_error "--ai-models and --no-ai-models: give one of them, not both"
          AI_FLAG=$a ;;
        --ai-any-memory) AI_ANY_MEMORY=1 ;;
        --no-vision-model) PULL_VISION=0 ;;
        --host-stt-shares-gpu) HOST_STT_SHARES_GPU=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --keep-downloads) KEEP_DOWNLOADS=1 ;;
        --keep-ollama) KEEP_OLLAMA=1 ;;
        -h|--help) usage; final_line help 0 "Usage printed; nothing was done"; exit 0 ;;
      esac
      shift
      ;;
    *) usage_error "unknown option: $1" ;;
  esac
done
if [ -n "$STOP_BEFORE" ]; then
  # A step that has a "before" inside the run: not preflight (nothing runs
  # before it) and not finish (that is the end anyway).
  case " ${STEP_IDS[*]:1:${#STEP_IDS[@]}-2} " in
    *" $STOP_BEFORE "*) ;;
    *) usage_error "--stop-before takes a step id from apt to update-unit, not: $STOP_BEFORE" ;;
  esac
fi
if [ -n "$RESTORE_IDENTITY" ]; then
  # Checked again, fully, right before it is used; here only that it is
  # a plain readable file of a backup's size, so a typo stops the run now.
  [[ $RESTORE_IDENTITY == /* ]] || RESTORE_IDENTITY=$PWD/$RESTORE_IDENTITY
  if [ -L "$RESTORE_IDENTITY" ] || [ ! -f "$RESTORE_IDENTITY" ] || [ ! -r "$RESTORE_IDENTITY" ]; then
    usage_error "--restore-identity: $RESTORE_IDENTITY is not a readable file (give the backup file itself, not a link)"
  fi
  if [ "$(wc -c <"$RESTORE_IDENTITY")" -gt 16384 ]; then
    usage_error "--restore-identity: $RESTORE_IDENTITY is far too large to be a house identity backup"
  fi
fi
if [ -n "$VM_GUARD_NET" ] && [ "$OLLAMA_EXTERNAL" != 1 ]; then
  usage_error "--vm-guard goes with --ollama-url (the one service on the host the VM may still reach)"
fi
if [ "${#VM_GUARD_DNS[@]}" -gt 0 ] && [ -z "$VM_GUARD_NET" ]; then
  usage_error "--vm-guard-dns goes with --vm-guard"
fi
if [ "$HOST_STT_SHARES_GPU" = 1 ] && [ -z "$HOST_STT_URL" ]; then
  usage_error "--host-stt-shares-gpu goes with --host-stt-url"
fi
if [ -n "$VM_GUARD_LAN_IF" ] && [ -z "$VM_GUARD_NET" ]; then
  usage_error "--vm-guard-lan goes with --vm-guard"
fi

# ─── Small helpers ───────────────────────────────────────────────────────

dry() { [ "$DRY_RUN" = 1 ]; }

sha256_of() { sha256sum "$1" | cut -d' ' -f1; }

sha_ok() { [ -f "$1" ] && [ "$(sha256_of "$1")" = "$2" ]; }

# A file's hash for a step's inputs, or "absent". A file of the checkout is
# read as the service user, whose file it is (root never follows a link
# planted there); the verified copy's and root's own as root.
file_sig() {
  local h=""
  case $1 in
    "$CHECKOUT"/*)
      if [ "$EUID" = 0 ] || [ -n "$ROOT" ]; then h=$(as_svc sha256sum -- "$1" 2>/dev/null | cut -d' ' -f1) || h=""
      elif [ -f "$1" ]; then h=$(sha256_of "$1"); fi ;;
    *) if [ -f "$1" ]; then h=$(sha256_of "$1"); fi ;;
  esac
  if [ -n "$h" ]; then echo "$h"; else echo "absent:$1"; fi
}

systemd_running() { [ "$(cat "$PROC/1/comm" 2>/dev/null)" = systemd ]; }

# Which run of the distro this is: the kernel's boot and PID 1's start
# time. wsl --terminate restarts PID 1 even when the VM (and so boot_id)
# stays up for another distro.
instance_id() {
  printf '%s %s\n' "$(cat "$PROC/sys/kernel/random/boot_id" 2>/dev/null)" \
    "$(awk '{print $22}' "$PROC/1/stat" 2>/dev/null)"
}

svc_home() { getent passwd "$SVC_USER" 2>/dev/null | cut -d: -f6; }

# sed_repl TEXT: TEXT as the right-hand side of a sed s#...#...# command.
sed_repl() { printf '%s' "$1" | sed 's/[#&\\]/\\&/g'; }

# Journal and log text this script prints: never the setup code. Since
# 2026-10-11 the core prints its first-boot banner (domovoi/admin_auth.py,
# "Setup code: <eight words joined by hyphens>") only when its stdout is a
# terminal, which under systemd it never is; an older checkout still put
# it in the journal. So any line naming it still goes, and anything shaped
# like a code is hidden wherever it appears.
# Journal lines for people: no line about the setup code, nothing shaped
# like one, and no password in a URL (scheme://user:password@host).
scrub_log() {
  LC_ALL=C sed -E -e '/setup[ _-]?code/Id' -e 's/[A-Za-z]+(-[A-Za-z]+){7,}/[hidden]/g' \
    -e 's#(://[^:/@[:space:]]+:)[^@/[:space:]]+@#\1[hidden]@#g'
}

# Run a command as the service user with a clean environment. runuser
# calls initgroups, so a group added moments ago (docker) is live.
as_svc() {
  runuser -u "$SVC_USER" -- env HOME="$SVC_HOME" PATH="$SVC_PATH" LANG=C.UTF-8 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_INPUT=1 PIP_PROGRESS_BAR=off HF_HUB_DISABLE_TELEMETRY=1 \
    ${KIT_ENV[@]+"${KIT_ENV[@]}"} "$@"
}

# The checkout's python, as the service user, from the checkout (python -m
# puts the cwd on sys.path; root's own cwd may be closed to that user).
svc_py() { (cd "$CHECKOUT" && as_svc "$VENV_PY" "$@"); }

# In kit mode with the kit's apt configuration (kit_apt_args), and no other.
apt_get() {
  local -a extra=()
  # The names are checked here, in this shell, where a die stops the run
  # (kit_apt_args runs in a subshell).
  if kit; then kit_apt_names; mapfile -t extra < <(kit_apt_args); fi
  apt-get -o Dpkg::Use-Pty=0 -o DPkg::Lock::Timeout=600 -q ${extra[@]+"${extra[@]}"} "$@"
}

# write_if_changed DEST MODE < CONTENT: put CONTENT in DEST (root-owned,
# MODE) by rename from a dot-named temp file beside it, which neither sudo
# nor systemd reads. Status 0 when it wrote, 1 when DEST already held it.
# Give it CONTENT by redirection (< file, or < <(command)), never at the end
# of a pipe: there it runs in a subshell, its die can't stop the run, and a
# failed write would pass for "already held it".
write_if_changed() {
  local dest=$1 mode=$2 dir tmp
  dir=$(dirname "$dest")
  mkdir -p "$dir" || die "can't create $dir"
  tmp=$(mktemp "$dir/.$(basename "$dest").XXXXXX") || die "can't write in $dir"
  if ! cat >"$tmp"; then rm -f "$tmp"; die "can't write $tmp"; fi
  if [ -f "$dest" ] && [ ! -L "$dest" ] && cmp -s "$tmp" "$dest"; then
    rm -f "$tmp"
    return 1
  fi
  chmod "$mode" "$tmp" && chown root:root "$tmp" && mv -f "$tmp" "$dest" || { rm -f "$tmp"; die "can't install $dest"; }
  return 0
}

# The last KEY=value in the checkout's domovoi/.env, quotes stripped. Read
# as the service user, whose file it is: root never follows a link there.
dotenv_get() {
  local f=$CHECKOUT/domovoi/.env v
  [ -f "$f" ] || return 0
  v=$(as_svc sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$f" | tail -n 1 | tr -d '\r')
  v=${v%\"}; v=${v#\"}; v=${v%\'}; v=${v#\'}
  printf '%s' "$v"
}

path_bytes() {
  if [ -d "$1" ]; then du -sb "$1" 2>/dev/null | cut -f1
  elif [ -f "$1" ]; then stat -c %s "$1" 2>/dev/null || echo 0
  else echo 0
  fi
}

# start_watch PATH TOTAL MESSAGE: progress lines every few seconds while a
# download fills PATH (a file or a directory).
start_watch() {
  stop_watch
  (
    set +e
    trap - ERR
    last=-1
    while sleep 3; do
      n=$(path_bytes "$1")
      [ -n "$n" ] || n=0
      if [ "$n" != "$last" ]; then
        last=$n
        emit_bytes "$n" "$2" "$3"
      fi
    done
  ) &
  WATCH_PID=$!
}

valid_ipv4() {
  local o
  [[ $1 =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || return 1
  IFS=. read -r -a o <<<"$1"
  for x in "${o[@]}"; do [ "$x" -le 255 ] || return 1; done
}

# ─── Validation ──────────────────────────────────────────────────────────

[[ $REPO_URL =~ ^(https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~+-]+)*/?|(file://)?/[A-Za-z0-9._/@+-]+)$ ]] \
  || usage_error "--repo-url must be an https:// URL or an absolute local path (a git bundle works): $REPO_URL"
[[ $REF =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] && [[ $REF != *..* ]] \
  || usage_error "--ref must be a branch, tag or commit SHA: $REF"
[[ $TRACK_BRANCH =~ ^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$ ]] && [[ $TRACK_BRANCH != *..* ]] \
  || usage_error "--track-branch must be a branch name: $TRACK_BRANCH"
if ! [[ $CHECKOUT =~ ^/[A-Za-z0-9._/@+-]+$ ]] || [[ $CHECKOUT/ == *//* || $CHECKOUT/ == */./* || $CHECKOUT/ == */../* ]]; then
  usage_error "--checkout-dir must be absolute and plain (letters, digits and . _ / @ + -): $CHECKOUT"
fi
[[ $SVC_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] && [ "$SVC_USER" != root ] \
  || usage_error "--user must be a plain user name other than root: $SVC_USER"
# The services' account does nothing else (docs/LINUX_HOST.md, Make it an
# appliance): an existing administrator's login (the Beelink's own user,
# say) is refused rather than handed to them.
if id -u "$SVC_USER" >/dev/null 2>&1; then
  for g in $(id -nG "$SVC_USER" 2>/dev/null || true); do
    case $g in
      sudo|admin|wheel) usage_error "--user $SVC_USER is an administrator's account (in the $g group); Domovoi's services need an account of their own that does nothing else: leave --user out (domovoi) or name a new one" ;;
    esac
  done
fi
case $INTERNET in
  ""|always|sometimes|never) ;;
  *) usage_error "--internet must be always, sometimes or never: $INTERNET" ;;
esac
case $TIER in
  auto|floor|standard) ;;
  *) usage_error "--tier must be auto, floor or standard: $TIER" ;;
esac
if [ -n "$TIMEZONE" ]; then
  [[ $TIMEZONE =~ ^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,3}$ ]] || usage_error "--timezone must be an IANA zone such as America/New_York: $TIMEZONE"
fi
if [ -n "$LAN_IP" ]; then
  valid_ipv4 "$LAN_IP" || usage_error "--lan-ip must be an IPv4 address: $LAN_IP"
fi
[[ $HEALTH_TIMEOUT =~ ^[0-9]{2,5}$ ]] || usage_error "--health-timeout must be a number of seconds (10-99999): $HEALTH_TIMEOUT"
if [ -n "$ALLOWED_SIGNERS" ] && [ ! -f "$ALLOWED_SIGNERS" ]; then
  usage_error "--allowed-signers: no such file: $ALLOWED_SIGNERS"
fi

# WSL: the kernel says so, the rule domovoi/host_kind.py uses (not
# WSLInterop, which goes away with interop off).
detect_wsl() {
  local f k
  for f in "$PROC/sys/kernel/osrelease" "$PROC/version"; do
    if k=$(cat "$f" 2>/dev/null); then
      case ${k,,} in *microsoft*) echo 1 ;; *) echo 0 ;; esac
      return 0
    fi
  done
  echo 0
}
case $WSL_OPT in
  yes) WSL=1 ;;
  no) WSL=0 ;;
  *) WSL=$(detect_wsl) ;;
esac
# A Windows browser tries [::1] first for "localhost", where Domovoi doesn't
# listen and another program could: WSL prints the IPv4 address.
[ "$WSL" != 1 ] || DASHBOARD_URL=http://127.0.0.1:6369
if [ "$WSL" = 1 ] && [ -z "$INTERNET" ] && [ "$DRY_RUN" = 0 ]; then
  usage_error "--internet is required on WSL (the Windows installer always has the household's answer)"
fi
# On WSL the zone is Windows' (owner decision 2026-10-11): WSL rewrites
# /etc/localtime and /etc/timezone from it at every distro start
# ([time] useWindowsTimezone, default on, seen with interop off too), so a
# zone set here would only hold until then. Said once the run has started.
TIMEZONE_IGNORED=""
if [ "$WSL" = 1 ] && [ -n "$TIMEZONE" ]; then
  TIMEZONE_IGNORED=$TIMEZONE
  TIMEZONE=""
fi

# Media folders: NAME=PATH.
MEDIA_NAMES=()
declare -A MEDIA_SRC=()
for m in "${MEDIA_ARGS[@]}"; do
  [[ $m == *=* ]] || usage_error "--media takes NAME=PATH: $m"
  name=${m%%=*}
  path=${m#*=}
  [[ $name =~ ^[a-z][a-z0-9_-]{0,31}$ ]] || usage_error "--media NAME must be lower-case letters, digits, - or _: $name"
  [ -z "${MEDIA_SRC[$name]+x}" ] || usage_error "--media $name given twice"
  [ -n "$path" ] || usage_error "--media $name needs a path"
  [[ $path != *[[:cntrl:]]* ]] || usage_error "--media $name: control characters in the path"
  if [ "$WSL" = 1 ]; then
    # A Windows folder on a local drive, never the drive itself.
    [[ $path =~ ^[A-Za-z]:[\\/] ]] || usage_error "--media $name: on WSL the path is a Windows folder such as C:\\Users\\Public\\Domovoi\\Music: $path"
    rest=${path:3}
    rest=${rest//\\//}
    rest=${rest%/}
    [ -n "$rest" ] || usage_error "--media $name: mount a folder, never a whole drive: $path"
    [[ /$rest/ != *"/../"* && /$rest/ != *"/./"* && $rest != *//* ]] || usage_error "--media $name: no . or .. in the path: $path"
    [[ $rest != *[\"\*\?\<\>\|]* ]] || usage_error "--media $name: not a valid Windows path: $path"
  else
    [[ $path == /?* ]] || usage_error "--media $name: on Linux the path is absolute: $path"
    [[ $path/ != *"/../"* && $path/ != *"/./"* && $path != *//* ]] || usage_error "--media $name: no . or .. in the path: $path"
    [[ $path != *[[:space:]]* ]] || usage_error "--media $name: no spaces in a Linux media path: $path"
    [[ $path != *[\"\'\\]* ]] || usage_error "--media $name: no quotes or backslashes in a Linux media path: $path"
    # The units hide every home but the service user's (ProtectHome=tmpfs,
    # BindPaths= that one): a folder in another one would look empty to
    # the services.
    home=$(svc_home) || home=""
    [ -n "$home" ] || home=/home/$SVC_USER
    case $path/ in
      "$home"/*) ;;
      /home/*|/root/*|/run/user/*)
        usage_error "--media $name: $path is in another user's home, which the services can't see (ProtectHome= in scripts/linux/units/*.service hides /home, /root and /run/user, all but $home): move the folder somewhere like /srv/$name, or under $home" ;;
    esac
  fi
  MEDIA_NAMES+=("$name")
  MEDIA_SRC[$name]=$path
done

# The .env key each media name sets (domovoi/config.py); empty: none does.
media_env_key() {
  case $1 in
    music) echo MUSIC_DIR ;;
    pictures) echo PICTURES_DIR ;;
    documents) echo DOCUMENTS_DIR ;;
    audiobooks) echo AUDIOBOOKS_DIR ;;
    podcasts) echo PODCASTS_DIR ;;
    videos) echo VIDEOS_DIR ;;
    *) echo "" ;;
  esac
}

# Where a media folder appears on the box.
media_path() { if [ "$WSL" = 1 ]; then echo "$MEDIA_BASE/$1"; else echo "${MEDIA_SRC[$1]}"; fi; }

# C:\Users\Public\Music -> C:/Users/Public/Music, with fstab's octal
# escapes for blanks (fstab(5)); forward slashes so a folder named like an
# octal escape (\123) can't be misread.
fstab_source() {
  local p=$1 drive
  drive=${p:0:1}
  p=${drive^^}:/${p:3}
  p=${p//\\//}
  p=${p%/}
  p=${p// /\\040}
  p=${p//$'\t'/\\011}
  printf '%s' "$p"
}

# ─── The offline kit ─────────────────────────────────────────────────────
#
# --offline-kit DIR (docs/OFFLINE_KIT.md; design: an online server makes a
# USB stick, a house that is never online installs from it). Every step
# that downloads online takes its file from DIR instead and checks it
# against the same pin as online, from the checkout at the kit's commit:
#   apt          a temporary apt configuration that knows only the kit's
#                partial mirrors (apt/<arch>/ubuntu, apt/<arch>/docker, the
#                arch dpkg's: amd64, arm64): Ubuntu's own signed
#                InRelease, checked with the keyring this system already has,
#                and Docker's, checked with Docker's key once the docker step
#                has checked that key's fingerprint against the manifest. apt
#                checks every Packages file and .deb against them. Nothing is
#                written to the system's apt sources for it; the lists live in
#                this run's temp folder and go with it
#   checkout     cloned from the kit's git bundle (source/domovoi.bundle);
#                origin is then set to --repo-url (GitHub), so a house that
#                later gets internet updates as usual; HEAD must be the
#                kit's commit
#   docker       Docker's key from apt/<arch>/docker/gpg, the file Docker
#                serves (fingerprint checked as online), docker-ce from
#                apt/<arch>/docker
#   venv         pip install --no-index --find-links (the kit's wheels for
#                this machine), still --require-hashes from the lock
#   ollama       the kit's tarball, checked against the LINUX_HOST.md pin
#                (with --ollama-url, a Mac's VM: none, Ollama runs on the Mac)
#   models       each manifest checked against the pinned digest before
#                anything is copied, each blob against its own name; then
#                Ollama must list the model at the pinned digest. With
#                --ollama-url (a Mac's VM, mac-installer P4) the Mac's setup
#                has already copied the kit's models into its own Ollama,
#                checked the same way; here each must be listed there at
#                its pinned digest, and nothing is copied or pulled
#   whisper      the kit's snapshot, model.bin checked against its pin
#   piper        the voices (PIPER_PINS: .onnx SHA-256 and size, .onnx.json
#                git blob and size), voice ID's model (MODEL_SHA256), and
#                Domovoi's wake word (wake_default.PUBLISHED's pin)
#   phone-app    each APK through domovoi.android_app.accept_upload, as an
#                admin's upload: size, SHA-256 and the release key's signature;
#                and the rooms' files (rooms/, wake/'s openWakeWord models)
#                through domovoi.kit_rooms, each held to its pin
#   images       docker load, then every image the compose file pins must be
#                there by its digest; the music player image is loaded
#                instead of built (the house that made the kit built it)
#   searxng      not on a kit: stays off (it is off under never anyway)
#   gpu-runtime  not on a kit yet: skipped, saying so
# What is copied off the stick is first checked against kit.json (size and
# SHA-256, split files joined), which only catches a bad copy; trust is the
# pin each step then checks, from the commit install.sh --kit checked
# against the release signature.
#
# Nothing may reach the internet in kit mode: the steps' own downloads are
# guarded (no_net stops the run, loudly, if one is ever reached), curl
# refuses any URL that isn't this machine's or the Ollama it was given, and
# every program this starts gets a proxy that answers nothing, git only its
# file transport, and pip no index.

kit() { [ -n "$OFFLINE_KIT" ]; }

# no_net WHAT: WHAT is about to use the internet. Online that is fine; in
# kit mode it is a fault in this script, and the run stops on it.
no_net() {
  kit || return 0
  die "$1 would use the internet, and this install is from an offline kit: nothing may. This is a fault in provision.sh; please report it (https://github.com/coders-farm-official/domovoi/issues). Nothing was downloaded."
}

# curl itself, guarded: in kit mode only this machine (the health checks,
# the local Ollama) and the Ollama --ollama-url names.
curl() {
  local a
  if kit; then
    for a in "$@"; do
      case $a in
        http://127.0.0.1:*|http://127.0.0.1/*|http://localhost:*|http://localhost/*) ;;
        "$OLLAMA_API"/*) ;;
        *://*) no_net "curl $a" ;;
      esac
    done
  fi
  command curl "$@"
}

# The kit's own helper, run with the system's python3 (Ubuntu 26.04 has
# it; isolated: -I). It reads kit.json and copies files off the stick
# checked against it. The release signature is not its job (install.sh
# --kit checks it with the release key before it runs this script).
#   info                kit.json's fields, KEY=VALUE lines
#   has PATH            status 0 when kit.json lists the file PATH
#   list PREFIX         the files under PREFIX, one path a line
#   names KIND          the names of the components of KIND, one a line
#   files KIND NAME     the files of that component, one path a line
#   copy PATH DEST      PATH (its parts joined) into DEST, checked against
#                       kit.json's sizes and SHA-256s as it is copied
KIT_PY=python3
PY_KIT='#provision:kit
import hashlib, json, os, sys

def fail(msg):
    print(msg, file=sys.stderr)
    sys.exit(1)

def safe(path):
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return False
    return all(p not in ("", ".", "..") for p in path.split("/"))

cmd, root = sys.argv[1], sys.argv[2]
try:
    with open(os.path.join(root, "kit.json"), "rb") as f:
        doc = json.loads(f.read().decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
except FileNotFoundError:
    fail("there is no kit.json in %s, so it is not an offline kit (or the stick is not mounted there)" % root)
except (OSError, ValueError) as e:
    fail("kit.json in %s cannot be read (%s): the stick may be damaged; make it again" % (root, e))

comps = [c for c in doc.get("components") or [] if isinstance(c, dict)]
files = {}
for c in comps:
    for e in c.get("files") or []:
        if isinstance(e, dict) and safe(e.get("path")):
            files.setdefault(e["path"], e)

def words(v):
    return " ".join(str(x) for x in v) if isinstance(v, list) else ""

if cmd == "info":
    for k in ("kit_format", "domovoi_version", "tag", "commit", "android_version_code", "created_at"):
        v = doc.get(k)
        print("%s=%s" % (k, "" if v is None else str(v).replace("\n", " ")))
    print("targets=" + words(doc.get("targets")))
    print("includes=" + words(doc.get("includes")))
elif cmd == "has":
    sys.exit(0 if sys.argv[3] in files else 1)
elif cmd == "list":
    for p in sorted(p for p in files if p.startswith(sys.argv[3])):
        print(p)
elif cmd == "names":
    for c in comps:
        if c.get("kind") == sys.argv[3] and isinstance(c.get("name"), str):
            print(c["name"])
elif cmd == "files":
    for c in comps:
        if c.get("kind") == sys.argv[3] and c.get("name") == sys.argv[4]:
            for e in c.get("files") or []:
                if isinstance(e, dict) and safe(e.get("path")):
                    print(e["path"])
elif cmd == "copy":
    path, dest = sys.argv[3], sys.argv[4]
    e = files.get(path)
    if e is None:
        fail("the kit has no %s (kit.json does not list it)" % path)
    parts = e.get("parts") or [e]
    whole = hashlib.sha256()
    size = 0
    tmp = dest + ".part"
    try:
        with open(tmp, "wb") as out:
            for p in parts:
                if not isinstance(p, dict) or not safe(p.get("path")):
                    fail("kit.json lists %s with a part that has no plain path" % path)
                h = hashlib.sha256()
                n = 0
                try:
                    with open(os.path.join(root, p["path"]), "rb") as f:
                        while True:
                            b = f.read(1 << 20)
                            if not b:
                                break
                            h.update(b)
                            whole.update(b)
                            out.write(b)
                            n += len(b)
                except FileNotFoundError:
                    fail("%s is missing from the stick: make it again" % p["path"])
                if n != p.get("size") or h.hexdigest() != p.get("sha256"):
                    fail("%s on the stick is damaged (its size or SHA-256 is not what kit.json says): make the stick again" % p["path"])
                size += n
        if size != e.get("size") or whole.hexdigest() != e.get("sha256"):
            fail("%s: its parts do not join into the file kit.json names: make the stick again" % path)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
else:
    fail("unknown command " + cmd)'
kit_py() { "$KIT_PY" -I -c "$PY_KIT" "$1" "$OFFLINE_KIT" "${@:2}"; }

KIT_FORMAT="" KIT_VERSION="" KIT_TAG="" KIT_COMMIT="" KIT_TARGETS="" KIT_INCLUDES="" KIT_ANDROID=""
# The kit format this script reads (domovoi/offline_kit/format.py KIT_FORMAT).
KIT_FORMAT_READ=1
kit_field() { printf '%s\n' "$1" | sed -n "s/^$2=//p" | head -n 1; }
kit_target() { case $MACHINE_ARCH in x86_64) echo pc-x86_64 ;; aarch64) echo mac-arm64 ;; *) echo "" ;; esac; }
kit_includes() { [[ " $KIT_INCLUDES " == *" $1 "* ]]; }
kit_has() { kit_py has "$1"; }

# Where files are put on their way off the stick: root's, readable by the
# service user (the stick itself is the desktop user's mount, which no one
# else may read). Emptied after each step that uses it, and at the end.
KIT_STAGE=$CACHE_DIR/kit-stage
kit_stage_clear() { if [ -d "$KIT_STAGE" ]; then rm -rf -- "$KIT_STAGE"; fi; }
# kit_stage PATH: PATH off the stick into KIT_STAGE/PATH, checked against
# kit.json; prints where it went.
kit_stage() {
  local dest=$KIT_STAGE/$1 err
  install -d -m 0755 "$KIT_STAGE" "$(dirname "$dest")"
  err=$(kit_py copy "$1" "$dest" 2>&1) || die "offline kit: ${err:-copying $1 off the stick failed}"
  printf '%s' "$dest"
}

# The kit's apt configuration, rewritten at each apt call: the kit's
# Ubuntu mirror always, Docker's once its key is in place. Every other
# source is out of the picture (SourceList, SourceParts), and so are the
# system's lists (a lists folder of this run's own).
KIT_APT=""
ubuntu_keyring() {
  local k
  k=$(sed -n 's/^Signed-By:[[:space:]]*//p' "$ROOT/etc/apt/sources.list.d/ubuntu.sources" 2>/dev/null | head -n 1)
  [ -n "$k" ] || k=/usr/share/keyrings/ubuntu-archive-keyring.gpg
  printf '%s' "$k"
}
# kit_apt_name NAME: NAME is a plain apt suite or component name (it goes
# into the source stanza as is). A folder name with a newline, a space or
# a colon could add a line of its own (Trusted: yes), so anything else, or
# a link, stops the install: the stick was altered.
kit_apt_name() {
  [[ $1 =~ ^[a-z0-9][a-z0-9.+-]{0,63}$ ]] && [ ! -L "${2%/}" ] \
    || die "the offline kit's package folder ${2@Q} is not one a kit holds (a link, or an odd name): the stick was changed; make it again"
}
kit_apt_names() {
  local d c arch
  arch=$(deb_arch)
  for d in "$OFFLINE_KIT/apt/$arch/ubuntu/dists"/*/; do
    [ -e "$d" ] || continue
    kit_apt_name "$(basename "$d")" "$d"
    for c in "$d"*/; do [ -e "$c" ] && kit_apt_name "$(basename "$c")" "$c"; done
  done
  return 0
}
kit_apt_sources() {
  local d suite comps c arch
  arch=$(deb_arch)
  for d in "$OFFLINE_KIT/apt/$arch/ubuntu/dists"/*/; do
    [ -f "$d/InRelease" ] || continue
    suite=$(basename "$d")
    kit_apt_name "$suite" "$d"
    comps=""
    for c in "$d"*/; do [ -d "$c/binary-$arch" ] && kit_apt_name "$(basename "$c")" "$c" && comps+=" $(basename "$c")"; done
    [ -n "$comps" ] || continue
    printf 'Types: deb\nURIs: file:%s/apt/%s/ubuntu\nSuites: %s\nComponents:%s\nArchitectures: %s\nSigned-By: %s\nCheck-Valid-Until: no\nCheck-Date: no\n\n' \
      "$OFFLINE_KIT" "$arch" "$suite" "$comps" "$arch" "$(ubuntu_keyring)"
  done
  if [ -n "${MANIFEST_FILE:-}" ] && [ -s "$APT_KEYRING" ] && [ -f "$OFFLINE_KIT/apt/$arch/docker/dists/$(docker_pin docker_suite)/InRelease" ]; then
    printf 'Types: deb\nURIs: file:%s/apt/%s/docker\nSuites: %s\nComponents: stable\nArchitectures: %s\nSigned-By: %s\nCheck-Valid-Until: no\nCheck-Date: no\n' \
      "$OFFLINE_KIT" "$arch" "$(docker_pin docker_suite)" "$arch" "${APT_KEYRING#"$ROOT"}"
  fi
}
kit_apt_args() {
  if [ -z "$KIT_APT" ]; then
    KIT_APT=$TMP_DIR/kit-apt
    mkdir -p "$KIT_APT/sources.list.d" "$KIT_APT/lists/partial"
    : >"$KIT_APT/sources.list"
  fi
  kit_apt_sources >"$KIT_APT/sources.list.d/offline-kit.sources"
  printf '%s\n' -o "Dir::Etc::SourceList=$KIT_APT/sources.list" -o "Dir::Etc::SourceParts=$KIT_APT/sources.list.d" \
    -o "Dir::State::Lists=$KIT_APT/lists" -o Acquire::Languages=none -o APT::Sandbox::User=root     -o Acquire::AllowInsecureRepositories=false -o Acquire::AllowDowngradeToInsecureRepositories=false     -o APT::Get::AllowUnauthenticated=false \
    -o Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false -o Acquire::IndexTargets::deb::DEP-11-icons::DefaultEnabled=false \
    -o Acquire::IndexTargets::deb::DEP-11-icons-small::DefaultEnabled=false -o Acquire::IndexTargets::deb::DEP-11-icons-hidpi::DefaultEnabled=false \
    -o Acquire::IndexTargets::deb::CNF::DefaultEnabled=false -o Acquire::IndexTargets::deb::Contents-deb::DefaultEnabled=false
}

# Everything this run starts, in kit mode: a proxy on a port where nothing
# answers (so anything that tries the internet fails at once, and says
# so), except for this machine; git only on its file transport; pip with
# no index; Hugging Face offline. as_svc passes the same.
KIT_ENV=()
kit_env() {
  local p=http://127.0.0.1:9 n=127.0.0.1,localhost,::1
  case $OLLAMA_API in http://127.0.0.1:*|http://localhost:*) ;; *) n+=",$(url_host "$OLLAMA_API")" ;; esac
  KIT_ENV=(http_proxy=$p https_proxy=$p ftp_proxy=$p all_proxy=$p HTTP_PROXY=$p HTTPS_PROXY=$p FTP_PROXY=$p ALL_PROXY=$p
    no_proxy=$n NO_PROXY=$n GIT_ALLOW_PROTOCOL=file PIP_NO_INDEX=1 HF_HUB_OFFLINE=1)
  export "${KIT_ENV[@]}"
}

# kit_check: everything about the kit that can be known before anything is
# changed, so a kit that doesn't fit stops the run at once, in plain words:
# Ubuntu 26.04 only; a kit at all, of a format this script reads, for this
# machine; its commit the one --ref names; and the parts this install needs.
# Ollama is one of them whatever the kit's AI box said: a kit made with "AI
# chat and questions" unticked has no models, but still Domovoi's Ollama
# (kit_builder/parts.py puts it in the base group), so AI can be turned on
# later. Whether AI is on is decide_ai's, after this (a kit without models
# leaves it out); kit_ai_check then refuses only an explicit ask for it.
kit_check() {
  local out id ver name target t missing=()
  [[ $OFFLINE_KIT == /* ]] || usage_error "--offline-kit takes the kit's folder as an absolute path (the stick, e.g. /media/alex/DOMOVOIKIT), not: $OFFLINE_KIT"
  OFFLINE_KIT=${OFFLINE_KIT%/}
  [ -d "$OFFLINE_KIT" ] || refuse 1 failed "--offline-kit: $OFFLINE_KIT is not a folder (is the stick plugged in and mounted?)"
  id=$(os_field ID) ver=$(os_field VERSION_ID) name=$(os_field PRETTY_NAME)
  if [ "$id" != ubuntu ] || [ "$ver" != 26.04 ]; then
    refuse 1 failed "An install from an offline kit needs Ubuntu 26.04; this is ${name:-${id:-an unknown system} $ver}. Install Ubuntu 26.04 first (from its own installer), or install Domovoi with internet (docs/LINUX_HOST.md)."
  fi
  command -v "$KIT_PY" >/dev/null 2>&1 || refuse 1 failed "An install from an offline kit needs python3, which Ubuntu 26.04 comes with; it is missing here"
  out=$(kit_py info 2>&1) || refuse 1 failed "offline kit: $out"
  KIT_FORMAT=$(kit_field "$out" kit_format) KIT_VERSION=$(kit_field "$out" domovoi_version) KIT_TAG=$(kit_field "$out" tag)
  KIT_COMMIT=$(kit_field "$out" commit) KIT_TARGETS=$(kit_field "$out" targets) KIT_INCLUDES=$(kit_field "$out" includes)
  KIT_ANDROID=$(kit_field "$out" android_version_code)
  [[ $KIT_FORMAT =~ ^[0-9]+$ ]] || refuse 1 failed "offline kit: kit.json has no kit format: the stick may be damaged; make it again"
  if [ "$KIT_FORMAT" -gt "$KIT_FORMAT_READ" ]; then
    refuse 1 failed "This kit was made by a newer Domovoi (kit format $KIT_FORMAT; this installer reads $KIT_FORMAT_READ). Install with the linux/install.sh on the stick: sudo bash $OFFLINE_KIT/linux/install.sh --kit"
  fi
  [[ $KIT_COMMIT =~ ^[0-9a-f]{40}$ ]] && [ -n "$KIT_VERSION" ] || refuse 1 failed "offline kit: kit.json names no release and commit: the stick may be damaged; make it again"
  target=$(kit_target)
  if [[ " $KIT_TARGETS " != *" $target "* ]]; then
    case $target in
      pc-x86_64) t="a Windows or Linux PC" ;;
      mac-arm64) t="a Mac with an Apple chip" ;;
      *) t="$MACHINE_ARCH" ;;
    esac
    local made="" w
    for w in $KIT_TARGETS; do
      case $w in pc-x86_64) w="a Windows or Linux PC" ;; mac-arm64) w="a Mac with an Apple chip" ;; esac
      made+="${made:+ and }$w"
    done
    refuse 1 failed "This kit is not for this computer: it was made for ${made:-no computer}, and this one needs a kit with \"$t\" ticked. Make the kit again with it ticked."
  fi
  if [ "$REF_GIVEN" = 1 ] && [ "$REF" != "$KIT_COMMIT" ]; then
    refuse 1 failed "--ref $REF is not the kit's commit ($KIT_COMMIT, Domovoi $KIT_VERSION): an offline kit installs its own release only; leave --ref out"
  fi
  REF=$KIT_COMMIT
  if [ -d "$CHECKOUT/.git" ] && { [ "$EUID" = 0 ] || [ -n "$ROOT" ]; }; then
    t=$(g rev-parse -q --verify HEAD 2>/dev/null) || t=""
    if [ -n "$t" ] && [ "$t" != "$KIT_COMMIT" ]; then
      refuse 1 failed "This computer already runs Domovoi (commit ${t:0:12}); the kit is Domovoi $KIT_VERSION (commit ${KIT_COMMIT:0:12}). A kit sets up a new install; to update from a newer kit, use Settings > About & updates on the dashboard."
    fi
  fi
  # The parts every install needs.
  kit_has source/domovoi.bundle || missing+=("Domovoi's source (source/domovoi.bundle)")
  t=$(deb_arch)
  [ -n "$(kit_py list "apt/$t/ubuntu/dists/")" ] || missing+=("Ubuntu's packages (apt/$t/ubuntu)")
  [ -n "$(kit_py list "apt/$t/docker/dists/")" ] && kit_has "apt/$t/docker/gpg" || missing+=("Docker's packages and key (apt/$t/docker, with gpg)")
  [ -n "$(kit_py list "python/cp314-$MACHINE_ARCH/")" ] || missing+=("the Python packages for $MACHINE_ARCH (python/cp314-$MACHINE_ARCH)")
  [ -n "$(kit_py names container-image)" ] || missing+=("the database images (images/)")
  # A Mac's VM (--ollama-url): Ollama runs on the Mac, from the kit's mac/.
  [ "$OLLAMA_EXTERNAL" = 1 ] || [ -n "$(kit_py names ollama-runtime)" ] || missing+=("Ollama (ollama/)")
  if [ "$SKIP_MODELS" = 0 ]; then
    [ -n "$(kit_py names whisper-model)" ] || missing+=("the speech recognition model (speech/whisper-...)")
  fi
  [ -n "$(kit_py names piper-voice)" ] || missing+=("the voices (speech/piper)")
  [ -n "$(kit_py names speaker-model)" ] || missing+=("voice ID's model (speech/speaker)")
  if [ ${#missing[@]} -gt 0 ]; then
    refuse 1 failed "This kit is missing what every install needs: $(printf '%s; ' "${missing[@]}" | sed 's/; $//'). Make the kit again."
  fi
  kit_release_check "$target"
  kit_env
  # What the installer's window says: nothing is downloaded.
  STEP_TITLE[models]="Copying the AI models from the offline kit"
  STEP_TITLE[whisper]="Copying the speech recognition model from the offline kit"
  STEP_TITLE[piper]="Copying the voices from the offline kit"
  STEP_TITLE[phone-app]="Copying the phone app and the rooms' files from the offline kit"
  STEP_TITLE[images]="Loading the container images from the offline kit"
  log "offline kit: Domovoi $KIT_VERSION ($KIT_TAG, commit ${KIT_COMMIT:0:12}) at $OFFLINE_KIT, for ${KIT_TARGETS// /, }; includes: ${KIT_INCLUDES:-nothing optional}; nothing is downloaded"
}

# kit_release_check TARGET: this script's own check of the kit's release
# signature, whoever ran it (install.sh --kit, Windows Setup, the Mac's
# helper all check first, but root runs this; review round 7, R7-OPS-6):
# the target's signed manifest (copied off the stick against kit.json) must
# verify with Domovoi's release key under its own namespace, be that
# manifest's kind, and name the kit's commit, the one this installs.
kit_release_check() {
  local m ns kind d got
  case $1 in
    pc-x86_64) m=release/DomovoiSetup.manifest.json ns=domovoi-windows-setup-manifest kind=domovoi-windows-setup ;;
    mac-arm64) m=release/DomovoiSetup-mac.manifest.json ns=domovoi-mac-setup-manifest kind=domovoi-mac-setup ;;
    *) refuse 1 failed "offline kit: no release manifest is known for this computer ($MACHINE_ARCH)" ;;
  esac
  command -v ssh-keygen >/dev/null 2>&1 \
    || refuse 1 failed "An install from an offline kit checks the kit's release signature with ssh-keygen (openssh-client), which is missing here"
  d=$(mktemp -d) || refuse 1 failed "offline kit: no temporary folder for the release check"
  if ! kit_py copy "$m" "$d/m.json" >/dev/null 2>&1 || ! kit_py copy "$m.sig" "$d/m.json.sig" >/dev/null 2>&1; then
    rm -rf -- "$d"
    refuse 1 failed "offline kit: its $m or $m.sig is missing or damaged, so nothing ties it to a Domovoi release; make the stick again"
  fi
  printf 'domovoi-release namespaces="%s" %s\n' "$ns" "$RELEASE_KEY" >"$d/allowed_signers"
  got=""
  if ssh-keygen -Y verify -f "$d/allowed_signers" -I domovoi-release -n "$ns" -s "$d/m.json.sig" <"$d/m.json" >/dev/null 2>&1; then
    got=$("$KIT_PY" -I -c '#provision:kit-manifest
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print("%s %s" % (d.get("kind"), d.get("commit")))' "$d/m.json" 2>/dev/null) || got=""
  fi
  rm -rf -- "$d"
  [ "$got" = "$kind $KIT_COMMIT" ] \
    || refuse 1 failed "The offline kit is not a Domovoi release signed with Domovoi's release key for commit ${KIT_COMMIT:0:12} (its $m doesn't check out), so nothing on it was used. Use a kit from a house you trust, made again."
  log "offline kit: $m is signed with Domovoi's release key and names commit ${KIT_COMMIT:0:12}"
}

# kit_ai_check: after decide_ai. A kit without AI models with AI asked for
# all the same (--ai-models, or AI_FEATURES=true in an existing
# domovoi/.env): nothing can be copied, and nothing may be pulled.
kit_ai_check() {
  if [ "$AI" = yes ] && [ "$SKIP_MODELS" = 0 ] && ! kit_includes ai; then
    refuse 1 failed "The kit has no AI models (it was made with \"AI chat and questions\" unticked), and $AI_WHY asks for them. Install with --no-ai-models, or without --ai-models (AI chat and questions can be turned on later, with internet), or make a kit with AI chat ticked."
  fi
}

VENV_PY=$CHECKOUT/.venv/bin/python
SVC_HOME=""
MEM_MIB=0
declare -A M=()

# ─── The pin manifest ────────────────────────────────────────────────────

MANIFEST_KEYS=(manifest_version docker_key_url docker_key_fpr docker_repo_url docker_suite
  docker_ce docker_ce_cli containerd_io docker_buildx_plugin docker_compose_plugin
  docker_debian_key_url docker_debian_repo_url
  docker_trixie_ce docker_trixie_ce_cli docker_trixie_containerd_io docker_trixie_buildx_plugin docker_trixie_compose_plugin
  docker_noble_ce docker_noble_ce_cli docker_noble_containerd_io docker_noble_buildx_plugin docker_noble_compose_plugin
  uv_version uv_sha256 python_version python_build python_sha256
  nvidia_key_url nvidia_key_fpr nvidia_repo_url
  nvidia_container_toolkit nvidia_container_toolkit_base libnvidia_container_tools libnvidia_container1
  whisper_model whisper_repo whisper_revision whisper_model_bin_sha256 whisper_model_bin_bytes
  tier_standard_min_mem_mib
  tier_floor_tool_model tier_floor_tool_digest tier_floor_qa_model tier_floor_qa_digest
  tier_floor_vision_model tier_floor_vision_digest
  tier_standard_tool_model tier_standard_tool_digest tier_standard_qa_model tier_standard_qa_digest
  tier_standard_vision_model tier_standard_vision_digest)
MANIFEST_FILE=""

load_manifest() {
  local file=$1 line key val n=0 k
  [ -f "$file" ] || die "no pin manifest at $file"
  M=()
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    line=${line%$'\r'}
    case $line in ''|'#'*) continue ;; esac
    [[ $line =~ ^([a-z][a-z0-9_]*)=([^[:space:]]+)$ ]] || die "$file line $n is not key=value: $line"
    key=${BASH_REMATCH[1]}
    val=${BASH_REMATCH[2]}
    # A key this script doesn't know comes from a NEWER manifest: a Windows
    # Setup or an older provision.sh repairing a checkout the dashboard has
    # already moved past it (2026-11-15: a 1.2.1 Setup refused main's Debian
    # pins). Skip it with a warning; every key this script needs is still
    # required below, so nothing it relies on can be missing.
    case " ${MANIFEST_KEYS[*]} " in *" $key "*) ;; *) warn "$file line $n: unknown key $key (a newer manifest than this script; ignored)"; continue ;; esac
    [ -z "${M[$key]+x}" ] || die "$file line $n: $key is set twice"
    M[$key]=$val
  done <"$file"
  for k in "${MANIFEST_KEYS[@]}"; do
    [ -n "${M[$k]+x}" ] || die "$file: $k is missing"
  done
  [ "${M[manifest_version]}" = 1 ] || die "$file: manifest_version ${M[manifest_version]} is not one this script reads (1)"
  for k in docker_key_fpr nvidia_key_fpr; do
    [[ ${M[$k]} =~ ^[0-9A-F]{40}$ ]] || die "$file: $k is not a 40-hex-digit fingerprint"
  done
  for k in docker_key_url docker_repo_url docker_debian_key_url docker_debian_repo_url nvidia_key_url nvidia_repo_url; do
    [[ ${M[$k]} =~ ^https://[A-Za-z0-9./_-]+$ ]] || die "$file: $k is not an https URL"
  done
  for k in docker_ce docker_ce_cli containerd_io docker_buildx_plugin docker_compose_plugin \
      docker_trixie_ce docker_trixie_ce_cli docker_trixie_containerd_io docker_trixie_buildx_plugin docker_trixie_compose_plugin \
      docker_noble_ce docker_noble_ce_cli docker_noble_containerd_io docker_noble_buildx_plugin docker_noble_compose_plugin \
      nvidia_container_toolkit nvidia_container_toolkit_base libnvidia_container_tools libnvidia_container1; do
    [[ ${M[$k]} =~ ^([0-9]+:)?[0-9][A-Za-z0-9.+~-]*$ ]] || die "$file: $k is not a Debian version"
  done
  # The CPython for a box whose python3 is not the lock's
  # (scripts/linux/python-runtime.sh reads the same keys and checks them too).
  [[ ${M[uv_version]} =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "$file: uv_version is not a version (x.y.z)"
  [[ ${M[python_version]} =~ ^3\.[0-9]+\.[0-9]+$ ]] || die "$file: python_version is not a CPython 3 version (3.y.z)"
  [[ ${M[python_build]} =~ ^[0-9]{8}$ ]] || die "$file: python_build is not a python-build-standalone release (YYYYMMDD)"
  for k in uv_sha256 python_sha256; do
    [[ ${M[$k]} =~ ^[0-9a-f]{64}$ ]] || die "$file: $k is not a SHA-256"
  done
  [[ ${M[whisper_revision]} =~ ^[0-9a-f]{40}$ ]] || die "$file: whisper_revision is not a commit SHA"
  [[ ${M[whisper_repo]} =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] || die "$file: whisper_repo is not owner/name"
  [[ ${M[whisper_model]} =~ ^[A-Za-z0-9._-]+$ ]] || die "$file: whisper_model is not a model name"
  for k in whisper_model_bin_sha256 tier_floor_tool_digest tier_floor_qa_digest tier_floor_vision_digest \
      tier_standard_tool_digest tier_standard_qa_digest tier_standard_vision_digest; do
    [[ ${M[$k]} =~ ^[0-9a-f]{64}$ ]] || die "$file: $k is not a SHA-256"
  done
  for k in whisper_model_bin_bytes tier_standard_min_mem_mib; do
    [[ ${M[$k]} =~ ^[0-9]+$ ]] || die "$file: $k is not a number"
  done
  for k in tier_floor_tool_model tier_floor_qa_model tier_floor_vision_model \
      tier_standard_tool_model tier_standard_qa_model tier_standard_vision_model; do
    [[ ${M[$k]} =~ ^[a-z0-9][a-z0-9._-]*:[A-Za-z0-9._-]+$ ]] || die "$file: $k is not an exact model:tag"
  done
  MANIFEST_FILE=$file
}

# The Ollama release docs/LINUX_HOST.md pins ("Install"), read from the
# verified copy of $CHECKOUT/docs/LINUX_HOST.md: exactly one
# OLLAMA_VERSION= and one OLLAMA_SHA256= line (on aarch64 also one
# OLLAMA_SHA256_ARM64= line, which then is OLLAMA_SHA256).
OLLAMA_VERSION=""
OLLAMA_SHA256=""
OLLAMA_ASSET=ollama-linux-amd64.tar.zst
load_ollama_pin() {
  local doc v s
  doc=$(src_file docs/LINUX_HOST.md)
  [ -f "$doc" ] || die "no $doc to read the Ollama pin from"
  v=$(tr -d '\r' <"$doc" | sed -n 's/^OLLAMA_VERSION=\([0-9][0-9.]*\)$/\1/p')
  s=$(tr -d '\r' <"$doc" | sed -n 's/^OLLAMA_SHA256=\([0-9a-f]\{64\}\)$/\1/p')
  [ "$(printf '%s\n' "$v" | grep -c .)" = 1 ] || die "$doc should have exactly one OLLAMA_VERSION=<version> line"
  [ "$(printf '%s\n' "$s" | grep -c .)" = 1 ] || die "$doc should have exactly one OLLAMA_SHA256=<sha256> line"
  OLLAMA_VERSION=$v
  OLLAMA_SHA256=$s
  OLLAMA_ASSET=ollama-linux-amd64.tar.zst
  if [ "$MACHINE_ARCH" = aarch64 ]; then
    # The same release's aarch64 tarball, pinned on its own line beside the
    # x86_64 one (a checkout from before the line has no aarch64 pin).
    s=$(tr -d '\r' <"$doc" | sed -n 's/^OLLAMA_SHA256_ARM64=\([0-9a-f]\{64\}\)$/\1/p')
    [ -n "$s" ] || die "$doc pins no aarch64 Ollama (no OLLAMA_SHA256_ARM64= line in this checkout): run with --ollama-url, an Ollama this machine reaches"
    [ "$(printf '%s\n' "$s" | grep -c .)" = 1 ] || die "$doc should have exactly one OLLAMA_SHA256_ARM64=<sha256> line"
    OLLAMA_SHA256=$s
    OLLAMA_ASSET=ollama-linux-arm64.tar.zst
  fi
}

resolve_tier() {
  MEM_MIB=$(awk '/^MemTotal:/ {printf "%d", $2 / 1024}' "$PROC/meminfo" 2>/dev/null || echo 0)
  [ -n "$MEM_MIB" ] || MEM_MIB=0
  case $TIER in
    auto)
      if [ "$MEM_MIB" -ge "${M[tier_standard_min_mem_mib]}" ]; then TIER_EFF=standard; else TIER_EFF=floor; fi ;;
    *) TIER_EFF=$TIER ;;
  esac
  # An offline kit: the biggest tier the memory allows among the models on
  # the stick (a kit from a floor-tier house has only the floor's).
  if kit && [ "$TIER" = auto ] && [ "$TIER_EFF" = standard ]; then
    if ! kit_has "$(kit_model_manifest "$(tier_tool)")" || ! kit_has "$(kit_model_manifest "$(tier_qa)")"; then
      TIER_EFF=floor
      log "the offline kit has the floor tier's models, not the standard tier's: this box uses the floor tier"
    fi
  fi
}
# Whether this install takes the floor tier's smaller routing model on the
# standard tier: its NVIDIA card can't hold the standard one beside the Q&A
# model, so the two would reload on every turn. The card is asked only for a
# new install; do_env writes the answer down once (ROUTER_SMALL_MARK) when it
# creates .env, and later runs keep it, whatever nvidia-smi or an offline kit
# say then, while the house still has that model. A house without the mark is
# never touched, and --tier standard is left as asked.
router_small() {
  [ "$TIER" != standard ] && [ "$TIER_EFF" = standard ] || return 1
  if [ -f "$ENV_CREATING" ]; then [ -f "$ROUTER_SMALL_MARK" ]; return; fi
  if [ ! -f "$CHECKOUT/domovoi/.env" ]; then card_wants_small; return; fi
  [ -f "$ROUTER_SMALL_MARK" ] \
    && [ "$(dotenv_get OLLAMA_TOOL_MODEL)" = "${M[tier_floor_tool_model]}" ]
}
card_wants_small() {
  local card
  [ "$TIER" = auto ] && [ "$TIER_EFF" = standard ] && ! kit || return 1
  card=$(ollama_smi_usable_mib)
  [ -n "$card" ] && [ "$card" -ge "$OLLAMA_GPU_USED_MIN_MIB" ] \
    && [ "$card" -lt $(( OLLAMA_GPU_VOICE_WEIGHTS_MIB + $(ollama_slot_mib) )) ]
}
tool_tier() { if router_small; then echo floor; else echo "$TIER_EFF"; fi; }
tier_tool() { printf '%s' "${M[tier_$(tool_tier)_tool_model]}"; }
tier_tool_digest() { printf '%s' "${M[tier_$(tool_tier)_tool_digest]}"; }
tier_qa() { printf '%s' "${M[tier_${TIER_EFF}_qa_model]}"; }
tier_qa_digest() { printf '%s' "${M[tier_${TIER_EFF}_qa_digest]}"; }
tier_vision() { printf '%s' "${M[tier_${TIER_EFF}_vision_model]}"; }
tier_vision_digest() { printf '%s' "${M[tier_${TIER_EFF}_vision_digest]}"; }

# Read the manifest from the verified copy of the checkout (or, in a dry
# run before the clone, the copy beside this script) and settle the tier.
manifest_ready() {
  if [ -n "$MANIFEST_FILE" ]; then return 0; fi
  if [ -f "$(src_file scripts/linux/provision-manifest.conf)" ]; then
    load_manifest "$(src_file scripts/linux/provision-manifest.conf)"
  elif dry && [ -f "$SCRIPT_DIR/provision-manifest.conf" ]; then
    load_manifest "$SCRIPT_DIR/provision-manifest.conf"
  else
    return 1
  fi
  resolve_tier
}

# ─── The step runner ─────────────────────────────────────────────────────

RERUN_REASON=""

# Steps that read the checkout, and those that read the pin manifest: a
# dry run before the clone plans them without their inputs.
after_clone() { case " docker gpu-runtime venv env ollama models whisper piper phone-app images searxng os-jobs units start update-unit " in *" $1 "*) return 0 ;; esac; return 1; }
needs_manifest() { case " docker gpu-runtime env models whisper " in *" $1 "*) return 0 ;; esac; return 1; }

plan_details() {
  local id=$1 fn=${1//-/_}
  declare -F "plan_$fn" >/dev/null || return 0
  if [ -z "$MANIFEST_FILE" ] && needs_manifest "$id"; then
    echo "    (details need the pin manifest from the checkout)"
    return 0
  fi
  "plan_$fn" | sed 's/^/    /'
}

# run_step ID: skip it when it doesn't apply, or when its marker matches
# its inputs and its check passes; otherwise do it and write the marker.
# A step defines do_X, and optionally skip_X (prints why it doesn't apply,
# status 0), inputs_X (prints its inputs; no inputs = always runs),
# check_X (status 0 when its result is in place) and plan_X (dry run).
run_step() {
  local id=$1 fn=${1//-/_} why hash="" prev=""
  STEP_ID=$id
  STEP_INDEX=$((STEP_INDEX + 1))
  STEP_W=${STEP_WEIGHT[$id]}
  if declare -F "skip_$fn" >/dev/null && why=$("skip_$fn"); then
    if dry; then emit plan "skip: $why" '"would":"skip"'; log "[$id] would skip: $why"
    else emit skip "$why"; log "[$id] skipped: $why"; fi
    CUM_PCT=$((CUM_PCT + STEP_W))
    return 0
  fi
  if dry && [ ! -d "$CHECKOUT/.git" ] && after_clone "$id"; then
    emit plan "run: ${STEP_TITLE[$id]}" '"would":"run"'
    log "[$id] would run: ${STEP_TITLE[$id]}"
    plan_details "$id"
    CUM_PCT=$((CUM_PCT + STEP_W))
    return 0
  fi
  if declare -F "inputs_$fn" >/dev/null; then
    hash=$( { printf '%s\n' "$id"; "inputs_$fn"; } | sha256sum | cut -d' ' -f1) || hash=""
    if [ -f "$STEP_DIR/$id" ]; then prev=$(cat "$STEP_DIR/$id"); fi
    if [ -n "$hash" ] && [ "$prev" = "$hash" ]; then
      if ! declare -F "check_$fn" >/dev/null || "check_$fn"; then
        if dry; then emit plan "skip: already done" '"would":"skip"'; log "[$id] would skip: already done, inputs unchanged"
        else emit skip "Already done"; log "[$id] already done, inputs unchanged"; fi
        CUM_PCT=$((CUM_PCT + STEP_W))
        return 0
      fi
      RERUN_REASON=check
      log "[$id] marker matches, but its result is no longer in place: running it again"
    elif [ -n "$prev" ]; then
      RERUN_REASON=changed
      log "[$id] inputs changed since it last ran: running it again"
    else
      RERUN_REASON=new
    fi
  else
    RERUN_REASON=always
  fi
  # The preflight only reads, so a dry run does it for real.
  if dry && [ "$id" != preflight ]; then
    emit plan "run: ${STEP_TITLE[$id]}" '"would":"run"'
    log "[$id] would run: ${STEP_TITLE[$id]}"
    plan_details "$id"
    CUM_PCT=$((CUM_PCT + STEP_W))
    return 0
  fi
  emit start "${STEP_TITLE[$id]}"
  log "[$id] ${STEP_TITLE[$id]}"
  "do_$fn"
  if [ -n "$hash" ] && ! dry; then
    printf '%s\n' "$hash" >"$STEP_DIR/$id.tmp" && mv -f "$STEP_DIR/$id.tmp" "$STEP_DIR/$id"
  fi
  emit done "${STEP_DONE_MSG:-Done}"
  STEP_DONE_MSG=""
  CUM_PCT=$((CUM_PCT + STEP_W))
}

# ─── preflight ───────────────────────────────────────────────────────────

os_field() { (. "$OS_RELEASE" 2>/dev/null && eval "printf '%s' \"\${$1:-}\""); }

# The systems this installs on (docs/LINUX_HOST.md, Which distro; owner
# decision 2026-11-15), as /etc/os-release names them:
#   Ubuntu 26.04 (resolute)       ID=ubuntu: the one it is made for; other
#                                 Ubuntu versions go on with a warning, on
#                                 their own suite's Docker pins when the
#                                 manifest has them (24.04, noble), else
#                                 on 26.04's, as before
#   Debian 13 (trixie)            ID=debian VERSION_ID=13
#   Ubuntu-based derivatives      ID_LIKE has ubuntu (Linux Mint 22, Pop!_OS
#                                 24.04 and later): as the Ubuntu release
#                                 UBUNTU_CODENAME names, which the manifest
#                                 must pin Docker for (noble, resolute)
# Anything else stops here, saying so: Fedora and Arch are not supported
# yet (their packages, Docker's repositories and the units' paths differ).
# OS_FAMILY (ubuntu | debian) picks Docker's repository and OS_SUITE its
# suite (docker_pin); the Python the venv runs on is decided by the lock
# and this box's python3, in the venv step.
OS_FAMILY=""
OS_SUITE=""
PINNED_SUITES="resolute noble trixie"
ISSUES_URL=https://github.com/coders-farm-official/domovoi/issues
detect_platform() {
  local id ver like codename ucodename name
  id=$(os_field ID)
  ver=$(os_field VERSION_ID)
  like=" $(os_field ID_LIKE) "
  codename=$(os_field VERSION_CODENAME)
  ucodename=$(os_field UBUNTU_CODENAME)
  name=$(os_field PRETTY_NAME)
  name=${name:-${id:-an unknown system}}
  case $id in
    ubuntu)
      OS_FAMILY=ubuntu
      OS_SUITE=${codename:-$ucodename}
      if [ "$ver" != 26.04 ]; then
        if [ -n "$OS_SUITE" ] && [[ " $PINNED_SUITES " == *" $OS_SUITE "* ]]; then
          warn "this is Ubuntu $ver; Domovoi is made for 26.04. It goes on with Docker's $OS_SUITE packages and, unless this Ubuntu's python3 is 3.14, a CPython 3.14 of its own for the venv"
        else
          warn "this is Ubuntu $ver; the script, the lock (Python 3.14) and the docker-ce pins are for 26.04"
          OS_SUITE=resolute
        fi
      fi ;;
    debian)
      [ "$ver" = 13 ] || die "this is $name: of Debian, Domovoi installs on Debian 13 (trixie) only. Supported: Ubuntu 26.04, Debian 13, and Linux Mint 22 or Pop!_OS 24.04 (docs/LINUX_HOST.md, Which distro)"
      OS_FAMILY=debian
      OS_SUITE=trixie ;;
    *)
      if [[ $like == *" ubuntu "* ]]; then
        [ -n "$ucodename" ] || die "$name says it is based on Ubuntu but names no UBUNTU_CODENAME in /etc/os-release, so there is no telling which Ubuntu packages fit it"
        [[ " $PINNED_SUITES " == *" $ucodename "* ]] \
          || die "$name is based on Ubuntu $ucodename, which Domovoi has no Docker packages pinned for (it installs on derivatives of Ubuntu 24.04, noble, and 26.04, resolute: Linux Mint 22, Pop!_OS 24.04)"
        OS_FAMILY=ubuntu
        OS_SUITE=$ucodename
        case $id in
          linuxmint|pop) log "$name: an Ubuntu derivative, installed as Ubuntu $ucodename" ;;
          *) warn "$name: an Ubuntu derivative Domovoi has not been tried on; installed as Ubuntu $ucodename" ;;
        esac
      else
        die "this is $name, which Domovoi does not install on yet. Supported: Ubuntu 26.04, Debian 13, and Ubuntu-based Linux Mint 22 or Pop!_OS 24.04 (docs/LINUX_HOST.md, Which distro). Fedora, Arch and others are not supported yet; to ask for one, open an issue: $ISSUES_URL"
      fi ;;
  esac
}

do_preflight() {
  case $MACHINE_ARCH in
    x86_64) ;;
    aarch64)
      # The lock carries aarch64 wheels and hashes (every pin, checked for
      # the mac-installer plan); docs/LINUX_HOST.md pins Ollama's aarch64
      # tarball beside the x86_64 one (OLLAMA_SHA256_ARM64), read by the
      # ollama step. The NVIDIA Container Toolkit pins are amd64's: the
      # gpu-runtime step skips itself here. The CPython the venv step
      # installs where python3 isn't the lock's is x86_64's: there the venv
      # step stops (do_venv).
      if [ "$OLLAMA_EXTERNAL" = 1 ]; then log "aarch64 (ARM): the hashed lock and docker-ce for arm64; Ollama runs at $OLLAMA_API"
      else log "aarch64 (ARM): the hashed lock, docker-ce for arm64 and Ollama's aarch64 build"; fi ;;
    *) die "x86_64 or aarch64 only (this is $MACHINE_ARCH): the lock, Docker's packages and the Ollama pin cover those two" ;;
  esac
  detect_platform
  log "$(os_field PRETTY_NAME), $(uname -r); WSL: $([ "$WSL" = 1 ] && echo yes || echo no)"
  if ! systemd_running; then
    if [ "$WSL" = 1 ]; then
      log "systemd is not PID 1 yet: this run only writes /etc/wsl.conf and the service user"
    else
      die "systemd is not PID 1; Domovoi runs as systemd units (docs/LINUX_HOST.md, Make it an appliance)"
    fi
  fi
  # Ubuntu's cloud-init runs on the first boot of a fresh image and takes
  # apt's lock while it does; wait for it rather than fail on that lock.
  if systemd_running && command -v cloud-init >/dev/null 2>&1; then
    if ! dry; then
      log "waiting for cloud-init to finish its first boot (up to 10 min)"
      timeout 600 cloud-init status --wait >/dev/null 2>&1 || true
      log "cloud-init: $(cloud-init status 2>/dev/null | tr '\n' ' ')"
    fi
  fi
  MEM_MIB=$(awk '/^MemTotal:/ {printf "%d", $2 / 1024}' "$PROC/meminfo" 2>/dev/null || echo 0)
  log "memory: ${MEM_MIB} MiB (MemTotal; on WSL that is the VM's cap)"
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then
    # The models load in the Ollama at --ollama-url (the Mac host's), not in
    # this machine's memory, so this machine's MemTotal says nothing about them.
    log "the models run in the Ollama at $OLLAMA_API, outside this machine's memory"
  elif [ "$AI" = yes ] && [ "${MEM_MIB:-0}" -lt 9000 ]; then
    warn "less than about 9 GB of memory: the AI models may not fit (AI needs a computer with at least ${AI_MIN_MEM%:*} GB)"
  fi
  STEP_DONE_MSG="This machine can take Domovoi"
}

# ─── apt ─────────────────────────────────────────────────────────────────

# docs/LINUX_HOST.md "Install", line for line, then what this script needs:
# curl, gnupg and ca-certificates (Docker's repository), zstd (the Ollama
# tarball; also in the doc's Ollama steps), tzdata (zone files for
# --timezone; WSL also needs them to follow Windows' zone), sudo (the
# dashboard's restart and update grants). Not espeak-ng (GPL): Domovoi's
# voices no longer need it, and the OS last-resort voice is the owner's
# choice (docs/LINUX_HOST.md). xorriso (GPL-3.0-or-later, libisoburn) is
# the program the core runs to make old computers' room sticks
# (domovoi/usb_stick/repack.py), the same footing as ffmpeg and mpg123: an
# OS package run as a separate program, never bundled. Ubuntu 26.04's
# build (1:1.5.6-1.1ubuntu4 when this was written) is the one tested; an
# install from before it gets the same package from apply-update.sh
# (ADDED_PACKAGES, reconcile_added_packages).
# tesseract-ocr and its English data tesseract-ocr-eng read scanned pages
# (domovoi/scan_reader, 1.4.0) and the text in photos (1.5.0,
# domovoi/media_understanding/photos.py): run as a separate program, never
# bundled. The Windows host (the WSL2 distro) and the Mac host (the Lima
# VM) run this same script, so every server has it.
# Licences as Ubuntu 26.04's packages state them (/usr/share/doc/*/copyright,
# read 2026-11-16 on tesseract-ocr 5.5.0-1build1 and tesseract-ocr-eng
# 1:4.1.0-2build1): tesseract-ocr and libtesseract5 Apache-2.0 (a few files
# MIT), tesseract-ocr-eng and tesseract-ocr-osd (pulled in with it)
# Apache-2.0; liblept5 under the BSD-style Leptonica licence. Other languages are not
# installed: Domovoi has no household language setting yet. Boxes installed
# before 1.4.0 get both from apply-update.sh's ADDED_PACKAGES.
# dosfstools and mtools (GPL, OS packages run as separate programs, like
# xorriso) are what the server makes an offline kit's FAT32 image with
# (domovoi/kit_builder/fatimage.py, 1.5.0).
# openssh-client brings ssh-keygen, which root's update verifier checks the
# signed release manifest with (update-verifier.sh, vx_release_gate). A
# minimal system may lack it; without it every update on stable is refused.
# The same names on every system this installs on: each of them is a
# package of that name in Debian 13 (trixie) and Ubuntu 24.04 (noble) too
# (checked against both archives on 2026-11-15; Debian's pkg-config is the
# transitional package to pkgconf, as Ubuntu's is), so there is nothing to
# map. Where the venv runs on the pinned CPython, python3, python3-venv and
# python3-dev are the system's own Python all the same: root's helpers run
# it (/usr/bin/python3: the cache trim, the checkout-owner check), and the
# list stays one list.
APT_PACKAGES=(python3 python3-venv python3-dev build-essential pkg-config libasound2-dev
  git ffmpeg mpg123 libchromaprint-tools xorriso tesseract-ocr tesseract-ocr-eng dosfstools mtools
  zstd ca-certificates curl gnupg tzdata sudo openssh-client)

pkgs_installed() {
  local out
  out=$(dpkg-query -W -f='${Package} ${Status}\n' "$@" 2>/dev/null) || return 1
  [ "$(printf '%s\n' "$out" | grep -c ' install ok installed$')" -eq "$#" ]
}

inputs_apt() { printf '%s\n' "${APT_PACKAGES[@]}"; }
check_apt() { pkgs_installed "${APT_PACKAGES[@]}"; }
plan_apt() { echo "apt-get install ${APT_PACKAGES[*]}"; }
do_apt() {
  if kit; then
    apt_get update || die "apt can't read the offline kit's Ubuntu packages (the lines above say why): the stick may be damaged; make it again"
    apt_get install -y "${APT_PACKAGES[@]}" \
      || die "installing the system packages from the offline kit failed (the lines above say why): the kit lacks a package this computer needs; make the kit again, from a server with a newer Domovoi if this keeps happening"
  else
    apt_get update
    apt_get install -y "${APT_PACKAGES[@]}"
  fi
  pkgs_installed "${APT_PACKAGES[@]}" || die "apt-get reported success but not every package is installed: ${APT_PACKAGES[*]}"
  STEP_DONE_MSG="System packages installed"
}

# ─── user ────────────────────────────────────────────────────────────────

inputs_user() { printf '%s\n' "$SVC_USER"; }
check_user() {
  local h
  h=$(svc_home)
  id -u "$SVC_USER" >/dev/null 2>&1 && [[ $h == /?* ]] && [ -d "$ROOT$h" ]
}
plan_user() {
  if id -u "$SVC_USER" >/dev/null 2>&1; then echo "service user $SVC_USER exists: used as it is (its password is not touched)"
  else echo "service user $SVC_USER, home /home/$SVC_USER, created with password login locked"; fi
}
do_user() {
  if ! id -u "$SVC_USER" >/dev/null 2>&1; then
    useradd --create-home --home-dir "/home/$SVC_USER" --shell /bin/bash --user-group "$SVC_USER"
    # No password login for the account this script made: the dashboard is
    # the UI, and sudo grants it exactly two NOPASSWD commands. An account
    # that was there before (an administrator's is refused up front) keeps
    # its password: locking it could lock someone out of their own box.
    passwd -l "$SVC_USER" >/dev/null 2>&1 || true
    log "created the service user $SVC_USER (password login locked)"
  else
    log "the service user $SVC_USER exists; its password and groups are left as they are"
  fi
  SVC_HOME=$(svc_home)
  [[ $SVC_HOME == /?* ]] && [ -d "$ROOT$SVC_HOME" ] || die "the home of $SVC_USER ($SVC_HOME) does not exist"
  # The home goes into the units (HOME=, BindPaths=), where a blank or a %
  # would mean something else.
  [[ $SVC_HOME =~ ^/[A-Za-z0-9._/@+-]+$ ]] || die "the home of $SVC_USER ($SVC_HOME) is not a plain path (letters, digits and . _ / @ + -) that a unit file can carry"
  if [ "$SVC_HOME" != "/home/$SVC_USER" ]; then
    warn "$SVC_USER's home is $SVC_HOME; the units are written with that home"
  fi
  STEP_DONE_MSG="Service user $SVC_USER ready"
}

# ─── wsl-config ──────────────────────────────────────────────────────────

# https://learn.microsoft.com/windows/wsl/build-custom-distro ("Systemd
# recommendations", updated 2026-06-02): units known to cause issues in WSL.
WSL_MASKS=(systemd-resolved.service systemd-networkd.service NetworkManager.service
  systemd-tmpfiles-setup.service systemd-tmpfiles-clean.service systemd-tmpfiles-clean.timer
  systemd-tmpfiles-setup-dev-early.service systemd-tmpfiles-setup-dev.service tmp.mount)

# windows-installer PLAN.md 4.7 step 3. Keys and defaults:
# https://learn.microsoft.com/windows/wsl/wsl-config ("wsl.conf"). They take
# effect at the distro's next start (wsl --terminate <distro>).
wsl_conf_text() {
  cat <<EOF
# Written by scripts/linux/provision.sh (Domovoi): the Windows installer's
# distro. Changes take effect at the distro's next start
# (wsl --terminate <distro>, then start it again).
[boot]
systemd=true

[user]
default=$SVC_USER

[interop]
# No Windows programs from inside the distro, and none of Windows' PATH.
enabled=false
appendWindowsPath=false

[automount]
# No drives under /mnt: only the media folders /etc/fstab names.
enabled=false
mountFsTab=true
EOF
}

skip_wsl_config() { if [ "$WSL" = 1 ]; then return 1; fi; echo "not a WSL host"; }
inputs_wsl_config() { wsl_conf_text; printf '%s\n' "${WSL_MASKS[@]}"; }
masks_in_place() {
  local u
  for u in "$@"; do [ "$(readlink "$UNIT_DIR/$u" 2>/dev/null)" = /dev/null ] || return 1; done
}
check_wsl_config() { [ -f "$WSL_CONF" ] && wsl_conf_text | cmp -s - "$WSL_CONF" && masks_in_place "${WSL_MASKS[@]}"; }
plan_wsl_config() { echo "/etc/wsl.conf:"; wsl_conf_text | sed 's/^/  /'; echo "mask: ${WSL_MASKS[*]}"; }

# mask_units UNIT...: what systemctl mask does (a link to /dev/null in
# /etc/systemd/system), which also works before systemd runs. A real file
# in the way is the administrator's; stop rather than replace it.
mask_units() {
  local u t n=0
  mkdir -p "$UNIT_DIR"
  for u in "$@"; do
    t=$UNIT_DIR/$u
    [ "$(readlink "$t" 2>/dev/null)" != /dev/null ] || continue
    if [ -e "$t" ] || [ -L "$t" ]; then die "$t exists and is not a mask; move it aside to let this script mask $u"; fi
    ln -s /dev/null "$t"
    n=$((n + 1))
  done
  if [ "$n" -gt 0 ]; then
    log "masked $n unit(s): $*"
    if systemd_running; then systemctl daemon-reload; fi
  fi
}

do_wsl_config() {
  # The restart note goes first: a run killed between the two still says a
  # restart is needed (and the next run writes the file and the note again).
  if [ ! -f "$WSL_CONF" ] || [ -L "$WSL_CONF" ] || ! wsl_conf_text | cmp -s - "$WSL_CONF"; then
    instance_id >"$PENDING_FILE"
  fi
  if write_if_changed "$WSL_CONF" 0644 < <(wsl_conf_text); then
    log "wrote /etc/wsl.conf; it takes effect after: wsl --terminate <this distro>"
  else
    log "/etc/wsl.conf is already this script's"
  fi
  mask_units "${WSL_MASKS[@]}"
  STEP_DONE_MSG="WSL configured"
}

# ─── media ───────────────────────────────────────────────────────────────

FSTAB_BEGIN="# BEGIN Domovoi media folders (scripts/linux/provision.sh rewrites this block)"
FSTAB_END="# END Domovoi media folders"

# The block's lines. drvfs options (https://learn.microsoft.com/windows/wsl/wsl-config,
# "Automount options"): metadata keeps Linux owners and modes on files the
# server writes; uid/gid make the household's files the service user's;
# umask=022 and fmask=133 show files Windows wrote (they carry no Linux
# metadata) as 0644 and folders as 0755 rather than 0777, so no other
# account in the distro can change them; nofail lets the distro start when
# a folder (a USB drive) is missing, and then the empty mount point is
# root's, so the services can't write into it by mistake.
#
# No x-systemd.mount-timeout= (review 2026-11-11, N8): it bounds a mount
# that hangs, and the music players' failures came from a placeholder
# folder that was gone and from Docker's order at boot, which
# docker.service.d/50-domovoi-media.conf covers (the docker-media-order
# block). It is also systemd's option alone: with mountFsTab WSL's own init
# may mount these lines first, and an x- option it passes to mount.drvfs is
# not documented as accepted. And a changed line here remounts every media
# folder on every existing install (do_media), which a room's player
# holding the music folder open refuses until the distro restarts.
fstab_lines() {
  local name uid gid
  [ "${#MEDIA_NAMES[@]}" -gt 0 ] || return 0
  uid=$(id -u "$SVC_USER" 2>/dev/null || echo 1000)
  gid=$(id -g "$SVC_USER" 2>/dev/null || echo 1000)
  for name in "${MEDIA_NAMES[@]}"; do
    printf '%s %s drvfs metadata,uid=%s,gid=%s,umask=022,fmask=133,noatime,nofail 0 0\n' \
      "$(fstab_source "${MEDIA_SRC[$name]}")" "$MEDIA_BASE/$name" "$uid" "$gid"
  done
}

# The block's current line for mount point $1, or nothing.
fstab_block_line() {
  [ -f "$FSTAB" ] || return 0
  # Only a block that ends counts (a BEGIN with no END is a stray marker).
  awk -v b="$FSTAB_BEGIN" -v e="$FSTAB_END" -v mp="$1" '$0==b{in_b=1; f=""; next} in_b && $0==e{in_b=0; if (f != "") {print f; exit} next} in_b && $2==mp && f=="" {f=$0}' "$FSTAB"
}

# /etc/fstab with this script's block replaced by CONTENT on stdin (no
# block at all when it is empty).
fstab_with_block() {
  local block
  block=$(cat)
  if [ -f "$FSTAB" ]; then
    # A BEGIN with no END drops only that marker: every line after it is
    # the household's and stays (security review 2026-11-11; the same awk
    # as DomovoiHost's, windows/common/MediaFolders.cs FstabKeepAwk).
    awk -v b="$FSTAB_BEGIN" -v e="$FSTAB_END" '$0==b{s=1;k=z;next} s&&$0==e{s=0;k=z;next} s{k=k $0 RS;next} {print} END{if(s){ORS=z;print k}}' "$FSTAB"
  fi
  if [ -n "$block" ]; then
    printf '%s\n%s\n%s\n' "$FSTAB_BEGIN" "$block" "$FSTAB_END"
  fi
}

# Mount points of the block now in /etc/fstab.
fstab_block_targets() {
  [ -f "$FSTAB" ] || return 0
  awk -v b="$FSTAB_BEGIN" -v e="$FSTAB_END" '$0==b{in_b=1; t=z; next} in_b && $0==e{in_b=0; printf "%s", t; next} in_b && NF>=2 {t=t $2 RS}' "$FSTAB"
}

skip_media() {
  if [ "$WSL" = 1 ] || [ "${#MEDIA_NAMES[@]}" -gt 0 ]; then return 1; fi
  echo "no media folders given"
}
inputs_media() {
  local name
  echo "wsl=$WSL"
  for name in "${MEDIA_NAMES[@]}"; do echo "$name=${MEDIA_SRC[$name]}"; done
  if [ "$WSL" = 1 ]; then fstab_lines; fi
}
check_media() {
  local name
  if [ "$WSL" = 1 ]; then
    fstab_lines | fstab_with_block | cmp -s - "$FSTAB" || return 1
    for name in "${MEDIA_NAMES[@]}"; do mountpoint -q "$MEDIA_BASE/$name" || return 1; done
  else
    for name in "${MEDIA_NAMES[@]}"; do [ -d "$ROOT${MEDIA_SRC[$name]}" ] || return 1; done
  fi
}
plan_media() {
  local name key
  if [ "$WSL" = 1 ]; then
    echo "/etc/fstab block:"
    fstab_lines | sed 's/^/  /'
  fi
  for name in "${MEDIA_NAMES[@]}"; do
    key=$(media_env_key "$name")
    if [ -n "$key" ]; then echo "$key=$(media_path "$name")"
    else echo "$name: mounted only; no Domovoi setting reads a '$name' folder"
    fi
  done
}
do_media() {
  local name old t mp
  if [ "$WSL" = 0 ]; then
    for name in "${MEDIA_NAMES[@]}"; do
      if [ ! -d "$ROOT${MEDIA_SRC[$name]}" ]; then
        install -d -m 0750 -o "$SVC_USER" -g "$SVC_USER" "$ROOT${MEDIA_SRC[$name]}"
        log "created ${MEDIA_SRC[$name]} for $SVC_USER"
      fi
    done
    STEP_DONE_MSG="Media folders ready"
    return 0
  fi
  old=$(fstab_block_targets)
  declare -A old_line=()
  for name in "${MEDIA_NAMES[@]}"; do
    old_line[$name]=$(fstab_block_line "$MEDIA_BASE/$name")
    # Never chown/chmod a mounted Windows folder: only the empty mount point.
    mountpoint -q "$MEDIA_BASE/$name" || install -d -m 0755 -o root -g root "$ROOT$MEDIA_BASE/$name"
  done
  if write_if_changed "$FSTAB" 0644 < <(fstab_lines | fstab_with_block); then
    log "updated the media block in /etc/fstab"
  fi
  # A folder already mounted under another line (another source or other
  # options): mount it again as the line now says. A busy one (a room's
  # player has it open) keeps its old mount until the distro restarts.
  for name in "${MEDIA_NAMES[@]}"; do
    mp=$MEDIA_BASE/$name
    if mountpoint -q "$mp" && [ "${old_line[$name]}" != "$(fstab_block_line "$mp")" ]; then
      if umount "$mp"; then log "remounting $mp: its /etc/fstab line changed"
      else warn "$mp is busy; its new /etc/fstab line applies at the distro's next start"; fi
    fi
  done
  # A folder dropped from the list: unmount it (its line is gone).
  for t in $old; do
    case " ${MEDIA_NAMES[*]} " in *" ${t#"$MEDIA_BASE"/} "*) continue ;; esac
    if mountpoint -q "$t"; then umount "$t" && log "unmounted $t (no longer in the list)" || warn "could not unmount $t"; fi
  done
  for name in "${MEDIA_NAMES[@]}"; do
    mp=$MEDIA_BASE/$name
    # mount's status alone is not enough: on WSL 3.0.1, `mount <point>`
    # of a drvfs line whose Windows folder is gone exits 0 and mounts
    # nothing (mount.drvfs is WSL's /init); the same line fails with 32
    # at boot. So the mount point itself says whether it worked.
    if ! mountpoint -q "$mp" && ! { mount "$mp" && mountpoint -q "$mp"; }; then
      # A folder this box has had all along (its line is unchanged) that is
      # missing now, a USB drive unplugged say, doesn't stop a repair run:
      # the server runs without it, and it mounts again at the distro's
      # next start. A folder new to the list has to be there.
      if [ -n "${old_line[$name]}" ] && [ "${old_line[$name]}" = "$(fstab_block_line "$mp")" ]; then
        warn "could not mount ${MEDIA_SRC[$name]} at $mp (is the folder there, its drive connected?); Domovoi runs without it until then. It mounts at the distro's next start, or now with: mount $mp"
        continue
      fi
      # Podcasts joined the list after the first Windows installs
      # (2026-11-11): an update adds its line to a box that kept the
      # episodes inside the distro. A Podcasts folder that won't mount
      # must not stop that update: the env step then leaves PODCASTS_DIR
      # where it was (move_podcasts), and the next run tries again.
      if [ "$name" = podcasts ] && [ -n "$old" ] && [ -z "${old_line[$name]}" ]; then
        warn "could not mount ${MEDIA_SRC[$name]} at $mp (is the folder there?); the podcast episodes stay inside Domovoi's Linux system for now, and the next Setup or repair tries again"
        continue
      fi
      die "could not mount ${MEDIA_SRC[$name]} at $mp: does the Windows folder exist?"
    fi
    log "$mp: $(findmnt -no FSTYPE,SOURCE "$mp" 2>/dev/null | tr -s ' ') <- ${MEDIA_SRC[$name]}"
    [ -n "$(media_env_key "$name")" ] || warn "no Domovoi setting reads a '$name' folder: $mp is mounted, nothing points at it"
  done
  STEP_DONE_MSG="Media folders connected"
}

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

# ─── The verified copy ───────────────────────────────────────────────────
#
# See the header: what the steps after the checkout read of it, from the
# commit itself. SRC is the copy; src_file names a file in it (in the
# checkout itself only before there is a copy: a dry run before the clone,
# or one that isn't root's). A dry run makes the mirror and the copy in its
# own temp dir, which goes with it: nothing is changed.
SRC=""
src_file() { printf '%s/%s' "${SRC:-$CHECKOUT}" "$1"; }

# Stable = signed releases only (R7-SUPPLY-3), on a re-run too: a repair, a
# Mac package upgrade or install.sh run again on an installed house (one
# whose update unit recorded applied_sha) installs root's verifier and
# units from the copy of HEAD, so HEAD must pass the same gate as an update
# (vx_release_gate, the block's): the commit last applied, or after it and
# named by a signed release, unless the checkout follows origin/main. A new
# install (this run cloned the checkout) stands on its installer's check:
# install.sh refuses a stable tip no signed release names before it runs
# this script (fetch_and_verify, verify_release), and the Windows and Mac
# Setup, themselves signed, pin the commit they install. A house with no
# applied_sha has no update unit yet, so there is no update to bound; the
# verifier gates every run from its first.
CLONED_NOW=0
release_gate_here() {
  local upd=${1:-} applied=""
  if [ "$CLONED_NOW" = 1 ]; then
    log "a new install: the release was checked by its installer (install.sh's signed manifest, or the signed Setup's pinned commit)"
    return 0
  fi
  if [ -z "$upd" ]; then upd=$(update_default DOMOVOI_UPDATE_DIR); upd=$ROOT${upd:-/var/lib/domovoi-update}; fi
  if [ -f "$upd/applied_sha" ] && [ ! -L "$upd/applied_sha" ]; then
    applied=$(head -c 200 "$upd/applied_sha" 2>/dev/null | tr -d '[:space:]') || applied=""
  fi
  if ! [[ $applied =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then
    log "no update unit has applied a commit here yet: the update verifier gates every update from its first"
    return 0
  fi
  # The harness's throwaway key, under the harness only (ROOT is set only there).
  if [ -n "$ROOT" ] && [ -n "${DOMOVOI_RELEASE_KEY:-}" ]; then VX_RELEASE_KEY=$DOMOVOI_RELEASE_KEY; fi
  if ! vx_release_gate "$applied"; then
    die "$VX_ERROR"
  fi
  log "$VX_SHA: $VX_RG_NOTE"
}

make_verified_copy() {
  local upd="" parent
  [ -d "$CHECKOUT/.git" ] && [ -z "$SRC" ] || return 0
  if dry && [ -z "$ROOT" ] && [ "$EUID" != 0 ]; then
    log "a dry run as a user other than root reads the checkout's files as they are"
    return 0
  fi
  VX_REPO=$CHECKOUT
  VX_USER=$SVC_USER
  VX_SIGNERS=$SIGNERS_FILE
  VX_REVOKED=""
  if [ -n "$ROOT" ]; then VX_ROOT_UIDS="0 $EUID"; VX_TOP=$(dirname "$ROOT"); else VX_ROOT_UIDS=0; VX_TOP=/; fi
  if dry; then
    VX_MIRROR=$TMP_DIR/mirror.git
    parent=$TMP_DIR/copy
  else
    upd=$(update_default DOMOVOI_UPDATE_DIR)
    upd=$ROOT${upd:-/var/lib/domovoi-update}
    [ -d "$upd" ] || install -d -m 0755 -o root -g root "$upd" || die "can't create $upd"
    vx_root_only "$upd" || die "$VX_ERROR: root keeps the update unit's verified mirror there"
    # The checkout lock (tidy_checkout, apply-update.sh's hold_checkout_lock,
    # the core's pull): there from the first run on, so a later run finds it
    # as it was.
    if [ ! -e "$upd/checkout.lock" ]; then
      : >>"$upd/checkout.lock" && chmod 0644 "$upd/checkout.lock" || warn "can't make $upd/checkout.lock"
    fi
    VX_MIRROR=$upd/mirror.git
    parent=$ROOT/run/domovoi-provision
  fi
  vx_mirror || die "$VX_ERROR"
  vx_fetch || die "$VX_ERROR"
  if [ -n "$HEAD_SHA" ] && [ "$VX_SHA" != "$HEAD_SHA" ]; then
    die "HEAD of $CHECKOUT moved from $HEAD_SHA to $VX_SHA during this run; nothing of it was used"
  fi
  if ! vx_verify; then
    die "signed updates are enforced by /etc/domovoi/allowed_signers, but $VX_SIG_DETAIL (commit $VX_SHA); nothing of it was used"
  fi
  release_gate_here "$upd"
  [ -d "$parent" ] || install -d -m 0755 -o root -g root "$parent" || die "can't create $parent"
  vx_export "$parent" || die "$VX_ERROR"
  SRC=$VX_DIR
  if [ "$DRY_RUN" = 0 ]; then COPY_ACTIVE=$SRC; fi
  log "the checkout's files are read from $SRC: the verified copy of $VX_SHA$([ "$VX_SIG_ENFORCED" = 1 ] && printf ', %s' "$VX_SIG_DETAIL")"
}

# ─── checkout ────────────────────────────────────────────────────────────

g() { as_svc git -C "$CHECKOUT" "$@"; }
# gd DIR ARGS...: git in another directory, as the service user.
gd() { local d=$1; shift; as_svc git -C "$d" "$@"; }

# The stale-lock block below looks for git processes in /proc (the test
# root's under the harness) and removes a lock as the service user.
GL_PROC=$PROC
GL_AS=as_svc

# >>> stale-git-lock block >>>
# The same text in scripts/linux/apply-update.sh and scripts/linux/provision.sh,
# character for character (domovoi/tests/test_git_stale_lock.py holds the two
# together); the core does the same in domovoi/git_lock.py.
#
# A git that is killed outright (a timeout's SIGKILL, wsl --terminate at a
# Windows shutdown, a power cut) never removes the lock it held, and every git
# after it refuses: "Unable to create '.../.git/index.lock': File exists". On a
# household's server nobody has a shell to remove it (2026-10-20, a Windows
# install whose Pull failed for good). clear_stale_git_locks DIR removes each
# lock in DIR/.git (index.lock, HEAD.lock, ORIG_HEAD.lock, packed-refs.lock,
# config.lock, shallow.lock, any *.lock under refs/) that is stale: no git
# process works in DIR (its working directory under DIR, or DIR on its command
# line; one whose working directory can't be read counts as working there)
# and the lock is older than GIT_LOCK_STALE_SEC. A live lock is never touched,
# and neither is a fresh one. The caller sets GL_PROC (/proc, a test root's
# under a harness) and GL_AS (the command that runs one as the checkout's
# owner, who removes the lock: root never deletes in a directory that user can
# write). Logs what it removes; never fails.
GIT_LOCK_STALE_SEC=60
# 1 once clear_stale_git_locks removed a lock: an update was interrupted.
GL_REMOVED=0

# gl_git_running DIR: 0 while a git process works in DIR, or while that can't
# be told (no proc file system); 1 when none does.
gl_git_running() {
  local dir=$1 d comm cwd args real
  # The checkout by the name given and by its real path (a link to it).
  real=$(realpath -m -- "$dir" 2>/dev/null) || real=$dir
  [ -d "$GL_PROC" ] || return 0
  for d in "$GL_PROC"/[0-9]*; do
    comm=$(cat "$d/comm" 2>/dev/null) || continue
    case $comm in git|git-*) ;; *) continue ;; esac
    if ! cwd=$(readlink "$d/cwd" 2>/dev/null); then
      [ -e "$d" ] || continue
      return 0
    fi
    case $cwd/ in "$dir"/* | "$real"/*) return 0 ;; esac
    args=$(tr '\0' ' ' 2>/dev/null <"$d/cmdline") || args=""
    case " $args " in *" $dir "*|*" $dir/"*|*"=$dir "*|*"=$dir/"*) return 0 ;; esac
    case " $args " in *" $real "*|*" $real/"*|*"=$real "*|*"=$real/"*) return 0 ;; esac
  done
  return 1
}

clear_stale_git_locks() {
  local dir=${1%/} gd f now st ino mtime age
  local -a locks=()
  gd=$dir/.git
  if [ ! -d "$gd" ] || [ -L "$gd" ]; then return 0; fi
  for f in index.lock HEAD.lock ORIG_HEAD.lock packed-refs.lock config.lock shallow.lock; do
    if [ -e "$gd/$f" ] || [ -L "$gd/$f" ]; then locks+=("$gd/$f"); fi
  done
  if [ -d "$gd/refs" ]; then
    while IFS= read -r -d '' f; do locks+=("$f"); done < <(find "$gd/refs" -name '*.lock' -print0 2>/dev/null)
  fi
  [ "${#locks[@]}" -gt 0 ] || return 0
  if gl_git_running "$dir"; then
    log "git's lock in $dir left alone: a git process works there (${locks[*]#"$gd/"})"
    return 0
  fi
  now=$(date +%s)
  for f in "${locks[@]}"; do
    st=$(stat -c '%i %Y' -- "$f" 2>/dev/null) || continue
    read -r ino mtime <<<"$st"
    age=$((now - mtime))
    # Dated well in the future: from before the clock moved back, so old.
    if [ "$age" -lt -300 ]; then age=$GIT_LOCK_STALE_SEC; fi
    if [ "$age" -lt "$GIT_LOCK_STALE_SEC" ]; then
      log "git's lock ${f#"$gd/"} in $dir left alone: only ${age} s old"
      continue
    fi
    if [ "$(stat -c '%i' -- "$f" 2>/dev/null)" = "$ino" ] && "$GL_AS" rm -f -- "$f"; then
      GL_REMOVED=1
      log "removed a stale git lock ${f#"$gd/"} in $dir: ${age} s old and no git process works there (a git was killed before it could clean up)"
    fi
  done
  return 0
}
# <<< stale-git-lock block <<<

# >>> checkout-owner block >>>
# The same text in scripts/linux/apply-update.sh and scripts/linux/provision.sh
# (domovoi/tests/test_checkout_owner.py holds them together).
#
# A container that bind-mounts a folder of the checkout can take it over:
# the SearXNG image's entrypoint runs as root and chowns /etc/searxng to its
# own user (uid 977), which on the old `./searxng:/etc/searxng` entry was the
# checkout's domovoi/searxng/. The service user's pull then can't replace a
# file there ("unable to unlink old 'domovoi/searxng/settings.yml':
# Permission denied", 2026-10-22, a Windows install stuck 291 commits
# behind), and the code that stops it can only arrive through that pull.
# docker-compose.yml now mounts it read-only; restore_checkout_owner DIR USER
# gives back what an older entry had already taken, as root:
#
#   * Only paths git tracks (git ls-files, run as USER through GL_AS) and the
#     directories above them, inside DIR. Never .git, an untracked or ignored
#     path, or DIR itself.
#   * Only a path owned by neither root nor USER that USER can't write (its
#     mode bits, for USER's uid and groups): a container's. A root-owned path
#     stays root's, and a folder an administrator shares with USER through
#     its group stays as it is.
#   * Only directories and regular files with one link (never a link, a
#     device, a FIFO, or a hard link that could be another file's), and only
#     on DIR's own file system (never a mounted folder, a Windows one
#     included).
#   * Root never resolves a path of the checkout by name (the service user
#     can rename anything in it; review of wf/git-stale-lock, 2026-10-20):
#     the Python below opens each component from DIR's descriptor with
#     O_NOFOLLOW, checks the inode it then holds, and fchowns that inode, so
#     a link or a rename in between can't point it anywhere else.
#
# Logs what it changed (CO_FIXED=1 then) and what it couldn't; never fails.
CO_FIXED=0
# shellcheck disable=SC2016
CO_PY='# domovoi:checkout-owner
import os, stat, sys
root, uid, gid = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
groups = {int(g) for g in sys.argv[4].split(",") if g.isdigit()} | {gid}
FL = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC | getattr(os, "O_NOCTTY", 0)
seen = set()


def say(*parts):
    sys.stdout.write("\t".join(parts) + "\n")


def writable(st, isdir):
    if st.st_uid == uid:
        w, x = stat.S_IWUSR, stat.S_IXUSR
    elif st.st_gid in groups:
        w, x = stat.S_IWGRP, stat.S_IXGRP
    else:
        w, x = stat.S_IWOTH, stat.S_IXOTH
    return bool(st.st_mode & w) and (not isdir or bool(st.st_mode & x))


def look(fd, st, rel):
    if (st.st_dev, st.st_ino) in seen:
        return
    seen.add((st.st_dev, st.st_ino))
    if st.st_uid in (0, uid):
        return
    isdir = stat.S_ISDIR(st.st_mode)
    if not isdir and not (stat.S_ISREG(st.st_mode) and st.st_nlink == 1):
        return
    if writable(st, isdir):
        return
    try:
        os.fchown(fd, uid, gid)
        say("fixed", rel)
    except OSError as e:
        say("failed", rel, e.strerror or str(e))


def walk(top, dev, path):
    parts = path.split("/")
    if any(c < " " or c == "\x7f" for c in path) or any(p in ("", ".", "..") for p in parts) \
            or parts[0] == ".git":
        return
    fd = os.dup(top)
    try:
        for i, name in enumerate(parts):
            last = i == len(parts) - 1
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not (stat.S_ISDIR(st.st_mode) or (last and stat.S_ISREG(st.st_mode))):
                    return
                nfd = os.open(name, FL | (0 if last else os.O_DIRECTORY), dir_fd=fd)
            except OSError:
                return
            os.close(fd)
            fd = nfd
            st = os.fstat(fd)
            if st.st_dev != dev:
                return
            look(fd, st, "/".join(parts[: i + 1]))
    finally:
        os.close(fd)


try:
    if uid != 0:
        top = os.open(root, FL | os.O_DIRECTORY)
        dev = os.fstat(top).st_dev
        for raw in sys.stdin.buffer.read().split(b"\0"):
            if raw:
                try:
                    walk(top, dev, raw.decode("utf-8"))
                except UnicodeDecodeError:
                    pass
except Exception as e:
    say("failed", "-", "%s: %s" % (type(e).__name__, e))
'

restore_checkout_owner() {
  local dir=$1 user=$2 uid gid groups what path why
  local -a fixed=() failed=()
  dir=$(realpath -e -- "$dir" 2>/dev/null) || return 0
  [ -d "$dir/.git" ] && [ ! -L "$dir/.git" ] || return 0
  [ "$(id -u)" = 0 ] || return 0
  uid=$(id -u "$user" 2>/dev/null) || uid=""
  gid=$(id -g "$user" 2>/dev/null) || gid=""
  if ! [[ $uid =~ ^[0-9]+$ && $gid =~ ^[0-9]+$ ]] || [ "$uid" = 0 ]; then return 0; fi
  groups=$(id -G "$user" 2>/dev/null) || groups=""
  groups=${groups// /,}
  if ! command -v python3 >/dev/null 2>&1; then
    log "can't look for checkout paths a container took over in $dir: no python3"
    return 0
  fi
  while IFS=$'\t' read -r what path why; do
    case $what in
      fixed) fixed+=("$path") ;;
      failed) failed+=("$path ($why)") ;;
    esac
  done < <("$GL_AS" git -C "$dir" ls-files -z 2>/dev/null \
             | timeout -k 5 120 python3 -I -c "$CO_PY" "$dir" "$uid" "$gid" "$groups" 2>/dev/null)
  if [ "${#fixed[@]}" -gt 0 ]; then
    CO_FIXED=1
    log "gave ${#fixed[@]} path(s) in $dir back to $user, which a container had taken over, so the dashboard's pull can replace them: ${fixed[*]:0:5}"
  fi
  if [ "${#failed[@]}" -gt 0 ]; then
    log "could not give ${#failed[@]} path(s) in $dir back to $user: ${failed[*]:0:5}"
  fi
  return 0
}
# <<< checkout-owner block <<<

# repair_torn_checkout DIR: put back the files a killed fast-forward
# towards DIR's upstream had already rewritten (the core does the same at a
# pull: domovoi/git_lock.py, repair_interrupted_checkout), so the
# dashboard's next pull can fast-forward. An existing checkout is otherwise
# never moved here (updates are the dashboard's job, with its backup and
# rollback), and HEAD never moves.
#
#   * A tracked file that differs from the index but holds, byte for byte,
#     a version of itself from HEAD..@{u}, or the start of one (the file
#     the killed git was writing), is checked out from the index again, and
#     a file added in HEAD..@{u} that is there untracked with such content
#     is removed. Nothing is lost: every such content is in git's objects.
#   * Only when this run found an update interrupted (a stale lock went,
#     or a file was put back as above): any other change to a tracked file
#     that HEAD..@{u} touches, and any untracked file in a path it adds, is
#     copied into $STATE_DIR/checkout-kept-<time>/ (root's, 0700; numbered
#     files and a MANIFEST naming each one's path) and then put back too,
#     since the pull would refuse it. On a Windows install the checkout has
#     no edits of the household's by design; on a Linux server nothing of
#     an admin's goes without a copy, and nothing at all without that
#     evidence.
#
# Root never opens, tests, copies or removes a path of the checkout itself
# (review of wf/git-stale-lock, 2026-10-20: a path the service user put in
# the index or the commits, s/../../tmp/x behind a planted link, made root
# write a file of its choosing anywhere). The path names come from git,
# which the service user controls, so every one is checked first
# (safe_checkout_path), and every look at a file, and every change, runs as
# the service user (gl_classify, git checkout, rm, cat). Root only writes
# its own kept directory, under names it makes up.
#
# Never fails.
repair_torn_checkout() {
  local dir=$1 head up meta p h st kept="" n rd r i=0
  local -a dirty=() added=() untracked=() torn=() new=() other=() others=() raw=()
  local -A known=() inidx=() class=()
  if [ -e "$dir/.git/index.lock" ]; then return 0; fi
  rd=$(realpath -e -- "$dir" 2>/dev/null) || return 0
  head=$(gd "$dir" rev-parse -q --verify 'HEAD^{commit}' 2>/dev/null) || return 0
  up=$(gd "$dir" rev-parse -q --verify '@{u}^{commit}' 2>/dev/null) || return 0
  [ "$head" != "$up" ] || return 0
  mapfile -d '' raw < <(gd "$dir" diff --name-only --no-renames -z 2>/dev/null)
  for p in ${raw[@]+"${raw[@]}"}; do safe_checkout_path "$rd" "$p" && dirty+=("$p"); done
  mapfile -d '' raw < <(gd "$dir" diff --name-only --no-renames --diff-filter=A -z "$head" "$up" 2>/dev/null)
  for p in ${raw[@]+"${raw[@]}"}; do safe_checkout_path "$rd" "$p" && added+=("$p"); done
  if [ "${#dirty[@]}" -eq 0 ] && [ "${#added[@]}" -eq 0 ]; then return 0; fi
  # ":<old mode> <new mode> <old blob> <new blob> <status>" NUL <path> NUL,
  # merges too (-m): the tip's version of a file is often a merge's own
  # result, which a plain log --raw never shows.
  while IFS= read -r -d '' meta; do
    meta=${meta//$'\n'/}
    [[ $meta == :* ]] || continue
    IFS= read -r -d '' p || break
    read -r _ _ _ h st <<<"${meta#:}"
    [[ $h =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || continue
    if [[ $st == D* ]]; then h=-; fi
    known[$p]="${known[$p]-} $h "
  done < <(gd "$dir" log -m --format= --raw --no-abbrev --no-renames -z "$head..$up" 2>/dev/null)
  if [ "${#added[@]}" -gt 0 ]; then
    while IFS= read -r -d '' p; do inidx[$p]=1; done < <(gd "$dir" ls-files -z 2>/dev/null)
  fi
  # What each path holds, looked at as the service user: yes (a version
  # from the update, or the start of one), gone (deleted, as the update
  # deletes it), absent (not there), no (anything else).
  while IFS= read -r -d '' r && IFS= read -r -d '' p; do
    class[$p]=$r
  done < <(
    {
      for p in ${dirty[@]+"${dirty[@]}"}; do [ -n "${known[$p]-}" ] && printf '%s\0%s\0' "$p" "${known[$p]}"; done
      for p in ${added[@]+"${added[@]}"}; do
        [ -z "${inidx[$p]-}" ] && [ -n "${known[$p]-}" ] && printf '%s\0%s\0' "$p" "${known[$p]}"
      done
    } | timeout -k 5 300 runuser -u "$SVC_USER" -- env HOME="$SVC_HOME" PATH="$SVC_PATH" LANG=C.UTF-8 \
          bash -c "$GL_CLASSIFY" gl-classify "$dir" "$GL_KEEP_FILE_BYTES" 2>/dev/null
  )
  for p in ${dirty[@]+"${dirty[@]}"}; do
    [ -n "${class[$p]-}" ] || continue
    # odd: not a regular file (a directory, a link, a FIFO...): left where
    # it is, whatever it holds.
    case ${class[$p]} in yes|gone) torn+=("$p") ;; no|absent) other+=("$p") ;; esac
  done
  for p in ${added[@]+"${added[@]}"}; do
    [ -z "${inidx[$p]-}" ] && [ -n "${class[$p]-}" ] || continue
    case ${class[$p]} in yes) new+=("$p") ;; no) others+=("$p") ;; esac
  done
  if [ "${#torn[@]}" -gt 0 ] || [ "$GL_REMOVED" = 1 ]; then
    if [ "${#other[@]}" -gt 0 ] || [ "${#others[@]}" -gt 0 ]; then
      kept=$STATE_DIR/checkout-kept-$(date -u +%Y%m%dT%H%M%SZ)
      if ! install -d -m 0700 -o root -g root "$kept" "$kept/files"; then
        warn "can't make $kept: the other changes in $dir stay"; other=(); others=(); kept=""
      fi
      GL_KEPT_BYTES=0
      local -a kept_t=() kept_u=()
      for p in ${other[@]+"${other[@]}"}; do
        [ -n "$kept" ] || break
        i=$((i + 1))
        if [ "${class[$p]}" = absent ]; then
          # Deleted: nothing to copy; the checkout puts it back.
          printf '%s\tdeleted\t%s\n' "$i" "$p" >>"$kept/MANIFEST"
          kept_t+=("$p")
        elif gl_keep "$dir" "$p" "$kept" "$i"; then
          kept_t+=("$p")
        fi
      done
      for p in ${others[@]+"${others[@]}"}; do
        [ -n "$kept" ] || break
        i=$((i + 1))
        if gl_keep "$dir" "$p" "$kept" "$i"; then kept_u+=("$p"); fi
      done
      other=(${kept_t[@]+"${kept_t[@]}"})
      others=(${kept_u[@]+"${kept_u[@]}"})
      torn+=(${other[@]+"${other[@]}"})
      new+=(${others[@]+"${others[@]}"})
    fi
  fi
  if [ "${#torn[@]}" -gt 0 ]; then
    if ! printf '%s\0' "${torn[@]}" | gd "$dir" checkout -q --pathspec-from-file=- --pathspec-file-nul; then
      warn "an interrupted update had rewritten ${#torn[@]} file(s) in $dir, and they could not be put back"
      return 0
    fi
  fi
  # Regular files only (looked at again, as the service user), and never
  # rm -r: a directory there (an ignored one, with the household's files in
  # it) stays where it is.
  for p in ${new[@]+"${new[@]}"}; do
    if as_svc test -f "$dir/$p" && ! as_svc test -L "$dir/$p"; then as_svc rm -f -- "$dir/$p" || true; fi
  done
  n=$(( ${#torn[@]} + ${#new[@]} ))
  if [ "$n" -gt 0 ]; then
    log "an interrupted update had rewritten ${#torn[@]} file(s) and added ${#new[@]} in $dir: put back as they were at ${head:0:12}, so the dashboard's next pull can run (${torn[*]:0:3} ${new[*]:0:3})"
  fi
  if [ -n "$kept" ]; then
    warn "${#other[@]} changed and ${#others[@]} untracked file(s) in $dir, which the interrupted update's pull would have refused, were copied to $kept before they were put back (its MANIFEST names each one)"
  fi
  return 0
}

# gl_keep DIR PATH KEPT N: copy DIR/PATH aside as KEPT/files/N and name it
# in KEPT/MANIFEST; 0 when it was copied (and may be put back), 1 when it
# stays where it is. Read by the service user, only while it is a regular
# file (looked at again right before), within GL_KEEP_SECONDS and
# GL_KEEP_FILE_BYTES, and while this run's copies stay under
# GL_KEEP_TOTAL_BYTES: a FIFO or a huge sparse file can't stall Setup or
# fill /var/lib. Root writes only its own numbered file. PATH passed
# safe_checkout_path, so it holds no tab, newline or other control byte
# that could forge a MANIFEST line.
GL_KEEP_SECONDS=60
GL_KEEP_FILE_BYTES=$((64 * 1024 * 1024))
GL_KEEP_TOTAL_BYTES=$((256 * 1024 * 1024))
GL_KEPT_BYTES=0
gl_keep() {
  local dir=$1 p=$2 kept=$3 n=$4 got
  if [ "$GL_KEPT_BYTES" -ge "$GL_KEEP_TOTAL_BYTES" ]; then
    warn "$p in $dir stays as it is: this run's copies reached $GL_KEEP_TOTAL_BYTES bytes"
    return 1
  fi
  if ! as_svc test -f "$dir/$p" || as_svc test -L "$dir/$p" \
      || ! timeout -k 5 "$GL_KEEP_SECONDS" runuser -u "$SVC_USER" -- env HOME="$SVC_HOME" PATH="$SVC_PATH" LANG=C.UTF-8 \
           head -c "$((GL_KEEP_FILE_BYTES + 1))" -- "$dir/$p" >"$kept/files/$n" 2>/dev/null; then
    rm -f -- "$kept/files/$n"
    warn "$p in $dir stays as it is: it could not be copied aside (no longer a regular file, or not read within ${GL_KEEP_SECONDS} s)"
    return 1
  fi
  got=$(stat -c %s -- "$kept/files/$n" 2>/dev/null) || got=$((GL_KEEP_FILE_BYTES + 1))
  if [ "$got" -gt "$GL_KEEP_FILE_BYTES" ] || [ $((GL_KEPT_BYTES + got)) -gt "$GL_KEEP_TOTAL_BYTES" ]; then
    rm -f -- "$kept/files/$n"
    warn "$p in $dir stays as it is: too big to copy aside (over $GL_KEEP_FILE_BYTES bytes, or past this run's $GL_KEEP_TOTAL_BYTES)"
    return 1
  fi
  GL_KEPT_BYTES=$((GL_KEPT_BYTES + got))
  printf '%s\tfile\t%s\n' "$n" "$p" >>"$kept/MANIFEST"
  return 0
}

# safe_checkout_path REALDIR PATH: whether root may hand PATH (a name git
# gave, so the service user's) to anything at all: relative, no empty, "."
# or ".." part, no control byte (a newline or a tab would forge a MANIFEST
# line), not in .git, and every directory above it in the checkout a real
# one (no link planted to lead somewhere else).
safe_checkout_path() {
  local rd=$1 p=$2 parent
  local LC_ALL=C
  if [[ $p == *[[:cntrl:]]* ]]; then return 1; fi
  case /$p/ in //* | *//* | */./* | */../*) return 1 ;; esac
  case $p in .git | .git/*) return 1 ;; esac
  [[ $p == */* ]] || return 0
  parent=${p%/*}
  [ "$(realpath -m -- "$rd/$parent" 2>/dev/null)" = "$rd/$parent" ]
}

# What repair_torn_checkout's look at each file runs, as the service user,
# in the checkout (within 300 s; a file over GL_KEEP_FILE_BYTES is never
# hashed, and counts as "no"): reads "PATH NUL KNOWN NUL" records (KNOWN: " BLOB BLOB - ",
# the versions from the update, "-" one that deletes it) and prints
# "CLASS NUL PATH NUL" for each: yes (a version from the update, or the
# start of one), no (a regular file holding anything else), gone (not
# there, as the update deletes it), absent (not there), odd (not a regular
# file: a directory, a link, a FIFO; always left where it is).
# shellcheck disable=SC2016
GL_CLASSIFY='
cd -- "$1" || exit 1
while IFS= read -r -d "" p && IFS= read -r -d "" known; do
  r=no
  if [ -L "$p" ]; then r=odd
  elif [ ! -e "$p" ]; then case $known in *" - "*) r=gone ;; *) r=absent ;; esac
  elif [ ! -f "$p" ]; then r=odd
  elif [ "$(stat -c %s -- "$p" 2>/dev/null || echo 0)" -gt "$2" ]; then r=no
  else
    h=$(git hash-object -- "$p" 2>/dev/null) || h=""
    case $known in *" $h "*) [ -n "$h" ] && r=yes ;; esac
    if [ "$r" = no ] && size=$(stat -c %s -- "$p" 2>/dev/null); then
      for b in $known; do
        [ "$b" != - ] || continue
        bs=$(git cat-file -s "$b" 2>/dev/null) || continue
        [ "$size" -lt "$bs" ] || continue
        if cmp -s -n "$size" -- "$p" <(git cat-file blob "$b" 2>/dev/null); then r=yes; break; fi
      done
    fi
  fi
  printf "%s\0%s\0" "$r" "$p"
done
'

# tidy_checkout: what a git killed in the existing checkout left (its
# stale locks, the files a killed fast-forward rewrote), and the folders a
# container took over (restore_checkout_owner), cleaned up at every run, a
# repair by Setup included: the one way in for a household whose dashboard
# pull is stuck on them, since the code that would clean up at a pull can't
# arrive through that pull. Under the update unit's
# checkout lock (apply-update.sh, hold_checkout_lock), when it is there,
# so a dashboard pull never runs beside it.
tidy_checkout() {
  local upd lockf=""
  [ -d "$CHECKOUT/.git" ] || return 0
  upd=$(update_default DOMOVOI_UPDATE_DIR)
  upd=$ROOT${upd:-/var/lib/domovoi-update}
  # Who counts as root for vx_root_only, as make_verified_copy says it.
  if [ -n "$ROOT" ]; then VX_ROOT_UIDS="0 $EUID"; VX_TOP=$(dirname "$ROOT"); else VX_ROOT_UIDS=0; VX_TOP=/; fi
  if command -v flock >/dev/null 2>&1 && [ -d "$upd" ] && vx_root_only "$upd" 2>/dev/null; then
    lockf=$upd/checkout.lock
    # Opened, never made here: make_verified_copy makes it at the first
    # run, so a second run changes nothing.
    if [ -f "$lockf" ] && [ ! -L "$lockf" ] && { exec 7<"$lockf"; } 2>/dev/null; then
      flock -w 120 7 || log "the checkout lock was still held after 120 s; going on without it"
    else
      lockf=""
    fi
  fi
  # First, so the put-back below (and the dashboard's next pull) can
  # replace a file in a folder a container had taken over.
  restore_checkout_owner "$CHECKOUT" "$SVC_USER" 7>&-
  clear_stale_git_locks "$CHECKOUT" 7>&-
  repair_torn_checkout "$CHECKOUT" 7>&-
  if [ -n "$lockf" ]; then exec 7>&-; fi
  return 0
}

# Where a new clone is made and checked out before it is renamed to
# --checkout-dir: beside it (the same file system), dot-named. Only a
# finished, verified checkout ever appears at --checkout-dir, so a failed
# or killed clone is never taken for one; the next run starts it again.
clone_tmp() { printf '%s/.%s.provision-clone' "$(dirname "$CHECKOUT")" "$(basename "$CHECKOUT")"; }

inputs_checkout() {
  printf '%s\n' "$REPO_URL" "$REF" "$TRACK_BRANCH" "$CHECKOUT" "$SVC_USER"
  if [ -n "$ALLOWED_SIGNERS" ]; then file_sig "$ALLOWED_SIGNERS"; fi
}
check_checkout() { [ -d "$CHECKOUT/.git" ] && [ "$(g remote get-url origin 2>/dev/null)" = "$REPO_URL" ]; }
plan_checkout() {
  if kit; then echo "git clone of the offline kit's source/domovoi.bundle at $REF (Domovoi $KIT_VERSION) into $(clone_tmp), as $SVC_USER; origin set to $REPO_URL; renamed to $CHECKOUT once checked out"
  else echo "git clone $REPO_URL at $REF into $(clone_tmp), as $SVC_USER; renamed to $CHECKOUT once checked out"; fi
}

# ref_kind REF: how --ref is read, by its shape, so a branch can never
# stand in for a tag or a commit of the same name (delta security review
# 2026-10-16, S3: a branch named v1.0.0, or like the pinned SHA, used to be
# preferred). Prints "sha SHA", "tag NAME", "branch NAME" or "name NAME":
#   a full commit SHA (40 or 64 hex digits)     the commit object, nothing else
#   refs/tags/NAME, tags/NAME, or v<digit>...   the tag refs/tags/NAME only
#   refs/heads/NAME, stable or main             origin's branch NAME only
#   any other name                              "name": the tag of that name
#                                               when the clone has one, else
#                                               the branch (rc2 review C7)
ref_kind() {
  local r=$1
  if [[ $r =~ ^[0-9a-f]{40}$ ]] || [[ $r =~ ^[0-9a-f]{64}$ ]]; then echo "sha $r"
  elif [[ $r == refs/tags/* ]]; then echo "tag ${r#refs/tags/}"
  elif [[ $r == tags/* ]]; then echo "tag ${r#tags/}"
  elif [[ $r == refs/heads/* ]]; then echo "branch ${r#refs/heads/}"
  elif [[ $r =~ ^v[0-9] ]]; then echo "tag $r"
  elif [ "$r" = stable ] || [ "$r" = main ]; then echo "branch $r"
  else echo "name $r"; fi
}

# A tag this box was installed from, and its commit, kept beside the step
# markers: a published tag never moves, so a later run (a resumed clone)
# that finds it at another commit stops instead of installing that one.
REF_RECORD=$STATE_DIR/checkout-ref
check_tag_record() {
  local name=$1 sha=$2 kind was_name was_sha
  [ -f "$REF_RECORD" ] || return 0
  read -r kind was_name was_sha <"$REF_RECORD" || return 0
  if [ "$kind" = tag ] && [ "$was_name" = "$name" ] && [ "$was_sha" != "$sha" ]; then
    die "the tag $name was commit $was_sha when this box was first set up from it and is $sha now: a published tag never moves, so nothing was installed (ask the publisher; $REF_RECORD holds the first answer)"
  fi
}

# has_stable DIR: stop unless the fresh clone DIR has origin/stable. A box
# that asked for stable never falls back to main (main is not signed).
has_stable() {
  gd "$1" rev-parse -q --verify "refs/remotes/origin/stable" >/dev/null \
    || die "$REPO_URL has no stable branch, so there is no signed release to install; Domovoi was not installed. To install the development channel instead (not signed), run again with --ref main"
}

# checkout_ref DIR: check --ref out in the fresh clone DIR, on a branch that
# follows origin (a tag or SHA: --track-branch, which must contain it, or
# be behind it on the same line), then make sure HEAD is the commit --ref
# named.
#
# The release channel is stable, and it must exist: a box that asked for it
# (the default, and what the Windows and Mac Setup pass with
# --track-branch stable) is never put on main instead. If origin has no
# stable branch, the run stops before the checkout. Only an explicit
# --ref main (or a tag or SHA with --track-branch main) installs main, the development channel, which is
# not signed. The switch between the two is the household's (Settings >
# About & updates); nothing moves the box by itself.
checkout_ref() {
  local d=$1 sha ref=$REF track=$TRACK_BRANCH kind name head
  read -r kind name <<<"$(ref_kind "$ref")"
  if [ "$kind" = name ]; then
    if gd "$d" rev-parse -q --verify "refs/tags/$name^{commit}" >/dev/null; then kind=tag; else kind=branch; fi
  fi
  case $kind in
    branch)
      [ "$name" != stable ] || has_stable "$d"
      sha=$(gd "$d" rev-parse -q --verify "refs/remotes/origin/$name^{commit}") \
        || die "$REPO_URL has no branch $name (--ref takes a branch, a tag such as v1.0.0, or a full commit SHA)"
      gd "$d" checkout -q -B "$name" --track "origin/$name" || die "checkout of $name failed"
      ;;
    sha|tag)
      if [ "$kind" = sha ]; then
        gd "$d" cat-file -e "$name^{commit}" 2>/dev/null || die "$name is not a commit of $REPO_URL"
        sha=$name
      else
        sha=$(gd "$d" rev-parse -q --verify "refs/tags/$name^{commit}") || die "$REPO_URL has no tag $name"
        check_tag_record "$name" "$sha"
        log "the tag $name is commit $sha"
      fi
      [ "$track" != stable ] || has_stable "$d"
      gd "$d" rev-parse -q --verify "refs/remotes/origin/$track" >/dev/null \
        || die "$REPO_URL has no branch $track for updates to follow (--track-branch)"
      if ! gd "$d" merge-base --is-ancestor "$sha" "origin/$track"; then
        # Newer than stable, and on main: a release candidate, or the Windows
        # installer's pinned release before stable has moved to it. Releases
        # are cut from main, so the next one holds this commit, and a pull
        # fast-forwards then. Any other branch must contain REF.
        { [ "$track" = stable ] \
            && gd "$d" merge-base --is-ancestor "origin/stable" "$sha" \
            && gd "$d" rev-parse -q --verify "refs/remotes/origin/main" >/dev/null \
            && gd "$d" merge-base --is-ancestor "$sha" "origin/main"; } \
          || die "$ref is not on origin/$track's history, so an update could never fast-forward from it"
        warn "$ref is newer than the latest release on stable; this box follows stable, and updates resume with the next release, which includes $ref"
      fi
      gd "$d" checkout -q -B "$track" "$sha" || die "checkout of $ref failed"
      gd "$d" branch -q --set-upstream-to "origin/$track" || die "can't make $track track origin/$track"
      ;;
  esac
  head=$(gd "$d" rev-parse -q --verify HEAD) || die "can't read HEAD after checking $ref out"
  [ "$head" = "$sha" ] || die "HEAD is $head after checking $ref out, not $sha; nothing was installed"
  if [ "$DRY_RUN" = 0 ]; then
    mkdir -p "$STATE_DIR"
    printf '%s %s %s\n' "$kind" "$name" "$sha" >"$REF_RECORD.tmp" && mv -f "$REF_RECORD.tmp" "$REF_RECORD" \
      || warn "can't record which commit --ref $ref named in $REF_RECORD"
  fi
}

do_checkout() {
  local origin tmp dir
  if [ -n "$ALLOWED_SIGNERS" ]; then
    install -d -m 0755 -o root -g root "$(dirname "$SIGNERS_FILE")"
    install -m 0644 -o root -g root "$ALLOWED_SIGNERS" "$SIGNERS_FILE"
    log "installed /etc/domovoi/allowed_signers"
  fi
  tmp=$(clone_tmp)
  if [ -d "$CHECKOUT/.git" ]; then
    origin=$(g remote get-url origin 2>/dev/null) || origin=""
    [ "$origin" = "$REPO_URL" ] || die "$CHECKOUT is a checkout of '${origin:-no origin}', not $REPO_URL"
    log "the checkout exists; left where it is (updates are the dashboard's job)"
    dir=$CHECKOUT
  else
    if [ -e "$CHECKOUT" ] && [ -n "$(ls -A "$CHECKOUT" 2>/dev/null)" ]; then
      die "$CHECKOUT exists, is not empty and is not a git checkout"
    fi
    if [ -e "$tmp" ] || [ -L "$tmp" ]; then
      rm -rf -- "$tmp"
      log "removed an unfinished clone from an earlier run ($tmp)"
    fi
    install -d -m 0755 -o "$SVC_USER" -g "$SVC_USER" "$tmp"
    CLONE_TMP_ACTIVE=$tmp
    if kit; then
      # The kit's bundle, copied off the stick (checked against kit.json)
      # where the service user can read it. git checks every object's
      # hash as it clones; HEAD is then held to the kit's commit
      # (checkout_ref, --ref). origin becomes --repo-url, so a house that
      # later has internet updates from GitHub as usual.
      local bundle
      bundle=$(kit_stage source/domovoi.bundle)
      log "cloning Domovoi $KIT_VERSION from the offline kit's source/domovoi.bundle (into $tmp until it is checked out)"
      (cd / && as_svc git -c transfer.fsckObjects=true -c init.defaultBranch=main clone --quiet --no-checkout "$bundle" "$tmp") \
        || die "git clone of the offline kit's source/domovoi.bundle failed: the stick may be damaged; make it again"
      gd "$tmp" remote set-url origin "$REPO_URL" || die "can't point origin at $REPO_URL"
      # The bundle carries the release's tag and HEAD; updates follow
      # TRACK_BRANCH (stable), which a release commit is on by definition.
      # Without it in the bundle, origin's TRACK_BRANCH starts at the
      # kit's commit, until the first update with internet fetches it.
      if ! gd "$tmp" rev-parse -q --verify "refs/remotes/origin/$TRACK_BRANCH" >/dev/null; then
        gd "$tmp" cat-file -e "$KIT_COMMIT^{commit}" 2>/dev/null \
          || die "the offline kit's source/domovoi.bundle doesn't hold the kit's commit $KIT_COMMIT: make the stick again"
        gd "$tmp" update-ref "refs/remotes/origin/$TRACK_BRANCH" "$KIT_COMMIT" || die "can't set origin/$TRACK_BRANCH"
        log "origin/$TRACK_BRANCH starts at the kit's commit (the bundle carries the release tag, not the branch)"
      fi
      checkout_ref "$tmp"
      kit_stage_clear
    else
      no_net "git clone of $REPO_URL"
      log "cloning $REPO_URL (into $tmp until it is checked out)"
      (cd / && as_svc git clone --quiet --no-checkout "$REPO_URL" "$tmp") || die "git clone of $REPO_URL failed"
      checkout_ref "$tmp"
    fi
    dir=$tmp
    # A new install: its installer's word stands for the release
    # (make_verified_copy's release gate says why).
    CLONED_NOW=1
  fi
  HEAD_SHA=$(gd "$dir" rev-parse HEAD)
  log "HEAD $HEAD_SHA ($(gd "$dir" log -1 --format='%cd %s' --date=short HEAD)) on $(gd "$dir" rev-parse --abbrev-ref HEAD), tracking $(gd "$dir" rev-parse --abbrev-ref '@{u}' 2>/dev/null || echo nothing)"
  if [ -e "$SIGNERS_FILE" ]; then
    # Root's git never runs in the service user's checkout, whose config
    # that user controls (security review round 7, R7-OPS-1): HEAD is
    # verified in root's own mirror right after this step
    # (make_verified_copy, vx_verify), and nothing of it is used before.
    log "HEAD $HEAD_SHA is verified against $SIGNERS_FILE in root's mirror next (the verified copy)"
  else
    warn "signed updates are not enforced (no /etc/domovoi/allowed_signers): docs/LINUX_HOST.md, Signed updates"
  fi
  if [ "$dir" = "$tmp" ]; then
    # Checked out and verified: now it takes its place, in one rename.
    if [ -d "$CHECKOUT" ]; then rmdir "$CHECKOUT" || die "can't replace the empty $CHECKOUT"; fi
    mv -T "$tmp" "$CHECKOUT" || die "can't move the new checkout from $tmp to $CHECKOUT"
    CLONE_TMP_ACTIVE=""
    log "the checkout is in place at $CHECKOUT"
  fi
  STEP_DONE_MSG="Domovoi ${HEAD_SHA:0:12}"
}

# ─── docker ──────────────────────────────────────────────────────────────

DOCKER_PKGS=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)
# The suites the manifest pins Docker for besides its own docker_suite
# (resolute, Ubuntu 26.04): docker_<suite>_ce, _ce_cli, _containerd_io,
# _buildx_plugin and _compose_plugin each.
DOCKER_EXTRA_SUITES="noble trixie"
# docker_pin KEY: what this box installs Docker from, by the manifest key
# that names it for Ubuntu 26.04 (docker_key_url, docker_key_fpr,
# docker_repo_url, docker_suite, docker_ce, docker_ce_cli, containerd_io,
# docker_buildx_plugin, docker_compose_plugin). On Ubuntu 26.04 (and on an
# Ubuntu without pins of its own, as before) that key itself; on Debian 13
# and on noble (Ubuntu 24.04 and its derivatives) that suite's versions,
# and on Debian, Docker's Debian repository. One key fingerprint for all:
# Docker signs every repository with it.
docker_pin() {
  local k=$1
  if [[ " $DOCKER_EXTRA_SUITES " != *" $OS_SUITE "* ]]; then printf '%s' "${M[$k]}"; return 0; fi
  case $k in
    docker_key_url|docker_repo_url)
      if [ "$OS_FAMILY" = debian ]; then printf '%s' "${M[docker_debian_${k#docker_}]}"; else printf '%s' "${M[$k]}"; fi ;;
    docker_key_fpr) printf '%s' "${M[$k]}" ;;
    docker_suite) printf '%s' "$OS_SUITE" ;;
    docker_*) printf '%s' "${M[docker_${OS_SUITE}_${k#docker_}]}" ;;
    *) printf '%s' "${M[docker_${OS_SUITE}_$k]}" ;;
  esac
}
docker_wanted() {
  printf '%s\n' "containerd.io=$(docker_pin containerd_io)" "docker-buildx-plugin=$(docker_pin docker_buildx_plugin)" \
    "docker-ce-cli=$(docker_pin docker_ce_cli)" "docker-ce=$(docker_pin docker_ce)" "docker-compose-plugin=$(docker_pin docker_compose_plugin)" | LC_ALL=C sort
}
docker_installed() { dpkg-query -W -f='${Package}=${Version}\n' "${DOCKER_PKGS[@]}" 2>/dev/null | LC_ALL=C sort || true; }
# The packages not installed yet, as pkg=<the manifest's version>. One that
# is installed counts at whatever version it is: these are not held, and an
# ordinary apt upgrade moves them later, as on the Beelink; a run of this
# script never takes them back down to the pins.
docker_missing() {
  local have p
  have=$(dpkg-query -W -f='${Package} ${Status}\n' "${DOCKER_PKGS[@]}" 2>/dev/null | awk '/ install ok installed$/ {print $1}') || true
  for p in "${DOCKER_PKGS[@]}"; do
    printf '%s\n' "$have" | grep -qxF -- "$p" || printf '%s=%s\n' "$p" "$(docker_pin "${p//[-.]/_}")"
  done
}
# The groups are read whole first: under pipefail, grep -q quitting at the
# first match would fail the writer (SIGPIPE) once there is more than one.
in_group() { local g; g=$(id -nG "$SVC_USER" 2>/dev/null) || return 1; [[ " $g " == *" $1 "* ]]; }

# This machine's Debian architecture (amd64, arm64): dpkg's own answer, or,
# should dpkg not give one, the kernel's name for it translated.
deb_arch() {
  local a
  a=$(dpkg --print-architecture 2>/dev/null) || a=""
  if [ -z "$a" ]; then
    case $MACHINE_ARCH in x86_64) a=amd64 ;; aarch64) a=arm64 ;; *) a=$MACHINE_ARCH ;; esac
  fi
  printf '%s' "$a"
}

docker_sources_text() {
  cat <<EOF
Types: deb
URIs: $(docker_pin docker_repo_url)
Suites: $(docker_pin docker_suite)
Components: stable
Architectures: $(deb_arch)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
}

# docker_key_export SRC DEST: the pinned key alone, armored, from the file
# Docker serves. SRC goes into a throwaway keyring that must then hold
# exactly one primary key, with the manifest's fingerprint; DEST gets
# `gpg --export <that fingerprint>`, so no other key in a download (apt would
# trust every key in the file it is given) ever reaches /etc/apt/keyrings.
docker_key_export() {
  local src=$1 dest=$2 gh listing n fpr
  gh=$(mktemp -d) || die "can't make a temporary keyring"
  if ! GNUPGHOME=$gh gpg --batch --no-tty --quiet --import "$src" >/dev/null 2>&1; then
    rm -rf "$gh"
    die "Docker's apt key from $(docker_pin docker_key_url) is not a key gpg can read"
  fi
  # Read to the end (no early-quitting reader under pipefail).
  listing=$(GNUPGHOME=$gh gpg --batch --no-tty --with-colons --fixed-list-mode --list-keys 2>/dev/null) || listing=""
  n=$(printf '%s\n' "$listing" | awk -F: '$1=="pub" {n++} END {print n+0}')
  fpr=$(printf '%s\n' "$listing" | awk -F: '$1=="pub" {want=1; next} want && $1=="fpr" {print $10; want=0}')
  if [ "$n" = 1 ] && [ "$fpr" = "${M[docker_key_fpr]}" ]; then
    GNUPGHOME=$gh gpg --batch --no-tty --armor --export "${M[docker_key_fpr]}" >"$dest" 2>/dev/null || : >"$dest"
  fi
  if command -v gpgconf >/dev/null 2>&1; then GNUPGHOME=$gh gpgconf --kill all >/dev/null 2>&1 || true; fi
  rm -rf "$gh"
  [ "$n" = 1 ] || die "Docker's apt key file from $(docker_pin docker_key_url) holds $n primary keys; apt would trust every one, and only ${M[docker_key_fpr]} is pinned"
  [ "$fpr" = "${M[docker_key_fpr]}" ] || die "Docker's apt key has fingerprint '${fpr:-none}', the manifest pins ${M[docker_key_fpr]}"
  [ -s "$dest" ] || die "gpg exported nothing for ${M[docker_key_fpr]}"
}

inputs_docker() {
  local k
  # As this box installs them (docker_pin): on Ubuntu 26.04 the manifest's
  # own lines, so a box installed before other systems were pinned keeps
  # its marker.
  for k in docker_key_url docker_key_fpr docker_repo_url docker_suite docker_ce docker_ce_cli containerd_io docker_buildx_plugin docker_compose_plugin; do
    echo "$k=$(docker_pin "$k")"
  done
  echo "$SVC_USER"
}
check_docker() {
  [ -z "$(docker_missing)" ] && systemctl is-active --quiet docker.service && in_group docker
}
plan_docker() {
  echo "Docker's key: exactly one primary key, fingerprint ${M[docker_key_fpr]}, exported alone to /etc/apt/keyrings/docker.asc"
  docker_wanted | sed 's/^/apt-get install /; s/$/   (when not installed yet; not held)/'
}
do_docker() {
  local key missing
  # https://docs.docker.com/engine/install/ubuntu/ (and .../debian/)
  # "Install using the apt repository" (deb822 docker.sources), with the
  # key checked against the manifest before apt trusts it.
  key=$TMP_DIR/docker-download.asc
  if kit; then
    # The file Docker serves at docker_key_url, as the kit carries it:
    # held to the manifest's fingerprint exactly as a download is.
    kit_py copy "apt/$(deb_arch)/docker/gpg" "$key" || die "offline kit: Docker's apt key (apt/$(deb_arch)/docker/gpg) can't be copied off the stick"
  else
    curl -fsSL --retry 3 -o "$key" "$(docker_pin docker_key_url)" || die "could not download Docker's apt key from $(docker_pin docker_key_url)"
  fi
  docker_key_export "$key" "$TMP_DIR/docker.asc"
  write_if_changed "$APT_KEYRING" 0644 <"$TMP_DIR/docker.asc" || true
  write_if_changed "$APT_SOURCE" 0644 < <(docker_sources_text) || true
  missing=$(docker_missing)
  if [ -n "$missing" ]; then
    apt_get update
    # The manifest's versions for a first install. Not held (apt-mark): on
    # the Beelink docker-ce moves with apt upgrade like any package, and so
    # it does here.
    # shellcheck disable=SC2086
    if kit; then
      apt_get install -y $missing \
        || die "installing Docker $(docker_pin docker_ce) from the offline kit failed (the lines above say why): the kit lacks a package; make the kit again"
    else
      apt_get install -y $missing
    fi
    [ -z "$(docker_missing)" ] || die "docker packages missing after the install: $(docker_missing | tr '\n' ' ')"
  fi
  log "docker packages: $(docker_installed | tr '\n' ' ')"
  systemctl enable --now containerd.service docker.service
  if ! in_group docker; then
    usermod -aG docker "$SVC_USER"
    log "added $SVC_USER to the docker group (root-equivalent: docs/LINUX_HOST.md, Install)"
  fi
  as_svc docker info >/dev/null || die "$SVC_USER cannot use docker"
  STEP_DONE_MSG="Docker $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo installed)"
}

# ─── vm-guard ────────────────────────────────────────────────────────────

# A VM whose host shares its own loopback with it (Lima's user-mode network:
# host.lima.internal, 192.168.5.2, is the Mac's 127.0.0.1, "including
# services that listen only on the host's 127.0.0.1") can reach every
# service the household runs on the host for itself. --vm-guard CIDR fences
# that network off for this machine and its containers (output, and forward
# for Docker's): replies to connections the host opened (limactl shell, the
# port forwards) pass, as do the Ollama at --ollama-url and DNS at
# --vm-guard-dns; anything else to CIDR is dropped. Measured on the lent Mac
# in mac-installer Phase 0 (spike S4): Ollama, DNS, limactl shell and the
# forwards kept working, a throwaway listener on the Mac's loopback was cut
# off. The table is Domovoi's alone (inet domovoi_vm_guard): Docker's own
# rules and anyone else's are never touched. It is loaded from a file by a
# oneshot unit at every boot, before Docker and the services.
VM_GUARD_TABLE=domovoi_vm_guard

# --host-stt-url's port (the option always names one).
host_stt_port() { [[ $HOST_STT_URL =~ :([0-9]+)$ ]] && printf '%s' "${BASH_REMATCH[1]}"; }

# host_stt_ip: the IPv4 address --host-stt-url's host is (the literal, else
# what this machine resolves the name to), or nothing.
host_stt_ip() {
  local host ip
  host=$(url_host "$HOST_STT_URL") || return 0
  if valid_ipv4 "$host"; then printf '%s' "$host"; return 0; fi
  ip=$(getent ahostsv4 "$host" 2>/dev/null | awk 'NR == 1 {print $1}') || ip=""
  if [ -n "$ip" ] && valid_ipv4 "$ip"; then printf '%s' "$ip"; fi
}

# The Ollama's port in --ollama-url (its scheme's default when it names none).
ollama_url_port() {
  if [[ $OLLAMA_API =~ ^https?://[^/:@]+:([0-9]+) ]]; then printf '%s' "${BASH_REMATCH[1]}"
  elif [[ $OLLAMA_API == https://* ]]; then printf 443
  else printf 80; fi
}

# vm_guard_rules IP PORT [STT_IP STT_PORT]: the speech service's accept goes
# in the output chain only (vm_guard_text passes it there alone).
vm_guard_rules() {
  local ip=$1 port=$2 d
  printf '\t\tct state established,related accept\n'
  printf '\t\tip daddr %s tcp dport %s accept\n' "$ip" "$port"
  if [ -n "${3:-}" ]; then printf '\t\tip daddr %s tcp dport %s accept\n' "$3" "$4"; fi
  for d in ${VM_GUARD_DNS[@]+"${VM_GUARD_DNS[@]}"}; do
    printf '\t\tip daddr %s udp dport 53 accept\n' "$d"
    printf '\t\tip daddr %s tcp dport 53 accept\n' "$d"
  done
  printf '\t\tip daddr %s drop\n' "$VM_GUARD_NET"
}

# vm_guard_text IP PORT [STT_IP STT_PORT]: the ruleset file. "table; delete
# table; table {...}" replaces the table whole on every load, and only it.
# Without the speech service the text is what it always was.
vm_guard_text() {
  local lan stt_note=""
  [ -z "${3:-}" ] || stt_note=$'\n'"# This machine itself (not its containers) also reaches the speech service at $3:$4."
  lan=$(vm_guard_lan_chain)
  [ -z "$lan" ] || lan+=$'\n'
  cat <<EOF
#!/usr/sbin/nft -f
# Written by Domovoi's provision.sh --vm-guard (docs/LINUX_HOST.md, "ARM
# and VMs"). Loaded at boot by $VM_GUARD_UNIT. This machine and its
# containers reach $VM_GUARD_NET, the host's side of the VM network, only
# for its Ollama and DNS.${stt_note}
table inet $VM_GUARD_TABLE
delete table inet $VM_GUARD_TABLE
table inet $VM_GUARD_TABLE {
	chain output {
		type filter hook output priority filter; policy accept;
$(vm_guard_rules "$1" "$2" "${3:-}" "${4:-}")
	}
	chain forward {
		type filter hook forward priority filter; policy accept;
$(vm_guard_rules "$1" "$2")
	}
${lan}}
EOF
}

# With --vm-guard-lan: the household's way in. A prerouting filter (after
# conntrack, before Docker's DNAT, so a published container port is seen as
# the port the client asked for) on that interface only: replies, ICMP,
# DHCP and the host's own SSH pass; new TCP connections only to the LAN
# ports; anything else that arrives there is dropped. Nothing (not even a
# blank line) without the option, so a guard without it is unchanged.
vm_guard_lan_chain() {
  [ -n "$VM_GUARD_LAN_IF" ] || return 0
  cat <<EOF
	chain lan_in {
		type filter hook prerouting priority -150; policy accept;
		iifname != "$VM_GUARD_LAN_IF" accept
		ct state established,related accept
		meta l4proto { icmp, ipv6-icmp } accept
		udp dport { 68, 546 } accept
		tcp dport 22 accept
		tcp dport { $VM_GUARD_LAN_PORTS } accept
		drop
	}
EOF
}

vm_guard_unit_text() {
  cat <<EOF
[Unit]
Description=Domovoi: what this VM may reach on its host (provision.sh --vm-guard)
DefaultDependencies=no
After=local-fs.target
Wants=network-pre.target
Before=network-pre.target docker.service domovoi-db.service domovoi-core.service domovoi-web.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/domovoi/vm-guard.nft

[Install]
WantedBy=sysinit.target
EOF
}

skip_vm_guard() {
  if [ -n "$VM_GUARD_NET" ]; then return 1; fi
  if [ -f "$VM_GUARD_FILE" ]; then
    echo "no --vm-guard (the guard an earlier run installed stays: $VM_GUARD_UNIT)"
  else
    echo "no --vm-guard: not a VM that shares its host's loopback"
  fi
  return 0
}
# The speech service's two arguments for vm_guard_text, or none.
vm_guard_stt_args() {
  [ -n "$HOST_STT_URL" ] || return 0
  local sip
  sip=$(host_stt_ip)
  printf '%s %s' "${sip:-unresolved}" "$(host_stt_port)"
}
inputs_vm_guard() {
  local ip
  ip=$(ollama_host_ip)
  # shellcheck disable=SC2046 # two words or none
  vm_guard_text "${ip:-unresolved}" "$(ollama_url_port)" $(vm_guard_stt_args)
  vm_guard_unit_text
}
check_vm_guard() {
  local ip
  ip=$(ollama_host_ip)
  # shellcheck disable=SC2046 # two words or none
  [ -n "$ip" ] && vm_guard_text "$ip" "$(ollama_url_port)" $(vm_guard_stt_args) | cmp -s - "$VM_GUARD_FILE" \
    && vm_guard_unit_text | cmp -s - "$UNIT_DIR/$VM_GUARD_UNIT" \
    && systemctl is-enabled --quiet "$VM_GUARD_UNIT" >/dev/null 2>&1 \
    && nft list table inet "$VM_GUARD_TABLE" >/dev/null 2>&1
}
plan_vm_guard() {
  local ip
  ip=$(ollama_host_ip)
  echo "/etc/domovoi/vm-guard.nft (table inet $VM_GUARD_TABLE), output and forward:"
  vm_guard_rules "${ip:-<the address of the --ollama-url host>}" "$(ollama_url_port)" | sed 's/^\t\t/  /'
  [ -z "$HOST_STT_URL" ] || echo "output only (not containers): also the speech service at --host-stt-url, port $(host_stt_port)"
  if [ -n "$VM_GUARD_LAN_IF" ]; then
    echo "and new connections arriving on $VM_GUARD_LAN_IF (the host's redirect from its LAN) reach only TCP $VM_GUARD_LAN_PORTS"
  fi
  echo "$VM_GUARD_UNIT loads it at every boot, before Docker and the services; nft -f loads it now"
}
do_vm_guard() {
  local ip port
  ollama_host_ip >/dev/null
  ip=$OLLAMA_HOST_IP
  [ -n "$ip" ] || die "--vm-guard lets this machine reach the Ollama at --ollama-url by address, and $OLLAMA_HOST_IP_WHY"
  port=$(ollama_url_port)
  if [ "${#VM_GUARD_DNS[@]}" = 0 ]; then
    warn "--vm-guard without --vm-guard-dns: no DNS server in $VM_GUARD_NET stays reachable (Lima's is 192.168.5.3)"
  fi
  if ! command -v nft >/dev/null 2>&1; then
    log "installing nftables (the nft program loads the guard)"
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nftables || die "apt-get install nftables failed"
  fi
  local sip=""
  if [ -n "$HOST_STT_URL" ]; then
    sip=$(host_stt_ip)
    [ -n "$sip" ] || die "--vm-guard lets this machine reach the speech service at --host-stt-url by address, and this machine can't resolve $(url_host "$HOST_STT_URL") to an IPv4 address"
  fi
  # shellcheck disable=SC2086 # two words or none
  write_if_changed "$VM_GUARD_FILE" 0644 < <(vm_guard_text "$ip" "$port" ${sip:+$sip $(host_stt_port)}) || true
  write_if_changed "$UNIT_DIR/$VM_GUARD_UNIT" 0644 < <(vm_guard_unit_text) || true
  nft -f "$VM_GUARD_FILE" || die "nft -f /etc/domovoi/vm-guard.nft failed"
  nft list table inet "$VM_GUARD_TABLE" >/dev/null 2>&1 || die "nft loaded /etc/domovoi/vm-guard.nft, but lists no table inet $VM_GUARD_TABLE"
  systemctl daemon-reload
  systemctl enable --quiet "$VM_GUARD_UNIT"
  systemctl start "$VM_GUARD_UNIT" || die "systemctl start $VM_GUARD_UNIT failed"
  log "this machine reaches $VM_GUARD_NET only at $ip:$port (Ollama)${VM_GUARD_DNS[*]:+ and port 53 at ${VM_GUARD_DNS[*]}}"
  [ -z "$VM_GUARD_LAN_IF" ] || log "new connections on $VM_GUARD_LAN_IF reach only TCP $VM_GUARD_LAN_PORTS"
  [ -z "$sip" ] || log "this machine (not its containers) also reaches the speech service at $sip:$(host_stt_port)"
  STEP_DONE_MSG="The host's own services are fenced off (Ollama and DNS stay)"
}

# ─── gpu-runtime ─────────────────────────────────────────────────────────

# Docker's way to an NVIDIA GPU (the NVIDIA Container Toolkit), by the
# helper the update unit runs too: scripts/linux/gpu-runtime.sh says when a
# GPU counts as visible, what it installs (never a driver: on WSL it is
# Windows', on bare metal the administrator's) and how it restarts Docker.
# Skipped where none is visible, so a CPU-only box (the Beelink) gets
# nothing. Run from the verified copy, as os-jobs.sh is, with the manifest
# the commit pins.
#
# The internet answer is not passed: like every other step here (Docker,
# the models, the images), the install downloads what the box needs, under
# never too; never only governs what the box does by itself afterwards, and
# the update unit passes it.
#
# A Docker restart stops every container for a moment and, through
# Requires=docker.service, restarts domovoi-db (and with it a running
# domovoi-core) when they run: on a first install nothing runs yet; on a
# re-run the start step then waits for the core's health as usual.
#
# A helper that fails or refuses (a key that isn't the pinned one, apt
# that would bring a driver, Docker that won't start with the runtime) is a
# warning, not the end of the install: wake-word training is optional and
# then runs on the CPU, nothing was installed or daemon.json is back as it
# was. The helper records the failure, and the update unit
# (apply-update.sh) tries again a day later, or at once when the
# dashboard's "Check the GPU and trainer again" asks. A provision run is
# asked for, so it always tries (--force, in the step's check too): the
# step runs again on the next provision run while the runtime is missing,
# whatever the record says.
gpu_runtime_script() { src_file scripts/linux/gpu-runtime.sh; }
# The helper to ask: the verified copy's, or in a dry run before the clone
# the one beside this script.
gpu_runtime_helper() {
  if [ -f "$(gpu_runtime_script)" ]; then gpu_runtime_script
  elif dry && [ -f "$SCRIPT_DIR/gpu-runtime.sh" ]; then printf '%s' "$SCRIPT_DIR/gpu-runtime.sh"
  else return 1
  fi
}
gpu_runtime() {
  local h
  h=$(gpu_runtime_helper) || return 1
  bash "$h" --wsl "$([ "$WSL" = 1 ] && echo yes || echo no)" "$@"
}
skip_gpu_runtime() {
  local v out
  v=$(update_default DOMOVOI_MANAGE_GPU_RUNTIME)
  case ${v,,} in
    0|false|no|off) echo "DOMOVOI_MANAGE_GPU_RUNTIME=$v in /etc/default/domovoi-update: Docker's GPU runtime is left to the administrator"; return 0 ;;
  esac
  # NVIDIA's packages are not on an offline kit yet (they come from
  # NVIDIA's own repository): wake-word training runs on the CPU until an
  # update with internet sets the runtime up.
  if kit; then echo "an offline kit carries no GPU runtime for containers yet: wake-word training uses the CPU (an update with internet adds it)"; return 0; fi
  if ! gpu_runtime_helper >/dev/null; then
    # A dry run before the clone with no copy beside this script: planned.
    if dry; then return 1; fi
    echo "this checkout has no scripts/linux/gpu-runtime.sh"
    return 0
  fi
  if out=$(gpu_runtime --detect 2>&1); then return 1; fi
  printf '%s\n' "$out" | sed -n 's/^gpu-runtime: //p' | tail -n 1
}
inputs_gpu_runtime() {
  local k
  for k in nvidia_key_url nvidia_key_fpr nvidia_repo_url nvidia_container_toolkit nvidia_container_toolkit_base \
      libnvidia_container_tools libnvidia_container1; do
    echo "$k=${M[$k]}"
  done
  echo "wsl=$WSL"
  file_sig "$(gpu_runtime_script)"
}
# --force: a recorded failure is no "nothing to do" here.
check_gpu_runtime() { gpu_runtime --check --force --manifest "$MANIFEST_FILE" >/dev/null 2>&1; }
plan_gpu_runtime() {
  echo "NVIDIA's key: exactly one primary key, fingerprint ${M[nvidia_key_fpr]}, exported alone to /etc/apt/keyrings/nvidia-container-toolkit.asc"
  echo "/etc/apt/sources.list.d/nvidia-container-toolkit.sources: ${M[nvidia_repo_url]} /"
  echo "apt-get install --no-install-recommends nvidia-container-toolkit=${M[nvidia_container_toolkit]} nvidia-container-toolkit-base=${M[nvidia_container_toolkit_base]} libnvidia-container-tools=${M[libnvidia_container_tools]} libnvidia-container1=${M[libnvidia_container1]}   (when not installed yet; not held; refused if apt would bring a driver)"
  echo "nvidia-ctk runtime configure --runtime=docker, then restart Docker when that changed /etc/docker/daemon.json"
}
do_gpu_runtime() {
  local out=$TMP_DIR/gpu-runtime.out rc summary
  [ -f "$(gpu_runtime_script)" ] || die "the checkout has no scripts/linux/gpu-runtime.sh"
  # Its lines go to the log as they come; its summary (the last line) is
  # this step's message, or the reason it stopped.
  { rc=0; gpu_runtime --force --manifest "$MANIFEST_FILE" || rc=$?; echo "$rc" >"$out.rc"; } 2>&1 | tee "$out"
  rc=$(cat "$out.rc" 2>/dev/null || echo 1)
  summary=$(sed -n 's/^gpu-runtime: //p' "$out" | tail -n 1)
  if [ "$rc" != 0 ]; then
    warn "Docker's GPU runtime is not set up (scripts/linux/gpu-runtime.sh: ${summary:-stopped, exit $rc}); wake-word training uses the CPU until a run of this script or an update sets it up"
    STEP_DONE_MSG="GPU for containers not set up: ${summary:-the helper stopped (exit $rc)}"
    return 0
  fi
  summary=${summary:-Docker can use the GPU}
  STEP_DONE_MSG=${summary^}
}

# ─── venv ────────────────────────────────────────────────────────────────

# No reader that quits early in these pipes: under pipefail the writer's
# SIGPIPE would fail the whole substitution.
lock_python() {
  as_svc sed -n '/^# This file is autogenerated by pip-compile with Python [0-9]/{s/^# This file is autogenerated by pip-compile with Python \([0-9][0-9]*\.[0-9][0-9]*\).*/\1/p;q}' "$CHECKOUT/$LOCK_NAME"
}
system_python() { python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null; }

# lock_stanzas NAME...: the lock's requirement lines (name==version and
# every --hash) for those packages and everything they need, found through
# pip-compile's "# via" lines to a fixed point (wheel needs packaging, for
# one). Read as the service user: the checkout is that user's, and root
# never opens a path in it that the user could point elsewhere.
LOCK_CLOSURE_AWK='
function flush() { if (cur != "") { body[cur] = buf; vias[cur] = via } cur = "" }
/^[A-Za-z0-9]/ {
  flush()
  cur = tolower($1); sub(/[=<>!~;\[ ].*/, "", cur)
  buf = $0 "\n"; via = " "; invia = 0
  next
}
cur != "" && /^[ \t]+--hash/ { buf = buf $0 "\n"; next }
cur != "" && /^[ \t]+# via/ {
  invia = 1
  rest = $0; sub(/^[ \t]+# via[ \t]*/, "", rest)
  if (rest != "") { sub(/[ \t].*/, "", rest); via = via tolower(rest) " " }
  next
}
cur != "" && invia && /^[ \t]+#[ \t]+[^ \t]/ {
  v = $0; sub(/^[ \t]+#[ \t]+/, "", v); sub(/[ \t\[].*/, "", v)
  via = via tolower(v) " "
  next
}
/^#/ || /^[ \t]*$/ { flush(); next }
END {
  flush()
  n = split(roots, r, " ")
  for (i = 1; i <= n; i++) sel[tolower(r[i])] = 1
  changed = 1
  while (changed) {
    changed = 0
    for (p in vias) {
      if (p in sel) continue
      for (s in sel) if (index(vias[p], " " s " ")) { sel[p] = 1; changed = 1; break }
    }
  }
  for (p in sel) if (p in body) printf "%s", body[p]
}'
lock_stanzas() { as_svc awk -v roots="$*" "$LOCK_CLOSURE_AWK" "$CHECKOUT/$LOCK_NAME"; }

# --progress-bar is an install option, not a global one: it goes in the
# environment (PIP_PROGRESS_BAR, set by as_svc) so it can't land in front
# of the subcommand, where pip refuses it.
pip_svc() { svc_py -m pip --disable-pip-version-check --no-input "$@"; }

# The Python the venv is built from (owner decision 2026-11-15): this box's
# python3 when it is the Python the lock is for (Ubuntu 26.04's 3.14), as
# always; otherwise (Debian 13's 3.13, Ubuntu 24.04's 3.12) the CPython the
# manifest pins, which scripts/linux/python-runtime.sh installs under
# /usr/local/lib/domovoi-python, both downloads checked against their
# SHA-256. The venv then names that interpreter (pyvenv.cfg's home) and
# everything after it (the units, the update unit's re-sync) runs the
# venv's python as on Ubuntu. A new pin moves the venv to the new
# interpreter in place (venv_move); the old one stays where it was (the
# update unit removes builds no venv needs after a successful update).
python_runtime_script() { src_file scripts/linux/python-runtime.sh; }
python_runtime() { bash "$(python_runtime_script)" --manifest "$MANIFEST_FILE" "$@"; }
needs_own_python() {
  local want have
  want=$(lock_python 2>/dev/null) || want=""
  have=$(system_python) || have=""
  [ -n "$want" ] && [ "$want" != "$have" ]
}
# The folder of the interpreter the venv runs on (pyvenv.cfg's home), read
# as the service user, whose file it is.
venv_home() { as_svc sed -n 's/^home[[:space:]]*=[[:space:]]*//p' "$CHECKOUT/.venv/pyvenv.cfg" 2>/dev/null | tail -n 1 | tr -d '\r'; }
venv_on_own_python() {
  local py
  py=$(python_runtime --path 2>/dev/null) || return 1
  [ "$(venv_home)" = "$(dirname "$py")" ] && python_runtime --check >/dev/null 2>&1
}
inputs_venv() {
  file_sig "$CHECKOUT/$LOCK_NAME"
  file_sig "$CHECKOUT/$NODEPS_LOCK_NAME"
  file_sig "$CHECKOUT/pyproject.toml"
  system_python
  echo "$CHECKOUT $SVC_USER"
  # Only where the venv runs on the pinned CPython: a box on its own
  # python3 (Ubuntu 26.04) keeps its marker.
  if needs_own_python; then
    echo "cpython ${M[python_version]}+${M[python_build]} ${M[python_sha256]} uv ${M[uv_version]} ${M[uv_sha256]}"
    file_sig "$(python_runtime_script)"
  fi
}
check_venv() {
  [ -x "$VENV_PY" ] && svc_py -c 'import domovoi.config, fastapi; from domovoi.clients.whisper import import_faster_whisper; import_faster_whisper()' >/dev/null 2>&1 \
    && { ! needs_own_python || venv_on_own_python; }
}
plan_venv() {
  echo "venv $CHECKOUT/.venv; pip install --require-hashes from $LOCK_NAME and $NODEPS_LOCK_NAME (four installs, docs/LINUX_HOST.md Install)"
  local pv=${M[python_version]:-?} pb=${M[python_build]:-?} uv=${M[uv_version]:-?}
  echo "its Python: this box's python3 when it is the lock's (3.14), else CPython $pv from python-build-standalone $pb via uv $uv (scripts/linux/python-runtime.sh: both downloads checked against their SHA-256) in /usr/local/lib/domovoi-python"
}

# venv_move PY: the venv onto the interpreter PY, in place (the same
# minor version: every installed package stays as it is). python -m venv
# --upgrade rewrites pyvenv.cfg and makes bin/'s interpreter link, but
# leaves a link that is already there alone, so the one naming the old
# interpreter by its absolute path goes first. As the service user, whose
# venv it is. A core or dashboard still running keeps the old interpreter
# (its folder stays) until the start step restarts them.
venv_move() {
  local py=$1 from
  from=$(venv_home)
  as_svc find "$CHECKOUT/.venv/bin" -maxdepth 1 -type l -lname '/*' -delete || die "could not remove the old interpreter's link from $CHECKOUT/.venv/bin"
  (cd "$CHECKOUT" && as_svc "$py" -m venv --upgrade .venv) || die "$py -m venv --upgrade .venv failed: $CHECKOUT/.venv has no interpreter link now; run this again"
  log "moved the venv from ${from:-an unknown interpreter} to $(dirname "$py") (python -m venv --upgrade)"
}

PY_IMPORT_CHECK='#provision:import-check
import importlib, sys
mods = ["fastapi", "uvicorn", "sqlalchemy", "asyncpg", "pydantic_settings", "ollama",
        "argon2", "PIL", "psutil", "httpx", "ctranslate2",
        "onnxruntime", "domovoi.phonemizer", "acoustid",
        "feedparser", "scipy", "domovoi.config",
        "domovoi.clients.whisper", "domovoi.clients.speaker_encoder"]
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append("%s: %s" % (m, e))
# faster-whisper, without PyAV. (The voice ID speaker model is a file the
# piper step fetches, not a package.)
try:
    from domovoi.clients.whisper import import_faster_whisper
    import_faster_whisper().WhisperModel
except Exception as e:
    bad.append("faster_whisper: %s" % e)
if bad:
    print("import failures:\n  " + "\n  ".join(bad))
    sys.exit(1)
print("imports OK: %d modules" % len(mods))'

do_venv() {
  local want have tools reqs py=python3 pyout
  [ -f "$CHECKOUT/$LOCK_NAME" ] || die "the checkout has no $LOCK_NAME"
  want=$(lock_python)
  have=$(system_python) || have=""
  [ -n "$want" ] || die "$LOCK_NAME does not say which Python it was compiled for"
  if [ "$want" != "$have" ]; then
    # Every package is installed hash-checked from the lock, which is for
    # one Python: the manifest's CPython has to be that one.
    [ "${M[python_version]%.*}" = "$want" ] \
      || die "$LOCK_NAME is for Python $want, this box's python3 is ${have:-missing}, and the CPython provision-manifest.conf pins is ${M[python_version]}, not a $want either"
    # The pinned CPython (and uv) are x86_64 builds: an ARM box needs the
    # lock's Python as its own python3 (Ubuntu 26.04, as a Mac's VM runs).
    [ "$MACHINE_ARCH" = x86_64 ]       || die "$LOCK_NAME is for Python $want and this box's python3 is ${have:-missing}; the CPython provision-manifest.conf pins is x86_64's, so on $MACHINE_ARCH install on Ubuntu 26.04 (its python3 is $want)"
    [ -f "$(python_runtime_script)" ] || die "the checkout has no scripts/linux/python-runtime.sh"
    no_net "the CPython download for the venv (scripts/linux/python-runtime.sh)"
    log "$LOCK_NAME is for Python $want and this box's python3 is ${have:-missing}: the venv runs on CPython ${M[python_version]} (python-build-standalone ${M[python_build]}), installed by scripts/linux/python-runtime.sh"
    emit_frac 20 "Installing Python ${M[python_version]}"
    local -a keep=()
    if [ "$KEEP_DOWNLOADS" = 1 ]; then keep=(--keep-downloads); fi
    pyout=$(python_runtime --cache "$CACHE_DIR" "${keep[@]}") || die "scripts/linux/python-runtime.sh could not install CPython ${M[python_version]} (the lines above say why)"
    py=$(printf '%s\n' "$pyout" | tail -n 1)
    [[ $py == /* ]] && [ -x "$py" ] || die "scripts/linux/python-runtime.sh named no interpreter (it said: ${pyout:-nothing})"
  fi
  if [ ! -x "$VENV_PY" ]; then
    (cd "$CHECKOUT" && as_svc "$py" -m venv .venv) || die "$py -m venv failed"
    log "created $CHECKOUT/.venv"
  elif [ "$py" != python3 ] && [ "$(venv_home)" != "$(dirname "$py")" ]; then
    venv_move "$py"
  fi
  # docs/LINUX_HOST.md "Install from the hash-pinned lock": the build tools
  # from the lock, every pin (sdist-only ones built with those tools), the
  # no-deps lock's packages without their dependencies, then Domovoi itself
  # and nothing else. The build tools go in as their own
  # stanzas of the lock (name==version and every --hash) in a requirements
  # file: the pip that Ubuntu 26.04's venv ships (25.1) takes no hashes
  # from a constraints file, so "-c <lock> setuptools wheel" is refused
  # there. The file is root's, in root's cache directory, readable by the
  # service user (who can't open a root pipe as /dev/stdin).
  # Kit mode: the kit's wheels (and the few sdists the lock has no wheel
  # for), copied off the stick where the service user can read them; pip
  # takes nothing from an index, and every file still has to match the
  # lock's hashes.
  local -a from=()
  if kit; then
    emit_frac 30 "Copying the Python packages off the offline kit"
    local wheels p
    wheels=$KIT_STAGE/python/cp314-$MACHINE_ARCH
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      kit_stage "$p" >/dev/null
    done < <(kit_py list "python/cp314-$MACHINE_ARCH/")
    [ -d "$wheels" ] || die "offline kit: no Python packages for $MACHINE_ARCH (python/cp314-$MACHINE_ARCH): make the kit again"
    from=(--no-index --find-links "$wheels")
  fi
  emit_frac 50 "Installing build tools"
  tools=$(lock_stanzas setuptools wheel) || tools=""
  printf '%s\n' "$tools" | grep -q '^setuptools==' && printf '%s\n' "$tools" | grep -q '^wheel==' \
    && [[ $tools == *--hash=sha256:* ]] \
    || die "$LOCK_NAME has no hash-pinned setuptools and wheel to build with"
  log "build tools from the lock: $(printf '%s\n' "$tools" | sed -n 's/^\([A-Za-z0-9._-]*==[^ ]*\).*/\1/p' | tr '\n' ' ')"
  install -d -m 0755 "$CACHE_DIR"
  reqs=$(mktemp "$CACHE_DIR/build-tools.XXXXXX")
  printf '%s\n' "$tools" >"$reqs"
  chmod 0644 "$reqs"
  if ! pip_svc install ${from[@]+"${from[@]}"} --require-hashes -r "$reqs"; then
    rm -f "$reqs"
    die "pip install of the build tools from $LOCK_NAME failed"
  fi
  rm -f "$reqs"
  emit_frac 100 "Installing the locked packages (Whisper, ONNX Runtime, ...)"
  pip_svc install ${from[@]+"${from[@]}"} --require-hashes --no-build-isolation -r "$LOCK_NAME" || die "pip install -r $LOCK_NAME failed"
  # faster-whisper, pinned and hashed, without what it declares (PyAV:
  # requirements-no-deps.in).
  [ -f "$CHECKOUT/$NODEPS_LOCK_NAME" ] || die "the checkout has no $NODEPS_LOCK_NAME"
  pip_svc install ${from[@]+"${from[@]}"} --require-hashes --no-deps -r "$NODEPS_LOCK_NAME" || die "pip install --no-deps -r $NODEPS_LOCK_NAME failed"
  emit_frac 900 "Installing Domovoi"
  pip_svc install ${from[@]+"${from[@]}"} --no-deps --no-build-isolation -e . || die "pip install -e . failed"
  kit_stage_clear
  svc_py -c "$PY_IMPORT_CHECK" || die "the venv does not import what the services need"
  STEP_DONE_MSG="Python packages installed"
}

# ─── env ─────────────────────────────────────────────────────────────────

# The host part of an http(s) URL, or nothing.
url_host() { [[ $1 =~ ^https?://([^/:@]+)(:[0-9]+)?(/.*)?$ ]] && printf '%s' "${BASH_REMATCH[1]}"; }

# ollama_host_ip: the IPv4 address --ollama-url's host is, or nothing: the
# literal itself, else the first IPv4 address this machine resolves the
# name to (getent ahostsv4: /etc/hosts first, where Lima writes
# host.lima.internal). OLLAMA_HOST_IP_WHY says why there is none.
OLLAMA_HOST_IP_WHY=""
OLLAMA_HOST_IP=""
ollama_host_ip() {
  local host ip
  OLLAMA_HOST_IP_WHY=""
  OLLAMA_HOST_IP=""
  host=$(url_host "$OLLAMA_API") || host=""
  if [ -z "$host" ]; then OLLAMA_HOST_IP_WHY="$OLLAMA_API has no host name this script reads"; return 0; fi
  if valid_ipv4 "$host"; then OLLAMA_HOST_IP=$host; printf '%s' "$host"; return 0; fi
  ip=$(getent ahostsv4 "$host" 2>/dev/null | awk 'NR == 1 {print $1}') || ip=""
  if [ -n "$ip" ] && valid_ipv4 "$ip"; then OLLAMA_HOST_IP=$ip; printf '%s' "$ip"; return 0; fi
  OLLAMA_HOST_IP_WHY="this machine can't resolve $host to an IPv4 address"
}

# container_ollama_url: --ollama-url as a container on this machine reaches
# it, with the /v1 Letta's OLLAMA_BASE_URL needs. A container resolves names
# through Docker's DNS, which knows nothing of this machine's /etc/hosts
# (inside a Mac host's Lima VM, host.lima.internal is in there alone), so
# the host goes in by its IPv4 address. A loopback address is the container
# itself in there: host.docker.internal instead (compose maps that name to
# the Docker host, this machine). A name this machine can't resolve stays as
# it is (with a warning at the env step).
container_ollama_url() {
  local host ip
  host=$(url_host "$OLLAMA_API") || host=""
  ip=$(ollama_host_ip)
  case $ip in
    "") ip=$host ;;
    127.*) ip=host.docker.internal ;;
  esac
  if [ -z "$host" ] || [ -z "$ip" ]; then printf '%s/v1' "$OLLAMA_API"; return 0; fi
  printf '%s/v1' "${OLLAMA_API/:\/\/$host/://$ip}"
}

# KEY=VALUE lines for domovoi/.env (windows-installer PLAN.md 4.9; names
# from domovoi/config.py).
env_keys() {
  local name key
  echo "WHISPER_MODEL=${M[whisper_model]}"
  echo "WHISPER_DEVICE=cpu"
  echo "WHISPER_COMPUTE_TYPE=int8"
  # The IPv4 literal: Ollama listens on 127.0.0.1 only, and "localhost"
  # would try ::1 first.
  echo "OLLAMA_URL=$OLLAMA_API"
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then
    # An outside Ollama (the Mac host's): how long it keeps the models
    # loaded, by tier (EXTERNAL_KEEP_ALIVE_*), and the URL Letta's container
    # reaches it at (container_ollama_url). Without --ollama-url neither is
    # written: the core's and compose's defaults hold, as before.
    if [ "$TIER_EFF" = floor ]; then echo "OLLAMA_KEEP_ALIVE=$EXTERNAL_KEEP_ALIVE_FLOOR"
    else echo "OLLAMA_KEEP_ALIVE=$EXTERNAL_KEEP_ALIVE_STANDARD"; fi
    echo "LETTA_OLLAMA_BASE_URL=$(container_ollama_url)"
  fi
  if [ -n "$HOST_STT_URL" ]; then
    echo "WHISPER_REMOTE_URL=$HOST_STT_URL"
    echo "WHISPER_REMOTE_MODEL=$HOST_STT_MODEL"
    if [ "$HOST_STT_SHARES_GPU" = 1 ]; then echo "WHISPER_REMOTE_SHARES_GPU=true"
    else echo "WHISPER_REMOTE_SHARES_GPU=false"; fi
  fi
  echo "OLLAMA_MODEL=$(tier_qa)"
  echo "OLLAMA_TOOL_MODEL=$(tier_tool)"
  echo "OLLAMA_TOOL_THINK=false"
  # Written whether it is pulled or not (--no-vision-model): chat then
  # names it as the one to install.
  echo "OLLAMA_VISION_MODEL=$(tier_vision)"
  # AI chat and questions, the household's answer (decide_ai).
  if [ "$AI" = no ]; then echo "AI_FEATURES=false"; elif [ "$AI_UNSETTLED" != 1 ]; then echo "AI_FEATURES=true"; fi
  # For the server's own check when Settings turns AI on (domovoi/ai_memory.py).
  if [ "$AI_ANY_MEMORY" = 1 ]; then echo "AI_ANY_MEMORY=true"; fi
  if [ "$WSL" = 1 ]; then
    # WSL sees no removable drives, so USB adoption has nothing to scan.
    echo "SATELLITE_ADOPTION_ENABLED=false"
  fi
  if [ -n "$LAN_IP" ]; then echo "MPD_HTTP_BASE=http://$LAN_IP"; fi
  for name in "${MEDIA_NAMES[@]}"; do
    key=$(media_env_key "$name")
    if [ -n "$key" ]; then echo "$key=$(media_path "$name")"; fi
  done
}
# Every key env_keys can write, whatever the options of this run: a .env
# this script creates has the template's value of each recorded as the
# script's own, so a later run with another option still replaces it.
ENV_MANAGED_KEYS=(WHISPER_MODEL WHISPER_DEVICE WHISPER_COMPUTE_TYPE WHISPER_REMOTE_URL WHISPER_REMOTE_MODEL WHISPER_REMOTE_SHARES_GPU OLLAMA_URL OLLAMA_KEEP_ALIVE LETTA_OLLAMA_BASE_URL OLLAMA_MODEL
  OLLAMA_TOOL_MODEL OLLAMA_TOOL_THINK OLLAMA_VISION_MODEL AI_FEATURES AI_ANY_MEMORY SATELLITE_ADOPTION_ENABLED MPD_HTTP_BASE
  MUSIC_DIR PICTURES_DIR DOCUMENTS_DIR AUDIOBOOKS_DIR PODCASTS_DIR VIDEOS_DIR)
# Keys a checkout older than this script may have no setting for (an older
# release installed with --ref, or stable before the release that has it):
# its core ignores them (Settings reads .env with extra="ignore"), so the
# verify step names them instead of failing.
ENV_NEWER_KEYS=(AI_FEATURES AI_ANY_MEMORY LETTA_OLLAMA_BASE_URL WHISPER_REMOTE_URL WHISPER_REMOTE_MODEL WHISPER_REMOTE_SHARES_GPU)
# The record's marker that a --ollama-url run wrote OLLAMA_KEEP_ALIVE and
# LETTA_OLLAMA_BASE_URL (left only by such a run), and the keep-alive the
# core uses without one (domovoi/config.py ollama_keep_alive).
ENV_EXTERNAL_MARK=_OLLAMA_EXTERNAL
# The same for --host-stt-url: a later run without it (a Mac package without
# the speech service) blanks WHISPER_REMOTE_URL and puts
# WHISPER_REMOTE_SHARES_GPU back to false while they still hold what this
# script wrote, so the core stops asking a service that is gone.
ENV_STT_MARK=_HOST_STT
ENV_KEEP_ALIVE_DEFAULT=24h

# What domovoi/.env assigns now to the keys in PROVISION_ENV_NAMES, as
# KEY=VALUE lines, read the way the core reads it (env_bootstrap.env_values:
# quotes stripped, the last line wins; key case ignored, as pydantic does).
PY_AI_REMEMBERED='#provision:ai-remembered
from domovoi import config_env_writer, remembered_settings
known, v = remembered_settings.switch(config_env_writer._ENV_FILE, "AI_FEATURES")
if known and v is not None:
    print("AI_REMEMBERED=%s" % v)'

PY_ENV_READ='#provision:env-read
import os
from domovoi import config_env_writer, env_bootstrap
have = {}
for k, v in env_bootstrap.env_values(config_env_writer._ENV_FILE.read_text(encoding="utf-8")).items():
    have[k.upper()] = v
for k in os.environ["PROVISION_ENV_NAMES"].split():
    if k in have:
        print("%s=%s" % (k, have[k]))'

# Write exactly the KEY=VALUE lines in PROVISION_ENV_KEYS, through the
# writer the dashboard's Settings use (the rest of the file is kept).
PY_ENV_WRITE='#provision:env-write
import os
from domovoi import config_env_writer
changes = dict(l.split("=", 1) for l in os.environ["PROVISION_ENV_KEYS"].splitlines() if l)
config_env_writer.write_env_values(changes)'

PY_ENV_VERIFY='#provision:env-verify
import os, sys
from domovoi.config import Settings
s = Settings()
newer = os.environ.get("PROVISION_ENV_NEWER", "").split()
bad = []
for l in os.environ["PROVISION_ENV_KEYS"].splitlines():
    if not l:
        continue
    k, v = l.split("=", 1)
    if k in newer and k.lower() not in type(s).model_fields:
        print("not-in-this-core %s" % k)
        continue
    got = getattr(s, k.lower())
    if str(got).lower() != v.lower():
        bad.append("%s: the core would read %r, expected %r" % (k, got, v))
if bad:
    print("\n".join(bad))
    sys.exit(1)'

inputs_env() {
  env_keys
  echo "internet=$INTERNET"
  echo "$CHECKOUT"
}
# Not done while .env lacks the AI line env_keys writes: a lost line with the
# same answer as last run leaves the step's inputs as they were.
check_env() {
  [ -f "$CHECKOUT/domovoi/.env" ] && [ ! -e "$PODCASTS_HELD" ] || return 1
  { [ "$AI" = yes ] && [ "$AI_UNSETTLED" = 1 ]; } \
    || as_svc grep -q '^[[:space:]]*AI_FEATURES[[:space:]]*=' "$CHECKOUT/domovoi/.env"
}
plan_env() {
  if [ -n "$TIER_EFF" ]; then
    echo "tier $TIER_EFF (MemTotal ${MEM_MIB} MiB)"
    env_keys
    echo "(each written only when absent or still as this script last wrote it; a value changed in Settings or by hand is kept)"
    if [ "$AI" = no ]; then echo "(AI_FEATURES=true instead with --ai-models)"
    else echo "(AI_FEATURES=false instead with --no-ai-models)"; fi
  else
    echo "(the keys depend on the pin manifest, read after the clone)"
  fi
  [ -z "$INTERNET" ] || echo "INTERNET_ACCESS=$INTERNET (a new .env only)"
}

# ─── podcasts into their Windows folder ─────────────────────────────────
#
# The first Windows installs kept podcast episodes inside the distro, in
# the core's default PODCASTS_DIR (~/.domovoi/podcasts), with no Podcasts
# folder among the media folders. Since 2026-11-11 Podcasts is one of them
# (/srv/media/podcasts), so an update has to bring the episodes along
# before PODCASTS_DIR may point there: copy, verify, and only then switch.
# Anything short of a verified copy leaves PODCASTS_DIR as it was (the
# episodes play from where they are) and the next run tries again.
#
# The copy is the service user's (the files are its own, and drvfs gives
# them to it through the mount's uid=): every regular file under SRC, by
# its path below SRC, into DST through a temporary name; a file already in
# DST at the same size counts as copied (a run stopped half-way picks up
# where it was), one at another size stops the copy (never overwritten).
# Then every file of the list is checked again in DST at its size. Prints
# "COPIED KEPT BYTES" last; a reason and status 1 on any failure. The old
# files are never deleted here: the core still runs on them until the start
# step restarts it, and may still be downloading into them. The core
# removes them itself once it runs on the new folder, each only after a
# byte-for-byte comparison with its copy (domovoi/podcast_relocate.py).
PODCASTS_COPY_SH='set -u
src=$1 dst=$2 n=0 kept=0 bytes=0
cd -- "$src" || { echo "can not read $src"; exit 1; }
list=$(mktemp) || { echo "no temporary file"; exit 1; }
trap "rm -f -- \"$list\"" EXIT
find . -type f -print0 >"$list" || { echo "can not list every file in $src"; exit 1; }
while IFS= read -r -d "" f; do
  f=${f#./}
  s=$(stat -c %s -- "$f") || { echo "can not read $src/$f"; exit 1; }
  if [ -e "$dst/$f" ] || [ -L "$dst/$f" ]; then
    if [ -f "$dst/$f" ] && [ ! -L "$dst/$f" ] && [ "$(stat -c %s -- "$dst/$f")" = "$s" ]; then kept=$((kept + 1))
    else echo "$dst/$f is already there and is not the same file"; exit 1; fi
  else
    mkdir -p -- "$(dirname -- "$dst/$f")" || { echo "can not make a folder for $f in $dst"; exit 1; }
    if ! cp --preserve=timestamps -- "$f" "$dst/$f.domovoi-copy" || ! mv -f -- "$dst/$f.domovoi-copy" "$dst/$f"; then
      rm -f -- "$dst/$f.domovoi-copy"
      echo "copying $f into $dst failed (is the drive full?)"; exit 1
    fi
    n=$((n + 1))
  fi
  bytes=$((bytes + s))
done <"$list"
while IFS= read -r -d "" f; do
  f=${f#./}
  [ -f "$dst/$f" ] && [ "$(stat -c %s -- "$dst/$f")" = "$(stat -c %s -- "$f")" ] \
    || { echo "$dst/$f is missing or not the same size after the copy"; exit 1; }
done <"$list"
echo "$n $kept $bytes"'

# move_podcasts OLD NEW: the episodes in OLD (PODCASTS_DIR as domovoi/.env
# has it now, empty: the core's default) copied into NEW (the mounted
# Podcasts folder) and checked. Status 0: PODCASTS_DIR may be NEW; 1: keep
# it as it is (said in a warning).
move_podcasts() {
  local old=$1 new=$2 out n kept bytes
  [ -n "$old" ] || old=$SVC_HOME/.domovoi/podcasts
  case $old in "~") old=$SVC_HOME ;; "~/"*) old=$SVC_HOME/${old#"~/"} ;; esac
  [ "$old" = / ] || old=${old%/}
  [ "$old" != "$new" ] || return 0
  if ! mountpoint -q "$new"; then
    warn "podcasts: $new is not connected to its Windows folder, so the episodes stay in $old (PODCASTS_DIR unchanged); the next Setup or repair tries again"
    return 1
  fi
  if ! as_svc test -w "$ROOT$new"; then
    warn "podcasts: $SVC_USER can't write to $new, so the episodes stay in $old (PODCASTS_DIR unchanged); the next Setup or repair tries again"
    return 1
  fi
  if [[ $old != /?* ]] || [ ! -d "$ROOT$old" ] || [ -z "$(find "$ROOT$old" -type f -print -quit 2>/dev/null)" ]; then
    log "podcasts: no episodes to move from ${old:-?}; PODCASTS_DIR becomes $new"
    return 0
  fi
  if ! out=$(as_svc bash -c "$PODCASTS_COPY_SH" podcasts-copy "$ROOT$old" "$ROOT$new" 2>&1); then
    warn "podcasts: copying the episodes from $old into $new failed ($(printf '%s' "$out" | tail -n 1)); they stay in $old and PODCASTS_DIR is unchanged, so Domovoi keeps playing them from there. The files already copied stay in $new; the next Setup or repair goes on from them"
    return 1
  fi
  read -r n kept bytes <<<"$(printf '%s\n' "$out" | tail -n 1)"
  log "podcasts: $((n + kept)) episode files ($bytes bytes) are in $new ($n copied now, $kept already there), each checked at its size; PODCASTS_DIR becomes $new. The old copies in $old stay until Domovoi runs on the new folder, which then removes each one that matches its copy byte for byte"
  return 0
}

# env_py SNIPPET VAR=VALUE...: one of the snippets above, as the service
# user, from the checkout.
env_py() { local py=$1; shift; (cd "$CHECKOUT" && as_svc env "$@" "$VENV_PY" -c "$py"); }

# The record of what this script last wrote, rewritten from the
# associative array named $1 (sorted, root's, 0644: model names, URLs and
# paths, no secrets).
write_env_record() {
  local -n rec=$1
  local k
  write_if_changed "$ENV_RECORD" 0644 < <(for k in "${!rec[@]}"; do printf '%s=%s\n' "$k" "${rec[$k]}"; done | LC_ALL=C sort) || true
}

do_env() {
  local envf=$CHECKOUT/domovoi/.env policy existed=0 before after line k w out
  local -A want=() have=() last=()
  local -a order=() write=() same=() kept=() others=()
  [ ! -f "$envf" ] || existed=1
  before=$(file_sig "$envf")
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then
    ollama_host_ip >/dev/null
    [ -z "$OLLAMA_HOST_IP_WHY" ] || warn "LETTA_OLLAMA_BASE_URL keeps the name in --ollama-url ($OLLAMA_HOST_IP_WHY), which a container may not resolve: chat mode's Letta may not reach Ollama"
  fi
  # A NEW .env with a random Postgres password and helper secrets, and the
  # internet answer; an existing one is never rewritten (env_bootstrap's
  # contract), and --repair only appends secrets it lacks.
  if [ "$existed" = 0 ]; then
    # Before .env-creating: router_small reads the mark once that exists.
    if card_wants_small; then : >"$ROUTER_SMALL_MARK"; else rm -f "$ROUTER_SMALL_MARK"; fi
    : >"$ENV_CREATING"
    printf 'pending\n' >"$ENV_STAMP"
  fi
  if [ -n "$INTERNET" ]; then
    svc_py -m domovoi.env_bootstrap --internet "$INTERNET" || die "python -m domovoi.env_bootstrap --internet $INTERNET failed"
  else
    svc_py -m domovoi.env_bootstrap || die "python -m domovoi.env_bootstrap failed"
  fi
  svc_py -m domovoi.env_bootstrap --repair || die "python -m domovoi.env_bootstrap --repair failed"

  while IFS= read -r line; do
    [ -n "$line" ] || continue
    k=${line%%=*}; want[$k]=${line#*=}; order+=("$k")
  done < <(env_keys)
  out=$(env_py "$PY_ENV_READ" PROVISION_ENV_NAMES="${ENV_MANAGED_KEYS[*]} ${order[*]}") || die "reading domovoi/.env failed"
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    have[${line%%=*}]=${line#*=}
  done <<<"$out"
  if [ -f "$ENV_RECORD" ]; then
    while IFS= read -r line; do
      [[ $line == ?*=* ]] || continue
      last[${line%%=*}]=${line#*=}
    done <"$ENV_RECORD"
  fi
  # A .env this script created (in this run, or in one killed before it got
  # this far) holds the template's values: the script's own to replace.
  if [ "$existed" = 0 ] || [ -f "$ENV_CREATING" ]; then
    last=()
    for k in "${ENV_MANAGED_KEYS[@]}" "${order[@]}"; do
      if [ -n "${have[$k]+x}" ]; then last[$k]=${have[$k]}; fi
    done
    write_env_record last
    rm -f "$ENV_CREATING"
  fi

  # --ollama-url dropped on a later run: the two keys it made the script
  # write go back to what a box that never had it holds, but only while
  # the record says this script wrote them (the marker below, which only a
  # --ollama-url run leaves) and the file still holds that very value; a
  # value the household set since is theirs. A box that never had the
  # option has no marker, and nothing here runs for it.
  if [ "$OLLAMA_EXTERNAL" != 1 ] && [ "${last[$ENV_EXTERNAL_MARK]-}" = 1 ]; then
    for k in OLLAMA_KEEP_ALIVE LETTA_OLLAMA_BASE_URL; do
      if [ -n "${have[$k]-}" ] && [ -n "${last[$k]+x}" ] && [ "${have[$k]}" = "${last[$k]}" ]; then
        # The core's own default for the keep-alive (blank would mean "send
        # none", Ollama's five minutes); blank for the URL (compose then
        # uses its default).
        if [ "$k" = OLLAMA_KEEP_ALIVE ]; then want[$k]=$ENV_KEEP_ALIVE_DEFAULT; else want[$k]=; fi
        order+=("$k")
      fi
    done
    unset "last[$ENV_EXTERNAL_MARK]"
  fi
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then last[$ENV_EXTERNAL_MARK]=1; fi
  if [ -z "$HOST_STT_URL" ] && [ "${last[$ENV_STT_MARK]-}" = 1 ]; then
    k=WHISPER_REMOTE_URL
    if [ -n "${have[$k]-}" ] && [ -n "${last[$k]+x}" ] && [ "${have[$k]}" = "${last[$k]}" ]; then
      want[$k]=; order+=("$k")
    fi
    # A bool: false, never blank (the core would refuse an empty bool).
    k=WHISPER_REMOTE_SHARES_GPU
    if [ "${have[$k]-}" = true ] && [ -n "${last[$k]+x}" ] && [ "${have[$k]}" = "${last[$k]}" ]; then
      want[$k]=false; order+=("$k")
    fi
    unset "last[$ENV_STT_MARK]"
  fi
  if [ -n "$HOST_STT_URL" ]; then last[$ENV_STT_MARK]=1; fi

  # Each key: written when absent or still as this script last wrote it;
  # one the household set since (Settings, or by hand) is theirs.
  for k in "${order[@]}"; do
    w=${want[$k]}
    if [ -z "${have[$k]+x}" ]; then write+=("$k")
    elif [ "${have[$k]}" = "$w" ]; then same+=("$k")
    elif [ -n "${last[$k]+x}" ] && [ "${have[$k]}" = "${last[$k]}" ]; then write+=("$k")
    else kept+=("$k")
    fi
  done
  # PODCASTS_DIR to the Windows Podcasts folder: only after the episodes
  # are copied there and checked (move_podcasts); else it is held as it is.
  # Bare metal is never moved: there --media podcasts=PATH is the folder.
  rm -f "$PODCASTS_HELD"
  if [ "$WSL" = 1 ] && [[ " ${write[*]} " == *" PODCASTS_DIR "* ]] \
      && ! move_podcasts "${have[PODCASTS_DIR]-}" "${want[PODCASTS_DIR]}"; then
    others=()
    for k in "${write[@]}"; do [ "$k" = PODCASTS_DIR ] || others+=("$k"); done
    write=("${others[@]}")
    printf 'PODCASTS_DIR=%s\n' "${want[PODCASTS_DIR]}" >"$PODCASTS_HELD"
  fi
  if [ "${#write[@]}" -gt 0 ]; then
    printf 'pending\n' >"$ENV_STAMP"
    env_py "$PY_ENV_WRITE" PROVISION_ENV_KEYS="$(for k in "${write[@]}"; do printf '%s=%s\n' "$k" "${want[$k]}"; done)" \
      || die "writing domovoi/.env failed"
    log "domovoi/.env: set ${write[*]}"
  else
    log "domovoi/.env: nothing to set"
  fi
  for k in "${write[@]}"; do last[$k]=${want[$k]}; done
  for k in "${same[@]}"; do
    # An AI answer this run took from the .env is the household's: it stays
    # theirs (a later --ai-models or --no-ai-models keeps it), not the
    # script's to replace.
    if [ "$k" = AI_FEATURES ] && [ "$AI_FROM_ENV" = 1 ]; then continue; fi
    last[$k]=${want[$k]}
  done
  write_env_record last
  for k in "${kept[@]}"; do
    warn "domovoi/.env: $k holds a value this script did not write (set in Settings, or by hand); left as it is (this run would have written ${want[$k]})"
  done
  if [ "${#write[@]}" -gt 0 ] || [ "${#same[@]}" -gt 0 ]; then
    if ! out=$(env_py "$PY_ENV_VERIFY" PROVISION_ENV_NEWER="${ENV_NEWER_KEYS[*]}" \
        PROVISION_ENV_KEYS="$(for k in "${write[@]}" "${same[@]}"; do printf '%s=%s\n' "$k" "${want[$k]}"; done)"); then
      [ -z "$out" ] || printf '%s\n' "$out"
      die "the core would not read domovoi/.env as written"
    fi
    while IFS= read -r line; do
      case $line in
        "not-in-this-core AI_FEATURES")
          if [ "$AI" = no ]; then
            warn "domovoi/.env: AI_FEATURES=false is written, but the core of this checkout has no such setting yet: chat stays on its pages until an update brings it (the AI models are still left out)"
          else
            log "domovoi/.env: AI_FEATURES written for a later core (this checkout's core has no such setting yet)"
          fi ;;
        # Read from .env by domovoi/ai_memory.py, not a setting.
        "not-in-this-core AI_ANY_MEMORY") ;;
        "not-in-this-core "*) log "domovoi/.env: ${line#not-in-this-core } written for a later core (this checkout's core has no such setting yet)" ;;
        ?*) printf '%s\n' "$line" ;;
      esac
    done <<<"$out"
  fi
  # The start step restarts core and web when this hash moves: only when
  # this script changed the file (now, or in a run killed mid-way).
  after=$(file_sig "$envf")
  if [ "$after" != "$before" ] || [ ! -f "$ENV_STAMP" ] || [ "$(cat "$ENV_STAMP")" = pending ]; then
    printf '%s\n' "$after" >"$ENV_STAMP"
  fi
  if [ -n "$INTERNET" ]; then
    policy=$(svc_py -m domovoi.egress --print-policy | tr -d '[:space:]') || policy=""
    if [ "$policy" != "$INTERNET" ]; then
      if [ "$existed" = 1 ]; then
        warn "domovoi/.env already answers the internet question with '${policy:-unanswered}'; --internet $INTERNET is not written over it (Settings, Privacy, Internet changes it)"
      else
        die "domovoi/.env should answer the internet question with $INTERNET, the core reads '${policy:-unanswered}'"
      fi
    fi
  fi
  STEP_DONE_MSG="Settings written (tier $TIER_EFF)"
}

# ─── ollama ──────────────────────────────────────────────────────────────

# How many requests Ollama answers at once (OLLAMA_NUM_PARALLEL), so a
# voice turn needn't wait behind a chat reply or a story (docs/CPU_HOST.md,
# "Answers at once"). Each extra slot costs one more context window of
# working memory (KV cache) for every loaded model: about 144 KiB a token
# for the routing model (qwen3) and a bit less for the Q&A model, so one
# slot for both is (Q&A window + routing window) x 144 KiB: 2304 MiB at
# Domovoi's default 8192 each (ollama_num_ctx / ollama_tool_num_ctx, sent
# on every call since 1.5.1), 1152 MiB with both set to 4096.
#   below the standard tier (MemTotal under tier_standard_min_mem_mib): 1
#   the standard tier: 2;  MemTotal of 44 GiB or more (a 48 GB box): 3
#   NVIDIA GPUs whose memory, less a reserve per card, holds the tier's
#   models plus 4 windows: 4 (the windows then live on the cards)
# A box steps down while MemTotal is under the standard tier's line plus
# the extra slots' cost, so the voice models keep the room the tier counts
# on. The GPUs are judged on stable numbers: each card's total from
# Ollama's own start-up lines (as ollama_gpus reads them) less
# OLLAMA_GPU_RESERVE_MIB for the desktop, the speech model or an image
# generator, never what happened to be free at that start. A unit that
# already has 4 keeps it down to the models plus 2 windows, and also when
# this boot's journal has no Ollama start yet: an update's re-run doesn't
# flip the unit (and restart Ollama) back and forth.
# All of that is only the FIRST number. The core measures the headroom
# while it runs (free memory against the loaded models plus a window per
# extra slot, the processor's cores) and decides again, through the root
# helper scripts/linux/ollama-parallel.py (install_ollama_parallel below;
# docs/LINUX_HOST.md, "How many answers at once"). Once that helper has
# written its state file with a number in it, the core owns the number:
# this keeps whatever the unit has (no line: 1) and never recomputes, so a
# re-provision never flips the core's choice back (and restarts Ollama).
OLLAMA_PARALLEL_3_MIN_MEM_MIB=45056
OLLAMA_KV_KIB_PER_TOKEN=144
# The window Domovoi sends when .env sets none (domovoi/config.py).
OLLAMA_DEFAULT_CTX=8192
# The standard tier's three models (router, Q&A, pictures), as loaded.
OLLAMA_GPU_WEIGHTS_MIB=9400
# Kept back on every card, whatever else it runs.
OLLAMA_GPU_RESERVE_MIB=1536
# The two voice models' weights as loaded (router, Q&A), without windows:
# the standard tier's, and the floor tier's smaller router.
OLLAMA_GPU_VOICE_WEIGHTS_MIB=7400
OLLAMA_GPU_FLOOR_VOICE_WEIGHTS_MIB=5000
# A card under this is not counted on: the models run on the processor.
OLLAMA_GPU_USED_MIN_MIB=4096

# The NVIDIA GPUs' memory, in MiB, that Ollama may count on: each card's
# total at Ollama's last start this boot less OLLAMA_GPU_RESERVE_MIB,
# summed (Ollama spreads a model over them; a card listed twice counts
# once). Nothing when this boot's journal has no Ollama start.
ollama_gpu_usable_mib() {
  journalctl -u ollama.service -b --no-pager -o cat 2>/dev/null | awk -v reserve="$OLLAMA_GPU_RESERVE_MIB" '
/msg="server config"/ { split("", card); seen = 0; next }
/msg="inference compute"/ {
  seen = 1
  if ($0 !~ /library=(CUDA|cuda)/) next
  id = ""
  if (match($0, /[ \t]id=[^ \t]+/)) id = substr($0, RSTART + 4, RLENGTH - 4)
  if (match($0, /total="[0-9.]+ [GM]iB"/)) {
    v = substr($0, RSTART + 7, RLENGTH - 8); split(v, a, " ")
    mib = (a[2] == "GiB") ? a[1] * 1024 : a[1]
    card[id] = (mib > reserve) ? mib - reserve : 0
  }
}
END {
  if (!seen) exit
  sum = 0
  for (k in card) sum += card[k]
  printf "%d\n", sum
}' || true
}

# The same figure from nvidia-smi, for before Ollama has ever started.
# Nothing without an NVIDIA card; inside WSL only where the card's libcuda
# is there (as scripts/linux/gpu-runtime.sh judges it).
ollama_smi_usable_mib() {
  local smi=nvidia-smi
  if [ "${WSL:-0}" = 1 ]; then
    [ -e "${ROOT:-}/usr/lib/wsl/lib/libcuda.so.1" ] || return 0
    command -v "$smi" >/dev/null 2>&1 || smi=/usr/lib/wsl/lib/nvidia-smi
  fi
  command -v "$smi" >/dev/null 2>&1 || return 0
  timeout 30 "$smi" --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null \
    | awk -v reserve="$OLLAMA_GPU_RESERVE_MIB" '
$1 ~ /^[0-9]+$/ { seen = 1; if ($1 > reserve) sum += $1 - reserve }
END { if (seen) printf "%d\n", sum }' || true
}

# A whole number from the manifest or .env, read in base 10 (a leading
# zero is not octal); $2 when it isn't one.
ollama_int() {
  if [[ "$1" =~ ^[0-9]+$ ]] && [ "$((10#$1))" -gt 0 ]; then echo "$((10#$1))"; else echo "$2"; fi
}

# One context window of every loaded model, in MiB: one slot's cost.
ollama_slot_mib() {
  local qa tool
  qa=$(ollama_int "$(dotenv_get OLLAMA_NUM_CTX)" "$OLLAMA_DEFAULT_CTX")
  tool=$(ollama_int "$(dotenv_get OLLAMA_TOOL_NUM_CTX)" "$OLLAMA_DEFAULT_CTX")
  echo $(( (qa + tool) * OLLAMA_KV_KIB_PER_TOKEN / 1024 ))
}

# The answers-at-once helper's state (scripts/linux/ollama-parallel.py,
# root's, in a folder only root can write).
OLLAMA_PARALLEL_STATE=${ROOT:-}/var/lib/domovoi-ollama-parallel/applied.json

# Has the core decided the number (the helper's state names one, 1-4)?
ollama_parallel_owned() {
  local a
  [ -f "$OLLAMA_PARALLEL_STATE" ] && [ ! -L "$OLLAMA_PARALLEL_STATE" ] || return 1
  a=$(sed -n 's/^[[:space:]]*"applied":[[:space:]]*\([1-4]\),\{0,1\}[[:space:]]*$/\1/p' "$OLLAMA_PARALLEL_STATE" 2>/dev/null) || a=""
  [[ "$a" =~ ^[1-4]$ ]]
}

# The OLLAMA_NUM_PARALLEL for this box.
ollama_parallel() {
  local n=1 slot gpu had line mem card weights
  had=$(sed -n 's/^Environment=OLLAMA_NUM_PARALLEL=\([0-9]*\)$/\1/p' "$UNIT_DIR/ollama.service" 2>/dev/null) || had=""
  if ollama_parallel_owned; then
    # The core's number, as the helper wrote it into the unit.
    if [[ "$had" =~ ^[1-4]$ ]]; then echo "$had"; else echo 1; fi
    return 0
  fi
  line=$(ollama_int "${M[tier_standard_min_mem_mib]:-}" 22528)
  mem=$(ollama_int "${MEM_MIB:-0}" 0)
  slot=$(ollama_slot_mib)
  gpu=$(ollama_gpu_usable_mib)
  if [ -n "$gpu" ] && [ "$gpu" -ge $(( OLLAMA_GPU_WEIGHTS_MIB + 4 * slot )) ]; then
    n=4
  elif [ "$had" = 4 ] && { [ -z "$gpu" ] || [ "$gpu" -ge $(( OLLAMA_GPU_WEIGHTS_MIB + 2 * slot )) ]; }; then
    n=4
  else
    if [ "$mem" -ge "$OLLAMA_PARALLEL_3_MIN_MEM_MIB" ]; then n=3
    elif [ "$TIER_EFF" = standard ]; then n=2
    fi
    while [ "$n" -gt 1 ] && [ "$mem" -lt $(( line + (n - 1) * slot )) ]; do n=$((n - 1)); done
    # A card that can't hold both voice models with n windows each: they
    # would push each other off it on every turn.
    card=${gpu:-$(ollama_smi_usable_mib)}
    if [ -n "$card" ] && [ "$card" -ge "$OLLAMA_GPU_USED_MIN_MIB" ]; then
      weights=$OLLAMA_GPU_VOICE_WEIGHTS_MIB
      if [ "$(tool_tier)" = floor ]; then weights=$OLLAMA_GPU_FLOOR_VOICE_WEIGHTS_MIB; fi
      while [ "$n" -gt 1 ] && [ "$card" -lt $(( weights + n * slot )) ]; do n=$((n - 1)); done
    fi
  fi
  echo "$n"
}

# The unit docs/LINUX_HOST.md gives ("the unit install.sh writes"); the
# Python test holds the two together. One Environment= line more when
# Ollama answers more than one request at once (ollama_parallel); if that
# can't be worked out, none, never a broken unit.
ollama_unit_text() {
  local n
  n=$(ollama_parallel) || n=1
  [[ "$n" =~ ^[1-4]$ ]] || n=1
  cat <<'EOF'
[Unit]
Description=Ollama Service
After=network-online.target

[Service]
ExecStart=/usr/local/bin/ollama serve
EOF
  if [ "$n" -gt 1 ]; then echo "Environment=OLLAMA_NUM_PARALLEL=$n"; fi
  cat <<'EOF'
User=ollama
Group=ollama
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
EOF
}

ollama_served_version() {
  curl -fsS --max-time 5 "$OLLAMA_API/api/version" 2>/dev/null | sed -n 's/.*"version":"\([^"]*\)".*/\1/p'
}

# Is something other than our own ollama.service holding Ollama's port? On
# WSL (mirrored networking) the Ollama app on Windows shares 127.0.0.1:11434
# and can win it when the VM restarts; there is no listener in this VM then.
# MODE answered: something answered (a clash unless our unit is the
# listener); silent: nothing answered (a clash only if a listener that is
# not our unit is there, or the unit's journal says the bind failed).
# Sets OLLAMA_HOLDER_NAME / OLLAMA_HOLDER_PID when ss names the holder.
OLLAMA_HOLDER_NAME="" OLLAMA_HOLDER_PID=""
ollama_other_holder() {
  local mode=$1 listing line unit_pid
  OLLAMA_HOLDER_NAME="" OLLAMA_HOLDER_PID=""
  listing=$(ss -H -ltnp "sport = :11434" 2>/dev/null) || listing=""
  if [ -n "$listing" ]; then
    line=$(printf '%s\n' "$listing" | grep 'users:' | head -n 1) || line=""
    if [ -n "$line" ]; then
      OLLAMA_HOLDER_NAME=$(printf '%s\n' "$line" | sed -n 's/.*users:(("\([^"]*\)".*/\1/p')
      OLLAMA_HOLDER_PID=$(printf '%s\n' "$line" | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p')
      unit_pid=$(systemctl show -p MainPID --value ollama.service 2>/dev/null | head -n 1) || unit_pid=""
      if [ -n "$OLLAMA_HOLDER_PID" ] && [ "$OLLAMA_HOLDER_PID" = "$unit_pid" ]; then return 1; fi
    fi
    return 0
  fi
  [ "$mode" = answered ] && return 0
  journalctl -u ollama --no-pager -n 20 2>/dev/null | grep -qi 'address already in use'
}
ollama_clash_message() {
  if [ "$WSL" = 1 ]; then
    echo "Another Ollama, probably the Ollama app on Windows, is using Domovoi's port 11434. Quit it (and turn off its start-up in Windows Settings > Apps > Startup), then Retry."
  elif [ -n "$OLLAMA_HOLDER_NAME" ]; then
    echo "Another program, $OLLAMA_HOLDER_NAME (process ${OLLAMA_HOLDER_PID:-unknown}), is using Domovoi's port 11434. Stop it, then retry."
  else
    echo "Another program is using Domovoi's port 11434 (it is not this machine's ollama.service). Stop it, then retry."
  fi
}

# fetch_pinned URL DEST SHA256 LABEL: download URL to DEST, resuming a
# partial file, with progress; DEST exists only if its SHA-256 is the pin.
fetch_pinned() {
  local url=$1 dest=$2 sha=$3 label=$4 part=$2.part total attempt got
  install -d -m 0755 "$(dirname "$dest")"
  if sha_ok "$dest" "$sha"; then log "using the cached $dest"; return 0; fi
  no_net "the download of $label ($url)"
  rm -f "$dest"
  total=$(curl -fsSLI --max-time 30 "$url" 2>/dev/null | tr -d '\r' | awk 'tolower($1)=="content-length:" {n=$2} END {print n+0}') || total=0
  for attempt in 1 2; do
    if [ -f "$part" ] && [ "$total" -gt 0 ] 2>/dev/null && [ "$(path_bytes "$part")" -ge "$total" ] && ! sha_ok "$part" "$sha"; then
      rm -f "$part"
    fi
    if ! sha_ok "$part" "$sha"; then
      log "downloading $label: $url"
      start_watch "$part" "$total" "Downloading $label"
      if ! curl -fL --retry 5 --retry-delay 5 --connect-timeout 30 -sS -C - -o "$part" "$url"; then
        stop_watch
        [ "$attempt" = 1 ] || die "the download of $label failed: $url"
        warn "the download of $label failed; starting it again from the beginning"
        rm -f "$part"
        continue
      fi
      stop_watch
    fi
    got=$(sha256_of "$part")
    if [ "$got" = "$sha" ]; then break; fi
    rm -f "$part"
    die "$label: SHA-256 mismatch, got $got, pinned $sha ($url); the download was deleted"
  done
  mv -f "$part" "$dest"
  emit_bytes "$(path_bytes "$dest")" "$(path_bytes "$dest")" "Downloaded $label"
}

# With --keep-ollama: the version of an Ollama here that is worth keeping (its
# binary runs and is new enough), else nothing (the pin is installed). What the
# binary says of itself counts, so one changed by hand is kept too; the stamp
# only where it says nothing.
ollama_kept_version() {
  local v out
  [ "$KEEP_OLLAMA" = 1 ] && [ -x "$OLLAMA_BIN" ] && [ -d "$OLLAMA_PREFIX/lib/ollama" ] || return 0
  out=$("$OLLAMA_BIN" --version 2>&1) || return 0
  # "client version is" when the running server is another; else the server's.
  v=$(printf '%s\n' "$out" | sed -n 's/.*client version is \([0-9][0-9A-Za-z.+-]*\).*/\1/p' | tail -n 1)
  [ -n "$v" ] || v=$(printf '%s\n' "$out" | sed -n 's/^ollama version is \([0-9][0-9A-Za-z.+-]*\).*/\1/p' | tail -n 1)
  [ -n "$v" ] || v=$(cut -d' ' -f1 "$OLLAMA_STAMP" 2>/dev/null) || return 0
  [[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+([+-][0-9A-Za-z.+-]+)?$ ]] || return 0
  version_at_least "${v%%[+-]*}" "$OLLAMA_MIN_VERSION" || return 0
  echo "$v"
}

# The dashboard's Update button may be switching Ollama: wait, and keep it
# from switching while this run goes (the lock apply-update.sh takes too).
hold_ollama_swap() {
  local work=$ROOT/var/lib/domovoi-ollama-upgrade
  [ "$KEEP_OLLAMA" = 1 ] && [ -d "$work" ] && command -v flock >/dev/null 2>&1 || return 0
  exec 6>"$work/swap.lock"
  flock -w 900 6 || warn "the AI engine's update is still switching; going on"
}

# A kept Ollama: the Models page's Update button set up as a Domovoi update
# does it (apply-update.sh --ollama-button), with an offline kit's newer
# release left where the button finds it. Never fatal.
set_up_ollama_button() {
  local script stage="" kept manage
  script=$(src_file scripts/linux/apply-update.sh)
  grep -q -- '--ollama-button' "$script" 2>/dev/null || return 0
  load_ollama_pin
  kept=$(ollama_kept_version)
  if kit && [ -n "$kept" ] && [ "$kept" != "$OLLAMA_VERSION" ] && version_at_least "$OLLAMA_VERSION" "${kept%%[+-]*}" \
      && kit_has "ollama/$OLLAMA_ASSET"; then
    rm -rf -- "${CACHE_DIR:?}"/.button.* 2>/dev/null || true
    install -d -m 0755 "$CACHE_DIR" 2>/dev/null || true
    stage=$(mktemp -d "$CACHE_DIR/.button.XXXXXX" 2>/dev/null) || stage=""
    if [ -n "$stage" ] && ! { install -d -m 0755 "$stage/ollama" && kit_py copy "ollama/$OLLAMA_ASSET" "$stage/ollama/$OLLAMA_ASSET"; }; then
      warn "the offline kit's Ollama could not be copied for the Models page's Update button"
    fi
  fi
  # The household's opt-out, which the update unit reads from the same file.
  manage=$(update_default DOMOVOI_MANAGE_OLLAMA_RELEASE)
  DOMOVOI_USER=$SVC_USER DOMOVOI_REPO_DIR=$CHECKOUT DOMOVOI_OLLAMA_BUTTON_STAGE=$stage \
    DOMOVOI_MANAGE_OLLAMA_RELEASE=${manage:-1} bash "$script" --ollama-button \
    || warn "the Models page's AI engine Update button could not be set up; the next Domovoi update or Restart does"
  if [ -n "$stage" ]; then rm -rf -- "${stage:?}"; fi
}

skip_ollama() {
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then echo "--ollama-url: Ollama runs outside this machine, at $OLLAMA_API"; return 0; fi
  return 1
}
inputs_ollama() {
  load_ollama_pin
  echo "$OLLAMA_VERSION $OLLAMA_SHA256"
  ollama_unit_text
  ollama_parallel_inputs
}

# The answers-at-once helper (scripts/linux/ollama-parallel.py;
# docs/LINUX_HOST.md, "How many answers at once"): root's copy of the
# script, in a folder only root can write, its service and path unit (the
# path unit enabled), /var/lib/domovoi-ollama-parallel (root's, 0755: the
# helper's state) and its request/ folder (the service user's, 0755: the
# core writes the number there). Installed with Ollama, so never for an
# outside Ollama (--ollama-url skips this step). The update unit installs
# the same files (apply-update.sh, reconcile_ollama_parallel).
# DOMOVOI_MANAGE_OLLAMA_PARALLEL=0 (or false/no/off) in
# /etc/default/domovoi-update leaves them alone: Ollama keeps the number
# this step writes into its unit.
OLLAMA_PARALLEL_LIB=$ROOT/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py
OLLAMA_PARALLEL_UNITS=(domovoi-ollama-parallel.service domovoi-ollama-parallel.path)
OLLAMA_PARALLEL_PATH_UNIT=domovoi-ollama-parallel.path
OLLAMA_PARALLEL_DIR=$ROOT/var/lib/domovoi-ollama-parallel
manage_ollama_parallel() {
  local v
  v=$(update_default DOMOVOI_MANAGE_OLLAMA_PARALLEL)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}
ollama_parallel_inputs() {
  local u
  if ! manage_ollama_parallel; then echo "answers at once: left alone"; return 0; fi
  cat "$(src_file scripts/linux/ollama-parallel.py)" 2>/dev/null
  for u in "${OLLAMA_PARALLEL_UNITS[@]}"; do cat "$(src_file "scripts/linux/units/$u")" 2>/dev/null; done
  echo "request folder: $SVC_USER"
}
ollama_parallel_in_place() {
  local u
  if ! manage_ollama_parallel; then
    # Opted out: in place once no path unit of ours is still watching.
    if [ -f "$UNIT_DIR/$OLLAMA_PARALLEL_PATH_UNIT" ] && systemd_running \
      && { systemctl is-enabled --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null \
           || systemctl is-active --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null; }; then
      return 1
    fi
    return 0
  fi
  cmp -s "$(src_file scripts/linux/ollama-parallel.py)" "$OLLAMA_PARALLEL_LIB" || return 1
  for u in "${OLLAMA_PARALLEL_UNITS[@]}"; do cmp -s "$(src_file "scripts/linux/units/$u")" "$UNIT_DIR/$u" || return 1; done
  [ -d "$OLLAMA_PARALLEL_DIR/request" ] && [ ! -L "$OLLAMA_PARALLEL_DIR/request" ] || return 1
  as_svc test -O "$OLLAMA_PARALLEL_DIR/request" 2>/dev/null || return 1
  # Enabled AND watching (a path unit whose service hit its start limit fails).
  if systemd_running; then
    systemctl is-enabled --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null || return 1
    systemctl is-active --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null || return 1
  fi
}
install_ollama_parallel() {
  local u src lib_dir changed=0
  if ! manage_ollama_parallel; then
    log "Ollama's answers at once left to this step's number (DOMOVOI_MANAGE_OLLAMA_PARALLEL in /etc/default/domovoi-update)"
    # The opt-out stops restarts too: a path unit already in place would
    # keep watching otherwise. Its files stay.
    if [ -f "$UNIT_DIR/$OLLAMA_PARALLEL_PATH_UNIT" ] && systemd_running \
      && { systemctl is-enabled --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null \
           || systemctl is-active --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null; }; then
      systemctl disable --now "$OLLAMA_PARALLEL_PATH_UNIT" \
        || warn "$OLLAMA_PARALLEL_PATH_UNIT could not be turned off; the core may still restart Ollama"
    fi
    return 0
  fi
  src=$(src_file scripts/linux/ollama-parallel.py)
  [ -f "$src" ] || die "the checkout has no scripts/linux/ollama-parallel.py"
  lib_dir=$(dirname "$OLLAMA_PARALLEL_LIB")
  install -d -m 0755 "$lib_dir" || die "can't create $lib_dir"
  chmod 0755 "$lib_dir" && chown root:root "$lib_dir" || die "can't make $lib_dir root's alone"
  if write_if_changed "$OLLAMA_PARALLEL_LIB" 0644 <"$src"; then changed=1; fi
  for u in "${OLLAMA_PARALLEL_UNITS[@]}"; do
    [ -f "$(src_file "scripts/linux/units/$u")" ] || die "the checkout has no scripts/linux/units/$u"
    if write_if_changed "$UNIT_DIR/$u" 0644 <"$(src_file "scripts/linux/units/$u")"; then changed=1; fi
  done
  # The state folder root's; the request folder in it the service user's
  # (never a link: a link there is taken away first).
  install -d -m 0755 "$OLLAMA_PARALLEL_DIR" || die "can't create $OLLAMA_PARALLEL_DIR"
  chmod 0755 "$OLLAMA_PARALLEL_DIR" && chown root:root "$OLLAMA_PARALLEL_DIR" || die "can't make $OLLAMA_PARALLEL_DIR root's"
  if [ -L "$OLLAMA_PARALLEL_DIR/request" ]; then rm -f "$OLLAMA_PARALLEL_DIR/request"; fi
  install -d -m 0755 "$OLLAMA_PARALLEL_DIR/request" || die "can't create $OLLAMA_PARALLEL_DIR/request"
  chown "$SVC_USER:" "$OLLAMA_PARALLEL_DIR/request" && chmod 0755 "$OLLAMA_PARALLEL_DIR/request" \
    || die "can't give $OLLAMA_PARALLEL_DIR/request to $SVC_USER"
  if [ "$changed" = 1 ]; then
    log "installed the answers-at-once helper (/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py, $OLLAMA_PARALLEL_PATH_UNIT)"
  fi
  # Enabled and watching whenever it isn't, not only when a file changed
  # (a path unit whose service hit its start limit fails: its failed marks
  # are cleared first).
  if systemd_running && { [ "$changed" = 1 ] || ! systemctl is-enabled --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null \
                          || ! systemctl is-active --quiet "$OLLAMA_PARALLEL_PATH_UNIT" 2>/dev/null; }; then
    systemctl reset-failed "${OLLAMA_PARALLEL_UNITS[@]}" >/dev/null 2>&1 || true
    { systemctl daemon-reload && systemctl enable --now "$OLLAMA_PARALLEL_PATH_UNIT"; } \
      || warn "$OLLAMA_PARALLEL_PATH_UNIT could not be enabled; Ollama keeps the number this step wrote until it is"
  fi
}
# The core's account reads Ollama's models folder (the server's offline
# kit builder copies the models this server has instead of downloading
# them again, domovoi/kit_builder/ollama_store.py): the service user joins
# the ollama group, and the ollama account's home (0750 from useradd on
# Ubuntu) lets that group in. Ollama writes its models 0755/0644 itself.
# Nothing is opened to other accounts; ollama's own key (~/.ollama/id_*,
# 0600) stays its own.
ollama_home() { getent passwd ollama 2>/dev/null | cut -d: -f6; }
ollama_models_readable() {
  local h
  if ! in_group ollama; then
    usermod -aG ollama "$SVC_USER" || die "usermod -aG ollama $SVC_USER failed"
    log "added $SVC_USER to the ollama group: the core reads Ollama's models folder (for the offline kit)"
  fi
  h=$(ollama_home)
  if [ -n "$h" ] && [ -d "$ROOT$h" ]; then chmod g+rx "$ROOT$h" || warn "can't let the ollama group into $h"; fi
}
check_ollama() {
  local kept
  load_ollama_pin
  kept=$(ollama_kept_version)
  # The stamp: the pin's, or for a kept one, none or one naming it.
  if [ -n "$kept" ]; then
    [ ! -f "$OLLAMA_STAMP" ] || [ "$(cut -d' ' -f1 "$OLLAMA_STAMP")" = "$kept" ] || return 1
  else
    [ "$(cat "$OLLAMA_STAMP" 2>/dev/null)" = "$OLLAMA_VERSION $OLLAMA_SHA256" ] || return 1
  fi
  in_group ollama && [ -x "$OLLAMA_BIN" ] \
    && ollama_unit_text | cmp -s - "$UNIT_DIR/ollama.service" \
    && systemctl is-active --quiet ollama.service \
    && [ "$(ollama_served_version)" = "${kept:-$OLLAMA_VERSION}" ] \
    && ollama_parallel_in_place
}
plan_ollama() {
  if [ -n "$OLLAMA_VERSION" ]; then echo "Ollama $OLLAMA_VERSION ($OLLAMA_ASSET), SHA-256 $OLLAMA_SHA256 (docs/LINUX_HOST.md)"
  else echo "the Ollama release docs/LINUX_HOST.md pins, checked against its SHA-256"; fi
  if manage_ollama_parallel; then echo "/usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py and domovoi-ollama-parallel.{service,path} (the core sets Ollama's answers at once), the path unit enabled"
  else echo "Ollama's answers at once left to this step's number (DOMOVOI_MANAGE_OLLAMA_PARALLEL in /etc/default/domovoi-update)"; fi
}
do_ollama() {
  local changed=0 url tarball v i kept want
  load_ollama_pin
  kept=$(ollama_kept_version)
  want=${kept:-$OLLAMA_VERSION}
  if [ -n "$kept" ]; then
    log "Ollama $kept is kept as it is (--keep-ollama): updating it is the Models page's button, not this update"
    # Changed by hand since: the server still running the old binary is
    # restarted, and Domovoi's stamp names what is there (the button reads it).
    v=$(ollama_served_version) || v=""
    if [ -n "$v" ] && [ "$v" != "$kept" ]; then changed=1; fi
    if [ -f "$OLLAMA_STAMP" ] && [ "$(cut -d' ' -f1 "$OLLAMA_STAMP")" != "$kept" ]; then
      printf '%s changed-by-hand\n' "$kept" >"$OLLAMA_STAMP"
    fi
  elif [ ! -x "$OLLAMA_BIN" ] || [ "$(cat "$OLLAMA_STAMP" 2>/dev/null)" != "$OLLAMA_VERSION $OLLAMA_SHA256" ]; then
    url=https://github.com/ollama/ollama/releases/download/v$OLLAMA_VERSION/$OLLAMA_ASSET
    tarball=$CACHE_DIR/${OLLAMA_ASSET%.tar.zst}-v$OLLAMA_VERSION.tar.zst
    if kit; then
      # The kit's copy of the same release asset, held to the same pin.
      install -d -m 0755 "$CACHE_DIR"
      kit_has "ollama/$OLLAMA_ASSET" || die "The offline kit has no Ollama $OLLAMA_VERSION (ollama/$OLLAMA_ASSET), the one this release pins: the kit is not right; make it again"
      emit_frac 100 "Copying Ollama $OLLAMA_VERSION off the offline kit"
      kit_py copy "ollama/$OLLAMA_ASSET" "$tarball" || die "offline kit: ollama/$OLLAMA_ASSET can't be copied off the stick"
      if ! sha_ok "$tarball" "$OLLAMA_SHA256"; then
        rm -f "$tarball"
        die "the offline kit's ollama/$OLLAMA_ASSET is not the Ollama $OLLAMA_VERSION docs/LINUX_HOST.md pins (SHA-256 $OLLAMA_SHA256); nothing was installed"
      fi
    else
      fetch_pinned "$url" "$tarball" "$OLLAMA_SHA256" "Ollama $OLLAMA_VERSION"
    fi
    systemctl stop ollama.service >/dev/null 2>&1 || true
    # docs/LINUX_HOST.md: replace lib/ollama whole, then unpack bin/ and lib/.
    rm -rf "$OLLAMA_PREFIX/lib/ollama"
    tar --zstd -xf "$tarball" -C "$OLLAMA_PREFIX" || die "unpacking $tarball failed"
    [ -x "$OLLAMA_BIN" ] || die "$tarball did not contain bin/ollama"
    printf '%s %s\n' "$OLLAMA_VERSION" "$OLLAMA_SHA256" >"$OLLAMA_STAMP"
    # A half-done switch the update left is past: this install replaces it.
    rm -rf -- "${OLLAMA_PREFIX:?}/lib/.domovoi-ollama-upgrade"
    [ "$KEEP_DOWNLOADS" = 1 ] || rm -f "$tarball"
    changed=1
  fi
  if ! id -u ollama >/dev/null 2>&1; then
    useradd -r -s /bin/false -U -m -d /usr/share/ollama ollama
  fi
  ollama_models_readable
  if write_if_changed "$UNIT_DIR/ollama.service" 0644 < <(ollama_unit_text); then changed=1; fi
  systemctl daemon-reload
  systemctl enable --quiet ollama.service
  if [ "$changed" = 1 ] || ! systemctl is-active --quiet ollama.service; then
    systemctl restart ollama.service
  fi
  # Up to 3 minutes (a slow disk, or the Ollama app on Windows letting go of
  # the port after a VM restart), polling every second.
  v=""
  for i in $(seq 1 180); do
    v=$(ollama_served_version) || v=""
    [ -z "$v" ] || break
    if [ "$i" = 30 ]; then
      log "Waiting for Ollama to start..."
      emit progress "Waiting for Ollama to start..."
    fi
    sleep 1
  done
  if [ -z "$v" ]; then
    if ! systemctl is-active --quiet ollama.service; then
      log "ollama.service is not running; the last of its journal:"
      journalctl -u ollama --no-pager -n 5 2>&1 | sed 's/^/    /' || true
    fi
    if ollama_other_holder silent; then die "$(ollama_clash_message)"; fi
    die "Ollama did not answer on $OLLAMA_API (journalctl -u ollama)"
  fi
  if [ "$v" != "$want" ]; then
    if ollama_other_holder answered; then die "$(ollama_clash_message)"; fi
    die "Ollama serves version $v, docs/LINUX_HOST.md pins $OLLAMA_VERSION"
  fi
  log "Ollama $v on $OLLAMA_API"
  detect_gpus
  install_ollama_parallel
  STEP_DONE_MSG="Ollama $want"
}

# What Ollama found to run on at its last start this boot. Ollama logs one
# "inference compute" line per device when it starts (a "server config"
# line opens each start); library=cpu is the CPU itself. Prints "devices N"
# (every device of that start, the CPU included), then one GPU name per
# line. N is 0 when this boot's journal has no such start (Ollama not
# started yet, or its lines rotated away): then nothing is known.
# Ollama uses every GPU it finds, inside WSL too (WSL hands NVIDIA cards
# through: two RTX 4070 Ti SUPERs on the dev box, 2026-10-09), and the CPU
# without one (owner decision 2026-10-11: no CUDA_VISIBLE_DEVICES pin).
OLLAMA_GPU_AWK='
/msg="server config"/ { n = 0; devices = 0; next }
/msg="inference compute"/ {
  devices++
  if ($0 ~ /library=[Cc][Pp][Uu]([ \t]|$)/) next
  d = ""
  if (match($0, /description="[^"]*"/)) d = substr($0, RSTART + 13, RLENGTH - 14)
  else if (match($0, /name=("[^"]*"|[^ \t]+)/)) { d = substr($0, RSTART + 5, RLENGTH - 5); gsub(/"/, "", d) }
  if (d != "") gpus[++n] = d
}
END { print "devices " devices + 0; for (i = 1; i <= n; i++) print gpus[i] }'
ollama_gpus() {
  journalctl -u ollama.service -b --no-pager -o cat 2>/dev/null | awk "$OLLAMA_GPU_AWK" || true
}

# detect_gpus: GPU_JSON from ollama_gpus (a list of names, [] for the CPU
# alone, null when unknown), and a line saying which.
detect_gpus() {
  local out devices names="" name json="" sep=""
  out=$(ollama_gpus) || out=""
  devices=$(printf '%s\n' "$out" | sed -n 's/^devices \([0-9][0-9]*\)$/\1/p')
  [ -n "$devices" ] || devices=0
  if [ "$devices" = 0 ]; then
    GPU_JSON=null
    log "what Ollama runs on is unknown: this boot's journal has no Ollama start to read it from"
    return 0
  fi
  names=$(printf '%s\n' "$out" | sed '/^devices [0-9]*$/d')
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    json+="$sep$(json_str "$name")"
    sep=,
  done <<<"$names"
  GPU_JSON="[$json]"
  if [ -n "$json" ]; then log "Ollama runs on: $(printf '%s\n' "$names" | grep . | tr '\n' ';' | sed 's/;$//; s/;/, /g')"
  else log "Ollama found no GPU: it runs on the CPU"; fi
}

# ─── models ──────────────────────────────────────────────────────────────

# The digest /api/tags reports for an exact tag, or nothing.
# Status 1 when Ollama doesn't answer at all. Right after a pull, Ollama
# 0.34.4 took 51 s to answer GET /api/tags on a fresh WSL distro (its own
# request log), so each try waits up to 3 minutes.
model_digest() {
  local tag=${1//./\\.} json i
  for i in 1 2 3; do
    if json=$(curl -fsS --max-time 180 "$OLLAMA_API/api/tags" 2>/dev/null); then
      printf '%s' "$json" | tr -d '\n' \
        | grep -o "\"name\":\"$tag\"[^}]*\"digest\":\"[0-9a-f]*\"" | head -n 1 \
        | sed 's/.*"digest":"\([0-9a-f]*\)"/\1/' || true
      return 0
    fi
    [ "$i" = 3 ] || sleep 5
  done
  return 1
}

# pull_model TAG I N: POST /api/pull, streaming, with progress lines for
# model I of N.
pull_model() {
  local tag=$1 i=$2 n=$3 line status="" last_status="" ok=0 now last=0 d sum_t sum_c f
  local re_err='"error":"([^"]*)"' re_st='"status":"([^"]*)"' re_dg='"digest":"([^"]*)"' re_t='"total":([0-9]+)' re_c='"completed":([0-9]+)'
  local -A tot=() com=()
  no_net "ollama pull $tag"
  while IFS= read -r line; do
    if [[ $line =~ $re_err ]]; then echo "ollama: ${BASH_REMATCH[1]}" >&2; return 1; fi
    status=""
    if [[ $line =~ $re_st ]]; then status=${BASH_REMATCH[1]}; fi
    if [[ $line =~ $re_dg ]]; then
      d=${BASH_REMATCH[1]}
      if [[ $line =~ $re_t ]]; then tot[$d]=${BASH_REMATCH[1]}; fi
      if [[ $line =~ $re_c ]]; then com[$d]=${BASH_REMATCH[1]}; fi
    fi
    if [ "$status" = success ]; then ok=1; fi
    case $status in pulling\ *|"") ;; *) if [ "$status" != "$last_status" ]; then log "  $tag: $status"; last_status=$status; fi ;; esac
    now=$(date +%s)
    if [ $((now - last)) -ge 2 ] && [ "${#tot[@]}" -gt 0 ]; then
      last=$now
      sum_t=0; sum_c=0
      for d in "${!tot[@]}"; do sum_t=$((sum_t + ${tot[$d]})); sum_c=$((sum_c + ${com[$d]:-0})); done
      f=0
      [ "$sum_t" -eq 0 ] || f=$((sum_c * 1000 / sum_t))
      emit_frac $(( (i * 1000 + f) / n )) "Downloading $tag" "\"bytes\":$sum_c,\"bytes_total\":$sum_t"
    fi
  done < <(curl -sS -N --max-time 14400 -X POST "$OLLAMA_API/api/pull" \
             -H 'Content-Type: application/json' -d "{\"model\":\"$tag\",\"stream\":true}")
  [ "$ok" = 1 ]
}

# The tier's models to pull, "TAG DIGEST" per line: the QA model, the
# router and (unless --no-vision-model) the vision model, each once.
model_pairs() {
  printf '%s %s\n' "$(tier_qa)" "$(tier_qa_digest)"
  if [ "$(tier_tool)" != "$(tier_qa)" ]; then printf '%s %s\n' "$(tier_tool)" "$(tier_tool_digest)"; fi
  if [ "$PULL_VISION" = 1 ] && [ "$(tier_vision)" != "$(tier_qa)" ] && [ "$(tier_vision)" != "$(tier_tool)" ]; then
    printf '%s %s\n' "$(tier_vision)" "$(tier_vision_digest)"
  fi
}

skip_models() {
  if [ "$SKIP_MODELS" = 1 ]; then echo "--skip-models: no Ollama models pulled"; return 0; fi
  if [ "$AI" = no ] && [ "$AI_OVERRIDDEN" = 1 ]; then
    echo "AI chat and questions are off in this home's settings (AI_FEATURES=false in domovoi/.env, kept over $AI_FLAG_NAME): no AI models pulled (turn them on in Settings, Models)"
    return 0
  fi
  if [ "$AI" = no ]; then
    echo "$AI_WHY: AI chat and questions are off; no AI models pulled (turn them on later in Settings, Models)"
    return 0
  fi
  return 1
}
# The AI answer is not among these: a run that leaves AI out (the
# effective answer, settle_ai) skips this step before its inputs are read,
# and leaves its marker as it was. So a later run that includes AI (an
# option, or the household turning it on in Settings) finds no marker
# (runs), or the marker of an earlier run that pulled the same models,
# which check_models then holds to Ollama's list (any one gone: it runs
# again).
inputs_models() { model_pairs; }
check_models() {
  local tag want
  while read -r tag want; do [ "$(model_digest "$tag")" = "$want" ] || return 1; done < <(model_pairs)
}
plan_models() {
  model_pairs | sed 's/^/ollama pull /'
  if [ "$PULL_VISION" = 0 ]; then echo "(--no-vision-model: $(tier_vision) is not pulled)"; fi
  echo "(--no-ai-models: none of these is pulled; Ollama itself is still installed)"
}
# version_at_least HAVE WANT: X.Y.Z HAVE is WANT or newer (a suffix such
# as -rc0 is ignored, as domovoi/clients/ollama.py reads it).
version_at_least() {
  local -a h w
  local i
  [[ $1 =~ ^v?([0-9]+)\.([0-9]+)(\.([0-9]+))? ]] || return 1
  h=("${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[4]:-0}")
  [[ $2 =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
  w=("${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[3]}")
  for i in 0 1 2; do
    if [ "$((10#${h[$i]}))" -gt "$((10#${w[$i]}))" ]; then return 0; fi
    if [ "$((10#${h[$i]}))" -lt "$((10#${w[$i]}))" ]; then return 1; fi
  done
  return 0
}

# An Ollama at --ollama-url is the household's or the host's, not this
# script's pin: it must answer, and be OLLAMA_MIN_VERSION or newer, before
# anything is pulled into it.
check_external_ollama() {
  local v
  v=$(ollama_served_version) || v=""
  [ -n "$v" ] || die "no Ollama answers at $OLLAMA_API (--ollama-url): start it, or check the address, then run this again"
  if [ "$v" = 0.0.0 ]; then
    warn "the Ollama at $OLLAMA_API reports version 0.0.0 (a build from source): its features can't be told from that; Domovoi needs $OLLAMA_MIN_VERSION or newer"
  elif ! version_at_least "$v" "$OLLAMA_MIN_VERSION"; then
    die "the Ollama at $OLLAMA_API is version $v; Domovoi needs $OLLAMA_MIN_VERSION or newer: update that Ollama, then run this again"
  fi
  log "Ollama $v at $OLLAMA_API (Domovoi needs $OLLAMA_MIN_VERSION or newer)"
}

# remove_model TAG: DELETE /api/delete, so a build that failed its pin is
# not left where chat would use it. True once Ollama no longer lists TAG.
remove_model() {
  curl -fsS --max-time 120 -X DELETE "$OLLAMA_API/api/delete" \
    -H 'Content-Type: application/json' -d "{\"model\":\"$1\"}" >/dev/null 2>&1 || true
  local left
  left=$(model_digest "$1") || return 1
  [ -z "$left" ]
}

# Kit mode: where the kit keeps a model's manifest (Ollama's own layout,
# ollama/models/manifests/registry.ollama.ai/<namespace>/<model>/<tag>),
# and the models folder of this machine's Ollama (the ollama user's home,
# as the unit runs it).
kit_model_manifest() {
  local tag=$1 name ver
  name=${tag%%:*} ver=${tag#*:}
  [[ $name == */* ]] || name=library/$name
  printf 'ollama/models/manifests/registry.ollama.ai/%s/%s' "$name" "$ver"
}
ollama_models_dir() {
  local h
  h=$(getent passwd ollama 2>/dev/null | cut -d: -f6) || h=""
  printf '%s%s/.ollama/models' "$ROOT" "${h:-/usr/share/ollama}"
}
as_ollama() { runuser -u ollama -- "$@"; }
# kit_install_model TAG DIGEST I N: TAG from the kit into Ollama's models
# folder. Status 1 when the kit doesn't have it. Its manifest must be the
# pinned build (the digest Ollama reports is the manifest's SHA-256) before
# anything is copied; each blob it names must be the blob of that name;
# then Ollama must list TAG at DIGEST. Written as the ollama user, blobs
# first, the manifest last (until then Ollama doesn't know the model).
kit_install_model() {
  local tag=$1 want=$2 i=$3 n=$4 mpath man dir d blob name k=0 nblobs
  mpath=$(kit_model_manifest "$tag")
  kit_has "$mpath" || return 1
  emit_frac $(( i * 1000 / n )) "Copying $tag off the offline kit"
  man=$(kit_stage "$mpath")
  [ "$(sha256_of "$man")" = "$want" ] \
    || die "the offline kit's $tag is not the build this release pins (its manifest's SHA-256 is $(sha256_of "$man"), the pin is $want); nothing of it was installed"
  dir=$(ollama_models_dir)
  name=${mpath#ollama/models/manifests/}
  as_ollama mkdir -p "$dir/blobs" "$dir/manifests/$(dirname "$name")" || die "can't create Ollama's models folder $dir as the ollama user"
  nblobs=$(grep -o 'sha256:[0-9a-f]\{64\}' "$man" | sort -u | grep -c .) || nblobs=0
  [ "$nblobs" -gt 0 ] || die "the offline kit's manifest of $tag names no blobs"
  for d in $(grep -o 'sha256:[0-9a-f]\{64\}' "$man" | sort -u | cut -d: -f2); do
    k=$((k + 1))
    if [ -f "$dir/blobs/sha256-$d" ] && [ "$(sha256_of "$dir/blobs/sha256-$d")" = "$d" ]; then continue; fi
    emit_frac $(( (i * 1000 + k * 1000 / (nblobs + 1)) / n )) "Copying $tag off the offline kit ($k of $nblobs)"
    blob=$(kit_stage "ollama/models/blobs/sha256-$d")
    [ "$(sha256_of "$blob")" = "$d" ] || die "the offline kit's blob sha256-$d of $tag is not the blob of that name; nothing more was installed"
    as_ollama cp "$blob" "$dir/blobs/.sha256-$d.part" && as_ollama mv -f "$dir/blobs/.sha256-$d.part" "$dir/blobs/sha256-$d" \
      || die "can't write $dir/blobs/sha256-$d as the ollama user (is the disk full?)"
    rm -f -- "$blob"
  done
  as_ollama cp "$man" "$dir/manifests/$name.part" && as_ollama mv -f "$dir/manifests/$name.part" "$dir/manifests/$name" \
    || die "can't write $tag's manifest into $dir as the ollama user"
  # An Ollama that pulled this tag itself keeps its own copy under
  # manifests-v2/ollama.com, which it reads before the one just written.
  as_ollama rm -f -- "$dir/manifests-v2/ollama.com/${name#registry.ollama.ai/}" \
    || die "can't replace Ollama's own record of $tag in $dir"
  kit_stage_clear
  log "$tag copied from the offline kit (manifest ${want:0:12}, $nblobs blobs, each checked)"
}

# The tier's QA model and router are the voice assistant itself, so a pull
# that brings anything but the pinned build stops the run. The vision model
# is optional (--no-vision-model): when the registry serves another build
# under its tag (2026-10-30: qwen3-vl:2b-instruct-q4_K_M re-published from
# ea422f to afc393 overnight, and every fresh install stopped here), that
# build is removed, never kept, and the install finishes without pictures
# in chat. OLLAMA_VISION_MODEL stays in .env, so chat refuses a picture
# with vision_model_missing and names Settings, Models, where an admin adds
# it; the next provision run tries the pinned build again.
do_models() {
  local tag want got i=0 n vision_off=""
  if [ "$OLLAMA_EXTERNAL" = 1 ]; then check_external_ollama; fi
  n=$(model_pairs | grep -c .)
  if [ "$PULL_VISION" = 1 ]; then
    log "the vision model $(tier_vision) reads pictures in chat (about 1.9 GB; --no-vision-model leaves it out)"
  else
    log "--no-vision-model: $(tier_vision) is not pulled; chat can't read pictures until it is installed (dashboard: Settings, Models)"
  fi
  while read -r tag want; do
    got=$(model_digest "$tag") || got=""
    if [ "$got" = "$want" ]; then
      log "$tag is present (digest ${want:0:12})"
    else
      [ -z "$got" ] || warn "$tag is present with digest ${got:0:12}, not the pinned ${want:0:12}: $(kit && echo "copying it from the offline kit" || echo "pulling it again")"
      if kit; then
        local copied=1
        if [ "$OLLAMA_EXTERNAL" = 1 ]; then
          # A Mac's VM: the Mac's setup copies the kit's models into its own
          # Ollama before this runs. One on the kit and not there is a fault.
          if kit_has "$(kit_model_manifest "$tag")"; then
            die "$tag is on the offline kit but not in the Ollama at $OLLAMA_API at the pinned build (${want:0:12}): the Mac's setup copies the kit's models into its Ollama before this runs. Run Setup again (Repair) with the stick plugged in."
          fi
          copied=0
        elif ! kit_install_model "$tag" "$want" "$i" "$n"; then
          copied=0
        fi
        if [ "$copied" = 0 ]; then
          # Not on the kit. Only the vision model may be missing (pictures
          # in chat unticked): the install goes on without it, as online
          # when the registry serves another build.
          [ "$PULL_VISION" = 1 ] && [ "$tag" = "$(tier_vision)" ] \
            || die "The offline kit has no $tag, the model this tier needs. Install with --no-ai-models, or make a kit with AI chat ticked."
          warn "the offline kit has no $tag (pictures in chat were not ticked when it was made): Domovoi is installed without the vision model, so chat can't read pictures. An admin can add it later in the dashboard, Settings, Models, with internet."
          vision_off=$tag
          i=$((i + 1))
          continue
        fi
      else
        log "pulling $tag"
        pull_model "$tag" "$i" "$n" || die "ollama pull $tag failed"
      fi
      got=$(model_digest "$tag") || die "Ollama did not list its models (GET $OLLAMA_API/api/tags) after $(kit && echo "copying" || echo "pulling") $tag"
      [ -n "$got" ] || die "$tag is not among Ollama's models after the $(kit && echo "copy from the offline kit" || echo "pull")"
      if [ "$got" != "$want" ] && [ "$PULL_VISION" = 1 ] && [ "$tag" = "$(tier_vision)" ]; then
        remove_model "$tag" || die "$tag has digest $got after the pull, the manifest pins $want, and removing it from Ollama failed"
        warn "$tag has digest ${got:0:12} after the pull, the manifest pins ${want:0:12}: the registry now serves another build under that tag, so it was removed. Domovoi is installed without the vision model: chat can't read pictures. An admin can add it in the dashboard, Settings, Models (that pull is not checked against the pin)."
        vision_off=$tag
      else
        [ "$got" = "$want" ] || die "$tag has digest $got after the pull, the manifest pins $want: the registry now serves another build under that tag"
        log "$tag pulled, digest matches the pin"
      fi
    fi
    i=$((i + 1))
  done < <(model_pairs)
  if [ -n "$vision_off" ]; then
    STEP_DONE_MSG="Models $(model_pairs | cut -d' ' -f1 | grep -vxF "$vision_off" | tr '\n' ' ')(not the vision model: its download failed its check, so chat can't read pictures yet; add it in Settings, Models)"
  else
    STEP_DONE_MSG="Models $(model_pairs | cut -d' ' -f1 | tr '\n' ' ')"
  fi
}

# ─── whisper ─────────────────────────────────────────────────────────────

hf_repo_dir() { echo "$ROOT$SVC_HOME/.cache/huggingface/hub/models--${M[whisper_repo]//\//--}"; }
whisper_bin() { echo "$(hf_repo_dir)/snapshots/${M[whisper_revision]}/model.bin"; }

# faster-whisper through Domovoi's import: the venv has no PyAV (installed
# --no-deps, requirements-no-deps.in), and faster_whisper's package imports
# it at load time; domovoi.clients.whisper stands in for it.
#
# Fetched whatever the internet answer, like the voices (PLAN 4.8; owner
# 2026-12-07: a box that has internet gets every needful at install, even
# when the household answered "never"). huggingface_hub never asks the egress
# gate, so override_policy can't open it: under "never" domovoi.config sets
# HF_HUB_OFFLINE=1 at import (egress.apply_process_env) and the download
# only looks in the empty cache and fails. A value already in the
# environment wins there, so "0" is put in first, before anything imports
# domovoi or huggingface_hub. Online only: kit mode copies the model off
# the stick (kit_whisper) and never runs this.
PY_WHISPER='#provision:whisper-download
import os, sys
os.environ["HF_HUB_OFFLINE"] = "0"
from domovoi.clients.whisper import import_faster_whisper
import_faster_whisper()
from faster_whisper.utils import download_model
print(download_model(sys.argv[1], revision=sys.argv[2]))'

# kit_whisper DIR: the pinned snapshot from the kit (speech/whisper-MODEL/:
# model.bin and the small files beside it, as the online download brings
# them from the pinned revision) into DIR/snapshots/<revision>, laid out as
# that download lays it out (one snapshot, no refs/main: the core loads it
# by path). model.bin is held to its pin before anything is put there.
kit_whisper() {
  local dir=$1 prefix p staged snap
  prefix=speech/whisper-${M[whisper_model]}/
  kit_has "${prefix}model.bin" || die "The offline kit has no speech recognition model (${prefix}model.bin): the kit is not right; make it again"
  emit_frac 100 "Copying Whisper ${M[whisper_model]} off the offline kit"
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    [[ ${p#"$prefix"} != */* ]] || continue
    # Only the files a Whisper model folder holds (L39): whatever else a
    # stick carries there is never put beside the model.
    case ${p#"$prefix"} in
      model.bin|config.json|tokenizer.json|preprocessor_config.json|vocabulary.json|vocabulary.txt) ;;
      *) continue ;;
    esac
    kit_stage "$p" >/dev/null
  done < <(kit_py list "$prefix")
  staged=$KIT_STAGE/$prefix
  if [ "$(sha256_of "${staged}model.bin")" != "${M[whisper_model_bin_sha256]}" ]; then
    kit_stage_clear
    die "the offline kit's Whisper model.bin is not the one this release pins (SHA-256 ${M[whisper_model_bin_sha256]}); nothing was installed"
  fi
  snap=$dir/snapshots/${M[whisper_revision]}
  as_svc mkdir -p "$snap" || die "can't create $snap as $SVC_USER"
  for p in "$staged"*; do
    [ -f "$p" ] || continue
    as_svc cp "$p" "$snap/.$(basename "$p").part" && as_svc mv -f "$snap/.$(basename "$p").part" "$snap/$(basename "$p")" \
      || die "can't write $snap/$(basename "$p") as $SVC_USER"
  done
  kit_stage_clear
}
skip_whisper() { if [ "$SKIP_MODELS" = 1 ]; then echo "--skip-models: the Whisper model is not downloaded"; return 0; fi; return 1; }
inputs_whisper() {
  local k
  for k in whisper_model whisper_repo whisper_revision whisper_model_bin_sha256; do echo "$k=${M[$k]}"; done
  echo "$SVC_HOME"
}
check_whisper() { sha_ok "$(whisper_bin)" "${M[whisper_model_bin_sha256]}"; }
plan_whisper() { echo "${M[whisper_repo]} at ${M[whisper_revision]}, model.bin SHA-256 ${M[whisper_model_bin_sha256]}"; }
do_whisper() {
  local dir bin got snaps
  dir=$(hf_repo_dir)
  bin=$(whisper_bin)
  if kit; then
    kit_whisper "$dir"
  else
    no_net "the Whisper download"
    start_watch "$dir" "${M[whisper_model_bin_bytes]}" "Downloading Whisper ${M[whisper_model]}"
    svc_py -c "$PY_WHISPER" "${M[whisper_model]}" "${M[whisper_revision]}" >/dev/null || { stop_watch; die "the Whisper download failed"; }
    stop_watch
  fi
  [ -f "$bin" ] || die "no model.bin at $bin after the download"
  got=$(sha256_of "$bin")
  if [ "$got" != "${M[whisper_model_bin_sha256]}" ]; then
    rm -rf "$dir/snapshots/${M[whisper_revision]}"
    die "Whisper model.bin SHA-256 mismatch: got $got, pinned ${M[whisper_model_bin_sha256]}; the snapshot was deleted"
  fi
  # One snapshot and no refs/main: the core loads that snapshot by path
  # (domovoi/clients/whisper.py, pinned_snapshot_dir).
  snaps=$(find "$dir/snapshots" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | grep -c .) || snaps=0
  [ "$snaps" = 1 ] || warn "$dir holds $snaps snapshots; the core loads by path only when there is exactly one"
  [ ! -e "$dir/refs/main" ] || warn "$dir/refs/main exists; the core loads the model by name, not the pinned snapshot"
  emit_bytes "${M[whisper_model_bin_bytes]}" "${M[whisper_model_bin_bytes]}" "Downloaded Whisper ${M[whisper_model]}"
  STEP_DONE_MSG="Whisper ${M[whisper_model]} at ${M[whisper_revision]:0:12}"
}

# ─── piper ───────────────────────────────────────────────────────────────

PY_PIPER_INFO='#provision:piper-info
from domovoi.config import settings
from domovoi.clients import tts
print(settings.voice_models_dir)
wanted = [(settings.tts_piper_voice or "").strip()] + [v.model_ref for v in tts.SHIPPED_VOICES]
for voice in dict.fromkeys(v for v in wanted if v and "\n" not in v):
    pin = tts.PIPER_PINS.get(voice)
    print(voice)
    print(pin[0] if pin else "-")
    print(pin[1] if pin else 0)'

# Fetch ahead, whatever the internet answer (PLAN 4.8): provisioning is
# online by definition, so the egress gate is held open for this one call.
PY_PIPER_DOWNLOAD='#provision:piper-download
import sys
from pathlib import Path
from domovoi import egress
from domovoi.clients import tts
d = Path(sys.argv[2])
d.mkdir(parents=True, exist_ok=True)
with egress.override_policy("always"):
    print(tts._piper_download(sys.argv[1], d))'

# Voice ID's speaker model, beside the voices: its file name, SHA-256 and
# size (domovoi/clients/speaker_encoder.py), and the fetch, held open like
# the voices' (download_model checks the size and digest before it moves
# the file into place).
PY_SPEAKER_INFO='#provision:speaker-info
from domovoi.clients import speaker_encoder as se
print(se.MODEL_FILE)
print(se.MODEL_SHA256)
print(se.MODEL_BYTES)'
PY_SPEAKER_DOWNLOAD='#provision:speaker-download
import sys
from pathlib import Path
from domovoi import egress
from domovoi.clients import speaker_encoder as se
with egress.override_policy("always"):
    print(se.download_model(Path(sys.argv[1])))'
# Kit mode (see The offline kit): the same files from the stick, copied off
# it into root's stage first, then checked here, as the service user,
# against the same pins as a download, and moved into place the same way:
# nothing unchecked where the core looks. Each takes the staged file(s).
PY_PIPER_FROM_KIT='#provision:piper-from-kit
import hashlib, os, shutil, sys
from pathlib import Path
from domovoi.clients import tts
voice, onnx_src, json_src, d = sys.argv[1], sys.argv[2], sys.argv[3], Path(sys.argv[4])
onnx_sha, onnx_size, json_blob, json_size = tts.PIPER_PINS[voice]
data = Path(json_src).read_bytes()
if len(data) != json_size or tts._git_blob_sha1(data) != json_blob:
    sys.exit("%s.onnx.json on the offline kit does not match its pin" % voice)
h = hashlib.sha256()
n = 0
with open(onnx_src, "rb") as f:
    for b in iter(lambda: f.read(1 << 20), b""):
        h.update(b)
        n += len(b)
if n != onnx_size or h.hexdigest() != onnx_sha:
    sys.exit("%s.onnx on the offline kit does not match its pin %s" % (voice, onnx_sha))
d.mkdir(parents=True, exist_ok=True)
po, pj = d / (".%s.onnx.part" % voice), d / (".%s.onnx.json.part" % voice)
try:
    shutil.copyfile(onnx_src, po)
    pj.write_bytes(data)
    os.replace(po, d / (voice + ".onnx"))
    os.replace(pj, d / (voice + ".onnx.json"))
finally:
    po.unlink(missing_ok=True)
    pj.unlink(missing_ok=True)
print(d / (voice + ".onnx"))'
PY_SPEAKER_FROM_KIT='#provision:speaker-from-kit
import hashlib, os, shutil, sys
from pathlib import Path
from domovoi.clients import speaker_encoder as se
src, d = sys.argv[1], Path(sys.argv[2])
h = hashlib.sha256()
n = 0
with open(src, "rb") as f:
    for b in iter(lambda: f.read(1 << 20), b""):
        h.update(b)
        n += len(b)
if n != se.MODEL_BYTES or h.hexdigest() != se.MODEL_SHA256:
    sys.exit("%s on the offline kit does not match its pin %s" % (se.MODEL_FILE, se.MODEL_SHA256))
d.mkdir(parents=True, exist_ok=True)
part = d / ("." + se.MODEL_FILE + ".part")
try:
    shutil.copyfile(src, part)
    os.replace(part, d / se.MODEL_FILE)
finally:
    part.unlink(missing_ok=True)
print(d / se.MODEL_FILE)'
# Domovoi's wake word, the household default a new install starts with
# (domovoi/wake_default.py): online the install downloads it (wake-download
# below); from a kit it is put where that download puts it, held to the
# same pin. "check" says whether it is there (status 0), "install SRC" puts
# SRC there.
PY_WAKE_FROM_KIT='#provision:wake-from-kit
import hashlib, os, shutil, sys
from domovoi import wake_default as wd
w = wd.PUBLISHED[wd.NEW_INSTALL_WORD]
if sys.argv[1] == "check":
    sys.exit(0 if wd.published_ready(w.slug) else 1)
src = sys.argv[2]
h = hashlib.sha256()
n = 0
with open(src, "rb") as f:
    for b in iter(lambda: f.read(1 << 20), b""):
        h.update(b)
        n += len(b)
if not w.pinned or n != w.size or h.hexdigest() != w.sha256:
    sys.exit("%s on the offline kit does not match its pin %s" % (w.file, w.sha256))
dest = wd.published_path(w)
dest.parent.mkdir(parents=True, exist_ok=True)
part = dest.with_name("." + dest.name + ".part")
try:
    shutil.copyfile(src, part)
    os.replace(part, dest)
finally:
    part.unlink(missing_ok=True)
print(dest)'
# Online, the wake words a room needs, fetched ahead like the voices,
# whatever the internet answer (owner 2026-12-07: a box that has internet
# gets every needful at install; an offline setup is the kit's job): the
# egress gate is held open for these calls only, and the core keeps "never"
# as it is. Domovoi's wake word (wake_default.fetch_published, held to its
# pinned size and SHA-256, into settings.wake_models_dir) and the
# openWakeWord base models (fetchers.fetch_oww_models, the 17 pinned files,
# into the satellite media cache's oww_models, where Refresh caches puts
# them): a phone in room mode can't wake without the base models, and an
# offline Pi card needs them. Never fatal: the summary says what is
# missing. "check" says whether both are here, each file held to its
# pinned size and SHA-256 (status 0), and writes nothing.
PY_WAKE_DOWNLOAD='#provision:wake-download
import logging, sys
from domovoi import egress
from domovoi import wake_default as wd
from domovoi.satellite_media import cache, fetchers
word = wd.NEW_INSTALL_WORD
if sys.argv[1:] == ["check"]:
    oww = cache.CACHE_ROOT / "oww_models"
    def pinned(name, sha256, size):
        p = oww / name
        return (p.is_file() and not p.is_symlink() and p.stat().st_size == size
                and fetchers._sha256_file(p) == sha256)
    here = all(pinned(n, *pin) for n, pin in fetchers.OWW_MODEL_FILES.items())
    raise SystemExit(0 if here and wd.published_ready(word) else 1)
logging.basicConfig(level=logging.WARNING, format="%(message)s")
with egress.override_policy("always"):
    word_ok, word_says = wd.fetch_published(word)
    oww_ok, oww_says = fetchers.fetch_oww_models()
print("wake word: " + word_says)
print("base wake models: " + oww_says)
raise SystemExit(0 if word_ok and oww_ok else 1)'
# What the install says when they couldn't be fetched: the piper step's
# summary and warning, and again in the finish step. Under "never" the
# core fetches neither and Refresh caches is refused, so that answer gets
# its own words (WAKE_MISSING_NEVER_MSG); WAKE_MISSING_SAY is the one this
# run said.
WAKE_MISSING_MSG="The wake words couldn't be downloaded: the server fetches the Domovoi wake word itself when it can reach the internet, and an admin can get the rest with Refresh caches (Settings, Household, Rooms, prepare a room's SD card)"
WAKE_MISSING_NEVER_MSG="The wake words couldn't be downloaded: run the installer again when this box has internet, or set Internet to Yes or Sometimes (Settings, Privacy, Internet) and press Refresh caches (Settings, Household, Rooms, prepare a room's SD card)"
WAKE_MISSING_SAY=""
# yes, no (couldn't be fetched) or empty (kit mode, or not tried).
WAKE_MODELS=""
wake_ready() { svc_py -c "$PY_WAKE_DOWNLOAD" check >/dev/null 2>&1; }
# fetch_wake_models: the online fetch above; never fatal.
fetch_wake_models() {
  local out=$TMP_DIR/wake-download.out why
  if wake_ready; then WAKE_MODELS=yes; return 0; fi
  no_net "the wake word download"
  emit_frac 900 "Downloading the wake words"
  if svc_py -c "$PY_WAKE_DOWNLOAD" >"$out" 2>&1 && wake_ready; then
    WAKE_MODELS=yes
    log "wake words: $(tr '\n' ' ' <"$out" | scrub_log | cut -c1-400)"
    return 0
  fi
  why=$(grep -v '^[[:space:]]*$' "$out" 2>/dev/null | grep -v ' is here$\| verified in \| is downloaded and verified$' | tail -n 1 | scrub_log | cut -c1-300) || why=""
  WAKE_MODELS=no
  # The household's answer (domovoi/.env, as the env step wrote it), not
  # the install's held-open one.
  if [ "$(internet_policy)" = never ]; then WAKE_MISSING_SAY=$WAKE_MISSING_NEVER_MSG; else WAKE_MISSING_SAY=$WAKE_MISSING_MSG; fi
  warn "$WAKE_MISSING_SAY${why:+ ($why)}"
}
SPEAKER_FILE="" SPEAKER_SHA="" SPEAKER_SIZE=0
speaker_info() {
  local -a lines
  mapfile -t lines < <(svc_py -c "$PY_SPEAKER_INFO") || return 1
  SPEAKER_FILE=${lines[0]:-} SPEAKER_SHA=${lines[1]:-} SPEAKER_SIZE=${lines[2]:-0}
  [[ $SPEAKER_SIZE =~ ^[0-9]+$ ]] || SPEAKER_SIZE=0
  [ -n "$SPEAKER_FILE" ] && [ -n "$SPEAKER_SHA" ]
}
speaker_ok() { sha_ok "$ROOT$PIPER_DIR/$SPEAKER_FILE" "$SPEAKER_SHA"; }

# piper_info: PIPER_DIR, and per voice (the configured one first, then the
# three Domovoi offers) PIPER_VOICES / PIPER_SHAS ("-": no pin) / PIPER_SIZES.
# One value per line, three lines a voice, so a name with spaces (the path
# of an uploaded .onnx) stays whole; an empty name is skipped, and a size
# that isn't a number counts as 0.
PIPER_DIR="" PIPER_VOICES=() PIPER_SHAS=() PIPER_SIZES=()
piper_info() {
  local out i size
  local -a lines
  out=$(svc_py -c "$PY_PIPER_INFO") || return 1
  mapfile -t lines <<<"$out"
  PIPER_DIR=${lines[0]:-}
  PIPER_VOICES=() PIPER_SHAS=() PIPER_SIZES=()
  for ((i = 1; i + 2 < ${#lines[@]} + 1; i += 3)); do
    [ -n "${lines[$i]}" ] || continue
    size=${lines[$((i + 2))]:-0}
    [[ $size =~ ^[0-9]+$ ]] || size=0
    PIPER_VOICES+=("${lines[$i]}") PIPER_SHAS+=("${lines[$((i + 1))]:--}") PIPER_SIZES+=("$size")
  done
  [ -n "$PIPER_DIR" ] && [ ${#PIPER_VOICES[@]} -gt 0 ]
}
inputs_piper() {
  piper_info || return 1
  speaker_info || return 1
  printf '%s\n' "$PIPER_DIR" "${PIPER_VOICES[@]}" "${PIPER_SHAS[@]}" "$SPEAKER_SHA"
}
piper_voice_ok() {  # piper_voice_ok I: voice I is on disk and matches its pin
  sha_ok "$ROOT$PIPER_DIR/${PIPER_VOICES[$1]}.onnx" "${PIPER_SHAS[$1]}" \
    && [ -f "$ROOT$PIPER_DIR/${PIPER_VOICES[$1]}.onnx.json" ]
}
check_piper() {
  local i
  piper_info || return 1
  for i in "${!PIPER_VOICES[@]}"; do
    [ "${PIPER_SHAS[$i]}" = - ] && continue
    piper_voice_ok "$i" || return 1
  done
  speaker_info && speaker_ok || return 1
  # Kit mode: the wake word too, when the kit has it. Online: the wake word
  # and the base wake models, so a run after one that couldn't fetch them
  # (no internet then) tries again, until they are here.
  if kit; then
    ! kit_has "wake/$WAKE_WORD_FILE" || svc_py -c "$PY_WAKE_FROM_KIT" check >/dev/null 2>&1
  else
    wake_ready
  fi
}
# The wake word a new install starts with (wake_default.NEW_INSTALL_WORD),
# as the kit names its file.
WAKE_WORD_FILE=domovoi_v1.onnx
kit_wake_word() {
  if svc_py -c "$PY_WAKE_FROM_KIT" check >/dev/null 2>&1; then return 0; fi
  if ! kit_has "wake/$WAKE_WORD_FILE"; then
    warn "the offline kit has no Domovoi wake word (wake/$WAKE_WORD_FILE): new rooms wake on \"Hey Jarvis\" until it is here (the dashboard says so; an admin can add it later)"
    return 0
  fi
  svc_py -c "$PY_WAKE_FROM_KIT" install "$(kit_stage "wake/$WAKE_WORD_FILE")" >/dev/null \
    || die "the Domovoi wake word on the offline kit failed its check; nothing of it was installed"
  kit_stage_clear
  log "the Domovoi wake word from the offline kit (checked against its pin)"
}
do_piper() {
  local i v total=0 done_bytes=0 got=()
  piper_info || die "could not read the Piper voice setting"
  speaker_info || die "could not read voice ID's speaker model pin"
  for i in "${!PIPER_VOICES[@]}"; do total=$((total + PIPER_SIZES[i])); done
  total=$((total + SPEAKER_SIZE))
  for i in "${!PIPER_VOICES[@]}"; do
    v=${PIPER_VOICES[$i]}
    if [ "${PIPER_SHAS[$i]}" = - ]; then
      warn "the Piper voice '$v' has no pin in PIPER_PINS; the core fetches it on first use, checked against Hugging Face's published digest"
      continue
    fi
    if ! piper_voice_ok "$i"; then
      if kit; then
        kit_has "speech/piper/$v.onnx" && kit_has "speech/piper/$v.onnx.json" \
          || die "The offline kit has no voice $v (speech/piper/$v.onnx and .onnx.json): the kit is not right; make it again"
        svc_py -c "$PY_PIPER_FROM_KIT" "$v" "$(kit_stage "speech/piper/$v.onnx")" "$(kit_stage "speech/piper/$v.onnx.json")" "$PIPER_DIR" >/dev/null \
          || die "the voice $v on the offline kit failed its check; nothing of it was installed"
        kit_stage_clear
      else
        no_net "the Piper voice download ($v)"
        start_watch "$ROOT$PIPER_DIR/.$v.onnx.part" "${PIPER_SIZES[$i]}" "Downloading the voice $v"
        svc_py -c "$PY_PIPER_DOWNLOAD" "$v" "$PIPER_DIR" >/dev/null || { stop_watch; die "the Piper voice download failed ($v)"; }
        stop_watch
      fi
    fi
    sha_ok "$ROOT$PIPER_DIR/$v.onnx" "${PIPER_SHAS[$i]}" || die "$v.onnx does not match its pin ${PIPER_SHAS[$i]}"
    done_bytes=$((done_bytes + PIPER_SIZES[i]))
    emit_bytes "$done_bytes" "$total" "Downloaded the voice $v"
    got+=("$v")
  done
  if ! speaker_ok; then
    if kit; then
      kit_has "speech/speaker/$SPEAKER_FILE" || die "The offline kit has no voice ID model (speech/speaker/$SPEAKER_FILE): the kit is not right; make it again"
      svc_py -c "$PY_SPEAKER_FROM_KIT" "$(kit_stage "speech/speaker/$SPEAKER_FILE")" "$PIPER_DIR" >/dev/null \
        || die "voice ID's model on the offline kit failed its check; nothing of it was installed"
      kit_stage_clear
    else
      no_net "the voice ID model download"
      start_watch "$ROOT$PIPER_DIR/.$SPEAKER_FILE.part" "$SPEAKER_SIZE" "Downloading the voice ID model"
      svc_py -c "$PY_SPEAKER_DOWNLOAD" "$PIPER_DIR" >/dev/null || { stop_watch; die "the voice ID model download failed"; }
      stop_watch
    fi
  fi
  speaker_ok || die "$SPEAKER_FILE does not match its pin $SPEAKER_SHA"
  emit_bytes "$((done_bytes + SPEAKER_SIZE))" "$total" "Downloaded the voice ID model"
  # The wake words: from a kit, Domovoi's (the base models come with the
  # kit's rooms, kit_rooms in the phone-app step); online, both, whatever
  # the internet answer and never fatal (PY_WAKE_DOWNLOAD).
  if kit; then kit_wake_word; else fetch_wake_models; fi
  if [ ${#got[@]} -eq 0 ]; then
    STEP_DONE_MSG="Voice ${PIPER_VOICES[0]} left to the core"
  else
    STEP_DONE_MSG="Voices ${got[*]}"
  fi
  case $WAKE_MODELS in
    yes) STEP_DONE_MSG="$STEP_DONE_MSG, and the wake words" ;;
    no) STEP_DONE_MSG="$STEP_DONE_MSG. $WAKE_MISSING_SAY" ;;
  esac
}

# ─── phone-app ───────────────────────────────────────────────────────────

# The Android app phones install from this server (domovoi/android_app.py):
# the release android/release.json names, from the project's GitHub
# release, each APK held to its pinned size, SHA-256 and release-key
# signature (check_apk) before it is kept, into the core's own cache
# (~/.domovoi/satellite_media/cache/android_app/<versionCode>/). Fetched
# ahead like the voices, whatever the internet answer (owner decision
# 2026-11-15): the egress gate is held open for this one call. Never
# fatal: a box with no internet finishes its install without it, says so
# here and in the finish step, and an admin downloads or uploads it later
# from the dashboard (Settings, Phones & browsers, Get the Domovoi app).
#
# phone-app-info prints, one value a line: here, missing or none (no app
# release yet); then, for here and missing, the version, the release's size
# in bytes and the cache folder.
PY_PHONE_APP_INFO='#provision:phone-app-info
from domovoi import android_app as aa
m = aa.load_manifest()
rel = m.get("release")
if not rel:
    print("none")
else:
    print("here" if aa._complete(m) else "missing")
    print(rel["version_name"])
    print(sum(int(a["size"]) for a in rel["apks"]))
    print(aa._bucket_path(m))'
# Kit mode: each APK on the stick (staged by root) as an admin's upload,
# through accept_upload: kept only if it is one of the release's files
# (size, SHA-256) and signed with the release key (check_apk). The upload
# is a copy in the cache, which accept_upload removes either way.
PY_PHONE_APP_FROM_KIT='#provision:phone-app-from-kit
import shutil, sys, tempfile
from pathlib import Path
from domovoi import android_app as aa
m = aa.load_manifest()
ok = bad = 0
for src in sys.argv[1:]:
    tmp = tempfile.NamedTemporaryFile(dir=aa._bucket(m), prefix=".kit-", suffix=".apk", delete=False)
    tmp.close()
    shutil.copyfile(src, tmp.name)
    try:
        aa.accept_upload(m, Path(tmp.name))
        ok += 1
    except aa.ApkRefused as e:
        bad += 1
        print("refused %s: %s" % (src.rsplit("/", 1)[-1], e))
print("%d app files from the offline kit kept, %d refused" % (ok, bad))
raise SystemExit(0 if aa._complete(m) else 1)'
PY_PHONE_APP_DOWNLOAD='#provision:phone-app-download
import logging
from domovoi import egress
from domovoi import android_app as aa
logging.basicConfig(level=logging.WARNING, format="%(message)s")
m = aa.load_manifest()
with egress.override_policy("always"):
    ok, message = aa.fetch(m)
print(message)
raise SystemExit(0 if ok else 1)'
# What the install says when the app couldn't be put here: the step's
# summary and warning, and again in the finish step.
PHONE_APP_MISSING_MSG="The phone app couldn't be downloaded: this server needs the internet once, at some point, to put it here (or upload it in Settings)"
# yes (on this server), no (couldn't be downloaded) or empty (unknown, or
# no app release yet): the final line's "phone_app".
PHONE_APP=""
PHONE_APP_STATE="" PHONE_APP_VERSION="" PHONE_APP_BYTES=0 PHONE_APP_DIR=""
phone_app_info() {
  local -a lines
  mapfile -t lines < <(svc_py -c "$PY_PHONE_APP_INFO" 2>/dev/null) || return 1
  PHONE_APP_STATE=${lines[0]:-} PHONE_APP_VERSION=${lines[1]:-} PHONE_APP_BYTES=${lines[2]:-0} PHONE_APP_DIR=${lines[3]:-}
  [[ $PHONE_APP_BYTES =~ ^[0-9]+$ ]] || PHONE_APP_BYTES=0
  case $PHONE_APP_STATE in
    none) return 0 ;;
    here|missing) [ -n "$PHONE_APP_VERSION" ] && [ -n "$PHONE_APP_DIR" ] ;;
    *) return 1 ;;
  esac
}
phone_app_mb() { echo "$((($1 + 524288) / 1048576)) MB"; }
inputs_phone_app() { file_sig "$CHECKOUT/android/release.json"; echo "$SVC_HOME"; }
# Already here (a re-run, or an install over an earlier one), or no release
# to fetch: skipped. Missing: fetched again, every run, until it is here.
check_phone_app() {
  # Kit mode: the rooms' files from the kit too (kit_rooms), once per kit.
  if kit && ! kit_rooms_done; then return 1; fi
  phone_app_info || return 1
  case $PHONE_APP_STATE in
    here) PHONE_APP=yes; return 0 ;;
    none) return 0 ;;
  esac
  return 1
}
plan_phone_app() {
  if [ -x "$VENV_PY" ] && phone_app_info; then
    case $PHONE_APP_STATE in
      none) echo "no app release yet (android/release.json): nothing to download" ;;
      here) echo "Domovoi $PHONE_APP_VERSION for phones is already in $PHONE_APP_DIR" ;;
      *) echo "Domovoi $PHONE_APP_VERSION for phones ($(phone_app_mb "$PHONE_APP_BYTES")) from the project's GitHub release into $PHONE_APP_DIR,"
         echo "each APK checked against its pinned size, SHA-256 and the release key; whatever the internet answer; never fatal" ;;
    esac
  else
    echo "the phone app android/release.json names (about 100 MB) from the project's GitHub release, into the core's cache,"
    echo "each APK checked against its pinned size, SHA-256 and the release key; whatever the internet answer; never fatal"
  fi
}
# kit_phone_app OUT: the kit's APKs (phone/*.apk) through accept_upload.
# Status 0 when the release is complete here afterwards; OUT gets what the
# snippet said.
kit_phone_app() {
  local out=$1 p
  local -a apks=()
  while IFS= read -r p; do
    case $p in phone/*.apk) apks+=("$(kit_stage "$p")") ;; esac
  done < <(kit_py list phone/)
  if [ ${#apks[@]} -eq 0 ]; then
    echo "the offline kit has no phone app (phone/)" >"$out"
    return 1
  fi
  emit_frac 300 "Putting the phone app from the offline kit on this server"
  if svc_py -c "$PY_PHONE_APP_FROM_KIT" "${apks[@]}" >"$out" 2>&1 && phone_app_info && [ "$PHONE_APP_STATE" = here ]; then
    kit_stage_clear
    PHONE_APP=yes
    STEP_DONE_MSG="Phone app Domovoi $PHONE_APP_VERSION, from the offline kit"
    log "phone app: $(tail -n 1 "$out")"
    return 0
  fi
  kit_stage_clear
  return 1
}
# ─── rooms from the kit (offline kit P6) ─────────────────────────────────
# What an offline server needs to add rooms (docs/OFFLINE_KIT.md, "Adding
# rooms with no internet"): every file the kit has under rooms/ and the
# openWakeWord models in wake/, staged off the stick by root (checked
# against kit.json), handed to the service user, then put where the core
# serves them by domovoi.kit_rooms, each held to its pin in this checkout
# (a file that isn't is refused and named). Never fatal: a kit made without
# Rooms ticked installs a server that can't add rooms until it is updated
# from one that has them, or gets internet; the dashboard says so.
kit_rooms_done() { svc_py -m domovoi.kit_rooms done "$KIT_VERSION" >/dev/null 2>&1; }
kit_rooms() {
  local p out=$TMP_DIR/kit-rooms.out
  kit_stage_clear
  while IFS= read -r p; do
    case $p in
      # The release's signed manifests: what the Windows room Setup is held
      # to (the release key's word, never a checksum file on the stick).
      rooms/*|release/DomovoiSetup.manifest.json|release/DomovoiSetup.manifest.json.sig|release/DomovoiSetup-mac.manifest.json|release/DomovoiSetup-mac.manifest.json.sig|wake/embedding_model.onnx|wake/melspectrogram.onnx|wake/silero_vad.onnx|wake/hey_jarvis_v0.1.onnx)
        kit_stage "$p" >/dev/null ;;
    esac
  done < <(kit_py list "")
  install -d -m 0755 "$KIT_STAGE"
  chown -R "$SVC_USER" "$KIT_STAGE"
  if svc_py -m domovoi.kit_rooms install "$KIT_STAGE" --version "$KIT_VERSION" --includes "$KIT_INCLUDES" \
      --commit "$KIT_COMMIT" --code-dir "$CHECKOUT" >"$out" 2>&1; then
    log "rooms: $(tail -n 1 "$out" | scrub_log | cut -c1-400)"
    kit_includes rooms || warn "the offline kit was made without Rooms ticked: this server can't add rooms (Raspberry Pis, spare computers) until it is updated from a kit with Rooms, or has internet for a while"
  else
    warn "the rooms' files from the offline kit couldn't be put on this server ($(grep -v '^[[:space:]]*$' "$out" 2>/dev/null | tail -n 1 | scrub_log | cut -c1-300)); adding a room needs internet until it is updated from a kit"
  fi
  kit_stage_clear
}
do_phone_app() {
  local out=$TMP_DIR/phone-app.out why
  if kit; then kit_rooms; fi
  if ! phone_app_info; then
    PHONE_APP=no
    warn "$PHONE_APP_MISSING_MSG (android/release.json could not be read)"
    STEP_DONE_MSG=$PHONE_APP_MISSING_MSG
    return 0
  fi
  case $PHONE_APP_STATE in
    none) PHONE_APP=""; STEP_DONE_MSG="No phone app release yet"; return 0 ;;
    here) PHONE_APP=yes; STEP_DONE_MSG="Phone app Domovoi $PHONE_APP_VERSION already here"; return 0 ;;
  esac
  if kit; then
    kit_phone_app "$out" && return 0
    why=$(grep -v '^[[:space:]]*$' "$out" 2>/dev/null | tail -n 1 | scrub_log | cut -c1-300) || why=""
    PHONE_APP=no
    warn "The phone app couldn't be put on this server from the offline kit${why:+ ($why)}; an admin can upload it later (Settings, Phones & browsers)"
    STEP_DONE_MSG="The phone app isn't on this server: the offline kit's copy couldn't be used"
    return 0
  fi
  no_net "the phone app download"
  start_watch "$ROOT$PHONE_APP_DIR" "$PHONE_APP_BYTES" "Downloading the phone app (Domovoi $PHONE_APP_VERSION)"
  if svc_py -c "$PY_PHONE_APP_DOWNLOAD" >"$out" 2>&1 && phone_app_info && [ "$PHONE_APP_STATE" = here ]; then
    stop_watch
    emit_bytes "$PHONE_APP_BYTES" "$PHONE_APP_BYTES" "Downloaded the phone app"
    PHONE_APP=yes
    STEP_DONE_MSG="Phone app Domovoi $PHONE_APP_VERSION"
    return 0
  fi
  stop_watch
  why=$(grep -v '^[[:space:]]*$' "$out" 2>/dev/null | tail -n 1 | scrub_log | cut -c1-300) || why=""
  PHONE_APP=no
  warn "$PHONE_APP_MISSING_MSG${why:+ ($why)}"
  STEP_DONE_MSG=$PHONE_APP_MISSING_MSG
}

# ─── images ──────────────────────────────────────────────────────────────

# The database's images exactly as domovoi/docker-compose.yml pins them
# (tag@digest), read from the compose file; the search helper's comes with
# the searxng step, and only for always/sometimes.
DB_SERVICES=(postgres flyway)
# Every compose call reads stdin from /dev/null (or, for the read-only
# override below, from a pipe that ends): compose never waits on a question.
compose_refs() { (cd "$CHECKOUT/domovoi" && as_svc docker compose config --images "$@" </dev/null); }
mpd_tag() { local t; t=$(dotenv_get MPD_IMAGE_TAG); printf '%s' "${t:-domovoi-mpd:latest}"; }
mpd_prefix() { local p; p=$(dotenv_get MPD_CONTAINER_PREFIX); printf '%s' "${p:-domovoi-mpd-}"; }
# The image ID the tag names (sha256:...), or nothing.
mpd_image_id() { { as_svc docker image inspect -f '{{.Id}}' "$(mpd_tag)" 2>/dev/null || true; } | tr -d '[:space:]'; }
# mpd_record_field KEY: KEY's value in MPD_RECORD (one key a line, as
# write_mpd_record writes it), or nothing.
mpd_record_field() {
  [ -f "$MPD_RECORD" ] || return 0
  sed -n "s/^  \"$1\": \"\([^\"]*\)\",\{0,1\}\$/\1/p" "$MPD_RECORD" | head -n 1
}
# mpd_build_reason IMAGE_ID: why the music player image must be built now
# (printed), or status 1: keep the image the tag names (IMAGE_ID). Built
# when the tag names none (a first install, or someone removed it), or when
# this script built that very image and Dockerfile.mpd changed since. Any
# other image is kept: one the core or the update unit built follows
# Dockerfile.mpd by itself (apply-update.sh rebuilds it when the file
# changes), and one nobody here built is the container guard's to report,
# not this script's to paper over. Until 2026-10-21 every re-run of this
# step rebuilt (a repair by Setup after any change to the compose file, one
# of the step's inputs); a build that misses Docker's build cache gets a
# new image ID (the apt layer is not reproducible), and the guard reported
# it as "the music player image was replaced outside Domovoi".
mpd_build_reason() {
  if [ -z "$1" ]; then echo "$(mpd_tag) is not there"; return 0; fi
  if [ "$(mpd_record_field image_id)" = "$1" ] \
    && [ "$(mpd_record_field dockerfile_sha256)" != "$(file_sig "$(src_file domovoi/Dockerfile.mpd)")" ]; then
    echo "Dockerfile.mpd changed since this script built $(mpd_tag)"; return 0
  fi
  return 1
}
# read_iid FILE: the image ID a build's --iidfile left in FILE, or nothing:
# read only when FILE is a regular file and not a link, at most 100 bytes.
# FILE sits in the service user's own temporary directory (the build runs
# as that user and writes it); root takes what it reads as data only, and
# records nothing until its own look at the tag agrees (built_image_id).
read_iid() {
  { [ -f "$1" ] && [ ! -L "$1" ]; } || return 0
  { head -c 100 -- "$1" 2>/dev/null || true; } | tr -d '[:space:]'
}

# root_image_ids TAG: what root's own docker CLI says TAG names, with an
# empty DOCKER_CONFIG and no DOCKER_HOST or DOCKER_CONTEXT (nobody's
# context, plugins or credential helpers): its image ID on the first line,
# and on the second, on Docker's containerd image store, the image's config
# digest (what `docker build -q` prints there; on the classic store it
# prints the ID itself). Empty lines when it can't say. The same function
# as scripts/linux/apply-update.sh's.
root_image_ids() {
  local cfg id="" conf=""
  cfg=$(mktemp -d) || { printf '\n\n'; return 0; }
  id=$({ env -u DOCKER_HOST -u DOCKER_CONTEXT DOCKER_CONFIG="$cfg" docker image inspect -f '{{.Id}}' "$1" 2>/dev/null || true; } | tr -d '[:space:]')
  conf=$({ env -u DOCKER_HOST -u DOCKER_CONTEXT DOCKER_CONFIG="$cfg" docker image inspect -f '{{json .Descriptor}}' "$1" 2>/dev/null || true; } \
    | grep -o '"config.digest":"sha256:[0-9a-f]\{64\}"' | grep -o 'sha256:[0-9a-f]\{64\}' | head -n 1 || true)
  rm -rf "$cfg"
  printf '%s\n%s\n' "$id" "$conf"
}
# built_image_id BUILT: the tag's image ID by root's own docker, printed,
# when it agrees with BUILT (what the build's --iidfile held, written by the
# service user's CLI): the ID itself, or its config digest on the
# containerd image store (what an iidfile holds there). Status 1, printing nothing, when they don't agree or either is
# missing.
built_image_id() {
  local built ids id conf
  built=$(printf '%s' "${1-}" | tr -d '[:space:]')
  ids=$(root_image_ids "$(mpd_tag)")
  id=$(printf '%s\n' "$ids" | sed -n 1p)
  conf=$(printf '%s\n' "$ids" | sed -n 2p)
  [[ $id =~ ^sha256:[0-9a-f]{64}$ ]] && [[ $built =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
  [ "$built" = "$id" ] || [ "$built" = "$conf" ] || return 1
  printf '%s\n' "$id"
}
# write_mpd_record IMAGE_ID [INPUT]: MPD_RECORD for the image just built, by
# rename from a temp file beside it (root's, 0644; the core reads it).
# INPUT "verified-copy": built from root's verified copy of the commit (the
# container guard then takes the image on quietly); without it (an image
# loaded from an offline kit, or a run with no verified copy) the guard
# takes it on and flags it for an admin to check (MAINREV G2).
write_mpd_record() {
  local tmp=$MPD_RECORD.tmp input=${2-}
  [[ $1 =~ ^sha256:[0-9a-f]{64}$ ]] || die "docker build of $(mpd_tag) left no image ID (got '$1')"
  {
    printf '{\n'
    printf '  "by": "provision",\n'
    printf '  "image_id": "%s",\n' "$1"
    printf '  "tag": %s,\n' "$(json_str "$(mpd_tag)")"
    printf '  "dockerfile_sha256": "%s",\n' "$(file_sig "$(src_file domovoi/Dockerfile.mpd)")"
    if [ "$input" = verified-copy ]; then printf '  "input": "verified-copy",\n'; fi
    printf '  "built_at": "%s"\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf '}\n'
  } >"$tmp" && chmod 0644 "$tmp" && mv -f "$tmp" "$MPD_RECORD" || die "could not write $MPD_RECORD"
}
# mpd_move_rooms IMAGE_ID: after a build that moved the tag, the rooms'
# players still run the image they were made from (the guard would call
# that a different image). Remove each one that isn't on IMAGE_ID and
# restart a running core: its startup warm recreates them from mpd_rooms on
# the new image, with the same data volumes, and its start takes the new
# image on (the record above vouches for it). What the update unit's
# rebuild-mpd does too. A first install has no rooms and no core running.
mpd_move_rooms() {
  local prefix names n img
  prefix=$(mpd_prefix)
  names=$(as_svc docker ps -a --format '{{.Names}}') || die "docker ps failed"
  for n in $names; do
    [[ $n == "$prefix"* ]] || continue
    img=$({ as_svc docker inspect -f '{{.Image}}' "$n" 2>/dev/null || true; } | tr -d '[:space:]')
    [ "$img" = "$1" ] && continue
    log "removing $n: it runs the previous music player image (the core recreates it on the new one, data volume kept)"
    as_svc docker rm -f "$n" >/dev/null || die "docker rm -f $n failed"
  done
  # Unless it is down: a core still starting ("activating") has read the
  # old image already, and is restarted too.
  local core
  core=$(systemctl is-active domovoi-core.service 2>/dev/null || true)
  if [ -n "$core" ] && [ "$core" != inactive ] && [ "$core" != failed ]; then
    log "restarting domovoi-core: it recreates the rooms' players on the new image and takes the image on"
    systemctl restart domovoi-core.service --no-block \
      || warn "systemctl restart domovoi-core failed; restart it to move the rooms onto the new image"
  fi
}
inputs_images() { file_sig "$CHECKOUT/domovoi/docker-compose.yml"; file_sig "$CHECKOUT/domovoi/Dockerfile.mpd"; mpd_tag; }
check_images() {
  local refs r
  refs=$(compose_refs "${DB_SERVICES[@]}") && [ -n "$refs" ] || return 1
  for r in $refs; do as_svc docker image inspect "$r" >/dev/null 2>&1 || return 1; done
  as_svc docker image inspect "$(mpd_tag)" >/dev/null 2>&1
}
plan_images() {
  if kit; then
    echo "docker load of the offline kit's images; each one domovoi/docker-compose.yml pins for ${DB_SERVICES[*]} must then be there by its digest"
    echo "the music player image ($(mpd_tag)) loaded from the kit when it is missing (a box with no internet can't build it)"
    return 0
  fi
  echo "docker compose pull ${DB_SERVICES[*]} (the digests domovoi/docker-compose.yml pins)"
  echo "docker build -t $(mpd_tag) -f domovoi/Dockerfile.mpd domovoi (only when $(mpd_tag) is missing, or Dockerfile.mpd changed since this script built it)"
}
# Kit mode. The kit's images (images/, `docker save` files) are loaded,
# each copied off the stick first and checked against kit.json; then every
# image the compose file pins for the database must be there by its digest
# (`docker image inspect NAME:TAG@sha256:...` answers only for that image),
# as after a pull. The kit's component names say which is which: the
# compose reference for a pinned image; the music player is the one that
# isn't one (its MPD_IMAGE_TAG on the server that made it, saved under it).
# Digests survive `docker save` / `docker load` only on Docker's containerd
# image store (the default of the Docker 29 this installs; not of a Docker
# upgraded from an older one): kit_image_store checks before loading.
kit_image_store() {
  local st
  st=$(as_svc docker info -f '{{json .DriverStatus}}' 2>/dev/null) || st=""
  [[ $st == *io.containerd.snapshotter* ]] && return 0
  die "Docker on this computer keeps images in its older image store, where the offline kit's images lose the digests this release pins (they are checked by digest). Turn on Docker's containerd image store (\"features\": {\"containerd-snapshotter\": true} in /etc/docker/daemon.json, then sudo systemctl restart docker), then run this again. A new Docker 29 uses it already."
}
# kit_mpd_name REFS WANT: the kit's music player component. kit.json is
# the stick's unsigned word, so the name is held to this house's music
# player tag WANT or the shape domovoi-mpd:<tag>, never "the first image the
# compose file doesn't pin" (review round 7, M2): a component named
# domovoi-wake-trainer:latest, or anything else, is not it.
kit_mpd_name() {
  local refs=$1 want=$2 name
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    if printf '%s\n' "$refs" | grep -qxF -- "$name"; then continue; fi
    if [ "$name" = "$want" ] || [[ $name =~ ^domovoi-mpd:[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]]; then
      printf '%s' "$name"
      return 0
    fi
  done < <(kit_py names container-image)
  return 1
}
# The names a `docker load` archive ($1) would give its images (its
# manifest.json's RepoTags, index.json's image-name annotations), read
# before it is loaded: each must be $2 (REPO:TAG; Docker Hub's
# docker.io/library/ spelling or the bare tag allowed), so a kit's archive
# can't put an image under another name this house runs, such as
# domovoi-tor:latest (review round 7, R7-SUPPLY-2 / R7-OPS-6;
# scripts/linux/apply-update.sh has the same check). Status 0 when all are;
# 1, the others printed, when one isn't; 2 when it can't be read.
ARCHIVE_NAMES_PY='# domovoi:archive-names
import json, posixpath, sys, tarfile
def norm(n):
    for p in ("docker.io/library/", "docker.io/", "library/"):
        if n.startswith(p):
            return n[len(p):]
    return n
want = norm(sys.argv[2])
tag = want.rsplit(":", 1)[1] if ":" in want.rsplit("/", 1)[-1] else "latest"
names = set()
try:
    with tarfile.open(sys.argv[1]) as t:
        for m in t:
            raw = m.name
            base = posixpath.normpath(raw)
            # Every entry, whatever its spelling: no absolute path, no "..",
            # and no old-format "repositories" file (it names images too).
            if raw.startswith("/") or base == ".." or base.startswith("../") or "/../" in "/" + raw + "/":
                print("(an entry outside the archive: %s)" % raw[:80])
                sys.exit(1)
            if posixpath.basename(base) == "repositories":
                print("(an old-format repositories file)")
                sys.exit(1)
            if base not in ("manifest.json", "index.json"):
                continue
            if not m.isfile() or m.size > 4 * 1024 * 1024:
                sys.exit(2)
            d = json.load(t.extractfile(m))
            if base == "manifest.json":
                for e in d:
                    names.update(e.get("RepoTags") or [])
            else:
                for e in d.get("manifests") or []:
                    a = e.get("annotations") or {}
                    for k in ("io.containerd.image.name", "org.opencontainers.image.ref.name"):
                        if a.get(k):
                            names.add(a[k])
except (OSError, ValueError, AttributeError, TypeError, tarfile.TarError):
    sys.exit(2)
bad = sorted(n for n in names if not isinstance(n, str) or (norm(n) != want and n != tag))
for n in bad:
    print(n)
if not names:
    print("(no name at all)")
sys.exit(1 if bad or not names else 0)
'
# kit_load_image NAME: every archive of the kit's component NAME, each read
# first (ARCHIVE_NAMES_PY: only NAME, its digest dropped), then loaded.
# kit_image_tags: every REPO:TAG Docker holds and its image ID, "TAG ID" a
# line. kit_undo_extra_tags BEFORE WANT: after a load, any tag added or
# moved other than WANT is put back (removed, or back on its earlier image)
# and logged: the second guard behind ARCHIVE_NAMES_PY (review round 7, M1;
# scripts/linux/apply-update.sh has the same two).
# Status 1 from kit_image_tags when Docker can't list them: an empty list
# is never taken for "no images" (the undo would remove every tag).
kit_image_tags() {
  local out
  out=$(as_svc docker image ls --no-trunc --format '{{.Repository}}:{{.Tag}} {{.ID}}' 2>/dev/null) || return 1
  printf '%s\n' "$out" | grep -v '^<none>' | sort || true
}
kit_undo_extra_tags() {
  local before=$1 want=${2#docker.io/library/} after tag id old err
  after=$(kit_image_tags) || die "Docker can't list its images after loading the offline kit's ${2}, so its tags weren't checked"
  while read -r tag id; do
    [ -n "$tag" ] && [ "${tag#docker.io/library/}" != "$want" ] || continue
    old=$(printf '%s\n' "$before" | awk -v t="$tag" '$1 == t { print $2; exit }')
    [ "$old" != "$id" ] || continue
    if [ -n "$old" ]; then
      if err=$(as_svc docker tag "$old" "$tag" 2>&1); then
        warn "the offline kit's image archive moved $tag: put back on ${old:0:19}"
      else
        warn "the offline kit's image archive moved $tag, and putting it back on ${old:0:19} failed: ${err:0:200}"
      fi
    else
      if err=$(as_svc docker rmi "$tag" 2>&1); then
        warn "the offline kit's image archive added $tag: removed"
      else
        warn "the offline kit's image archive added $tag, and removing it failed: ${err:0:200}"
      fi
    fi
  done <<<"$after"
}
kit_load_image() {
  local name=$1 p f out before
  while IFS= read -r p; do
    [ -n "$p" ] || continue
    f=$(kit_stage "$p")
    out=$("$KIT_PY" -I -c "$ARCHIVE_NAMES_PY" "$f" "${name%@*}" 2>/dev/null) \
      || die "The offline kit's $p is not just ${name%@*}${out:+ (it names: $(printf '%s' "$out" | tr '\n' ' ' | cut -c1-200))}, or can't be read, so nothing was loaded: the stick was changed or damaged; make the kit again"
    before=$(kit_image_tags) || die "Docker can't list its images, so the offline kit's $p wasn't loaded"
    out=$(as_svc docker load -i "$f" 2>&1) || die "docker load of the offline kit's $p failed: $(printf '%s' "$out" | tail -n 1)"
    log "docker load $p: $(printf '%s' "$out" | tr '\n' ' ')"
    kit_undo_extra_tags "$before" "${name%@*}"
    rm -f -- "$f"
  done < <(kit_py files container-image "$name")
}
kit_images() {
  local name ref refs
  emit_frac 50 "Loading the database images from the offline kit"
  refs=$(compose_refs "${DB_SERVICES[@]}") && [ -n "$refs" ] || die "docker compose config --images named no database images"
  kit_image_store
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    # Only what this release pins: anything else on the kit stays there.
    if printf '%s\n' "$refs" | grep -qxF -- "$name"; then kit_load_image "$name"; fi
  done < <(kit_py names container-image)
  for ref in $refs; do
    as_svc docker image inspect "$ref" >/dev/null 2>&1 \
      || die "The offline kit has no $ref (or it is not that image: its digest is not the one domovoi/docker-compose.yml pins): the kit is not right; make it again"
    log "$ref is here, at the digest the compose file pins"
  done
  kit_stage_clear
}
# kit_mpd_image: the music player image the house that made the kit built
# (pinned by nothing but its Dockerfile.mpd, the same release's), loaded
# and tagged as this box names it. Prints its image ID.
kit_mpd_image() {
  local tag loaded name comp
  tag=$(mpd_tag)
  comp=$(kit_mpd_name "$(compose_refs "${DB_SERVICES[@]}")" "$tag") \
    || die "The offline kit has no music player image named $tag or domovoi-mpd:<tag> (images/), and without internet it can't be built here: make the kit again"
  name=$comp
  [[ $name == *:* ]] || name=$name:latest
  kit_load_image "$comp" >&2
  loaded=$(as_svc docker image inspect -f '{{.Id}}' "$name" 2>/dev/null | tr -d '[:space:]') \
    || die "the offline kit's music player image loaded, but there is no $name"
  [ -n "$loaded" ] || die "the offline kit's music player image loaded, but there is no $name"
  if [ "$tag" != "$name" ]; then
    as_svc docker tag "$name" "$tag" || die "docker tag $name $tag failed"
  fi
  kit_stage_clear
  printf '%s' "$loaded"
}
do_images() {
  local tag cur new why built iiddir ctx input
  # Pulled here rather than at domovoi-db's first start, where the download
  # would have no progress and the start step would wait on it.
  if kit; then
    kit_images
  else
    no_net "docker compose pull ${DB_SERVICES[*]}"
    emit_frac 50 "Downloading the database images"
    (cd "$CHECKOUT/domovoi" && as_svc docker compose pull "${DB_SERVICES[@]}" </dev/null) || die "docker compose pull ${DB_SERVICES[*]} failed"
  fi
  tag=$(mpd_tag)
  cur=$(mpd_image_id)
  if ! why=$(mpd_build_reason "$cur"); then
    log "keeping $tag ($cur): this script builds it only when it is missing or when Dockerfile.mpd changed since it built it"
    check_images || die "the database images are not there after the pull"
    STEP_DONE_MSG="Images ready ($tag kept)"
    return 0
  fi
  if kit; then
    log "loading $tag from the offline kit: $why"
    emit_frac 500 "Loading the music player from the offline kit"
    built=$(kit_mpd_image)
    check_images || die "the database images or $tag are not there after loading them from the offline kit"
    if new=$(built_image_id "$built"); then
      write_mpd_record "$new"
    else
      rm -f "$MPD_RECORD"
      new=$(mpd_image_id)
      warn "the music player image loaded from the offline kit is $built and root's docker says $tag names ${new:-no image}; not recorded for the container guard, which will report the image"
    fi
    if [ -n "$new" ] && [ "$new" != "$cur" ]; then mpd_move_rooms "$new"; fi
    STEP_DONE_MSG="Images ready (loaded from the offline kit)"
    return 0
  fi
  no_net "docker build of $tag"
  log "building $tag: $why"
  # Exactly what domovoi/mpd_provisioner.py _build_image runs, ahead of the
  # core's first boot (which would build it with no progress, and not at
  # all on a box without internet).
  emit_frac 500 "Building the music player"
  # The build's progress goes to the log as before; its image ID comes from
  # --iidfile, in a directory the service user makes for itself, read here
  # by root (read_iid) and checked against root's own look at the tag
  # before it is recorded.
  iiddir=$(as_svc mktemp -d) || die "could not make a temporary directory as $SVC_USER"
  # Built from root's verified copy of the commit (security review round 7,
  # MAINREV P2), never the checkout's working tree: the service user can
  # edit that, and root's record below vouches for the image to the
  # container guard. The copy is root's, 0755/0644, so the service user's
  # CLI can read it to send the build context. Before there is a copy (a
  # dry run, a checkout with no .git) src_file names the checkout's file.
  ctx=$(dirname "$(src_file domovoi/Dockerfile.mpd)")
  if [ -n "$SRC" ]; then input=verified-copy; else input=""; fi
  if ! (cd "$ctx" && as_svc docker build --progress=plain --iidfile "$iiddir/iid" -t "$tag" -f "$ctx/Dockerfile.mpd" "$ctx"); then
    as_svc rm -rf -- "$iiddir" || true
    die "docker build of $tag failed"
  fi
  built=$(read_iid "$iiddir/iid")
  as_svc rm -rf -- "$iiddir" || true
  check_images || die "the database images or $tag are not there after the pull and build"
  if new=$(built_image_id "$built"); then
    # Recorded before anything else, so a core that starts now finds it.
    write_mpd_record "$new" "$input"
  else
    # Never a record of an image this run can't vouch for, nor a stale
    # one: the container guard will report the new image, for an admin.
    rm -f "$MPD_RECORD"
    new=$(mpd_image_id)
    [[ $built =~ ^sha256:[0-9a-f]{64}$ ]] || built="no image ID"
    warn "the build of $tag wrote $built and root's docker says the tag names ${new:-no image}; not recorded for the container guard, which will report the image"
  fi
  if [ -n "$new" ] && [ "$new" != "$cur" ]; then mpd_move_rooms "$new"; fi
  STEP_DONE_MSG="Images ready ($tag built)"
}

# ─── searxng ─────────────────────────────────────────────────────────────

internet_policy() { svc_py -m domovoi.egress --print-policy 2>/dev/null | tr -d '[:space:]'; }
searxng_running() { [ "$(as_svc docker inspect -f '{{.State.Running}}' domovoi-searxng 2>/dev/null)" = true ]; }

# What the running container has at /etc/searxng: false (read-only), true
# (read-write: an entry from before 2026-10-22), or nothing.
searxng_mount_rw() {
  as_svc docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/searxng"}}{{.RW}}{{end}}{{end}}' domovoi-searxng 2>/dev/null
}
# Does the checkout's compose entry mount domovoi/searxng read-only (as
# since 2026-10-22)? An older checkout's mounts it read-write, and the
# image's entrypoint, as root, then chowns the folder to its own user: the
# service user's next pull can't replace settings.yml (the
# checkout-owner block above). Until the dashboard's update brings the new
# entry, the helper is started with this on top of it, from stdin.
searxng_entry_fixed() {
  grep -Eq '^[[:space:]]*-[[:space:]]*"?\./searxng:/etc/searxng:ro"?[[:space:]]*$' "$CHECKOUT/domovoi/docker-compose.yml" 2>/dev/null
}
SEARXNG_READONLY_OVERRIDE='services:
  searxng:
    volumes:
      - ./searxng:/etc/searxng:ro
    environment:
      FORCE_OWNERSHIP: "false"
'

inputs_searxng() { internet_policy || echo unknown; file_sig "$CHECKOUT/domovoi/docker-compose.yml"; }
check_searxng() {
  if kit; then ! searxng_running; return; fi
  case $(internet_policy) in
    always|sometimes) searxng_running && [ "$(searxng_mount_rw)" != true ] ;;
    never) ! searxng_running ;;
    *) return 0 ;;
  esac
}
plan_searxng() { echo "started for always and sometimes (the compose file's pinned image), stopped for never"; }
do_searxng() {
  local policy
  policy=$(internet_policy) || policy=""
  if kit && [ "$policy" != never ]; then
    # Not on an offline kit (AGPL, and of no use without internet).
    log "the search helper is not on the offline kit, so it stays off; Domovoi's web answers need it (an update with internet brings it)"
    STEP_DONE_MSG="Search helper not installed (not on the offline kit)"
    return 0
  fi
  case $policy in
    always|sometimes)
      no_net "the search helper's image (docker compose up searxng)"
      # The compose file's own digest-pinned image; restart: unless-stopped
      # keeps it up across reboots (LINUX_HOST.md, Internet or not).
      if searxng_entry_fixed; then
        (cd "$CHECKOUT/domovoi" && as_svc docker compose up -d --no-deps searxng </dev/null) || die "docker compose up -d searxng failed"
      else
        log "the checkout's compose file mounts domovoi/searxng read-write (from before 2026-10-22), and the search helper would take the folder over again: started with it read-only until the dashboard's next update brings the new entry"
        (cd "$CHECKOUT/domovoi" && printf '%s' "$SEARXNG_READONLY_OVERRIDE" \
          | as_svc docker compose -f docker-compose.yml -f - up -d --no-deps searxng) || die "docker compose up -d searxng failed"
      fi
      STEP_DONE_MSG="Search helper running (internet: $policy)"
      ;;
    never)
      if searxng_running; then as_svc docker stop domovoi-searxng >/dev/null; fi
      log "the internet answer is never: the search helper stays off"
      STEP_DONE_MSG="Search helper off (internet: never)"
      ;;
    *)
      log "the internet question is unanswered: the search helper is left to Settings, Privacy, Internet"
      STEP_DONE_MSG="Search helper left as it is"
      ;;
  esac
}

# ─── os-jobs ─────────────────────────────────────────────────────────────

# Ubuntu's own background jobs, set to the internet answer by the helper
# the update unit runs too (scripts/linux/os-jobs.sh says what it masks and
# when): for never, the updaters, news and crash-report timers are masked;
# for always and sometimes they run as shipped; on WSL wsl-pro and snapd
# are disabled and masked whatever the answer. Run from the verified copy,
# as install-update-unit.sh is.
os_jobs_script() { src_file scripts/linux/os-jobs.sh; }

# update_default KEY: the last KEY= value in /etc/default/domovoi-update,
# quotes and blanks stripped; nothing when the file or the key is missing.
update_default() {
  [ -f "$UPDATE_DEFAULTS" ] || return 0
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" "$UPDATE_DEFAULTS" | tail -n 1 | tr -d '\r"'"'"'[:space:]'
}

# DOMOVOI_MANAGE_OS_JOBS=0 (or false/no/off) in /etc/default/domovoi-update
# leaves Ubuntu's jobs to the administrator, here as in the update unit.
skip_os_jobs() {
  local v
  v=$(update_default DOMOVOI_MANAGE_OS_JOBS)
  case ${v,,} in
    0|false|no|off) echo "DOMOVOI_MANAGE_OS_JOBS=$v in /etc/default/domovoi-update: Ubuntu's background jobs are left to the administrator" ;;
    *) return 1 ;;
  esac
}
os_jobs() { bash "$(os_jobs_script)" --internet "$1" --wsl "$([ "$WSL" = 1 ] && echo yes || echo no)" "${@:2}"; }

inputs_os_jobs() { internet_policy || echo unknown; echo "wsl=$WSL"; file_sig "$(os_jobs_script)"; }
check_os_jobs() { local p; p=$(internet_policy) || p=""; [ -f "$(os_jobs_script)" ] && os_jobs "$p" --check >/dev/null 2>&1; }
plan_os_jobs() {
  echo "never: mask apt-daily, apt-daily-upgrade, unattended-upgrades, motd-news, ua-timer, apport-autoreport, snapd.snap-repair"
  echo "always/sometimes: unmask what an earlier never masked"
  if [ "$WSL" = 1 ]; then echo "WSL, any answer: disable and mask wsl-pro.service and snapd"; fi
}
do_os_jobs() {
  local policy
  [ -f "$(os_jobs_script)" ] || die "the checkout has no scripts/linux/os-jobs.sh"
  policy=$(internet_policy) || policy=""
  os_jobs "$policy" || die "scripts/linux/os-jobs.sh stopped (its output above says why)"
  case $policy in
    never) STEP_DONE_MSG="Ubuntu's updaters and reports off (internet: never)" ;;
    always|sometimes) STEP_DONE_MSG="Ubuntu's background jobs as shipped (internet: $policy)" ;;
    *) STEP_DONE_MSG="Ubuntu's background jobs left as they are (internet unanswered)" ;;
  esac
}

# ─── units ───────────────────────────────────────────────────────────────

SHIPPED_UNITS=(domovoi-db.service domovoi-core.service domovoi-web.service)
SLEEP_TARGETS=(sleep.target suspend.target hibernate.target hybrid-sleep.target)
# The journal on disk, so what the core logs (its loop watchdog's report
# included) survives a power cycle (incident 2026-10-14). The update unit
# installs the same file (apply-update.sh, reconcile_journal).
JOURNALD_DROPIN=$ROOT/etc/systemd/journald.conf.d/50-domovoi.conf
journald_dropin_src() { src_file scripts/linux/units/journald-domovoi.conf; }
# DOMOVOI_MANAGE_DOCKER_LOGS=0 (or false/no/off) in
# /etc/default/domovoi-update leaves Docker's log settings alone, here as in
# updates.
manage_docker_logs() {
  local v
  v=$(update_default DOMOVOI_MANAGE_DOCKER_LOGS)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}

# Docker's default log cap (scripts/linux/docker-log-default.py), where a
# Docker Engine is installed. Docker is not restarted, and a failure only
# warns: the next update tries again.
install_docker_log_default() {
  local out
  if ! manage_docker_logs; then log "Docker's log settings left as they are (DOMOVOI_MANAGE_DOCKER_LOGS in /etc/default/domovoi-update)"; return 0; fi
  [ -x "$ROOT/usr/bin/dockerd" ] || return 0
  if out=$(python3 -I "$(src_file scripts/linux/docker-log-default.py)" --config "$ROOT/etc/docker/daemon.json" \
      --state-dir "$ROOT/var/lib/domovoi-docker-logs" 2>&1); then
    log "$(printf '%s\n' "$out" | tail -n 1)"
  else
    warn "$(printf '%s\n' "$out" | tail -n 1)"
  fi
}

# DOMOVOI_MANAGE_JOURNAL=0 (or false/no/off) in /etc/default/domovoi-update:
# the administrator decides where the journal lives, here as in updates.
manage_journal() {
  local v
  v=$(update_default DOMOVOI_MANAGE_JOURNAL)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}

# The file-cache trim (scripts/linux/cache-trim.py; docs/LINUX_HOST.md, "The
# file-cache trim"): root's copy of the script, in a folder only root can
# write, and its service and timer, the timer enabled. The update unit
# installs the same files (apply-update.sh, reconcile_cache_trim), so an
# install from before it gets them there. DOMOVOI_MANAGE_CACHE_TRIM=0 (or
# false/no/off) in /etc/default/domovoi-update leaves them alone.
# Memory use (1.6.0): also domovoi-cache-trim-now.path (enabled), which runs
# the same trim when the core touches /var/lib/domovoi-cache-trim/request/now
# after a big job; that request/ folder is the service user's, its parent
# root's (0755), never a link.
CACHE_TRIM_LIB=$ROOT/usr/local/lib/domovoi-cache-trim/cache-trim.py
CACHE_TRIM_UNITS=(domovoi-cache-trim.service domovoi-cache-trim.timer domovoi-cache-trim-now.path)
CACHE_TRIM_PATH_UNIT=domovoi-cache-trim-now.path
CACHE_TRIM_DIR=$ROOT/var/lib/domovoi-cache-trim
manage_cache_trim() {
  local v
  v=$(update_default DOMOVOI_MANAGE_CACHE_TRIM)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}
cache_trim_inputs() {
  local u
  if ! manage_cache_trim; then echo "cache trim: left alone"; return 0; fi
  cat "$(src_file scripts/linux/cache-trim.py)" 2>/dev/null
  for u in "${CACHE_TRIM_UNITS[@]}"; do cat "$(src_file "scripts/linux/units/$u")" 2>/dev/null; done
  echo "request folder: $SVC_USER"
}
cache_trim_in_place() {
  local u
  manage_cache_trim || return 0
  cmp -s "$(src_file scripts/linux/cache-trim.py)" "$CACHE_TRIM_LIB" || return 1
  for u in "${CACHE_TRIM_UNITS[@]}"; do cmp -s "$(src_file "scripts/linux/units/$u")" "$UNIT_DIR/$u" || return 1; done
  [ -d "$CACHE_TRIM_DIR/request" ] && [ ! -L "$CACHE_TRIM_DIR/request" ] || return 1
  as_svc test -O "$CACHE_TRIM_DIR/request" 2>/dev/null || return 1
  if systemd_running; then
    systemctl is-enabled --quiet domovoi-cache-trim.timer 2>/dev/null || return 1
    systemctl is-enabled --quiet "$CACHE_TRIM_PATH_UNIT" 2>/dev/null || return 1
  fi
}
install_cache_trim() {
  local u src changed=0
  if ! manage_cache_trim; then log "the file-cache trim left as it is (DOMOVOI_MANAGE_CACHE_TRIM in /etc/default/domovoi-update)"; return 0; fi
  src=$(src_file scripts/linux/cache-trim.py)
  [ -f "$src" ] || die "the checkout has no scripts/linux/cache-trim.py"
  install -d -m 0755 "$(dirname "$CACHE_TRIM_LIB")" || die "can't create $(dirname "$CACHE_TRIM_LIB")"
  chmod 0755 "$(dirname "$CACHE_TRIM_LIB")" && chown root:root "$(dirname "$CACHE_TRIM_LIB")" \
    || die "can't make $(dirname "$CACHE_TRIM_LIB") root's alone"
  if write_if_changed "$CACHE_TRIM_LIB" 0644 <"$src"; then changed=1; fi
  for u in "${CACHE_TRIM_UNITS[@]}"; do
    [ -f "$(src_file "scripts/linux/units/$u")" ] || die "the checkout has no scripts/linux/units/$u"
    if write_if_changed "$UNIT_DIR/$u" 0644 <"$(src_file "scripts/linux/units/$u")"; then changed=1; fi
  done
  # The state folder root's; the doorbell's request/ folder in it the
  # service user's (never a link: a link there is taken away first).
  install -d -m 0755 "$CACHE_TRIM_DIR" || die "can't create $CACHE_TRIM_DIR"
  chmod 0755 "$CACHE_TRIM_DIR" && chown root:root "$CACHE_TRIM_DIR" || die "can't make $CACHE_TRIM_DIR root's"
  if [ -L "$CACHE_TRIM_DIR/request" ]; then rm -f "$CACHE_TRIM_DIR/request"; fi
  install -d -m 0755 "$CACHE_TRIM_DIR/request" || die "can't create $CACHE_TRIM_DIR/request"
  chown "$SVC_USER:" "$CACHE_TRIM_DIR/request" && chmod 0755 "$CACHE_TRIM_DIR/request" \
    || die "can't give $CACHE_TRIM_DIR/request to $SVC_USER"
  if [ "$changed" = 1 ]; then
    log "installed the file-cache trim (/usr/local/lib/domovoi-cache-trim/cache-trim.py, domovoi-cache-trim.timer, $CACHE_TRIM_PATH_UNIT)"
  fi
  # Enabled whenever it isn't, not only when a file changed.
  if systemd_running && { [ "$changed" = 1 ] || ! systemctl is-enabled --quiet domovoi-cache-trim.timer 2>/dev/null; }; then
    { systemctl daemon-reload && systemctl enable --now domovoi-cache-trim.timer; } \
      || warn "domovoi-cache-trim.timer could not be enabled; the file cache is not trimmed until it is"
  fi
  if systemd_running && { [ "$changed" = 1 ] || ! systemctl is-enabled --quiet "$CACHE_TRIM_PATH_UNIT" 2>/dev/null; }; then
    systemctl reset-failed "$CACHE_TRIM_PATH_UNIT" >/dev/null 2>&1 || true
    { systemctl daemon-reload && systemctl enable --now "$CACHE_TRIM_PATH_UNIT"; } \
      || warn "$CACHE_TRIM_PATH_UNIT could not be enabled; the file cache is trimmed every 2 minutes only"
  fi
}

# Friend Houses' firewall (scripts/linux/fh-firewall.sh; docs/LINUX_HOST.md,
# "Friend Houses' firewall"): root's copy of the script and its unit, the
# unit enabled and started. It keeps the Tor container Friend Houses runs
# (when an admin turns it on) off this box's own ports and the home
# network: threat-model finding 22. Installed whether or not Friend Houses
# is ever turned on, so the fence is there before the network is. The
# update unit installs the same files (apply-update.sh,
# reconcile_fh_firewall). DOMOVOI_MANAGE_FH_FIREWALL=0 (or false/no/off)
# in /etc/default/domovoi-update leaves them to the administrator.
FH_FIREWALL_LIB=$ROOT/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh
FH_FIREWALL_UNIT=domovoi-fh-firewall.service
manage_fh_firewall() {
  local v
  v=$(update_default DOMOVOI_MANAGE_FH_FIREWALL)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}
fh_firewall_inputs() {
  if ! manage_fh_firewall; then echo "fh firewall: left alone"; return 0; fi
  cat "$(src_file scripts/linux/fh-firewall.sh)" 2>/dev/null
  cat "$(src_file "scripts/linux/units/$FH_FIREWALL_UNIT")" 2>/dev/null
}
fh_firewall_in_place() {
  manage_fh_firewall || return 0
  cmp -s "$(src_file scripts/linux/fh-firewall.sh)" "$FH_FIREWALL_LIB" || return 1
  cmp -s "$(src_file "scripts/linux/units/$FH_FIREWALL_UNIT")" "$UNIT_DIR/$FH_FIREWALL_UNIT" || return 1
  if systemd_running; then systemctl is-enabled --quiet "$FH_FIREWALL_UNIT" 2>/dev/null || return 1; fi
}
install_fh_firewall() {
  local src changed=0
  if ! manage_fh_firewall; then log "Friend Houses' firewall left as it is (DOMOVOI_MANAGE_FH_FIREWALL in /etc/default/domovoi-update)"; return 0; fi
  src=$(src_file scripts/linux/fh-firewall.sh)
  [ -f "$src" ] || die "the checkout has no scripts/linux/fh-firewall.sh"
  [ -f "$(src_file "scripts/linux/units/$FH_FIREWALL_UNIT")" ] || die "the checkout has no scripts/linux/units/$FH_FIREWALL_UNIT"
  install -d -m 0755 "$(dirname "$FH_FIREWALL_LIB")" || die "can't create $(dirname "$FH_FIREWALL_LIB")"
  chmod 0755 "$(dirname "$FH_FIREWALL_LIB")" && chown root:root "$(dirname "$FH_FIREWALL_LIB")"     || die "can't make $(dirname "$FH_FIREWALL_LIB") root's alone"
  if write_if_changed "$FH_FIREWALL_LIB" 0755 <"$src"; then changed=1; fi
  if write_if_changed "$UNIT_DIR/$FH_FIREWALL_UNIT" 0644 <"$(src_file "scripts/linux/units/$FH_FIREWALL_UNIT")"; then changed=1; fi
  if [ "$changed" = 1 ]; then
    log "installed Friend Houses' firewall (/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh, $FH_FIREWALL_UNIT)"
  fi
  # Enabled (and its rules applied) whenever it isn't, and started again
  # when a file changed so the new rules apply now.
  if systemd_running && { [ "$changed" = 1 ] || ! systemctl is-enabled --quiet "$FH_FIREWALL_UNIT" 2>/dev/null; }; then
    # enable --now starts it when it isn't running; try-restart applies
    # changed rules when it already was (a first run restarts nothing).
    { systemctl daemon-reload && systemctl enable --now "$FH_FIREWALL_UNIT"         && { [ "$changed" = 0 ] || systemctl try-restart "$FH_FIREWALL_UNIT"; }; }       || warn "$FH_FIREWALL_UNIT could not be started; Friend Houses' Tor container is not fenced off until it is"
  fi
}

# A shipped unit with this box's checkout, home and user (docs/LINUX_HOST.md,
# Make it an appliance: "change User=, WorkingDirectory=, ExecStart=,
# Environment=HOME= and the ReadWritePaths= / BindPaths= lines").
unit_text() {
  local co home
  co=$(sed_repl "$CHECKOUT")
  home=$(sed_repl "$SVC_HOME")
  sed -e "s#/opt/domovoi#$co#g" -e "s#/home/domovoi#$home#g" -e "s#^User=domovoi\$#User=$SVC_USER#" \
    "$(src_file "scripts/linux/units/$1")"
}

restart_grant() {
  echo "$SVC_USER ALL=(root) NOPASSWD: $SYSTEMCTL_PATH --no-block restart domovoi-core.service domovoi-web.service"
}

# Media outside the paths the units already let core and web write
# (LINUX_HOST.md "Media somewhere else"): one drop-in for both.
media_dropin_text() {
  local name p extra=()
  [ "$WSL" = 0 ] || return 0
  for name in "${MEDIA_NAMES[@]}"; do
    p=${MEDIA_SRC[$name]}
    # systemd reads % as a specifier (systemd.unit(5)): %% is a plain %.
    case $p/ in "$CHECKOUT"/*|/mnt/*|/media/*|/run/media/*|/srv/*|"$SVC_HOME"/*) ;; *) extra+=("-${p//%/%%}") ;; esac
  done
  [ "${#extra[@]}" -gt 0 ] || return 0
  printf '[Service]\n# Written by scripts/linux/provision.sh for --media folders.\nReadWritePaths=%s\n' "${extra[*]}"
}

# >>> docker-media-order block >>>
# The same text in scripts/linux/provision.sh and scripts/linux/apply-update.sh,
# character for character (domovoi/tests/test_docker_media_order.py holds the
# two together): provision.sh's units step installs the drop-in, and the
# update unit installs it on a box provisioned before it existed.
#
# Docker starts after the media folders /etc/fstab's Domovoi block mounts
# (a WSL install's drvfs folders). Their lines say nofail, which also takes
# away their ordering before local-fs.target (systemd.mount(5)), so nothing
# kept dockerd from restoring the rooms' music players before the music
# folder was there. A start then fails (exit code 128: "make mountpoint
# /music/podcasts: read-only file system" on the empty mount point) and
# Docker never retries a failed start, restart policy or not: the failure
# that kept every room of a house down for 14 hours on 2026-11-11 (there
# from a placeholder folder gone from the music folder; this order closes
# the other way to it). Wants=, not Requires=: a folder that is missing (a
# USB drive unplugged) still never keeps Docker, and with it all of
# Domovoi, from starting.

# docker_media_mount_unit PATH: the mount unit systemd names for PATH
# (systemd-escape --path --suffix=mount, without needing it).
docker_media_mount_unit() {
  local p=${1#/} out="" c i
  p=${p%/}
  for ((i = 0; i < ${#p}; i++)); do
    c=${p:i:1}
    case $c in
      /) out+=- ;;
      [A-Za-z0-9:_]) out+=$c ;;
      .) if [ "$i" -eq 0 ]; then out+='\x2e'; else out+=.; fi ;;
      *) out+=$(printf '\\x%02x' "'$c") ;;
    esac
  done
  printf '%s.mount\n' "$out"
}

# docker_media_dropin_text FSTAB: the drop-in for docker.service, or
# nothing when FSTAB has no Domovoi media block (bare metal, no folders).
docker_media_dropin_text() {
  local fstab=$1 t units=()
  [ -f "$fstab" ] || return 0
  while IFS= read -r t; do
    [ -n "$t" ] && units+=("$(docker_media_mount_unit "$t")")
  done < <(awk -v b="# BEGIN Domovoi media folders (scripts/linux/provision.sh rewrites this block)" \
    -v e="# END Domovoi media folders" \
    '$0==b{in_b=1; next} $0==e{in_b=0; next} in_b && NF>=2 && $1 !~ /^#/ {print $2}' "$fstab")
  [ "${#units[@]}" -gt 0 ] || return 0
  printf '%s\n' \
    "# Written by Domovoi (scripts/linux/provision.sh, scripts/linux/apply-update.sh)." \
    "# Docker starts after the media folders in /etc/fstab's Domovoi block, so" \
    "# the rooms' music players it restores at boot find their music folder." \
    "# Wants=, not Requires=: a missing folder never keeps Docker from starting." \
    "[Unit]" \
    "Wants=${units[*]}" \
    "After=${units[*]}"
}
# <<< docker-media-order block <<<

# Where the units step puts it (beside any drop-in of the household's own).
DOCKER_MEDIA_DROPIN=$UNIT_DIR/docker.service.d/50-domovoi-media.conf

# The locked-down document worker (DOC-2; scripts/linux/doc-sandbox.sh,
# docs/LINUX_HOST.md, "The document worker"): documents are read and pages
# drawn by a throwaway user with no network. The update unit installs the
# same (apply-update.sh, reconcile_doc_sandbox). Where it can't work the
# step only warns: documents are then read by the service user, as before.
# DOMOVOI_MANAGE_DOC_SANDBOX=0 leaves it out.
DOC_SANDBOX_UNITS=(domovoi-docworker.socket domovoi-docworker@.service)
manage_doc_sandbox() {
  local v
  v=$(update_default DOMOVOI_MANAGE_DOC_SANDBOX)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}
# The test harness's root has no systemd to install into.
doc_sandbox_applies() { [ -z "$ROOT" ] && manage_doc_sandbox && systemd_running; }
doc_sandbox_inputs() {
  local u
  if ! manage_doc_sandbox; then echo "document worker: left out"; return 0; fi
  cat "$(src_file scripts/linux/doc-sandbox.sh)" 2>/dev/null
  for u in "${DOC_SANDBOX_UNITS[@]}"; do cat "$(src_file "scripts/linux/units/$u")" 2>/dev/null; done
}
doc_sandbox_in_place() {
  local u
  doc_sandbox_applies || return 0
  # Tried and found unable to work here: not tried again until its files change.
  [ ! -f /etc/domovoi/doc-sandbox.unsupported ] || return 0
  for u in "${DOC_SANDBOX_UNITS[@]}"; do
    bash "$(src_file scripts/linux/doc-sandbox.sh)" render "$u" --repo "$CHECKOUT" --venv "$CHECKOUT/.venv" \
      --user "$SVC_USER" | sed -E '/^(PrivatePIDs|User)=/d' \
      | cmp -s - <(sed -E '/^(PrivatePIDs|User)=/d' "$UNIT_DIR/$u" 2>/dev/null) \
      || return 1
  done
  systemctl is-enabled --quiet domovoi-docworker.socket 2>/dev/null
}
install_doc_sandbox() {
  local out rc=0
  doc_sandbox_applies || return 0
  out=$(bash "$(src_file scripts/linux/doc-sandbox.sh)" install --repo "$CHECKOUT" --venv "$CHECKOUT/.venv" \
    --user "$SVC_USER" 2>&1) || rc=$?
  out=$(printf '%s\n' "$out" | tail -n 1)
  if [ "$rc" -ne 0 ]; then
    warn "documents and printing work, but they are not read in a separate locked-down account: $out"
  elif [ "$out" = shared ]; then
    warn "documents are read in the locked-down account, but jobs running at the same moment are not kept apart on this system"
  elif [ "$out" = installed ]; then
    log "installed the locked-down document worker (domovoi-docworker.socket)"
  fi
  return 0
}

# The memory limits (scripts/linux/memory-limits.sh, docs/LINUX_HOST.md,
# "Memory limits"): domovoi.slice and a drop-in for Ollama, the core, the
# dashboard and the document workers. The update unit keeps them the same way
# (apply-update.sh, reconcile_memory_limits).
# DOMOVOI_MANAGE_MEMORY_LIMITS=0 leaves them out.
manage_memory_limits() {
  local v
  v=$(update_default DOMOVOI_MANAGE_MEMORY_LIMITS)
  case ${v,,} in 0|false|no|off) return 1 ;; esac
  return 0
}
memory_limits() {
  local action=$1
  # The script reads .env's OLLAMA_URL itself (the env step wrote it).
  bash "$(src_file scripts/linux/memory-limits.sh)" "$action" --units "$UNIT_DIR" --proc "$PROC" \
    --cgroup "$ROOT/sys/fs/cgroup" --state "$ROOT/var/lib/domovoi-memory-limits" \
    --env-file "$CHECKOUT/domovoi/.env" --user "$SVC_USER"
}
memory_limits_inputs() {
  if ! manage_memory_limits; then echo "memory limits: left out"; return 0; fi
  memory_limits render 2>/dev/null
}
memory_limits_in_place() {
  if ! manage_memory_limits; then [ ! -f "$UNIT_DIR/domovoi.slice" ]; return; fi
  memory_limits check
}
# Status 0 when it changed something (the services restart into the limits).
install_memory_limits() {
  local out rc=0
  if ! manage_memory_limits; then
    out=$(memory_limits remove 2>&1) || true
    [ "$out" = removed ] || return 1
    return 0
  fi
  out=$(memory_limits apply 2>&1) || rc=$?
  out=$(printf '%s\n' "$out" | tail -n 1)
  if [ "$rc" != 0 ]; then warn "$out"; return 1; fi
  [ "$out" = installed ] || return 1
  log "Domovoi's memory use is limited (domovoi.slice), so running out of memory stops part of Domovoi and not the computer"
}

inputs_units() {
  local u
  for u in "${SHIPPED_UNITS[@]}"; do unit_text "$u"; done
  restart_grant
  media_dropin_text
  docker_media_dropin_text "$FSTAB"
  printf '%s\n' "${SLEEP_TARGETS[@]}"
  if manage_journal; then cat "$(journald_dropin_src)" 2>/dev/null; else echo "journal: left alone"; fi
  cache_trim_inputs
  fh_firewall_inputs
  doc_sandbox_inputs
  memory_limits_inputs
}
check_units() {
  local u d
  for u in "${SHIPPED_UNITS[@]}"; do unit_text "$u" | cmp -s - "$UNIT_DIR/$u" || return 1; done
  restart_grant | cmp -s - "$SUDOERS_DIR/domovoi-restart" || return 1
  d=$(media_dropin_text)
  for u in domovoi-core.service domovoi-web.service; do
    if [ -n "$d" ]; then printf '%s\n' "$d" | cmp -s - "$UNIT_DIR/$u.d/domovoi-media.conf" || return 1
    else [ ! -e "$UNIT_DIR/$u.d/domovoi-media.conf" ] || return 1; fi
  done
  d=$(docker_media_dropin_text "$FSTAB")
  if [ -n "$d" ]; then printf '%s\n' "$d" | cmp -s - "$DOCKER_MEDIA_DROPIN" || return 1
  else [ ! -e "$DOCKER_MEDIA_DROPIN" ] || return 1; fi
  masks_in_place "${SLEEP_TARGETS[@]}" || return 1
  if manage_journal; then cmp -s "$(journald_dropin_src)" "$JOURNALD_DROPIN" || return 1; fi
  cache_trim_in_place || return 1
  fh_firewall_in_place || return 1
  doc_sandbox_in_place || return 1
  memory_limits_in_place || return 1
}
plan_units() {
  printf '%s\n' "${SHIPPED_UNITS[@]/#//etc/systemd/system/}"
  restart_grant
  if [ -n "$(docker_media_dropin_text "$FSTAB")" ]; then
    echo "/etc/systemd/system/docker.service.d/50-domovoi-media.conf: Docker starts after the media folders"
  fi
  if manage_journal; then echo "/etc/systemd/journald.conf.d/50-domovoi.conf (the journal on disk), then restart systemd-journald"
  else echo "the journal left as it is (DOMOVOI_MANAGE_JOURNAL in /etc/default/domovoi-update)"; fi
  if manage_docker_logs; then echo "/etc/docker/daemon.json: container logs capped by default (three files of 10 MB), unless it already chooses; Docker is not restarted"
  else echo "Docker's log settings left as they are (DOMOVOI_MANAGE_DOCKER_LOGS in /etc/default/domovoi-update)"; fi
  if manage_cache_trim; then echo "/usr/local/lib/domovoi-cache-trim/cache-trim.py and domovoi-cache-trim.{service,timer} (the file-cache trim), the timer enabled; domovoi-cache-trim-now.path (the trim after a big job) enabled, and /var/lib/domovoi-cache-trim/request ($SVC_USER's)"
  else echo "the file-cache trim left as it is (DOMOVOI_MANAGE_CACHE_TRIM in /etc/default/domovoi-update)"; fi
  if manage_fh_firewall; then echo "/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh and $FH_FIREWALL_UNIT (Friend Houses' firewall), enabled and started"
  else echo "Friend Houses' firewall left as it is (DOMOVOI_MANAGE_FH_FIREWALL in /etc/default/domovoi-update)"; fi
  if manage_doc_sandbox; then echo "domovoi-docworker.socket and domovoi-docworker@.service (documents read in a locked-down account), the socket enabled"
  else echo "the locked-down document worker left out (DOMOVOI_MANAGE_DOC_SANDBOX in /etc/default/domovoi-update)"; fi
  if manage_memory_limits; then echo "domovoi.slice and a drop-in each for ollama, the core, the dashboard and the document workers (the memory limits)"
  else echo "the memory limits left out (DOMOVOI_MANAGE_MEMORY_LIMITS in /etc/default/domovoi-update)"; fi
}
do_units() {
  local u d out changed=() reload=0
  [ -x "$ROOT/usr/bin/docker" ] || die "/usr/bin/docker is missing; domovoi-db.service names that path"
  for u in "${SHIPPED_UNITS[@]}"; do
    [ -f "$(src_file "scripts/linux/units/$u")" ] || die "the checkout has no scripts/linux/units/$u"
    if write_if_changed "$UNIT_DIR/$u" 0644 < <(unit_text "$u"); then changed+=("$u"); log "installed /etc/systemd/system/$u"; fi
  done
  d=$(media_dropin_text)
  for u in domovoi-core.service domovoi-web.service; do
    if [ -n "$d" ]; then
      if write_if_changed "$UNIT_DIR/$u.d/domovoi-media.conf" 0644 < <(printf '%s\n' "$d"); then changed+=("$u"); fi
    elif [ -e "$UNIT_DIR/$u.d/domovoi-media.conf" ]; then
      rm -f "$UNIT_DIR/$u.d/domovoi-media.conf"
      changed+=("$u")
    fi
  done
  # Docker after the media folders (the docker-media-order block above).
  # Not a unit this step restarts: the order matters at the next boot, and
  # restarting Docker would stop every container now.
  d=$(docker_media_dropin_text "$FSTAB")
  if [ -n "$d" ]; then
    mkdir -p "${DOCKER_MEDIA_DROPIN%/*}"
    if write_if_changed "$DOCKER_MEDIA_DROPIN" 0644 < <(printf '%s\n' "$d"); then
      reload=1
      log "installed /etc/systemd/system/docker.service.d/50-domovoi-media.conf: Docker starts after the media folders"
    fi
  elif [ -e "$DOCKER_MEDIA_DROPIN" ]; then
    rm -f "$DOCKER_MEDIA_DROPIN"
    reload=1
    log "removed /etc/systemd/system/docker.service.d/50-domovoi-media.conf: no media folders to wait for"
  fi
  # docs/LINUX_HOST.md 2b: the plain restart grant, checked by visudo
  # before it goes in. The update unit's grant comes with the update-unit step.
  restart_grant >"$TMP_DIR/sudoers"
  out=$(visudo -cf "$TMP_DIR/sudoers" 2>&1) || die "visudo rejects the restart grant: $out"
  if write_if_changed "$SUDOERS_DIR/domovoi-restart" 0440 <"$TMP_DIR/sudoers"; then
    if ! out=$(visudo -c 2>&1); then
      rm -f "$SUDOERS_DIR/domovoi-restart"
      die "sudo's configuration fails visudo -c with the restart grant in place (removed again): $out"
    fi
    log "installed /etc/sudoers.d/domovoi-restart"
  fi
  # LINUX_HOST.md "Don't suspend". Inside WSL Windows decides when the box
  # sleeps; masked anyway, as on the Beelink.
  mask_units "${SLEEP_TARGETS[@]}"
  install_journald_dropin
  install_docker_log_default
  install_cache_trim
  install_fh_firewall
  install_doc_sandbox
  # Changed limits: the core and dashboard restart into them (start step).
  if install_memory_limits; then changed+=(domovoi-core.service domovoi-web.service); fi
  if [ "${#changed[@]}" -gt 0 ]; then
    printf '%s\n' "${changed[@]}" >>"$UNITS_CHANGED_FILE"
    systemctl daemon-reload
  elif [ "$reload" = 1 ]; then
    systemctl daemon-reload
  fi
  as_svc sudo -n -l "$SYSTEMCTL_PATH" --no-block restart domovoi-core.service domovoi-web.service >/dev/null 2>&1 \
    || warn "$SVC_USER can't run the restart grant through sudo; the dashboard will show the manual command"
  STEP_DONE_MSG="Services installed"
}

# The journal on disk (JOURNALD_DROPIN above). journald reads its
# configuration at start: restarted when the drop-in is new or changed,
# then the journal so far is moved out of /run. Neither failure is fatal:
# the drop-in takes effect at the next boot anyway.
install_journald_dropin() {
  local src
  if ! manage_journal; then log "the journal left as it is (DOMOVOI_MANAGE_JOURNAL in /etc/default/domovoi-update)"; return 0; fi
  src=$(journald_dropin_src)
  [ -f "$src" ] || die "the checkout has no scripts/linux/units/journald-domovoi.conf"
  if write_if_changed "$JOURNALD_DROPIN" 0644 <"$src"; then
    log "installed /etc/systemd/journald.conf.d/50-domovoi.conf: the journal is kept on disk"
    if systemd_running; then
      systemctl restart systemd-journald.service \
        || warn "systemd-journald did not restart; the journal moves to disk at the next boot"
      journalctl --flush >/dev/null 2>&1 || true
    fi
  fi
}

# ─── timezone ────────────────────────────────────────────────────────────

current_tz() { readlink "$LOCALTIME" 2>/dev/null | sed 's#.*/zoneinfo/##'; }
etc_timezone() { tr -d '[:space:]' 2>/dev/null <"$ROOT/etc/timezone"; }
# /etc/timezone is absent or names ZONE. systemd leaves that file alone,
# and the core reads it before the /etc/localtime link
# (domovoi/host_time.py): a stale one has /v1/time name the old zone with
# the new offset (and satellites copy that name).
etc_timezone_is() { [ ! -e "$ROOT/etc/timezone" ] || [ "$(etc_timezone)" = "$1" ]; }
# WSL: the two files name the same zone (or /etc/localtime names none this
# script could compare).
zone_files_agree() { local z; z=$(current_tz); [ -z "$z" ] || etc_timezone_is "$z"; }

# Bare metal sets --timezone. On WSL the zone follows Windows (owner
# decision 2026-10-11): WSL rewrites /etc/localtime and /etc/timezone to
# Windows' zone at every distro start (wsl.conf [time] useWindowsTimezone,
# default true; seen with interop off too, 2026-10-09), so a zone set here
# would hold only until then, and --timezone is ignored. What the step
# still does there: when the two files disagree (someone ran timedatectl
# inside the distro), /etc/timezone is written from /etc/localtime and
# core and web, which take the zone at their start, restart.
skip_timezone() {
  if [ "$WSL" = 1 ] || [ -n "$TIMEZONE" ]; then return 1; fi
  echo "no --timezone: the zone stays $(current_tz)"
}
inputs_timezone() { if [ "$WSL" = 1 ]; then echo "wsl: the zone follows Windows"; else echo "$TIMEZONE"; fi; }
check_timezone() {
  if [ "$WSL" = 1 ]; then zone_files_agree; else [ "$(current_tz)" = "$TIMEZONE" ] && etc_timezone_is "$TIMEZONE"; fi
}
plan_timezone() {
  if [ "$WSL" = 1 ]; then echo "the zone follows Windows (now $(current_tz)); /etc/timezone made to agree with /etc/localtime if it doesn't"
  else echo "timedatectl set-timezone $TIMEZONE (now $(current_tz))"; fi
}
do_timezone() {
  local z old u restart=()
  if [ "$WSL" = 1 ]; then
    z=$(current_tz)
    if [ -z "$z" ]; then
      warn "/etc/localtime names no zone under /usr/share/zoneinfo: /etc/timezone left as it is"
      STEP_DONE_MSG="Time zone as Windows set it"
      return 0
    fi
    if ! etc_timezone_is "$z"; then
      old=$(etc_timezone)
      write_if_changed "$ROOT/etc/timezone" 0644 < <(printf '%s\n' "$z") || true
      log "/etc/timezone said ${old:-nothing} and /etc/localtime $z: /etc/timezone now says $z"
      for u in domovoi-core.service domovoi-web.service; do
        if systemctl is-active --quiet "$u"; then restart+=("$u"); fi
      done
      if [ "${#restart[@]}" -gt 0 ]; then
        log "restarting ${restart[*]}: they took the zone at their start"
        # --no-block: the core is Type=notify; the start step waits for it,
        # with progress lines and --health-timeout.
        systemctl restart "${restart[@]}" --no-block
      fi
    fi
    zone_files_agree || die "/etc/timezone ($(etc_timezone)) still disagrees with /etc/localtime ($z)"
    STEP_DONE_MSG="Time zone $z (Windows')"
    return 0
  fi
  [ -f "$ZONEINFO/$TIMEZONE" ] || die "unknown time zone $TIMEZONE (no /usr/share/zoneinfo/$TIMEZONE)"
  if ! timedatectl set-timezone "$TIMEZONE" 2>/dev/null; then
    ln -sfn "/usr/share/zoneinfo/$TIMEZONE" "$LOCALTIME"
  fi
  if ! etc_timezone_is "$TIMEZONE"; then printf '%s\n' "$TIMEZONE" >"$ROOT/etc/timezone"; fi
  [ "$(current_tz)" = "$TIMEZONE" ] && etc_timezone_is "$TIMEZONE" || die "the time zone is $(current_tz) after setting $TIMEZONE"
  STEP_DONE_MSG="Time zone $TIMEZONE"
}

# ─── start ───────────────────────────────────────────────────────────────

all_active() {
  local u
  for u in "${SHIPPED_UNITS[@]}"; do systemctl is-active --quiet "$u" || return 1; done
}
healthy() { curl -fsS -o /dev/null --max-time 5 "$CORE_HEALTH_URL" && curl -fsS -o /dev/null --max-time 5 "$WEB_HEALTH_URL"; }

# start_diagnostics: when the start fails, what systemd says about the
# three units and their last 200 journal lines, into this script's own
# output (the Windows installer keeps it in provision.log), so the log
# names the real cause (a port already taken, a migration that failed)
# rather than just "systemctl start failed". Without the setup code the
# core's first boot prints, and without a password in a URL (scrub_log).
start_diagnostics() {
  log "systemctl status ${SHIPPED_UNITS[*]}:"
  systemctl status --no-pager --full --lines=0 "${SHIPPED_UNITS[@]}" 2>&1 | scrub_log | sed 's/^/    /' || true
  log "the last 200 lines of journalctl -u domovoi-db -u domovoi-core -u domovoi-web:"
  journalctl -u domovoi-db.service -u domovoi-core.service -u domovoi-web.service --no-pager -n 200 -o short-iso 2>&1 \
    | scrub_log | sed 's/^/    /' || true
  # The database's side, when it is (or may be) the reason: domovoi-db
  # failed, or is still starting (2026-10-17: a first start that outran
  # the health check left only "container is unhealthy").
  if ! systemctl is-active --quiet domovoi-db.service 2>/dev/null; then
    log "the Postgres container (scripts/linux/db-diagnostics.sh):"
    db_diagnostics | scrub_log | sed 's/^/    /' || true
  fi
}

# scripts/linux/db-diagnostics.sh from the verified copy: the Postgres
# container's state, last health check and last 100 log lines (passwords
# blanked), or with --summary the one-line reason. Read-only.
db_diagnostics() {
  local f
  f=$(src_file scripts/linux/db-diagnostics.sh)
  if [ -f "$f" ]; then DOMOVOI_ENV_FILE="$CHECKOUT/domovoi/.env" bash "$f" "$@" 2>&1; else echo "(no $f in this checkout)"; fi
}
db_failed() { systemctl is-failed --quiet domovoi-db.service 2>/dev/null; }

# A database volume whose first start was cut off before it made any
# database (a reboot or a stopped distro during a slow initdb) fails every
# later start, Setup's Retry included: scripts/linux/db-half-made.sh finds
# it from the volume's files and removes it, so this start makes it again.
# It never held data (no database in it); a volume with a database, or a
# first start still running, is left alone. Only while domovoi-db is not
# running; never fatal (a failed start then says why).
#
# The image that reads the volume is the Postgres pin of the verified
# copy's compose file, tag@sha256 (pinned_pg_image), never the working
# tree's compose file or an existing container's image: the service user
# controls both, and what the probe prints decides whether root removes
# the household's database volume (security review round 7, MAINREV P1).
repair_half_made_db() {
  local f out img
  systemctl is-active --quiet domovoi-db.service 2>/dev/null && return 0
  f=$(src_file scripts/linux/db-half-made.sh)
  [ -f "$f" ] || return 0
  img=$(pinned_pg_image)
  out=$(DOMOVOI_PG_IMAGE="$img" bash "$f" --repair 2>&1) || warn "the database volume check failed: $(printf '%s' "$out" | tail -n 1)"
  [ -z "$out" ] || printf '%s\n' "$out" | while IFS= read -r l; do log "$l"; done
}
# pinned_pg_image: the postgres image the verified copy's compose file pins,
# exactly name:tag@sha256:<64 hex>, read by root from root's copy; nothing
# when there is no such line (db-half-made.sh then can't tell, and removes
# nothing).
pinned_pg_image() {
  local f ref
  f=$(src_file domovoi/docker-compose.yml)
  [ -f "$f" ] || return 0
  ref=$(sed -n 's/^[[:space:]]*image:[[:space:]]*"\{0,1\}\(postgres:[^"[:space:]]*\)"\{0,1\}[[:space:]]*$/\1/p' "$f" | head -n 1)
  if [[ $ref =~ ^postgres:[A-Za-z0-9._-]+@sha256:[0-9a-f]{64}$ ]]; then printf '%s' "$ref"; fi
  return 0
}
# A failed domovoi-db in the failure message, with the reason in one line
# (Setup shows that message).
db_failure_text() {
  local why
  why=$(db_diagnostics --summary | tail -n 1 | scrub_log | cut -c1-300)
  printf 'domovoi-db.service failed%s' "${why:+ ($why)}"
}

# wait_http URL TIMEOUT LABEL UNIT FROM TO: wait for URL, with progress
# lines from FROM to TO permille of the step as the time runs out (the
# core's wait, then the dashboard's, each in its own part of the step).
wait_http() {
  local url=$1 timeout=$2 label=$3 unit=$4 from=$5 to=$6 t0 now last=0
  t0=$(date +%s)
  while :; do
    if curl -fsS -o /dev/null --max-time 5 "$url" 2>/dev/null; then
      log "$label answered after $(( $(date +%s) - t0 ))s"
      return 0
    fi
    now=$(date +%s)
    if [ $((now - t0)) -ge "$timeout" ]; then
      start_diagnostics
      if ! systemctl is-active --quiet domovoi-db.service 2>/dev/null; then
        die "$label did not answer within ${timeout}s ($url): domovoi-db.service is $(systemctl is-active domovoi-db.service 2>/dev/null || true) ($(db_diagnostics --summary | tail -n 1 | scrub_log | cut -c1-300); journalctl -u domovoi-db.service)"
      fi
      die "$label did not answer within ${timeout}s ($url; journalctl -u $unit)"
    fi
    # The starts are --no-block: a unit (or the database it needs) that has
    # already failed won't answer, however long this waits.
    if db_failed || systemctl is-failed --quiet "$unit" 2>/dev/null; then
      start_diagnostics
      if db_failed; then die "$label won't answer: $(db_failure_text) (journalctl -u domovoi-db.service)"; fi
      die "$label won't answer: $unit failed (journalctl -u $unit)"
    fi
    if [ $((now - last)) -ge 30 ]; then
      last=$now
      # A new database's first start can take minutes on a slow disk: say
      # that is what the wait is for, rather than a core that is inactive.
      if [ "$(systemctl is-active domovoi-db.service 2>/dev/null || true)" = activating ]; then
        emit_frac $(( from + (now - t0) * (to - from) / timeout )) "Waiting for the database to start ($((now - t0))s)"
        log "waiting for $label ($((now - t0))s): domovoi-db.service is still starting ($(db_diagnostics --summary | tail -n 1 | scrub_log | cut -c1-200))"
      else
        emit_frac $(( from + (now - t0) * (to - from) / timeout )) "Waiting for $label ($((now - t0))s)"
        log "waiting for $label ($((now - t0))s): $unit is $(systemctl is-active "$unit" 2>/dev/null || true)"
      fi
    fi
    sleep 3
  done
}

inputs_start() {
  local u
  for u in "${SHIPPED_UNITS[@]}"; do file_sig "$UNIT_DIR/$u"; done
  for u in venv units timezone media; do cat "$STEP_DIR/$u" 2>/dev/null || echo "none:$u"; done
  # .env: only a change this script made (do_env's stamp), not every re-run
  # of the env step, and never the household's own edits.
  cat "$ENV_STAMP" 2>/dev/null || echo "none:env-stamp"
  # The zone in effect: Python takes the offset at the process's start, so
  # a zone changed under a running core needs a restart. Bare metal only:
  # on WSL the zone changes with Windows' at a distro start, which starts
  # core and web afresh anyway, and the timezone step restarts them itself
  # when it has to mend /etc/timezone.
  if [ "$WSL" = 0 ]; then echo "tz=$(current_tz) $(cat "$ROOT/etc/timezone" 2>/dev/null)"; fi
}
check_start() { all_active && healthy; }
plan_start() { echo "systemctl enable --now ${SHIPPED_UNITS[*]}; wait for $CORE_HEALTH_URL and $WEB_HEALTH_URL"; }
do_start() {
  local db_changed=0 restart=()
  if [ -f "$UNITS_CHANGED_FILE" ] && grep -qx domovoi-db.service "$UNITS_CHANGED_FILE"; then db_changed=1; fi
  systemctl daemon-reload
  systemctl enable "${SHIPPED_UNITS[@]}" >/dev/null 2>&1 || systemctl enable "${SHIPPED_UNITS[@]}"
  # Something core and web read changed (units, .env, venv, zone, media):
  # restart the ones already running. A unit that is down just starts.
  if [ "$RERUN_REASON" = changed ]; then
    if [ "$db_changed" = 1 ] && systemctl is-active --quiet domovoi-db.service; then restart+=(domovoi-db.service); fi
    systemctl is-active --quiet domovoi-core.service && restart+=(domovoi-core.service)
    systemctl is-active --quiet domovoi-web.service && restart+=(domovoi-web.service)
  fi
  # --no-block, both: the core is Type=notify, so a blocking start would
  # wait for its READY=1 (up to its TimeoutStartSec) with no progress line
  # and past --health-timeout. wait_http below waits instead, reporting,
  # and stops at a unit that failed; so a failed mark from before this run
  # is cleared first (a queued start leaves it until the job runs, which
  # for the core waits for the database's).
  local u
  for u in "${SHIPPED_UNITS[@]}"; do
    if systemctl is-failed --quiet "$u" 2>/dev/null; then systemctl reset-failed "$u" || true; fi
  done
  repair_half_made_db
  if [ "${#restart[@]}" -gt 0 ]; then
    log "restarting ${restart[*]}: what they read changed"
    systemctl restart "${restart[@]}" --no-block
  fi
  # The documented start, which is a no-op for what already runs.
  if ! systemctl start "${SHIPPED_UNITS[@]}" --no-block; then
    start_diagnostics
    die "systemctl start ${SHIPPED_UNITS[*]} failed (its status and the units' last 200 journal lines are in the output above; journalctl -u domovoi-db -u domovoi-core -u domovoi-web)"
  fi
  rm -f "$UNITS_CHANGED_FILE"
  wait_http "$CORE_HEALTH_URL" "$HEALTH_TIMEOUT" "the core (/v1/health)" domovoi-core.service 0 800
  wait_http "$WEB_HEALTH_URL" 300 "the dashboard (/api/health)" domovoi-web.service 800 990
  STEP_DONE_MSG="Domovoi is running"
}

# ─── --restore-identity ──────────────────────────────────────────────────

# Make the backup this server's identity before the core first starts
# (load_or_create would otherwise make a new one). Root reads the file and
# hands its bytes to the checkout's python as the service user on stdin, so
# root never writes into that user's home and never runs its code: the
# service user's own python checks the backup (format, the key pair, a
# signature that verifies) and writes ~/.domovoi/server-identity.json, 0600,
# itself. Exactly this key already there: nothing to do. A different one:
# the run stops, nothing replaced (python -m domovoi.server_identity
# --restore-identity FILE --replace-existing does that by hand). The key is
# never printed or logged; its fingerprint is.
restore_identity() {
  local out rc
  if dry; then
    log "would make the house identity backup $RESTORE_IDENTITY this server's identity (checked first)"
    return 0
  fi
  [ -x "$VENV_PY" ] || die "--restore-identity: the checkout's python ($VENV_PY) is missing, so the backup can't be checked"
  set +e
  out=$(svc_py -m domovoi.server_identity --restore-identity - <"$RESTORE_IDENTITY" 2>&1)
  rc=$?
  set -e
  if [ "$rc" != 0 ]; then
    die "--restore-identity: the backup was not used: $(printf '%s' "$out" | tail -n 1 | cut -c1-400)"
  fi
  log "house identity: $(printf '%s' "$out" | head -n 1)"
  if printf '%s' "$out" | grep -q '^restored' && systemctl is-active --quiet domovoi-core.service; then
    log "restarting the core so it signs with the restored identity"
    systemctl restart domovoi-core.service --no-block
  fi
}

# ─── update-unit ─────────────────────────────────────────────────────────

# This box was installed from the hash-pinned lock (the venv step), so its
# updates re-sync from it too (owner decision 2026-10-11): DOMOVOI_USE_LOCK=1
# in /etc/default/domovoi-update, the file domovoi-update.service reads
# (docs/LINUX_HOST.md, The hash-pinned lock). apply-update.sh's locked
# re-sync installs the build tools the way do_venv does, which the pip
# Ubuntu 26.04's venv ships (25.1) takes. A file without the setting gets
# it; a DOMOVOI_USE_LOCK the administrator set to something else is theirs
# and stays, with a warning. A box this script did not install (the
# Beelink) keeps the doc's default, off.
#
# The file is changed in place: the lines are added to what it holds, by
# rename from a temp file that takes the file's own mode and owner (an
# administrator's 0600 file stays 0600). A symlink there is left alone,
# with a warning: this script does not write through a link into a file
# somewhere else; add the line to the file it points at yourself.
use_lock_set() { grep -q '^[[:space:]]*DOMOVOI_USE_LOCK[[:space:]]*=' "$UPDATE_DEFAULTS" 2>/dev/null; }
use_lock_lines() {
  printf '%s\n' "# Written by scripts/linux/provision.sh: this box was installed from the" \
    "# hash-pinned lock, so its updates re-sync from it too (docs/LINUX_HOST.md," \
    "# The hash-pinned lock). Set it to 0 to re-sync through pip's resolver." \
    "DOMOVOI_USE_LOCK=1"
}
# The branches updates may follow: the two release channels (owner decision
# 2026-10-16; docs/LINUX_HOST.md, Release channels), so the dashboard's
# channel switch works and the update unit refuses any other branch. Written
# like the lock line: only into a file that doesn't set it, and only while
# the checkout follows one of them (a box someone pointed at a branch of
# their own keeps updating from it, with a warning).
channel_pin_set() { grep -q '^[[:space:]]*DOMOVOI_UPSTREAM_BRANCH[[:space:]]*=' "$UPDATE_DEFAULTS" 2>/dev/null; }
channel_pin_lines() {
  printf '%s\n' "# Written by scripts/linux/provision.sh: updates follow one of Domovoi's" \
    "# release channels, stable or main (Settings > About & updates switches between" \
    "# them; docs/LINUX_HOST.md, Release channels). Any other branch is refused." \
    'DOMOVOI_UPSTREAM_BRANCH="stable main"'
}
checkout_upstream() { g rev-parse --symbolic-full-name '@{u}' 2>/dev/null || true; }
follows_a_channel() {
  case $(checkout_upstream) in refs/remotes/origin/stable|refs/remotes/origin/main) return 0 ;; esac
  return 1
}
inputs_update_unit() {
  file_sig "$(src_file scripts/linux/install-update-unit.sh)"
  file_sig "$(src_file scripts/linux/update-verifier.sh)"
  echo "$CHECKOUT $SVC_USER"
  use_lock_lines
  channel_pin_lines
}
check_update_unit() {
  [ -f "$UNIT_DIR/domovoi-update.service" ] && [ -f "$SUDOERS_DIR/domovoi-update" ] \
    && { [ ! -f "$(src_file scripts/linux/update-verifier.sh)" ] \
         || grep -q 'verify-update.sh prepare' "$UNIT_DIR/domovoi-update.service"; } \
    && { [ -L "$UPDATE_DEFAULTS" ] || { use_lock_set && { channel_pin_set || ! follows_a_channel; }; }; }
}
plan_update_unit() {
  echo "DOMOVOI_USE_LOCK=1 in /etc/default/domovoi-update (unless it sets DOMOVOI_USE_LOCK already)"
  echo 'DOMOVOI_UPSTREAM_BRANCH="stable main" there too (unless it sets one already, or the checkout follows another branch)'
  echo "bash scripts/linux/install-update-unit.sh --repo $CHECKOUT --user $SVC_USER"
}
# add_update_defaults: append the lines on stdin to /etc/default/domovoi-update,
# creating it 0644, or keeping an administrator's file with its lines, mode
# and owner (by rename from a temp file beside it).
add_update_defaults() {
  local mode owner tmp lines
  lines=$(cat)
  if [ -f "$UPDATE_DEFAULTS" ]; then
    mode=$(stat -c %a "$UPDATE_DEFAULTS") && owner=$(stat -c %u:%g "$UPDATE_DEFAULTS") \
      || die "can't read the mode and owner of /etc/default/domovoi-update"
    tmp=$(mktemp "$(dirname "$UPDATE_DEFAULTS")/.domovoi-update.XXXXXX") || die "can't write in $(dirname "$UPDATE_DEFAULTS")"
    if ! { { cat "$UPDATE_DEFAULTS"; echo; printf '%s\n' "$lines"; } >"$tmp" && chmod "$mode" "$tmp" \
           && chown "$owner" "$tmp" && mv -f "$tmp" "$UPDATE_DEFAULTS"; }; then
      rm -f "$tmp"
      die "can't add to /etc/default/domovoi-update: $(printf '%s\n' "$lines" | grep -v '^#' | tr '\n' ' ')"
    fi
  else
    write_if_changed "$UPDATE_DEFAULTS" 0644 < <(printf '%s\n' "$lines") || true
  fi
}
do_update_unit() {
  local have up
  # Before the installer, so that its pre-flight reports the lock as on.
  if [ -L "$UPDATE_DEFAULTS" ]; then
    have=""
    if use_lock_set; then have=$(update_default DOMOVOI_USE_LOCK); fi
    if [ "$have" != 1 ]; then
      warn "/etc/default/domovoi-update is a symlink, left as it is: this script does not write through it, so updates re-sync through pip's resolver unless the file it points to says DOMOVOI_USE_LOCK=1 (docs/LINUX_HOST.md, The hash-pinned lock)"
    fi
  elif ! use_lock_set; then
    use_lock_lines | add_update_defaults
    log "updates re-sync from the lock: DOMOVOI_USE_LOCK=1 in /etc/default/domovoi-update"
  else
    have=$(update_default DOMOVOI_USE_LOCK)
    if [ "$have" = 1 ]; then log "updates re-sync from the lock (DOMOVOI_USE_LOCK=1 in /etc/default/domovoi-update)"
    else warn "/etc/default/domovoi-update sets DOMOVOI_USE_LOCK=$have, left as it is: updates re-sync through pip's resolver, which checks no hashes, though this box was installed from the lock"; fi
  fi
  # The channel pin, the same way (a symlinked file is left alone above).
  if [ -L "$UPDATE_DEFAULTS" ] && ! channel_pin_set; then
    warn "/etc/default/domovoi-update is a symlink, left as it is: no channel pin (DOMOVOI_UPSTREAM_BRANCH=\"stable main\") written through it, so updates follow whatever branch the checkout tracks; add the line to the file it points to (docs/LINUX_HOST.md, Release channels)"
  fi
  if [ ! -L "$UPDATE_DEFAULTS" ]; then
    up=$(checkout_upstream)
    if channel_pin_set; then
      log "updates follow what /etc/default/domovoi-update pins ($(grep '^[[:space:]]*DOMOVOI_UPSTREAM_BRANCH[[:space:]]*=' "$UPDATE_DEFAULTS" | tail -n 1 | tr -d '\r' | sed 's/^[[:space:]]*//')); the checkout tracks ${up#refs/remotes/}"
    elif follows_a_channel; then
      channel_pin_lines | add_update_defaults
      log "updates follow ${up#refs/remotes/}, one of the release channels: DOMOVOI_UPSTREAM_BRANCH=\"stable main\" in /etc/default/domovoi-update"
    else
      warn "the checkout follows ${up:-no upstream branch}, not a release channel (stable or main): no branch pin written to /etc/default/domovoi-update, so updates follow that branch"
    fi
  fi
  bash "$(src_file scripts/linux/install-update-unit.sh)" --repo "$CHECKOUT" --user "$SVC_USER" \
    || die "scripts/linux/install-update-unit.sh stopped (its output above says why)"
  STEP_DONE_MSG="Updater installed"
}

# ─── finish ──────────────────────────────────────────────────────────────

compute_restart_required() {
  RESTART_REQUIRED=false
  [ "${WSL:-0}" = 1 ] || return 0
  if ! systemd_running; then RESTART_REQUIRED=true; return 0; fi
  if [ -f "$PENDING_FILE" ]; then
    if [ "$(cat "$PENDING_FILE")" = "$(instance_id)" ]; then
      RESTART_REQUIRED=true
    elif [ "$DRY_RUN" = 0 ]; then
      rm -f "$PENDING_FILE"
    fi
  fi
}

do_finish() {
  local code_file
  compute_restart_required
  code_file=$SVC_HOME/.domovoi/setup-code.txt
  if [ -s "$ROOT$code_file" ]; then
    log "the setup code is in $code_file (root and $SVC_USER can read it; it is never printed to this log)"
  else
    log "no setup code file at $code_file: the admin is already claimed, or the core has not written it yet"
  fi
  log "dashboard: $DASHBOARD_URL (the core on :6370)"
  if [ "$AI" = no ]; then
    log "AI chat and questions: off (turn them on later on the dashboard: Settings, Models)"
  else
    log "AI chat and questions: on"
  fi
  # The phone-app step's word again, at the end where it is read: the
  # install is done either way.
  case $PHONE_APP in
    yes) log "phone app: on this server, for phones that have no internet" ;;
    no) log "$PHONE_APP_MISSING_MSG" ;;
  esac
  # And the piper step's word about the wake words, when they couldn't be.
  if [ "$WAKE_MODELS" = no ]; then log "$WAKE_MISSING_SAY"; fi
  detect_gpus
  if [ "$RESTART_REQUIRED" = true ]; then
    log "restart required: /etc/wsl.conf changed. Run 'wsl --terminate <this distro>' and start it again."
  fi
}

# ─── the setup code, to the person at the terminal ───────────────────────
#
# The code claims the house's admin. It goes to the controlling terminal's
# own device and nowhere else: never stdout or stderr (Windows Setup, the
# Mac installer, the journal and any log read those), never log(), never an
# argument of a command. Only when a person is there: the run was started
# interactively (stdin and stderr are terminals: a pipe or a file means
# something else drives or reads it) and /dev/tty opens (cron, services and
# a remote command without a terminal have none). The test harness's
# terminal is the file $ROOT/dev/tty, never the real one.

person_at_terminal() {
  if [ -n "$ROOT" ]; then
    [ -f "$ROOT/dev/tty" ] && [ "${DOMOVOI_PROVISION_TEST_TTY:-}" = 1 ]
    return
  fi
  [ -t 0 ] && [ -t 2 ] && (: >>/dev/tty) 2>/dev/null
}

admin_claimed() {
  curl -fsS --max-time 5 http://127.0.0.1:6369/api/auth/status 2>/dev/null \
    | grep -q '"setup_complete"[[:space:]]*:[[:space:]]*true'
}

# Where the dashboard is, from another device on the network.
dashboard_address() {
  local ip=$LAN_IP unknown="<the address of this computer>"
  if [ -z "$ip" ] && [ "$WSL" = 1 ]; then printf '%s' "$DASHBOARD_URL"; return 0; fi
  [ -n "$ip" ] || ip=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1) || ip=""
  [ -n "$ip" ] || ip=$(hostname -I 2>/dev/null | awk '{print $1}') || ip=""
  printf 'http://%s:6369' "${ip:-$unknown}"
}

# The QR square, from the checkout's own python, as the service user: it
# reads the code itself. A checkout without it draws nothing.
PY_SETUP_QR='#provision:setup-qr
from domovoi import admin_auth, setup_qr
code = admin_auth.read_setup_code()
print((setup_qr.terminal_block(code) if code else None) or "")'

# The QR square's own lines and nothing else: it comes from the service
# user's files, so no other escape sequence or text reaches the terminal.
qr_square() {
  local line inner n=0 on=$'\e[30;47m' off=$'\e[0m'
  while IFS= read -r line; do
    [[ $line == "$on"*"$off" ]] || continue
    inner=${line#"$on"}; inner=${inner%"$off"}
    inner=${inner//' '/}; inner=${inner//$'\xe2\x96\x88'/}; inner=${inner//$'\xe2\x96\x80'/}; inner=${inner//$'\xe2\x96\x84'/}
    [ -z "$inner" ] || continue
    printf '%s\n' "$line"
    n=$((n + 1))
    [ "$n" -lt 80 ] || break
  done < <(cd "$CHECKOUT" 2>/dev/null && as_svc timeout 20 "$VENV_PY" -c "$PY_SETUP_QR" </dev/null 2>/dev/null | head -c 100000)
  [ "$n" = 0 ] || printf 'Or scan this with a phone on the same network: it fills the code in.\n'
}

# show_setup_code: after the result line. Never fails the run.
show_setup_code() {
  local - code="" code_file tries=30 url said=0
  set +x
  person_at_terminal || return 0
  # The install is done: Ctrl-C here only stops the showing.
  trap 'exit 0' INT
  code_file=$SVC_HOME/.domovoi/setup-code.txt
  # The core writes the file at its first start; wait a little for it.
  while :; do
    if admin_claimed; then
      log "the admin account is already set up: there is no setup code to show"
      return 0
    fi
    # Read as the service user, whose file it is: root never follows a link
    # there. Only a code of the shape the core writes is put on a terminal.
    # (timeout: a pipe put there instead of a file can't hold the run.)
    code=$(as_svc timeout 5 head -c 200 "$ROOT$code_file" 2>/dev/null | tr -d '\r\n') || code=""
    [[ $code =~ ^[a-z]+(-[a-z]+){7}$ ]] && break
    code=""
    tries=$((tries - 1))
    [ "$tries" -gt 0 ] || return 0
    [ "$said" = 1 ] || log "waiting up to a minute for Domovoi to write the setup code (Ctrl-C skips; the install is done)"
    said=1
    sleep 2
  done
  if [ -n "$(as_svc find "$ROOT$code_file" -mmin +1440 2>/dev/null)" ]; then
    log "the setup code is more than a day old: sudo systemctl restart domovoi-core.service gets a new one"
    return 0
  fi
  url=$(dashboard_address)
  # Let a reader of this run's output (install.sh's filter) finish first.
  [ -t 1 ] || sleep 0.5
  {
    printf '\n============================================================\n'
    printf 'Domovoi is ready. Now set up the admin account:\n\n'
    printf '  1. On a phone or computer on your network, open\n\n         %s\n\n' "$url"
    printf '  2. Enter this setup code:\n\n         %s\n\n' "$code"
    printf 'Anyone with this code can become the admin until it is used. Do not share\n'
    printf 'it or your screen, and clear this window when you are done.\n\n'
    qr_square || true
    printf '============================================================\n'
  } >>"$ROOT/dev/tty" 2>/dev/null || return 0
  log "shown on this terminal only, and not written to this log: how to claim the admin account"
}

# ─── Main ────────────────────────────────────────────────────────────────

# take_lock: one run at a time, or status 1 (another run holds it). The
# lock is held by a small helper, never by a descriptor of this shell:
# flock -o keeps it open in flock alone, and its command (tail --pid) lives
# exactly as long as this shell. So nothing this run starts (pip, apt,
# docker) inherits the lock, and a run killed even with SIGKILL frees it
# within a second, whatever of its children outlive it. on_exit
# (release_lock) frees it at once on every other way out.
# "/dev/null" stays quoted: OpenSSF Scorecard counts a curl's 2>/dev/null
# as a downloaded file, so a bare `exec ... /dev/null` read to it as
# running that download (Pinned-Dependencies, downloadThenRun).
take_lock() {
  local ok=$TMP_DIR/lock-held rc i
  flock -n -E 75 -o "$LOCK_FILE" sh -c ': >"$1"; exec tail --pid="$2" -f "/dev/null"' lock-holder "$ok" "$$" \
    </dev/null >/dev/null 2>&1 &
  LOCK_PID=$!
  for i in $(seq 1 400); do
    [ ! -e "$ok" ] || return 0
    if ! kill -0 "$LOCK_PID" 2>/dev/null; then
      rc=0
      wait "$LOCK_PID" || rc=$?
      LOCK_PID=""
      [ "$rc" != 75 ] || return 1
      die "flock on $LOCK_FILE failed (exit $rc)"
    fi
    sleep 0.05
  done
  die "flock on $LOCK_FILE did not answer within 20 s"
}

# AI chat and questions (see the top of this file).

# The AI question can be asked: stdin is a terminal (or, for the test
# harness alone, DOMOVOI_PROVISION_TEST_TTY=1 says to take it for one).
stdin_is_tty() {
  [ -t 0 ] && return 0
  [ -n "$ROOT" ] && [ "${DOMOVOI_PROVISION_TEST_TTY:-}" = 1 ]
}

# ai_models_elsewhere: the models load in an Ollama on another computer
# (--ollama-url at anything but this one), so this memory says nothing about
# them.
ai_models_elsewhere() {
  [ "$OLLAMA_EXTERNAL" = 1 ] || return 1
  case $(url_host "$OLLAMA_API") in 127.*|localhost|::1|0.0.0.0) return 1 ;; esac
  return 0
}

# ai_memory_mib: the memory the rule compares, in MiB, or 0 when it can't be
# known: MemTotal, except on WSL, where MemTotal is the virtual machine's cap
# (10 GB on a 16 GB PC), not the PC's memory, and Windows Setup has already
# refused a PC under 16 GB.
ai_memory_mib() {
  local m
  if [ "$WSL" = 1 ]; then printf 0; return 0; fi
  m=$(awk '/^MemTotal:/ {printf "%d", $2 / 1024}' "$PROC/meminfo" 2>/dev/null) || m=0
  printf '%s' "${m:-0}"
}

# ai_memory_short: this computer is under the line (never when unknown).
ai_memory_short() {
  local m
  [ "$AI_ANY_MEMORY" = 0 ] || return 1
  ! ai_models_elsewhere || return 1
  m=$(ai_memory_mib)
  [ "$m" -gt 0 ] && [ "$m" -lt "${AI_MIN_MEM#*:}" ]
}

# What a short computer is told, the same words on every path.
ai_short_reason() {
  printf 'AI chat and questions need a computer with at least %s GB of memory. This one has about %s GB.' \
    "${AI_MIN_MEM%:*}" "$((($(ai_memory_mib) + 1023) / 1024))"
}

AI_WITHOUT="Without AI, Domovoi can't answer questions or chat, voice commands work only on their usual phrases, and your news briefing is read without a summary. Music, photos, rooms, calls, timers and the rest still work."

# ask_ai_short: the same question on a computer under the line. "Yes" is not
# offered and is not taken; Enter (or the end of input) goes on without AI.
ask_ai_short() {
  local ans
  printf '\n%s\n%s So Domovoi will be installed without AI.\n%s\n%s\n' \
    "Include AI chat and questions?" "$(ai_short_reason)" "$AI_WITHOUT" \
    "To use AI you need a computer with more memory. After adding memory, turn it on in Settings > Models." >&2
  while :; do
    printf '%s ' "Press Enter to install without AI." >&2
    if ! IFS= read -r ans; then printf '\n' >&2; return 0; fi
    [ -t 0 ] || printf '\n' >&2
    ans=${ans//[[:space:]]/}
    case ${ans,,} in
      y|yes) printf '%s\n' "AI can't be turned on here: $(ai_short_reason)" >&2 ;;
      *) return 0 ;;
    esac
  done
}

# ask_ai: the one question this script asks, on stderr (stdout carries the
# progress lines). Status 0 for yes (Enter, y, yes, or the end of input),
# 1 for no (n, no); anything else asks again.
ask_ai() {
  local ans less=""
  [ "$PULL_VISION" = 1 ] || less=" (--no-vision-model: about 1.9 GB less)"
  while :; do
    printf '\n%s\n%s [Y/n] ' \
      "Include AI chat and questions? It downloads about 6.4 GB of AI models (about 9.1 GB on a box with 24 GB of memory or more)$less." \
      "Voice commands, music, timers and everything else work either way." >&2
    if ! IFS= read -r ans; then printf '\n' >&2; return 0; fi
    # A terminal echoes the Enter; anything else (the harness) gets one.
    [ -t 0 ] || printf '\n' >&2
    ans=${ans//[[:space:]]/}
    case ${ans,,} in
      ""|y|yes) return 0 ;;
      n|no) return 1 ;;
    esac
    printf '%s\n' "Please answer y (yes) or n (no)." >&2
  done
}

# decide_ai: settle AI and AI_WHY. The option given; else the answer a box
# set up before has in its domovoi/.env (as the household left it: Settings
# may have changed it), never asked again; else, from an offline kit made
# without AI models, no (not asked: there is nothing to install); else the
# question, when it can be asked; else yes.
# The household's remembered AI answer (domovoi/remembered_settings.py), for a
# line that is gone from domovoi/.env; nothing when there is none.
ai_remembered() {
  local out
  [ "$(id -u)" = 0 ] && [ -x "$VENV_PY" ] && [ -d "$CHECKOUT/domovoi" ] || return 0
  out=$(env_py "$PY_AI_REMEMBERED" 2>/dev/null) || return 0
  printf '%s\n' "$out" | sed -n 's/^AI_REMEMBERED=//p' | tail -n 1
}

decide_ai() {
  local prev=""
  if [ "$(id -u)" = 0 ] && [ -f "$CHECKOUT/domovoi/.env" ]; then
    prev=$(dotenv_get AI_FEATURES 2>/dev/null) || prev=""
  fi
  if [ -z "$prev" ]; then
    # The line is gone: what the household had stands, over --ai-models too,
    # but never over an explicit No.
    prev=$(ai_remembered)
    [ "$AI_FLAG" != no ] || prev=""
    case ${prev,,} in
      true|1|yes|on) AI=yes; AI_WHY="AI was on here (the line is gone from domovoi/.env)"; AI_FROM_ENV=1; return 0 ;;
      false|0|no|off|disabled|n|f|never) AI=no; AI_WHY="AI was off here (the line is gone from domovoi/.env)"; AI_FROM_ENV=1; return 0 ;;
    esac
    prev=""
    # Installed before, with no line and nothing remembered: a "yes" nobody
    # gave isn't written (env_keys); the core reads the file as it is.
    if [ -z "$AI_FLAG" ] && [ -f "$CHECKOUT/domovoi/.env" ] && [ ! -f "$ENV_CREATING" ]; then AI_UNSETTLED=1; fi
  fi
  if [ -n "$AI_FLAG" ]; then
    AI=$AI_FLAG
    if [ "$AI" = yes ]; then
      AI_WHY=--ai-models
      # Asked for by name on a computer under the line: stop, unless this
      # home already has AI on (a repair never takes it away).
      case ${prev,,} in
        true|1|yes|on) ;;
        *) if ai_memory_short; then
             refuse 1 failed "$(ai_short_reason) Nothing was changed. Run it with --no-ai-models to install without AI, or with --ai-any-memory to include it all the same."
           fi ;;
      esac
    else
      AI_WHY=--no-ai-models
    fi
    return 0
  fi
  case ${prev,,} in
    true|1|yes|on)
      AI=yes; AI_WHY="AI_FEATURES=true in domovoi/.env"; AI_FROM_ENV=1
      if ai_memory_short; then
        warn "AI is on in this home's settings, and it stays on. $(ai_short_reason) To turn it off: Settings > Models."
      fi
      return 0 ;;
    false|0|no|off) AI=no; AI_WHY="AI_FEATURES=false in domovoi/.env"; AI_FROM_ENV=1; return 0 ;;
  esac
  if kit && ! kit_includes ai; then
    AI=no
    AI_WHY="the offline kit has no AI models"
    return 0
  fi
  if ai_memory_short; then
    AI=no
    AI_SHORT=1
    AI_WHY="this computer has too little memory"
    if ! dry && stdin_is_tty; then
      ask_ai_short
    else
      warn "$(ai_short_reason) Domovoi is installed without AI. $AI_WITHOUT"
    fi
    return 0
  fi
  if ! dry && stdin_is_tty; then
    AI_UNSETTLED=0
    if ask_ai; then AI=yes; AI_WHY="answered yes"; else AI=no; AI_WHY="answered no"; fi
    return 0
  fi
  AI=yes
  AI_WHY="the default"
}

# settle_ai: after the env step (run or skipped), AI is what domovoi/.env
# holds, read the way the core reads it (env_bootstrap.env_values, then
# domovoi.ai_features.parse: only a clear off value is off; blank, missing
# or unknown is on). The env step keeps a value the household set, so on a
# box set up before, their answer wins over an option. A checkout whose
# core predates the setting still follows it for the models.
settle_ai() {
  local out v eff
  ! dry || return 0
  [ -f "$CHECKOUT/domovoi/.env" ] || return 0
  if out=$(env_py "$PY_ENV_READ" PROVISION_ENV_NAMES=AI_FEATURES); then
    v=$(printf '%s
' "$out" | sed -n 's/^AI_FEATURES=//p' | tail -n 1)
  else
    warn "reading AI_FEATURES from domovoi/.env through the core failed; reading the file directly"
    v=$(dotenv_get AI_FEATURES 2>/dev/null) || v=""
  fi
  v=${v#"${v%%[![:space:]]*}"}; v=${v%"${v##*[![:space:]]}"}
  case ${v,,} in 0|false|no|off|disabled|n|f|never) eff=no ;; *) eff=yes ;; esac
  [ "$eff" != "$AI" ] || return 0
  if [ -n "$AI_FLAG" ]; then
    AI_FLAG_NAME=$AI_WHY
    AI_OVERRIDDEN=1
    if [ "$eff" = no ]; then
      log "AI chat and questions: off in this home's settings (AI_FEATURES=false in domovoi/.env), kept over $AI_FLAG_NAME: no AI models are pulled"
    else
      log "AI chat and questions: on in this home's settings (AI_FEATURES=${v:-true} in domovoi/.env), kept over $AI_FLAG_NAME: the AI models are pulled"
    fi
  fi
  AI=$eff
  AI_WHY="AI_FEATURES=${v:-(blank)} in domovoi/.env"
}

if [ "$DRY_RUN" = 0 ] && [ "$(id -u)" != 0 ]; then
  refuse 1 failed "run it as root (sudo bash $0 ...); --dry-run and --help work without"
fi

SVC_HOME=$(svc_home) || SVC_HOME=""
[ -n "$SVC_HOME" ] || SVC_HOME=/home/$SVC_USER
# An offline kit that doesn't fit stops here, before anything is changed
# (and before the AI question: a kit without AI models answers it).
if kit; then kit_check; fi
# Before the run lock: a run waiting at the question keeps no other one
# waiting, and one stopped there (Ctrl-C) leaves result.json as it was.
decide_ai
if kit; then kit_ai_check; fi

TMP_DIR=$(mktemp -d)

if [ "$DRY_RUN" = 0 ]; then
  install -d -m 0755 "$STATE_DIR" "$STEP_DIR"
  if ! take_lock; then
    # Busy: its own exit code, and result.json stays the running run's.
    refuse 4 busy "another provision run is in progress (it holds $LOCK_FILE); wait for it to finish, then run this again"
  fi
fi
STARTED=1

[ -z "$ROOT" ] || log "(test harness: system paths under $ROOT)"
if dry; then log "dry run: nothing is changed"; fi
log "repo $REPO_URL @ $REF -> $CHECKOUT as $SVC_USER; internet ${INTERNET:-unanswered}; tier $TIER; WSL $([ "$WSL" = 1 ] && echo yes || echo no)"
if [ -n "$TIMEZONE_IGNORED" ]; then
  warn "--timezone $TIMEZONE_IGNORED is ignored on WSL: the distro's zone follows Windows, which WSL sets at every distro start (change it in Windows' settings)"
fi
if [ "$AI" = yes ]; then log "AI chat and questions: included ($AI_WHY)"
elif [ "$AI_SHORT" = 1 ]; then log "AI chat and questions: left out. $(ai_short_reason) After adding memory, turn them on in Settings, Models, or run this again with --ai-models"
else log "AI chat and questions: left out ($AI_WHY); Ollama is still installed, so they can be turned on later in Settings, Models"; fi
if dry; then
  log "dry run, either answer: --ai-models pulls the tier's AI models and writes AI_FEATURES=true; --no-ai-models skips the models step and writes AI_FEATURES=false (Whisper, the voices and Ollama are installed either way)"
fi

run_step preflight

if ! systemd_running && [ "$WSL" = 1 ]; then
  # A WSL distro without systemd: write the service user and /etc/wsl.conf
  # (systemd=true among them), then stop. The distro has to restart before
  # anything else can run.
  STEP_INDEX=2
  run_step user
  SVC_HOME=$(svc_home) || SVC_HOME=/home/$SVC_USER
  STEP_INDEX=3
  run_step wsl-config
  compute_restart_required
  RESTART_REQUIRED=true
  log "systemd is not running yet: terminate the distro (wsl --terminate <name>), start it, and run this again"
  final_line rerun_after_restart 3 "Restart the distro, then run provisioning again"
  exit 3
fi

for step in "${STEP_IDS[@]:1}"; do
  [ "$step" != finish ] || break
  if [ "$step" = "$STOP_BEFORE" ]; then
    # --stop-before: everything up to here is done; the caller runs this
    # again without it (the Windows installer checks the PC's ports in
    # between). result.json says "stopped", so no one reads it as ok.
    log "stopping before the $step step (--stop-before $step)"
    compute_restart_required
    final_line stopped 0 "Stopped before: ${STEP_TITLE[$step]} (--stop-before $step)"
    exit 0
  fi
  if [ "$step" = start ] && [ -n "$RESTORE_IDENTITY" ]; then restore_identity; fi
  if [ "$step" = ollama ] && ! dry; then hold_ollama_swap; fi
  run_step "$step"
  case $step in
    user) SVC_HOME=$(svc_home) || true; [ -n "$SVC_HOME" ] || SVC_HOME=/home/$SVC_USER ;;
    env) settle_ai ;;
    # Again after the search helper's step, every run: a container on an
    # older read-write entry that Docker started meanwhile (at the distro's
    # start, or a Docker restart since the checkout step) takes the folder
    # over again as it starts; the step above recreated it read-only.
    searxng) if ! dry; then restore_checkout_owner "$CHECKOUT" "$SVC_USER"; fi ;;
    checkout)
      if ! dry; then tidy_checkout; fi
      if [ -d "$CHECKOUT/.git" ] && [ -z "$HEAD_SHA" ]; then HEAD_SHA=$(g rev-parse HEAD 2>/dev/null || true); fi
      make_verified_copy
      if ! manifest_ready; then
        if dry; then log "no checkout yet: the steps after the clone are planned without the pin manifest"
        else die "no pin manifest in the checkout ($CHECKOUT/scripts/linux/provision-manifest.conf)"; fi
      else
        log "pins from $MANIFEST_FILE; tier $TIER_EFF (MemTotal ${MEM_MIB} MiB)"
      fi
      if [ -d "$CHECKOUT/.git" ] && [ -z "$HEAD_SHA" ]; then HEAD_SHA=$(g rev-parse HEAD 2>/dev/null || true); fi
      ;;
  esac
done

if [ "$KEEP_OLLAMA" = 1 ] && [ "$OLLAMA_EXTERNAL" != 1 ] && ! dry; then set_up_ollama_button; fi

STEP_ID=finish
STEP_INDEX=$STEP_TOTAL
STEP_W=${STEP_WEIGHT[finish]}
if dry; then
  compute_restart_required
  final_line dry_run 0 "Dry run: nothing was changed"
  exit 0
fi
emit start "${STEP_TITLE[finish]}"
do_finish
CUM_PCT=100
final_line ok 0 "$([ "$RESTART_REQUIRED" = true ] && echo "Domovoi is running; restart the distro to apply /etc/wsl.conf" || echo "Domovoi is running")"
show_setup_code || true
exit 0
