#!/usr/bin/env python3
"""Container entrypoint for the portable openWakeWord trainer.

Runs IDENTICALLY whether the host launched us with ``--gpus`` or not: we ask
``torch.cuda.is_available()`` (which honors any ``CUDA_VISIBLE_DEVICES`` the
host wrapper set) and route generation/training to ``cuda`` or ``cpu``
accordingly. Steps:

  1. Detect device (GPU vs CPU) and print it.
  2. Ensure the one-time ~17.5 GB negative/feature dataset is in the NAMED cache
     volume at /data/cache — download once, gated by a sentinel file so reruns
     skip it. (Detects cached-vs-fresh; NOT baked into the image.)
  3. Render the training YAML from env (WAKE_PHRASE/WAKE_SLUG/...).
  4. Generate synthetic positives via piper-sample-generator (driven internally
     by openWakeWord's train.py --generate_clips), then augment.
  5. Inject the real positive clips from /data/clips (resampled to 16 kHz) into
     the positive set before/at augmentation.
  6. Train -> export ONNX -> copy to /data/models/<slug>.onnx.
  7. Exit non-zero on ANY failure (the host worker's success gate is exit 0 +
     <slug>.onnx present at the host {out}, which is /data/models/<slug>.onnx
     via the bind mount).

``--test`` (the wake-word test) speaks the word in voices and noise the
training never used, scores every chunk with the trained model and writes
``/data/test/trace.json``; see :func:`run_test`.

``--warm`` (no WAKE_SLUG needed) does step 2 only and exits: the
dashboard's "Turn on wake-word training" runs it once, so the first Train
doesn't start with an 18 GB download. Either way the process lowers its
own CPU/IO priority first (WAKE_NICE, default 10).

NOTHING here assumes a GPU exists or knows any host path — /data/clips,
/data/models, /data/cache are fixed in-container mountpoints the wrapper binds.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

OWW_REPO = Path("/opt/openWakeWord")
TRAIN_PY = OWW_REPO / "openwakeword" / "train.py"
TEMPLATE = Path("/opt/train_config.template.yaml")
TRAIN_RUNNER = Path("/opt/train_runner.py")

CACHE = Path(os.environ.get("OWW_CACHE", "/data/cache"))
CLIPS_IN = Path("/data/clips")          # read-only real positives (host bind)
MODELS_OUT = Path("/data/models")       # host bind; we write <slug>.onnx here

SENTINEL = CACHE / ".oww_data_complete"
FEATURES_DIR = CACHE / "openwakeword_features"

# Augmentation AUDIO (real WAVs the --augment_clips stage os.scandir()s). These
# are SEPARATE from the precomputed feature .npy's in FEATURES_DIR — the augment
# stage needs actual room-impulse-response and background WAV files, not feature
# tensors. Each is downloaded once into the named cache volume and sentinel-gated.
RIR_DIR = CACHE / "mit_rirs"
RIR_SENTINEL = CACHE / ".oww_rirs_complete"
BACKGROUND_DIR = CACHE / "background_clips"
BACKGROUND_SENTINEL = CACHE / ".oww_background_complete"

# openWakeWord's curated background-noise sample packs (music + general audio).
# Sufficient for a working model; full-quality training would add AudioSet /
# Common Voice (see DOCKER_TRAINER.md).
BACKGROUND_ZIP_URLS = [
    "https://f002.backblazeb2.com/file/openwakeword-resources/data/fma_sample.zip",
    "https://f002.backblazeb2.com/file/openwakeword-resources/data/fsd50k_sample.zip",
]

# Pins (read 2026-10-13): the Hugging Face dataset commits the downloads
# come from, the SHA-256 of the two feature files at that commit (their LFS
# object ids) and of the two background zips. A file that doesn't match is
# refused. The MIT impulse responses stream through `datasets` at their
# pinned commit; their 270 WAVs are not hashed one by one.
FEATURES_REPO = "davidscripka/openwakeword_features"
FEATURES_REVISION = "985bf1b47e7f19c07741af82bfe32d5a9dc56096"
FEATURES_SHA256 = {
    "openwakeword_features_ACAV100M_2000_hrs_16bit.npy":
        "721a66d0682c65a1b5c1da0aa109409cede1d20e28b15235c344b000cbb7654f",
    "validation_set_features.npy":
        "a56a8a0f8e0efb91900acc6de4c0cdf4c564842e8475a7d49b36c039e17a690f",
}
RIRS_REPO = "davidscripka/MIT_environmental_impulse_responses"
RIRS_REVISION = "b824a1ef2821f112fda0b9cb26e4278c62b425bb"
BACKGROUND_ZIP_SHA256 = {
    "fma_sample.zip": "bcf6b79a279ecb02f321dfaf6354f274955c4c770cfe5b6101016604b6bff1a5",
    "fsd50k_sample.zip": "faef06b7d4ebc3e59b083a1158337f75db7465af3cd62ddd3ef19266d20bf036",
}
# Written once the feature files were checked against FEATURES_SHA256 (a
# cache filled before the pins gets checked once).
VERIFIED = CACHE / f".oww_data_verified_{FEATURES_REVISION[:12]}"


def sha256_file(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_features() -> None:
    """Every pinned feature file is there and matches its SHA-256 (about a
    minute for the 17.3 GB one, once)."""
    if VERIFIED.is_file():
        return
    log("checking the training data against its pinned SHA-256 (once) ...")
    for name, want in FEATURES_SHA256.items():
        hits = sorted(FEATURES_DIR.rglob(name))
        if not hits:
            die(f"{name} is missing from {FEATURES_DIR}", 4)
        got = sha256_file(hits[0])
        if got != want:
            die(f"{name} has SHA-256 {got}, the pinned commit's is {want}: refused. "
                f"Remove the cache volume (Settings > Wake words > Turn off and free the "
                f"space) and turn training on again.", 4)
    VERIFIED.write_text("ok\n")
    log("training data matches its pins.")


def log(msg: str) -> None:
    print(f"[entrypoint] {msg}", flush=True)


def die(msg: str, code: int = 1) -> "None":
    print(f"[entrypoint] FATAL: {msg}", file=sys.stderr, flush=True)
    sys.exit(code)


def detect_device() -> str:
    """'cuda' if torch sees a usable GPU (honoring CUDA_VISIBLE_DEVICES), else
    'cpu'. We also print nvidia-smi's view so a torch-says-False-but-smi-works
    mismatch is diagnosable from the captured log."""
    try:
        import torch
    except Exception as e:  # torch should always be present, but be defensive
        die(f"torch import failed inside the image: {e}", 1)
    avail = torch.cuda.is_available()
    if avail:
        try:
            name = torch.cuda.get_device_name(0)
        except Exception:
            name = "unknown"
        log(f"device = GPU (torch.cuda.is_available()=True, {name}, "
            f"CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES', '<unset>')})")
        return "cuda"
    log("device = CPU (torch.cuda.is_available()=False — host omitted --gpus or "
        "no GPU runtime). Training will be slower but is fully supported.")
    return "cpu"


def ensure_dataset() -> None:
    """Download the one-time negative/feature dataset into the NAMED cache
    volume, gated by a sentinel so reruns skip the ~17.5 GB pull. Detects
    cached-vs-fresh. The data is NOT baked into the image."""
    CACHE.mkdir(parents=True, exist_ok=True)
    if SENTINEL.is_file():
        log(f"cache HIT: dataset present at {CACHE} (sentinel exists) — "
            f"skipping ~17.5 GB download.")
        verify_features()
        return
    log(f"cache MISS: downloading one-time openWakeWord feature dataset into "
        f"{CACHE} (~17.5 GB; first run only) ...")
    FEATURES_DIR.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import snapshot_download
        # Precomputed ACAV100M negative features + validation set used by
        # openWakeWord training. ~17.5 GB on disk.
        snapshot_download(
            FEATURES_REPO,
            repo_type="dataset",
            revision=FEATURES_REVISION,
            local_dir=str(FEATURES_DIR),
        )
    except Exception as e:
        # The traceback goes to the log first: the dashboard's "what it
        # printed last" shows it, and the one-line reason alone (an error
        # raised deep in a library) was not enough to find the cause.
        import traceback
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()
        die(f"feature dataset download failed: {e}. Re-running resumes "
            f"(huggingface_hub caches partial files); check container network "
            f"+ that the named cache volume has room for ~17.5 GB.", 4)
    verify_features()
    SENTINEL.write_text("ok\n")
    log("cache download complete; sentinel written.")


def rir_to_int16(path):
    """One impulse response WAV as 16-bit PCM samples, the way the notebook
    wrote them: read as floats, scaled by 32767, cut to int16. A stereo
    file is averaged to mono. soundfile does the reading (it is in the
    image); the sample rate is not changed (the files are 16 kHz)."""
    import numpy as np
    import soundfile as sf

    array, _rate = sf.read(str(path), dtype="float64")
    if array.ndim > 1:
        array = array.mean(axis=1)
    return (array * 32767).astype(np.int16)


def ensure_rirs() -> None:
    """Download the MIT environmental impulse responses into <cache>/mit_rirs as
    16 kHz 16-bit PCM WAVs (verbatim from the notebook's RIR cell). The
    --augment_clips stage os.scandir()s rir_paths for real WAVs; pointing it at
    the feature .npy dir would crash it. Sentinel-gated so reruns skip.

    The repo is a plain folder of WAVs, fetched at its pinned commit with
    huggingface_hub (as the feature files are), not through the `datasets`
    library: `datasets` 4 and later decode audio through torchcodec, which
    the image does not have, and the trainer has no other use for it."""
    if RIR_SENTINEL.is_file() and any(RIR_DIR.glob("*.wav")):
        log(f"RIR cache HIT: {RIR_DIR} (sentinel exists) — skipping download.")
        return
    log(f"RIR cache MISS: downloading MIT impulse responses -> {RIR_DIR} ...")
    RIR_DIR.mkdir(parents=True, exist_ok=True)
    staging = CACHE / "mit_rirs_download"
    try:
        import scipy.io.wavfile
        from huggingface_hub import snapshot_download
        snapshot_download(
            RIRS_REPO,
            repo_type="dataset",
            revision=RIRS_REVISION,
            allow_patterns=["*.wav"],
            local_dir=str(staging),
        )
        n = 0
        for wav in sorted(staging.rglob("*.wav")):
            scipy.io.wavfile.write(str(RIR_DIR / wav.name), 16000, rir_to_int16(wav))
            n += 1
    except Exception as e:
        die(f"RIR download failed: {e}. The augment stage needs real WAVs under "
            f"{RIR_DIR}; check container network access to huggingface.co.", 4)
    shutil.rmtree(staging, ignore_errors=True)
    if n == 0:
        die(f"RIR download produced 0 files in {RIR_DIR}.", 4)
    RIR_SENTINEL.write_text("ok\n")
    log(f"RIR download complete: {n} impulse responses; sentinel written.")


def ensure_background() -> None:
    """Download openWakeWord's curated background-noise sample packs (fma_sample +
    fsd50k_sample zips from the openwakeword-resources bucket), extract their
    WAVs into <cache>/background_clips. Sentinel-gated so reruns skip."""
    if BACKGROUND_SENTINEL.is_file() and any(BACKGROUND_DIR.glob("*.wav")):
        log(f"background cache HIT: {BACKGROUND_DIR} (sentinel exists) — skipping.")
        return
    log(f"background cache MISS: downloading noise sample packs -> {BACKGROUND_DIR} ...")
    BACKGROUND_DIR.mkdir(parents=True, exist_ok=True)
    import urllib.request
    import zipfile
    import tempfile
    total = 0
    for url in BACKGROUND_ZIP_URLS:
        try:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
                tmp_path = tmp.name
            log(f"  fetching {url}")
            urllib.request.urlretrieve(url, tmp_path)
            name = url.rsplit("/", 1)[-1]
            got = sha256_file(Path(tmp_path))
            if got != BACKGROUND_ZIP_SHA256.get(name):
                os.unlink(tmp_path)
                die(f"{name} has SHA-256 {got}, pinned {BACKGROUND_ZIP_SHA256.get(name)}: "
                    f"refused.", 4)
            with zipfile.ZipFile(tmp_path) as zf:
                for member in zf.namelist():
                    if member.lower().endswith(".wav"):
                        # Flatten into BACKGROUND_DIR (scandir is non-recursive).
                        data = zf.read(member)
                        name = Path(member).name
                        if not name:
                            continue
                        (BACKGROUND_DIR / name).write_bytes(data)
                        total += 1
            os.unlink(tmp_path)
        except Exception as e:
            die(f"background download/extract failed for {url}: {e}. The augment "
                f"stage needs real WAVs under {BACKGROUND_DIR}.", 4)
    if total == 0:
        die(f"background download produced 0 WAVs in {BACKGROUND_DIR}.", 4)
    BACKGROUND_SENTINEL.write_text("ok\n")
    log(f"background download complete: {total} clips; sentinel written.")


def discover(glob_root: Path, *patterns: str) -> str:
    """Return the first file under glob_root matching any pattern, or ''.
    The exact filenames in the feature dataset have shifted across openWakeWord
    releases, so we discover rather than hardcode."""
    for pat in patterns:
        hits = sorted(glob_root.rglob(pat))
        if hits:
            return str(hits[0])
    return ""


def discover_dir(glob_root: Path, *patterns: str) -> str:
    for pat in patterns:
        for p in sorted(glob_root.rglob(pat)):
            if p.is_dir():
                return str(p)
    return ""


def _first_npy_excluding(glob_root: Path, exclude: str) -> str:
    """First .npy under glob_root that isn't `exclude` (the FP-validation file).
    Fallback for the ACAV100M negative-features file if naming shifts."""
    for p in sorted(glob_root.rglob("*.npy")):
        if str(p) != exclude:
            return str(p)
    return ""


def near_misses(phrase: str) -> list[str]:
    """The phrase's near misses for custom_negative_phrases (train_runner.py
    works them out from the phrase and the CMU dictionary); [] if that
    fails, which costs the extra negatives and nothing else."""
    import importlib.util

    try:
        spec = importlib.util.spec_from_file_location("_train_runner", TRAIN_RUNNER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        phrases = mod.phrase_near_misses(phrase)
    except Exception as e:  # noqa: BLE001
        log(f"no near-miss negatives: {e}")
        return []
    log(f"near-miss negatives ({len(phrases)}): {', '.join(phrases)}")
    return phrases


# ── Extra training material (optional mounts) ───────────────────────────
#
# A run may be handed more than the cache's datasets, all of it synthetic
# or recorded-free (the published models' recipe uses these; a household
# word normally doesn't):
#   /data/synthetic            more synthetic positives (other voices,
#                              speeds, pitches), copied into positive_train
#   /data/synthetic_negatives  more synthetic near misses ("domino", "the
#                              movie"), copied into negative_train
#   /data/rirs                 more room impulse responses (WAVs)
#   /data/background           more background noise / music beds (WAVs)
# and two environment knobs:
#   WAKE_EXTRA_NEGATIVES  more near-miss phrases for the generator to speak
#                         ("domino;do move;the movie"), on top of the ones
#                         worked out from the phrase
#   WAKE_SKIP_MIT_RIRS=1  leave out the MIT impulse responses (no licence
#                         stated) when /data/rirs holds impulse responses
#   WAKE_FP_VAL_NPY       a false-wake validation features file to use
#                         instead of the dataset's (which includes MUSDB18)
# None of these is ever a household recording: WAKE_SYNTHETIC_ONLY does not
# turn them off.
EXTRA_POS_IN = Path("/data/synthetic")
EXTRA_NEG_IN = Path("/data/synthetic_negatives")
EXTRA_RIRS_IN = Path("/data/rirs")
EXTRA_BACKGROUND_IN = Path("/data/background")
EXTRA_FINGERPRINT = ".extra_clips.sha256"
EXTRA_PREFIX = "extra_"
_EXTRA_PHRASE_RE = None
MAX_EXTRA_NEGATIVES = 500


def extra_negative_phrases(raw: str | None, phrase: str = "") -> list[str]:
    """WAKE_EXTRA_NEGATIVES, split on ";" or new lines: lower case, letters,
    digits, spaces and , . ' - only, no repeats, never the phrase itself."""
    import re

    global _EXTRA_PHRASE_RE
    if _EXTRA_PHRASE_RE is None:
        _EXTRA_PHRASE_RE = re.compile(r"^[a-z0-9][a-z0-9 ,.'-]{0,79}\Z")
    out: list[str] = []
    own = " ".join((phrase or "").lower().split())
    for part in re.split(r"[;\n]", raw or ""):
        p = " ".join(part.lower().split())
        if p and p != own and _EXTRA_PHRASE_RE.match(p) and p not in out:
            out.append(p)
        if len(out) >= MAX_EXTRA_NEGATIVES:
            break
    return out


def custom_negatives(phrase: str) -> list[str]:
    """The phrase's near misses, then the extra ones (no repeats)."""
    out = list(near_misses(phrase))
    for p in extra_negative_phrases(os.environ.get("WAKE_EXTRA_NEGATIVES", ""), phrase):
        if p not in out:
            out.append(p)
    return out


def _has_wavs(d: Path) -> bool:
    try:
        return d.is_dir() and any(d.rglob("*.wav"))
    except OSError:
        return False


def _wav_dirs(root: Path) -> list[str]:
    """``root`` and every folder under it holding WAVs (train.py's augment
    stage scandir()s each path, not recursively)."""
    found = []
    for d in sorted({p.parent for p in root.rglob("*.wav")}):
        found.append(str(d))
    return found


#: The folders a training augments from instead of the whole cache ones
#: ("rirs" / "background"), set by :func:`prepare_split`.
TRAIN_DIRS: dict[str, Path] = {}


def augmentation_dirs() -> tuple[list[str], list[str]]:
    """(rir_paths, background_paths) for the config: the cache's own, then
    the extra mounts'. The MIT impulse responses are left out only when
    WAKE_SKIP_MIT_RIRS=1 and extra impulse responses are there."""
    rir_dir = TRAIN_DIRS.get("rirs", RIR_DIR)
    background_dir = TRAIN_DIRS.get("background", BACKGROUND_DIR)
    rirs: list[str] = []
    extra_rirs = _wav_dirs(EXTRA_RIRS_IN) if _has_wavs(EXTRA_RIRS_IN) else []
    if not (skip_mit_rirs() and extra_rirs):
        rirs.append(str(rir_dir))
    rirs += extra_rirs
    background = [str(background_dir)]
    if _has_wavs(EXTRA_BACKGROUND_IN):
        background += _wav_dirs(EXTRA_BACKGROUND_IN)
    return rirs, background


def skip_mit_rirs() -> bool:
    return os.environ.get("WAKE_SKIP_MIT_RIRS", "") == "1" and _has_wavs(EXTRA_RIRS_IN)


def extra_clips() -> tuple[list[Path], list[Path]]:
    pos = sorted(EXTRA_POS_IN.rglob("*.wav")) if EXTRA_POS_IN.is_dir() else []
    neg = sorted(EXTRA_NEG_IN.rglob("*.wav")) if EXTRA_NEG_IN.is_dir() else []
    return pos, neg


def extra_fingerprint(pos: list[Path], neg: list[Path]) -> str:
    """Names and sizes of the extra clips (they are many and synthetic: a
    changed set is what matters, not every byte)."""
    import hashlib

    h = hashlib.sha256()
    for tag, files in (("pos", pos), ("neg", neg)):
        for f in files:
            try:
                size = f.stat().st_size
            except OSError:
                size = -1
            h.update(f"{tag}\0{f.as_posix()}\0{size}\n".encode("utf-8"))
    return h.hexdigest()


def inject_extra_clips(model_dir: Path) -> tuple[int, int]:
    """Copy the extra synthetic positives and negatives into the run's
    positive_train / negative_train (``extra_*.wav``, 16 kHz mono), after
    removing the previous run's copies. When the set differs from the one
    the stored features were computed from, the features are dropped so
    --augment_clips computes them again. Returns (positives, negatives)."""
    pos, neg = extra_clips()
    stamp = model_dir / EXTRA_FINGERPRINT
    want = extra_fingerprint(pos, neg)
    before = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else ""
    stale = False
    for sub in ("positive_train", "negative_train"):
        d = model_dir / sub
        if d.is_dir():
            for old in d.glob(f"{EXTRA_PREFIX}*.wav"):
                old.unlink()
                stale = True
    # No extras now and none before (and nothing a killed run left): done.
    if not pos and not neg and not before and not stale:
        return 0, 0
    if before != want or (not pos and not neg):
        for name in FEATURE_FILES:
            f = model_dir / name
            if f.is_file():
                f.unlink()
        if stamp.is_file():
            stamp.unlink()
        log("extra synthetic clips changed since the last run; features are computed again.")
    written = []
    for files, sub in ((pos, "positive_train"), (neg, "negative_train")):
        d = model_dir / sub
        d.mkdir(parents=True, exist_ok=True)
        n = 0
        for i, w in enumerate(files):
            try:
                _copy_16k(w, d / f"{EXTRA_PREFIX}{i:06d}.wav")
                n += 1
            except Exception as e:  # noqa: BLE001
                log(f"  skip {w.name}: {e}")
        written.append(n)
    log(f"extra synthetic clips: {written[0]} positives, {written[1]} negatives")
    return written[0], written[1]


def mark_extra_current(model_dir: Path) -> None:
    pos, neg = extra_clips()
    if pos or neg:
        (model_dir / EXTRA_FINGERPRINT).write_text(
            extra_fingerprint(pos, neg) + "\n", encoding="utf-8")


def drop_extra_copies(model_dir: Path) -> None:
    """The extra clips' copies go at the end of a run (they can be tens of
    thousands of files; the next run copies them again)."""
    for sub in ("positive_train", "negative_train"):
        d = model_dir / sub
        if d.is_dir():
            for f in d.glob(f"{EXTRA_PREFIX}*.wav"):
                try:
                    f.unlink()
                except OSError:
                    pass


def _copy_16k(src: Path, dst: Path) -> None:
    import soundfile as sf

    data, sr = sf.read(str(src))
    if getattr(data, "ndim", 1) > 1:
        data = data.mean(axis=1)
    if sr != 16000:
        from math import gcd

        from scipy.signal import resample_poly
        g = gcd(int(sr), 16000)
        data = resample_poly(data, 16000 // g, int(sr) // g)
    sf.write(str(dst), data, 16000, subtype="PCM_16")


def render_config(slug: str, phrase: str, device: str, work: Path) -> Path:
    n_samples = os.environ.get("WAKE_N_SAMPLES", "5000")
    n_samples_val = os.environ.get("WAKE_N_SAMPLES_VAL", "1000")
    tts_batch = os.environ.get("WAKE_TTS_BATCH", "50" if device == "cuda" else "16")
    steps = os.environ.get("WAKE_STEPS", "50000")

    # FP-validation + negative ACAV100M features come from the precomputed
    # feature dataset (.npy's in FEATURES_DIR). The neg-features file is the big
    # ACAV100M one — exclude the validation file so we don't accidentally pick it.
    fp_val = discover(FEATURES_DIR, "validation_set_features.npy", "*validation*features*.npy")
    neg_feat = (discover(FEATURES_DIR, "*ACAV*.npy", "*negative*features*.npy")
                or _first_npy_excluding(FEATURES_DIR, fp_val))
    own_val = os.environ.get("WAKE_FP_VAL_NPY", "").strip()
    if own_val:
        if not Path(own_val).is_file():
            die(f"WAKE_FP_VAL_NPY={own_val} is not a file in the container.", 2)
        fp_val = own_val
        log(f"false-wake validation features: {own_val} (instead of the dataset's)")
    # RIR + background point at the REAL-WAV dirs we downloaded (NOT FEATURES_DIR),
    # plus any extra mounts.
    rirs, backgrounds = augmentation_dirs()

    text = TEMPLATE.read_text(encoding="utf-8")
    repl = {
        "__PHRASE__": phrase,
        "__SLUG__": slug,
        "__N_SAMPLES__": n_samples,
        "__N_SAMPLES_VAL__": n_samples_val,
        "__TTS_BATCH__": tts_batch,
        "__STEPS__": steps,
        "__OUTPUT_DIR__": str(work),
        "__FP_VAL_NPY__": fp_val,
        "__NEG_FEATURES_NPY__": neg_feat,
        "__BACKGROUND_PATHS__": json.dumps(backgrounds),
        "__BACKGROUND_DUP__": json.dumps([1] * len(backgrounds)),
        "__RIR_PATHS__": json.dumps(rirs),
        "__CUSTOM_NEGATIVES__": json.dumps(custom_negatives(phrase), ensure_ascii=False),
    }
    for k, v in repl.items():
        text = text.replace(k, v)
    cfg = work / "train_config.yaml"
    cfg.write_text(text, encoding="utf-8")
    log(f"rendered training config -> {cfg}")
    return cfg


# train.py's --augment_clips does nothing when positive_features_train.npy
# already exists (it never sees --overwrite), and the run dir under the cache
# volume is kept per slug. So a retrain after recording more (or different)
# clips reused the first run's features: the new clips never reached the
# model. These four are written together by that stage.
FEATURE_FILES = (
    "positive_features_train.npy", "negative_features_train.npy",
    "positive_features_test.npy", "negative_features_test.npy",
)
REAL_FINGERPRINT = ".real_clips.sha256"


def real_clip_fingerprint(wavs: list[Path]) -> str:
    """A digest of the real clips' names and contents (order-independent)."""
    import hashlib

    h = hashlib.sha256()
    for w in sorted(wavs, key=lambda p: p.name):
        h.update(w.name.encode("utf-8") + b"\0")
        h.update(hashlib.sha256(w.read_bytes()).digest())
    return h.hexdigest()


def synthetic_only() -> bool:
    """WAKE_SYNTHETIC_ONLY=1: a synthetic-voices-only word. No recorded clip
    is used, even if a clips folder was mounted anyway (the host wrapper
    mounts none for such a word)."""
    return os.environ.get("WAKE_SYNTHETIC_ONLY", "") == "1"


def real_wavs() -> list[Path]:
    if synthetic_only():
        return []
    return sorted(CLIPS_IN.glob("*.wav")) if CLIPS_IN.is_dir() else []


# The run dir under the cache volume is kept per slug, and train.py's
# --generate_clips skips a stage whose folder already holds ~n clips. So a
# word whose phrase was respelled ("alex sander" for "alexander") trained
# on the OLD spelling's synthetic clips and near misses. This records what
# the synthetic clips were spoken from (the phrase and the household's
# pronunciations, WAKE_SYNTH_IPA) and drops them when that changes.
SPOKEN_FINGERPRINT = ".spoken_as.sha256"
SYNTH_DIRS = ("positive_train", "positive_test", "negative_train", "negative_test")


def spoken_fingerprint(phrase: str, synth_ipa: str, pronunciations: str = "",
                       test_split: str = "") -> str:
    """``test_split`` names what was held back (:func:`split_tag`), so clips
    cached from another split are spoken again; "" keeps the old digest."""
    import hashlib

    parts = [phrase.strip().lower(), synth_ipa.strip(), pronunciations.strip()]
    if test_split:
        parts.append(test_split)
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()


def reset_for_spoken_phrase(model_dir: Path, fingerprint: str) -> bool:
    """Before generating: when the run dir's synthetic clips were spoken
    from another phrase or pronunciation (or it predates this record and
    holds clips), drop them and every feature computed from them, so this
    run speaks the phrase as it is now. Writes the new fingerprint. Returns
    True when anything was dropped."""
    stamp = model_dir / SPOKEN_FINGERPRINT
    before = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else None
    dropped = False
    if before != fingerprint:
        for name in SYNTH_DIRS:
            d = model_dir / name
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
                dropped = True
        for name in FEATURE_FILES:
            f = model_dir / name
            if f.is_file():
                f.unlink()
                dropped = True
        real = model_dir / REAL_FINGERPRINT
        if real.is_file():
            real.unlink()
    model_dir.mkdir(parents=True, exist_ok=True)
    stamp.write_text(fingerprint + "\n", encoding="utf-8")
    return dropped


def reset_for_real_clips(model_dir: Path, wavs: list[Path]) -> bool:
    """Before injecting this run's real clips into <model_dir>/positive_train:
    always drop the previous run's injected copies (real_*.wav), and unless
    the stored features are recorded as computed from exactly this real clip
    set (mark_features_current, after a successful --augment_clips), delete
    them so --augment_clips computes them again. Synthetic clips are kept
    either way. Returns True when features were dropped."""
    pos_dir = model_dir / "positive_train"
    if pos_dir.is_dir():
        for old in pos_dir.glob("real_*.wav"):
            old.unlink()
    stamp = model_dir / REAL_FINGERPRINT
    before = stamp.read_text(encoding="utf-8").strip() if stamp.is_file() else None
    if before == real_clip_fingerprint(wavs):
        return False
    dropped = False
    for name in FEATURE_FILES:
        f = model_dir / name
        if f.is_file():
            f.unlink()
            dropped = True
    if stamp.is_file():
        stamp.unlink()
    return dropped


# ── what the wake-word test holds back (wake_holdout.py) ─────────────────
#
# Every step here may fail without failing the training: what can't be held
# back is trained on as before, and the test then says so.

PSG_DIR = Path("/opt/piper-sample-generator")
SPLIT_DIR = CACHE / "split1"
#: Beside <slug>.onnx: what its training held back (read by the test run and
#: by the core). Not .json: rooms download wake_models' .onnx and .json.
SPLIT_SUFFIX = ".split"


def _sibling(name: str, *, or_in: Path | None = None) -> Path:
    here = Path(__file__).with_name(name)
    return here if here.is_file() or or_in is None else or_in / name


def holdout_module():
    return _load_module("_wake_holdout", _sibling("wake_holdout.py", or_in=PSG_DIR))


def voices_can_be_held_out() -> bool:
    """The generator was patched to ask which voices it may use (the image
    build checks that), the table matches its voices, and no other
    synthetic positives are mounted (whose voices nobody knows)."""
    try:
        patched = "_wake_allowed(" in (PSG_DIR / "generate_samples.py").read_text(
            encoding="utf-8")
        config = json.loads((PSG_DIR / "models" / "en-us-libritts-high.pt.json").read_text(
            encoding="utf-8"))
        table = holdout_module().load_voices()
        return bool(patched and table and table["num_speakers"] == config["num_speakers"]
                    and not extra_clips()[0])
    except Exception as e:  # noqa: BLE001 - never stops a training
        log(f"no voices can be held out for the test: {e}")
        return False


def held_back_dirs(src: Path, name: str) -> tuple[Path, Path] | None:
    """(train, heldout) hard-linked folders of ``src``, or None."""
    try:
        return holdout_module().split_folder(src, SPLIT_DIR / name)
    except Exception as e:  # noqa: BLE001 - never stops a training
        log(f"no {name} files can be held out for the test: {e}")
        return None


def prepare_split() -> dict:
    """What this training holds back. Sets WAKE_HOLDOUT for the generator
    (run by train.py in a child process) and TRAIN_DIRS for augmentation."""
    voices = voices_can_be_held_out()
    if voices:
        os.environ["WAKE_HOLDOUT"] = "1"
    else:
        os.environ.pop("WAKE_HOLDOUT", None)
    background = held_back_dirs(BACKGROUND_DIR, "background")
    skipped = skip_mit_rirs()
    rirs = None if skipped else held_back_dirs(RIR_DIR, "rirs")
    TRAIN_DIRS.clear()
    if background:
        TRAIN_DIRS["background"] = background[0]
    if rirs:
        TRAIN_DIRS["rirs"] = rirs[0]
    return {"voices": voices, "noise": background is not None,
            "rooms": skipped or rirs is not None}


def split_tag(split: dict) -> str:
    if not (split["voices"] or split["noise"] or split["rooms"]):
        return ""
    return "split1:" + "".join(str(int(split[k])) for k in ("voices", "noise", "rooms"))


def write_split(slug: str, split: dict) -> None:
    """Record what the exported model never heard, tied to its SHA-256, so
    an older or replaced model never claims it. Best effort."""
    try:
        record = {
            "schema": 1,
            "test_split": 1,
            "model_sha256": sha256_file(MODELS_OUT / f"{slug}.onnx"),
            **{k: bool(split[k]) for k in ("voices", "noise", "rooms")},
        }
        tmp = MODELS_OUT / f"{slug}{SPLIT_SUFFIX}.tmp"
        tmp.write_text(json.dumps(record), encoding="utf-8")
        tmp.replace(MODELS_OUT / f"{slug}{SPLIT_SUFFIX}")
    except Exception as e:  # noqa: BLE001 - the model is trained either way
        log(f"could not record what was held out for the test: {e}")


def read_split(slug: str, model_sha256: str) -> dict:
    """What the training of exactly this model held back ({} if unknown)."""
    try:
        data = json.loads((MODELS_OUT / f"{slug}{SPLIT_SUFFIX}").read_text(encoding="utf-8"))
        if data["test_split"] != 1 or data["model_sha256"] != model_sha256:
            return {}
        return {k: data[k] is True for k in ("voices", "noise", "rooms")}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


IN_USE = ".in-use"


def live_runs() -> list[str]:
    """The training containers running when this one started (any house's
    on this Docker: the cache volume is shared), from the wrapper."""
    return [i for i in os.environ.get("WAKE_LIVE_RUNS", "").split(",") if re.fullmatch(r"[0-9a-f]{12,64}", i)]


def in_use(folder: Path, live: list[str]) -> bool:
    """``folder``'s mark names a container in ``live``."""
    try:
        mark = (folder / IN_USE).read_text(encoding="utf-8")[:64]
    except OSError:
        return False
    mark = re.sub(r"[^0-9a-f]", "", mark)
    return bool(mark) and any(i.startswith(mark) for i in live)


def mark_in_use(folder: Path) -> None:
    """This run uses ``folder`` (its container's id: the hostname)."""
    import socket

    folder.mkdir(parents=True, exist_ok=True)
    (folder / IN_USE).write_text(socket.gethostname()[:64], encoding="utf-8")


def unmark_in_use(folder: Path) -> None:
    try:
        (folder / IN_USE).unlink()
    except OSError:
        pass


def scrub_real_copies(runs: Path, live: list[str] | None = None) -> int:
    """Remove every run's copies of recorded clips (``real_*.wav``) under
    ``runs``: what a stopped or killed run left. The next run of a word
    copies its originals again. A folder another run (any house's) is using
    is left alone."""
    n = 0
    live = live_runs() if live is None else live
    if runs.is_dir():
        for f in runs.glob("*/*/positive_train/real_*.wav"):
            if in_use(f.parents[2], live):
                continue
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    if n:
        log(f"removed {n} copies of recorded clips an earlier run left in the cache volume")
    return n


class Stopped(SystemExit):
    """SIGTERM/SIGINT/SIGHUP: unwind, so the ``finally`` that removes the
    run's copies of the recorded clips runs (docker stop, or the docker
    client's signal proxy; the container runs under --init so the signal
    reaches this process)."""


def _on_stop_signal(signum, _frame) -> None:
    raise Stopped(128 + signum)


def install_stop_handlers() -> None:
    import signal

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_stop_signal)
            except (OSError, ValueError):
                pass


def drop_real_copies(model_dir: Path) -> int:
    """Remove this run's copies of the household's recorded clips from the
    cache volume (they are recordings of somebody's voice; the server keeps
    the originals under ~/.domovoi/wake_clips and the next run copies them
    again). The features computed from them stay, which is what a retrain
    with the same clips reuses. Runs at the end of every run, failed or not."""
    pos_dir = model_dir / "positive_train"
    n = 0
    if pos_dir.is_dir():
        for f in pos_dir.glob("real_*.wav"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
    if n:
        log(f"removed {n} copies of the recorded clips from the cache volume")
    return n


def mark_features_current(model_dir: Path, wavs: list[Path]) -> None:
    """Record which real clip set the features on disk were computed from."""
    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / REAL_FINGERPRINT).write_text(
        real_clip_fingerprint(wavs) + "\n", encoding="utf-8")


def inject_real_clips(work: Path, slug: str) -> int:
    """Copy real positive WAVs from /data/clips into the generated-positives dir,
    resampled to 16 kHz mono, OVERSAMPLING each so the real clips reach a target
    fraction of the synthetic positive set. Real clips are NOT a config key — they
    must be dropped into positive_train before augment_clips. Returns WAVs written.

    Why oversample: openWakeWord otherwise swamps a handful of real clips among
    tens of thousands of synthetic ones (e.g. 30/20030 = 0.15% → statistically
    invisible), so the model never learns the deployment mic's signature — which
    is fatal for the XVF3800's heavy on-chip DSP. We duplicate each unique real
    clip N times so they make up ~WAKE_REAL_TARGET_FRACTION of the positives, and
    --augment_clips then mixes DIFFERENT background/RIR into every copy, so it's
    added variety rather than identical dupes. Caveat: with very few UNIQUE real
    clips this can overfit those exact recordings — more unique clips beat a bigger
    oversample factor. train.py nests dirs as output_dir/<model_name>/positive_train,
    so we write into work/<slug>/positive_train."""
    pos_dir = work / slug / "positive_train"
    pos_dir.mkdir(parents=True, exist_ok=True)
    wavs = real_wavs()
    if reset_for_real_clips(work / slug, wavs):
        log("real clip set changed since the last run; dropped the old copies "
            "and computed features so augmentation runs again.")
    if synthetic_only():
        log("synthetic voices only (WAKE_SYNTHETIC_ONLY=1): no recorded clips are used.")
        return 0
    if not CLIPS_IN.is_dir():
        log("no /data/clips mount; training on synthetic positives only.")
        return 0
    if not wavs:
        log("clips dir present but empty; synthetic positives only.")
        return 0
    try:
        import soundfile as sf
        from scipy.signal import resample_poly
    except Exception as e:
        die(f"audio libs missing for clip injection: {e}", 1)

    # Oversample factor to hit the target real fraction of the positive set.
    try:
        frac = float(os.environ.get("WAKE_REAL_TARGET_FRACTION", "0.2"))
    except ValueError:
        frac = 0.2
    frac = min(max(frac, 0.0), 0.9)
    n_synth = int(os.environ.get("WAKE_N_SAMPLES", "5000") or "5000")
    n_real = len(wavs)
    if frac > 0.0 and n_real > 0:
        # real*k / (real*k + synth) ≈ frac  ->  k ≈ frac/(1-frac) * synth/real
        oversample = max(1, round((frac / (1.0 - frac)) * n_synth / n_real))
    else:
        oversample = 1

    written = 0
    for i, w in enumerate(wavs):
        try:
            data, sr = sf.read(str(w))
            if getattr(data, "ndim", 1) > 1:  # downmix to mono
                data = data.mean(axis=1)
            if sr != 16000:
                from math import gcd
                g = gcd(int(sr), 16000)
                data = resample_poly(data, 16000 // g, int(sr) // g)
            for k in range(oversample):
                out = pos_dir / f"real_{i:04d}_{k:03d}.wav"
                sf.write(str(out), data, 16000, subtype="PCM_16")
                written += 1
        except Exception as e:
            log(f"  skip {w.name}: {e}")
    got = written / (written + n_synth) if (written + n_synth) else 0.0
    log(f"injected {n_real} unique real clip(s) ×{oversample} = {written} WAVs "
        f"(~{got:.0%} of positives; target {frac:.0%}) -> {pos_dir}")
    return written


def run_stage(cfg: Path, flag: str, device: str) -> None:
    env = dict(os.environ)
    # Belt-and-suspenders: force CPU visibility off if device==cpu so a stray
    # CUDA context isn't created.
    if device == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = "-1"
    # Through train_runner.py: phrase words the CMU dictionary lacks get an
    # espeak-ng pronunciation first (train.py's own fallback downloads a
    # DeepPhonemizer model that is no longer served).
    argv = [sys.executable, str(TRAIN_RUNNER), str(TRAIN_PY),
            "--training_config", str(cfg), flag]
    log(f"$ {' '.join(argv)}")
    r = subprocess.run(argv, cwd=str(OWW_REPO), env=env)
    if r.returncode != 0:
        die(f"stage {flag} exited {r.returncode}", r.returncode or 1)


def export_model(work: Path, slug: str) -> None:
    """Locate the produced <slug>.onnx and copy it to /data/models/<slug>.onnx.
    train.py writes the onnx somewhere under its output/model dir; find it."""
    MODELS_OUT.mkdir(parents=True, exist_ok=True)
    # Search common locations: cwd, work dir, oww 'models' dir.
    candidates: list[Path] = []
    for root in (work, OWW_REPO, Path.cwd()):
        candidates += list(root.rglob(f"{slug}.onnx"))
    candidates = [c for c in candidates if c.is_file()]
    if not candidates:
        die(f"training finished but no {slug}.onnx was produced anywhere under "
            f"{work} / {OWW_REPO}. The host worker requires <slug>.onnx at "
            f"{{out}} — failing.", 5)
    # Prefer the most recently modified.
    src = max(candidates, key=lambda p: p.stat().st_mtime)
    dst = MODELS_OUT / f"{slug}.onnx"
    shutil.copy2(src, dst)
    # Copy the companion .json metadata if present (some Pi loaders want it).
    js = src.with_suffix(".onnx.json")
    if js.is_file():
        shutil.copy2(js, dst.with_suffix(".onnx.json"))
    log(f"exported model: {src} -> {dst}")


def lower_priority() -> None:
    """Run (and let every stage this starts run) at a low CPU and disk
    priority inside the container: nice 10, and the idle I/O class where
    the kernel's scheduler honours one. The host wrapper's cgroup limits
    (--cpus, --cpu-shares, --memory) are what keep live voice responsive
    against this container; this only orders the work inside it. Best
    effort: WAKE_NICE=0 turns it off."""
    try:
        n = int(os.environ.get("WAKE_NICE", "10") or "0")
    except ValueError:
        n = 10
    if n <= 0 or not hasattr(os, "nice"):
        return
    try:
        os.nice(n)
    except OSError as e:
        log(f"could not lower the CPU priority: {e}")
    if shutil.which("ionice"):
        subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())],
                       capture_output=True, check=False)


def cache_bytes() -> int:
    total = 0
    for root, dirs, files in os.walk(CACHE):
        if Path(root) == CACHE and SPLIT_DIR.name in dirs:
            dirs.remove(SPLIT_DIR.name)    # hard links: no extra space
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def warm() -> int:
    """``--warm``: download the datasets into the cache volume and stop
    (the dashboard's "Turn on wake-word training" runs this once, so the
    first Train doesn't wait on ~18 GB). Prints a progress line with the
    cache's size every 15 s while it works, and nothing is trained."""
    import threading

    log(f"warming the training data cache at {CACHE}")
    stop = threading.Event()

    def report() -> None:
        while not stop.wait(15):
            print(f"[entrypoint] warm: {cache_bytes()} bytes in the cache", flush=True)

    t = threading.Thread(target=report, daemon=True)
    t.start()
    try:
        ensure_dataset()
        ensure_rirs()
        ensure_background()
        ensure_speech()
    finally:
        stop.set()
    print(f"[entrypoint] warm: {cache_bytes()} bytes in the cache", flush=True)
    log("DONE: the training data cache is ready.")
    return 0


# ── --preview: hear the training voices ─────────────────────────────────
#
# A few clips of the phrase spoken exactly the way --generate_clips speaks
# the synthetic positives: piper-sample-generator's own model, phonemizer
# (espeak-ng, with the household's pronunciations from WAKE_SYNTH_IPA put
# in by train_runner, as in training) and generate_audio, at the settings
# train.py passes for the positives (slerp 0.5, noise 0.98/0.98, length
# 0.75/1.0/1.25). Only the speaker pairs differ: training walks them in
# order, the preview picks a few of the same pairs at random so each clip
# is another voice. Nothing else speaks here: no Domovoi voice, ever.

PREVIEW_OUT = Path("/data/preview")
# What train.py passes generate_samples for the training positives.
POSITIVE_SLERP = 0.5
POSITIVE_NOISE = 0.98
POSITIVE_NOISE_W = 0.98
POSITIVE_LENGTHS = (0.75, 1.0, 1.25)
PREVIEW_MAX = 8


def preview_count(raw: str | None) -> int:
    """WAKE_PREVIEW_COUNT, 1..PREVIEW_MAX (default 4)."""
    try:
        n = int(raw or "4")
    except ValueError:
        n = 4
    return max(1, min(PREVIEW_MAX, n))


def preview_voices(num_speakers: int, n_samples: int, batch: int, count: int,
                   rng, allowed: list[int] | None = None) -> list[tuple[int, int, float]]:
    """``count`` (speaker_1, speaker_2, length_scale) the training's
    positives use: generate_samples walks product(range(S), range(S)) in
    order for the first ``n_samples`` clips, in batches of ``batch``, each
    batch at the next length scale. Picks clips with different first
    speakers where it can, so each sounds like another voice. ``allowed``:
    the voices the walk uses (the test's held-back ones are left out)."""
    ids = allowed or list(range(max(1, int(num_speakers))))
    num_speakers = len(ids)
    n_samples = max(1, int(n_samples))
    batch = max(1, int(batch))
    picks: list[int] = []
    seen_first: set[int] = set()
    pool = list(range(n_samples))
    rng.shuffle(pool)
    for k in pool:                      # a new first speaker each time
        if len(picks) >= count:
            break
        if k // num_speakers not in seen_first:
            seen_first.add(k // num_speakers)
            picks.append(k)
    for k in pool:                      # then any other clip
        if len(picks) >= count:
            break
        if k not in picks:
            picks.append(k)
    return [(ids[k // num_speakers % num_speakers], ids[k % num_speakers],
             POSITIVE_LENGTHS[(k // batch) % len(POSITIVE_LENGTHS)]) for k in picks]


def _load_module(name: str, path: Path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_generator(device: str):
    """(module, model, config, phonemizer, resampler) of the training's
    voice generator, for speaking outside train.py. Call after installing
    the household's pronunciations."""
    sys.path.insert(0, str(PSG_DIR))
    import generate_samples as gs  # noqa: E402 - the trainer's own generator
    import torch
    import torchaudio

    model_path = PSG_DIR / "models" / "en-us-libritts-high.pt"
    config = json.loads(Path(f"{model_path}.json").read_text(encoding="utf-8"))
    # A whole pickled model, its SHA-256 checked when the image was built.
    model = torch.load(model_path, weights_only=False)
    model.eval()
    if device == "cuda":
        model.cuda()
    phonemizer = gs.Phonemizer(config["espeak"]["voice"])
    # The resampler generate_samples builds (22.05 kHz -> 16 kHz, kaiser).
    resampler = torchaudio.transforms.Resample(
        22050, 16000, lowpass_filter_width=64, rolloff=0.9475937167399596,
        resampling_method="kaiser_window", beta=14.769656459379492)
    return gs, model, config, phonemizer, resampler


def install_pronunciations() -> None:
    """The household's pronunciations, exactly as the training applies them."""
    runner = _load_module("_train_runner", TRAIN_RUNNER)
    synth, dropped = runner.usable_overrides(
        runner.parse_synth_ipa(os.environ.get("WAKE_SYNTH_IPA", "")), runner.voice_symbols())
    for word, missing in dropped.items():
        log(f"{word!r} left to espeak-ng: the voice has no symbol {missing!r}")
    runner.install_synthesis_overrides(synth, say=lambda s: print(s, flush=True))


def preview() -> int:
    """``--preview``: write WAKE_PREVIEW_COUNT clips of WAKE_PHRASE to
    /data/preview (preview_1.wav ...) and preview.json, then exit. Needs no
    cache volume and no network: the generator and its model are in the
    image."""
    import random
    import wave

    phrase = os.environ.get("WAKE_PHRASE", "").strip()
    if not phrase:
        die("WAKE_PHRASE not set (host wrapper passes -e WAKE_PHRASE).", 2)
    count = preview_count(os.environ.get("WAKE_PREVIEW_COUNT"))
    out = Path(os.environ.get("WAKE_PREVIEW_OUT", str(PREVIEW_OUT)))
    out.mkdir(parents=True, exist_ok=True)
    device = detect_device()
    log(f"preview: {count} clip(s) of {phrase!r} from the training voices")

    install_pronunciations()
    gs, model, config, phonemizer, resampler = load_generator(device)
    import torch
    n_samples = int(os.environ.get("WAKE_N_SAMPLES", "5000") or "5000")
    batch = int(os.environ.get("WAKE_TTS_BATCH", "50" if device == "cuda" else "16"))
    # The voices a training uses now: not the ones held back for its test.
    env = {"WAKE_HOLDOUT": "1"} if voices_can_be_held_out() else {}
    try:
        allowed = holdout_module().allowed_ids(config["num_speakers"], env)
    except Exception:  # noqa: BLE001 - any voice will do for a preview
        allowed = None
    voices = preview_voices(config["num_speakers"], n_samples, batch, count,
                            random.Random(), allowed)
    phoneme_ids = gs.get_phonemes(phonemizer, config, phrase, False)
    spoken = phonemizer.phonemize(phrase)
    log(f"preview: spoken as {spoken}")
    clips = []
    for i, (s1, s2, length) in enumerate(voices, 1):
        with torch.no_grad():
            audio = gs.generate_audio(
                model, torch.LongTensor([s1]), torch.LongTensor([s2]), [phoneme_ids],
                POSITIVE_SLERP, POSITIVE_NOISE, POSITIVE_NOISE_W, length, None)
            audio = resampler(audio.cpu()).numpy()
        pcm = gs.remove_silence(gs.audio_float_to_int16(audio)[0].flatten())
        name = f"preview_{i}.wav"
        with wave.open(str(out / name), "wb") as w:
            w.setframerate(16000)
            w.setsampwidth(2)
            w.setnchannels(1)
            w.writeframes(pcm.tobytes())
        clips.append({"file": name, "speakers": [s1, s2], "length_scale": length})
        log(f"preview: wrote {name} (speakers {s1}+{s2}, length {length})")
    (out / "preview.json").write_text(json.dumps(
        {"phrase": phrase, "spoken_as": spoken, "clips": clips}, ensure_ascii=False),
        encoding="utf-8")
    log(f"DONE: {len(clips)} preview clip(s) in {out}")
    return 0


# ── --test: the wake-word test (wake_testset.py) ──────────────────────────

TEST_OUT = Path("/data/test")
TRACE_NAME = "trace.json"
EXIT_NO_TEST_DATA = 4


def read_16k(path: Path):
    """A WAV as mono 16 kHz floats in -1..1."""
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(path), dtype="float64")
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != 16000:
        from math import gcd

        from scipy.signal import resample_poly
        g = gcd(int(sr), 16000)
        data = resample_poly(data, 16000 // g, int(sr) // g)
    return np.asarray(data, dtype="float64")


def test_material(testset) -> tuple[list, list, list, dict]:
    """(noise, music, room) loaders for the test, and which of them are
    files training never used. The held-back tenth where it can be made,
    else the whole folder."""
    found = {}
    for name, src in (("background", BACKGROUND_DIR), ("rirs", RIR_DIR)):
        dirs = held_back_dirs(src, name)
        folder = dirs[1] if dirs else src
        found[name] = (sorted(folder.glob("*.wav")) if folder.is_dir() else [], dirs is not None)
    background, split_noise = found["background"]
    rirs, split_rooms = found["rirs"]

    def loaders(files):
        return [lambda f=f: read_16k(f) for f in files]

    return (loaders([f for f in background if not testset.is_music(f.name)]),
            loaders([f for f in background if testset.is_music(f.name)]),
            loaders(rirs), {"noise": split_noise, "rooms": split_rooms})


#: A clip the core may keep to play: c<voice>_<condition>.wav.
CANDIDATE_GLOB = "c*_*.wav"


def save_candidate(voice: int, condition: int, pcm) -> None:
    """One synthetic test clip beside the trace. Never fails the test."""
    import wave

    try:
        with wave.open(str(TEST_OUT / f"c{int(voice)}_{int(condition)}.wav"), "wb") as w:
            w.setframerate(16000)
            w.setsampwidth(2)
            w.setnchannels(1)
            w.writeframes(pcm.tobytes())
    except OSError as e:
        log(f"could not keep a test clip to listen to: {e}")


# ── false wakes: hours of speech no word was trained on (wake_speech.py) ──

def speech_module():
    return _load_module("_wake_speech", _sibling("wake_speech.py"))


def ensure_speech() -> None:
    """Fetch the speech the false-wake test listens to, where there is a
    network. Never fails a setup or a training; a test without it says
    false wakes weren't tested."""
    if not BACKGROUND_SENTINEL.is_file():
        return                          # only beside the training data
    try:
        import fcntl

        speech = speech_module()
        if speech.downloaded(CACHE):
            return
        speech.folder(CACHE).mkdir(parents=True, exist_ok=True)
        # The cache volume is shared between houses: one downloads at a time.
        with open(speech.folder(CACHE) / ".download-lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            speech.download(CACHE, say=log)
    except Exception as e:  # noqa: BLE001
        log(f"speech for the false-wake test not fetched: {e}")


def _read_flac(data: bytes):
    import io

    import numpy as np
    import soundfile as sf

    audio, rate = sf.read(io.BytesIO(data), dtype="int16")
    if rate != 16000 or audio.ndim != 1:
        raise ValueError("speech that is not mono 16 kHz")
    return np.asarray(audio, dtype=np.int16)


def false_wake_runs(model_path: Path, deadline: float) -> tuple[dict | None, str]:
    """(what the model scored over the speech, "done"), else (None,
    "no_data": it isn't here; "partial"; "failed"). Never fails the test."""
    try:
        import fcntl

        import numpy as np
        import onnxruntime as ort
        from openwakeword.utils import AudioFeatures

        speech = speech_module()
        if not (speech.ready(CACHE) or speech.downloaded(CACHE)):
            log("speech: not downloaded; false wakes are not tested")
            return None, "no_data"
        speech.folder(CACHE).mkdir(parents=True, exist_ok=True)
        # The cache volume is shared between houses: one builds at a time.
        with open(speech.folder(CACHE) / ".lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                log("speech: another test is preparing it")
                return None, "partial"
            if not speech.ready(CACHE):
                features = AudioFeatures(inference_framework="onnx")

                def embed(chunk):
                    features(chunk)
                    return np.array(features.feature_buffer[-1], dtype=np.float32)

                if not speech.build_features(CACHE, embed=embed, decode=_read_flac,
                                             deadline=deadline, say=log):
                    return None, "partial"
        session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        name = session.get_inputs()[0].name

        def head(window):
            return session.run(None, {name: window[None]})[0].ravel()[0]

        got = speech.score(CACHE, head=head, frames=session.get_inputs()[0].shape[1],
                           deadline=max(deadline, time.monotonic() + speech.SCORE_GRACE_SEC))
        return (got, "done") if got is not None else (None, "partial")
    except Exception as e:  # noqa: BLE001 - recognition is measured either way
        log(f"speech: false wakes not tested: {e}")
        return None, "failed"


def _test_budget() -> float:
    """Seconds the false-wake part may use, from the wrapper (what is left
    of the run's time limit)."""
    try:
        return max(0.0, float(os.environ.get("WAKE_TEST_BUDGET_SEC", "") or 1500))
    except ValueError:
        return 1500.0


def run_test() -> int:
    """``--test``: speak WAKE_TEST_PHRASE in the 100 test voices, mix each
    with noise, music, talk and room echo, and write what the model in
    /data/models scored on every chunk to /data/test/trace.json. Writes
    nothing into the models folder; needs no network."""
    import numpy as np

    deadline = time.monotonic() + _test_budget()
    slug = os.environ.get("WAKE_TEST_SLUG", "").strip()
    phrase = os.environ.get("WAKE_TEST_PHRASE", "").strip()
    if not re.fullmatch(r"[a-z0-9_]{1,80}", slug) or not phrase:
        die("WAKE_TEST_SLUG and WAKE_TEST_PHRASE are needed (host wrapper passes them).", 2)
    model_path = MODELS_OUT / f"{slug}.onnx"
    if not model_path.is_file():
        die(f"no trained model {slug}.onnx to test.", 2)
    out = TEST_OUT / TRACE_NAME
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    for old in TEST_OUT.glob(CANDIDATE_GLOB):
        old.unlink(missing_ok=True)

    testset = _load_module("_wake_testset", _sibling("wake_testset.py"))
    holdout = holdout_module()
    table = holdout.load_voices()
    if table is None:
        die("the table of test voices can't be read.", EXIT_NO_TEST_DATA)
    noises, music, rirs, fresh = test_material(testset)
    if not noises or not music:
        die("the training data has no background noise or music to test with.",
            EXIT_NO_TEST_DATA)
    digest = sha256_file(model_path)
    trained = read_split(slug, digest)
    held_out = {
        "voices": trained.get("voices", False),
        "noise": trained.get("noise", False) and fresh["noise"],
        "rooms": trained.get("rooms", False) and fresh["rooms"],
    }

    device = detect_device()
    install_pronunciations()
    gs, generator, config, phonemizer, resampler = load_generator(device)
    import torch

    # The same model gives the same figures again (the voice generator and
    # openWakeWord's reset both draw random numbers).
    torch.manual_seed(1)
    np.random.seed(1)

    def speak(voice: int, text: str, speed: float):
        ids = gs.get_phonemes(phonemizer, config, text, False)
        with torch.no_grad():
            audio = gs.generate_audio(
                generator, torch.LongTensor([voice]), torch.LongTensor([voice]), [ids],
                POSITIVE_SLERP, POSITIVE_NOISE, POSITIVE_NOISE_W, speed, None)
            audio = resampler(audio.cpu()).numpy()
        pcm = gs.remove_silence(gs.audio_float_to_int16(audio)[0].flatten())
        return np.asarray(pcm, dtype="float64") / 32768.0

    from openwakeword.model import Model

    wake = Model(wakeword_models=[str(model_path)], inference_framework="onnx")

    def predict(chunk):
        return wake.predict(chunk)[slug]

    test_voices = holdout.test_voices(table)
    testing = {v for v, _ in test_voices}
    log(f"test: {len(test_voices)} voices saying {phrase!r}")
    result = testset.build_trace(
        phrase=phrase, voices=test_voices, near_misses=custom_negatives(phrase),
        speak=speak, talk_voices=[v for v in range(0, 200, 25) if v not in testing],
        noises=noises, music=music, rirs=rirs, predict=predict, reset=wake.reset,
        model_sha256=digest, held_out=held_out, say=log, save=save_candidate)
    result["speech"], result["speech_state"] = false_wake_runs(model_path, deadline)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, separators=(",", ":")), encoding="utf-8")
    tmp.replace(out)
    log("DONE: the test clips are scored.")
    return 0


def main() -> int:
    install_stop_handlers()
    lower_priority()
    if "--warm" in sys.argv[1:]:
        return warm()
    if "--preview" in sys.argv[1:]:
        return preview()
    if "--test" in sys.argv[1:]:
        return run_test()
    slug = os.environ.get("WAKE_SLUG", "").strip()
    phrase = os.environ.get("WAKE_PHRASE", "").strip()
    if not slug:
        die("WAKE_SLUG not set (host wrapper passes -e WAKE_SLUG).", 2)
    if not phrase:
        die("WAKE_PHRASE not set (host wrapper passes -e WAKE_PHRASE).", 2)

    log(f"training wake word: slug={slug!r} phrase={phrase!r}")
    device = detect_device()
    ensure_dataset()       # ~17.5 GB precomputed feature .npy's (negatives + FP val)
    if skip_mit_rirs():
        log("MIT impulse responses left out (WAKE_SKIP_MIT_RIRS=1, /data/rirs given).")
    else:
        ensure_rirs()      # MIT impulse-response WAVs for augmentation
    ensure_background()    # background-noise WAVs for augmentation
    ensure_speech()        # for the word's false-wake test; never fails this

    # Copies a stopped or killed earlier run (of any word) left behind.
    scrub_real_copies(CACHE / "runs")
    work = CACHE / "runs" / slug
    work.mkdir(parents=True, exist_ok=True)
    mark_in_use(work)
    split = prepare_split()
    log("held out for the wake-word test: " + ", ".join(
        k for k in ("voices", "noise", "rooms") if split[k]) if split_tag(split)
        else "nothing is held out for the wake-word test")
    if reset_for_spoken_phrase(work / slug, spoken_fingerprint(
            phrase, os.environ.get("WAKE_SYNTH_IPA", ""),
            os.environ.get("WAKE_PRONUNCIATIONS", ""), split_tag(split))):
        log("the phrase, how it is said, or what is held out changed since the last "
            "run; dropped the old synthetic clips so they are spoken again.")

    cfg = render_config(slug, phrase, device, work)

    try:
        # 1) synthetic positives (piper-sample-generator, internal). Resumable.
        run_stage(cfg, "--generate_clips", device)
        # 2) inject real clips into <slug>/positive_train BEFORE augment.
        inject_real_clips(work, slug)
        # 2b) extra synthetic positives / near misses (other voices), if mounted.
        inject_extra_clips(work / slug)
        # 3) augment (varies acoustics, resamples to 16 kHz training set).
        run_stage(cfg, "--augment_clips", device)
        mark_features_current(work / slug, real_wavs())
        mark_extra_current(work / slug)
        # 4) train + ONNX export.
        run_stage(cfg, "--train_model", device)
        # 5) place <slug>.onnx where the host worker will find it.
        export_model(work, slug)
        write_split(slug, split)
    finally:
        drop_real_copies(work / slug)
        drop_extra_copies(work / slug)
        unmark_in_use(work)

    log(f"DONE: /data/models/{slug}.onnx ready.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as e:  # any uncaught error -> non-zero exit
        die(f"unhandled error: {e}", 1)
