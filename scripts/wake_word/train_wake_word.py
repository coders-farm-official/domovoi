#!/usr/bin/env python3
"""Portable, capability-sensing host wrapper for openWakeWord training.

This file IS the value of ``settings.wake_word_train_command`` (Settings →
Wake Words → "Turn on wake-word training" writes that). The core's
``wake_word_trainer`` worker shells out to it (see
``domovoi/workers/wake_word_trainer.py``) with four placeholders already
substituted into argv::

    python "<repo>/scripts/wake_word/train_wake_word.py" \
        --clips "{clips_dir}" --phrase "{phrase}" --slug "{slug}" --out "{out}"

and ``python train_wake_word.py --stop`` removes a training container (the
worker runs that on a timeout, a cancel and at its first tick after a
start, for one a crashed core left behind).

WHY THIS LIVES ON THE HOST (and is stdlib-only)
===============================================
openWakeWord automatic training is **Linux-only** (``piper-sample-generator``
needs ``espeak-ng`` + a C toolchain), so the actual training runs inside a
Docker-Linux container: on a Linux server's own Docker Engine (the Windows
install's WSL distro included), or Docker Desktop on a Windows/Mac dev box.
The host may not have ``torch`` (it's only a Domovoi server), so this
wrapper imports **nothing outside the standard library**. All it does is sense
the host's capabilities and assemble the correct ``docker run``.

WHAT IT SENSES AT RUN TIME
==========================
1. Is ``docker`` on PATH and is the daemon reachable? (clear error if not)
2. Does this Docker support GPU passthrough? Probed with a real
   ``docker run --gpus all ...`` so a GPU-less host never *errors* on
   ``--gpus`` — we just omit the flag and run on CPU.
3. If GPUs exist, which is **least used**? Picked via
   ``nvidia-smi --query-gpu=index,uuid,memory.used`` so the synthetic speech
   generation (which fills a 16 GB card) stays off the card holding the
   chat model.
4. How many CPUs and how much memory the Docker host has (``docker info``),
   to cap the container so live voice keeps working while it trains.

It then builds the right command:
  * GPU, multiple cards  -> ``--gpus "device=<N>"`` + CUDA_VISIBLE_DEVICES=<uuid>
  * GPU, single card     -> ``--gpus all``
  * No GPU               -> ``--gpus`` OMITTED entirely (works on any host)
  * always: ``--name domovoi-wake-train`` + a label, ``--cpus`` (all but a
    quarter of the host's CPUs, at least two left free), a low
    ``--cpu-shares`` (live voice wins every contended CPU slice),
    ``--memory`` 12g (no swap); the entrypoint also nices itself.

ONE TRAINING AT A TIME, AND NOTHING LEFT RUNNING
================================================
The container has a fixed name and the label ``org.domovoi.wake-train``.
Before a run, any container with that label is removed (the core trains one
word at a time, so one still there is left over from a run that was cut
off). The wrapper stops its container itself when it is told to stop
(SIGTERM, SIGINT, SIGHUP: the worker's timeout or cancel, or systemd
stopping domovoi-core) and when ``WAKE_TRAINER_DEADLINE_SEC`` runs out (the
worker sets it a minute below its own limit). ``docker run`` alone would
leave the container running when the docker client is killed.

Mounts (host path syntax handled for BOTH Windows and POSIX):
  * ``{clips_dir}``           -> ``/data/clips``  (read-only, the positive set)
  * ``dirname({out})``        -> ``/data/models`` (the container writes
                                  ``/data/models/<slug>.onnx``; the bind mount
                                  makes it appear at the host ``{out}`` the
                                  worker then stat()s for success)
  * named volume ``WAKE_TRAINER_CACHE_VOLUME`` -> ``/data/cache`` (the ~17.9 GB
                                  negative/feature dataset, downloaded once,
                                  reused forever)

It streams the container's stdout/stderr straight through and **returns the
container's exit code unchanged** — the worker's success contract is
``exit 0 AND <slug>.onnx exists at {out}``, so we must not mask the code.
(124: stopped at the deadline; 128+N: stopped by signal N.)

NOTHING IS HARDCODED TO ONE MACHINE: no fixed GPU index, no ``~/.domovoi`` path
baked in (``{out}`` and ``{clips_dir}`` arrive as args; ``models_dir`` is
derived here as ``dirname(out)``), no assumption a GPU (or even Docker on a
particular OS) exists.

The ``WAKE_TRAINER_*`` names below are read from the process environment.
The core's worker puts them there from its settings (``domovoi/.env`` or
Settings → Advanced → Wake words), so a household never needs a shell.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath

# ── Tunables (env-overridable; sensible defaults so the bare template works) ──
# Image name/tag. Override WAKE_TRAINER_IMAGE to use a registry-published image
# so sharers `docker pull` instead of building locally — see
# scripts/wake_word/DOCKER_TRAINER.md.
IMAGE = os.environ.get("WAKE_TRAINER_IMAGE", "domovoi-wake-trainer:latest")
# Named Docker volume holding the one-time ~17.9 GB negative/feature dataset.
# A NAMED volume (not a bind mount) because Windows C:\ bind mounts are
# dramatically slower for the I/O-heavy feature reads.
CACHE_VOLUME = os.environ.get("WAKE_TRAINER_CACHE_VOLUME", "domovoi_oww_cache")
# Override to point at a different docker binary (e.g. "podman", or on a Windows
# host that only has docker inside WSL: "wsl docker" won't work as argv[0] —
# install Docker Desktop, which puts a real docker.exe on PATH).
DOCKER = os.environ.get("WAKE_TRAINER_DOCKER", "docker")
# How many synthetic positive/validation clips the container should generate,
# and how many training steps to run. Surfaced as env so an operator can trade
# quality for speed (or iterate fast) without rebuilding the image. Empty ->
# the image's own defaults (n=5000 / val=1000 / steps=50000).
N_SAMPLES = os.environ.get("WAKE_TRAINER_N_SAMPLES", "")          # "" -> image default
N_SAMPLES_VAL = os.environ.get("WAKE_TRAINER_N_SAMPLES_VAL", "")  # "" -> image default
STEPS = os.environ.get("WAKE_TRAINER_STEPS", "")                  # "" -> image default (50000)
# Shared-memory size for the container. The training DataLoader's worker procs
# pass batches via /dev/shm; Docker's 64 MB default overflows mid-train. 2 GB is
# ample for the default batch sizes; raise for very large batch_n_per_class.
SHM_SIZE = os.environ.get("WAKE_TRAINER_SHM_SIZE", "2g")
# Oversample the real recorded clips so they reach this fraction of the synthetic
# positive set (the entrypoint duplicates each real clip; augmentation then varies
# the copies). "" -> the image default (0.2). Crank toward 0.3–0.5 for a hard mic
# like the XVF3800 once you've recorded a LARGE, varied real set — but more unique
# clips beat a bigger fraction on too-few recordings (overfit risk).
REAL_TARGET_FRACTION = os.environ.get("WAKE_TRAINER_REAL_TARGET_FRACTION", "")
# The container's name: fixed, so Docker itself refuses a second one.
CONTAINER = os.environ.get("WAKE_TRAINER_CONTAINER", "domovoi-wake-train")
# CPUs the container may use ("" = all but a quarter of the Docker host's,
# with at least two left free; see resource_limits), its CPU weight against
# everything else (1024 is Docker's default; 128 means the core, Whisper and
# Ollama win every contended slice), an optional fixed set of CPUs
# ("16-31"), and its memory cap (no swap on top: a run that outgrows it
# stops with an out-of-memory error instead of swapping the box to a crawl).
CPUS = os.environ.get("WAKE_TRAINER_CPUS", "")
CPU_SHARES = os.environ.get("WAKE_TRAINER_CPU_SHARES", "128")
CPUSET = os.environ.get("WAKE_TRAINER_CPUSET", "")
MEMORY = os.environ.get("WAKE_TRAINER_MEMORY", "12g")
# Seconds this wrapper may run before it stops the container itself ("" =
# no limit of its own). The core's worker sets it a minute under its own
# limit, so the container is gone before the worker gives up on the run.
DEADLINE_SEC = os.environ.get("WAKE_TRAINER_DEADLINE_SEC", "")
# "1" when the trainer was set up for a GPU: a training then refuses to run
# on the CPU (exit 75) when the GPU can't be reached, instead of taking
# over an hour under a limit sized for the GPU.
REQUIRE_GPU = os.environ.get("WAKE_TRAINER_REQUIRE_GPU", "") == "1"
EXIT_NO_GPU = 75
# Pronunciations for the phrase's words from the core's own phonemizer
# ("domovoi=D OW1 M OW2 V OY2;..."), passed to the container's
# train_runner.py, which prefers them to espeak-ng's.
PRONUNCIATIONS = os.environ.get("WAKE_PRONUNCIATIONS", "")
# The same words as IPA in the voice's symbols ("domovoi=dˈoʊmoʊvˌɔɪ"): the
# synthetic positives are spoken from these (train_runner.py).
SYNTH_IPA = os.environ.get("WAKE_SYNTH_IPA", "")
# "1" for a synthetic-voices-only word (the core's worker sets it from the
# word): no clips folder is mounted at all, and the entrypoint uses no
# recorded clip even if one were.
SYNTHETIC_ONLY = os.environ.get("WAKE_SYNTHETIC_ONLY", "") == "1"
# More near-miss phrases for the generator to speak ("domino;the movie"):
# a tuned copy of a published word gets that word's own list (the core's
# worker sets it, domovoi/wake_tuning.py).
EXTRA_NEGATIVES = os.environ.get("WAKE_EXTRA_NEGATIVES", "")

LABEL = "org.domovoi.wake-train"
# --preview ("Hear the training voices"): its own name and label, so a
# training's clean-up never stops a preview's container and the other way
# round.
PREVIEW_CONTAINER = os.environ.get("WAKE_TRAINER_PREVIEW_CONTAINER", "domovoi-wake-preview")
PREVIEW_LABEL = "org.domovoi.wake-preview"
PREVIEW_MEMORY = "4g"
# The house this run belongs to (the core sets it: its Docker suffix,
# domovoi/docker_names.py). Set, every container gets the label
# org.domovoi.house=<it> and --stop / the preview clean-up touch only
# containers with it, never another house's training on the same Docker.
# Unset (by hand): every container with the training label, as before.
HOUSE = os.environ.get("WAKE_TRAINER_HOUSE", "")
HOUSE_LABEL = "org.domovoi.house"


def house_labels() -> list[str]:
    return ["--label", f"{HOUSE_LABEL}={HOUSE}"] if HOUSE else []


def house_filter() -> list[str]:
    return ["--filter", f"label={HOUSE_LABEL}={HOUSE}"] if HOUSE else []


# The names a training or preview container had before houses had Docker
# names (1.6.0): with HOUSE set, an unlabelled container under one of them
# is this house's run from before its upgrade, and --stop takes it too.
LEGACY_NAMES = ("domovoi-wake-train", "domovoi-wake-preview")

# ── the shared cache volume ─────────────────────────────────────────────
# Every house on one Docker shares the cache volume (the ~17.5 GB of public
# training data is downloaded once). Its run folders (/data/cache/runs/<slug>)
# are the only per-word part, so their clean-up is made safe to share:
#  * a training run marks its folder in use (<folder>/.in-use holds its
#    container's id, written by the entrypoint, removed when it ends); a
#    folder whose mark names a training container still running (any
#    house's) is never touched;
#  * the bulk prune (--keep-only, words deleted while the core couldn't be
#    told) takes only folders untouched for CACHE_PRUNE_DAYS: another
#    house's words are never in this house's list, so age is the only safe
#    test;
#  * --forget (this house deleted the word) and the clean-up of recorded
#    clip copies after a stop skip folders in use.
CACHE_ROOT = "/data/cache/runs"
CACHE_PRUNE_DAYS = 30
_ID_RE = re.compile(r"^[0-9a-f]{12,64}\Z")


def live_runs() -> list[str]:
    """The ids of the training containers running now, every house's."""
    r = _docker(["ps", "-q", "--no-trunc", "--filter", f"label={LABEL}"], 30)
    out = r.stdout.split() if r is not None and r.returncode == 0 else []
    return [i for i in out if _ID_RE.match(i)]


def _in_use_sh(live: list[str]) -> str:
    """A sh function ``in_use DIR``: DIR's mark names a live container."""
    ids = " ".join(i for i in live if _ID_RE.match(i))
    return ('in_use() { [ -f "$1/.in-use" ] || return 1; m=$(head -c 64 "$1/.in-use" | tr -cd "0-9a-f"); '
            '[ -n "$m" ] || return 1; for l in ' + (ids or '""') + '; do '
            'case "$l" in "$m"*) return 0 ;; esac; done; return 1; }; ')


def real_copies_script(live: list[str], root: str = CACHE_ROOT) -> str:
    """Remove the recorded clips' copies a stopped or killed run left, in
    every run folder not in use."""
    return (_in_use_sh(live) + f'for d in {root}/*; do [ -d "$d" ] || continue; '
            'in_use "$d" && continue; '
            "find \"$d\" -path '*/positive_train/real_*.wav' -delete; done; true")


def forget_script(slugs: list[str], live: list[str], root: str = CACHE_ROOT) -> str:
    """Remove these words' run folders, unless a run is using one."""
    names = " ".join(x for x in slugs if _SLUG_RE.match(x))
    return (_in_use_sh(live) + f'for x in {names}; do d="{root}/$x"; [ -d "$d" ] || continue; '
            'in_use "$d" && continue; rm -rf "$d"; done; true')


def keep_only_script(slugs: list[str], live: list[str], root: str = CACHE_ROOT,
                     days: int = CACHE_PRUNE_DAYS) -> str:
    """Remove run folders that are not these words', not in use, and
    untouched for ``days`` days (another house's words are never in the
    list: only age tells they are abandoned)."""
    keep = " ".join(x for x in slugs if _SLUG_RE.match(x))
    return (_in_use_sh(live) + f'for d in {root}/*; do [ -d "$d" ] || continue; '
            'case " ' + keep + ' " in *" ${d##*/} "*) continue ;; esac; '
            'in_use "$d" && continue; '
            f'[ -n "$(find "$d" -maxdepth 0 -mtime +{int(days)})" ] && rm -rf "$d"; done; true')

_CPUSET_RE = re.compile(r"^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*\Z")
_MEMORY_RE = re.compile(r"^[0-9]+(\.[0-9]+)?[bkmg]?\Z", re.IGNORECASE)
_PRON_RE = re.compile(r"^[a-z0-9'.=; A-Z-]*\Z")
# word=IPA;...: plain words, IPA without blanks, quotes or shell characters.
_EXTRA_NEG_RE = re.compile(r"^[a-z0-9 ,.';-]{1,8000}\Z")
_SYNTH_RE = re.compile(r"^[a-z0-9'.-]+=[^\s=;\"'`$\\]{1,64}(;[a-z0-9'.-]+=[^\s=;\"'`$\\]{1,64})*\Z")


def log(msg: str) -> None:
    """Single-channel logging to stderr. The worker captures stdout+stderr and,
    on failure, persists the last 1000 chars of stderr (falling back to stdout)
    — so keep our own diagnostics on stderr where they survive."""
    print(f"[wake-trainer] {msg}", file=sys.stderr, flush=True)


def docker_argv() -> list[str]:
    """DOCKER may be a multi-token string (rare, e.g. 'podman --foo'); split it
    so it can prefix an argv list."""
    return DOCKER.split()


def docker_available() -> bool:
    """docker on PATH AND daemon reachable. ``docker info`` exits non-zero if the
    daemon is down, which is exactly the 'Docker Desktop not started' case."""
    exe = docker_argv()[0]
    if shutil.which(exe) is None:
        return False
    try:
        r = subprocess.run(
            [*docker_argv(), "info"],
            capture_output=True, text=True, timeout=30,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def docker_host_resources() -> tuple[int, int]:
    """(CPUs, memory bytes) of the Docker host as the daemon sees it (Docker
    Desktop's VM can differ from Windows' own count), or (0, 0)."""
    try:
        r = subprocess.run(
            [*docker_argv(), "info", "--format", "{{.NCPU}} {{.MemTotal}}"],
            capture_output=True, text=True, timeout=30,
        )
        ncpu, mem = r.stdout.split()
        return int(ncpu), int(mem)
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0, 0


def _cpuset_size(cpuset: str) -> int:
    """How many CPUs a list like "0-3,8" names."""
    n = 0
    for part in cpuset.split(","):
        lo, _, hi = part.partition("-")
        n += (int(hi) - int(lo) + 1) if hi else 1
    return max(0, n)


def resource_limits(ncpu: int, mem_bytes: int, *, cpus: str = "", cpu_shares: str = "128",
                    cpuset: str = "", memory: str = "12g") -> list[str]:
    """The ``docker run`` flags that keep live voice working while a wake
    word trains: a CPU cap that leaves the core, Whisper and Ollama their
    own cores (a quarter of the host's, at least two), a low CPU weight,
    an optional fixed CPU set, and a memory cap with no swap on top.
    ``ncpu``/``mem_bytes`` are the Docker host's (0 = unknown); the other
    values are the WAKE_TRAINER_* knobs (empty = the defaults here). A
    malformed knob is left out, never passed to docker."""
    flags: list[str] = []
    want = 0.0
    if cpus:
        try:
            want = float(cpus)
        except ValueError:
            log(f"WAKE_TRAINER_CPUS={cpus!r} is not a number; using the default")
    if want <= 0 and ncpu > 0:
        want = float(max(1, ncpu - max(2, ncpu // 4)))
    pinned = _cpuset_size(cpuset) if cpuset and _CPUSET_RE.match(cpuset) else 0
    if want > 0:
        if ncpu > 0:
            want = min(want, float(ncpu))
        if pinned:
            want = min(want, float(pinned))
        flags += ["--cpus", f"{want:g}"]
    if cpu_shares:
        if cpu_shares.isdigit() and 2 <= int(cpu_shares) <= 262144:
            flags += ["--cpu-shares", cpu_shares]
        else:
            log(f"WAKE_TRAINER_CPU_SHARES={cpu_shares!r} is not 2-262144; left out")
    if cpuset:
        if _CPUSET_RE.match(cpuset):
            flags += ["--cpuset-cpus", cpuset]
        else:
            log(f"WAKE_TRAINER_CPUSET={cpuset!r} is not a CPU list like 16-31; left out")
    if memory:
        if _MEMORY_RE.match(memory):
            # Never more than the Docker host minus 6 GiB for the core,
            # Whisper, Ollama and Postgres (at least 4 GiB for training).
            want_b = _size_bytes(memory)
            if mem_bytes > 0 and want_b > mem_bytes - 6 * 2**30:
                capped = max(4 * 2**30, mem_bytes - 6 * 2**30)
                if capped < want_b:
                    log(f"memory cap {memory} is more than this Docker host can spare; "
                        f"using {capped // 2**20}m")
                    memory = f"{capped // 2**20}m"
            flags += ["--memory", memory, "--memory-swap", memory]
        else:
            log(f"WAKE_TRAINER_MEMORY={memory!r} is not a size like 12g; left out")
    return flags


def _size_bytes(size: str) -> int:
    unit = size[-1].lower() if size[-1].isalpha() else "b"
    num = float(size[:-1] if size[-1].isalpha() else size)
    return int(num * {"b": 1, "k": 2**10, "m": 2**20, "g": 2**30}[unit])


def gpu_runtime_available() -> bool:
    """Authoritatively answer 'will --gpus work here?' by actually trying it.

    We run a throwaway probe that asks torch INSIDE the container whether it can
    see a CUDA device. This is the only reliable cross-platform test: ``docker
    info`` GPU hints differ between Docker Desktop (toolkit bundled) and native
    Linux, and the host's nvidia-smi says nothing about the *container's* GPU
    access. We MUST override the image's ENTRYPOINT (``python /opt/entrypoint.py``,
    which needs WAKE_SLUG/WAKE_PHRASE and would otherwise exit non-zero and look
    like a GPU failure) with ``--entrypoint python`` and run a tiny torch check.
    Exit 0 == torch sees the GPU; any non-zero/exception -> treat as CPU-only.

    Uses our own image (already built) so we don't pull anything extra. The
    probe container carries the training label, so ``--stop`` removes it too.
    """
    try:
        r = subprocess.run(
            [*docker_argv(), "run", "--rm", "--label", f"{LABEL}=probe", *house_labels(), "--gpus", "all",
             "--entrypoint", "python", IMAGE,
             "-c", "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)"],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode == 0:
            return True
        log(f"GPU probe non-zero ({r.returncode}); falling back to CPU. "
            f"stderr tail: {(r.stderr or '').strip()[-300:]}")
        return False
    except (OSError, subprocess.SubprocessError) as e:
        log(f"GPU probe failed ({e}); falling back to CPU.")
        return False


# WSL puts nvidia-smi here, outside the PATH a systemd unit gets (the core's
# own GPU probe has the same fallback, domovoi/handlers/homelab.py).
WSL_NVIDIA_SMI = "/usr/lib/wsl/lib/nvidia-smi"


def nvidia_smi() -> str | None:
    found = shutil.which("nvidia-smi")
    if found:
        return found
    if os.path.isfile(WSL_NVIDIA_SMI) and os.access(WSL_NVIDIA_SMI, os.X_OK):
        return WSL_NVIDIA_SMI
    return None


def select_gpu() -> tuple[str, int, str]:
    """Choose the LEAST-USED GPU: returns (device, count, uuid).

    We shell out to the HOST's nvidia-smi (not inside a container) to rank cards
    by used memory, so a multi-tenant box doesn't pile this run onto a card
    another job (Ollama) is hammering. Returns:
      * ('all', 1, uuid)       -> single GPU, use --gpus all
      * (str(index), n, uuid)  -> multi-GPU, use --gpus "device=<index>" AND
                                  CUDA_VISIBLE_DEVICES=<uuid> (see build_run_argv)
      * ('', 0, '')            -> nvidia-smi unavailable; caller may still try
                                  --gpus all if the container GPU probe passed.
    """
    smi = nvidia_smi()
    if smi is None:
        return ("", 0, "")
    try:
        r = subprocess.run(
            [smi,
             "--query-gpu=index,uuid,memory.used",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return ("", 0, "")
    if r.returncode != 0:
        return ("", 0, "")

    cards: list[tuple[int, int, str]] = []  # (mem_used_mib, index, uuid)
    for line in r.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != 3:
            continue
        try:
            idx, used = int(parts[0]), int(parts[2])
        except ValueError:
            continue
        cards.append((used, idx, parts[1]))

    if not cards:
        return ("", 0, "")
    if len(cards) == 1:
        return ("all", 1, cards[0][2])
    cards.sort()  # least-used memory first
    return (str(cards[0][1]), len(cards), cards[0][2])


def to_docker_mount_source(host_path: str) -> str:
    """Normalize a host path into a Docker-bind-mount source that is safe across
    Windows and POSIX *and* survives any later shlex round-trips.

    On Windows, ``C:\\Users\\alex\\.domovoi\\wake_clips\\hey_domovoi`` becomes
    ``C:/Users/alex/.domovoi/wake_clips/hey_domovoi`` (forward slashes — Docker
    Desktop accepts this and it dodges backslash-as-escape pitfalls). On POSIX
    the path is already fine. We resolve to an absolute path so a relative arg
    can't produce a surprise anonymous volume.
    """
    p = Path(host_path)
    try:
        p = p.resolve()
    except (OSError, RuntimeError):
        p = Path(os.path.abspath(host_path))
    s = str(p)
    # Detect a Windows drive path even when running under git-bash (where
    # os.name may be 'posix' but the path is still 'C:\...').
    if (os.name == "nt") or (len(s) >= 2 and s[1] == ":"):
        # Use PureWindowsPath to flip separators deterministically.
        s = str(PureWindowsPath(s)).replace("\\", "/")
    return s


def build_run_argv(
    clips_src: str,
    models_src: str,
    phrase: str,
    slug: str,
    gpu_flag: list[str],
    cuda_visible: str = "",
    limits: list[str] | tuple[str, ...] = (),
    synthetic_only: bool = False,
) -> list[str]:
    """Assemble the full ``docker run`` argv. ``gpu_flag`` is e.g.
    ['--gpus', 'all'] or ['--gpus', 'device=1'] or [] (CPU); ``limits`` is
    :func:`resource_limits`' flags. ``synthetic_only``: no clips mount at
    all, and ``WAKE_SYNTHETIC_ONLY=1`` for the entrypoint.

    ``cuda_visible`` (the chosen card's UUID) becomes CUDA_VISIBLE_DEVICES in
    the container. Under WSL2 (Docker Desktop, or Docker Engine in a distro
    with the NVIDIA Container Toolkit) ``--gpus device=N`` does not isolate a
    card: every GPU is reached through /dev/dxg, the container sees them all
    and torch takes cuda:0, whichever card was picked (measured 2026-10-13).
    CUDA honours CUDA_VISIBLE_DEVICES there, and a UUID can't be confused by
    CUDA's and nvidia-smi's different index orders. Harmless on native Linux,
    where the one card the container sees has that UUID."""
    argv: list[str] = [
        *docker_argv(), "run", "--rm",
        # An init as PID 1, so SIGTERM (docker stop, the docker client's
        # signal proxy) reaches the entrypoint, which then removes its
        # copies of the recorded clips; PID 1 itself ignores SIGTERM.
        "--init",
        # A fixed name (Docker refuses a second container by that name) and
        # the label --stop and the next run look for.
        "--name", CONTAINER,
        "--label", f"{LABEL}={slug}",
        *house_labels(),
        # The training DataLoader uses multiprocessing workers that pass tensor
        # batches through /dev/shm. Docker's default shm is only 64 MB, which
        # overflows mid-train ("RuntimeError: No space left on device" on a
        # /torch_* file). Bump it; override via WAKE_TRAINER_SHM_SIZE.
        "--shm-size", SHM_SIZE,
        *limits,
        *gpu_flag,
    ]
    if synthetic_only:
        # Synthetic voices only: no recording reaches the container.
        argv += ["-e", "WAKE_SYNTHETIC_ONLY=1"]
    else:
        argv += ["-v", f"{clips_src}:/data/clips:ro"]
    argv += [
        "-v", f"{models_src}:/data/models",
        "-v", f"{CACHE_VOLUME}:/data/cache",
        # Pass the training parameters as env into the container's entrypoint.
        "-e", f"WAKE_PHRASE={phrase}",
        "-e", f"WAKE_SLUG={slug}",
    ]
    if cuda_visible:
        argv += ["-e", f"CUDA_VISIBLE_DEVICES={cuda_visible}"]
    if N_SAMPLES:
        argv += ["-e", f"WAKE_N_SAMPLES={N_SAMPLES}"]
    if N_SAMPLES_VAL:
        argv += ["-e", f"WAKE_N_SAMPLES_VAL={N_SAMPLES_VAL}"]
    if STEPS:
        argv += ["-e", f"WAKE_STEPS={STEPS}"]
    if REAL_TARGET_FRACTION:
        argv += ["-e", f"WAKE_REAL_TARGET_FRACTION={REAL_TARGET_FRACTION}"]
    if PRONUNCIATIONS and _PRON_RE.match(PRONUNCIATIONS):
        argv += ["-e", f"WAKE_PRONUNCIATIONS={PRONUNCIATIONS}"]
    if SYNTH_IPA and _SYNTH_RE.match(SYNTH_IPA):
        argv += ["-e", f"WAKE_SYNTH_IPA={SYNTH_IPA}"]
    if EXTRA_NEGATIVES and _EXTRA_NEG_RE.match(EXTRA_NEGATIVES):
        argv += ["-e", f"WAKE_EXTRA_NEGATIVES={EXTRA_NEGATIVES}"]
    if LIVE_RUNS:
        # The other runs going on now (any house's): the entrypoint's own
        # clean-up of earlier runs' clip copies leaves their folders alone.
        argv += ["-e", f"WAKE_LIVE_RUNS={','.join(LIVE_RUNS)}"]
    argv.append(IMAGE)
    return argv


# Set by main() before a training run: the training containers running now.
LIVE_RUNS: list[str] = []


# How long a stopped training container gets to clean up after itself
# (the entrypoint removes its copies of the recorded clips on SIGTERM)
# before it is killed.
STOP_GRACE_SEC = 10
_SLUG_RE = re.compile(r"^[a-z0-9_]{1,80}\Z")


def _docker(args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run([*docker_argv(), *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"docker {args[0]} failed ({e})")
        return None


def remove_training_containers(reason: str) -> int:
    """Stop every container carrying the training label (the probe's
    included): ``docker stop`` first, so a training run gets
    ``STOP_GRACE_SEC`` to remove its copies of the recorded clips, then
    ``docker rm -f``; then :func:`scrub_cache` for whatever a killed run
    left. Returns how many containers it removed. Never raises."""
    ids = _own_containers(LABEL)
    if ids:
        _docker(["stop", "-t", str(STOP_GRACE_SEC), *ids], 30 + STOP_GRACE_SEC)
        _docker(["rm", "-f", *ids], 60)
        log(f"removed {len(ids)} training container(s) ({reason})")
    scrub_cache(real_copies_script(live_runs()), "copies of recorded clips")
    return len(ids)


def _own_containers(label: str) -> list[str]:
    """Ids of the containers with ``label`` that are this house's: with
    HOUSE set, those labelled with it, and unlabelled ones under a name the
    trainer used before 1.6.0 (this house's run from before its upgrade);
    without it, every one (by hand, as before)."""
    r = _docker(["ps", "-a", "--filter", f"label={label}", "--format",
                 '{{.ID}}\t{{.Names}}\t{{.Label "' + HOUSE_LABEL + '"}}'], 30)
    rows = r.stdout.splitlines() if r is not None and r.returncode == 0 else []
    ids = []
    for row in rows:
        cid, _, rest = row.partition("\t")
        name, _, house = rest.partition("\t")
        if not cid.strip():
            continue
        if not HOUSE or house.strip() == HOUSE or (not house.strip() and name.strip() in LEGACY_NAMES):
            ids.append(cid.strip())
    return ids


def _cache_volume_exists() -> bool:
    r = _docker(["volume", "inspect", CACHE_VOLUME], 30)
    return r is not None and r.returncode == 0


def scrub_cache(script: str, what: str) -> bool:
    """Run ``script`` (sh) in a throwaway container of the trainer image
    with the cache volume at /data/cache: how the copies of recorded clips
    a stopped or killed run left, or a deleted word's files, are removed.
    Nothing when the volume or the image isn't there (training never
    turned on: never creates the volume). True when it ran."""
    if not _cache_volume_exists():
        return False
    r = _docker(["image", "inspect", IMAGE], 30)
    if r is None or r.returncode != 0:
        log(f"no {IMAGE} image to remove {what} with")
        return False
    r = _docker(["run", "--rm", "--label", f"{LABEL}-clean=1", *house_labels(), "-v", f"{CACHE_VOLUME}:/data/cache",
                 "--entrypoint", "sh", IMAGE, "-c", f"mkdir -p /data/cache/runs && {script}"], 300)
    ok = r is not None and r.returncode == 0
    if not ok:
        log(f"could not remove {what} from {CACHE_VOLUME}")
    return ok


def forget_words(slugs: list[str]) -> bool:
    """Remove these words' run folders (synthetic clips, features, any
    copies of recordings) from the cache volume: a deleted wake word."""
    slugs = [x for x in slugs if _SLUG_RE.match(x)]
    if not slugs:
        return True
    return scrub_cache(forget_script(slugs, live_runs()), "the deleted words' training files")


def keep_only_words(slugs: list[str]) -> bool:
    """Remove every run folder but these words' (wake words deleted while
    the core couldn't be told)."""
    return scrub_cache(keep_only_script(slugs, live_runs()), "deleted words' training files")


class _Stopped(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def _on_signal(signum, _frame) -> None:  # pragma: no cover - exercised via a subprocess
    raise _Stopped(signum)


def _install_signal_handlers() -> None:
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_signal)
            except (OSError, ValueError):
                pass


def _ignore_signals() -> None:
    for name in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, signal.SIG_IGN)
            except (OSError, ValueError):
                pass


def run_container(run_argv: list[str], deadline_sec: float | None,
                  cleanup=None) -> int:
    """Run ``docker run`` (output straight through) and return its exit
    code. On a stop signal or at the deadline the container is removed
    first (``cleanup(reason)``; the training containers by default): 128+
    signal, or 124 at the deadline."""
    stop_containers = cleanup or remove_training_containers
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(run_argv)
        if deadline_sec is None:
            return proc.wait()
        try:
            return proc.wait(timeout=max(1.0, deadline_sec))
        except subprocess.TimeoutExpired:
            _ignore_signals()
            log(f"stopped after {int(deadline_sec)} s: the training time limit "
                f"(Settings > Advanced > Wake words) ran out")
            stop_containers("time limit")
            _reap(proc)
            return 124
    except _Stopped as e:
        _ignore_signals()
        log(f"told to stop (signal {e.signum}); removing the training container")
        stop_containers("stopped")
        if proc is not None:
            _reap(proc)
        return 128 + e.signum


def _reap(proc: subprocess.Popen) -> None:
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


# ── --test: the wake-word test ───────────────────────────────────────────

# An image with entrypoint.py --test says so with this label (Dockerfile).
TEST_IMAGE_LABEL = "org.domovoi.wake-trainer.test"
# Left of the test's time limit for the rest: starting up, the test voices,
# writing the result.
TEST_MARGIN_SEC = 600

# The test container's value of LABEL: --stop takes it with every other
# training container; its own clean-up takes only it.
TEST_LABEL_VALUE = "wake-test"   # a "-", so never a wake word's slug
EXIT_NO_TEST = 76   # the image is too old to test (or isn't there)


def remove_test_containers(reason: str) -> int:
    """Stop and remove this house's test container, never a training one."""
    ids = _own_containers(f"{LABEL}={TEST_LABEL_VALUE}")
    if ids:
        _docker(["stop", "-t", str(STOP_GRACE_SEC), *ids], 30 + STOP_GRACE_SEC)
        _docker(["rm", "-f", *ids], 60)
        log(f"removed {len(ids)} test container(s) ({reason})")
    return len(ids)


def image_can_test() -> bool:
    r = _docker(["image", "inspect", "-f",
                 '{{ index .Config.Labels "' + TEST_IMAGE_LABEL + '" }}', IMAGE], 30)
    return r is not None and r.returncode == 0 and r.stdout.strip() == "1"


def build_test_argv(models_src: str, out_src: str, phrase: str, slug: str,
                    gpu_flag: list[str], cuda_visible: str = "",
                    limits: list[str] | tuple[str, ...] = (),
                    budget: int | None = None) -> list[str]:
    """The ``docker run`` of the image's ``--test``: the trained model read
    only, the trace written to ``out_src``, the cache volume for the noise
    and room files, no network, and never a clips folder. The training's
    fixed name, so one of the two runs at a time."""
    argv: list[str] = [
        *docker_argv(), "run", "--rm", "--init",
        "--name", CONTAINER,
        "--label", f"{LABEL}={TEST_LABEL_VALUE}",
        *house_labels(),
        "--network", "none",
        "--shm-size", SHM_SIZE,
        *limits,
        *gpu_flag,
        "-v", f"{models_src}:/data/models:ro",
        "-v", f"{out_src}:/data/test",
        "-v", f"{CACHE_VOLUME}:/data/cache",
        # The words' run folders (copies of recordings, features made from
        # them) are covered with an empty one: a test never sees them.
        "--tmpfs", CACHE_ROOT,
        # Not WAKE_SLUG / WAKE_PHRASE: nothing here may look like a training.
        "-e", f"WAKE_TEST_PHRASE={phrase}",
        "-e", f"WAKE_TEST_SLUG={slug}",
    ]
    if budget is not None:
        # What the false-wake part may use: it saves its place and stops.
        argv += ["-e", f"WAKE_TEST_BUDGET_SEC={int(budget)}"]
    if cuda_visible:
        argv += ["-e", f"CUDA_VISIBLE_DEVICES={cuda_visible}"]
    if PRONUNCIATIONS and _PRON_RE.match(PRONUNCIATIONS):
        argv += ["-e", f"WAKE_PRONUNCIATIONS={PRONUNCIATIONS}"]
    if SYNTH_IPA and _SYNTH_RE.match(SYNTH_IPA):
        argv += ["-e", f"WAKE_SYNTH_IPA={SYNTH_IPA}"]
    if EXTRA_NEGATIVES and _EXTRA_NEG_RE.match(EXTRA_NEGATIVES):
        argv += ["-e", f"WAKE_EXTRA_NEGATIVES={EXTRA_NEGATIVES}"]
    argv += [IMAGE, "--test"]
    return argv


def choose_gpu() -> tuple[list[str], str, str]:
    """(the --gpus flags, CUDA_VISIBLE_DEVICES, what to call it); no flags
    when Docker can't reach a GPU."""
    if not gpu_runtime_available():
        return [], "", "CPU"
    device, count, uuid = select_gpu()
    if count > 1 and device not in ("", "all"):
        return (["--gpus", f"device={device}"], uuid,
                f"GPU device {device} {uuid} (of {count}, least-used)")
    # Single GPU, or nvidia-smi unavailable but the container probe passed
    # -> let Docker expose all GPUs.
    return (["--gpus", "all"], "",
            "GPU all" if count <= 1 else "GPU all (smi unavailable)")


def run_test(phrase: str, slug: str, models: str, out: str, deadline: float | None) -> int:
    """``--test``: score ``<models>/<slug>.onnx`` into ``<out>/trace.json``.
    0 on success; 2 when there is no model; 3 when Docker isn't there; 76
    when the image can't test. A GPU that can't be reached only makes it
    slower."""
    if not _SLUG_RE.match(slug):
        log(f"ERROR: not a wake word's slug: {slug!r}")
        return 2
    model = Path(models) / f"{slug}.onnx"
    if not model.is_file():
        log(f"ERROR: there is no trained model {model} to test.")
        return 2
    try:
        Path(out).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"ERROR: cannot create the test folder {out}: {e}")
        return 2
    if not docker_available():
        log("ERROR: Docker is not available, so the word can't be tested.")
        return 3
    if not image_can_test():
        log(f"ERROR: the trainer image {IMAGE!r} can't test a word; it is rebuilt with "
            f"the next update.")
        return EXIT_NO_TEST
    started = time.monotonic()
    try:
        gpu_flag, cuda_visible, backend = choose_gpu()
        ncpu, mem = docker_host_resources()
        limits = resource_limits(ncpu, mem, cpus=CPUS, cpu_shares=CPU_SHARES,
                                 cpuset=CPUSET, memory=MEMORY)
        budget = None if deadline is None else max(0, int(deadline) - TEST_MARGIN_SEC)
        argv = build_test_argv(to_docker_mount_source(models), to_docker_mount_source(out),
                               phrase, slug, gpu_flag, cuda_visible, limits, budget)
        log(f"backend = {backend}")
        log("running: " + " ".join(argv))
        remaining = None if deadline is None else deadline - (time.monotonic() - started)
        return run_container(argv, remaining, cleanup=remove_test_containers)
    except _Stopped as e:
        _ignore_signals()
        remove_test_containers("stopped")
        return 128 + e.signum


# ── --preview: "Hear the training voices" ────────────────────────────────

def remove_preview_containers(reason: str) -> int:
    """Remove every preview container (never a training one). Never raises."""
    ids = _own_containers(PREVIEW_LABEL)
    if ids:
        _docker(["rm", "-f", *ids], 60)
        log(f"removed {len(ids)} preview container(s) ({reason})")
    return len(ids)


def build_preview_argv(out_src: str, phrase: str, count: int,
                       limits: list[str] | tuple[str, ...] = ()) -> list[str]:
    """The ``docker run`` of the image's ``--preview`` mode: the phrase
    spoken by the trainer's own synthetic voices into ``out_src`` (mounted
    at /data/preview). On the CPU (a few short clips; the GPU stays with
    whatever is training), no cache volume and no network (the generator
    and its model are in the image), and never a clips folder."""
    argv: list[str] = [
        *docker_argv(), "run", "--rm", "--init",
        "--name", PREVIEW_CONTAINER,
        "--label", f"{PREVIEW_LABEL}=1",
        *house_labels(),
        "--network", "none",
        *limits,
        "-v", f"{out_src}:/data/preview",
        "-e", f"WAKE_PHRASE={phrase}",
        "-e", f"WAKE_PREVIEW_COUNT={int(count)}",
    ]
    if SYNTH_IPA and _SYNTH_RE.match(SYNTH_IPA):
        argv += ["-e", f"WAKE_SYNTH_IPA={SYNTH_IPA}"]
    argv += [IMAGE, "--preview"]
    return argv


def run_preview(phrase: str, out: str, count: int, deadline: float | None) -> int:
    """``--preview``: speak ``phrase`` ``count`` times with the training
    voices into ``out`` (preview_1.wav ...). 0 on success, the container's
    exit code otherwise; 3 when Docker or the image isn't there."""
    out_dir = Path(out)
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"ERROR: cannot create the preview folder {out_dir}: {e}")
        return 2
    if not docker_available():
        log("ERROR: Docker is not available, so the training voices can't speak. "
            "Start Docker (Docker Desktop on Windows/Mac).")
        return 3
    img = _docker(["image", "inspect", IMAGE], 30)
    if img is None or img.returncode != 0:
        log(f"ERROR: the trainer image {IMAGE!r} is not built. Turn on wake-word "
            f"training in Settings > Wake words (it builds the image).")
        return 3
    remove_preview_containers("left over from an earlier preview")
    ncpu, mem = docker_host_resources()
    # Two CPUs at most and a small memory cap: a preview never competes
    # with live voice (or a training) for more than that.
    limits = resource_limits(ncpu, mem, cpus=str(min(2, max(1, ncpu - 2))) if ncpu else "2",
                             cpu_shares=CPU_SHARES, cpuset=CPUSET, memory=PREVIEW_MEMORY)
    argv = build_preview_argv(to_docker_mount_source(str(out_dir)), phrase, count, limits)
    log("running: " + " ".join(argv))
    return run_container(argv, deadline, cleanup=remove_preview_containers)


def main() -> int:
    ap = argparse.ArgumentParser(description="Portable openWakeWord docker trainer wrapper")
    ap.add_argument("--stop", action="store_true",
                    help="remove any training container and the copies of recorded clips "
                         "it left, and exit (the worker's timeout/cancel/stop)")
    ap.add_argument("--forget", action="append", default=[], metavar="SLUG",
                    help="remove a deleted word's training files from the cache volume")
    ap.add_argument("--keep-only", metavar="SLUG,SLUG",
                    help="remove the training files of every word not listed")
    ap.add_argument("--clips", help="host positive-clips dir ({clips_dir})")
    ap.add_argument("--phrase", help="wake phrase, e.g. 'hey domovoi' ({phrase})")
    ap.add_argument("--slug", help="model slug; output is <slug>.onnx ({slug})")
    ap.add_argument("--out", help="host output path <...>/<slug>.onnx ({out}); with "
                                  "--preview, the folder the clips go to")
    ap.add_argument("--preview", action="store_true",
                    help="speak --phrase with the training's synthetic voices into the "
                         "--out folder (preview_1.wav ...) and exit; trains nothing")
    ap.add_argument("--test", action="store_true",
                    help="score the trained <--models>/<--slug>.onnx on test voices into "
                         "the --out folder (trace.json) and exit; trains nothing")
    ap.add_argument("--models", help="with --test: the folder holding the trained model")
    ap.add_argument("--stop-preview", action="store_true",
                    help="remove a running preview container and exit")
    ap.add_argument("--count", type=int, default=4,
                    help="with --preview: how many clips (1-8, default 4)")
    args = ap.parse_args()

    if args.stop_preview:
        remove_preview_containers("asked to stop")
        return 0
    if args.preview:
        missing = [f"--{k}" for k in ("phrase", "out") if not getattr(args, k)]
        if missing:
            ap.error("--preview needs " + ", ".join(missing))
        if not 1 <= args.count <= 8:
            ap.error("--count must be 1-8")
        _install_signal_handlers()
        deadline: float | None = None
        try:
            deadline = float(DEADLINE_SEC) if DEADLINE_SEC else None
        except ValueError:
            deadline = None
        try:
            return run_preview(args.phrase, args.out, args.count,
                               deadline if deadline and deadline > 0 else None)
        except _Stopped as e:
            _ignore_signals()
            remove_preview_containers("stopped")
            return 128 + e.signum

    if args.test:
        missing = [f"--{k}" for k in ("phrase", "slug", "models", "out") if not getattr(args, k)]
        if missing:
            ap.error("--test needs " + ", ".join(missing))
        _install_signal_handlers()
        try:
            limit = float(DEADLINE_SEC) if DEADLINE_SEC else 0.0
        except ValueError:
            limit = 0.0
        return run_test(args.phrase, args.slug, args.models, args.out,
                        limit if limit > 0 else None)

    if args.stop or args.forget or args.keep_only is not None:
        ok = True
        if args.stop:
            if not remove_training_containers("asked to stop"):
                log("no training container to stop")
        if args.forget:
            ok = forget_words(args.forget) and ok
        if args.keep_only is not None:
            ok = keep_only_words([x for x in args.keep_only.split(",") if x]) and ok
        return 0 if ok else 1
    missing = [f"--{k}" for k in ("clips", "phrase", "slug", "out") if not getattr(args, k)]
    if missing:
        ap.error("the following arguments are required: " + ", ".join(missing))

    started = time.monotonic()
    _install_signal_handlers()
    deadline: float | None = None
    if DEADLINE_SEC:
        try:
            deadline = float(DEADLINE_SEC)
        except ValueError:
            log(f"WAKE_TRAINER_DEADLINE_SEC={DEADLINE_SEC!r} is not a number; no deadline")
        if deadline is not None and deadline <= 0:
            deadline = None

    out_path = Path(args.out)
    slug = args.slug

    # (1) Derive models_dir OURSELVES from --out. The worker guarantees this dir
    # exists (out_path.parent.mkdir), but we don't depend on that — make sure.
    models_dir = out_path.parent
    try:
        models_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        log(f"ERROR: cannot create models dir {models_dir}: {e}")
        return 2

    # Sanity: the contract is that <slug>.onnx lands at {out}. If the operator's
    # template ever drifts so {out} stem != slug, warn loudly — the worker
    # stat()s {out} but the container writes /data/models/<slug>.onnx.
    if out_path.name != f"{slug}.onnx":
        log(f"WARNING: --out basename {out_path.name!r} != {slug}.onnx; "
            f"the container writes <slug>.onnx into the models mount, so the "
            f"worker may not find {out_path.name}.")

    clips_dir = Path(args.clips)
    if SYNTHETIC_ONLY:
        log("synthetic voices only: no clips folder is mounted")
    elif not clips_dir.is_dir():
        log(f"ERROR: clips dir does not exist: {clips_dir}. Record positive "
            f"clips first (Wake Words tab) — nothing to train on.")
        return 2

    try:
        # (2) Probe capabilities.
        if not docker_available():
            log("ERROR: Docker is not available. The 'docker' binary must be on "
                "PATH and the daemon running.\n"
                "  * Windows/Mac: install & start Docker Desktop (WSL2 engine on "
                "Windows).\n"
                "  * Linux: install docker-ce + start the daemon (and the "
                "nvidia-container-toolkit if you want GPU).\n"
                "openWakeWord training is Linux-only, so a Linux container is "
                "required even on a Windows/Mac host. See "
                "scripts/wake_word/DOCKER_TRAINER.md.")
            return 3

        # Ensure the image exists locally; if not, tell the operator how to get it.
        img_check = subprocess.run(
            [*docker_argv(), "image", "inspect", IMAGE],
            capture_output=True, text=True,
        )
        if img_check.returncode != 0:
            log(f"ERROR: image {IMAGE!r} not found locally. Turn training on in "
                f"Settings > Wake words (it builds the image), or build it once:\n"
                f"  docker build -t {IMAGE} scripts/wake_word/docker\n"
                f"See scripts/wake_word/DOCKER_TRAINER.md.")
            return 3

        # One training at a time: anything still carrying the label is left
        # over from a run that was cut off.
        remove_training_containers("left over from an earlier run")

        # (3) Decide GPU vs CPU. Two independent signals must agree for GPU:
        #     (a) the container can actually use --gpus (gpu_runtime_available), and
        #     (b) we can pick a card (or it's a single-GPU host).
        gpu_flag, cuda_visible, backend = choose_gpu()
        if not gpu_flag:
            if REQUIRE_GPU:
                log("ERROR: training was set up for the GPU, and Docker can't reach it now "
                    "(the GPU probe above says why). Not training on the CPU: it would take "
                    "over an hour under a time limit sized for the GPU. Settings > Wake words "
                    "> Check the GPU and trainer again (Restart Domovoi first if the NVIDIA "
                    "Container Toolkit was lost), or turn training on again with the CPU.")
                return EXIT_NO_GPU
            log("No usable GPU runtime detected; training on CPU (at the defaults "
                "about 75 min on 8 cores against about 20 min on an RTX 4070 Ti "
                "SUPER, measured 2026-10-13; the synthetic speech generation is "
                "the slow part). The same image runs CPU-only when --gpus is "
                "omitted. On Docker Engine with an NVIDIA card, install the "
                "NVIDIA Container Toolkit (DOCKER_TRAINER.md).")

        ncpu, mem = docker_host_resources()
        limits = resource_limits(ncpu, mem, cpus=CPUS, cpu_shares=CPU_SHARES,
                                 cpuset=CPUSET, memory=MEMORY)

        # (4) Build + run.
        clips_src = to_docker_mount_source(args.clips)
        models_src = to_docker_mount_source(str(models_dir))
        LIVE_RUNS[:] = live_runs()
        run_argv = build_run_argv(clips_src, models_src, args.phrase, slug, gpu_flag,
                                  cuda_visible, limits, synthetic_only=SYNTHETIC_ONLY)

        # (5) Log the chosen backend + the exact command (stderr).
        log(f"backend = {backend}")
        log(f"image   = {IMAGE}")
        log(f"limits  = {' '.join(limits) or 'none'} (Docker host: {ncpu} CPUs)")
        log("clips   = none (synthetic voices only)" if SYNTHETIC_ONLY
            else f"clips   = {clips_src} -> /data/clips:ro")
        log(f"models  = {models_src} -> /data/models  (expecting /data/models/{slug}.onnx)")
        log(f"cache   = {CACHE_VOLUME} -> /data/cache")
        log("running: " + " ".join(run_argv))

        # Stream stdout/stderr straight through (inherit this process's fds) and
        # return the container's exit code UNCHANGED — the worker's success gate is
        # exit 0 + <slug>.onnx present at {out}, so we must not remap the code.
        remaining = None if deadline is None else deadline - (time.monotonic() - started)
        try:
            return run_container(run_argv, remaining)
        except OSError as e:
            log(f"ERROR: failed to launch docker: {e}")
            return 3
    except _Stopped as e:
        # Told to stop while still probing: nothing of ours may be left.
        _ignore_signals()
        remove_training_containers("stopped")
        return 128 + e.signum


if __name__ == "__main__":
    sys.exit(main())
