"""A refused subscribe or add says the server's reason (2026-12-04).

POD-07 made a subscribe to a page that isn't a podcast feed answer 422
"That address isn't a podcast feed…", but the Podcasts page's toast said
only "Subscribe failed": the reason never reached the person. The news
page's "add a feed" and "add a topic" dropped theirs the same way.

`refusalText(e, fallback)` (web/static/components.jsx) is what those
toasts say now: internet off says so; a 400/404/409/422 whose detail is a
plain sentence says that sentence; anything else (a validation list, a
technical message, a 5xx, no answer at all) is the fallback. Driven in
node with the dashboard's own Babel (jsx_interact_harness.js).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
NOT_A_FEED = ("That address isn't a podcast feed. Use the show's RSS feed address "
              "(the podcast's page usually links it as RSS), or search by the show's name.")

_SCRIPT = r"""
  const w = h.global('window');
  const err = (status, detail) => ({ status, message: 'HTTP ' + status, detail: { detail } });
  const say = (e) => w.podcastsFailText(e, 'Subscribe failed');
  return {
    not_a_feed: say(err(422, w.__NOT_A_FEED)),
    not_found: say(err(404, "no podcast found for 'zzz'")),
    refused_url: say(err(400, 'refusing this feed URL — it points at this house')),
    validation_list: say(err(422, [{ loc: ['body', 'keep_n'], msg: 'too big' }])),
    technical: say(err(400, 'KeyError: feed_url')),
    server_error: say(err(502, 'poll failed — see the server\'s log')),
    no_answer: say(new Error('Failed to fetch')),
    internet_off: say(err(409, w.INTERNET_OFF_MESSAGE)),
    internet_off_message: w.INTERNET_OFF_MESSAGE,
    news_feed: w.refusalText(err(422, 'that is not an RSS feed'), 'couldn’t add that feed'),
  };
"""

SCENARIOS = {
    "refusals": {
        "files": ["web/static/components.jsx", "web/static/podcasts.jsx"],
        "component": "(window.refusalText = refusalText, window.podcastsFailText = podcastsFailText,"
                     " window.INTERNET_OFF_MESSAGE = INTERNET_OFF_MESSAGE, () => null)",
        "setup": "window.__NOT_A_FEED = " + json.dumps(NOT_A_FEED) + ";",
        "script": _SCRIPT,
    },
}


@pytest.fixture(scope="module")
def said(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("refusals") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)["refusals"]
    assert "__harness_error" not in out, out
    return out


def test_a_refused_subscribe_says_the_servers_reason(said) -> None:
    assert said["not_a_feed"] == NOT_A_FEED
    assert said["not_found"] == "no podcast found for 'zzz'"
    assert said["refused_url"].startswith("refusing this feed URL")


@pytest.mark.parametrize("case", ["validation_list", "technical", "server_error", "no_answer"])
def test_anything_else_keeps_the_plain_fallback(said, case) -> None:
    assert said[case] == "Subscribe failed"


def test_internet_off_still_says_so(said) -> None:
    assert said["internet_off"] == said["internet_off_message"]


def test_the_news_adds_say_the_reason_too(said) -> None:
    assert said["news_feed"] == "that is not an RSS feed"
    news = (REPO_ROOT / "web" / "static" / "news.jsx").read_text(encoding="utf-8")
    assert "fire(refusalText(e, 'couldn’t add that feed'))" in news
    assert "fire(refusalText(e, 'couldn’t add topic'))" in news
