"""The core's side of the wake-word test (domovoi/wake_test.py, the record
in wake_model_card.py, the worker's test step): fake traces and a fake
trainer command, no container and no openWakeWord."""

from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from domovoi import wake_model_card as card
from domovoi import wake_test
from domovoi import wake_trainer_setup as wts
from domovoi.config import settings
from domovoi.db import repositories
from domovoi.workers import wake_word_trainer as wwt
from satellite.wake_gate import WakeGate

WRAPPER = Path(__file__).resolve().parents[2] / "scripts" / "wake_word" / "train_wake_word.py"
CONDITIONS = [
    ("none", None, "normal", 0.75, False), ("none", None, "normal", 1.0, True),
    ("none", None, "normal", 1.25, False), ("noise", 10, "normal", 1.0, False),
    ("noise", 0, "normal", 0.75, True), ("music", 10, "normal", 1.25, True),
    ("music", 0, "normal", 1.0, False), ("talk", 5, "normal", 1.0, True),
    ("none", None, "quiet", 1.0, False), ("noise", 10, "quiet", 1.25, True),
    ("music", 10, "quiet", 0.75, False), ("talk", 5, "quiet", 1.0, True),
]
HIT = [0, 900, 900, 0]
MISS = [0, 100, 100, 0]


def _trace(voices: int = 4, clip=HIT, sha: str = "a" * 64) -> dict:
    return {
        "schema": 1, "test_set": 1, "model_sha256": sha,
        "held_out": {"voices": True, "noise": True, "rooms": False},
        "conditions": [dict(zip(("noise", "snr_db", "level", "speed", "echo"), c))
                       for c in CONDITIONS],
        "voices": [{"voice": 200 + i, "type": "f" if i % 2 == 0 else "m",
                    "echo_flip": i % 2 == 1, "scores": [list(clip) for _ in range(12)]}
                   for i in range(voices)],
        "sound_alikes": [list(MISS), list(HIT)],
    }


# ── the gate ──────────────────────────────────────────────────────────────

def test_the_replay_is_the_rooms_gate():
    lone = [0, 990, 0, 0]
    assert wake_test.wakes(HIT, 0.7) and not wake_test.wakes(lone, 0.7)   # patience 2
    assert wake_test.wakes(lone, 0.7, patience=1)
    gate = WakeGate(0.7, 2, 2.0)
    assert any(gate.feed(s / 1000, i * 0.08) for i, s in enumerate(HIT))


def test_top_sensitivity_is_the_last_one_that_wakes():
    for scores in (HIT, MISS, [0, 450, 870, 620, 0], [], [1000] * 5, [0, 300, 300]):
        top = wake_test.top_sensitivity(scores)
        fired = [k for k in range(1, 100) if wake_test.wakes(scores, k / 100)]
        assert fired == list(range(1, top + 1)), scores
    assert wake_test.top_sensitivity(HIT) == 89
    assert wake_test.top_sensitivity([0] * 10) == 0


# ── the trace and the report ──────────────────────────────────────────────

def test_a_trace_becomes_a_report_of_numbers():
    report = wake_test.build_report(wake_test.parse_trace(_trace()), 0.7)
    assert wake_test.parse_report(json.loads(json.dumps(report))) == report
    assert report["voices"][0]["top"] == [89] * 12
    assert report["sound_alikes"]["top"] == [wake_test.top_sensitivity(MISS), 89]
    assert report["false_wakes"] is None and report["complete"] is True
    assert report["gate"] == {"threshold": 0.7, "patience": 2, "cooldown_s": 2.0}


def _set(path, value):
    def change(t):
        *head, last = path
        for key in head:
            t = t[key]
        t[last] = value
    return change


@pytest.mark.parametrize("change", [
    _set(["schema"], 2), _set(["schema"], True), _set(["model_sha256"], "x"),
    _set(["held_out", "voices"], 1), _set(["held_out", "extra"], True),
    _set(["extra"], "text"), _set(["voices"], []), _set(["voices", 0, "type"], "x"),
    _set(["voices", 0, "voice"], -1), _set(["voices", 0, "scores"], [HIT]),
    _set(["voices", 0, "scores", 0], [1001]), _set(["voices", 0, "scores", 0], [0.5]),
    _set(["voices", 0, "scores", 0], [float("nan")]),
    _set(["voices", 0, "scores", 0], [0] * 10_000),
    _set(["conditions", 0, "noise"], "music"), _set(["conditions", 3, "noise"], "rain"),
    _set(["conditions", 3, "noise"], ["noise"]), _set(["conditions", 3, "speed"], 2.0),
    _set(["sound_alikes"], [HIT] * 201), _set(["sound_alikes"], "none"),
])
def test_a_wrong_trace_is_refused(change):
    trace = _trace()
    change(trace)
    with pytest.raises(ValueError):
        wake_test.parse_trace(trace)


def test_a_wrong_report_is_no_report():
    good = wake_test.build_report(_trace(), 0.7)
    for change in (_set(["voices", 0, "top"], [100] * 12), _set(["tested_at"], "yesterday"),
                   _set(["gate", "threshold"], float("inf")), _set(["complete"], 1),
                   _set(["note"], "x"),
                   _set(["false_wakes"], {"source": "tv", "hours": 1, "count": {}})):
        bad = copy.deepcopy(good)
        change(bad)
        assert wake_test.parse_report(bad) is None
    for junk in (None, [], "x", {}, 3):
        assert wake_test.parse_report(junk) is None


# ── what a report says ────────────────────────────────────────────────────

def _report(women: dict | None = None, men: dict | None = None, false_wakes=None) -> dict:
    """50 voices a group. ``women``/``men``: how many of the group wake, in
    the quiet room ("quiet") and in noise and music ("noisy")."""
    report = wake_test.build_report(_trace(100), 0.7)
    plans = {"f": {"quiet": 50, "noisy": 50, **(women or {})},
             "m": {"quiet": 50, "noisy": 50, **(men or {})}}
    seen = {"f": 0, "m": 0}
    for v in report["voices"]:
        plan, n = plans[v["type"]], seen[v["type"]]
        seen[v["type"]] += 1
        v["top"] = [89] * 12
        if n >= plan["quiet"]:
            v["top"][:3] = [0, 0, 89]             # 1 of 3: not woken
        if n >= plan["noisy"]:
            for i, c in enumerate(report["conditions"]):
                if c["noise"] in ("noise", "music"):
                    v["top"][i] = 0
    report["false_wakes"] = false_wakes
    return report


def _fw(count: int, hours: float = 10.0) -> dict:
    return {"source": "librispeech-test", "hours": hours, "count": {"0.70": count}}


@pytest.mark.parametrize("report, verdict", [
    (_report(), "works"),
    (_report(false_wakes=_fw(11)), "false_wakes"),
    (_report(women={"quiet": 39}, men={"quiet": 48}), "weak_women"),
    (_report(women={"quiet": 48}, men={"quiet": 39}), "weak_men"),
    (_report(women={"quiet": 36}, men={"quiet": 36}), "weak"),
    (_report(women={"noisy": 10}, men={"noisy": 10}), "weak_in_noise"),
    (_report(women={"quiet": 41}, men={"quiet": 43}), "most"),
    (_report(false_wakes=_fw(8)), "most"),
])
def test_the_verdicts(report, verdict):
    assert wake_test.parse_report(report) is not None
    assert wake_test.summarize(report, 0.7)["verdict"] == verdict


def test_the_figures_at_a_sensitivity():
    report = _report(women={"quiet": 39}, men={"quiet": 48})
    got = wake_test.summarize(report, 0.7)
    assert got["headline"]["women"] == {"woke": 39, "total": 50}
    assert got["headline"]["men"] == {"woke": 48, "total": 50}
    assert got["headline"]["all"] == {"woke": 87, "total": 100}
    rows = {r["key"]: r for r in got["rows"]}
    assert rows["quiet_room"]["all"]["total"] == 300
    assert rows["noise_loud"]["all"] == {"woke": 100, "total": 100}
    assert rows["echo"]["all"]["total"] + rows["no_echo"]["all"]["total"] == 1200
    assert rows["echo"]["all"]["total"] == 600
    assert got["sound_alikes"]["total"] == 2 and got["sound_alikes"]["woke"] == 1
    # A higher sensitivity than any clip reached: nothing wakes.
    assert wake_test.summarize(report, 0.95)["headline"]["all"]["woke"] == 0
    report["conditions"] = [dict(c, echo=False) for c in report["conditions"]]
    for v in report["voices"]:
        v["echo_flip"] = False
    assert "echo" not in {r["key"] for r in wake_test.summarize(report, 0.7)["rows"]}


def test_false_wakes_come_from_the_nearest_stored_step():
    report = _report(false_wakes={"source": "librispeech-test", "hours": 10.7,
                                  "count": {"0.50": 4, "0.70": 0}})
    got = wake_test.summarize(report, 0.55)["false_wakes"]
    assert got == {"count": 4, "hours": 10.7, "sensitivity": 0.5}


# ── the record ────────────────────────────────────────────────────────────

@pytest.fixture
def models(monkeypatch, tmp_path):
    d = tmp_path / "wake_models"
    d.mkdir()
    (d / "hey_alex.onnx").write_bytes(b"model one")
    monkeypatch.setattr(settings, "wake_models_dir", str(d))
    return d


def test_a_report_belongs_to_its_model(models):
    digest = card.model_sha256("hey_alex")
    assert card.read_test("hey_alex") == (None, None)
    report = wake_test.build_report(_trace(sha=digest), 0.7)
    assert card.record_test("hey_alex", report) is True
    assert card.read_test("hey_alex") == (report, "done")
    card.record_test_run("hey_alex", "failed", digest)      # keeps the last report
    assert card.read_test("hey_alex") == (report, "failed")
    card.record_score("hey_alex", {"threshold": 0.5})
    assert card.read_test("hey_alex")[0] == report
    # A retrain: a new file, and a new record.
    (models / "hey_alex.onnx").write_bytes(b"model two")
    assert card.read_test("hey_alex") == (None, None)
    assert card.record_test("hey_alex", report) is False
    card.record_training("hey_alex", synthetic_only=True, recordings=0, env={}, gpu=None,
                         trainer_source=None, domovoi_version=None)
    assert "test" not in card.read_record("hey_alex")


def test_a_deleted_word_gets_no_record(models):
    digest = card.model_sha256("hey_alex")
    (models / "hey_alex.onnx").unlink()
    card.record_test_run("hey_alex", "running", digest)
    assert card.record_test("hey_alex", wake_test.build_report(_trace(sha=digest), 0.7)) is False
    assert card.read_record("hey_alex") == {}


# ── the worker's test step ────────────────────────────────────────────────

class _Session:
    async def execute(self, *a, **k):
        return None


class _Words:
    rows: dict = {}
    training: list = []
    writes: list = []

    def __init__(self, _s) -> None:
        pass

    async def get(self, wid):
        return dict(_Words.rows[wid]) if wid in _Words.rows else None

    async def next_training(self):
        return _Words.training.pop(0) if _Words.training else None

    async def mark_ready(self, *a, **k):
        _Words.writes.append("ready")

    async def mark_failed(self, *a, **k):
        _Words.writes.append("failed")

    async def mark_stopped(self, *a, **k):
        _Words.writes.append("stopped")


@pytest.fixture
def house(monkeypatch, models):
    @asynccontextmanager
    async def scope():
        yield _Session()

    _Words.rows = {3: {"id": 3, "slug": "hey_alex", "phrase": "hey alex", "status": "ready",
                       "threshold": 0.7}}
    _Words.training, _Words.writes = [], []
    monkeypatch.setattr(wwt, "session_scope", scope)
    monkeypatch.setattr(repositories, "WakeWordsRepository", _Words)
    monkeypatch.setattr(settings, "wake_word_trainer_enabled", True)
    monkeypatch.setattr(settings, "wake_word_train_command",
                        f'python "{WRAPPER}" --clips "{{clips_dir}}" --phrase "{{phrase}}" '
                        f'--slug "{{slug}}" --out "{{out}}"')
    monkeypatch.setattr(wwt, "_SWEPT", True)
    monkeypatch.setattr(wts, "image_test_state", lambda: "yes")
    monkeypatch.setattr(wts, "job_running", lambda: False)
    wwt._TEST_QUEUE.clear()
    wts.reset_for_tests()
    yield models
    wwt._TEST_QUEUE.clear()
    wts.reset_for_tests()


def _command(monkeypatch, *, result=None, trace=None, during=None):
    """A fake run_train_command for --test: writes ``trace`` where the
    container would."""
    seen: dict = {}

    def fake(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True, exist_ok=True)
        if trace is not None:
            (out / "trace.json").write_text(
                trace if isinstance(trace, str) else json.dumps(trace), encoding="utf-8")
        if during:
            during()
        return result or wwt.TrainRun(0, "ok")

    monkeypatch.setattr(wwt, "run_train_command", fake)
    return seen


@pytest.mark.asyncio
async def test_a_requested_test_writes_a_report(house, monkeypatch):
    digest = card.model_sha256("hey_alex")
    active = []
    seen = _command(monkeypatch, trace=_trace(sha=digest),
                    during=lambda: active.append((wwt.testing_active(), wwt.test_pending(3),
                                                  wwt.training_active())))
    wwt.request_test(3)
    wwt.request_test(3)
    assert wwt.test_pending(3) == "waiting"
    assert await wwt.WakeWordTrainer().tick() == 1
    assert active == [(True, "running", False)]
    assert seen["argv"][-9:-8] == ["--test"]
    assert seen["kw"]["timeout"] == wts.TEST_TIMEOUT_CPU_SEC
    assert "WAKE_TRAINER_REQUIRE_GPU" not in seen["kw"]["env"]
    report, state = card.read_test("hey_alex")
    assert state == "done" and report["gate"]["threshold"] == 0.7
    assert wwt.testing_active() is False and wwt.test_pending(3) is None
    assert not (wwt._test_dir("hey_alex") / "trace.json").exists()
    assert _Words.writes == []                        # the word is never touched


@pytest.mark.asyncio
@pytest.mark.parametrize("result, trace, state", [
    (wwt.TrainRun(1, "boom"), None, "failed"),
    (wwt.TrainRun(None, "", timed_out=True), None, "timed_out"),
    (wwt.TrainRun(124, "[wake-trainer] stopped after 3540 s"), None, "timed_out"),
    (wwt.TrainRun(None, "", cancelled=True), None, "stopped"),
    (wwt.TrainRun(0, "ok"), None, "failed"),                   # wrote nothing
    (wwt.TrainRun(0, "ok"), "not json", "failed"),
    (wwt.TrainRun(0, "ok"), "[" * 100_000, "failed"),
    (wwt.TrainRun(0, "ok"), _trace(sha="b" * 64), "failed"),   # another model's
])
async def test_a_test_that_goes_wrong_leaves_the_word_alone(house, monkeypatch, result,
                                                            trace, state):
    _command(monkeypatch, result=result, trace=trace)
    wwt.request_test(3)
    assert await wwt.WakeWordTrainer().tick() == 1
    report, got = card.read_test("hey_alex")
    assert report is None and got == state
    assert _Words.writes == [] and not wwt.testing_active()
    assert (house / "hey_alex.onnx").read_bytes() == b"model one"


@pytest.mark.asyncio
async def test_a_test_says_the_trained_spelling_and_keeps_a_few_clips(house, monkeypatch):
    digest = card.model_sha256("hey_alex")
    card.note_respelled("hey_alex", "hey al ex")         # the row now says "hey alex"
    out = wwt._test_dir("hey_alex")

    def clips():
        (out / "c200_0.wav").write_bytes(b"x" * 100)
        (out / "c201_0.wav").write_bytes(b"x" * 100)

    seen = _command(monkeypatch, trace=_trace(sha=digest), during=clips)
    wwt.request_test(3)
    await wwt.WakeWordTrainer().tick()
    assert seen["argv"][seen["argv"].index("--phrase") + 1] == "hey al ex"
    assert [s["name"] for s in card.read_test_samples("hey_alex")] == ["s01.wav", "s02.wav"]
    assert sorted(p.name for p in out.iterdir()) == ["s01.wav", "s02.wav"]


@pytest.mark.asyncio
async def test_a_command_that_cannot_start_does_not_block_the_queue(house, monkeypatch):
    def broken(argv, **kw):
        raise OSError("no such program")

    monkeypatch.setattr(wwt, "run_train_command", broken)
    wwt.request_test(3)
    assert await wwt.WakeWordTrainer().tick() == 1
    assert not wwt.testing_active() and not wwt._TEST_QUEUE
    assert card.read_test("hey_alex") == (None, "failed")      # not left "running"
    assert _Words.writes == []


@pytest.mark.asyncio
async def test_a_server_that_cannot_test_runs_nothing(house, monkeypatch):
    monkeypatch.setattr(wwt, "run_train_command", lambda *a, **k: pytest.fail("ran"))
    monkeypatch.setattr(wts, "image_test_state", lambda: "old")
    wwt.request_test(3)
    await wwt.WakeWordTrainer().tick()
    monkeypatch.setattr(wts, "image_test_state", lambda: "yes")
    monkeypatch.setattr(settings, "wake_word_train_command", "my-trainer {slug}")
    wwt.request_test(3)
    await wwt.WakeWordTrainer().tick()
    assert card.read_test("hey_alex") == (None, None)


async def test_stop_is_heard_while_the_test_is_getting_ready(house, monkeypatch):
    monkeypatch.setattr(wwt, "run_train_command", lambda *a, **k: pytest.fail("ran"))

    def stop_now():
        assert wwt.testing_active() and wwt.test_pending(3) == "running"
        assert wwt.request_stop_test(3) is True
        return "yes"

    monkeypatch.setattr(wts, "image_test_state", stop_now)
    wwt.request_test(3)
    await wwt.WakeWordTrainer().tick()
    assert card.read_test("hey_alex") == (None, "stopped")


def test_stopping_a_waiting_test_takes_it_out_of_the_queue(house):
    wwt.request_test(3)
    assert wwt.request_stop_test(3) is True
    assert wwt.test_pending(3) is None and wwt.request_stop_test(3) is False


@pytest.mark.asyncio
async def test_the_trainer_is_not_removed_during_a_test(house):
    wwt._TESTING.update(id=3, slug="hey_alex", cancel=None)
    try:
        with pytest.raises(wts.Refused, match="being tested"):
            await wts.turn_off()
    finally:
        wwt._TESTING.update(id=None, slug=None, cancel=None)


def test_the_test_command_is_the_wrappers(monkeypatch):
    argv = wts.test_argv(f'python "{WRAPPER}" --clips "{{clips_dir}}" --phrase "{{phrase}}" '
                         '--slug "{slug}" --out "{out}"',
                         slug="hey_alex", phrase='hey" --stop', models="/m", out="/t")
    assert argv[-9:] == ["--test", "--phrase", 'hey" --stop', "--slug", "hey_alex",
                         "--models", "/m", "--out", "/t"]
    assert wts.test_argv("docker run x", slug="a", phrase="b", models="/m", out="/t") is None
