"""Claim approval (1.5.0, design-notes CLAIM-APPROVAL.md).

* "This is me" on a second device: the claim route's coded 403, the ask,
  the approvers' list and answer, the collection that mints the claim key
  once, cancel, the rate limit, the block, expiry, the admin's routes, and
  ids-only realtime events;
* first and lost device keys (review round 7, R7-CHAT-1): no first key
  from the household token alone for a row with a person or chats, the
  keyless "same person again" refused, recovery under the same id;
* a private chat belongs to the device AND the person it was made under
  (owner decision): unclaim hides, re-claim brings back, nothing deleted;
* "Who's using this?" → "Someone new" (``kind: "new_person"``);
* the admin's move of an old id's chats to a device's new id.

DB-backed (``requires_db``, a lane with V090 applied).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from domovoi import chat_access
from domovoi.db.session import engine
from domovoi.tests.auth_testkit import (
    HEADER,
    _db,  # noqa: F401 — fixture
    bearer,
    claim_admin,
    db_device_token,
    web_client,
)
from domovoi.tests.chat_devices import drop_key_cookie, key_cookie
from domovoi.tests.conftest import requires_db
from web.backend.api import claim_requests as cr
from web.backend.main import app as web_app

REPO = Path(__file__).resolve().parents[2]
MIGRATION = REPO / "domovoi" / "db" / "migrations" / "V090__claim_requests.sql"
KEY_HEADER = chat_access.DEVICE_KEY_HEADER
RW = {"X-Requested-With": "t"}


# ─── no database ─────────────────────────────────────────────────────────


def test_the_migration_shape() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS claim_requests" in sql
    assert "CREATE TABLE IF NOT EXISTS claim_blocks" in sql
    assert "CREATE TABLE IF NOT EXISTS device_moves" in sql
    assert "ALTER TABLE chat_threads ADD COLUMN IF NOT EXISTS owner_person_id BIGINT;" in sql
    assert "uq_claim_requests_pending" in sql and "WHERE status = 'pending'" in sql
    for status in ("pending", "approved", "denied", "expired", "cancelled", "collected"):
        assert f"'{status}'" in sql
    # Round 7 final R7F-CLAIMS-2: every key that exists at the update is in
    # use from it, never "idle" because nothing stamped it yet.
    assert ("UPDATE devices SET device_key_used_at = now()\n"
            " WHERE device_key_hash IS NOT NULL AND device_key_used_at IS NULL;") in sql


def test_key_replacement_is_admin_only_by_default() -> None:
    """Owner decision 2026-11-30 (round 7 final R7F-CLAIMS-2)."""
    assert cr.KEY_REPLACE_BY_OWN_DEVICES is False


def test_kind_labels() -> None:
    assert cr.kind_label("android") == "Android phone"
    assert cr.kind_label("ios") == "iPhone"
    assert cr.kind_label("browser") == "browser"
    assert cr.kind_label(None) == "phone or browser"


def test_the_who_cat_is_small_plain_and_named() -> None:
    svg = (REPO / "web" / "static" / "img" / "who-cat.svg").read_bytes()
    assert len(svg) < 4096
    src = svg.decode("utf-8")
    for banned in ("<filter", "Gradient", "<image", "href", "@font-face", "url(", "<script"):
        assert banned not in src, banned
    assert 'stroke="currentColor"' in src and 'aria-hidden="true"' in src
    for part in ("head", "ear-left", "ear-right", "eyes", "tail"):
        assert f'id="{part}"' in src, part
    # Still under reduced motion (the owner's condition for the animation):
    # every animation is declared inside a no-preference block, and the
    # reduce block turns them off again for good measure.
    styles_all = src.split("<style>")[1].split("</style>")[0]
    blocks = re.findall(r"@media \(prefers-reduced-motion: no-preference\) \{(.*?)\n    \}", styles_all, re.S)
    assert len(blocks) == 1 and blocks[0].count("animation:") == 5, blocks
    outside = styles_all.replace(blocks[0], "")
    assert re.findall(r"animation:(?!\s*none)", outside) == [], "an animation outside the no-preference block"
    assert "prefers-reduced-motion: reduce" in src
    # Nothing in the dashboard moves the cat from script (no JS twitch or blink).
    page = (REPO / "web" / "static" / "claim_approval.jsx").read_text(encoding="utf-8")
    for driver in ("requestAnimationFrame", ".animate(", "setInterval(() => setBlink", "who-tilt", "who-blink"):
        assert driver not in page, driver
    # Its CSS reaches only its own parts once it is in the page.
    styles = src.split("<style>")[1].split("</style>")[0]
    for line in styles.splitlines():
        if "#" in line:
            assert all(sel.strip().startswith(".who-cat #") for sel in line.split("{")[0].split(",")), line


@pytest.mark.asyncio
async def test_the_sweeper_waits_before_its_first_sweep_and_stops_cleanly(monkeypatch) -> None:
    """A test's app that stopped mid-sweep left the sweep's transaction
    open, holding claim_requests' locks, and the next test's TRUNCATE hit
    its lock timeout (main CI, 2026-12-03). The first sweep now waits, and
    stopping waits for the task to end."""
    import asyncio

    calls: list[object] = []

    async def fake_sweep(broadcaster=None) -> int:
        calls.append(broadcaster)
        return 0

    monkeypatch.setattr(cr, "sweep_once", fake_sweep)
    monkeypatch.setattr(cr, "_sweeper", None)
    assert cr.SWEEP_FIRST_DELAY_SEC >= 30
    cr.start_sweeper("b")
    task = cr._sweeper
    await asyncio.sleep(0.05)
    assert calls == []                      # nothing at startup
    await cr.stop_sweeper()
    assert task.done() and cr._sweeper is None


@pytest.mark.asyncio
async def test_the_per_address_place_is_taken_before_the_database_work(monkeypatch) -> None:
    """R8-MAIN151-3 follow-up: "Someone new" asks sent all at once from one
    address get exactly the limit through, because each takes its place
    before its first await; an ask that comes to nothing (a refusal, the
    same ask again) gives its place back. No database: the work inside is
    a stand-in that yields to the others."""
    import asyncio
    import contextlib

    from starlette.requests import Request
    from starlette.responses import Response

    from domovoi.admin_auth import SlidingWindowLimiter

    limiter = SlidingWindowLimiter(2, 3600)
    monkeypatch.setattr(cr, "NEW_PERSON_SOURCE_LIMITER", limiter)
    entered: list[str] = []

    async def nothing(*a, **k) -> None:
        await asyncio.sleep(0)

    @contextlib.asynccontextmanager
    async def fake_scope():
        await asyncio.sleep(0)
        yield object()

    async def fake_ask(s, ident, name, request):
        entered.append(ident)
        await asyncio.sleep(0.01)  # the database work, every ask in it at once
        if name == "Sam":
            raise cr._person_exists([(1, "Sam")])
        if name == "again":
            return {}, 200, []
        return {}, 201, []

    monkeypatch.setattr(cr, "_expire_now", nothing)
    monkeypatch.setattr(cr, "_require_tables", nothing)
    monkeypatch.setattr(cr, "_send", nothing)
    monkeypatch.setattr(cr, "session_scope", fake_scope)
    monkeypatch.setattr(cr, "_ask_new_person", fake_ask)

    def req() -> Request:
        return Request({"type": "http", "method": "POST", "path": "/", "headers": [],
                        "client": ("10.0.0.7", 5000), "query_string": b""})

    async def one(i: int, name: str) -> int:
        try:
            r = Response()
            await cr.ask(f"phone-{i}", cr.ClaimAsk(kind="new_person", name=name), req(), r)
            return r.status_code
        except cr.ClaimRefused as e:
            return e.status_code

    got = await asyncio.gather(*(one(i, f"Robin {i}") for i in range(6)))
    assert sorted(got) == [201, 201, 429, 429, 429, 429], got
    assert len(entered) == 2                 # the refused four never reached the database
    with pytest.raises(cr.ClaimRefused) as refused:
        await cr.ask("phone-6", cr.ClaimAsk(kind="new_person", name="Robin 6"), req(), Response())
    assert refused.value.body["code"] == "too_many_from_here"   # not the per-device code
    # Refused or repeated further in: the place comes back.
    limiter.reset()
    assert await one(7, "Sam") == 409 and await one(8, "again") == 200
    assert sum(len(v) for v in limiter._hits.values()) == 0
    assert await one(9, "Robin 9") == 201
    assert sum(len(v) for v in limiter._hits.values()) == 1


def test_person_names_are_cleaned() -> None:
    assert cr.clean_person_name("  Sam   Lee ") == "Sam Lee"
    for bad in ("", "   ", "a\x00b", "x" * 61):
        with pytest.raises(Exception):
            cr.clean_person_name(bad)


# ─── helpers ─────────────────────────────────────────────────────────────


class _Rec:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def broadcast(self, kind: str, payload: dict[str, Any]) -> None:
        self.events.append({"type": kind, **payload})

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == kind]


@pytest.fixture
def rec(monkeypatch):
    r = _Rec()
    monkeypatch.setattr(web_app.state, "broadcaster", r, raising=False)
    return r


async def _truncate() -> None:
    async with engine.begin() as conn:
        await conn.execute(text(
            "TRUNCATE claim_requests, claim_blocks, device_moves, help_deliveries, chat_messages, "
            "chat_threads, devices, people RESTART IDENTITY CASCADE"))
        await conn.execute(text("DELETE FROM household_settings WHERE key = 'people_self_add'"))


@pytest.fixture
async def clean():
    await _truncate()
    # Every test client asks from the same address (R8-MAIN151-3).
    cr.NEW_PERSON_SOURCE_LIMITER.reset()
    yield
    await _truncate()
    cr.NEW_PERSON_SOURCE_LIMITER.reset()


async def _people(*names: str) -> dict[str, int]:
    out = {}
    async with engine.begin() as conn:
        for n in names:
            out[n] = (await conn.execute(
                text("INSERT INTO people (name) VALUES (:n) RETURNING id"), {"n": n})).scalar_one()
    return out


async def _house() -> tuple[str, str]:
    async with web_client() as c:
        admin = await claim_admin(c)
    return admin, await db_device_token()


def _dev(token: str, device_id: str):
    return web_client(headers={**RW, HEADER: token, "X-Device-Id": device_id})


async def _reg(c, device_id: str, *, name: str | None = None, platform: str = "android",
               want: bool = True, **extra) -> dict:
    body: dict[str, Any] = {"device_id": device_id, "platform": platform, "want_device_key": want, **extra}
    if name:
        body["name"] = name
    r = await c.post("/api/devices/register", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _drop_key(c) -> None:
    drop_key_cookie(c)


async def _sql(q: str, **p) -> Any:
    async with engine.begin() as conn:
        return (await conn.execute(text(q), p))


async def _ask(c, device_id: str, **body):
    return await c.post(f"/api/devices/{device_id}/claim-requests", json=body)


async def _linked_pair(token: str, person: int):
    """phone-one claimed as ``person`` (keyed); phone-two keyed, nobody's.
    Returns the two open clients (callers close them)."""
    one = _dev(token, "phone-one")
    two = _dev(token, "phone-two")
    await one.__aenter__()
    await two.__aenter__()
    await _reg(one, "phone-one", name="Pixel 7")
    await _reg(two, "phone-two", name="Pixel 8")
    r = await one.put("/api/devices/phone-one/person", json={"person_id": person})
    assert r.status_code == 200 and r.json()["claim_key"], r.text
    return one, two


async def _close(*cs) -> None:
    for c in cs:
        await c.__aexit__(None, None, None)


def _no_names(events: list[dict[str, Any]], *names: str) -> None:
    blob = json.dumps(events)
    for n in names:
        assert n not in blob, (n, blob)
    for e in events:
        assert set(e) <= {"type", "person_id", "request_id", "device_id", "owner_person_id"}, e


# ─── "This is me" on a second device ─────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_whole_flow_and_the_key_comes_once(_db, clean, rec) -> None:
    ids = await _people("Sam", "Alex")
    sam = ids["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        # The claim route's refusal: coded, the old words kept.
        r = await two.put("/api/devices/phone-two/person", json={"person_id": sam})
        assert r.status_code == 403
        body = r.json()
        assert body["code"] == "claimed_elsewhere" and body["approval"] == {"available": True}
        assert "already claimed by another phone or browser" in body["detail"]

        r = await _ask(two, "phone-two", person_id=sam)
        assert r.status_code == 201, r.text
        req = r.json()
        assert req["status"] == "pending" and req["person_id"] == sam and req["kind"] == "claim"
        assert re.fullmatch(r"cr_[0-9a-f]{24}", req["id"]) and re.fullmatch(r"\d{4}", req["match_code"])
        assert "claim_key" not in req
        # Asking again while one waits: the same one.
        again = await _ask(two, "phone-two", person_id=sam)
        assert again.status_code == 200 and again.json()["id"] == req["id"]
        assert rec.of("claim_request")[-1] == {"type": "claim_request", "person_id": sam, "request_id": req["id"]}

        # The approver reads the details: the asker's name and kind.
        lst = await one.get(f"/api/people/{sam}/claim-requests")
        assert lst.status_code == 200
        [row] = lst.json()
        assert row["asker_name"] == "Pixel 8" and row["asker_kind"] == "Android phone"
        assert row["match_code"] == req["match_code"]

        # The asker can't answer its own (it isn't linked yet).
        own = await two.post(f"/api/claim-requests/{req['id']}/answer", json={"answer": "yes"})
        assert own.status_code == 403 and own.json()["code"] == "claim_not_approver"
        # Waiting: no key.
        w = await two.get(f"/api/devices/phone-two/claim-requests/{req['id']}")
        assert w.status_code == 200 and w.json()["status"] == "pending" and "claim_key" not in w.json()

        yes = await one.post(f"/api/claim-requests/{req['id']}/answer", json={"answer": "yes"})
        assert yes.status_code == 200 and yes.json() == {"id": req["id"], "status": "approved"}
        assert {"type": "claim_request_answered", "request_id": req["id"], "device_id": "phone-two"} in rec.events
        # The first answer wins: an admin's second one is 409.
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            late = await adm.post(f"/api/claim-requests/{req['id']}/answer", json={"answer": "no"})
        assert late.status_code == 409 and late.json()["code"] == "claim_request_closed"

        # Someone else can't collect it: another device's key, or none.
        async with _dev(token, "phone-three") as three:
            await _reg(three, "phone-three")
            stolen = await three.get(f"/api/devices/phone-two/claim-requests/{req['id']}")
            assert stolen.status_code == 404
            stolen = await three.get(f"/api/devices/phone-three/claim-requests/{req['id']}")
            assert stolen.status_code == 404

        got = await two.get(f"/api/devices/phone-two/claim-requests/{req['id']}")
        assert got.status_code == 200, got.text
        g = got.json()
        assert g["status"] == "approved" and g["collected"] is True and g["claim_key"]
        assert g["device"]["owner_person_id"] == sam and g["device"]["claim_key"] == g["claim_key"]
        once = (await two.get(f"/api/devices/phone-two/claim-requests/{req['id']}")).json()
        assert once["collected"] is True and "claim_key" not in once
        assert {"type": "device_owner_changed", "device_id": "phone-two", "owner_person_id": sam} in rec.events
        # Its first claim (it was nobody's): no admin sign-in ends, no reload.
        assert g["device"]["admin_ended"] is None and g["device"]["refresh"] is None

        # A normal claim from here: the person's own settings, by its key.
        mix = await two.put(f"/api/people/{sam}/music-mix", json={"override": None})
        assert mix.status_code == 200, mix.text
        # People → Sam → Devices says how it was linked.
        devs = {d["device_id"]: d for d in (await one.get(f"/api/people/{sam}/devices")).json()}
        assert devs["phone-two"]["linked_by"] == "approval"
        assert devs["phone-two"]["approved_by_name"] == "Pixel 7"
        assert devs["phone-one"]["linked_by"] == "this_is_me"
        # Releasing still needs its key: not without one, yes with the claim key.
        _drop_key(two)
        r = await two.put("/api/devices/phone-two/person", json={"person_id": None})
        assert r.status_code == 403
        r = await two.put("/api/devices/phone-two/person", json={"person_id": None},
                          headers={"X-Domovoi-Claim-Key": g["claim_key"]})
        assert r.status_code == 200 and r.json()["owner_person_id"] is None
        assert r.json()["refresh"] == "full"
        _no_names(rec.events, "Sam", "Alex", "Pixel")
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_who_may_ask_list_and_answer(_db, clean, rec) -> None:
    ids = await _people("Sam", "Alex")
    sam, alex = ids["Sam"], ids["Alex"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        # A LAN caller without the household credential: nothing.
        async with web_client(headers=RW) as anon:
            for method, path in [
                ("POST", "/api/devices/phone-two/claim-requests"),
                ("GET", "/api/devices/phone-two/claim-requests/cr_" + "0" * 24),
                ("DELETE", "/api/devices/phone-two/claim-requests/cr_" + "0" * 24),
                ("GET", f"/api/people/{sam}/claim-requests"),
                ("GET", f"/api/people/{sam}/devices"),
                ("POST", "/api/claim-requests/cr_" + "0" * 24 + "/answer"),
                ("GET", "/api/admin/claim-requests"),
                ("DELETE", f"/api/admin/claim-blocks/{sam}/phone-two"),
                ("GET", "/api/admin/devices/phone-two/earlier"),
                ("POST", "/api/admin/devices/move"),
                ("GET", "/api/admin/device-moves"),
                ("GET", "/api/people/self-add"),
                ("PUT", "/api/people/self-add"),
            ]:
                r = await anon.request(method, path, json={"person_id": sam, "answer": "yes", "on": True,
                                                           "from_device_id": "aaa", "to_device_id": "bbb"})
                assert r.status_code in (401, 403), (method, path, r.status_code)

        # A keyless device (an app from before 1.5.0): the admin route only.
        async with _dev(token, "old-phone") as old:
            await _reg(old, "old-phone", want=False)
            r = await old.put("/api/devices/old-phone/person", json={"person_id": sam})
            assert r.json()["code"] == "claimed_elsewhere" and r.json()["approval"]["available"] is False
            r = await _ask(old, "old-phone", person_id=sam)
            assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
        # A keyed device that doesn't present its key: the same.
        _drop_key(two)
        r = await _ask(two, "phone-two", person_id=sam)
        assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
    finally:
        await _close(one, two)

    async with _dev(token, "phone-five") as five, _dev(token, "phone-alex") as pa, \
            _dev(token, "phone-free") as free, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(five, "phone-five", name="Tablet")
        await _reg(pa, "phone-alex")
        await _reg(free, "phone-free")
        assert (await pa.put("/api/devices/phone-alex/person", json={"person_id": alex})).status_code == 200
        r = await _ask(five, "phone-five", person_id=sam)
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        # Not linked: can't list or answer. Linked to ANOTHER person: neither.
        for c in (free, pa):
            assert (await c.get(f"/api/people/{sam}/claim-requests")).json()["code"] == "claim_not_approver"
            r = await c.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
            assert r.status_code == 403 and r.json()["code"] == "claim_not_approver"
        # A keyless device linked to Sam (an admin set it) can't approve.
        async with _dev(token, "old-sam") as old:
            await _reg(old, "old-sam", want=False)
            assert (await adm.put("/api/devices/old-sam/person", json={"person_id": sam})).status_code == 200
            assert (await old.get(f"/api/people/{sam}/claim-requests")).status_code == 403
            r = await old.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
            assert r.status_code == 403
        # An admin sees and answers.
        listed = (await adm.get("/api/admin/claim-requests")).json()
        assert [q["id"] for q in listed["requests"]] == [rid] and listed["requests"][0]["person_name"] == "Sam"
        assert (await adm.get(f"/api/people/{sam}/claim-requests")).status_code == 200
        r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
        assert r.status_code == 200 and r.json()["status"] == "approved"
        got = (await five.get(f"/api/devices/phone-five/claim-requests/{rid}")).json()
        assert got["claim_key"] and got["device"]["owner_person_id"] == sam
        answered = (await _sql("SELECT answered_by_admin, answered_by_device_id FROM claim_requests")).first()
        assert answered[0] is True and answered[1] is None
    _no_names(rec.events, "Sam", "Alex", "Tablet")


@requires_db
@pytest.mark.asyncio
async def test_a_shared_screen_cant_ask(_db, clean) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            await adm.patch("/api/devices/phone-two/shared-screen", json={"shared_screen": True})
        r = await _ask(two, "phone-two", person_id=sam)
        assert r.status_code == 409 and r.json()["code"] == "shared_screen"
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_rate_limit_block_and_clearing_it(_db, clean) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        # "No" blocks the pair for an hour; the claim route says so too.
        rid = (await _ask(two, "phone-two", person_id=sam)).json()["id"]
        no = await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})
        assert no.json()["status"] == "denied"
        assert (await two.get(f"/api/devices/phone-two/claim-requests/{rid}")).json()["status"] == "denied"
        r = await _ask(two, "phone-two", person_id=sam)
        assert r.status_code == 403 and r.json()["code"] == "claim_blocked"
        r = await two.put("/api/devices/phone-two/person", json={"person_id": sam})
        assert r.json()["approval"]["available"] is False
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            blocks = (await adm.get("/api/admin/claim-requests")).json()["blocks"]
            assert blocks[0]["person_name"] == "Sam" and blocks[0]["device_id"] == "phone-two"
            # The household token can't clear it; an admin can.
            assert (await two.delete(f"/api/admin/claim-blocks/{sam}/phone-two")).status_code in (401, 403)
            assert (await adm.delete(f"/api/admin/claim-blocks/{sam}/phone-two")).json() == {"cleared": True}
        # Three asks in 10 minutes, then 429.
        for _ in range(2):
            r = await _ask(two, "phone-two", person_id=sam)
            assert r.status_code == 201, r.text
            c = await two.delete(f"/api/devices/phone-two/claim-requests/{r.json()['id']}")
            assert c.status_code == 200 and c.json()["status"] == "cancelled"
            # Cancelled twice: answers it again.
            assert (await two.delete(f"/api/devices/phone-two/claim-requests/{r.json()['id']}")).status_code == 200
            # A cancelled request can't be answered.
            late = await one.post(f"/api/claim-requests/{r.json()['id']}/answer", json={"answer": "yes"})
            assert late.status_code == 409
        r = await _ask(two, "phone-two", person_id=sam)
        assert r.status_code == 429 and r.json()["code"] == "too_many_requests"
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_expired_requests_cant_be_answered_or_collected(_db, clean, rec) -> None:
    sam = (await _people("Sam"))["Sam"]
    _, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        rid = (await _ask(two, "phone-two", person_id=sam)).json()["id"]
        await _sql("UPDATE claim_requests SET expires_at = now() - interval '1 second' WHERE id = :i", i=rid)
        r = await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
        assert r.status_code == 409 and r.json()["code"] == "claim_request_closed"
        assert (await two.get(f"/api/devices/phone-two/claim-requests/{rid}")).json()["status"] == "expired"
        assert any(e["type"] == "claim_request" and e["request_id"] == rid for e in rec.events)
        assert (await one.get(f"/api/people/{sam}/claim-requests")).json() == []
        # Approved, but not collected within 10 minutes: expired, no key.
        rid = (await _ask(two, "phone-two", person_id=sam)).json()["id"]
        assert (await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})).status_code == 200
        await _sql("UPDATE claim_requests SET answered_at = now() - interval '11 minutes' WHERE id = :i", i=rid)
        got = (await two.get(f"/api/devices/phone-two/claim-requests/{rid}")).json()
        assert got["status"] == "expired" and "claim_key" not in got
        owner = (await _sql("SELECT owner_person_id FROM devices WHERE device_id = 'phone-two'")).scalar()
        assert owner is None
        # The sweep: a finished block goes.
        await _sql("INSERT INTO claim_blocks (person_id, device_id, until) VALUES (:p, 'phone-two', now())", p=sam)
        await cr.sweep_once(None)
        assert (await _sql("SELECT COUNT(*) FROM claim_blocks")).scalar() == 0
    finally:
        await _close(one, two)


# ─── First and lost device keys (R7-CHAT-1) ──────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_three_takeover_paths_are_refused(_db, clean) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    async with web_client(headers={**RW, **bearer(admin)}) as adm, _dev(token, "victim-a") as attacker:
        # (a) a row an admin gave a person, keyless (a 1.4.x phone).
        await _reg(attacker, "victim-a", want=False)
        assert (await adm.put("/api/devices/victim-a/person", json={"person_id": sam})).status_code == 200
        got = await _reg(attacker, "victim-a")
        assert got["device_key"] is None and got["device_key_ok"] is None
        p = got["device_key_pending"]
        assert p["reason"] == "person" and p["person_id"] == sam and p["person_name"] == "Sam"
        assert p["via"] == ["admin"] and p["approval"] == {"available": False}
        assert (await _sql("SELECT device_key_hash FROM devices WHERE device_id = 'victim-a'")).scalar() is None
        # (b) "this is me" again for the same person from a self-asserted id:
        # no claim key.
        r = await attacker.put("/api/devices/victim-a/person", json={"person_id": sam})
        assert r.status_code == 403 and r.json()["code"] == "claim_needs_approval"
        assert (await _sql("SELECT claim_key_hash FROM devices WHERE device_id = 'victim-a'")).scalar() is None
    # (c) chats owned by an id with no device row (migrated from 1.4.x).
    await _sql("INSERT INTO chat_threads (title, owner_device_id, shared) VALUES ('t', 'ghost-id', false)")
    async with _dev(token, "ghost-id") as ghost:
        got = await _reg(ghost, "ghost-id")
        assert got["device_key"] is None and got["device_key_pending"]["reason"] == "chats"
        assert got["device_key_pending"]["has_chats"] is True
    # A fresh id still gets its key at once.
    async with _dev(token, "fresh-id") as fresh:
        got = await _reg(fresh, "fresh-id")
        assert got["device_key"] and got["device_key_ok"] is True and got["device_key_pending"] is None
    # An admin registering the row mints it.
    async with web_client(headers={**RW, **bearer(admin), "X-Device-Id": "victim-a"}) as adm2:
        got = await _reg(adm2, "victim-a")
        assert got["device_key"]


@requires_db
@pytest.mark.asyncio
async def test_approval_activates_the_first_key_once_for_the_asker(_db, clean, rec) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    async with _dev(token, "phone-one") as one, _dev(token, "old-phone") as real, \
            _dev(token, "old-phone") as other, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(one, "phone-one", name="Pixel 7")
        assert (await one.put("/api/devices/phone-one/person", json={"person_id": sam})).status_code == 200
        await _reg(real, "old-phone", name="Old Pixel", want=False)
        assert (await adm.put("/api/devices/old-phone/person", json={"person_id": sam})).status_code == 200
        # Its private chat from 1.4.x (migrated), created under Sam.
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared, owner_person_id) "
                   "VALUES ('mine', 'old-phone', false, :p)", p=sam)
        got = await _reg(real, "old-phone")
        assert got["device_key_pending"]["via"] == ["approval", "admin"]
        r = await _ask(real, "old-phone", kind="device_key")
        assert r.status_code == 201, r.text
        ask = r.json()
        key = ask["device_key"]
        assert key and ask["kind"] == "device_key" and ask["person_id"] == sam
        # Its registration now names its ask (it presents the ask's key).
        pend = (await _reg(real, "old-phone"))["device_key_pending"]
        assert pend["request"]["id"] == ask["id"] and pend["request"]["status"] == "pending"
        # A second caller under the same id: refused, it gets no key.
        r = await _ask(other, "old-phone", kind="device_key")
        assert r.status_code == 409 and r.json()["code"] == "claim_request_pending"
        assert (await other.get(f"/api/devices/old-phone/claim-requests/{ask['id']}")).status_code == 404
        # Before the yes, the key opens nothing: keyless, shared chats only.
        threads = (await real.get("/api/chat/threads", headers={KEY_HEADER: key})).json()["threads"]
        assert [t["title"] for t in threads] == []
        [row] = (await one.get(f"/api/people/{sam}/claim-requests")).json()
        assert row["kind"] == "device_key" and row["asker_name"] == "Old Pixel"
        # A first key needs the asking device's code typed too (owner
        # decision 2026-11-30): never shown on the card, a yes without it or
        # with a wrong one is refused and counted.
        assert row["match_code"] is None and row["replaces_key"] is False and row["admin_only"] is False
        code = ask["match_code"]
        for wrong in ({}, {"code": "0000" if code != "0000" else "1111"}):
            r = await one.post(f"/api/claim-requests/{ask['id']}/answer", json={"answer": "yes", **wrong})
            assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch"
        r = await one.post(f"/api/claim-requests/{ask['id']}/answer", json={"answer": "yes", "code": code})
        assert r.status_code == 200, r.text
        state = (await real.get(f"/api/devices/old-phone/claim-requests/{ask['id']}")).json()
        assert state["status"] == "approved" and state["collected"] is True and "device_key" not in state
        assert (await _reg(real, "old-phone"))["device_key_ok"] is True
        threads = (await real.get("/api/chat/threads", headers={KEY_HEADER: key})).json()["threads"]
        assert [t["title"] for t in threads] == ["mine"]
    _no_names(rec.events, "Sam", "Pixel")


@requires_db
@pytest.mark.asyncio
async def test_an_admin_confirms_a_chats_only_row(_db, clean) -> None:
    admin, token = await _house()
    await _sql("INSERT INTO chat_threads (title, owner_device_id, shared) VALUES ('t', 'ghost-id', false)")
    async with _dev(token, "ghost-id") as ghost, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(ghost, "ghost-id")
        r = await _ask(ghost, "ghost-id", kind="device_key")
        assert r.status_code == 201 and r.json()["person_id"] is None
        rid, code = r.json()["id"], r.json()["match_code"]
        [card] = (await adm.get("/api/admin/claim-requests")).json()["requests"]
        assert card["id"] == rid and card["match_code"] is None
        r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
        assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch"
        r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
        assert r.status_code == 200, r.text
        assert (await _reg(ghost, "ghost-id"))["device_key_ok"] is True
        threads = (await ghost.get("/api/chat/threads")).json()["threads"]
        assert [t["title"] for t in threads] == ["t"]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("own_devices", [False, True])
async def test_a_lost_key_is_recovered_under_the_same_id(_db, clean, monkeypatch, own_devices) -> None:
    """A lost key, replaced under the same id: by an admin only (the owner's
    2026-11-30 setting), or, with KEY_REPLACE_BY_OWN_DEVICES on, by another
    keyed device of the person while the lost key is idle."""
    monkeypatch.setattr(cr, "KEY_REPLACE_BY_OWN_DEVICES", own_devices)
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        # phone-one loses its key (cleared storage) and registers again.
        old_key_cookie = key_cookie(one)
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared, owner_person_id) "
                   "VALUES ('one-chat', 'phone-one', false, :p)", p=sam)
        _drop_key(one)
        got = await _reg(one, "phone-one")
        assert got["device_key_ok"] is False and got["device_key"] is None
        p = got["device_key_pending"]
        assert p["reason"] == "lost" and p["has_chats"] is True and "new_id" not in p["via"]
        # The chats stay its own: nothing moved, nothing deleted.
        assert (await _sql("SELECT owner_device_id FROM chat_threads")).scalar() == "phone-one"
    finally:
        await _close(one, two)
    # A second keyed device of Sam's approves the replacement.
    async with _dev(token, "phone-one") as fresh_one, _dev(token, "phone-three") as three, \
            _dev(token, "phone-four") as nobody, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(three, "phone-three")
        await _sql("UPDATE devices SET owner_person_id = :p, owner_claimed_at = now() "
                   "WHERE device_id = 'phone-three'", p=sam)
        # Sam's devices are offered as a way to the new key only while they
        # may approve a replacement.
        p = (await _reg(fresh_one, "phone-one"))["device_key_pending"]
        assert p["via"] == (["approval", "admin"] if own_devices else ["admin"])
        assert p["approval"] == {"available": own_devices}
        r = await _ask(fresh_one, "phone-one", kind="device_key")
        assert r.status_code == 201, r.text
        new_key = r.json()["device_key"]
        rid = r.json()["id"]
        code = r.json()["match_code"]
        # The lost key was last used days ago (a key minted or presented in
        # the last 24 hours would make this an admin's).
        await _sql("UPDATE devices SET device_key_used_at = now() - interval '3 days' "
                   "WHERE device_id = 'phone-one'")
        # It replaces a key: the card says so, never shows the code, and a
        # yes needs it typed.
        [card] = (await three.get(f"/api/people/{sam}/claim-requests")).json()
        assert card["replaces_key"] is True and card["match_code"] is None
        assert card["admin_only"] is (not own_devices)
        approver = three
        if not own_devices:
            # Sam's own device can't say yes, even with the code, and its
            # try doesn't count against the request.
            r = await three.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
            assert (await _sql("SELECT wrong_codes FROM claim_requests WHERE id = :i", i=rid)).scalar() == 0
            approver = adm
        for wrong in ({}, {"code": "0000" if code != "0000" else "1111"}):
            r = await approver.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", **wrong})
            assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch"
        r = await approver.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
        assert r.status_code == 200, r.text
        assert (await _reg(fresh_one, "phone-one"))["device_key_ok"] is True
        threads = (await fresh_one.get("/api/chat/threads", headers={KEY_HEADER: new_key})).json()["threads"]
        assert [t["title"] for t in threads] == ["one-chat"]
        # The old key no longer works.
        stale = await fresh_one.post("/api/devices/register", json={"device_id": "phone-one", "want_device_key": True},
                                     headers={KEY_HEADER: old_key_cookie or "x"})
        assert stale.json()["device_key_ok"] is False
        # A lost key on a row with nothing on it: a new id loses nothing.
        await _reg(nobody, "phone-four")
        _drop_key(nobody)
        p = (await _reg(nobody, "phone-four"))["device_key_pending"]
        assert p["via"] == ["admin", "new_id"]


# ─── Private chats: the device AND the person ────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_unclaim_hides_and_reclaim_brings_back(_db, clean, rec) -> None:
    ids = await _people("Sam", "Alex")
    sam, alex = ids["Sam"], ids["Alex"]
    admin, token = await _house()
    async with _dev(token, "browser-a") as b, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(b, "browser-a", platform="browser")
        # Made while nobody's: the ownerless chat.
        t0 = (await b.post("/api/chat/threads", json={"title": "ownerless", "shared": False})).json()
        r = await b.put("/api/devices/browser-a/person", json={"person_id": sam})
        ck = r.json()["claim_key"]
        t1 = (await b.post("/api/chat/threads", json={"title": "sams", "shared": False})).json()
        t2 = (await b.post("/api/chat/threads", json={"title": "shared one", "shared": True})).json()

        def titles(resp) -> list[str]:
            return sorted(t["title"] for t in resp.json()["threads"])

        key_before = (await _sql("SELECT device_key_hash FROM devices WHERE device_id = 'browser-a'")).scalar()
        # The first "this is me" hides nothing: the chat it made while it was
        # nobody's became Sam's (review of 3eaa34a6, finding 4).
        assert titles(await b.get("/api/chat/threads")) == ["ownerless", "sams", "shared one"]
        assert (await _sql("SELECT owner_person_id FROM chat_threads WHERE id = :i", i=t0["id"])).scalar() == sam
        # "This is not me": shared only; the answer says reload; the event.
        r = await b.put("/api/devices/browser-a/person", json={"person_id": None},
                        headers={"X-Domovoi-Claim-Key": ck})
        assert r.status_code == 200 and r.json()["refresh"] == "full"
        assert {"type": "device_owner_changed", "device_id": "browser-a", "owner_person_id": None} in rec.events
        assert {"type": "device_owner_changed", "device_id": "browser-a", "owner_person_id": sam} in rec.events
        assert titles(await b.get("/api/chat/threads")) == ["shared one"]
        assert (await b.get(f"/api/chat/threads/{t1['id']}")).status_code == 404
        # Made while nobody's again, then Alex claims it: that one is Alex's,
        # none of Sam's.
        t3 = (await b.post("/api/chat/threads", json={"title": "between", "shared": False})).json()
        await b.put("/api/devices/browser-a/person", json={"person_id": alex})
        assert titles(await b.get("/api/chat/threads")) == ["between", "shared one"]
        # Sam again (an admin's yes): Sam's come back, Alex's go.
        await adm.put("/api/devices/browser-a/person", json={"person_id": sam})
        assert titles(await b.get("/api/chat/threads")) == ["ownerless", "sams", "shared one"]
        assert t3["id"]
        # Nothing was deleted, the device key never changed, admins see all.
        assert (await _sql("SELECT COUNT(*) FROM chat_threads")).scalar() == 4
        assert (await _sql("SELECT device_key_hash FROM devices WHERE device_id = 'browser-a'")).scalar() == key_before
        every = (await adm.get("/api/chat/threads", params={"scope": "all"})).json()["threads"]
        assert {t["id"] for t in every} == {t0["id"], t1["id"], t2["id"], t3["id"]}
    _no_names(rec.events, "Sam", "Alex")


# ─── "Who's using this?" → "Someone new" ─────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_someone_new_waits_for_an_admin(_db, clean, rec) -> None:
    await _people("Sam")
    admin, token = await _house()
    async with _dev(token, "phone-new") as p, web_client(headers={**RW, **bearer(admin)}) as adm, \
            web_client(headers=RW) as anon:
        # No people list without the household credential.
        assert (await anon.get("/api/people")).status_code in (401, 403)
        await _reg(p, "phone-new", name="New Pixel")
        assert (await p.get("/api/people/self-add")).json() == {"on": False}
        # A name someone has: offered as that person.
        r = await _ask(p, "phone-new", kind="new_person", name="  sam ")
        assert r.status_code == 409 and r.json()["code"] == "person_exists"
        assert r.json()["people"][0]["name"] == "Sam" and "already a Sam" in r.json()["detail"]
        assert (await _ask(p, "phone-new", kind="new_person", name="a\x01b")).status_code == 422
        r = await _ask(p, "phone-new", kind="new_person", name="Robin")
        assert r.status_code == 201 and r.json()["proposed_name"] == "Robin" and r.json()["person_id"] is None
        rid = r.json()["id"]
        # Only admins answer it.
        listed = (await adm.get("/api/admin/claim-requests")).json()["requests"]
        assert listed[0]["kind"] == "new_person" and listed[0]["proposed_name"] == "Robin"
        r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
        assert r.status_code == 200
        got = (await p.get(f"/api/devices/phone-new/claim-requests/{rid}")).json()
        assert got["claim_key"] and got["device"]["owner_person_name"] == "Robin"
        assert (await _sql("SELECT COUNT(*) FROM people WHERE name = 'Robin'")).scalar() == 1
    _no_names(rec.events, "Robin", "Sam", "Pixel")


@requires_db
@pytest.mark.asyncio
async def test_someone_new_no_and_expiry_create_nobody(_db, clean) -> None:
    admin, token = await _house()
    async with _dev(token, "phone-new") as p, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(p, "phone-new")
        rid = (await _ask(p, "phone-new", kind="new_person", name="Robin")).json()["id"]
        assert (await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})).json()["status"] == "denied"
        rid = (await _ask(p, "phone-new", kind="new_person", name="Robin")).json()["id"]
        await _sql("UPDATE claim_requests SET expires_at = now() - interval '1 second' WHERE id = :i", i=rid)
        assert (await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})).status_code == 409
        assert (await _sql("SELECT COUNT(*) FROM people")).scalar() == 0
        # The rate limit covers these asks too.
        assert (await _ask(p, "phone-new", kind="new_person", name="Robin")).status_code == 201
        rid = (await _sql("SELECT id FROM claim_requests WHERE status = 'pending'")).scalar()
        await p.delete(f"/api/devices/phone-new/claim-requests/{rid}")
        r = await _ask(p, "phone-new", kind="new_person", name="Robin")
        assert r.status_code == 429


def test_someone_new_waits_for_an_admin_and_the_rest_five_minutes() -> None:
    """Owner, 2026-12-02: with 5 minutes a "Someone new" ask usually ran out
    before an admin got to it; it now waits until answered or cancelled,
    capped at 7 days. A claim and a device key keep 5 minutes (a
    device-key ask holds its id: nobody else can ask under it meanwhile)."""
    assert cr.request_ttl("new_person") == cr.NEW_PERSON_TTL_SEC == 7 * 24 * 3600
    assert cr.request_ttl("claim") == cr.request_ttl("device_key") == 5 * 60


@requires_db
@pytest.mark.asyncio
async def test_anyone_paired_reads_how_many_wait_for_an_admin(_db, clean) -> None:
    """The count-only read behind "Someone is waiting for an admin to say
    yes · sign in": a count and a time, no name, code, person or device;
    the asker's own asks don't count; a claim (asking the person's own
    devices) doesn't either; nor does one that ran out or was answered."""
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        async with _dev(token, "phone-new") as p, _dev(token, "kitchen") as k, \
                web_client(headers={**RW, **bearer(admin)}) as adm, web_client(headers=RW) as anon:
            await _reg(p, "phone-new", name="New Pixel")
            await _reg(k, "kitchen", name="Kitchen tablet", platform="browser")
            assert (await anon.get("/api/claim-requests/waiting")).status_code in (401, 403)
            assert (await k.get("/api/claim-requests/waiting")).json() == {"admin_waiting": 0, "latest_at": None}
            # A claim asks Sam's devices, not an admin.
            assert (await _ask(two, "phone-two", person_id=sam)).status_code == 201
            assert (await k.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 0
            r = await _ask(p, "phone-new", kind="new_person", name="Robin")
            assert r.status_code == 201, r.text
            rid = r.json()["id"]
            left = (await _sql(
                "SELECT EXTRACT(EPOCH FROM expires_at - created_at) FROM claim_requests WHERE id = :i", i=rid,
            )).scalar()
            assert abs(float(left) - 7 * 24 * 3600) < 5, left
            got = await k.get("/api/claim-requests/waiting")
            assert got.status_code == 200 and set(got.json()) == {"admin_waiting", "latest_at"}
            assert got.json()["admin_waiting"] == 1 and got.json()["latest_at"]
            # The timestamp is left out: its digits can match a 4-digit code ("2026").
            told = str({k: v for k, v in got.json().items() if k != "latest_at"})
            for n in ("Robin", "Pixel", "Sam", "phone-new", r.json()["match_code"]):
                assert n not in told, n
            # Sam's phone and an admin see it too; the asker never counts its own.
            assert (await one.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 1
            assert (await adm.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 1
            assert (await p.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 0
            # Ran out: gone from the count even before anything marks it.
            await _sql("UPDATE claim_requests SET expires_at = now() - interval '1 second' WHERE id = :i", i=rid)
            assert (await k.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 0
            await _sql("UPDATE claim_requests SET expires_at = now() + interval '1 hour' WHERE id = :i", i=rid)
            assert (await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})).status_code == 200
            assert (await k.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 0
    finally:
        await _close(one, two)


def test_the_dashboard_says_someone_is_waiting_without_naming_them() -> None:
    page = (REPO / "web" / "static" / "claim_approval.jsx").read_text(encoding="utf-8")
    assert "'/api/claim-requests/waiting'" in page
    assert "Someone is waiting for an admin to say yes." in page
    assert "label: 'sign in'" in page and "Auth.ensureLoggedIn" in page
    # A "Someone new" ask waits days: no deadline on the asker's line, a
    # poll that slows down, and the ask taken up again after a reload.
    assert "`Welcome, ${s.name}! Waiting for an admin to say yes.`" in page
    assert "claimUntil" not in page and "setInterval(poll" not in page
    assert "const claimPollDelay" in page and "return 60 * 1000;" in page
    assert "ClaimAsk.resume()" in page


@requires_db
@pytest.mark.asyncio
async def test_a_days_old_someone_new_is_taken_up_again_and_still_collected(_db, clean) -> None:
    """A "Someone new" ask can wait days: the asker finds its own open ask
    again (a reload, a restart), and a yes given while it was away is still
    collected an hour later. A claim's yes still runs out after 10 minutes."""
    admin, token = await _house()
    async with _dev(token, "phone-new") as p, _dev(token, "kitchen") as k,             web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(p, "phone-new", name="New Pixel")
        await _reg(k, "kitchen", name="Kitchen tablet", platform="browser")
        assert (await p.get("/api/devices/phone-new/claim-requests")).json() == []
        rid = (await _ask(p, "phone-new", kind="new_person", name="Robin")).json()["id"]
        await _sql("UPDATE claim_requests SET created_at = now() - interval '3 days' WHERE id = :i", i=rid)
        [mine] = (await p.get("/api/devices/phone-new/claim-requests")).json()
        assert mine["id"] == rid and mine["status"] == "pending" and mine["proposed_name"] == "Robin"
        # Only the device itself, by its key: anyone else naming its id gets nothing.
        assert (await k.get("/api/devices/phone-new/claim-requests")).json() == []
        async with _dev(token, "phone-new") as keyless:
            assert (await keyless.get("/api/devices/phone-new/claim-requests")).json() == []
        # Still counted for the admins after three days.
        assert (await k.get("/api/claim-requests/waiting")).json()["admin_waiting"] == 1
        assert (await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})).status_code == 200
        await _sql("UPDATE claim_requests SET answered_at = now() - interval '1 hour' WHERE id = :i", i=rid)
        [mine] = (await p.get("/api/devices/phone-new/claim-requests")).json()
        assert mine["status"] == "approved"
        got = (await p.get(f"/api/devices/phone-new/claim-requests/{rid}")).json()
        assert got["claim_key"] and got["device"]["owner_person_name"] == "Robin"
        assert (await p.get("/api/devices/phone-new/claim-requests")).json() == []
    sam = (await _people("Sam"))["Sam"]
    one, two = await _linked_pair(token, sam)
    try:
        rid = (await _ask(two, "phone-two", person_id=sam)).json()["id"]
        assert (await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})).status_code == 200
        await _sql("UPDATE claim_requests SET answered_at = now() - interval '11 minutes' WHERE id = :i", i=rid)
        assert (await two.get(f"/api/devices/phone-two/claim-requests/{rid}")).json()["status"] == "expired"
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_self_add_on_adds_at_once(_db, clean) -> None:
    admin, token = await _house()
    async with _dev(token, "phone-new") as p, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(p, "phone-new")
        assert (await p.put("/api/people/self-add", json={"on": True})).status_code in (401, 403)
        assert (await adm.put("/api/people/self-add", json={"on": True})).json() == {"on": True}
        r = await _ask(p, "phone-new", kind="new_person", name="Robin")
        assert r.status_code == 201, r.text
        assert r.json()["claim_key"] and r.json()["collected"] is True
        assert r.json()["device"]["owner_person_name"] == "Robin"


async def _new_phones(token: str, n: int) -> list[Any]:
    """``n`` fresh keyed devices, nobody's (callers close them)."""
    phones = []
    for i in range(n):
        c = _dev(token, f"phone-{i}")
        await c.__aenter__()
        await _reg(c, f"phone-{i}")
        phones.append(c)
    return phones


@requires_db
@pytest.mark.asyncio
async def test_someone_new_asks_are_capped_house_wide(_db, clean, monkeypatch) -> None:
    """R8-MAIN151-3: fresh device ids each pass the per-device limit, so
    the waiting "Someone new" asks are capped for the whole house."""
    assert cr.NEW_PERSON_PENDING_MAX == 20
    monkeypatch.setattr(cr, "NEW_PERSON_PENDING_MAX", 2)
    admin, token = await _house()
    phones = await _new_phones(token, 3)
    try:
        for i in (0, 1):
            assert (await _ask(phones[i], f"phone-{i}", kind="new_person", name=f"Robin {i}")).status_code == 201
        r = await _ask(phones[2], "phone-2", kind="new_person", name="Robin 2")
        assert r.status_code == 429, r.text
        assert r.json()["code"] == "too_many_waiting" and "too many people are already waiting" in r.json()["detail"]
        # Asking again for the same name is still that ask, not a new one.
        assert (await _ask(phones[0], "phone-0", kind="new_person", name="Robin 0")).status_code == 200
        # An admin's answer makes room.
        rid = (await _sql("SELECT id FROM claim_requests WHERE asker_device_id = 'phone-0'")).scalar()
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            assert (await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})).status_code == 200
        assert (await _ask(phones[2], "phone-2", kind="new_person", name="Robin 2")).status_code == 201
        assert (await _sql("SELECT COUNT(*) FROM claim_requests WHERE status = 'pending'")).scalar() == 2
    finally:
        await _close(*phones)


@requires_db
@pytest.mark.asyncio
async def test_someone_new_asks_are_limited_per_address(_db, clean, monkeypatch) -> None:
    """R8-MAIN151-3: one address can't ask under one fresh device id after
    another; the limit counts asks made, not refused ones."""
    from domovoi.admin_auth import SlidingWindowLimiter

    assert (cr.NEW_PERSON_PER_SOURCE_MAX, cr.NEW_PERSON_SOURCE_WINDOW_SEC) == (5, 3600)
    monkeypatch.setattr(cr, "NEW_PERSON_SOURCE_LIMITER", SlidingWindowLimiter(2, 3600))
    _, token = await _house()
    phones = await _new_phones(token, 3)
    try:
        for i in (0, 1):
            assert (await _ask(phones[i], f"phone-{i}", kind="new_person", name=f"Robin {i}")).status_code == 201
        r = await _ask(phones[2], "phone-2", kind="new_person", name="Robin 2")
        assert r.status_code == 429, r.text
        assert r.json()["code"] == "too_many_from_here" and "network address" in r.json()["detail"]
        assert (await _sql("SELECT COUNT(*) FROM claim_requests")).scalar() == 2
    finally:
        await _close(*phones)


@requires_db
@pytest.mark.asyncio
async def test_a_burst_from_one_address_gets_exactly_the_limit_through(_db, clean, monkeypatch) -> None:
    """The per-address place is taken before any database work, so asks
    sent all at once can't each pass the check before the first is
    counted. The names lock (which happens to serialise the asks further
    in) is switched off here, so only the reservation holds the line; and
    an ask refused further in gives its place back."""
    import asyncio

    from domovoi.admin_auth import SlidingWindowLimiter
    from domovoi.db.repositories import PeopleRepository

    async def no_lock(self) -> None:
        return None

    limiter = SlidingWindowLimiter(2, 3600)
    monkeypatch.setattr(cr, "NEW_PERSON_SOURCE_LIMITER", limiter)
    _, token = await _house()
    phones = await _new_phones(token, 5)
    monkeypatch.setattr(PeopleRepository, "lock_names", no_lock)
    try:
        rs = await asyncio.gather(*(
            _ask(phones[i], f"phone-{i}", kind="new_person", name=f"Robin {i}") for i in range(5)
        ))
        codes = sorted(r.status_code for r in rs)
        assert codes == [201, 201, 429, 429, 429], [r.text for r in rs]
        assert {r.json()["code"] for r in rs if r.status_code == 429} == {"too_many_from_here"}
        assert (await _sql("SELECT COUNT(*) FROM claim_requests")).scalar() == 2
        assert sum(len(v) for v in limiter._hits.values()) == 2
    finally:
        await _close(*phones)
    # A refusal further in (the name is a person's already) spends nothing.
    limiter.reset()
    await _people("Sam")
    async with _dev(token, "phone-x") as x:
        await _reg(x, "phone-x")
        r = await _ask(x, "phone-x", kind="new_person", name="Sam")
        assert r.status_code == 409 and r.json()["code"] == "person_exists", r.text
    assert sum(len(v) for v in limiter._hits.values()) == 0


@requires_db
@pytest.mark.asyncio
async def test_an_admin_says_no_to_every_waiting_someone_new(_db, clean, rec) -> None:
    """"No to all": every waiting new_person ask declined at once, only
    those (a claim ask waits on), the count returned; an admin's live
    Bearer only, as a single answer."""
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    phones = await _new_phones(token, 3)
    one, two = await _linked_pair(token, sam)
    try:
        for i in range(3):
            assert (await _ask(phones[i], f"phone-{i}", kind="new_person", name=f"Robin {i}")).status_code == 201
        claim = (await _ask(two, "phone-two", person_id=sam)).json()["id"]
        # One that already ran out stays as it is.
        await _sql("UPDATE claim_requests SET expires_at = now() - interval '1 second' "
                   "WHERE asker_device_id = 'phone-2'")
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            listed = (await adm.get("/api/admin/claim-requests")).json()
            assert listed["new_person_waiting"] == 2 and listed["total"] == 3
            # Not the household's, nor a device of the person's.
            for c in (phones[0], one):
                r = await c.post("/api/admin/claim-requests/decline-new", json={})
                assert r.status_code in (401, 403), r.text
            assert (await _sql("SELECT COUNT(*) FROM claim_requests WHERE status = 'denied'")).scalar() == 0
            rec.events.clear()
            r = await adm.post("/api/admin/claim-requests/decline-new", json={})
            assert r.status_code == 200 and r.json() == {"declined": 2}, r.text
            again = await adm.post("/api/admin/claim-requests/decline-new", json={})
            assert again.json() == {"declined": 0}
            assert (await adm.get("/api/admin/claim-requests")).json()["new_person_waiting"] == 0
        rows = dict((await _sql("SELECT asker_device_id, status FROM claim_requests")).all())
        assert rows["phone-0"] == rows["phone-1"] == "denied"
        assert rows["phone-2"] == "expired" and rows["phone-two"] == "pending"
        assert (await _sql("SELECT answered_by_admin FROM claim_requests WHERE asker_device_id = 'phone-0'")).scalar()
        assert (await _sql("SELECT COUNT(*) FROM claim_blocks")).scalar() == 0
        assert {e["device_id"] for e in rec.of("claim_request_answered")} == {"phone-0", "phone-1"}
        _no_names(rec.events, "Robin")
        # The asker's ask is no longer open.
        assert (await phones[0].get("/api/devices/phone-0/claim-requests")).json() == []
        assert (await _sql("SELECT status FROM claim_requests WHERE id = :i", i=claim)).scalar() == "pending"
    finally:
        await _close(*phones, one, two)


def test_the_admin_card_has_no_to_all() -> None:
    page = (REPO / "web" / "static" / "claim_approval.jsx").read_text(encoding="utf-8")
    assert "'/api/admin/claim-requests/decline-new'" in page
    assert "Say no to all ${n} waiting ${n === 1 ? 'ask' : 'asks'} to add someone new?" in page
    assert "askConfirm(ask, { confirmLabel: 'Say no to all' })" in page


@requires_db
@pytest.mark.asyncio
async def test_the_admin_list_is_capped_and_says_how_many_wait(_db, clean, monkeypatch) -> None:
    monkeypatch.setattr(cr, "ADMIN_LIST_MAX", 2)
    admin, token = await _house()
    phones = await _new_phones(token, 3)
    try:
        for i in range(3):
            assert (await _ask(phones[i], f"phone-{i}", kind="new_person", name=f"Robin {i}")).status_code == 201
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            body = (await adm.get("/api/admin/claim-requests")).json()
        assert [r["proposed_name"] for r in body["requests"]] == ["Robin 0", "Robin 1"]  # oldest first
        assert body["total"] == 3
    finally:
        await _close(*phones)


# ─── Moving an old id's chats ────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_an_admin_moves_earlier_chats_to_the_new_id(_db, clean) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    async with _dev(token, "phone-old") as old, _dev(token, "phone-new") as new, \
            web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(old, "phone-old", name="Pixel")
        await _reg(new, "phone-new", name="Pixel")
        await _sql("UPDATE devices SET owner_person_id = :p, last_seen_at = now() - interval '30 days' "
                   "WHERE device_id = 'phone-old'", p=sam)
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared, owner_person_id) "
                   "VALUES ('old chat', 'phone-old', false, :p)", p=sam)
        assert (await new.put("/api/devices/phone-new/person", json={"person_id": sam})).status_code == 403  # Sam is old's
        assert (await adm.put("/api/devices/phone-new/person", json={"person_id": sam})).status_code == 200
        # The household token can't see or move anything.
        assert (await new.get("/api/admin/devices/phone-new/earlier")).status_code in (401, 403)
        body = {"from_device_id": "phone-old", "to_device_id": "phone-new"}
        assert (await new.post("/api/admin/devices/move", json=body)).status_code in (401, 403)
        [cand] = (await adm.get("/api/admin/devices/phone-new/earlier")).json()
        assert cand["device_id"] == "phone-old"
        assert set(cand["why"]) >= {"same_person", "same_platform", "not_seen_recently"}
        assert cand["counts"]["chats"] == 1 and cand["counts"]["chats_hidden_on_target"] == 0
        prev = (await adm.get("/api/admin/devices/move-preview",
                              params={"from_device_id": "phone-old", "to_device_id": "phone-new"})).json()
        assert prev["counts"]["chats"] == 1
        r = await adm.post("/api/admin/devices/move", json=body)
        assert r.status_code == 200 and r.json()["moved"]["chats"] == 1
        assert r.json()["move"]["moved_by"].startswith("an admin")
        threads = (await new.get("/api/chat/threads")).json()["threads"]
        assert [t["title"] for t in threads] == ["old chat"]
        audit = (await adm.get("/api/admin/device-moves")).json()
        assert audit[0]["from_device_id"] == "phone-old" and audit[0]["counts"]["chats"] == 1
        # The old row stays.
        assert (await _sql("SELECT COUNT(*) FROM devices WHERE device_id = 'phone-old'")).scalar() == 1


# ─── An owner change ends admin on the device (owner decision 2026-11-30) ──


async def _grant(device_id: str) -> str:
    """A phone admin grant for ``device_id`` and a session minted from it;
    returns that session's Bearer."""
    from domovoi import admin_auth
    from domovoi.db.session import SessionLocal

    async with SessionLocal() as s:
        grant, _ = await admin_auth.issue_phone_grant(s, device_id, "test phone")
        out = await admin_auth.exchange_phone_grant(s, grant, device_id)
        await s.commit()
    assert isinstance(out, tuple)
    return out[0]


@requires_db
@pytest.mark.asyncio
async def test_an_unclaim_ends_the_devices_admin_but_a_first_claim_doesnt(_db, clean, rec) -> None:
    ids = await _people("Sam", "Alex")
    sam, alex = ids["Sam"], ids["Alex"]
    admin, token = await _house()
    async with _dev(token, "phone-g") as p:
        await _reg(p, "phone-g")
        phone_bearer = await _grant("phone-g")
        # The first claim of a device that was nobody's: the grant stays.
        r = await p.put("/api/devices/phone-g/person", json={"person_id": sam})
        assert r.status_code == 200 and r.json()["admin_ended"] is None and r.json()["refresh"] is None
        assert (await _sql("SELECT COUNT(*) FROM admin_phone_grants WHERE device_id = 'phone-g'")).scalar() == 1
        async with web_client(headers={**RW, **bearer(phone_bearer)}) as ph:
            assert (await ph.get("/api/admin/claim-requests")).status_code == 200
        # A switch (Sam → Alex) ends it: grant and the session it minted.
        r = await p.put("/api/devices/phone-g/person", json={"person_id": alex})
        assert r.status_code == 200 and r.json()["admin_ended"] is True and r.json()["refresh"] == "full"
        assert (await _sql("SELECT COUNT(*) FROM admin_phone_grants WHERE device_id = 'phone-g'")).scalar() == 0
        async with web_client(headers={**RW, **bearer(phone_bearer)}) as ph:
            assert (await ph.get("/api/admin/claim-requests")).status_code in (401, 403)
        assert {"type": "device_owner_changed", "device_id": "phone-g", "owner_person_id": alex} in rec.events
    # A browser signed in as admin says "this is not me": its own session ends.
    async with web_client(headers={**RW, **bearer(admin), "X-Device-Id": "browser-adm"}) as ab:
        await _reg(ab, "browser-adm", platform="browser")
        r = await ab.put("/api/devices/browser-adm/person", json={"person_id": sam})
        assert r.status_code == 200 and r.json()["admin_ended"] is None   # an admin's self-claim, nobody's before
        r = await ab.put("/api/devices/browser-adm/person", json={"person_id": None})
        assert r.status_code == 200 and r.json()["admin_ended"] is True
        assert (await ab.get("/api/admin/claim-requests")).status_code in (401, 403)
    # An admin elsewhere re-linking a device ends ITS grant, not the admin's.
    async with web_client() as c2:
        from domovoi.tests.auth_testkit import STRONG_PW

        r = await c2.post("/api/auth/login", json={"password": STRONG_PW})
        admin2 = r.json()["token"]
    async with _dev(token, "phone-h") as ph2, web_client(headers={**RW, **bearer(admin2)}) as adm:
        await _reg(ph2, "phone-h")
        await adm.put("/api/devices/phone-h/person", json={"person_id": sam})
        await _grant("phone-h")
        r = await adm.put("/api/devices/phone-h/person", json={"person_id": alex})
        assert r.status_code == 200
        assert (await _sql("SELECT COUNT(*) FROM admin_phone_grants WHERE device_id = 'phone-h'")).scalar() == 0
        assert (await adm.get("/api/admin/claim-requests")).status_code == 200
    _no_names(rec.events, "Sam", "Alex")


@requires_db
@pytest.mark.asyncio
async def test_a_keyed_row_is_never_given_another_key_by_registering(_db, clean) -> None:
    admin, token = await _house()
    async with _dev(token, "phone-k") as p:
        first = await _reg(p, "phone-k")
        assert first["device_key"]
        stored = (await _sql("SELECT device_key_hash FROM devices WHERE device_id = 'phone-k'")).scalar()
        _drop_key(p)
        for headers in ({}, bearer(admin), {"X-Domovoi-Claim-Key": "anything"}):
            r = await p.post("/api/devices/register", json={"device_id": "phone-k", "want_device_key": True},
                             headers=headers)
            assert r.status_code == 200 and r.json()["device_key"] is None and r.json()["device_key_ok"] is False
        assert (await _sql("SELECT device_key_hash FROM devices WHERE device_id = 'phone-k'")).scalar() == stored


# ─── The dashboard: the blocking refresh signs out of admin ──────────────

_RELOAD_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const [babelPath, srcPath] = process.argv.slice(2);
const Babel = require(babelPath);
const B = Babel.transform ? Babel : (Babel.default || global.Babel);
const code = B.transform(fs.readFileSync(srcPath, 'utf8'), { presets: ['react'] }).code;
(async () => {
  const seen = { logout: 0, reload: 0, overlay: null };
  const Auth = { token: 'tok', logout: async () => { seen.logout += 1; Auth.token = null; return true; } };
  const document = { createElement: () => ({ setAttribute() {}, style: {}, textContent: '' }),
                     body: { appendChild: (el) => { seen.overlay = el.textContent; } } };
  const window = { location: { reload: () => { seen.reload += 1; } } };
  const store = { 'domovoi-listener-person': '7', 'domovoi-player-recent': '[1,2]', 'domovoi.draftSeen.5': '1',
                  'srv1:domovoi-who-snooze': '1', 'domovoi-server': 'http://192.168.1.20:6369',
                  'domovoi-player-volume': '0.5', 'domovoi-listen-outbox': '[]' };
  const localStorage = {
    get length() { return Object.keys(store).length; },
    key: (i) => Object.keys(store)[i] || null,
    getItem: (k) => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; },
  };
  const sandbox = { window, document, Auth, console, setTimeout: (fn) => fn(), React: {}, localStorage };
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: 'claim_approval.jsx' });
  await window.claimBlockingReload('Sam');
  seen.kept = Object.keys(store).sort();
  process.stdout.write(JSON.stringify(seen));
})().catch((e) => { console.error(e && e.stack || e); process.exit(2); });
"""


def test_the_blocking_refresh_signs_out_of_admin(tmp_path) -> None:
    import shutil
    import subprocess

    node = shutil.which("node")
    assert node
    harness = tmp_path / "reload.js"
    harness.write_text(_RELOAD_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [node, str(harness), str(REPO / "web" / "static" / "vendor" / "babel" / "babel.min.js"),
         str(REPO / "web" / "static" / "claim_approval.jsx")],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    seen = json.loads(proc.stdout)
    assert seen == {"logout": 1, "reload": 1, "overlay": "Clearing Sam’s things from this browser…",
                    # the person's local things go; device settings and unsent listens stay
                    "kept": ["domovoi-listen-outbox", "domovoi-player-volume", "domovoi-server"]}


# ─── Review of 3eaa34a6 ──────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_key_replacement_ask_cant_take_a_live_device(_db, clean, rec) -> None:
    """Finding 1: anyone can name a keyed device's id and ask for a new key.
    The card says a yes signs that device out and never shows the code; a
    yes needs it typed; a key used in the last 24 hours is an admin's; the
    holder hears of it (ids only) and may say no, never yes. Finding 5: a
    device-key yes never keys a row whose person changed meanwhile."""
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        async with _dev(token, "phone-three") as three, _dev(token, "phone-one") as attacker, \
                web_client(headers={**RW, **bearer(admin)}) as adm:
            await _reg(three, "phone-three")
            await _sql("UPDATE devices SET owner_person_id = :p, owner_claimed_at = now() "
                       "WHERE device_id = 'phone-three'", p=sam)
            # The real phone-one is alive: its registration presents its key.
            await _reg(one, "phone-one")
            stamped = "SELECT device_key_used_at IS NOT NULL FROM devices WHERE device_id = 'phone-one'"
            assert (await _sql(stamped)).scalar() is True
            key_sql = "SELECT device_key_hash FROM devices WHERE device_id = 'phone-one'"
            real_key = (await _sql(key_sql)).scalar()

            r = await _ask(attacker, "phone-one", kind="device_key")
            assert r.status_code == 201, r.text
            rid, code = r.json()["id"], r.json()["match_code"]
            assert {"type": "device_key_replace_requested", "device_id": "phone-one", "request_id": rid} in rec.events
            [card] = (await three.get(f"/api/people/{sam}/claim-requests")).json()
            assert card["replaces_key"] is True and card["admin_only"] is True and card["match_code"] is None
            # A household approver can't say yes, even with the code.
            r = await three.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
            # The holder may refuse, never approve.
            r = await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 403 and r.json()["code"] == "claim_not_approver"
            r = await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})
            assert r.status_code == 200 and r.json()["status"] == "denied"
            assert (await _sql(key_sql)).scalar() == real_key
            assert (await adm.delete(f"/api/admin/claim-blocks/{sam}/phone-one")).json() == {"cleared": True}

            # Finding 5: the row's person changed after the ask: no key.
            rid2 = (await _ask(attacker, "phone-one", kind="device_key")).json()
            assert (await adm.put("/api/devices/phone-one/person", json={"person_id": None})).status_code == 200
            r = await adm.post(f"/api/claim-requests/{rid2['id']}/answer",
                               json={"answer": "yes", "code": rid2["match_code"]})
            assert r.status_code == 409 and r.json()["code"] == "claim_request_closed"
            assert (await _sql(key_sql)).scalar() == real_key

            # An admin with a live Bearer and the typed code can replace it.
            r3 = (await _ask(attacker, "phone-one", kind="device_key")).json()
            r = await adm.post(f"/api/claim-requests/{r3['id']}/answer", json={"answer": "yes"})
            assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch"
            r = await adm.post(f"/api/claim-requests/{r3['id']}/answer",
                               json={"answer": "yes", "code": r3["match_code"]})
            assert r.status_code == 200, r.text
            assert (await _sql(key_sql)).scalar() != real_key
    finally:
        await _close(one, two)
    _no_names(rec.events, "Sam", "Pixel")


@requires_db
@pytest.mark.asyncio
async def test_five_wrong_codes_close_a_key_replacement(_db, clean, rec) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        async with _dev(token, "phone-one") as asker, web_client(headers={**RW, **bearer(admin)}) as adm:
            r = await _ask(asker, "phone-one", kind="device_key")
            rid, code = r.json()["id"], r.json()["match_code"]
            wrong = "0000" if code != "0000" else "1111"
            for left in (4, 3, 2, 1):
                r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": wrong})
                assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch"
                assert f"{left} tries left" in r.json()["detail"]
            r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": wrong})
            assert r.status_code == 409 and r.json()["code"] == "claim_request_closed"
            # Closed for good: even the right code now.
            r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 409
            got = (await asker.get(f"/api/devices/phone-one/claim-requests/{rid}")).json()
            assert got["status"] == "closed" and got["closed_reason"] == "too_many_wrong_codes"
            assert {"type": "claim_request_answered", "request_id": rid, "device_id": "phone-one"} in rec.events
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_key_use_is_stamped_at_mint_and_on_requests_it_proves(_db, clean) -> None:
    chat_access._KEY_USE_STAMPED.clear()
    _, token = await _house()
    async with _dev(token, "phone-k") as p:
        key = (await _reg(p, "phone-k"))["device_key"]
        used = "SELECT device_key_used_at > now() - interval '1 minute' FROM devices WHERE device_id = 'phone-k'"
        assert (await _sql(used)).scalar() is True                     # at mint
        await _sql("UPDATE devices SET device_key_used_at = now() - interval '3 days' WHERE device_id = 'phone-k'")
        chat_access._KEY_USE_STAMPED.clear()
        p.cookies.clear()
        assert (await p.get("/api/chat/threads", headers={KEY_HEADER: key})).status_code == 200
        assert (await _sql(used)).scalar() is True                     # a request its key proved
        # At most once an hour per device: a second request writes nothing.
        await _sql("UPDATE devices SET device_key_used_at = now() - interval '3 days' WHERE device_id = 'phone-k'")
        assert (await p.get("/api/chat/threads", headers={KEY_HEADER: key})).status_code == 200
        assert (await _sql(used)).scalar() is False


@requires_db
@pytest.mark.asyncio
async def test_deleting_a_person_ends_admin_on_their_devices(_db, clean, rec) -> None:
    from domovoi import admin_auth

    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    async with _dev(token, "phone-s") as p:
        await _reg(p, "phone-s")
        assert (await p.put("/api/devices/phone-s/person", json={"person_id": sam})).status_code == 200
        phone_session = await _sign_in(p, "phone-s")
        grant_session = await _grant("phone-s")
    assert await _admin_ok(phone_session) and await _admin_ok(grant_session)
    async with web_client(headers={**RW, **bearer(admin)}) as adm:
        assert (await adm.delete(f"/api/people/{sam}")).status_code == 204
    assert not await _admin_ok(phone_session) and not await _admin_ok(grant_session)
    assert await _admin_ok(admin)
    row = (await _sql("SELECT owner_person_id, claim_key_hash FROM devices WHERE device_id = 'phone-s'")).one()
    assert row == (None, None)
    assert {"type": "device_owner_changed", "device_id": "phone-s", "owner_person_id": None} in rec.events
    # The voice "forget me" path deletes through PeopleRepository.delete,
    # which runs the same helper (no realtime event there: the core has no
    # socket hub; the device's next registration shows it nobody's).
    from domovoi.db.repositories import PeopleRepository
    from domovoi.db.session import SessionLocal

    alex = (await _people("Alex"))["Alex"]
    await _sql("UPDATE devices SET owner_person_id = :p WHERE device_id = 'phone-s'", p=alex)
    voice_grant = await _grant("phone-s")
    async with SessionLocal() as s:
        assert await PeopleRepository(s).delete(alex) == 1
        await s.commit()
    assert not await _admin_ok(voice_grant)
    assert (await _sql("SELECT COUNT(*) FROM admin_phone_grants WHERE device_id = 'phone-s'")).scalar() == 0
    assert admin_auth.end_admin_on_person_devices


@requires_db
@pytest.mark.asyncio
async def test_the_pre_setup_window_is_no_admin_here(_db, clean) -> None:
    """Finding 2 and 3: before setup (or after --reset-admin) nobody is an
    approver for being on the LAN, and the move is closed (501)."""
    sam = (await _people("Sam"))["Sam"]
    async with web_client() as a, web_client() as b, web_client() as anon:
        await _reg(a, "pre-a")
        a.headers["X-Device-Id"] = "pre-a"
        assert (await a.put("/api/devices/pre-a/person", json={"person_id": sam})).status_code == 200
        await _reg(b, "pre-b")
        b.headers["X-Device-Id"] = "pre-b"
        r = await _ask(b, "pre-b", person_id=sam)
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        assert (await anon.get(f"/api/people/{sam}/claim-requests")).status_code == 403
        r = await anon.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes"})
        assert r.status_code == 403 and r.json()["code"] == "claim_not_approver"
        r = await anon.post("/api/admin/devices/move", json={"from_device_id": "pre-a", "to_device_id": "pre-b"})
        assert r.status_code == 501


# ─── Admin sessions bound to their device (owner decision 2026-11-30) ─────


async def _sign_in(c, device_id: str | None) -> str:
    from domovoi import admin_auth
    from domovoi.tests.auth_testkit import STRONG_PW

    admin_auth.LOGIN_BACKOFF.reset()
    body: dict[str, Any] = {"password": STRONG_PW, "label": f"test {device_id}"}
    if device_id:
        body["device_id"] = device_id
    r = await c.post("/api/auth/login", json=body)
    assert r.status_code == 200, r.text
    return r.json()["token"]


async def _admin_ok(token: str | None = None, cookie: str | None = None) -> bool:
    from domovoi import admin_auth

    headers = {**RW, **(bearer(token) if token else {})}
    cookies = {admin_auth.COOKIE_NAME: cookie} if cookie else None
    async with web_client(headers=headers, cookies=cookies) as c:
        return (await c.get("/api/admin/claim-requests")).status_code == 200


@requires_db
@pytest.mark.asyncio
async def test_an_owner_change_ends_every_admin_session_on_that_device(_db, clean) -> None:
    from domovoi import admin_auth

    ids = await _people("Sam", "Alex")
    sam, alex = ids["Sam"], ids["Alex"]
    admin, token = await _house()
    async with _dev(token, "browser-x") as x, _dev(token, "browser-y") as y:
        await _reg(x, "browser-x", platform="browser")
        await _reg(y, "browser-y", platform="browser")
        x_token = await _sign_in(x, "browser-x")
        x_cookie = x.cookies.get(admin_auth.COOKIE_NAME)
        y_token = await _sign_in(y, "browser-y")
        bound = (await _sql("SELECT device_id FROM admin_sessions WHERE token_hash = :h",
                            h=admin_auth.token_sha256(x_token))).scalar()
        assert bound == "browser-x"
        # Its first claim (nobody's before): nothing ends.
        assert (await x.put("/api/devices/browser-x/person", json={"person_id": sam})).status_code == 200
        assert await _admin_ok(x_token) and await _admin_ok(cookie=x_cookie)
        # An admin elsewhere re-links it: every session signed in on it ends,
        # a closed tab's cookie included; other browsers' don't.
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            assert (await adm.put("/api/devices/browser-x/person", json={"person_id": alex})).status_code == 200
        assert not await _admin_ok(x_token)
        assert not await _admin_ok(cookie=x_cookie)
        assert await _admin_ok(y_token) and await _admin_ok(admin)


@requires_db
@pytest.mark.asyncio
async def test_a_password_change_signs_out_every_other_session(_db, clean) -> None:
    from domovoi import admin_auth
    from domovoi.tests.auth_testkit import STRONG_PW

    admin, token = await _house()
    async with _dev(token, "browser-x") as x:
        await _reg(x, "browser-x", platform="browser")
        x_token = await _sign_in(x, "browser-x")
    phone = await _grant("phone-g")
    async with web_client(headers=RW) as c:
        script = await _sign_in(c, None)                       # an unbound one (a script)
    assert all([await _admin_ok(x_token), await _admin_ok(phone), await _admin_ok(script)])
    admin_auth.LOGIN_BACKOFF.reset()
    async with web_client(headers={**RW, **bearer(admin)}) as adm:
        r = await adm.post("/api/auth/password",
                           json={"old_password": STRONG_PW, "new_password": "a-brand-new-password"})
    assert r.status_code == 200, r.text
    assert not await _admin_ok(x_token)
    assert not await _admin_ok(phone)
    assert not await _admin_ok(script)
    assert (await _sql("SELECT COUNT(*) FROM admin_phone_grants")).scalar() == 0
    # The session that just proved the old password and set the new one
    # stays (it is the one making the change).
    assert await _admin_ok(admin)


@requires_db
@pytest.mark.asyncio
async def test_an_unbound_session_from_before_ends_at_the_upgrade(_db, clean) -> None:
    from domovoi import admin_auth
    from domovoi.db.session import SessionLocal

    await _house()
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "DELETE FROM admin_sessions WHERE device_id IS NULL;" in sql
    async with SessionLocal() as s:
        old = await admin_auth.create_session(s, label="from 1.4")   # no device, like before V090
        await s.commit()
    assert await _admin_ok(old)
    # The upgrade's own statements for sessions (V090), run again.
    code = "\n".join(line for line in sql.splitlines() if not line.lstrip().startswith("--"))
    statements = [st.strip() for st in code.split(";")
                  if "admin_sessions" in st and "CREATE INDEX" not in st and st.strip()]
    assert len(statements) == 3, statements
    async with engine.begin() as conn:
        for st in statements:
            await conn.execute(text(st))
    assert not await _admin_ok(old)


# ─── Round 7 final pass ──────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_never_used_key_counts_as_in_use(_db, clean, monkeypatch) -> None:
    """R7F-CLAIMS-2: with own-device approval on, a key whose use was never
    stamped (NULL, as every key was right after the update before V090's
    backfill) is not "idle": only an admin may replace it."""
    monkeypatch.setattr(cr, "KEY_REPLACE_BY_OWN_DEVICES", True)
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        async with _dev(token, "phone-three") as three, _dev(token, "phone-one") as attacker, \
                web_client(headers={**RW, **bearer(admin)}) as adm:
            await _reg(three, "phone-three")
            await _sql("UPDATE devices SET owner_person_id = :p, owner_claimed_at = now() "
                       "WHERE device_id = 'phone-three'", p=sam)
            r = await _ask(attacker, "phone-one", kind="device_key")
            assert r.status_code == 201, r.text
            rid, code = r.json()["id"], r.json()["match_code"]
            await _sql("UPDATE devices SET device_key_used_at = NULL WHERE device_id = 'phone-one'")
            [card] = (await three.get(f"/api/people/{sam}/claim-requests")).json()
            assert card["replaces_key"] is True and card["admin_only"] is True
            r = await three.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 403 and r.json()["code"] == "claim_needs_admin"
            r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
            assert r.status_code == 200, r.text
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_a_nobodys_keyed_device_cant_be_claimed_by_its_id_alone(_db, clean, rec) -> None:
    """R7F-CLAIMS-1: a household device that names a keyed, nobody's
    device's id (without its key) can't make it someone's, by "This is me"
    or by a registration naming an owner, so it can't adopt the device's
    ownerless private chats and release it again. The device itself (its
    key), an admin, and a keyless 1.4.x row still claim as before."""
    ids = await _people("Sam", "Alex")
    sam, alex = ids["Sam"], ids["Alex"]
    admin, token = await _house()
    owner = "SELECT owner_person_id FROM devices WHERE device_id = :d"
    async with _dev(token, "browser-v") as victim, _dev(token, "browser-v") as attacker:
        got = await _reg(victim, "browser-v", platform="browser")
        assert got["device_key"]
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared) "
                   "VALUES ('private', 'browser-v', false)")
        r = await attacker.put("/api/devices/browser-v/person", json={"person_id": sam})
        assert r.status_code == 403, r.text
        # Refused as before; the words say why (owner, 2026-12-03).
        assert r.json()["code"] == "device_key_missing" and r.json()["update_app"] is False
        assert "browser didn't send the key" in r.json()["detail"]
        r = await attacker.post("/api/devices/register", json={
            "device_id": "browser-v", "platform": "browser", "want_device_key": True, "owner_person_id": sam,
        })
        assert r.status_code == 200 and r.json()["owner_person_id"] is None and r.json()["claim_key"] is None
        assert (await _sql(owner, d="browser-v")).scalar() is None
        assert (await _sql("SELECT owner_person_id FROM chat_threads")).scalar() is None
        assert rec.of("device_owner_changed") == []
        # The device itself, by its key: its first claim works.
        r = await victim.put("/api/devices/browser-v/person", json={"person_id": sam})
        assert r.status_code == 200 and r.json()["claim_key"], r.text
        # ... and its registration naming another person (a switch) works
        # with its key too.
        got = await _reg(victim, "browser-v", platform="browser", owner_person_id=alex)
        assert got["owner_person_id"] == alex
    # A keyless 1.4.x row named by its id: its first claim is as before.
    async with _dev(token, "old-phone-2") as old2:
        await _reg(old2, "old-phone-2", want=False)
        r = await old2.put("/api/devices/old-phone-2/person", json={"person_id": sam})
        assert r.status_code == 200 and r.json()["claim_key"], r.text
    # An admin still sets a nobody's keyed device's person.
    async with _dev(token, "browser-w") as w, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(w, "browser-w", platform="browser")
        r = await adm.put("/api/devices/browser-w/person", json={"person_id": alex})
        assert r.status_code == 200, r.text


@requires_db
@pytest.mark.asyncio
async def test_a_nobodys_keyless_device_with_chats_cant_be_claimed_by_its_id(_db, clean, rec) -> None:
    """R7F-CLAIMS-1, keyless case: a keyless row that is nobody's and owns
    private chats (a 1.4.x device, V086) can't be claimed by its id alone,
    by "This is me" or by a registration naming an owner, so nobody adopts
    its chats and releases it. A keyless row without chats still claims;
    an admin's claim, or the device's own after its key was approved,
    adopts the chats."""
    ids = await _people("Sam", "Alex", "Robin")
    sam, alex, robin = ids["Sam"], ids["Alex"], ids["Robin"]
    admin, token = await _house()
    chats = "SELECT owner_person_id FROM chat_threads WHERE owner_device_id = :d"
    owner = "SELECT owner_person_id FROM devices WHERE device_id = :d"
    async with _dev(token, "old-tab") as attacker, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(attacker, "old-tab", platform="browser", want=False)
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared) VALUES ('mine', 'old-tab', false)")
        r = await attacker.put("/api/devices/old-tab/person", json={"person_id": sam})
        assert r.status_code == 403, r.text
        assert "only that phone or browser itself, or an admin" in r.json()["detail"]
        r = await attacker.post("/api/devices/register", json={
            "device_id": "old-tab", "platform": "browser", "want_device_key": False, "owner_person_id": sam,
        })
        assert r.status_code == 200 and r.json()["owner_person_id"] is None and r.json()["claim_key"] is None
        assert (await _sql(owner, d="old-tab")).scalar() is None
        assert (await _sql(chats, d="old-tab")).scalar() is None
        assert rec.of("device_owner_changed") == []
        # An admin's claim adopts them.
        r = await adm.put("/api/devices/old-tab/person", json={"person_id": sam})
        assert r.status_code == 200, r.text
        assert (await _sql(chats, d="old-tab")).scalar() == sam

    # The device's own claim after an approved first key adopts them too.
    async with _dev(token, "old-phone") as old, web_client(headers={**RW, **bearer(admin)}) as adm:
        await _reg(old, "old-phone", want=False)
        await _sql("INSERT INTO chat_threads (title, owner_device_id, shared) VALUES ('p', 'old-phone', false)")
        assert (await old.put("/api/devices/old-phone/person", json={"person_id": alex})).status_code == 403
        ask = await _ask(old, "old-phone", kind="device_key")
        assert ask.status_code == 201, ask.text
        key, rid, code = ask.json()["device_key"], ask.json()["id"], ask.json()["match_code"]
        r = await adm.post(f"/api/claim-requests/{rid}/answer", json={"answer": "yes", "code": code})
        assert r.status_code == 200, r.text
        r = await old.put("/api/devices/old-phone/person", json={"person_id": alex}, headers={KEY_HEADER: key})
        assert r.status_code == 200 and r.json()["claim_key"], r.text
        assert (await _sql(chats, d="old-phone")).scalar() == alex

    # A keyless row without chats: its first claim is as before.
    async with _dev(token, "plain-old") as plain:
        await _reg(plain, "plain-old", want=False)
        r = await plain.put("/api/devices/plain-old/person", json={"person_id": robin})
        assert r.status_code == 200 and r.json()["claim_key"], r.text


@requires_db
@pytest.mark.asyncio
async def test_a_phone_without_its_key_is_told_to_update_the_app(_db, clean, rec) -> None:
    """Owner, 2026-12-03: a phone on an older app said "this is me" about
    itself and read "only that phone or browser itself, or an admin, can
    change whose it is". A keyed phone that names itself without its device
    key is still refused, and told to update the app (``update_app``), in
    words an app that doesn't know the code shows as they are."""
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    async with _dev(token, "pixel-old") as p, web_client(headers={**RW, **bearer(admin)}) as adm:
        assert (await _reg(p, "pixel-old", platform="android"))["device_key"]
        _drop_key(p)
        r = await p.put("/api/devices/pixel-old/person", json={"person_id": sam})
        assert r.status_code == 403, r.text
        body = r.json()
        assert body["code"] == "device_key_missing" and body["update_app"] is True
        assert "Update the Domovoi app" in body["detail"] and "only that phone" not in body["detail"]
        assert (await _sql("SELECT owner_person_id FROM devices WHERE device_id = 'pixel-old'")).scalar() is None
        assert rec.of("device_owner_changed") == []
        # An admin is never refused this way.
        r = await adm.put("/api/devices/pixel-old/person", json={"person_id": sam})
        assert r.status_code == 200, r.text


# ─── A browser that lost its key (2026-12-30) ────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_waiting_key_ask_is_known_as_the_callers_own_and_a_no_only_takes_it_back(_db, clean, rec) -> None:
    """The registration and the admin's list say which ask is the caller's
    own (by the key it was handed, never by the id alone); its asker's "no"
    cancels it and blocks nothing."""
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    try:
        _drop_key(one)
        r = await _ask(one, "phone-one", kind="device_key")
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        assert 0 < r.json()["expires_in"] <= cr.REQUEST_TTL_SEC
        req = (await _reg(one, "phone-one"))["device_key_pending"]["request"]
        assert req["id"] == rid and req["status"] == "pending" and 0 < req["expires_in"] <= cr.REQUEST_TTL_SEC
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            [card] = (await adm.get("/api/admin/claim-requests")).json()["requests"]
            assert card["this_browser"] is False
        [card] = (await one.get("/api/admin/claim-requests",
                                headers={"X-Domovoi-Device-Id": "phone-one", **bearer(admin)})).json()["requests"]
        assert card["this_browser"] is True and card["match_code"] is None
        # The same id without that key is not "this browser", and its "no"
        # is judged as anyone's.
        async with _dev(token, "phone-one") as stranger:
            [card] = (await stranger.get("/api/admin/claim-requests", headers=bearer(admin))).json()["requests"]
            assert card["this_browser"] is False
            r = await stranger.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"})
            assert r.status_code == 403, r.text
        r = await one.post(f"/api/claim-requests/{rid}/answer", json={"answer": "no"}, headers=bearer(admin))
        assert r.status_code == 200 and r.json() == {"id": rid, "status": "cancelled"}, r.text
        assert (await _sql("SELECT COUNT(*) FROM claim_blocks")).scalar() == 0
        assert {"type": "claim_request_answered", "request_id": rid, "device_id": "phone-one"} in rec.events
        assert (await _ask(one, "phone-one", kind="device_key")).status_code == 201
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_a_good_key_cookie_is_renewed_and_a_lost_one_is_logged_without_it(_db, clean, caplog) -> None:
    caplog.set_level("INFO", logger="web.backend.api.devices")
    _, token = await _house()
    async with _dev(token, "browser-renew") as c:
        await _reg(c, "browser-renew", platform="browser")
        key = key_cookie(c)
        r = await c.post("/api/devices/register", json={"device_id": "browser-renew", "want_device_key": True})
        assert r.json()["device_key"] is None and r.json()["device_key_ok"] is True
        [again] = [h for h in r.headers.get_list("set-cookie") if h.startswith(chat_access.DEVICE_KEY_COOKIE)]
        assert key in again and "max-age=34560000" in again.lower() and "httponly" in again.lower()
        # A key sent in a header (an app) sets no cookie.
        _drop_key(c)
        r = await c.post("/api/devices/register", json={"device_id": "browser-renew", "want_device_key": True},
                         headers={KEY_HEADER: key})
        assert not [h for h in r.headers.get_list("set-cookie") if h.startswith(chat_access.DEVICE_KEY_COOKIE)]
        _drop_key(c)
        assert (await _reg(c, "browser-renew", platform="browser"))["device_key_ok"] is False
    line = "device browser-renew: its key was not presented: it sent no key cookie"
    assert caplog.text.count(line) == 1
    # Lost again after a good key: logged again.
    async with _dev(token, "browser-renew") as c:
        await c.post("/api/devices/register", json={"device_id": "browser-renew", "want_device_key": True},
                     headers={KEY_HEADER: key})
        await _reg(c, "browser-renew", platform="browser")
    assert caplog.text.count(line) == 2
    assert key not in caplog.text


# ─── The one-press yes on the asking browser (owner, 2026-12-31) ─────────


@requires_db
@pytest.mark.asyncio
async def test_only_a_signed_in_admin_on_the_asking_browser_needs_no_code(_db, clean, rec) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    key_sql = "SELECT device_key_hash FROM devices WHERE device_id = 'phone-one'"
    mine = {"X-Domovoi-Device-Id": "phone-one"}
    boss = {**mine, **bearer(admin)}
    try:
        old = key_cookie(one)
        _drop_key(one)
        ask = (await _ask(one, "phone-one", kind="device_key")).json()
        url = f"/api/claim-requests/{ask['id']}/answer"
        before = (await _sql(key_sql)).scalar()

        async def refused(client, headers, status=403, **body):
            r = await client.post(url, json={"answer": "yes", **body}, headers=headers)
            assert r.status_code == status, r.text
            assert (await _sql(key_sql)).scalar() == before

        # The asking browser without an admin sign-in: not at all, code or not.
        await refused(one, mine)
        await refused(one, mine, code=ask["match_code"])
        async with web_client(headers={**RW, **bearer(admin)}) as adm:
            # Another browser's admin still types the code, whatever it says
            # about itself.
            # (Naming the asker without its key: said, and not counted.)
            await refused(adm, mine, status=409)
            await refused(adm, mine, status=409, same_browser=True, this_browser=True)
            await refused(adm, bearer(admin))
        async with _dev(token, "phone-one") as other:
            # The same id with the OLD key: not the asking browser.
            await refused(other, {**boss, KEY_HEADER: old}, status=409)
        # The ask's key sent as a header is not the browser's cookie.
        async with _dev(token, "phone-one") as script:
            await refused(script, {**boss, KEY_HEADER: ask["device_key"]}, status=409)
        wrong = "SELECT wrong_codes FROM claim_requests WHERE id = :i"
        assert (await _sql(wrong, i=ask["id"])).scalar() == 1
        # Only the yes that didn't name the asker counted. A fresh ask:
        _drop_key(one)
        await _sql("UPDATE claim_requests SET status = 'cancelled' WHERE status = 'pending'")
        ask = (await _ask(one, "phone-one", kind="device_key")).json()
        url = f"/api/claim-requests/{ask['id']}/answer"
        # The right cookie, but the page names another device, or none.
        # (It holds the key, so it typed nothing to get wrong: not counted.)
        await refused(one, {**bearer(admin), "X-Domovoi-Device-Id": "phone-two"}, status=409)
        await refused(one, bearer(admin), status=409)
        assert (await _sql("SELECT wrong_codes FROM claim_requests WHERE id = :i", i=ask["id"])).scalar() == 0
        [card] = (await one.get("/api/admin/claim-requests", headers=bearer(admin))).json()["requests"]
        assert card["this_browser"] is False      # so the card asks for the code
        r = await one.post(url, json={"answer": "yes"}, headers=boss)
        assert r.status_code == 200 and r.json()["status"] == "approved", r.text
        assert (await _sql(key_sql)).scalar() != before
        assert (await _reg(one, "phone-one"))["device_key_ok"] is True
        # Answered once: it can't be pressed again.
        r = await one.post(url, json={"answer": "yes"}, headers=boss)
        assert r.status_code == 409, r.text
    finally:
        await _close(one, two)


@requires_db
@pytest.mark.asyncio
async def test_the_one_press_yes_needs_an_ask_still_waiting(_db, clean) -> None:
    sam = (await _people("Sam"))["Sam"]
    admin, token = await _house()
    one, two = await _linked_pair(token, sam)
    boss = {"X-Domovoi-Device-Id": "phone-one", **bearer(admin)}
    try:
        _drop_key(one)
        ask = (await _ask(one, "phone-one", kind="device_key")).json()
        await _sql("UPDATE claim_requests SET expires_at = now() - interval '1 second'")
        url = f"/api/claim-requests/{ask['id']}/answer"
        r = await one.post(url, json={"answer": "yes"}, headers=boss)
        assert r.status_code == 409 and r.json()["code"] == "claim_request_closed", r.text
        # Without the ask's cookie: closed all the same, and an empty code is
        # still a typed one.
        _drop_key(one)
        r = await one.post(url, json={"answer": "yes"}, headers=boss)
        assert r.status_code == 409 and r.json()["code"] == "claim_request_closed", r.text
        ask = (await _ask(one, "phone-one", kind="device_key")).json()
        _drop_key(one)
        url = f"/api/claim-requests/{ask['id']}/answer"
        r = await one.post(url, json={"answer": "yes"}, headers=boss)
        assert r.status_code == 409 and r.json()["code"] == "claim_code_needed", r.text
        r = await one.post(url, json={"answer": "yes", "code": ""}, headers=boss)
        assert r.status_code == 403 and r.json()["code"] == "claim_code_mismatch", r.text
    finally:
        await _close(one, two)

