"""The wake-word test on the Wake words page: the words of every state
(domovoi/wake_test.py), the routes' tiers, and what settings.jsx draws
(vendored Babel, the interact harness; needs ``node``)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi import admin_auth, wake_test
from domovoi.main import app as core_app
from domovoi.tests.test_wake_test_core import _report
from domovoi.tests.test_wake_trainer_api import _gates
from web.backend.main import app as web_app

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")


def _view(**kw) -> dict:
    args = dict(status="ready", report=None, run_state=None, pending=None, imported=False,
                has_model=True, supported=True, trainer_on=True, image="yes", refusals=[],
                setting_up=False, updating=False, internet_off=False, threshold=0.7,
                sensitivity=None, synthetic_only=False, can_train=True, has_score=True,
                can_record=True, selected=20, min_clips=15, retrain_holds_out=True)
    args.update(kw)
    return wake_test.page_view(**args)


# ── the states ────────────────────────────────────────────────────────────

_OFF = {"trainer_on": False, "image": None}
_FAILED = "The test didn't finish. The word is trained and ready."


@pytest.mark.parametrize("kw, message, can_test, can_stop", [
    ({}, "Not tested.", True, False),
    (_OFF, "Not tested. Turn on wake-word training above to test it.", False, False),
    ({**_OFF, "refusals": ["Docker is not available: training runs in a Docker container."]},
     "Not tested. Wake-word training can't be turned on here: Docker is not available: "
     "training runs in a Docker container.", False, False),
    ({**_OFF, "setting_up": True},
     "Not tested. The trainer is being set up; you can test when it's done.", False, False),
    ({"image": "old"},
     "Not tested. The trainer on this server can't test words yet.", False, False),
    ({"image": "old", "internet_off": True},
     "Not tested. The trainer on this server needs an update to test words, and internet "
     "access is turned off.", False, False),
    ({"image": "old", "updating": True},
     "Not tested. The trainer is being updated; you can test when it's done.", False, False),
    ({"image": "old", "setting_up": True},
     "Not tested. The trainer is being set up; you can test when it's done.", False, False),
    ({"image": "missing"}, "Not tested. The trainer isn't installed on this server.",
     False, False),
    ({"image": "no_docker", "updating": True},
     "Not tested. Docker isn't answering on this server, so words can't be tested.",
     False, False),
    # An image that can test does so whatever the internet answer.
    ({"internet_off": True}, "Not tested.", True, False),
    ({"has_model": False}, "Not tested. This word's model file is missing from the server.",
     False, False),
    ({"pending": "running"},
     "Testing the word. This usually takes a few minutes, the first one longer; you can use "
     "it already.", False, True),
    ({"pending": "waiting"},
     "Waiting to test this word. It starts when the trainer is free; you can use it already.",
     False, True),
    ({**_OFF, "pending": "waiting"},
     "Not tested. Turn on wake-word training above to test it.", False, False),
    ({"run_state": "failed"}, _FAILED, True, False),
    ({"run_state": "running"}, _FAILED, True, False),
    ({**_OFF, "run_state": "stopped"}, _FAILED, False, False),
    ({"imported": True}, "No test results came with this file.", False, False),
])
def test_each_state_s_words_and_buttons(kw, message, can_test, can_stop):
    got = _view(**kw)
    assert got["shown"] is True
    assert (got["message"], got["can_test"], got["can_stop"]) == (message, can_test, can_stop)


def test_the_page_asks_again_where_nothing_would_tell_it():
    for kw in ({"pending": "running"}, {"image": "old", "updating": True},
               {"trainer_on": False, "setting_up": True}):
        assert _view(**kw)["poll"] is True, kw
    assert _view()["poll"] is False and _view(image="old")["poll"] is False


def test_stop_stays_while_a_training_waits_for_the_test():
    got = _view(status="training", pending="running")
    assert got["shown"] and got["can_stop"] and "Training waits until" in got["message"]


def test_nothing_is_shown_where_nothing_can_be_done_or_said():
    assert _view(supported=False)["shown"] is False
    assert _view(status="training")["shown"] is False
    assert _view(status="recording", report=_report())["shown"] is False


def test_a_result_says_what_it_is_and_no_more():
    got = _view(report=_report())
    # No false-wake figure yet: "Test again" can add it.
    assert got["message"] is None and got["can_test"] and got["test_again"]
    r = got["result"]
    assert r["verdict_text"] == "Works well for the computer voices."
    assert r["next_step"] is None and r["at"] is None and r["false_wakes"] is None
    assert r["notes"] == [
        "These are computer voices of adults. No children or accents are tested. Real people "
        "in your rooms can differ; Score clips shows how it does on your own recordings."]
    # No "Score clips" button, no mention of it.
    assert "Score clips" not in _view(report=_report(), has_score=False)["result"]["notes"][0]


def test_an_old_words_voices_and_a_changed_sensitivity_are_said():
    report = _report()
    report["held_out"]["voices"] = False
    r = _view(report=report, threshold=0.6, sensitivity=0.95)["result"]
    assert any(n.endswith("Train again for a fairer test.") for n in r["notes"])
    assert "Figures shown at today's wake sensitivity, 0.60." in r["notes"]
    assert r["sensitivity"] == 0.6
    assert r["at"]["sensitivity"] == 0.95 and r["at"]["headline"]["all"]["woke"] == 0


@pytest.mark.parametrize("kw", [
    {"can_train": False},
    {"retrain_holds_out": False},
    {"selected": 3},
])
def test_train_again_is_not_offered_where_it_cannot_help(kw):
    report = _report()
    report["held_out"]["voices"] = False
    notes = _view(report=report, **kw)["result"]["notes"]
    (note,) = [n for n in notes if "partly heard" in n]
    assert "Train again" not in note


def test_the_next_step_only_what_can_be_done():
    weak = _report(women={"quiet": 30}, men={"quiet": 48})

    def step(**kw):
        return _view(report=weak, **kw)["result"]["next_step"]

    assert _view(report=weak)["result"]["verdict_text"] == "Weak for women's voices."
    assert step() == "Record a few clips from the people it misses, then train again."
    assert step(selected=12) == ("Training needs 3 more selected clips. Record them from the "
                                 "people it misses, then train again.")
    assert step(can_record=False) == ("No room can record right now. When one can, record the "
                                      "people it misses, then train again.")
    assert step(synthetic_only=True).startswith("To help it, make a second word")
    assert step(synthetic_only=True, can_record=False).startswith("No room can record right now.")
    assert step(can_train=False) is None


def test_slow_speech_is_the_longer_one():
    # The condition's number is a length scale: 1.25 takes longer to say.
    report = _report()
    for v in report["voices"]:
        v["top"] = [0 if c["speed"] == 1.25 else 89 for c in report["conditions"]]
    rows = {r["key"]: r["all"]["woke"] for r in wake_test.summarize(report, 0.7)["rows"]}
    assert rows["slow"] == 0 and rows["fast"] > 0


def test_old_figures_say_so_after_a_run_that_did_not_finish():
    r = _view(report=_report(), run_state="failed")["result"]
    assert "The figures shown are from an earlier test." in r["notes"]


# ── the routes ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("app, path, stop", [
    (core_app, "/v1/admin/wake/test/{wake_word_id}", "/v1/admin/wake/test/{wake_word_id}/stop"),
    (web_app, "/api/wake-words/{wake_word_id}/test", "/api/wake-words/{wake_word_id}/test/stop"),
])
def test_reading_is_an_admin_read_and_testing_an_admin_change(app, path, stop):
    assert admin_auth.require_admin_read in _gates(app, "GET", path)
    assert admin_auth.require_admin_mutation in _gates(app, "POST", path)
    assert admin_auth.require_admin_mutation in _gates(app, "POST", stop)


# ── the page ──────────────────────────────────────────────────────────────

W = {"id": 1, "name": "Hey Alex", "slug": "hey_alex", "status": "ready", "threshold": 0.7}


def _scenario(view: dict, script: str) -> dict:
    return {"files": ["web/static/components.jsx", "web/static/settings.jsx"],
            "component": "WakeTest", "props": {"w": W},
            "api": {"GET /api/wake-words/1/test": view,
                    "POST /api/wake-words/1/test": view},
            "script": script}


_LOOK = """
  h.render(); await h.settle();
  return { texts: h.text(),
           buttons: h.findAll({ type: 'button' }).map((b) => String(b.text).trim()) };
"""


@pytest.fixture(scope="module")
def driven() -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX"
    scenarios = {
        "never": _scenario(_view(), """
          h.render(); await h.settle();
          await h.click({ type: 'button', text: 'Test this word' });
          await h.settle();
          return { texts: h.text(), calls: h.calls.map((c) => `${c.method} ${c.path}`) };
        """),
        "off": _scenario(_view(trainer_on=False), _LOOK),
        "testing": _scenario(_view(pending="running"), _LOOK),
        "hidden": _scenario(_view(supported=False), _LOOK),
        "done": _scenario(_view(report=_report()), """
          h.render(); await h.settle();
          const shut = h.text();
          await h.click({ type: 'button', text: 'Show details' });
          await h.settle();
          return { shut, texts: h.text() };
        """),
    }
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), json.dumps(scenarios)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if "__harness_error" in v}
    assert not broken, broken
    return out


def _joined(texts) -> str:
    text = " ".join(str(t) for t in texts) if isinstance(texts, list) else str(texts)
    return " ".join(text.split())


def test_test_this_word_asks_the_server(driven):
    assert "Not tested." in _joined(driven["never"]["texts"])
    assert "POST /api/wake-words/1/test" in driven["never"]["calls"]


def test_no_button_where_it_cannot_work(driven):
    assert driven["off"]["buttons"] == []
    assert "Turn on wake-word training above" in _joined(driven["off"]["texts"])
    assert driven["testing"]["buttons"] == ["Stop test"]
    assert driven["hidden"]["buttons"] == [] and not _joined(driven["hidden"]["texts"])


def test_the_headline_verdict_and_details(driven):
    shut = _joined(driven["done"]["shut"])
    assert "Works well for the computer voices." in shut
    assert "False wakes: not tested." in shut and "computer voices of adults" in shut
    assert "Background noise (loud)" not in shut
    opened = _joined(driven["done"]["texts"])
    assert "Background noise (loud)" in opened and "Sound-alike words" in opened
