"""Home's Announce (and the Rooms page's Broadcast) confirm before sending
(HOME-01).

Typing words and pressing send (or Enter) used to speak them in every room
at once. Now it reads the announcement back first, worded as typed chat's
read-back ("Here's the announcement: X. Should I send it to every room?"),
with Send and Cancel: focus moves to Send, Escape cancels, and only Send
posts /api/satellites/announce-all.

Drives the real ``Broadcast`` from web/static/satellites.jsx through
``jsx_interact_harness.js``; no DB, needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
INTERACT = Path(__file__).with_name("jsx_interact_harness.js")
FILES = ["web/static/components.jsx", "web/static/satellite_media.jsx", "web/static/satellites.jsx"]
ANNOUNCE = "/api/satellites/announce-all"
READ_BACK = "Here's the announcement: Dinner is ready. Should I send it to every room?"

BOX = "{ type: 'input' }"
SEND = "(e) => e.type === 'button' && /^Send$/.test(e.text || '')"
CANCEL = "(e) => e.type === 'button' && /^Cancel$/.test(e.text || '')"
DIALOG = "(e) => e.props && e.props.role === 'alertdialog'"
SNAP = (
    "const snap = () => ({ texts: h.text().map(String),"
    " posts: h.calls.filter((c) => c.method === 'POST').map((c) => [c.path, c.body]),"
    f" dialog: !!h.find({DIALOG}), focused: h.focused().map((f) => f.text || f.type) }});"
)


def _scenario(compact: bool, script: str) -> dict:
    return {
        "files": FILES,
        "component": f"(() => Broadcast({{ onlineCount: 2, fire: window.__rec('fire'), compact: {str(compact).lower()} }}))",
        "api": {f"POST {ANNOUNCE}": {"announced_to": ["kitchen", "office"]}},
        "setup": "window.__rec = (n) => (...a) => { (window.__fired = window.__fired || []).push([n, ...a]); };",
        "refs": True,
        "script": SNAP + f"h.render(); await h.type({BOX}, 'Dinner  is ready');" + script,
    }


SCENARIOS = {
    # Enter opens the read-back; nothing is sent; focus is on Send.
    # Focus moves only once the key event is over (a browser's Enter
    # activation pressed a Send focused inside it): not yet right after it.
    # "during" is read synchronously, before the event loop turns: h.key()
    # settles (setImmediate x4), and on a slow CI runner the dialog's
    # setTimeout(0) focus fired inside that wait, so "during" saw Send
    # focused (#128 CI, pytest 1/6). The handler is called and the tree
    # re-rendered with no await in between, which is the "inside the key
    # event" the browser sees.
    "enter": _scenario(True, f"const box = h.find({BOX});"
                             " box.props.onKeyDown({ key: 'Enter', preventDefault: () => {} });"
                             " h.rerender(); const during = snap();"
                             " await new Promise((r) => setTimeout(r, 20)); await h.settle(); h.rerender();"
                             " return { ...snap(), during };"),
    # Escape in the read-back cancels; nothing is sent.
    "escape": _scenario(True, f"await h.key({BOX}, 'Enter'); await h.key({DIALOG}, 'Escape'); return snap();"),
    "cancel": _scenario(True, "await h.click((e) => e.type === 'button' && e.props['aria-label'] === 'announce in every room');"
                              f" await h.click({CANCEL}); return snap();"),
    # Send in the read-back sends the words, once.
    "send": _scenario(True, f"await h.key({BOX}, 'Enter'); await h.click({SEND}); await h.settle(); return snap();"),
    # The Rooms page's full Broadcast asks the same way.
    # The core answers once every room has been sent the speech (a few
    # seconds of text-to-speech): the read-back is gone and the box empty
    # while that POST is still out, and the toast comes when it answers.
    "slow": {**_scenario(True, f"await h.key({BOX}, 'Enter'); await h.settle(); h.rerender();"
                               # Not h.click: that waits for the handler, which waits for the core.
                               f" const sent = h.find({SEND}).props.onClick({{}}); await h.settle(); h.rerender();"
                               f" const out = {{ ...snap(), box: h.find({BOX}).props.value, fired: (h.global('window').__fired || []).slice() }};"
                               " h.global('window').__release(); await sent; await h.settle(); h.rerender();"
                               " return { pending: out, after: { ...snap(), fired: h.global('window').__fired || [] } };"),
             "setup": "window.__rec = (n) => (...a) => { (window.__fired = window.__fired || []).push([n, ...a]); };"
                      " const __post = apiPost;"
                      " apiPost = (p, b) => { const out = __post(p, b);"
                      " return new Promise((r) => { window.__release = () => r(out); }); };"},
    # A refused send still says so, and the words come back to send again.
    "fails": {**_scenario(True, f"await h.key({BOX}, 'Enter'); await h.click({SEND}); await h.settle(); h.rerender();"
                                f" return {{ ...snap(), box: h.find({BOX}).props.value, fired: h.global('window').__fired || [] }};"),
              "api": {f"POST {ANNOUNCE}": {"__error": {"status": 503, "message": "no rooms connected"}}},
              "setup": "window.__rec = (n) => (...a) => { (window.__fired = window.__fired || []).push([n, ...a]); };"
                       " var reportMutationFailure = (fire, verb, e) => fire(`${verb} failed: ${e.message}`);"},
    "full": _scenario(False, "await h.click((e) => e.type === 'button' && /broadcast/.test(e.text || ''));"
                             " const before = snap(); await h.click(" + SEND + "); await h.settle();"
                             " return { before, after: snap() };"),
}


@pytest.fixture(scope="module")
def driven() -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    proc = subprocess.run(
        [node, str(INTERACT), str(REPO_ROOT), json.dumps(SCENARIOS)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if "__harness_error" in v}
    assert not broken, broken
    return out


def test_enter_reads_it_back_and_sends_nothing(driven) -> None:
    e = driven["enter"]
    assert e["posts"] == []
    assert e["dialog"] is True
    assert READ_BACK in e["texts"], e["texts"]
    assert e["focused"] and "Send" in e["focused"][-1]
    # Not inside the key event that opened it (HOME-01 on a real browser).
    assert not (e["during"]["focused"] and "Send" in e["during"]["focused"][-1]), e["during"]["focused"]


def test_enter_in_the_box_stops_the_browsers_own_enter() -> None:
    """In a browser the Enter that opened the read-back went on to press
    the Send it had just focused: "supper in five" + Enter spoke in every
    room (Testing's web board, 2026-12-04). The box stops Enter's default
    action, in both forms."""
    src = (REPO_ROOT / "web" / "static" / "satellites.jsx").read_text(encoding="utf-8")
    handler = src[src.index("const askOnEnter = (e) => {"):]
    handler = handler[:handler.index("};") + 2]
    assert "e.preventDefault()" in handler and "ask();" in handler
    assert src.count("onKeyDown={askOnEnter}") == 2
    assert "onKeyDown={e => { if (e.key === 'Enter') ask(); }}" not in src


def test_escape_and_cancel_send_nothing(driven) -> None:
    for name in ("escape", "cancel"):
        s = driven[name]
        assert s["posts"] == [] and s["dialog"] is False, name
        assert READ_BACK not in s["texts"], name


def test_send_sends_the_words_once(driven) -> None:
    s = driven["send"]
    assert s["posts"] == [[ANNOUNCE, {"message": "Dinner  is ready"}]]
    assert s["dialog"] is False


def test_the_rooms_page_broadcast_asks_too(driven) -> None:
    f = driven["full"]
    assert f["before"]["posts"] == [] and READ_BACK in f["before"]["texts"]
    assert f["after"]["posts"] == [[ANNOUNCE, {"message": "Dinner  is ready"}]]


def test_send_closes_the_read_back_before_the_core_answers(driven) -> None:
    """HOME-01 (Testing, 2026-12-05): after Send the read-back stayed up
    with Send busy for about 4 s, until the core had sent the speech to
    every room. It closes, and the box clears, when Send is pressed."""
    s = driven["slow"]
    p = s["pending"]
    assert p["posts"] == [[ANNOUNCE, {"message": "Dinner  is ready"}]]
    assert p["dialog"] is False and READ_BACK not in p["texts"]
    assert p["box"] == ""
    assert p["fired"] == []
    assert ["fire", "broadcasted to 2 rooms"] in s["after"]["fired"], s["after"]["fired"]


def test_a_failed_send_is_shown_and_the_words_come_back(driven) -> None:
    s = driven["fails"]
    assert s["posts"] == [[ANNOUNCE, {"message": "Dinner  is ready"}]]
    assert s["dialog"] is False
    assert ["fire", "broadcast failed: no rooms connected"] in s["fired"], s["fired"]
    assert s["box"] == "Dinner  is ready"
