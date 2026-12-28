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
                has_model=True,
                supported=True, trainer_on=True, image_can_test=True, threshold=0.7,
                sensitivity=None, synthetic_only=False, can_train=True, has_score=True)
    args.update(kw)
    return wake_test.page_view(**args)


# ── the states ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw, message, can_test, can_stop", [
    ({}, "Not tested.", True, False),
    ({"trainer_on": False, "image_can_test": None},
     "Not tested. Turn on wake-word training above to test it.", False, False),
    ({"image_can_test": False},
     "Not tested. The next update makes testing available.", False, False),
    ({"image_can_test": None}, "Not tested.", False, False),
    ({"pending": "running"},
     "Testing the word. This takes a few minutes; you can use it already.", False, True),
    ({"pending": "waiting"},
     "Waiting to test this word. It starts when the trainer is free; you can use it already.",
     False, True),
    ({"has_model": False}, "Not tested.", False, False),
    ({"run_state": "failed"},
     "The test didn't finish. The word is trained and ready.", True, False),
    ({"run_state": "running"},
     "The test didn't finish. The word is trained and ready.", True, False),
    ({"run_state": "stopped", "trainer_on": False},
     "The test didn't finish. The word is trained and ready.", False, False),
    ({"imported": True}, "No test results came with this file.", False, False),
])
def test_each_state_s_words_and_buttons(kw, message, can_test, can_stop):
    got = _view(**kw)
    assert got["shown"] is True
    assert (got["message"], got["can_test"], got["can_stop"]) == (message, can_test, can_stop)


def test_nothing_is_shown_where_nothing_can_be_done_or_said():
    assert _view(supported=False)["shown"] is False
    assert _view(status="training")["shown"] is False
    assert _view(status="recording", report=_report())["shown"] is False


def test_a_result_says_what_it_is_and_no_more():
    got = _view(report=_report())
    assert got["message"] is None and got["can_test"] is False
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
    assert any("partly heard in training" in n for n in r["notes"])
    assert "Figures shown at today's wake sensitivity, 0.60." in r["notes"]
    assert r["sensitivity"] == 0.6
    assert r["at"]["sensitivity"] == 0.95 and r["at"]["headline"]["all"]["woke"] == 0


def test_the_next_step_only_where_it_can_be_taken():
    weak = _report(women={"quiet": 30}, men={"quiet": 48})
    r = _view(report=weak)["result"]
    assert r["verdict_text"] == "Weak for women's voices."
    assert r["next_step"] == "Record a few clips from the people it misses, then train again."
    assert "second word" in _view(report=weak, synthetic_only=True)["result"]["next_step"]
    assert _view(report=weak, can_train=False)["result"]["next_step"] is None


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
