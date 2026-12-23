"""Friend Houses' fast-transfer card: the "isn't running" banner right
after turning fast transfer on. The card asks again while the helper
starts, says "Starting…" meanwhile, and never shows the banner beside a
passing "Test this house". Runs the real JSX in the Node harness (skipped
without node). No database, no network."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
NOT_RUNNING = "The fast-transfer part of Domovoi isn’t running. Domovoi keeps trying."
GET = "GET /api/friend-houses/direct"
TEST = "POST /api/friend-houses/direct/test"

# The harness's timers never fire; these are fired by the scenario (tick).
SETUP = """
var Button = ({ onClick, disabled, children }) => React.createElement('button', { onClick, disabled }, children);
var Card = ({ action, children }) => React.createElement('div', null, action, children);
var Pill = () => null;
var __timers = [];
var __ms = [];
var setInterval = (fn, ms) => { __ms.push(ms); __timers.push(fn); return __timers.length; };
var clearInterval = (id) => { __timers[id - 1] = null; };
"""

PRE = """
const tick = async () => {
  h.global('__timers').filter(Boolean).forEach((fn) => fn());
  await h.settle(); h.rerender(); await h.settle(); h.rerender();
};
const live = () => h.global('__timers').filter(Boolean).length;
const gets = () => h.calls.filter((c) => c.method === 'GET').length;
const see = () => { const t = h.text().join('|'); return {
  starting: t.includes('Starting…'), error: t.includes('isn’t running'), live: live(), gets: gets() }; };
h.render(); await h.settle(); h.rerender();
"""


def _view(running: bool, problem: str | None = None, **more) -> dict:
    return {"available": True, "internet_off": False,
            "settings": {"enabled": True, "port": 6372, "stun": [], "limits": {}},
            "helper": {"running": running, "problem": problem}, "this_house": None,
            "friends": [], **more}


def _run(script: str, view: dict, **api) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    scenario = {"files": ["web/static/friend_direct.jsx"], "component": "FhDirectCard",
                "fnProps": ["fire"], "setup": SETUP, "api": {GET: view, **api},
                "script": PRE + script}
    proc = subprocess.run([node, str(HARNESS), str(REPO), json.dumps({"s": scenario})],
                          capture_output=True, text=True, encoding="utf-8", timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["s"]
    assert "__harness_error" not in out, out
    return out


def _script(body: str) -> str:
    return f"const RUNNING = {json.dumps(_view(True))};\nconst DOWN = {json.dumps(_view(False))};\n" + body


def test_says_starting_then_stops_asking_once_it_runs() -> None:
    out = _run(_script(f"""
      const first = see();
      await tick();
      const still = see();
      h.api['{GET}'] = RUNNING;
      await tick();
      return {{ first, still, done: see() }};"""), _view(False))
    assert out["first"] == {"starting": True, "error": False, "live": 1, "gets": 1}
    assert out["still"] == {"starting": True, "error": False, "live": 1, "gets": 2}
    assert out["done"] == {"starting": False, "error": False, "live": 0, "gets": 3}


def test_a_long_first_start_is_asked_about_slowly_and_stays_starting() -> None:
    """A download and an image build can take minutes: every 3 s for one
    minute, then every 15 s, saying "Starting…" for about 10 minutes."""
    out = _run(_script(f"""
      const ms = () => h.global('__ms');
      for (let i = 0; i < 19; i++) await tick();
      const fast = [...ms()];
      await tick();
      const slow = ms()[ms().length - 1];
      for (let i = 0; i < 35; i++) await tick();
      const before = see();
      await tick();
      const after = see();
      await tick();
      const still = see();
      h.api['{GET}'] = RUNNING;
      await tick();
      return {{ fast, slow, before, after, still, done: see() }};"""), _view(False))
    assert out["fast"] == [3000] and out["slow"] == 15000
    assert out["before"] == {"starting": True, "error": False, "live": 1, "gets": 56}
    assert out["after"] == {"starting": False, "error": True, "live": 1, "gets": 57}
    assert out["still"]["gets"] == 58
    assert out["done"] == {"starting": False, "error": False, "live": 0, "gets": 59}


def test_a_failed_start_is_said_at_once_and_still_asked_about() -> None:
    out = _run(_script(f"""
      const first = see();
      h.api['{GET}'] = RUNNING;
      await tick();
      return {{ first, done: see() }};"""), _view(False, "helper_down"))
    assert out["first"] == {"starting": False, "error": True, "live": 1, "gets": 1}
    assert out["done"] == {"starting": False, "error": False, "live": 0, "gets": 2}


def test_a_passing_test_reloads_and_hides_the_banner() -> None:
    passing = {"ok": True, "checks": [{"id": "helper", "ok": True, "text": "running"}]}
    out = _run("""
      const before = see();
      await h.click({ type: 'button', text: 'Test this house' });
      return { before, after: see() };""", _view(False, "helper_down"), **{TEST: passing})
    assert out["before"]["error"]
    # the view still says "not running": the passing result wins
    assert not out["after"]["error"] and not out["after"]["starting"]
    assert out["after"]["gets"] == out["before"]["gets"] + 1


def test_a_failing_test_reloads_and_keeps_the_banner() -> None:
    failing = {"ok": False, "checks": [{"id": "helper", "ok": False, "text": "no"}]}
    out = _run("""
      await h.click({ type: 'button', text: 'Test this house' });
      return see();""", _view(False, "helper_down"), **{TEST: failing})
    assert out["error"] and out["gets"] == 2


def test_a_helper_that_stops_after_being_seen_running_is_said_again() -> None:
    """The old passing result is about a helper that has since stopped."""
    passing = {"ok": True, "checks": [{"id": "helper", "ok": True, "text": "running"}]}
    out = _run(_script(f"""
      h.api['{GET}'] = RUNNING;
      await h.click({{ type: 'button', text: 'Test this house' }});
      h.api['{GET}'] = DOWN;
      // any setting saved reads the card again
      await h.type((el) => el.type === 'input' && el.props.type === 'checkbox', true);
      return see();"""), _view(False), **{TEST: passing})
    assert out["starting"]


@pytest.mark.parametrize("problem, words", [
    ("not_installed", "doesn’t have the helper"),
    ("port_busy", "in use by another program"),
])
def test_a_known_problem_is_said_at_once(problem, words) -> None:
    out = _run("return { text: h.text().join('|') };", _view(False, problem))
    assert words in out["text"] and "Starting…" not in out["text"]


def test_internet_off_neither_asks_again_nor_says_starting() -> None:
    out = _run("return see();", _view(False, internet_off=True))
    assert out == {"starting": False, "error": False, "live": 0, "gets": 1}
