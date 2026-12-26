"""A signed-in admin on a browser that is nobody's: "add me", picking a name
and "this is a shared screen" just work there.

A real house: the admin, signed in on their phone's browser, typed their
name on Home's "Who's using this browser?" and was told the browser
couldn't prove which it was, so an admin should sign in. The ask route
looked only for a device key and never at the admin sign-in.

The rows are the four callers (admin or not, with or without a device
key) by the card's actions, plus what the shortcut must not reach. DB tests
are ``requires_db``; the card is driven by jsx_interact_harness.js.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from domovoi import chat_access
from domovoi.tests.auth_testkit import (
    HEADER,
    _db,  # noqa: F401 — fixture
    bearer,
    web_client,
)
from domovoi.tests.chat_devices import key_cookie
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_claim_approval import (
    RW,
    _ask,
    _drop_key,
    _house,
    _people,
    _reg,
    _sql,
    clean,  # noqa: F401 — fixture
)

REPO = Path(__file__).resolve().parents[2]
ME = "browser-me"


def _browser(token: str, device_id: str = ME):
    """A paired dashboard: the household token and its own id, as data.js
    sends them; the device key is its cookie."""
    return web_client(headers={**RW, HEADER: token, "X-Domovoi-Device-Id": device_id})


async def _lose_key(c) -> None:
    """The reported browser: its row has a key it no longer presents."""
    _drop_key(c)


async def _row(device_id: str = ME) -> Any:
    return (await _sql(
        "SELECT owner_person_id, device_key_hash, shared_screen, "
        "(SELECT name FROM people WHERE id = owner_person_id) FROM devices WHERE device_id = :d",
        d=device_id,
    )).first()


async def _count(table: str) -> int:
    return (await _sql(f"SELECT COUNT(*) FROM {table}")).scalar_one()


def _cookie_key(c) -> str | None:
    return key_cookie(c)


# ─── Admin, no device key: the reported case ─────────────────────────────


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["lost", "never"])
async def test_admin_without_a_key_adds_themself(_db, clean, how) -> None:
    await _people("Robin")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser", want=how == "lost")
        await _lose_key(p)
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "Sam"}, headers=bearer(admin))
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["status"] == "approved" and body["collected"] is True
        assert body["claim_key"] and body["device"]["owner_person_name"] == "Sam"
        owner, stored, _, name = await _row()
        assert name == "Sam"
        # The key is this browser's cookie now, and it proves it: the card
        # is gone (the row has its person) and nothing is waiting.
        assert chat_access.key_matches(stored, _cookie_key(p))
        again = await _reg(p, ME, platform="browser")
        assert again["device_key_ok"] is True and again["device_key_pending"] is None
        assert again["owner_person_name"] == "Sam"
        assert (await _sql("SELECT COUNT(*) FROM claim_requests WHERE status = 'pending'")).scalar_one() == 0
        assert "device_key" not in body


@requires_db
@pytest.mark.asyncio
async def test_admin_without_a_key_picks_a_name_and_marks_shared(_db, clean) -> None:
    ids = await _people("Robin")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _lose_key(p)
        r = await p.put(f"/api/devices/{ME}/person", json={"person_id": ids["Robin"]}, headers=bearer(admin))
        assert r.status_code == 200, r.text
        assert r.json()["claim_key"] and r.json()["owner_person_name"] == "Robin"
        assert chat_access.key_matches((await _row())[1], _cookie_key(p))
        linked = (await _sql(
            "SELECT status, answered_by_admin, collected_at = (SELECT owner_claimed_at FROM devices "
            "WHERE device_id = :d) FROM claim_requests", d=ME)).first()
        assert tuple(linked) == ("collected", True, True)
        r = await p.patch(f"/api/devices/{ME}/shared-screen", json={"shared_screen": True}, headers=bearer(admin))
        assert r.status_code == 200 and r.json()["shared_screen"] is True


@requires_db
@pytest.mark.asyncio
async def test_an_admins_add_settles_the_browsers_waiting_ask(_db, clean) -> None:
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        assert (await _ask(p, ME, kind="new_person", name="Sam")).status_code == 201   # waiting
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "Sam"}, headers=bearer(admin))
        assert r.status_code == 201, r.text
        assert (await _sql("SELECT status FROM claim_requests ORDER BY created_at")).scalars().all() == [
            "cancelled", "collected"]


@requires_db
@pytest.mark.asyncio
async def test_admin_add_me_with_a_taken_name_offers_that_person(_db, clean) -> None:
    ids = await _people("Sam")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _lose_key(p)
        before = (await _row())[1]
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "sam"}, headers=bearer(admin))
        assert r.status_code == 409 and r.json()["code"] == "person_exists"
        assert r.json()["people"][0]["id"] == ids["Sam"]
        # A refusal changes nothing.
        assert (await _row())[1] == before and await _count("people") == 1


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["add_me", "pick", "pick_with_key"])
async def test_an_approved_unread_ask_never_overrides_the_admin(_db, clean, how) -> None:
    """Security review of #298, Low 1: "Someone new: Sam" approved but not
    read, then the admin names the browser as somebody else."""
    ids = await _people("Alex")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        rid = (await _ask(p, ME, kind="new_person", name="Sam")).json()["id"]
        r = await p.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"}, headers=bearer(admin))
        assert r.status_code == 200, r.text
        if how != "pick_with_key":
            await _lose_key(p)
        if how == "add_me":
            r = await p.post(f"/api/devices/{ME}/claim-requests",
                             json={"kind": "new_person", "name": "Robin"}, headers=bearer(admin))
            want = "Robin"
        else:
            r = await p.put(f"/api/devices/{ME}/person", json={"person_id": ids["Alex"]}, headers=bearer(admin))
            want = "Alex"
        assert r.status_code in (200, 201), r.text
        status = (await _sql("SELECT status FROM claim_requests WHERE id = :i", i=rid)).scalar_one()
        assert status == "cancelled"
        # The dashboard after a reload: nothing to take up, and a read of
        # the old ask changes nothing.
        assert (await p.get(f"/api/devices/{ME}/claim-requests")).json() == []
        await p.get(f"/api/devices/{ME}/claim-requests/{rid}")
        assert (await _row())[3] == want
        assert (await p.get("/api/admin/claim-requests", headers=bearer(admin))).status_code == 200


@requires_db
@pytest.mark.asyncio
async def test_an_admins_remove_closes_an_approved_ask_and_shared_reads_as_admin(_db, clean) -> None:
    ids = await _people("Alex")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        rid = (await _ask(p, ME, kind="new_person", name="Sam")).json()["id"]
        await p.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"}, headers=bearer(admin))
        r = await p.put(f"/api/devices/{ME}/person", json={"person_id": None}, headers=bearer(admin))
        assert r.status_code == 200, r.text
        await p.get(f"/api/devices/{ME}/claim-requests/{rid}")
        assert (await _row())[0] is None
    admin2 = admin
    async with _browser(token, "browser-wall") as wall:
        await _reg(wall, "browser-wall", platform="browser")
        assert (await wall.patch("/api/devices/browser-wall/shared-screen", json={"shared_screen": True},
                                 headers=bearer(admin2))).status_code == 200
        for body in ({"kind": "new_person", "name": "Robin"}, {"person_id": ids["Alex"]}):
            r = await wall.post("/api/devices/browser-wall/claim-requests", json=body, headers=bearer(admin2))
            assert r.status_code == 409 and "An admin can" not in r.json()["detail"], r.text


def test_a_signed_in_admin_never_reads_ask_an_admin() -> None:
    from web.backend.api import claim_requests as cr

    for refusal in (cr._needs_admin("x"), cr._too_many(), cr._blocked_refusal("Robin"), cr._shared_screen(),
                    cr.ClaimRefused(409, {"detail": "another ask is waiting, or ask an admin.",
                                          "code": "claim_request_pending"})):
        out = cr._for_admin(refusal)
        said = out.body["detail"].lower()
        assert out.status_code == refusal.status_code and out.body["code"] == refusal.body["code"]
        for never in ("ask an admin", "an admin can", "sign in as admin"):
            assert never not in said, said


# ─── Admin, with a device key ────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_admin_with_a_key_adds_at_once_and_keeps_the_key(_db, clean) -> None:
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        key = _cookie_key(p)
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "Sam"}, headers=bearer(admin))
        assert r.status_code == 201 and r.json()["collected"] is True, r.text
        assert _cookie_key(p) == key and (await _row())[3] == "Sam"
        # Already theirs: said, not "sign in".
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "Alex"}, headers=bearer(admin))
        assert r.status_code == 409 and r.json()["code"] == "claim_not_needed"
        assert "Sam's already" in r.json()["detail"]


# ─── Not an admin ────────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_non_admin_with_a_key_asks_and_cannot_mark_shared(_db, clean) -> None:
    await _house()
    token = (await _sql("SELECT token FROM household_device_tokens")).scalar_one()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        r = await _ask(p, ME, kind="new_person", name="Sam")
        assert r.status_code == 201 and r.json()["status"] == "pending", r.text
        assert await _count("people") == 0 and (await _row())[0] is None
        r = await p.patch(f"/api/devices/{ME}/shared-screen", json={"shared_screen": True})
        assert r.status_code in (401, 403) and (await _row())[2] is False


@requires_db
@pytest.mark.asyncio
async def test_non_admin_without_a_key_gets_no_shortcut(_db, clean) -> None:
    ids = await _people("Robin")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _lose_key(p)
        before = (await _row())[1]
        for headers in ({}, {"Authorization": "Bearer not-a-session"}):
            r = await p.post(f"/api/devices/{ME}/claim-requests",
                             json={"kind": "new_person", "name": "Sam"}, headers=headers)
            assert r.status_code in (401, 403), r.text
        r = await _ask(p, ME, kind="new_person", name="Sam")
        assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
        detail = r.json()["detail"]
        assert "sign in as admin on this browser, then try again" in detail
        assert "People" not in detail
        r = await p.put(f"/api/devices/{ME}/person", json={"person_id": ids["Robin"]})
        assert r.status_code == 403 and r.json()["code"] == "device_key_missing"
        assert (await _row())[:2] == (None, before) and await _count("people") == 1


@requires_db
@pytest.mark.asyncio
async def test_the_admin_cookie_alone_is_not_the_shortcut(_db, clean) -> None:
    """CSRF: a cross-site page can make a browser send cookies, never a
    Bearer, and the write guard wants X-Requested-With besides."""
    from domovoi.tests.auth_testkit import claim_admin_with_cookie

    async with web_client() as c:
        admin, cookie = await claim_admin_with_cookie(c)
    token = (await _sql("SELECT token FROM household_device_tokens")).scalar_one()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _lose_key(p)
        from domovoi import admin_auth

        p.cookies.set(admin_auth.COOKIE_NAME, cookie)
        r = await _ask(p, ME, kind="new_person", name="Sam")
        assert r.status_code == 403 and await _count("people") == 0
    async with web_client(headers={"X-Domovoi-Device-Id": ME, **bearer(admin)}) as bare:
        r = await _ask(bare, ME, kind="new_person", name="Sam")
        assert r.status_code == 403 and await _count("people") == 0


@requires_db
@pytest.mark.asyncio
async def test_a_non_admin_key_replacement_still_needs_the_admins_yes(_db, clean) -> None:
    """The placing of a key moved into one function: the approval route
    still uses it, and only for an admin."""
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _lose_key(p)
        r = await _ask(p, ME, kind="device_key")
        rid, code = r.json()["id"], r.json()["match_code"]
        new = _cookie_key(p)
        r = await p.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
        assert r.status_code == 403
        r = await p.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code},
                         headers=bearer(admin))
        assert r.status_code == 200, r.text
        assert chat_access.key_matches((await _row())[1], new)


# ─── An admin on browser A, and browser B ────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_an_admin_session_on_one_browser_never_claims_another(_db, clean) -> None:
    ids = await _people("Robin")
    admin, token = await _house()
    async with _browser(token, "browser-a") as a, _browser(token, "browser-b") as b:
        await _reg(a, "browser-a", platform="browser")
        await _reg(b, "browser-b", platform="browser")
        key_b = (await _row("browser-b"))[1]
        # A's own cookie and key, B's id in the path (and in the header).
        for headers in (bearer(admin), {**bearer(admin), "X-Domovoi-Device-Id": "browser-b"},
                        {**bearer(admin), "X-Device-Id": "browser-b"}):
            r = await a.post("/api/devices/browser-b/claim-requests",
                             json={"kind": "new_person", "name": "Sam"}, headers=headers)
            assert r.status_code == 403, r.text
            assert "sign in as admin" not in r.json()["detail"].lower()
        r = await a.put("/api/devices/browser-b/person", json={"person_id": ids["Robin"]}, headers=bearer(admin))
        # People's own admin power (naming whose ANY device is) is unchanged,
        # and it gives nobody B's key.
        assert r.status_code == 200 and "device_key" not in r.headers.get("set-cookie", "")
        assert (await _row("browser-b"))[1] == key_b
        assert await _count("people") == 1


@requires_db
@pytest.mark.asyncio
async def test_the_shortcut_never_takes_somebody_elses_browser(_db, clean) -> None:
    ids = await _people("Robin", "Alex")
    admin, token = await _house()
    async with _browser(token) as p:
        await _reg(p, ME, platform="browser")
        await _sql("UPDATE devices SET owner_person_id = :p WHERE device_id = :d", p=ids["Robin"], d=ME)
        before = (await _row())[1]
        await _lose_key(p)
        for body in ({"kind": "new_person", "name": "Sam"}, {"person_id": ids["Alex"]}):
            r = await p.post(f"/api/devices/{ME}/claim-requests", json=body, headers=bearer(admin))
            assert r.status_code == 409 and r.json()["code"] == "claim_not_needed", r.text
            assert "Robin's" in r.json()["detail"]
        r = await p.put(f"/api/devices/{ME}/person", json={"person_id": ids["Alex"]}, headers=bearer(admin))
        assert r.status_code == 200
        assert (await _row())[1] == before and _cookie_key(p) is None


@requires_db
@pytest.mark.asyncio
async def test_an_app_row_is_never_given_a_key_it_would_not_keep(_db, clean) -> None:
    ids = await _people("Robin")
    admin, token = await _house()
    async with web_client(headers={**RW, HEADER: token, "X-Device-Id": "phone-old"}) as ph:
        await _reg(ph, "phone-old", platform="android", want=False)
        r = await ph.put("/api/devices/phone-old/person", json={"person_id": ids["Robin"]}, headers=bearer(admin))
        assert r.status_code == 200, r.text
        assert (await _row("phone-old"))[1] is None
        await ph.put("/api/devices/phone-old/person", json={"person_id": None}, headers=bearer(admin))
    async with web_client(headers={**RW, HEADER: token, "X-Device-Id": "phone-old"}) as ph:
        admin2 = (await ph.post("/api/auth/login", json={"password": _pw()})).json()["token"]
        r = await ph.post("/api/devices/phone-old/claim-requests",
                          json={"kind": "new_person", "name": "Sam"}, headers=bearer(admin2))
        assert r.status_code == 201, r.text
        assert r.json()["claim_key"] and (await _row("phone-old"))[1] is None


def _pw() -> str:
    from domovoi.tests.auth_testkit import STRONG_PW

    return STRONG_PW


@requires_db
@pytest.mark.asyncio
async def test_an_admin_is_never_told_to_sign_in(_db, clean) -> None:
    ids = await _people("Robin")
    admin, token = await _house()
    async with _browser(token) as p:
        # A browser that never registered here: said plainly.
        r = await p.post(f"/api/devices/{ME}/claim-requests",
                         json={"kind": "new_person", "name": "Sam"}, headers=bearer(admin))
        assert r.status_code == 404 and "hasn't registered" in r.json()["detail"]
    async with web_client(headers={**RW, HEADER: token}) as anon:
        # Nothing says which browser this is.
        for body in ({"kind": "new_person", "name": "Sam"}, {"person_id": ids["Robin"]}):
            r = await anon.post(f"/api/devices/{ME}/claim-requests", json=body, headers=bearer(admin))
            assert r.status_code in (403, 404), r.text
            assert "then try again" not in r.json()["detail"]
            assert "sign in as admin on" not in r.json()["detail"]


def test_apps_can_tell_a_house_where_an_admin_adds_themself() -> None:
    from domovoi.feature_flags import api_features

    assert "admin_adds_self" in api_features()


# ─── The card ────────────────────────────────────────────────────────────

_SETUP = r"""
var Card = ({ children }) => React.createElement('div', null, children);
var Button = ({ children, onClick, disabled }) =>
  React.createElement('button', { onClick, disabled }, children);
var StatusDot = () => null;
var useToast = () => [(m) => { window.toasts = (window.toasts || []).concat(m); }, null];
var useSharedScreen = () => false;
var apiFetch = (p, o) => apiPost(p, o && o.body ? JSON.parse(o.body) : null);
window.admin = %(admin)s;
Auth = { status: {}, subscribe: () => () => {}, isLoggedIn: () => window.admin,
         ensureLoggedIn: () => { window.admin = true; return Promise.resolve(); },
         perServerKey: (k) => k };
window.registered = 0;
DeviceIdentity = {
  id: () => 'browser-me', canRegister: () => true, owner: () => null,
  subscribeOwner: () => () => {}, remember: (r) => { window.remembered = r; },
  refresh: () => { window.registered += 1; return Promise.resolve({}); },
  setPerson: (id) => apiPut('/api/devices/browser-me/person', { person_id: id }),
};
"""

_APPROVED = {"id": "cr_1", "kind": "new_person", "person_id": 7, "status": "approved",
             "proposed_name": "Sam", "match_code": "1234",
             "device": {"owner_person_id": 7, "owner_person_name": "Sam"}}
_NEEDS = {"__error": {"status": 403, "message": "An admin can do it: sign in as admin on this browser.",
                      "detail": {"code": "claim_needs_admin"}}}


def _card(admin: bool, people: list, answer: Any, script: str) -> dict:
    return {
        "files": ["web/static/claim_approval.jsx"], "component": "WhoIsUsingCard",
        "setup": _SETUP % {"admin": "true" if admin else "false"},
        "api": {"GET /api/people": people, "POST /api/devices/browser-me/claim-requests": answer,
                "PUT /api/devices/browser-me/person": {"owner_person_id": 1}},
        "script": script,
    }


_ADD = """
  h.render();
  await h.settle(); h.rerender();
  if (!h.find({ type: 'input' })) await h.click({ text: 'someone new' });
  await h.settle(); h.rerender();
  await h.type({ type: 'input' }, 'Sam');
  await h.click({ type: 'button', text: 'add me' });
  await h.settle(); await h.settle(); h.rerender();
  return { text: h.text(), calls: h.calls, registered: h.global('window').registered,
           remembered: h.global('window').remembered || null };
"""

SCENARIOS = {
    "admin_add": _card(True, [{"id": 1, "name": "Robin"}], _APPROVED, _ADD),
    "admin_pick": _card(True, [{"id": 1, "name": "Robin"}], None, """
      h.render();
      await h.settle(); h.rerender();
      await h.click({ type: 'button', text: 'Robin' });
      await h.settle(); await h.settle(); h.rerender();
      return { calls: h.calls, registered: h.global('window').registered };
    """),
    "plain_add": _card(False, [{"id": 1, "name": "Robin"}], _NEEDS, _ADD),
    "plain_sign_in": _card(False, [{"id": 1, "name": "Robin"}], _NEEDS, """
      h.render();
      await h.settle(); h.rerender();
      await h.click({ text: 'someone new' });
      await h.settle();
      await h.type({ type: 'input' }, 'Sam');
      await h.click({ type: 'button', text: 'add me' });
      await h.settle(); await h.settle(); h.rerender();
      await h.click({ type: 'button', text: 'sign in as admin' });
      await h.settle(); await h.settle(); h.rerender();
      return { calls: h.calls, registered: h.global('window').registered };
    """),
    "empty_house": _card(True, [], None, """
      h.render();
      await h.settle(); h.rerender();
      return { text: h.text(), input: !!h.find({ type: 'input' }),
               someoneNew: !!h.find({ text: 'someone new' }) };
    """),
}


@pytest.fixture(scope="module")
def card(tmp_path_factory):
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX"
    spec = tmp_path_factory.mktemp("who-card") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    harness = Path(__file__).with_name("jsx_interact_harness.js")
    proc = subprocess.run([node, str(harness), str(REPO), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


def test_the_admins_add_me_registers_first_and_takes_the_answer(card) -> None:
    r = card["admin_add"]
    assert r["registered"] >= 1
    assert {"method": "POST", "path": "/api/devices/browser-me/claim-requests",
            "body": {"kind": "new_person", "name": "Sam"}} in r["calls"]
    assert r["remembered"]["owner_person_name"] == "Sam"
    assert "sign in as admin" not in " ".join(r["text"])


def test_the_admins_pick_registers_and_claims(card) -> None:
    r = card["admin_pick"]
    assert r["registered"] >= 1
    assert {"method": "PUT", "path": "/api/devices/browser-me/person", "body": {"person_id": 1}} in r["calls"]


def test_a_refused_add_me_keeps_the_way_to_sign_in_on_the_card(card) -> None:
    r = card["plain_add"]
    assert r["registered"] == 0
    assert "sign in as admin on this browser" in " ".join(r["text"])
    posts = [c for c in card["plain_sign_in"]["calls"] if c["method"] == "POST"]
    assert len(posts) == 2, card["plain_sign_in"]          # asked again after signing in
    assert card["plain_sign_in"]["registered"] >= 1


def test_a_house_with_nobody_opens_the_name_box(card) -> None:
    r = card["empty_house"]
    assert r["input"] is True and r["someoneNew"] is False
