"""Chats follow a signed-in person (V133, owner decision 2026-12-28).

A TEXT chat made on a device whose sign-in is confirmed is listed, and
fully owned, on that person's other confirmed devices. These pin the rule
(DB-free), who becomes confirmed and who doesn't, what clears it, what
never follows, and the update's backfill. Every route with a chat id is
checked for a follower and a non-follower in
test_chat_access_enumeration.py.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text

from domovoi import chat_access, phone_voice
from domovoi.chat_access import Action, Thread, Viewer
from domovoi.db.session import engine, session_scope
from domovoi.tests.auth_testkit import (
    HEADER,
    _db,  # noqa: F401 — fixture
    bearer,
    db_device_token,
    web_client,
)
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_claim_approval import (
    _ask,
    _close,
    _dev,
    _house,
    _people,
    _reg,
    clean,  # noqa: F401 — fixture
    rec,  # noqa: F401 — fixture
)
from web.backend.api import devices as devices_api

MIGRATION = Path(__file__).resolve().parents[1] / "db" / "migrations" / "V133__chats_follow_person.sql"
REPO = Path(__file__).resolve().parents[2]


# ═══ The rule (DB-free) ═══════════════════════════════════════════════════

FOLLOWED = Thread(id=1, owner_device_id="dev-a", shared=False, private_columns=True,
                  owner_person_id=7, person_columns=True, follow_person_id=7)
STAYS = Thread(id=2, owner_device_id="dev-a", shared=False, private_columns=True,
               owner_person_id=7, person_columns=True)
FOLLOWER = Viewer(device_id="dev-b", person_id=7, follow_person_id=7)


def test_a_follower_is_the_owner_of_a_followed_chat_only() -> None:
    for action in Action:
        assert chat_access.decide(FOLLOWER, FOLLOWED, action) is None, action
        assert chat_access.decide(FOLLOWER, STAYS, action).status == 404, action
    flags = chat_access.flags(FOLLOWER, FOLLOWED)
    assert flags["mine"] and flags["follows"] and flags["can_delete"] and not flags["admin_view"]
    assert chat_access.flags(Viewer(device_id="dev-a", person_id=7), STAYS)["follows"] is False


@pytest.mark.parametrize("viewer", [
    Viewer(device_id="dev-b", person_id=7),                                        # unconfirmed
    Viewer(device_id="dev-b", person_id=8, follow_person_id=8),                    # another person
    Viewer(device_id="dev-b", person_id=7, follow_person_id=7, shared_screen=True),
    Viewer(person_id=7, follow_person_id=7),                                       # keyless
    Viewer(),
])
def test_who_a_followed_chat_stays_hidden_from(viewer: Viewer) -> None:
    for action in Action:
        assert chat_access.decide(viewer, FOLLOWED, action).status == 404, (viewer, action)


def test_an_admin_without_the_link_still_only_reads() -> None:
    admin = Viewer(device_id="dev-admin", admin=True, person_id=9, follow_person_id=9)
    assert chat_access.decide(admin, FOLLOWED, Action.WRITE).code == "admin_read_only"
    assert chat_access.decide(admin, FOLLOWED, Action.READ) is None


def test_the_migration() -> None:
    sql = MIGRATION.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS chats_person_id  BIGINT" in sql
    assert "ADD COLUMN IF NOT EXISTS follow_person_id BIGINT" in sql
    # Only devices are backfilled: an old chat is never given a person.
    updates = re.findall(r"^UPDATE (\w+)", sql, re.M)
    assert updates == ["devices"]


def test_only_the_two_typed_chat_routes_make_a_following_chat() -> None:
    """"No, only text chats": a voice delivery or a letter never follows."""
    found = []
    for base in ("domovoi", "web/backend"):
        for p in (REPO / base).rglob("*.py"):
            if "/tests/" in p.as_posix() or p.name == "chat_access.py":
                continue
            if "follow=True" in p.read_text(encoding="utf-8"):
                found.append(p.name)
    assert sorted(found) == ["chat.py", "chat_documents.py"]


# ═══ DB-backed ════════════════════════════════════════════════════════════


async def _value(q: str, **p) -> Any:
    async with engine.begin() as conn:
        return (await conn.execute(text(q), p)).scalar_one_or_none()


async def _run(q: str, **p) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(q), p)


class _House:
    """A claimed house (unless ``claimed=False``) and its open clients."""

    def __init__(self) -> None:
        self.clients: list[Any] = []
        self.admin = self.token = ""

    async def open(self, *, claimed: bool = True) -> "_House":
        if claimed:
            self.admin, self.token = await _house()
        else:
            self.token = await db_device_token()
        return self

    async def device(self, name: str) -> Any:
        # Before setup there is no household token to send.
        c = web_client(headers={"X-Requested-With": "t", "X-Device-Id": name,
                                **({HEADER: self.token} if self.token else {})})
        await c.__aenter__()
        self.clients.append(c)
        await _reg(c, name, name=name)
        return c

    async def close(self) -> None:
        await _close(*self.clients)


async def _sign_in(c: Any, dev: str, person: int | None, headers: dict[str, str] | None = None) -> dict:
    r = await c.put(f"/api/devices/{dev}/person", json={"person_id": person}, headers=headers or {})
    assert r.status_code == 200, r.text
    return r.json()


async def _approve(asker: Any, asker_id: str, approver: Any, person: int) -> dict:
    """The asker asks, the approver says yes, the asker collects."""
    r = await _ask(asker, asker_id, person_id=person)
    assert r.status_code == 201, r.text
    req = r.json()["id"]
    r = await approver.post(f"/api/claim-requests/{req}/answer", json={"answer": "yes"})
    assert r.status_code == 200, r.text
    r = await asker.get(f"/api/devices/{asker_id}/claim-requests/{req}")
    assert r.status_code == 200, r.text
    return r.json()


async def _chat(c: Any, title: str = "Plans") -> int:
    r = await c.post("/api/chat/threads", json={"title": title})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _ids(c: Any, **params) -> list[int]:
    r = await c.get("/api/chat/threads", params=params)
    assert r.status_code == 200, r.text
    return [t["id"] for t in r.json()["threads"]]


async def _confirmed(device_id: str) -> bool:
    return bool(await _value(
        "SELECT chats_person_id IS NOT NULL AND chats_person_id = owner_person_id "
        "FROM devices WHERE device_id = :d", d=device_id))


async def _sam() -> int:
    return (await _people("Sam", "Alex"))["Sam"]


@requires_db
@pytest.mark.asyncio
async def test_new_chats_show_on_both_confirmed_devices_until_sign_out(_db, clean, rec) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one, two = await h.device("phone-one"), await h.device("phone-two")
        old = await _chat(one, "Before signing in")
        assert (await _sign_in(one, "phone-one", sam))["chats_follow"] is True
        done = await _approve(two, "phone-two", one, sam)
        assert done["device"]["chats_follow"] is True

        a, b = await _chat(one, "Groceries"), await _chat(two, "Homework")
        assert set(await _ids(one)) == {old, a, b}
        assert set(await _ids(two)) == {a, b}, "an older chat stays where it was made"
        assert await _ids(two, q="Groc") == [a]
        r = await two.get(f"/api/chat/threads/{a}/messages")
        assert r.status_code == 200 and r.json()["thread"]["follows"] is True
        assert r.json()["thread"]["mine"] is True
        r = await two.patch(f"/api/chat/threads/{a}", json={"title": "Shopping"})
        assert r.status_code == 200, r.text
        assert (await two.get(f"/api/chat/threads/{old}/messages")).status_code == 404

        # The person's device list says which sign-ins are confirmed.
        rows = (await one.get(f"/api/people/{sam}/devices")).json()
        assert {r["device_id"]: r["chats_follow"] for r in rows} == {"phone-one": True, "phone-two": True}

        # Sign-out stops the listing on the very next request.
        assert (await _sign_in(two, "phone-two", None))["chats_follow"] is False
        assert await _ids(two) == []
        for r in (await two.get(f"/api/chat/threads/{a}/messages"),
                  await two.patch(f"/api/chat/threads/{a}", json={"title": "x"}),
                  await two.delete(f"/api/chat/threads/{a}")):
            assert r.status_code == 404, r.text
        # The other person's device may delete a chat made on the signed-out one.
        r = await one.delete(f"/api/chat/threads/{b}")
        assert r.status_code in (200, 204), r.text
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_picking_a_name_never_opens_chats_that_exist(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one, two = await h.device("phone-one"), await h.device("phone-two")
        await _sign_in(one, "phone-one", sam)
        a = await _chat(one)
        await _sign_in(one, "phone-one", None)          # nobody is linked to Sam now
        assert (await _sign_in(two, "phone-two", sam))["chats_follow"] is False
        assert await _ids(two) == []
        assert (await two.get(f"/api/chat/threads/{a}/messages")).status_code == 404
        # What the unconfirmed device makes stays on it.
        mine = await _chat(two, "On two only")
        assert await _value("SELECT follow_person_id FROM chat_threads WHERE id = :t", t=mine) is None
        # The first device signs in again: needs a yes; an unconfirmed
        # approver confirms nothing.
        done = await _approve(one, "phone-one", two, sam)
        assert done["device"]["chats_follow"] is False
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_an_admin_link_confirms_only_with_no_other_confirmed_device(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one, tablet = await h.device("phone-one"), await h.device("tablet-one")
        await _sign_in(one, "phone-one", sam)
        a = await _chat(one)
        admin = bearer(h.admin)
        out = await _sign_in(tablet, "tablet-one", sam, admin)
        assert out["chats_follow"] is False
        assert await _ids(tablet) == []
        # With Sam's confirmed device gone, the admin's link confirms. (Done
        # from the tablet: changing a device's person ends the admin sign-in
        # made on that device.)
        await _sign_in(tablet, "phone-one", None, admin)
        out = await _sign_in(tablet, "tablet-one", sam, admin)
        assert out["chats_follow"] is True and await _ids(tablet) == [a]
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_before_setup_nobody_is_an_admin_for_confirming(_db, clean) -> None:
    """After --reset-admin the claim rules treat everyone as admin; that must
    not open anyone's chats."""
    sam = await _sam()
    h = await _House().open(claimed=False)
    try:
        one, two = await h.device("phone-one"), await h.device("phone-two")
        # Nothing confirms before setup, even with nothing to disclose.
        assert (await _sign_in(one, "phone-one", sam))["chats_follow"] is False
        await _run("UPDATE devices SET chats_person_id = owner_person_id WHERE device_id = 'phone-one'")
        a = await _chat(one)
        assert (await _sign_in(two, "phone-two", sam))["chats_follow"] is False
        assert await _ids(two) == []
        # Even after unlinking the real device first.
        await _sign_in(two, "phone-one", None)
        await _sign_in(two, "phone-two", None)
        assert (await _sign_in(two, "phone-two", sam))["chats_follow"] is False
        assert (await two.get(f"/api/chat/threads/{a}/messages")).status_code == 404
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_a_new_key_a_shared_screen_and_a_deleted_person_clear_it(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one, two = await h.device("phone-one"), await h.device("phone-two")
        await _sign_in(one, "phone-one", sam)
        await _approve(two, "phone-two", one, sam)
        assert await _confirmed("phone-two")
        # A replaced device key (an admin's yes to a lost-key ask).
        async with session_scope() as s:
            prior = (await s.execute(text(
                "SELECT device_key_hash FROM devices WHERE device_id = 'phone-two'"))).scalar_one()
            assert await devices_api.place_device_key(s, "phone-two", "f" * 64, prior, sam)
        assert not await _confirmed("phone-two")
        admin = bearer(h.admin)
        r = await one.patch("/api/devices/phone-one/shared-screen", json={"shared_screen": True}, headers=admin)
        assert r.status_code == 200 and r.json()["chats_follow"] is False, r.text
        assert await _value("SELECT chats_person_id FROM devices WHERE device_id = 'phone-one'") is None
        r = await one.patch("/api/devices/phone-one/shared-screen", json={"shared_screen": False}, headers=admin)
        await _sign_in(one, "phone-one", sam, admin)
        assert await _confirmed("phone-one")
        r = await one.delete(f"/api/people/{sam}", headers=admin)
        assert r.status_code in (200, 204), r.text
        assert await _value("SELECT COUNT(*) FROM devices WHERE chats_person_id IS NOT NULL") == 0
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_what_never_follows(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one = await h.device("phone-one")
        nobody = await _chat(one, "Made signed in as nobody")
        await _sign_in(one, "phone-one", sam)
        # Adopted when a nobody's device takes a person: stays on it.
        assert await _value("SELECT owner_person_id FROM chat_threads WHERE id = :t", t=nobody) == sam
        assert await _value("SELECT follow_person_id FROM chat_threads WHERE id = :t", t=nobody) is None
        # A voice-made chat (a "Photos: …" delivery) asks for no follow.
        async with session_scope() as s:
            cols, _vals, _extra = await chat_access.create_columns(s, "phone-one", False)
            assert "follow_person_id" not in cols
            cols, _vals, _extra = await chat_access.create_columns(s, "phone-one", False, follow=True)
            assert "follow_person_id" in cols
        # Away chat and the core's hop give the same answer as home.
        async with session_scope() as s:
            assert (await chat_access.viewer_for_device(s, "phone-one")).follow_person_id == sam
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_the_update_confirms_sign_ins_and_touches_no_chat(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        own = await h.device("phone-own")
        await h.device("phone-admin")
        await h.device("phone-screen")
        await _sign_in(own, "phone-own", sam)
        # An admin setting ANOTHER device's person: no claim time.
        await _sign_in(own, "phone-admin", sam, bearer(h.admin))
        await _sign_in(own, "phone-screen", sam, bearer(h.admin))
        chat = await _chat(own)
        await _run("UPDATE devices SET chats_person_id = NULL")
        await _run("UPDATE chat_threads SET follow_person_id = NULL")
        await _run("UPDATE devices SET shared_screen = true, owner_claimed_at = now(), claim_key_hash = 'h1' "
                   "WHERE device_id = 'phone-screen'")
        # A link made on another device before setup: stamped, but no claim key.
        await _run("UPDATE devices SET owner_claimed_at = now() WHERE device_id = 'phone-admin'")
        backfill = MIGRATION.read_text(encoding="utf-8")
        await _run(backfill[backfill.index("UPDATE devices"):].rstrip().rstrip(";"))
        assert await _confirmed("phone-own")
        assert not await _confirmed("phone-admin")
        assert not await _confirmed("phone-screen")
        assert await _value("SELECT follow_person_id FROM chat_threads WHERE id = :t", t=chat) is None
        # A device key an admin placed after the claim: not confirmed.
        await _run("UPDATE devices SET chats_person_id = NULL")
        await _run(
            "INSERT INTO claim_requests (id, kind, person_id, asker_device_id, asker_name, asker_kind, "
            "match_code, key_hash, expires_at, status, answered_at, answered_by_admin, collected_at) VALUES "
            "('cr_backfill', 'device_key', :p, 'phone-own', 'x', 'phone', '1234', 'h2', now(), 'collected', "
            "now(), true, now() + interval '1 second')", p=sam)
        await _run(backfill[backfill.index("UPDATE devices"):].rstrip().rstrip(";"))
        assert not await _confirmed("phone-own")
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_an_admin_saying_yes_from_their_own_confirmed_phone_counts(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one, two = await h.device("phone-one"), await h.device("phone-two")
        await _sign_in(one, "phone-one", sam)
        r = await _ask(two, "phone-two", person_id=sam)
        req = r.json()["id"]
        r = await one.post(f"/api/claim-requests/{req}/answer", json={"answer": "yes"}, headers=bearer(h.admin))
        assert r.status_code == 200, r.text
        done = (await two.get(f"/api/devices/phone-two/claim-requests/{req}")).json()
        assert done["device"]["chats_follow"] is True
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_a_chat_started_with_the_mic_stays_on_its_device(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one = await h.device("phone-one")
        await _sign_in(one, "phone-one", sam)
        spoken, typed = await _chat(one), await _chat(one)
        await _run("INSERT INTO chat_messages (thread_id, role, content) VALUES (:t, 'user', 'typed first')",
                   t=typed)
        for t in (spoken, typed):
            await phone_voice._write_turn(
                thread_id=t, device_id="phone-one", transcript="said aloud", reply="ok",
                speaker_person_id=None, speaker_confidence=None, model=None, error=None, stats={})
        follow = "SELECT follow_person_id FROM chat_threads WHERE id = :t"
        assert await _value(follow, t=spoken) is None
        assert await _value(follow, t=typed) == sam
    finally:
        await h.close()


@requires_db
@pytest.mark.asyncio
async def test_a_keyless_caller_never_follows(_db, clean) -> None:
    sam = await _sam()
    h = await _House().open()
    try:
        one = await h.device("phone-one")
        await _sign_in(one, "phone-one", sam)
        a = await _chat(one)
        async with _dev(h.token, "phone-one") as keyless:
            keyless.cookies.clear()
            assert a not in await _ids(keyless)
            assert (await keyless.get(f"/api/chat/threads/{a}/messages",
                                      headers={HEADER: h.token})).status_code == 404
    finally:
        await h.close()
