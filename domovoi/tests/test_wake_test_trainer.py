"""The trainer's side of the wake-word test (scripts/wake_word/docker):
what training holds back, the clip plan and the mixing, the test run, and
the wrapper's ``--test``. No Docker and no voice generator: fakes stand in
for them, so a real training is still what proves the image itself.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKER_DIR = ROOT / "scripts" / "wake_word" / "docker"
WRAPPER = ROOT / "scripts" / "wake_word" / "train_wake_word.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


hold = _load(DOCKER_DIR / "wake_holdout.py", "_wt_hold")
testset = _load(DOCKER_DIR / "wake_testset.py", "_wt_set")


@pytest.fixture
def ep(monkeypatch):
    monkeypatch.delenv("WAKE_HOLDOUT", raising=False)
    mod = _load(DOCKER_DIR / "entrypoint.py", "_wt_ep")
    yield mod
    os.environ.pop("WAKE_HOLDOUT", None)


# ── the voice table ───────────────────────────────────────────────────────

def test_the_voice_table_is_letters_and_indexes_only():
    raw = json.loads((DOCKER_DIR / "voices.json").read_text(encoding="utf-8"))
    assert set(raw) == {"schema", "num_speakers", "source", "licence", "changes",
                        "types", "test_voices"}
    assert raw["num_speakers"] == len(raw["types"]) == 904
    assert set(raw["types"]) == {"f", "m"}
    assert "CC BY 4.0" in raw["licence"]
    table = hold.load_voices()
    voices = hold.test_voices(table)
    assert len({v for v, _ in voices}) == 100
    assert [t for _, t in voices].count("f") == 50
    assert min(v for v, _ in voices) >= 200
    assert [t for _, t in voices[:4]] == ["f", "m", "f", "m"]


def test_without_the_switch_the_walk_is_upstreams():
    assert hold.allowed_ids(904, {}) == list(range(904))
    assert hold.allowed_ids(904, {"WAKE_HOLDOUT": "0"}) == list(range(904))


def test_with_the_switch_the_test_voices_are_never_walked():
    ids = hold.allowed_ids(904, {"WAKE_HOLDOUT": "1"})
    held = set(hold.load_voices()["test_voices"])
    assert len(ids) == 804 and not held & set(ids)
    pairs = itertools.islice(itertools.product(ids, repeat=2), 6000)
    assert not any(a in held or b in held for a, b in pairs)


def test_a_table_that_does_not_fit_holds_nothing_back(tmp_path):
    env = {"WAKE_HOLDOUT": "1"}
    assert hold.allowed_ids(100, env) == list(range(100))
    bad = tmp_path / "voices.json"
    for text in ("nonsense", "{}", json.dumps({"schema": 1, "num_speakers": 904,
                                               "types": "f", "test_voices": []})):
        bad.write_text(text, encoding="utf-8")
        assert hold.load_voices(bad) is None
        assert hold.allowed_ids(904, env, bad) == list(range(904))
    assert hold.allowed_ids(904, env, tmp_path / "missing.json") == list(range(904))


# ── noise and rooms ───────────────────────────────────────────────────────

def _files(folder: Path, n: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (folder / f"{i:05d}.wav").write_bytes(str(i).encode())
    return folder


def test_a_tenth_is_linked_aside_and_nothing_moves(tmp_path):
    src = _files(tmp_path / "bg", 300)
    train, heldout = hold.split_folder(src, tmp_path / "split")
    names = {p.name for p in src.glob("*.wav")}
    a, b = {p.name for p in train.iterdir()}, {p.name for p in heldout.iterdir()}
    assert len(names) == 300 and a | b == names and not a & b
    assert 10 <= len(b) <= 60
    assert os.path.samefile(src / min(b), heldout / min(b))
    assert hold.split_folder(src, tmp_path / "split") == (train, heldout)   # again


def test_no_links_means_no_split(tmp_path, monkeypatch):
    src = _files(tmp_path / "bg", 100)

    def refuse(*a, **k):
        raise OSError("no hard links here")

    monkeypatch.setattr(hold.os, "link", refuse)
    assert hold.split_folder(src, tmp_path / "split") is None
    assert hold.split_folder(tmp_path / "empty", tmp_path / "split2") is None
    assert len(list(src.glob("*.wav"))) == 100


def test_the_image_patch_applies_and_is_checked(tmp_path):
    """The Dockerfile's sed against the two upstream lines it changes."""
    df = (DOCKER_DIR / "Dockerfile").read_text(encoding="utf-8")
    block = df[df.index("RUN cd /opt/piper-sample-generator && \\\n    sed -i"):]
    block = block[:block.index("\n\n")]
    exprs = re.findall(r"-e '([^']+)'", block)
    assert len(exprs) == 2
    assert block.count("grep -q") == 2                  # a missed patch fails the build
    assert "COPY wake_holdout.py voices.json /opt/piper-sample-generator/" in df
    sed = shutil.which("sed")
    if sed is None or not sys.platform.startswith("linux"):
        pytest.skip("needs GNU sed, as in the image")
    for eol in ("\n", "\r\n"):
        src = tmp_path / "generate_samples.py"
        src.write_bytes(eol.join((
            "import itertools as it",
            "    speakers_iter = it.cycle(it.product(range(num_speakers), range(num_speakers)))",
            "")).encode())
        subprocess.run([sed, "-i", "-e", exprs[0], "-e", exprs[1], str(src)], check=True)
        got = src.read_text(encoding="utf-8")
        assert "from wake_holdout import allowed_ids as _wake_allowed" in got
        assert "it.cycle(it.product(_wake_allowed(num_speakers), repeat=2))" in got


# ── the entrypoint ────────────────────────────────────────────────────────

def _generator(folder: Path, *, patched: bool) -> Path:
    (folder / "models").mkdir(parents=True, exist_ok=True)
    (folder / "generate_samples.py").write_text(
        "x = _wake_allowed(n)\n" if patched else "x = range(n)\n", encoding="utf-8")
    (folder / "models" / "en-us-libritts-high.pt.json").write_text(
        json.dumps({"num_speakers": 904}), encoding="utf-8")
    return folder


def test_a_training_holds_back_what_it_can(ep, monkeypatch, tmp_path):
    monkeypatch.setattr(ep, "PSG_DIR", _generator(tmp_path / "psg", patched=True))
    monkeypatch.setattr(ep, "EXTRA_POS_IN", tmp_path / "none")
    monkeypatch.setattr(ep, "EXTRA_RIRS_IN", tmp_path / "none")
    monkeypatch.setattr(ep, "EXTRA_BACKGROUND_IN", tmp_path / "none")
    monkeypatch.setattr(ep, "BACKGROUND_DIR", _files(tmp_path / "bg", 200))
    monkeypatch.setattr(ep, "RIR_DIR", _files(tmp_path / "rirs", 100))
    monkeypatch.setattr(ep, "SPLIT_DIR", tmp_path / "split")
    split = ep.prepare_split()
    assert split == {"voices": True, "noise": True, "rooms": True}
    assert os.environ["WAKE_HOLDOUT"] == "1"
    rirs, background = ep.augmentation_dirs()
    assert rirs == [str(tmp_path / "split" / "rirs" / "train")]
    assert background == [str(tmp_path / "split" / "background" / "train")]
    assert ep.split_tag(split) == "split1:111"


def test_a_training_goes_on_when_nothing_can_be_held_back(ep, monkeypatch, tmp_path):
    monkeypatch.setattr(ep, "PSG_DIR", _generator(tmp_path / "psg", patched=False))
    monkeypatch.setattr(ep, "BACKGROUND_DIR", tmp_path / "missing-bg")
    monkeypatch.setattr(ep, "RIR_DIR", tmp_path / "missing-rirs")
    monkeypatch.setattr(ep, "SPLIT_DIR", tmp_path / "split")
    monkeypatch.setattr(ep, "EXTRA_RIRS_IN", tmp_path / "none")
    monkeypatch.setattr(ep, "EXTRA_BACKGROUND_IN", tmp_path / "none")
    split = ep.prepare_split()
    assert split == {"voices": False, "noise": False, "rooms": False}
    assert "WAKE_HOLDOUT" not in os.environ
    assert ep.augmentation_dirs() == ([str(ep.RIR_DIR)], [str(ep.BACKGROUND_DIR)])
    assert ep.split_tag(split) == ""
    # ... and the cached clips' fingerprint is the one from before the test.
    assert ep.spoken_fingerprint("hey alex", "", "", "") == ep.spoken_fingerprint("hey alex", "")
    assert ep.spoken_fingerprint("hey alex", "", "", "split1:111") \
        != ep.spoken_fingerprint("hey alex", "")


def test_other_peoples_synthetic_positives_mean_no_held_out_voices(ep, monkeypatch, tmp_path):
    monkeypatch.setattr(ep, "PSG_DIR", _generator(tmp_path / "psg", patched=True))
    monkeypatch.setattr(ep, "EXTRA_POS_IN", _files(tmp_path / "extra", 1))
    assert ep.voices_can_be_held_out() is False


def test_the_split_record_belongs_to_one_model(ep, monkeypatch, tmp_path):
    monkeypatch.setattr(ep, "MODELS_OUT", tmp_path)
    (tmp_path / "hey_alex.onnx").write_bytes(b"model one")
    ep.write_split("hey_alex", {"voices": True, "noise": False, "rooms": True})
    digest = ep.sha256_file(tmp_path / "hey_alex.onnx")
    assert ep.read_split("hey_alex", digest) == {"voices": True, "noise": False, "rooms": True}
    assert ep.read_split("hey_alex", "0" * 64) == {}
    assert ep.read_split("other", digest) == {}
    assert not list(tmp_path.glob("*.json"))             # rooms download .json files
    ep.write_split("no_model", {"voices": True, "noise": True, "rooms": True})   # no raise


def test_test_mode_never_trains(ep, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["entrypoint.py", "--test"])
    monkeypatch.setattr(ep, "lower_priority", lambda: None)
    monkeypatch.setattr(ep, "install_stop_handlers", lambda: None)
    monkeypatch.setenv("WAKE_SLUG", "hey_alex")
    monkeypatch.setenv("WAKE_PHRASE", "hey alex")
    for name in ("WAKE_TEST_SLUG", "WAKE_TEST_PHRASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(ep, "run_stage", lambda *a: pytest.fail("trained"))
    with pytest.raises(SystemExit) as e:
        ep.main()
    assert e.value.code == 2


# ── the clip plan and the mixing ──────────────────────────────────────────

def test_the_conditions():
    c = testset.CONDITIONS
    assert len(c) == 12
    assert [x["noise"] for x in c[:3]] == ["none"] * 3
    assert {x["level"] for x in c[:3]} == {"normal"}
    assert [x["speed"] for x in c[:3]] == [0.75, 1.0, 1.25]
    assert {(x["noise"], x["snr_db"]) for x in c} == {
        ("none", None), ("noise", 10), ("noise", 0), ("music", 10), ("music", 0), ("talk", 5)}
    assert sum(x["echo"] for x in c) == 6


def test_music_is_told_from_other_noise_by_name():
    assert testset.is_music("000020.wav") and testset.is_music("000993.wav")
    for name in ("144231.wav", "94258.wav", "100000.wav", "7.wav", "000020x.wav"):
        assert not testset.is_music(name)


def _tone(seconds: float, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(seconds * testset.RATE)) / testset.RATE
    return amp * np.sin(2 * np.pi * 440 * t)


@pytest.mark.parametrize("snr", [10, 0])
def test_a_clip_is_mixed_at_the_stated_level_and_noise(snr):
    rng = np.random.default_rng(3)
    noise = rng.standard_normal(testset.RATE * 3) * 0.2
    pcm = testset.mix(_tone(1.0), noise, snr, "normal", rng).astype(float) / 32767
    lead = int(testset.LEAD_SEC * testset.RATE)
    assert len(pcm) == lead + testset.RATE + int(testset.TAIL_SEC * testset.RATE)
    bed = testset.rms(pcm[:lead])
    both = testset.rms(pcm[lead:lead + testset.RATE])
    word = np.sqrt(max(0.0, both ** 2 - bed ** 2))
    assert 20 * np.log10(word) == pytest.approx(testset.LEVEL_DBFS["normal"], abs=0.5)
    assert 20 * np.log10(word / bed) == pytest.approx(snr, abs=0.7)


def test_quiet_is_quieter_and_a_quiet_room_is_not_silent():
    rng = np.random.default_rng(3)
    lead = int(testset.LEAD_SEC * testset.RATE)
    loud = testset.mix(_tone(1.0), None, None, "normal", rng)
    soft = testset.mix(_tone(1.0), None, None, "quiet", rng)
    assert np.abs(loud[lead:]).max() > 4 * np.abs(soft[lead:]).max()
    assert 0 < np.abs(soft[:lead]).max() < 100


def test_echo_keeps_the_word_where_it_was():
    speech = np.zeros(1000)
    speech[100] = 1.0
    rir = np.zeros(400)
    rir[50], rir[200] = 0.5, 0.25
    out = testset.add_echo(speech, rir)
    assert int(np.argmax(np.abs(out))) == 100
    assert out[250] == pytest.approx(0.5, abs=1e-6)
    assert testset.add_echo(speech, np.zeros(10)) is speech


def test_a_trace_is_the_score_of_each_chunk_from_a_fresh_start():
    seen = []
    scores = iter([0.0, 0.4567, 1.2, -1.0, float("nan")])
    got = testset.trace(lambda chunk: (seen.append(len(chunk)), next(scores))[1],
                        lambda: seen.append("reset"), np.zeros(testset.FRAME * 5 + 7))
    assert seen == ["reset"] + [testset.FRAME] * 5
    assert got == [0, 457, 1000, 0, 0]


def test_sound_alikes_never_include_the_word_itself():
    got = testset.pick_sound_alikes(["hey alix", "Hey Alex", "hey alex now", "hay alex",
                                     "hey alix"], "hey alex")
    assert got == ["hey alix", "hay alex"]
    assert len(testset.pick_sound_alikes([f"w{i}" for i in range(500)], "hey alex")) == 20


def _trace(**kw):
    said = []

    def speak(voice, text, speed):
        said.append((voice, text, speed))
        return _tone(0.5)

    args = dict(
        phrase="hey alex", voices=hold.test_voices(hold.load_voices()),
        near_misses=["hay alix"], speak=speak, talk_voices=[0, 25],
        noises=[lambda: _tone(2.0, 0.1)], music=[lambda: _tone(2.0, 0.2)],
        rirs=[lambda: np.array([1.0, 0.3])], predict=lambda chunk: 0.5, reset=lambda: None,
        model_sha256="a" * 64, held_out={"voices": True, "noise": True, "rooms": False})
    args.update(kw)
    return testset.build_trace(**args), said


def test_the_whole_test_is_numbers_only():
    got, said = _trace()
    assert len(got["voices"]) == 100 and len(got["conditions"]) == 12
    assert all(len(v["scores"]) == 12 for v in got["voices"])
    assert [v["echo_flip"] for v in got["voices"][:4]] == [False, True, False, True]
    assert len(got["sound_alikes"]) == testset.SOUND_ALIKE_VOICES
    assert got["held_out"] == {"voices": True, "noise": True, "rooms": False}
    text = json.dumps(got)
    assert "alex" not in text and "alix" not in text      # no phrase, no free text
    # Each test voice says the word once per speed, and the sound-alike once.
    words = [s for s in said if s[1] == "hey alex"]
    assert len(words) == 300


def test_a_few_clips_are_offered_to_listen_to():
    kept = []
    got, _ = _trace(save=lambda voice, cond, pcm: kept.append((voice, cond, len(pcm))))
    voices = {v["voice"]: v["type"] for v in got["voices"]}
    per_type = testset.CANDIDATES_WEAK + testset.CANDIDATES_STRONG
    assert len(kept) == 2 * per_type
    assert sum(voices[v] == "f" for v, _, _ in kept) == per_type
    assert all(0 <= c < 12 and n > testset.RATE for _, c, n in kept)


def test_the_weakest_and_strongest_are_the_candidates():
    positives = [{"type": "f", "scores": [[0, i, i]] * 12} for i in range(100)]
    got = testset.sample_candidates(positives)
    assert {i for i, _ in got} == {0, 1, 2, 3, 99}


def test_no_room_files_means_no_echo_rows():
    got, _ = _trace(rirs=[])
    assert not any(c["echo"] for c in got["conditions"])
    assert not any(v["echo_flip"] for v in got["voices"])


def test_no_noise_means_no_result():
    with pytest.raises(ValueError):
        _trace(noises=[])
    with pytest.raises(ValueError):
        _trace(music=[])


# ── the wrapper ───────────────────────────────────────────────────────────

@pytest.fixture
def wrapper():
    return _load(WRAPPER, "_wt_wrapper")


def test_the_test_container_is_isolated(wrapper):
    argv = wrapper.build_test_argv("/home/alex/models", "/home/alex/test", "hey alex",
                                   "hey_alex", ["--gpus", "all"])
    assert argv[-2:] == [wrapper.IMAGE, "--test"]
    assert argv[argv.index("--network") + 1] == "none"
    assert argv[argv.index("--name") + 1] == wrapper.CONTAINER
    assert f"{wrapper.LABEL}=wake-test" in argv
    assert argv[argv.index("--tmpfs") + 1] == "/data/cache/runs"
    assert "/home/alex/models:/data/models:ro" in argv and "/home/alex/test:/data/test" in argv
    assert not any("/data/clips" in a for a in argv)
    assert not any(a.startswith(("WAKE_SLUG=", "WAKE_PHRASE=")) for a in argv)


def _fake_docker(label: str):
    calls = []

    def run(args, timeout):
        calls.append(args)
        return SimpleNamespace(returncode=0, stdout=label if args[0] == "image" else "")

    return run, calls


def test_an_image_that_cannot_test_is_never_run(wrapper, monkeypatch, tmp_path):
    (tmp_path / "hey_alex.onnx").write_bytes(b"m")
    run, _calls = _fake_docker("<no value>")
    monkeypatch.setattr(wrapper, "_docker", run)
    monkeypatch.setattr(wrapper, "docker_available", lambda: True)
    monkeypatch.setattr(wrapper, "run_container", lambda *a, **k: pytest.fail("ran it"))
    got = wrapper.run_test("hey alex", "hey_alex", str(tmp_path), str(tmp_path / "t"), None)
    assert got == wrapper.EXIT_NO_TEST


def test_a_test_runs_without_touching_other_containers(wrapper, monkeypatch, tmp_path):
    (tmp_path / "hey_alex.onnx").write_bytes(b"m")
    run, calls = _fake_docker("1\n")
    ran = []
    monkeypatch.setattr(wrapper, "_docker", run)
    monkeypatch.setattr(wrapper, "docker_available", lambda: True)
    monkeypatch.setattr(wrapper, "choose_gpu", lambda: ([], "", "CPU"))
    monkeypatch.setattr(wrapper, "docker_host_resources", lambda: (8, 32 * 2**30))
    monkeypatch.setattr(wrapper, "remove_training_containers", lambda r: pytest.fail("removed"))
    monkeypatch.setattr(wrapper, "run_container",
                        lambda argv, deadline, cleanup: ran.append((argv, cleanup)) or 0)
    assert wrapper.run_test("hey alex", "hey_alex", str(tmp_path), str(tmp_path / "t"), 60) == 0
    assert ran[0][1] is wrapper.remove_test_containers
    assert [c[0] for c in calls] == ["image"]
    assert wrapper.run_test("hey alex", "../x", str(tmp_path), str(tmp_path / "t"), None) == 2
    assert wrapper.run_test("hey alex", "nobody", str(tmp_path), str(tmp_path / "t"), None) == 2
