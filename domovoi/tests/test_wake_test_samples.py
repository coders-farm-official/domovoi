"""The wake-word test's clips to listen to, "All test voices", and a word
respelled after it was trained."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi import admin_auth, wake_test
from domovoi import wake_model_card as card
from domovoi.config import settings
from domovoi.tests.test_wake_test_core import _report
from domovoi.tests.test_wake_trainer_api import _gates
from web.backend.main import app as web_app

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")


def _clips(folder: Path, report: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for v in report["voices"][:20]:
        for cond in range(12):
            (folder / f"c{v['voice']}_{cond}.wav").write_bytes(b"R" * 100)


def test_up_to_twelve_are_kept_and_the_rest_go(tmp_path):
    report = _report(women={"quiet": 0, "noisy": 0})
    _clips(tmp_path, report)
    (tmp_path / "s11.wav").write_bytes(b"an older test's" * 10)
    kept = wake_test.keep_samples(tmp_path, report)
    assert wake_test.parse_samples(kept) == kept and len(kept) <= 12
    assert sorted(p.name for p in tmp_path.iterdir()) == [s["name"] for s in kept]
    kinds = {v["voice"]: v["type"] for v in report["voices"]}
    tops = {v["voice"]: v["top"] for v in report["voices"]}
    missed = [s for s in kept if tops[s["voice"]][s["cond"]] < 70]
    assert len(missed) == 4 and all(kinds[s["voice"]] == "f" for s in missed)
    assert len({s["voice"] for s in missed}) == 4       # different voices
    assert len(kept) == 4 + 2 + 2


def test_links_and_oversized_files_are_never_kept(tmp_path):
    secret = tmp_path / "secret"
    secret.write_bytes(b"x" * 100)
    folder = tmp_path / "test"
    folder.mkdir()
    (folder / "c200_0.wav").write_bytes(b"x" * (wake_test.SAMPLE_MAX_BYTES + 1))
    try:
        (folder / "c200_1.wav").symlink_to(secret)
    except OSError:
        pytest.skip("no symlinks here")
    assert wake_test.keep_samples(folder, _report()) == []
    assert secret.read_bytes() == b"x" * 100


@pytest.mark.parametrize("value", [
    None, "x", [{"name": "../x.wav", "voice": 1, "cond": 0}],
    [{"name": "s01.wav", "voice": 1, "cond": 12}], [{"name": "s01.wav"}],
    [{"name": "s01.wav", "voice": 1, "cond": 0}] * 13,
])
def test_a_wrong_list_is_no_list(value):
    assert wake_test.parse_samples(value) == []


def test_every_test_voice_in_plain_words():
    view = wake_test.voices_view(_report(), [], 0.7)
    assert len(view["voices"]) == 100 and len(view["conditions"]) == 12
    words = [c["words"] for c in view["conditions"]]
    assert words[0] == "quiet room · fast" and words[1] == "quiet room"   # length 0.75
    assert words[2] == "quiet room · slow"
    assert "loud music" in words and "TV-like talk · quiet voice" in words
    assert all(view["voices"][0]["woke"])
    assert not any(wake_test.voices_view(_report(), [], 0.95)["voices"][0]["woke"])
    assert sum(view["voices"][0]["echo"]) == 6


@pytest.fixture
def models(monkeypatch, tmp_path):
    d = tmp_path / "wake_models"
    d.mkdir()
    (d / "hey_alex.onnx").write_bytes(b"model one")
    monkeypatch.setattr(settings, "wake_models_dir", str(d))
    return d


def test_the_kept_list_belongs_to_the_report(models):
    report = _report()
    report["model_sha256"] = card.model_sha256("hey_alex")
    samples = [{"name": "s01.wav", "voice": 200, "cond": 0}]
    assert card.record_test("hey_alex", report, samples)
    assert card.read_test_samples("hey_alex") == samples
    (models / "hey_alex.onnx").write_bytes(b"model two")
    assert card.read_test_samples("hey_alex") == []


def test_a_respelled_word_is_still_said_as_it_was_trained(models):
    assert card.spoken_as("hey_alex") is None
    card.note_respelled("hey_alex", "hey alex")        # trained before this was kept
    card.note_respelled("hey_alex", "hey al ex")       # a second respelling changes nothing
    assert card.spoken_as("hey_alex")["phrase"] == "hey alex"
    assert "before it was last changed" in wake_test.spelling_note(card.spoken_as("hey_alex"))
    (models / "hey_alex.onnx").write_bytes(b"model two")
    assert card.spoken_as("hey_alex") is None
    card.record_training("hey_alex", synthetic_only=True, recordings=0,
                         env={"WAKE_SYNTH_IPA": "alex=x"}, gpu=None, trainer_source=None,
                         domovoi_version=None, phrase="hey alix")
    card.note_respelled("hey_alex", "something else")
    assert card.spoken_as("hey_alex") == {"source": "training", "phrase": "hey alix",
                                          "synth_ipa": "alex=x", "pronunciations": ""}
    assert "as it was trained" in wake_test.spelling_note(card.spoken_as("hey_alex"))


def test_a_clip_is_for_paired_devices():
    path = "/api/wake-words/{wake_word_id}/test/samples/{name}/audio"
    assert admin_auth.require_device_media in _gates(web_app, "GET", path)


def test_the_page_lists_the_missed_and_plays_only_kept_clips():
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX"
    report = _report(women={"quiet": 49, "noisy": 49})
    all_voices = wake_test.voices_view(report, [], 0.7)
    woman = next(v for v in all_voices["voices"] if not all(v["woke"]))
    cond = woman["woke"].index(False)
    all_voices["samples"] = [{"name": "s01.wav", "voice": woman["voice"], "cond": cond}]
    scenario = {"files": ["web/static/components.jsx", "web/static/settings.jsx"],
                "component": "WakeTestVoices", "props": {"w": {"id": 1}},
                "api": {"GET /api/wake-words/1/test?all_voices=true":
                        {"all_voices": all_voices}},
                "script": """
                  h.render(); await h.settle();
                  const plays = h.findAll({ type: 'button' })
                    .filter((b) => String(b.props.title || '').startsWith('hear:'));
                  return { texts: h.text(), plays: plays.length };
                """}
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), json.dumps({"v": scenario})],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["v"]
    assert "__harness_error" not in out, out
    text = " ".join(str(t) for t in out["texts"]) if isinstance(out["texts"], list) \
        else out["texts"]
    assert "missed" in text and "Man, voice" not in text
    assert out["plays"] == 1
