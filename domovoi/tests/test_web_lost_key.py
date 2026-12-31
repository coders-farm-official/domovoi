"""The "This browser lost its key" notice (web/static/claim_approval.jsx),
and Health's old answers (web/static/health.jsx).

* the warning that someone asked for this browser's key never shows for the
  browser's own ask, though the house tells every page before the asker has
  its answer (this tab's ask, or another tab's);
* a refused "ask" says why and the notice stays;
* the waiting notice says what happens next, the code and the time left, has
  the admin's way to the approval, and comes back after a reload;
* a browser without its key is offered no "no" that couldn't work;
* Health says an answer is old, and since when.

Driven through domovoi/tests/jsx_interact_harness.js. No DB, never
``requires_db``; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_settings_health import (
    API_GREEN,
    COMPONENTS,
    CONTAINERS,
    GREEN,
    HEALTH,
    HEALTH_OK,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
CLAIM = "web/static/claim_approval.jsx"

_SETUP = r"""
var __ev = null, __sent = [], __mine = [], __store = {}, __release = null;
var __askErr = null, __noErr = null, __codeErr = null, __closed = null, __hold = false;
var __fail = null;   // {method, message, status?, authCancelled?}: that method is refused
var __admin = false, __kp = { reason: 'lost', person_id: null, person_name: null, via: ['admin'], request: null };
useStateEvents = (types, fn) => { if (types.includes('device_key_replace_requested')) __ev = fn; };
var __realTimeout = setTimeout;
// Only the short wait for an ask on its way runs; polls never do.
setTimeout = (fn, ms) => (ms === 250 ? __realTimeout(fn, 2) : 0);
clearTimeout = () => {};
localStorage = { getItem: (k) => (k in __store ? __store[k] : null), setItem: (k, v) => { __store[k] = String(v); },
                 removeItem: (k) => { delete __store[k]; }, key: () => null, length: 0 };
Auth = { status: {}, subscribe: () => () => {}, isLoggedIn: () => __admin, headers: () => ({}) };
DeviceIdentity = { id: () => 'dev-1', owner: () => null, keyPending: () => __kp, subscribeKeyPending: () => () => {},
                   subscribeOwner: () => () => {}, canRegister: () => false, refresh: () => Promise.resolve(null),
                   register: () => Promise.resolve(null) };
apiGet = (p) => {
  if (p.startsWith('/api/devices/') && p.includes('/claim-requests/')) {
    return __mine.includes(p.split('/').pop()) ? Promise.resolve({ status: 'pending' })
      : Promise.reject(Object.assign(new Error('not found'), { status: 404 }));
  }
  return Promise.resolve(null);
};
var apiFetch = (p, o) => {
  __sent.push([o.method, p, o.body || null]);
  if (__fail && o.method === __fail.method) {
    return Promise.reject(Object.assign(new Error(__fail.message), __fail));
  }
  if (__codeErr && p.endsWith('/answer')) {
    return Promise.reject(Object.assign(new Error(__codeErr),
                                        { status: 403, detail: { code: __closed || 'claim_code_mismatch' } }));
  }
  if (__noErr && p.endsWith('/answer')) return Promise.reject(Object.assign(new Error(__noErr), { status: 500 }));
  if (__askErr) {
    return Promise.reject(Object.assign(new Error(__askErr), { status: 429, detail: { code: 'too_many_requests' } }));
  }
  const answer = { id: 'cr_mine', status: 'pending', match_code: '1234', expires_in: 300 };
  if (!__hold) { __mine.push('cr_mine'); return Promise.resolve(answer); }
  return new Promise((done) => { __release = () => { __mine.push('cr_mine'); done(answer); }; });
};
var ToastNotice = ({ text, detail, actions = [], onDismiss }) => React.createElement('div', { 'data-notice': text },
  React.createElement('p', null, detail || ''),
  ...actions.map((a) => React.createElement('button', { key: a.label, onClick: a.onClick }, a.label)),
  onDismiss ? React.createElement('button', { onClick: onDismiss }, 'put away') : null);
"""

_HEAD = r"""
  const g = (n) => h.global(n);
  const set = (code) => g('__setter')(code);
  const notices = () => h.findAll((e) => e.props && e.props['data-notice']).map((e) => e.props['data-notice']);
  const details = () => h.findAll((e) => e.type === 'p').map((e) => e.text);
  const buttons = () => h.findAll((e) => e.type === 'button').map((e) => e.text);
  const later = async (ms = 30) => { await new Promise((r) => setTimeout(r, ms)); await h.settle(); h.rerender(); };
  const ev = (rid) => g('__ev')({ type: 'device_key_replace_requested', device_id: 'dev-1', request_id: rid });
  h.render(); await later();
"""


def _sc(script: str, setup: str = "") -> dict:
    return {"files": [CLAIM], "component": "ClaimApprovalHost",
            "setup": _SETUP + "\nvar __setter = (c) => eval(c);\n" + setup, "script": _HEAD + script}


def _panel_setup() -> str:
    return ("var __down = false, __h = " + json.dumps(HEALTH_OK) + ";\n"
            "var __uo = useApiObject;\n"
            "useApiObject = (p, o) => (p === '/api/health'\n"
            "  ? { data: __h, loading: false, error: __down ? new Error('gone') : null,\n"
            "      refresh: () => Promise.resolve() } : __uo(p, o));\n"
            "var __setter = (c) => eval(c);\n")


SCENARIOS = {
    # This tab's own ask: the event comes before the answer does.
    "own_ask": _sc(r"""
      set('__hold = true');
      const asked = h.find({ type: 'button', text: 'ask' }).props.onClick();
      const heard = ev('cr_mine');
      await later();
      const during = notices();
      g('__release')();
      await asked; await heard; await later();
      const after = notices();
      await ev('cr_other'); await later();
      return { during, after, foreign: notices(), buttons: buttons() };
    """),
    # Another tab of this browser is asking: its mark says so.
    "other_tab": _sc(r"""
      set("__store['domovoi-key-asking'] = String(Date.now())");
      const heard = ev('cr_tab');
      await later();
      set("__mine.push('cr_tab'); delete __store['domovoi-key-asking']");
      await heard; await later();
      return { notices: notices() };
    """),
    "refused": _sc(r"""
      set("__askErr = 'too many asks from this phone or browser: wait 10 minutes and try again, or ask an admin'");
      await h.click({ type: 'button', text: 'ask' });
      return { notices: notices(), details: details(), buttons: buttons() };
    """),
    "waiting": _sc(r"""
      await h.click({ type: 'button', text: 'ask' });
      return { notices: notices(), details: details(), buttons: buttons() };
    """),
    "reload_admin": _sc(r"""
      const before = { notices: notices(), details: details(), buttons: buttons() };
      const untouched = g('__sent').length;
      await h.click({ type: 'button', text: 'yes, this is me' });
      return { before, untouched, sent: g('__sent') };
    """, setup="__admin = true; __kp = { reason: 'lost', via: ['admin'], request: "
               "{ id: 'cr_back', status: 'pending', match_code: '9876', expires_in: 200 } };"),
    "lost_and_asked_about": _sc(r"""
      await ev('cr_other'); await later();
      return { notices: notices(), buttons: buttons() };
    """),
    # A "no" that didn't get through: said, and the warning stays.
    "no_failed": _sc(r"""
      set("__noErr = 'the server is busy'");
      await ev('cr_other'); await later();
      await h.click({ type: 'button', text: 'no, keep mine' });
      return { notices: notices(), details: details(), sent: g('__sent') };
    """, setup="__kp = null;"),
    # A wrong typed code on the card: said there, and sent once.
    "wrong_code": _sc(r"""
      set('__hold = false');
      g('window').prompt = () => '0000';
      await later();
      await h.click({ type: 'button', text: 'yes' });
      return { notices: notices(), details: details(), sent: g('__sent').length };
    """, setup="__admin = true; __kp = null; __codeErr = \"that code isn't right (4 tries left)\";\n"
               "apiGet = (p) => Promise.resolve(p === '/api/admin/claim-requests' ? { requests: [{ id: 'cr_c',"
               " kind: 'device_key', asker_device_id: 'dev-9', asker_name: 'Kitchen', asker_kind: 'browser',"
               " expires_at: '2999-01-01T00:00:00Z' }] } : null);"),
    # The fifth wrong code: the card goes, and says why.
    "fifth_code": _sc(r"""
      g('window').prompt = () => '0000';
      await later();
      await h.click({ type: 'button', text: 'yes' });
      return { notices: notices() };
    """, setup="__admin = true; __kp = null; __closed = 'claim_request_closed';\n"
               "__codeErr = 'that was the fifth wrong code, so this request is closed';\n"
               "apiGet = (p) => Promise.resolve(p === '/api/admin/claim-requests' ? { requests: [{ id: 'cr_c',"
               " kind: 'device_key', asker_device_id: 'dev-9', asker_name: 'Kitchen', asker_kind: 'browser',"
               " expires_at: '2999-01-01T00:00:00Z' }] } : null);"),
    # The popup card's answer never arrived, or the server failed.
    **{name: _sc(r"""
      await later();
      await h.click({ type: 'button', text: 'yes' });
      return { notices: notices(), details: details(), buttons: buttons() };
    """, setup="__admin = true; __kp = null; __fail = " + json.dumps(fail) + ";\n"
               "apiGet = (p) => Promise.resolve(p === '/api/admin/claim-requests' ? { requests: [{ id: 'cr_c',"
               " kind: 'claim', asker_device_id: 'dev-9', asker_name: 'Kitchen', asker_kind: 'browser',"
               " expires_at: '2999-01-01T00:00:00Z' }] } : null);")
       for name, fail in {
           "answer_unreached": {"method": "POST", "message": "Failed to fetch"},
           "answer_500": {"method": "POST", "message": "500 Internal Server Error: ", "status": 500},
           "answer_cancelled": {"method": "POST", "message": "403", "status": 403, "authCancelled": True},
           "answer_refused": {"method": "POST", "message": "only that person's own devices can answer",
                              "status": 403},
       }.items()},
    "ask_unreached": _sc(r"""
      set("__fail = { method: 'POST', message: 'Failed to fetch' }");
      await h.click({ type: 'button', text: 'ask' });
      return { notices: notices(), details: details(), buttons: buttons() };
    """),
    "cancel_unreached": _sc(r"""
      await h.click({ type: 'button', text: 'ask' });
      set("__fail = { method: 'DELETE', message: 'Failed to fetch' }");
      await h.click({ type: 'button', text: 'cancel' }); await later();
      return { notices: notices(), details: details(), buttons: buttons() };
    """),
    # Pressing again drops the old failure before the new answer.
    "cancel_again": _sc(r"""
      await h.click({ type: 'button', text: 'ask' });
      set("__fail = { method: 'DELETE', message: 'Failed to fetch' }");
      await h.click({ type: 'button', text: 'cancel' }); await later();
      set('__fail = null; __hold = true');
      const again = h.find({ type: 'button', text: 'cancel' }).props.onClick();
      await later();
      const during = { notices: notices(), details: details() };
      g('__release')(); await again;
      return during;
    """),
    "cancel_done": _sc(r"""
      await h.click({ type: 'button', text: 'ask' });
      await h.click({ type: 'button', text: 'cancel' }); await later();
      return { notices: notices(), sent: g('__sent').map((s) => s[0]) };
    """),
    # "yes, this is me" from a browser that lost the ask's key
    # (claim_code_needed): the reason and the code stay, nothing is read again.
    "code_needed": _sc(r"""
      await h.click({ type: 'button', text: 'yes, this is me' });
      await later();
      return { notices: notices(), details: details(), buttons: buttons() };
    """, setup="__admin = true; __closed = 'claim_code_needed';\n"
               "__codeErr = 'this browser no longer holds the key it asked with';\n"
               "__kp = { reason: 'lost', via: ['admin'], request: "
               "{ id: 'cr_back', status: 'pending', match_code: '9876', expires_in: 200 } };"),
    # claim_code_needed with the key still held (the device id changed).
    "code_needed_key_held": _sc(r"""
      await h.click({ type: 'button', text: 'yes, this is me' });
      await later();
      return { notices: notices(), details: details() };
    """, setup="__admin = true; __closed = 'claim_code_needed'; __mine = ['cr_back'];\n"
               "__codeErr = 'type the 4-digit code under Settings';\n"
               "__kp = { reason: 'lost', via: ['admin'], request: "
               "{ id: 'cr_back', status: 'pending', match_code: '9876', expires_in: 200 } };"),
    # The poll finds the same by itself.
    "poll_lost_key": _sc(r"""
      g('window').ClaimAsk.nudge('cr_back');
      await later();
      return { notices: notices(), details: details(), buttons: buttons() };
    """, setup="__kp = { reason: 'lost', via: ['admin'], request: "
               "{ id: 'cr_back', status: 'pending', match_code: '9876', expires_in: 200 } };"),
    # A double press asks once.
    "double_press": _sc(r"""
      set('__hold = true');
      const press = h.find({ type: 'button', text: 'ask' }).props.onClick;
      const first = press();
      await press();
      const sent = g('__sent').length;
      g('__release')();
      await first; await later();
      return { sent };
    """),
    # The approvals, for someone not signed in: not "nothing waiting".
    "card_signed_out": {
        "files": [CLAIM], "component": "ClaimAdminCard",
        "setup": "apiGet = () => Promise.reject(Object.assign(new Error('401'), { status: 401 }));\n"
                 "var Card = ({ children }) => children; var Button = ({ children }) => children;",
        "script": r"""
          h.render(); await h.settle(); h.rerender();
          return h.text().join(' ');
        """,
    },
    # The approvals card: one press for this browser's own ask, the code for any other.
    "card_self": {
        "files": [CLAIM], "component": "ClaimAdminCard",
        "setup": "var __posted = [];\n"
                 "var mk = (id, own) => ({ id, kind: 'device_key', this_browser: own, asker_name: id,"
                 " asker_kind: 'browser', replaces_key: true });\n"
                 "apiGet = (p) => Promise.resolve(p === '/api/admin/claim-requests'"
                 " ? { requests: [mk('cr_own', true), mk('cr_other', false)], blocks: [] } : { on: false });\n"
                 "apiPost = (p, b) => { __posted.push([p, b]); return Promise.resolve({}); };\n"
                 "var Card = ({ children }) => children; var Pill = ({ children }) => children;\n"
                 "var Button = ({ children, onClick }) => React.createElement('button', { onClick }, children);",
        "script": r"""
          h.global('window').prompt = () => '4321';
          h.render(); await h.settle(); h.rerender();
          const labels = h.findAll({ type: 'button' }).map((e) => e.text);
          await h.click({ type: 'button', text: 'yes, this is me' });
          await h.click((e) => e.type === 'button' && e.text === 'yes');
          return { labels, posted: h.global('__posted') };
        """,
    },
    "health_old": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": API_GREEN, "setup": _panel_setup(),
        "script": r"""
          const cls = (e) => String((e && e.props && e.props.className) || '').split(' ');
          const rows = () => Object.fromEntries(h.findAll((e) => cls(e).includes('health-row'))
            .map((e) => [e.props['data-check'], e.props['data-tone']]));
          h.render(); await h.settle(); h.rerender();
          const fresh = rows();
          h.global('__setter')('__down = true');
          h.rerender();
          return { fresh, old: rows(), text: h.text().join(' ') };
        """,
    },
    "old_checks": {
        "files": [COMPONENTS, HEALTH], "component": "(() => null)",
        "setup": "window.__CASE = " + json.dumps({**GREEN, "oldSince": 1_700_000_000_000}) + ";",
        "script": r"""
          h.render();
          const w = h.global('window');
          return w.healthChecks(w.__CASE).filter((c) => c.part === 'server').map((c) => [c.key, c.tone, c.text]);
        """,
    },
}


@pytest.fixture(scope="module")
def ran(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is needed for the dashboard tests"
    spec = tmp_path_factory.mktemp("lost-key") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"], capture_output=True, text=True,
                          encoding="utf-8", timeout=300)
    assert proc.returncode == 0, proc.stderr[-4000:]
    out = json.loads(proc.stdout)
    for name, got in out.items():
        assert not (isinstance(got, dict) and "__harness_error" in got), (name, got["__harness_error"])
    return out


_WARNING = "Someone else asked for a new key for this browser."
_LOST = "This browser lost its key, so its private chats are hidden here."


def test_the_browsers_own_ask_never_warns(ran) -> None:
    got = ran["own_ask"]
    assert _WARNING not in got["during"] and _WARNING not in got["after"]
    assert _WARNING in got["foreign"]                  # someone else's still does
    assert _WARNING not in ran["other_tab"]["notices"]


def test_a_refused_ask_says_why_and_stays(ran) -> None:
    got = ran["refused"]
    assert _LOST in got["notices"] and "ask" in got["buttons"]
    assert any(d.startswith("Too many asks from this phone or browser: wait 10 minutes") for d in got["details"])


def test_the_waiting_notice_says_what_happens_next(ran) -> None:
    got = ran["waiting"]
    assert "Waiting for a yes · code 1234 · about 5 min left" in got["notices"]
    assert any("An admin says yes and types this code" in d for d in got["details"])
    assert "yes, this is me" not in got["buttons"] and "cancel" in got["buttons"]


def test_it_comes_back_after_a_reload_with_the_admins_one_press_yes(ran) -> None:
    got = ran["reload_admin"]
    assert "Waiting for a yes · code 9876 · about 4 min left" in got["before"]["notices"]
    assert _LOST not in got["before"]["notices"]
    assert got["before"]["buttons"].index("yes, this is me") < got["before"]["buttons"].index("cancel")
    assert got["untouched"] == 0                       # nothing is sent by itself
    [(method, path, body)] = got["sent"]
    assert (method, path) == ("POST", "/api/claim-requests/cr_back/answer")
    assert json.loads(body) == {"answer": "yes"}       # no code, and no claim to be anyone


def test_no_refusal_that_couldnt_work(ran) -> None:
    got = ran["lost_and_asked_about"]
    assert _WARNING in got["notices"]
    assert "no, keep mine" not in got["buttons"] and "say no" not in got["buttons"]
    assert "dismiss" in got["buttons"]


def test_a_no_that_failed_is_said_and_stays(ran) -> None:
    got = ran["no_failed"]
    assert _WARNING in got["notices"] and "The house had a problem. Try again." in got["details"]
    assert [s[1] for s in got["sent"]] == ["/api/claim-requests/cr_other/answer"]


def test_a_wrong_code_is_said_on_the_card(ran) -> None:
    got = ran["wrong_code"]
    assert "That code isn't right (4 tries left)" in got["details"]
    assert any(n.startswith("Kitchen (browser)") for n in got["notices"]) and got["sent"] == 1


@pytest.mark.parametrize("case,said", [
    ("answer_unreached", "The house didn’t answer. Try again."),
    ("answer_500", "The house had a problem. Try again."),
])
def test_an_answer_that_didnt_get_through_is_said_and_the_card_stays(ran, case: str, said: str) -> None:
    got = ran[case]
    assert any(n.startswith("A browser wants to be") for n in got["notices"])
    assert said in got["details"] and "yes" in got["buttons"]


def test_a_closed_sign_in_keeps_the_card_without_a_word(ran) -> None:
    got = ran["answer_cancelled"]
    assert any(n.startswith("A browser wants to be") for n in got["notices"])
    assert "403" not in got["details"]


def test_a_refusal_that_takes_the_card_says_why(ran) -> None:
    got = ran["answer_refused"]
    assert got["notices"] == ["Only that person's own devices can answer"]


def test_an_ask_that_didnt_get_through_says_so(ran) -> None:
    got = ran["ask_unreached"]
    assert _LOST in got["notices"] and "ask" in got["buttons"]
    assert "The house didn’t answer. Try again." in got["details"]


def test_a_cancel_that_didnt_get_through_keeps_the_card(ran) -> None:
    got = ran["cancel_unreached"]
    assert any(n.startswith("Waiting for a yes · code 1234") for n in got["notices"])
    assert "The house didn’t answer. Try again." in got["details"] and "cancel" in got["buttons"]
    again = ran["cancel_again"]                        # the card while the new press is on its way
    assert any(n.startswith("Waiting for a yes") for n in again["notices"])
    assert not any("didn’t answer" in d for d in again["details"])
    done = ran["cancel_done"]
    assert done["sent"] == ["POST", "DELETE"]
    assert not any(n.startswith("Waiting for a yes") for n in done["notices"])


def test_the_fifth_wrong_code_is_said(ran) -> None:
    assert "That was the fifth wrong code, so this request is closed" in ran["fifth_code"]["notices"]


@pytest.mark.parametrize("case", ["code_needed", "poll_lost_key"])
def test_a_lost_ask_key_says_to_wait_and_offers_nothing_dead(ran, case: str) -> None:
    got = ran[case]
    assert "This browser no longer has the key it asked with · about 4 min left" in got["notices"]
    assert not any("No answer" in n or "9876" in n for n in got["notices"])
    assert "Wait for this to run out, then press ask again." in got["details"]
    assert "yes, this is me" not in got["buttons"] and "cancel" not in got["buttons"]


def test_code_needed_with_the_key_still_held_keeps_the_reason_and_the_code(ran) -> None:
    got = ran["code_needed_key_held"]
    assert "Waiting for a yes · code 9876 · about 4 min left" in got["notices"]
    assert "Type the 4-digit code under Settings" in got["details"]


def test_a_double_press_asks_once(ran) -> None:
    assert ran["double_press"]["sent"] == 1


def test_signed_out_is_not_nothing_waiting(ran) -> None:
    assert "Sign in as admin to see what is waiting." in ran["card_signed_out"]
    assert "Nothing waiting" not in ran["card_signed_out"]


def test_the_card_asks_a_code_only_for_another_browsers_ask(ran) -> None:
    got = ran["card_self"]
    assert got["labels"][:4] == ["yes, this is me", "cancel", "yes", "no"]
    assert got["posted"] == [["/api/claim-requests/cr_own/answer", {"answer": "yes"}],
                             ["/api/claim-requests/cr_other/answer", {"answer": "yes", "code": "4321"}]]


def test_health_says_an_answer_is_old(ran) -> None:
    got = ran["health_old"]
    assert got["fresh"]["core"] == "ok" and "old-answer" not in got["fresh"]
    assert got["old"]["old-answer"] == "warn" and got["old"]["core"] == "idle"
    assert "no fresh answer since" in got["text"]
    rows = {k: (tone, text) for k, tone, text in ran["old_checks"]}
    assert rows["db"][0] == "idle" and rows["db"][1].startswith("old answer from ")
    assert rows["old-answer"][0] == "warn"
