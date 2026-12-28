"""The false-wake half of the wake-word test: the speech set's download and
features (fakes for the network and the audio), the counting, and what the
page says."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import tarfile
from pathlib import Path

import numpy as np
import pytest

from domovoi import wake_test
from domovoi import wake_trainer_setup as wts
from domovoi.tests.test_wake_test_core import HIT, _report, _trace
from domovoi.tests.test_wake_test_page import _view

DOCKER_DIR = Path(__file__).resolve().parents[2] / "scripts" / "wake_word" / "docker"


@pytest.fixture
def speech(monkeypatch):
    spec = importlib.util.spec_from_file_location("_wt_speech", DOCKER_DIR / "wake_speech.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "PART_FILES", 2)
    return mod


def _archive(recordings: int) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, size in [("LibriSpeech/README.TXT", 3), ("../outside.sh", 3),
                           *[(f"LibriSpeech/a/{i}.flac", 4) for i in range(recordings)]]:
            info = tarfile.TarInfo(name)
            info.size = size
            tar.addfile(info, io.BytesIO(b"x" * size))
    return out.getvalue()


def _pin(monkeypatch, speech, data: bytes, names=("one", "two")):
    monkeypatch.setattr(speech, "ARCHIVES", tuple(
        (n, len(data), hashlib.sha256(data).hexdigest()) for n in names))


class _Response(io.BytesIO):
    def __init__(self, data: bytes, status: int = 200):
        super().__init__(data)
        self.status = status


def _server(data: bytes, asked: list, ranges: bool = True):
    def opener(request, timeout):
        wanted = request.headers.get("Range")
        asked.append(wanted)
        if wanted and ranges:
            return _Response(data[int(wanted[6:-1]):], 206)
        return _Response(data)

    return opener


def test_the_pins_are_the_two_test_sets():
    spec = importlib.util.spec_from_file_location("_wt_pins", DOCKER_DIR / "wake_speech.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert [(n, s) for n, s, _ in mod.ARCHIVES] == [("test-clean", 346_663_984),
                                                    ("test-other", 328_757_843)]
    assert all(len(h) == 64 for _, _, h in mod.ARCHIVES)
    assert mod.BASE_URL == "https://www.openslr.org/resources/12/"


@pytest.mark.parametrize("ranges", [True, False])
def test_a_part_fetched_file_is_continued_and_checked(speech, monkeypatch, tmp_path, ranges):
    data = _archive(3)
    _pin(monkeypatch, speech, data, names=("one",))
    speech.folder(tmp_path).mkdir(parents=True)
    (speech.folder(tmp_path) / "one.tar.part").write_bytes(data[:10])
    asked: list = []
    assert speech.download(tmp_path, opener=_server(data, asked, ranges)) is True
    assert asked == ["bytes=10-"]
    assert (speech.folder(tmp_path) / "one.tar.gz").read_bytes() == data
    assert speech.downloaded(tmp_path) and not speech.ready(tmp_path)


def test_a_wrong_file_or_a_failure_is_never_kept_and_never_raises(speech, monkeypatch, tmp_path):
    data = _archive(3)
    _pin(monkeypatch, speech, data)
    assert speech.download(tmp_path, opener=_server(b"y" * len(data), [])) is False
    assert not list(speech.folder(tmp_path).glob("one*"))
    assert speech.download(tmp_path, opener=_server(data + b"more" * 10**6, [])) is False

    def broken(request, timeout):
        raise OSError("no route to host")

    assert speech.download(tmp_path, opener=broken) is False
    ticks = iter(range(0, 10_000, 400))
    assert speech.download(tmp_path, opener=_server(data, []), budget=1,
                           clock=lambda: next(ticks)) is False


def _built(speech, tmp_path, deadline=1.0, clock=lambda: 0.0):
    calls = {"n": 0}

    def embed(chunk):
        calls["n"] += 1
        return np.full(4, calls["n"], dtype=np.float32)

    done = speech.build_features(tmp_path, embed=embed, decode=lambda b:
                                 np.zeros(speech.FRAME + 100, dtype=np.int16),
                                 deadline=deadline, clock=clock)
    return done, calls["n"]


def test_features_are_built_in_parts_and_the_audio_goes(speech, monkeypatch, tmp_path):
    data = _archive(5)
    _pin(monkeypatch, speech, data)
    speech.download(tmp_path, opener=_server(data, []))
    # Out of time after the first part: saved, and carried on from there.
    done, first = _built(speech, tmp_path, deadline=-1.0)
    assert done is False and first == 1
    done, rest = _built(speech, tmp_path)
    assert done is True and speech.ready(tmp_path)
    assert first + rest >= 9
    assert not list(speech.folder(tmp_path).glob("*.tar.gz"))
    assert not (tmp_path / "outside.sh").exists()            # nothing is unpacked


def test_a_full_disk_is_left_alone_and_damaged_features_go(speech, monkeypatch, tmp_path):
    data = _archive(3)
    _pin(monkeypatch, speech, data, names=("one",))
    asked: list = []
    assert speech.download(tmp_path, opener=_server(data, asked),
                           free=lambda p: type("U", (), {"free": 10})()) is False
    assert not asked
    speech.download(tmp_path, opener=_server(data, []))
    _built(speech, tmp_path)
    next(speech.folder(tmp_path).glob("one.*.npy")).unlink()
    with pytest.raises(ValueError):
        speech.score(tmp_path, head=lambda w: 0.0, frames=2, deadline=1.0, clock=lambda: 0.0)
    assert not speech.ready(tmp_path) and not speech.downloaded(tmp_path)


def test_the_score_keeps_only_what_could_wake(speech, monkeypatch, tmp_path):
    data = _archive(4)
    _pin(monkeypatch, speech, data, names=("one",))
    speech.download(tmp_path, opener=_server(data, []))
    _built(speech, tmp_path)
    seen = []

    def head(window):
        seen.append(window.shape)
        return 0.9 if window[-1][0] in (3, 4) else 0.1

    got = speech.score(tmp_path, head=head, frames=2, deadline=1.0, clock=lambda: 0.0)
    assert got["runs"] == [[2, [900, 900]]] and set(seen) == {(2, 4)}
    assert got["chunks"] == len(seen) + 1
    assert speech.score(tmp_path, head=head, frames=2, deadline=-1.0,
                        clock=lambda: 0.0) is None


def test_wakes_are_counted_with_the_gate_and_its_cooldown():
    near = [[0, [900, 900]], [5, [900, 900]]]                 # within 2 s: one wake
    far = [[0, [900, 900]], [500, [900, 900]]]
    assert wake_test.count_wakes(near, 0.7) == 1 and wake_test.count_wakes(far, 0.7) == 2
    assert wake_test.count_wakes(far, 0.95) == 0
    assert wake_test.count_wakes([[0, [990]], [9, [990]]], 0.7) == 0     # patience 2
    got = wake_test.false_wakes({"chunks": 481_500, "runs": far})
    assert got["hours"] == 10.7 and got["count"]["0.70"] == 2 and got["count"]["0.95"] == 0
    assert len(got["count"]) == 14 and wake_test.false_wakes(None) is None


def test_a_trace_with_speech_becomes_a_report():
    trace = {**_trace(), "speech_state": "done",
             "speech": {"chunks": 481_500, "runs": [[10, HIT[1:3]]]}}
    report = wake_test.build_report(wake_test.parse_trace(trace), 0.7)
    assert wake_test.parse_report(report) and report["false_wakes"]["count"]["0.70"] == 1
    empty = {**_trace(), "speech_state": "partial", "speech": None}
    assert wake_test.build_report(wake_test.parse_trace(empty), 0.7)["false_wakes"] is None


@pytest.mark.parametrize("speech_value", [
    {"chunks": 0, "runs": []}, {"chunks": 10, "runs": [[9, [900, 900]]]},
    {"chunks": 10, "runs": [[4, [900]], [3, [900]]]}, {"chunks": 10, "runs": [[0, []]]},
    {"chunks": 10, "runs": [[0, [1001]]]}, {"chunks": 10, "runs": [[0]]},
    {"chunks": 10, "runs": "x"}, {"chunks": 10**9, "runs": []},
])
def test_wrong_speech_scores_are_refused(speech_value):
    with pytest.raises(ValueError):
        wake_test.parse_trace({**_trace(), "speech_state": "done", "speech": speech_value})


@pytest.mark.parametrize("kw, words, again", [
    ({"speech_state": "partial"}, "carries on where it stopped", True),
    ({"speech_state": "no_data"}, "aren't here yet", False),
    ({"speech_state": "no_data", "data_refreshed": True}, "aren't here yet", True),
    ({"speech_state": "no_data", "internet_off": True}, "internet access is turned off",
     False),
    ({}, "False wakes: not tested.", True),
    ({"speech_state": "failed"}, "failed on this server", True),
    # No button to name: just that it wasn't tested.
    ({"speech_state": "partial", "image": "old"}, "False wakes: not tested.", False),
])
def test_a_missing_false_wake_figure_says_why(kw, words, again):
    got = _view(report=_report(), **kw)
    assert words in got["result"]["false_wakes_missing"]
    assert got["can_test"] is again and got["test_again"] is again


def test_a_measured_figure_offers_no_second_go():
    report = _report(false_wakes={"source": "librispeech-test", "hours": 10.7,
                                  "count": {"0.70": 30}})
    got = _view(report=report)
    assert got["result"]["false_wakes_missing"] is None and got["can_test"] is False
    assert got["result"]["verdict_text"].endswith("Try a higher wake sensitivity.")
    top = _view(report=report, threshold=0.99)["result"]
    assert top["verdict_text"] == "Wakes by mistake too often."


def test_a_later_check_of_the_trainer_is_noticed(monkeypatch):
    state = {"state": "done", "finished_at": "2026-12-29T10:00:00+00:00"}
    monkeypatch.setattr(wts, "_load", lambda: state)
    assert wts.data_fetched_since("2026-12-28T10:00:00+00:00")
    assert not wts.data_fetched_since("2026-12-30T10:00:00+00:00")
    state["state"] = "failed"
    assert not wts.data_fetched_since("2026-12-28T10:00:00+00:00")


def test_the_speech_is_only_fetched_beside_the_training_data(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("_wt_ep5", DOCKER_DIR / "entrypoint.py")
    ep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ep)
    monkeypatch.setattr(ep, "BACKGROUND_SENTINEL", tmp_path / "missing")
    monkeypatch.setattr(ep, "speech_module", lambda: pytest.fail("fetched"))
    ep.ensure_speech()
