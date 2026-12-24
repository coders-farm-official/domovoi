"""Typed chat does what the house does (1.5.0): ``POST /v1/phone/text``
(domovoi/phone_voice.py ``run_phone_text_turn``) and the typed send's
router hop (web/backend/api/chat.py ``_router_turn``).

The owner typed "Please announce that Alex, Sam and Jo need another shot",
then "Announce that", then "Announce it to the rooms please" into the
dashboard chat; the chat model answered "I'll let them know…" and nothing
was announced: typed chat never reached the router. Pinned here:

* the core's text turn: the same router as the chat mic, the phone's
  session per thread, the reply row (``source = 'typed'``, ``model_role =
  'action'``), the device's person, the private-chats rule, fixed lines for
  a satellite's setting and for media with no player, ``fast_paths_only``
  (no model is ever asked, the chat's own handlers never run);
* the announce sequence ("announce that" and "announce it to the rooms"
  make the last announcement again, never the words "that" or "it to the
  rooms please"), a timer, a list, music;
* the web send: house commands go to the core and its reply is the
  house's; the core down, busy or refusing is a fixed line, never the
  model; plain questions, memory, print, photo search and house facts stay
  the chat's; "try again" is never offered on an action row;
* away chat (web/backend/away_bridge.py) reaches the same hop, as the phone
  its away key proved;
* the chat prompt's no-claims sentence.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi import admin_auth, chat_access, phone_voice
from domovoi.chat_access import Viewer
from domovoi.clients import mpd as mpd_mod
from domovoi.clients import ollama
from domovoi.db.session import SessionLocal
from domovoi.handlers.intercom import WHAT_TO_ANNOUNCE_TEXT
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import _db  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db

PHONE = "android-typed1"
ROOM = "phone-android-typed1"
SHOT = "Please announce that Alex, Sam and Jo need another shot"


# ─── Fixtures ─────────────────────────────────────────────────────────────


class _Satellite:
    """A room's live session: records what it is asked to announce."""

    def __init__(self) -> None:
        self.said: list[str] = []

    async def announce(self, message: str, kind: str = "user", **_kw) -> None:
        self.said.append(message)


@pytest.fixture
async def own_threads():
    """The chats a test makes are deleted after it: a household-shared one
    left behind would show in every later test's chat list."""
    async with SessionLocal() as s:
        before = (await s.execute(text("SELECT COALESCE(max(id), 0) FROM chat_threads"))).scalar_one()
    yield
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM chat_threads WHERE id > :b"), {"b": before})
        await s.commit()


@pytest.fixture
def open_gate(own_threads):
    core_app.dependency_overrides[admin_auth.require_device_after_setup] = lambda: None
    phone_voice.reset_for_tests()
    yield
    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    phone_voice.reset_for_tests()


@pytest.fixture
def rooms(monkeypatch):
    """Two rooms with live satellites, for the intercom."""
    sats = {"kitchen": _Satellite(), "office": _Satellite()}
    monkeypatch.setattr(mpd_mod, "_room_ports", {"kitchen": (6651, 8051), "office": (6652, 8052)})
    monkeypatch.setattr(core_app.state, "active_sessions", dict(sats), raising=False)
    # What the streaming layer keeps on a running core (drop-in reads it).
    monkeypatch.setattr(core_app.state, "satellite_full_duplex", {}, raising=False)
    monkeypatch.setattr(core_app.state, "active_dropins", {}, raising=False)
    return sats


async def _fanned_out() -> None:
    """Let the intercom's background announcements run."""
    for _ in range(5):
        await asyncio.sleep(0)
    if phone_voice._BACKGROUND:
        await asyncio.gather(*list(phone_voice._BACKGROUND), return_exceptions=True)


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test")


async def _thread(*, owner: str | None = None, shared: bool = True) -> int:
    async with SessionLocal() as s:
        tid = (await s.execute(text("INSERT INTO chat_threads (title) VALUES (NULL) RETURNING id"))).scalar_one()
        if await chat_access.has_private_columns(s):
            await s.execute(text("UPDATE chat_threads SET shared = :sh, owner_device_id = :o WHERE id = :t"),
                            {"sh": shared, "o": owner, "t": tid})
        await s.commit()
    return int(tid)


async def _rows(thread_id: int) -> list[dict[str, Any]]:
    async with SessionLocal() as s:
        rows = (await s.execute(text(
            "SELECT id, role, content, source, stats FROM chat_messages WHERE thread_id = :t ORDER BY id"
        ), {"t": thread_id})).mappings().all()
    return [dict(r) for r in rows]


def _keyless(thread_id: int) -> str:
    """The only phone_id a keyless typed caller may name: its chat's own
    session (round 7 R7-CHAT-3), as the web names it."""
    return f"chat-{thread_id}"


async def _text(c: AsyncClient, thread_id: int, said: str, **extra: Any) -> dict[str, Any]:
    body = {"text": said, "phone_id": _keyless(thread_id), "thread_id": thread_id, **extra}
    r = await c.post("/v1/phone/text", json=body)
    assert r.status_code == 200, r.text
    return r.json()


async def _device(device_id: str, *, person: str | None = None, shared_screen: bool = False) -> int | None:
    async with SessionLocal() as s:
        pid = None
        if person is not None:
            pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                                   {"n": person})).scalar_one()
        await s.execute(text(
            "INSERT INTO devices (device_id, name, owner_person_id, shared_screen) VALUES (:d, :d, :p, :sc)"
        ), {"d": device_id, "p": pid, "sc": shared_screen})
        await s.commit()
    return pid


# ─── The core's text turn ─────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_announce_sequence(db_session, open_gate, rooms) -> None:
    shot = "Alex, Sam and Jo need another shot"
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, SHOT)
        await _fanned_out()
        assert first["handled"] is True and first["matched_handler"] == "intercom", first
        # Typed, every announcement is read back first (owner, 2026-11-29);
        # "that" introduces what is said; it is not said.
        assert first["reply"] == _read_back(shot)
        assert all(sat.said == [] for sat in rooms.values())
        yes = await _text(c, tid, "yes")
        await _fanned_out()
        assert yes["reply"] == "Broadcasting to the house."
        assert rooms["kitchen"].said == rooms["office"].said == [shot]

        # A pointer at it reads it back again, in this phone's session for the thread.
        again = await _text(c, tid, "Announce that")
        assert again["matched_handler"] == "intercom" and again["session_id"] == first["session_id"]
        assert again["reply"] == _read_back(shot)
        await _text(c, tid, "yes")
        await _fanned_out()
        rooms_again = await _text(c, tid, "Announce it to the rooms please")
        assert rooms_again["reply"] == _read_back(shot)
        done = await _text(c, tid, "yes")
        await _fanned_out()
        assert done["reply"] == "Broadcasting to the house."
    for sat in rooms.values():
        assert sat.said == [shot] * 3   # never "that", never "it to the rooms please"

    rows = await _rows(tid)
    assert [r["role"] for r in rows] == ["user", "assistant"] * 6
    assert {r["source"] for r in rows} == {"typed"}
    reply = rows[1]
    assert reply["stats"]["model_role"] == "action"
    assert reply["stats"]["matched_handler"] == "intercom" and reply["stats"]["matched_path"] == "fast"
    async with SessionLocal() as s:
        logged = (await s.execute(text("SELECT room_id, transcript FROM intents_log ORDER BY id"))).all()
    assert [r[0] for r in logged] == [f"phone-{_keyless(tid)}"] * 6


@requires_db
@pytest.mark.asyncio
async def test_announce_that_with_nothing_announced_asks_what(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "Announce that")
        await _fanned_out()
        assert body["reply"] == "What should I announce?" == WHAT_TO_ANNOUNCE_TEXT
        assert body["expect_followup"] is True
        assert all(sat.said == [] for sat in rooms.values())
        # The next turn's words are the announcement: typed chat reads it
        # back first, and a yes broadcasts it.
        back = await _text(c, tid, "Dinner is ready")
        await _fanned_out()
        assert back["reply"] == _read_back("Dinner is ready")
        assert back["expect_followup"] is True and rooms["kitchen"].said == []
        reply = await _text(c, tid, "yes")
    await _fanned_out()
    assert reply["reply"] == "Broadcasting to the house."
    assert (reply["matched_handler"], reply["matched_path"]) == ("intercom", "confirmation")
    assert rooms["kitchen"].said == ["Dinner is ready"]
    assert (await _rows(tid))[1]["stats"]["expect_followup"] is True


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    "who is coming tonight?", "what time is it", "How long until dinner", "is that ok?", "x " * 120,
])
async def test_a_question_or_a_long_message_after_the_ask_is_never_broadcast(
    db_session, open_gate, rooms, reply,
) -> None:
    tid = await _thread()
    async with _client() as c:
        await _text(c, tid, "Announce that")
        body = await _text(c, tid, reply.strip())
        later = await _text(c, tid, "yes")
    await _fanned_out()
    assert all(sat.said == [] for sat in rooms.values())
    assert not body.get("reply", "").startswith("Announce")
    assert later["matched_handler"] != "intercom" or "Broadcasting" not in later["reply"]


@requires_db
@pytest.mark.asyncio
async def test_no_to_the_read_back_announces_nothing(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        await _text(c, tid, "Announce that")
        await _text(c, tid, "The pizza is here")
        no = await _text(c, tid, "no")
    await _fanned_out()
    assert no["reply"] == "Okay, I won't announce anything."
    assert all(sat.said == [] for sat in rooms.values())


@requires_db
@pytest.mark.asyncio
async def test_announce_that_reads_the_persons_request_never_an_old_pretend_reply(
    db_session, open_gate, rooms,
) -> None:
    """A thread from before typed chat reached the house: the request was
    answered by the model pretending. "Announce that" announces the
    person's own words, never the reply's."""
    tid = await _thread()
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content) VALUES (:t, 'user', :q), "
            "(:t, 'assistant', 'I''ll let them know. Alex, Sam and Jo, you two need another round.')"
        ), {"t": tid, "q": SHOT})
        await s.commit()
    async with _client() as c:
        # A keyless caller, as the web names one: its rows have no device.
        body = await _text(c, tid, "Announce that", phone_id=f"chat-{tid}")
        assert body["reply"] == _read_back("Alex, Sam and Jo need another shot")   # typed: read back
        yes = await _text(c, tid, "yes", phone_id=f"chat-{tid}")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == ["Alex, Sam and Jo need another shot"]


@requires_db
@pytest.mark.asyncio
async def test_drop_in_from_typed_chat_is_the_mics_answer(db_session, open_gate, rooms) -> None:
    """A phone is no room: the mic answers "drop in on the kitchen" with the
    drop-in handler's own refusal, and typed chat gives the same words."""
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "Drop in on the kitchen")
    assert body["matched_handler"] == "dropin"
    assert body["reply"] == "I can't tell which room you're in."


# ─── N20: what the intercom announces, every way in ───────────────────────


async def _say(said: str, *, room: str = "kitchen", session_id: Any = None, thread_id: int | None = None,
               phone: bool = False, person_id: int | None = None) -> Any:
    """One turn through the router, as a satellite (or the chat mic) routes it."""
    from domovoi.models import Context, Intent
    from domovoi.router import route

    ctx = Context(room_id=room, session_id=session_id, online=True, app=core_app, person_id=person_id,
                  device_kind="phone" if phone else None, chat_thread_id=thread_id,
                  trigger="push_to_talk" if phone else "wake_word")
    async with SessionLocal() as s:
        response = await route(Intent(transcript=said, room_id=room, session_id=session_id), ctx, s)
        await s.commit()
    return response


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "announced"), [
    ("Broadcast that dinner's ready", "dinner's ready"),
    ("Please announce that Alex, Sam and Jo need another shot", "Alex, Sam and Jo need another shot"),
    ("Announce Dinner is ready to everyone please", "Dinner is ready"),
    ("announce that the car is here, please.", "the car is here"),
    ("Tell everyone that Jo is home", "Jo is home"),
])
async def test_a_satellite_announces_the_message_as_said(db_session, rooms, said, announced) -> None:
    response = await _say(said)
    assert response.matched_handler == "intercom"
    assert response.announce_text == announced
    assert response.text == "Broadcasting to the house."


@requires_db
@pytest.mark.asyncio
async def test_a_satellite_repeats_on_a_pointer_and_asks_when_there_is_none(db_session, rooms) -> None:
    first = await _say("Please announce that Alex, Sam and Jo need another shot")
    sid = first.session_id
    again = await _say("Announce that", session_id=sid)
    rooms_ = await _say("Announce it to the rooms please", session_id=sid)
    for r in (again, rooms_):
        assert r.announce_text == "Alex, Sam and Jo need another shot"
        assert sorted(r.announce_to_rooms) == ["kitchen", "office"]

    fresh = await _say("Announce that", room="office")
    assert fresh.text == "What should I announce?" and fresh.expect_followup is True
    assert not fresh.announce_text
    answered = await _say("The pizza is here", room="office", session_id=fresh.session_id)
    assert answered.announce_text == "The pizza is here"
    # "never mind" takes the question back, and announces nothing.
    asked = await _say("announce it", room="office", session_id=None)
    dropped = await _say("never mind", room="office", session_id=asked.session_id)
    assert not dropped.announce_text and dropped.matched_handler == "intercom"
    # A command in reply is routed as one, never read out.
    asked = await _say("announce that", room="office", session_id=None)
    routed = await _say("what time is it", room="office", session_id=asked.session_id)
    assert routed.matched_handler == "clock" and not routed.announce_text


@requires_db
@pytest.mark.asyncio
async def test_an_old_announcement_is_not_repeated(db_session, rooms, monkeypatch) -> None:
    from domovoi.handlers import intercom

    first = await _say("announce dinner is ready")
    monkeypatch.setattr(intercom, "ANNOUNCE_AGAIN_WINDOW_SEC", -1.0)
    later = await _say("Announce that", session_id=first.session_id)
    assert later.text == "What should I announce?" and not later.announce_text


# ─── The house's own words for one (owner, 2026-11-28) ────────────────────
#
# From away the owner typed "can you make an announcement please? need to
# tell everyone at home that I am on my way" and the chat's model answered:
# no fast path took it. By voice it is announced at once; typed (at home or
# away) it is read back first, and a yes broadcasts it. A request with
# nothing to say asks "What should I announce?".

POLITE = "can you make an announcement please? need to tell everyone at home that I am on my way"
READ_BACK = "Here's the announcement: I'm on my way. Should I send it to every room?"


def _read_back(words: str, where: str = "to every room") -> str:
    """The typed read-back (domovoi/asking.py): the words, then the question."""
    words = words if words.endswith((".", "!", "?")) else words + "."
    return f"Here's the announcement: {words} Should I send it {where}?"

#: (said, what is announced); None: "What should I announce?".
HOUSE_WORDS = [
    ("can you make an announcement", None),
    ("Can you make an announcement please", None),
    ("could you make an announcement", None),
    ("would you make an announcement please?", None),
    ("I need to make an announcement", None),
    ("I want to make an announcement", None),
    ("I'd like to make an announcement", None),
    ("make an announcement", None),
    ("can I make an announcement", None),
    ("Can you make an announcement to the whole house?", None),
    ("let everyone know", None),
    (POLITE, "I'm on my way"),
    ("let everyone know dinner's ready", "dinner's ready"),
    ("Let everyone know that I am on my way", "I'm on my way"),
    ("tell the house Sam is home", "Sam is home"),
    ("let the house know that we're leaving", "we're leaving"),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "announced"), HOUSE_WORDS)
async def test_the_houses_own_words_by_voice(db_session, rooms, said, announced) -> None:
    response = await _say(said)
    assert response.matched_handler == "intercom", (said, response.text)
    if announced is None:
        assert response.text == WHAT_TO_ANNOUNCE_TEXT and response.expect_followup is True
        assert not response.announce_text
        # The next words are the announcement, at once by voice.
        told = await _say("Dinner is ready", session_id=response.session_id)
        assert (told.text, told.announce_text) == ("Broadcasting to the house.", "Dinner is ready")
    else:
        assert (response.text, response.announce_text) == ("Broadcasting to the house.", announced)
        assert sorted(response.announce_to_rooms) == ["kitchen", "office"]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "announced"), HOUSE_WORDS)
async def test_the_houses_own_words_typed_are_read_back_then_broadcast(
    db_session, open_gate, rooms, said, announced,
) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, said)
        assert first["handled"] is True and first["matched_handler"] == "intercom", (said, first)
        if announced is None:
            assert first["reply"] == WHAT_TO_ANNOUNCE_TEXT and first["expect_followup"] is True
            told = await _text(c, tid, "Dinner is ready")
            assert told["reply"] == _read_back("Dinner is ready")
            announced = "Dinner is ready"
        else:
            assert first["reply"] == _read_back(announced), (said, first)
            assert first["expect_followup"] is True
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())   # nothing until the yes
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert (yes["reply"], yes["matched_handler"]) == ("Broadcasting to the house.", "intercom")
    assert rooms["kitchen"].said == rooms["office"].said == [announced]


@requires_db
@pytest.mark.asyncio
async def test_no_to_the_typed_read_back_announces_nothing(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, POLITE)
        no = await _text(c, tid, "no")
    await _fanned_out()
    assert first["reply"] == READ_BACK
    assert no["reply"] == "Okay, I won't announce anything."
    assert all(sat.said == [] for sat in rooms.values())


@pytest.mark.parametrize(("said", "handler"), [
    ("let me know when the pizza is ready", "timer"),    # a timer instead (below)
    ("tell me a joke", None),
    ("tell everyone a joke", "intercom"),    # asked first (below), never the words "a joke"
    ("tell everyone a story", "intercom"),
    ("let everyone know dinner's ready", "intercom"),
    ("tell the kitchen dinner is ready", None),     # no room known by that name here: the tool model's
    ("announce in the kitchen: dinner is ready", "intercom"),
    # A message for someone (below): never the model's, whoever it is for.
    ("let the Bassetts know that we're on our way", "intercom"),
    ("tell Grandma that we're here", "intercom"),
    ("tell Sam a joke", None),
    ("let me know if you need anything", None),
])
def test_the_house_words_poach_nothing(said: str, handler: str | None) -> None:
    from domovoi.router import plan_route

    plan = plan_route(said)
    fast = plan.handler.name if plan is not None and plan.path == "fast" else None
    assert fast == handler, (said, plan)


# ─── "Tell X …", "let X know …": a room, a person, anyone (2026-11-28) ─────
#
# Testing's real-model run: typed chat pretended on "tell the kitchen …",
# "let Sam know …", "let me know when the pizza is ready", phrasings no fast
# path took. Now the same for the mic and typed chat (intercom
# _from_target, timer _offer_timer); typed reads an announcement back first.

#: A household member's name no other test uses (people is shared).
WREN = "Wrenna Tellwell"


@pytest.fixture
async def wren():
    """A person of the household, Wrenna Tellwell, last heard in the office
    a minute ago; removed again after the test."""
    async with SessionLocal() as s:
        pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                               {"n": WREN})).scalar_one()
        await s.execute(text(
            "INSERT INTO intents_log (room_id, transcript, matched_handler, matched_path, person_id, at) "
            "VALUES ('office', 'what time is it', 'clock', 'fast', :p, now() - interval '1 minute')"),
            {"p": pid})
        await s.commit()
    yield SimpleNamespace(id=pid)
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM intents_log WHERE person_id = :p"), {"p": pid})
        await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": pid})
        await s.commit()


async def _forget_where(pid: int) -> None:
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM intents_log WHERE person_id = :p"), {"p": pid})
        await s.commit()


#: (said, the reply by voice, the rooms, what is announced).
VOICE_TARGETS = [
    ("Tell the kitchen dinner is ready", "Announcing in the kitchen.", ["kitchen"], "dinner is ready"),
    ("let the office know that the printer is free", "Announcing in the office.", ["office"],
     "the printer is free"),
    # The person as the speaker named them, in the room she was last heard
    # in; the reply never says which (privacy, Core 2026-11-28).
    ("Let Wrenna know dinner's ready", "Announcing to Wrenna.", ["office"], "Wrenna, dinner's ready"),
    ("Tell Wrenna that I am on my way", "Announcing to Wrenna.", ["office"], "Wrenna, I'm on my way"),
    ("tell wrenna that the car is here", "Announcing to Wrenna.", ["office"], "Wrenna, the car is here"),
    ("tell Wrenna Tellwell to come down for dinner", "Announcing to Wrenna Tellwell.", ["office"],
     "Wrenna Tellwell, come down for dinner"),
    ("Let the Bassetts know that we're on our way",
     "I can't send messages to the Bassetts. I can announce it at home.", [], None),
    ("tell Grandma that we're here", "I can't send messages to Grandma. I can announce it at home.", [], None),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "reply", "where", "announced"), VOICE_TARGETS)
async def test_a_message_for_someone_by_voice(db_session, rooms, wren, said, reply, where, announced) -> None:
    from domovoi.handlers.shared import house_names

    house_names.remember([], [(wren.id, WREN)])   # what the background read knows
    response = await _say(said)
    assert response.matched_handler == "intercom", (said, response.text)
    assert (response.text, response.announce_to_rooms, response.announce_text) == (reply, where, announced)


@requires_db
@pytest.mark.asyncio
async def test_a_person_whose_room_isnt_known_is_offered_every_room_by_voice(db_session, rooms, wren) -> None:
    await _forget_where(wren.id)
    asked = await _say("let Wrenna know dinner's ready")
    assert asked.text == ("I don't know which room Wrenna is in. Should I announce it to every room? "
                          "Say yes or no.")
    assert asked.expect_followup is True and not asked.announce_text
    yes = await _say("yes", session_id=asked.session_id)
    assert (yes.text, yes.announce_text) == ("Broadcasting to the house.", "Wrenna, dinner's ready")
    assert sorted(yes.announce_to_rooms) == ["kitchen", "office"]
    # No: nothing is announced.
    again = await _say("let Wrenna know dinner's ready")
    no = await _say("no", session_id=again.session_id)
    assert (no.text, no.announce_text) == ("Okay, I won't announce anything.", None)
    # With nothing to say: the same, as a question for what to announce.
    bare = await _say("let Wrenna know")
    assert bare.text == ("I don't know which room Wrenna is in. I'd announce it to every room. "
                         "What should I announce?")


#: (said, the typed read-back, what a yes announces, the yes reply).
TYPED_TARGETS = [
    ("tell the kitchen dinner is ready", _read_back("dinner is ready", "to the kitchen"), "dinner is ready",
     "Announcing in the kitchen."),
    ("Let the office know: the printer is free", _read_back("the printer is free", "to the office"),
     "the printer is free", "Announcing in the office."),
    ("let Wrenna know dinner's ready", _read_back("Wrenna, dinner's ready", "to Wrenna"),
     "Wrenna, dinner's ready", "Announcing to Wrenna."),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "read_back", "announced", "done"), TYPED_TARGETS)
async def test_a_message_for_someone_typed_is_read_back_then_announced(
    db_session, open_gate, rooms, wren, said, read_back, announced, done,
) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, said)
        assert (first["matched_handler"], first["reply"]) == ("intercom", read_back), (said, first)
        assert first["expect_followup"] is True
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())   # nothing until the yes
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == done
    room = "kitchen" if "kitchen" in read_back else "office"   # Wrenna: the office, unsaid
    assert rooms[room].said == [announced]
    assert all(sat.said == [] for name, sat in rooms.items() if name != room)


#: Every way to send a person a message, with a message and without one.
PERSON_SAYINGS = [
    "Let Wrenna know dinner's ready",
    "Tell Wrenna that I am on my way",
    "tell Wrenna Tellwell to come down for dinner",
    "let Wrenna know",
]


def _names_no_room(reply: str) -> None:
    low = reply.lower()
    assert "office" not in low and "kitchen" not in low and " in the " not in low, reply


@requires_db
@pytest.mark.asyncio
async def test_no_reply_for_a_person_names_the_room_they_are_in(db_session, open_gate, rooms, wren) -> None:
    """Privacy (Core, 2026-11-28): Wrenna was last heard in the office and
    the announcement goes there, but no reply or read-back, by voice or
    typed, says so: where someone is is never read out to whoever asks."""
    from domovoi.handlers.shared import house_names

    house_names.remember([], [(wren.id, WREN)])
    replies: list[str] = []
    for said in PERSON_SAYINGS:
        first = await _say(said)
        replies.append(first.text)
        if first.text == WHAT_TO_ANNOUNCE_TEXT:
            told = await _say("Dinner is ready", session_id=first.session_id)
            replies.append(told.text)
            assert (told.text, told.announce_text, told.announce_to_rooms) == (
                "Announcing to Wrenna.", "Wrenna, Dinner is ready", ["office"])
        else:
            assert first.announce_to_rooms == ["office"], (said, first.text)
    tid = await _thread()
    async with _client() as c:
        for said in PERSON_SAYINGS:
            first = await _text(c, tid, said)
            replies.append(first["reply"])
            if first["reply"] == WHAT_TO_ANNOUNCE_TEXT:
                back = await _text(c, tid, "Dinner is ready")
                replies.append(back["reply"])
                assert back["reply"] == _read_back("Wrenna, Dinner is ready", "to Wrenna")
            yes = await _text(c, tid, "yes")
            replies.append(yes["reply"])
            assert yes["reply"].startswith("Announcing to Wrenna"), (said, yes)
            # Every phrasing, not the typed pace (R7-CHAT-6, its own test).
            phone_voice.TYPED_ANNOUNCE_LIMITER.reset()
            phone_voice.TYPED_ANNOUNCE_HOUSE_LIMITER.reset()
    await _fanned_out()
    for reply in replies:
        _names_no_room(reply)
    assert len(rooms["office"].said) == len(PERSON_SAYINGS) and rooms["kitchen"].said == []


@requires_db
@pytest.mark.asyncio
async def test_typed_offers_every_room_for_a_person_whose_room_isnt_known(db_session, open_gate, rooms, wren) -> None:
    await _forget_where(wren.id)
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "Tell Wrenna that the car is here")
        assert first["reply"] == ("I don't know which room Wrenna is in. "
                                  + _read_back("Wrenna, the car is here"))
        yes = await _text(c, tid, "yes")
        assert yes["reply"] == "Broadcasting to the house."
        await _fanned_out()
        assert rooms["kitchen"].said == rooms["office"].said == ["Wrenna, the car is here"]
        for sat in rooms.values():
            sat.said.clear()
        unknown = await _text(c, tid, "let Grandma know we're here")
        assert unknown["reply"] == "I can't send messages to Grandma. I can announce it at home."
        assert unknown["handled"] is True
    await _fanned_out()
    assert all(sat.said == [] for sat in rooms.values())


#: "let me know when …": a timer instead (the house can't sense the pizza).
#: Typed; by voice "Say a time, like ten minutes." follows (domovoi/asking.py).
WHEN_READY = "I can't tell when it's ready, but I can set a timer. How long should it be?"
WHEN_ELSE = "I can't tell when that happens, but I can set a timer. How long should it be?"


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "asked"), [
    ("let me know when the pizza is ready", WHEN_READY),
    ("Tell me when the pizza is ready", WHEN_READY),
    ("let me know when the laundry is done", WHEN_ELSE),
])
async def test_let_me_know_when_offers_a_timer_by_voice_and_typed(db_session, open_gate, said, asked) -> None:
    first = await _say(said)
    assert (first.matched_handler, first.text, first.expect_followup) == ("timer", asked + " Say a time, like ten minutes.", True)
    set_ = await _say("20 minutes", session_id=first.session_id)
    assert set_.text == "Timer set for 20 minutes."
    tid = await _thread()
    async with _client() as c:
        typed = await _text(c, tid, said)
        assert (typed["matched_handler"], typed["reply"]) == ("timer", asked)
        typed_set = await _text(c, tid, "20 minutes")
        assert typed_set["reply"] == "Timer set for 20 minutes."
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM timers"))
        await s.commit()


# ─── N22: a room that is offline (Core, 2026-11-28) ─────────────────────────
#
# The den has a music player but its satellite isn't connected; Pipkin was
# last heard there. Nothing is announced into it: the offer to tell every
# room instead, a yes broadcasts, a no announces nothing.

PIP = "Pipkin Denholm"
#: Typed; by voice "Say yes or no." follows (domovoi/asking.py).
DEN_OFFLINE = "The den isn't connected right now. Should I announce it to every room instead?"
PIP_OFFLINE = "I can't reach Pipkin right now. Should I announce it to every room?"
_CUE = " Say yes or no."


@pytest.fixture
async def den(rooms, monkeypatch):
    """The den: a music player, no connected satellite; Pipkin Denholm last
    heard there a minute ago."""
    monkeypatch.setattr(mpd_mod, "_room_ports", {**mpd_mod._room_ports, "den": (6653, 8053)})
    async with SessionLocal() as s:
        pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                               {"n": PIP})).scalar_one()
        await s.execute(text(
            "INSERT INTO intents_log (room_id, transcript, matched_handler, matched_path, person_id, at) "
            "VALUES ('den', 'what time is it', 'clock', 'fast', :p, now() - interval '1 minute')"),
            {"p": pid})
        await s.commit()
    yield SimpleNamespace(id=pid)
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM intents_log WHERE person_id = :p"), {"p": pid})
        await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": pid})
        await s.commit()


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "asked", "announced"), [
    ("tell the den dinner is ready", DEN_OFFLINE, "dinner is ready"),
    ("let the den know that the car is here", DEN_OFFLINE, "the car is here"),
    ("let Pipkin know dinner's ready", PIP_OFFLINE, "Pipkin, dinner's ready"),
    ("Tell Pipkin that I am on my way", PIP_OFFLINE, "Pipkin, I'm on my way"),
])
async def test_an_offline_room_is_offered_every_room_by_voice(db_session, rooms, den, said, asked, announced) -> None:
    first = await _say(said)
    assert (first.matched_handler, first.text, first.expect_followup) == ("intercom", asked + _CUE, True), said
    assert not first.announce_text and not first.announce_to_rooms
    yes = await _say("yes", session_id=first.session_id)
    assert (yes.text, yes.announce_text) == ("Broadcasting to the house.", announced)
    again = await _say(said)
    no = await _say("no", session_id=again.session_id)
    assert (no.text, no.announce_text, no.announce_to_rooms) == ("Okay, I won't announce anything.", None, [])
    assert "den" not in first.text.lower() or first.text == DEN_OFFLINE + _CUE   # a person's room is never said


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "asked", "announced"), [
    ("tell the den dinner is ready", DEN_OFFLINE, "dinner is ready"),
    ("let Pipkin know dinner's ready", PIP_OFFLINE, "Pipkin, dinner's ready"),
])
async def test_an_offline_room_is_offered_every_room_typed(db_session, open_gate, rooms, den, said, asked,
                                                            announced) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, said)
        assert (first["reply"], first["expect_followup"]) == (asked, True), said
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said == [announced]


@requires_db
@pytest.mark.asyncio
async def test_a_room_gone_offline_before_the_yes_is_offered_every_room(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "tell the office the printer is free")
        assert first["reply"] == _read_back("the printer is free", "to the office")
        del core_app.state.active_sessions["office"]   # its satellite drops
        yes = await _text(c, tid, "yes")
        assert yes["reply"] == ("The office isn't connected right now. "
                                "Should I announce it to every room instead?")
        again = await _text(c, tid, "yes")
    await _fanned_out()
    assert again["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == ["the printer is free"] and rooms["office"].said == []


# ─── "let them know …", "tell them …": every room (Core, 2026-11-28) ─────────


@requires_db
@pytest.mark.asyncio
async def test_let_them_know_is_every_room_by_voice_and_typed(db_session, open_gate, rooms) -> None:
    said = await _say("let them know dinner's ready")
    assert (said.text, said.announce_text) == ("Broadcasting to the house.", "dinner's ready")
    told = await _say("Tell them that I am on my way")
    assert (told.text, told.announce_text) == ("Broadcasting to the house.", "I'm on my way")
    bare = await _say("let them know")
    assert bare.text == WHAT_TO_ANNOUNCE_TEXT and bare.expect_followup
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "let them know dinner's ready")
        assert first["reply"] == _read_back("dinner's ready")
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said == ["dinner's ready"]


@requires_db
@pytest.mark.asyncio
async def test_tell_them_to_is_the_instruction_as_given_by_voice_and_typed(db_session, open_gate, rooms) -> None:
    """Core 2026-11-28: "tell them / everyone / the house to X" is X, as
    given, in every room, with the turn's person in front when known; the
    tool model used to broadcast an invented line with a made-up room."""
    async with SessionLocal() as s:
        alex = (await s.execute(text("INSERT INTO people (name) VALUES ('Alex Smith') RETURNING id"))).scalar_one()
        await s.commit()
    plain = await _say("Tell them to come down, please.")
    assert (plain.matched_handler, plain.text, plain.announce_text) == (
        "intercom", "Broadcasting to the house.", "Come down, please.")
    known = await _say("tell everyone to wash their hands", person_id=alex)
    assert known.announce_text == "Alex says: wash your hands."
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "tell the house to keep it down")
        assert first["reply"] == _read_back("Keep it down.") and first["expect_followup"]
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said == ["Keep it down."]


#: "tell everyone a joke" (owner, 2026-11-28): asked first, made on a yes.
#: Typed: the question alone; by voice the answer cue follows (domovoi/asking.py).
JOKE_ASKED = "I'll say a joke in every room. Should I go ahead?"
JOKE_ASKED_VOICE = JOKE_ASKED + " Say yes or no."


@requires_db
@pytest.mark.asyncio
async def test_a_joke_for_everyone_by_voice_is_asked_then_made_and_said_everywhere(db_session, rooms) -> None:
    asked = await _say("tell everyone a joke")
    assert (asked.matched_handler, asked.text, asked.expect_followup) == ("intercom", JOKE_ASKED_VOICE, True)
    assert not asked.announce_text
    yes = await _say("yes", session_id=asked.session_id)
    assert yes.text == "Broadcasting to the house."
    assert yes.announce_text and "tell me a joke" in yes.announce_text and "stub qa" in yes.announce_text
    assert sorted(yes.announce_to_rooms) == ["kitchen", "office"]
    # "about X" is kept, and asked for.
    about = await _say("Tell everyone at home a story about Dragons")
    assert about.text == "I'll say a story about Dragons in every room. Should I go ahead? Say yes or no."
    told = await _say("yes", session_id=about.session_id)
    assert "tell me a story about Dragons" in told.announce_text
    # No: nothing.
    fact = await _say("tell the house a fun fact")
    assert fact.text == "I'll say a fun fact in every room. Should I go ahead? Say yes or no."
    no = await _say("no", session_id=fact.session_id)
    assert (no.text, no.announce_text, no.announce_to_rooms) == ("Okay.", None, [])


@requires_db
@pytest.mark.asyncio
async def test_a_joke_for_everyone_with_ai_off_announces_nothing(db_session, open_gate, rooms) -> None:
    from domovoi import ai_features

    with ai_features.override(False):
        joke = await _say("tell everyone a joke")
        fact = await _say("tell everyone a fun fact")
        tid = await _thread()
        async with _client() as c:
            typed = await _text(c, tid, "tell everyone a joke")
    await _fanned_out()
    assert joke.text == typed["reply"] == ai_features.off_request_line("tell me a joke")
    assert fact.text == "I can't make one up right now."
    assert not joke.announce_text and not fact.announce_text and not joke.expect_followup
    assert all(sat.said == [] for sat in rooms.values())


@requires_db
@pytest.mark.asyncio
async def test_a_joke_for_everyone_typed_is_asked_and_only_a_yes_says_it(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "tell everyone a joke")
        assert (first["matched_handler"], first["reply"], first["expect_followup"]) == ("intercom", JOKE_ASKED, True)
        no = await _text(c, tid, "no")
        assert no["reply"] == "Okay."
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())
        again = await _text(c, tid, "tell everyone a joke")
        assert again["reply"] == JOKE_ASKED
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said
    assert len(rooms["kitchen"].said) == 1 and "tell me a joke" in rooms["kitchen"].said[0]


@requires_db
@pytest.mark.asyncio
async def test_a_message_for_someone_from_away_is_read_back_then_announced(
    away_db, monkeypatch, rooms, web, wren,
) -> None:
    """From away, "tell the kitchen dinner is ready" is read back, and the
    yes announces it in the kitchen only, as typed at home. "let Wrenna
    know …" goes to the room she was last heard in (the office), and no
    reply from away says which."""
    import web.backend.api.chat as chat_api
    from domovoi.away import keys as away_keys
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import claimed, enroll, lines, phone
    from web.backend.api import away as away_api

    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    monkeypatch.setattr(core_app.state, "active_sessions", dict(rooms), raising=False)
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    finals: list[dict[str, Any]] = []
    try:
        async with web_client() as c:
            base, _admin, _token = await claimed(c)
            p = await phone(c, base)
            await enroll(c, p)
            chat_id = None
            for said in ("tell the kitchen dinner is ready", "yes", "let Wrenna know dinner's ready", "yes",
                         "tell everyone a joke", "yes"):
                body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(),
                        "request": {"op": "chat.send", "chat_id": chat_id, "client_id": str(uuid.uuid4()),
                                    "text": said},
                        "picture": ""}
                r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
                assert r.status_code == 200, r.text
                out = lines(r.content)
                chat_id = out[0]["b"]["chat_id"]
                finals.append(out[-1]["b"])
        await _fanned_out()
        asked, done, asked_wren, done_wren, asked_joke, done_joke = (f["message"] for f in finals)
        assert asked_joke["content"] == JOKE_ASKED and done_joke["content"] == "Broadcasting to the house."
        joke = rooms["kitchen"].said.pop()
        assert "tell me a joke" in joke and rooms["office"].said.pop() == joke
        assert asked["content"] == _read_back("dinner is ready", "to the kitchen")
        assert asked["stats"]["matched_handler"] == "intercom"
        assert done["content"] == "Announcing in the kitchen."
        assert asked_wren["content"] == _read_back("Wrenna, dinner's ready", "to Wrenna")
        assert done_wren["content"] == "Announcing to Wrenna."
        for reply in (asked_wren["content"], done_wren["content"]):
            _names_no_room(reply)
        assert rooms["kitchen"].said == ["dinner is ready"]
        assert rooms["office"].said == ["Wrenna, dinner's ready"]
    finally:
        away_keys.reset_bridge_secret()


@requires_db
@pytest.mark.asyncio
async def test_the_chat_mic_announces_the_message_as_said(db_session, open_gate, rooms, monkeypatch) -> None:
    """The chat mic (/v1/phone/voice): the same cleaning, the same pointer."""
    from types import SimpleNamespace as NS

    import domovoi.voice_identifier as vi

    heard = ["Please announce that Alex, Sam and Jo need another shot.", "Announce it to the rooms, please."]

    class _Whisper:
        async def transcribe(self, pcm: bytes) -> str:
            return heard.pop(0)

    async def _identify(pcm, **kw):
        return NS(person_id=None, presence_tier="low", embedding=None, best_similarity=None,
                  denylisted=False, runner_up_similarity=None, ambiguous=False)

    monkeypatch.setattr(phone_voice, "get_whisper_client", lambda: _Whisper())
    monkeypatch.setattr(vi, "identify", _identify)
    pcm = (b"\x10\x00" * 16_000)
    tid = await _thread()
    async with _client() as c:
        for _ in range(2):
            r = await c.post("/v1/phone/voice", data={"phone_id": PHONE, "thread_id": str(tid), "speak": "false"},
                             files={"audio": ("t.pcm", pcm, "application/octet-stream")})
            assert r.status_code == 200, r.text
            assert r.json()["reply"] == "Broadcasting to the house."
    await _fanned_out()
    assert rooms["kitchen"].said == ["Alex, Sam and Jo need another shot"] * 2


@requires_db
@pytest.mark.asyncio
async def test_a_timer_and_a_list_from_typed_chat(db_session, open_gate) -> None:
    async with SessionLocal() as s:   # the two lists a new house starts with (V048)
        await s.execute(text("INSERT INTO lists (name, name_key, position) VALUES "
                             "('To-do', 'todo', 1), ('Shopping', 'shopping', 2)"))
        await s.commit()
    tid = await _thread()
    async with _client() as c:
        timer = await _text(c, tid, "set a timer for 5 minutes")
        listed = await _text(c, tid, "add milk to the shopping list")
    assert timer["matched_handler"] == "timer", timer
    assert listed["matched_handler"] == "lists", listed
    async with SessionLocal() as s:
        rooms_ = (await s.execute(text("SELECT room_id FROM timers"))).scalars().all()
        items = (await s.execute(text("SELECT text FROM list_items"))).scalars().all()
    assert rooms_ == [None]   # house-wide, as from the chat mic
    assert any("milk" in (i or "").lower() for i in items)


async def _a_song() -> None:
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO library_tracks (file_path, title, artist, album) "
            "VALUES ('/music/glass-harbor.mp3', 'Glass Harbor', 'Velvet Kites', 'Tide')"
        ))
        await s.commit()
    from domovoi.handlers.shared import library_match

    library_match.reset_for_tests()


@requires_db
@pytest.mark.asyncio
async def test_music_with_no_player_is_said_plainly_and_a_player_gets_the_actions(db_session, open_gate) -> None:
    await _a_song()
    tid = await _thread()
    async with _client() as c:
        web = await _text(c, tid, "play glass harbor")
        app = await _text(c, tid, "play glass harbor", plays_here=True)
    assert web["matched_handler"] == "music", web
    assert web["reply"] == phone_voice.CHAT_NO_PLAYER_TEXT and web["actions"] == []
    assert app["reply"].startswith("Playing") and app["actions"][0]["type"] == "play"
    rows = await _rows(tid)
    assert rows[1]["content"] == phone_voice.CHAT_NO_PLAYER_TEXT
    assert rows[1]["stats"]["fixed_reply"] == "no_player" and rows[1]["stats"]["actions_dropped"] == ["play"]


@requires_db
@pytest.mark.asyncio
async def test_a_satellite_setting_is_the_fixed_line(db_session, open_gate) -> None:
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "fix the wifi")
    assert body["matched_handler"] == "wifi"
    assert body["reply"] == phone_voice.CHAT_ROOM_SETTING_TEXT
    assert body["reply"].startswith("I can't do that from chat yet.")


@requires_db
@pytest.mark.asyncio
async def test_a_typed_turn_is_always_fast_paths_only_and_writes_nothing_it_leaves(
    db_session, open_gate, monkeypatch,
) -> None:
    """Round 7 R7-CHAT-3: the client no longer chooses. "fast_paths_only":
    false in the body is ignored: a question no fast path takes is left to
    the chat, no model is asked, and nothing is written or logged."""
    asked: list[str] = []

    async def _no_model(*a: Any, **k: Any) -> Any:
        asked.append("model")
        raise AssertionError("a typed turn never asks a model")

    for name in ("route", "qa", "stream_qa", "qa_with_uncertainty", "stream_voice_answer"):
        monkeypatch.setattr(ollama.OllamaStubClient, name, _no_model)
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "write me a poem about cats")
        asked_off = await _text(c, tid, "write me a poem about cats", fast_paths_only=False)
    for b in (body, asked_off):
        assert b["handled"] is False and b["messages"] == [] and b["matched_path"] == "deferred", b
    assert asked == []
    assert await _rows(tid) == []
    async with SessionLocal() as s:
        logged = (await s.execute(text("SELECT count(*) FROM intents_log"))).scalar_one()
    assert logged == 0


@requires_db
@pytest.mark.asyncio
async def test_a_row_already_written_gets_one_reply_only(db_session, open_gate) -> None:
    tid = await _thread()
    async with SessionLocal() as s:
        uid = (await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content) VALUES (:t, 'user', 'what time is it') RETURNING id"
        ), {"t": tid})).scalar_one()
        await s.commit()
    async with _client() as c:
        body = await _text(c, tid, "what time is it", user_message_id=uid)
        twice = await c.post("/v1/phone/text", json={"text": "what time is it", "phone_id": _keyless(tid),
                                                     "thread_id": tid, "user_message_id": uid})
        other = await c.post("/v1/phone/text", json={"text": "set a timer", "phone_id": _keyless(tid),
                                                     "thread_id": tid, "user_message_id": uid})
    assert body["matched_handler"] == "clock" and body["messages"][0]["id"] == uid
    assert twice.status_code == 409 and twice.json()["code"] == "already_answered"
    assert other.status_code == 404
    assert [r["role"] for r in await _rows(tid)] == ["user", "assistant"]


@requires_db
@pytest.mark.asyncio
async def test_yes_answers_the_question_the_last_typed_turn_parked(db_session, open_gate) -> None:
    from domovoi.confirmations import request_confirmation

    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, "what time is it")
        async with SessionLocal() as s:
            await request_confirmation(s, uuid.UUID(first["session_id"]), kind="core.pending_memory_offer",
                                       handler="memory", data={"memory_id": 424242})
            await s.commit()
        second = await _text(c, tid, "yes")
    assert second["session_id"] == first["session_id"]
    assert (second["matched_path"], second["matched_handler"]) == ("confirmation", "memory")


@requires_db
@pytest.mark.asyncio
async def test_the_turn_is_the_devices_person_and_a_guest_device_is_nobodys(db_session, open_gate) -> None:
    """Credited as the mic credits a voice: the person the device KEY's
    device belongs to; a device nobody owns (a guest's) or a shared screen
    is nobody, as a voice the mic doesn't recognise."""
    owned, guest, screen = f"android-{uuid.uuid4().hex[:8]}", f"android-{uuid.uuid4().hex[:8]}", \
        f"tablet-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    await _device(guest)
    await _device(screen, person="sam", shared_screen=True)
    tid = await _thread()
    for device in (owned, guest, screen):
        await phone_voice.run_phone_text_turn(
            core_app, phone_id=device, thread_id=tid, text_="what time is it",
            viewer=Viewer(device_id=device, shared_screen=device == screen),
        )
    async with SessionLocal() as s:
        logged = (await s.execute(text("SELECT room_id, person_id FROM intents_log ORDER BY id"))).all()
    assert [tuple(r) for r in logged] == [("phone-" + owned, alex), ("phone-" + guest, None),
                                          ("phone-" + screen, None)]
    # A keyless caller can't name a device: a key speaks as itself only.
    with pytest.raises(phone_voice.PhoneTurnRefused) as e:
        await phone_voice.run_phone_text_turn(core_app, phone_id=guest, thread_id=tid, text_="hi",
                                              viewer=Viewer(device_id=owned))
    assert e.value.code == "not_this_phone"


@requires_db
@pytest.mark.asyncio
async def test_a_private_chat_holds(db_session, open_gate) -> None:
    owner, other = f"android-{uuid.uuid4().hex[:8]}", f"android-{uuid.uuid4().hex[:8]}"
    await _device(owner)
    await _device(other)
    tid = await _thread(owner=owner, shared=False)

    async def turn(viewer: Viewer, phone_id: str) -> Any:
        return await phone_voice.run_phone_text_turn(core_app, phone_id=phone_id, thread_id=tid,
                                                     text_="set a timer for 5 minutes", viewer=viewer)

    for viewer, phone_id, code in ((Viewer(device_id=other), other, "thread_not_found"),
                                   (Viewer(), "chat-keyless", "thread_not_found"),
                                   (Viewer(admin=True), "admin-phone", "admin_read_only")):
        with pytest.raises(phone_voice.PhoneTurnRefused) as e:
            await turn(viewer, phone_id)
        assert e.value.code == code
    assert await _rows(tid) == []
    ok = await turn(Viewer(device_id=owner), owner)
    assert ok["matched_handler"] == "timer"


@pytest.mark.asyncio
async def test_only_the_webs_away_hop_can_name_a_device(monkeypatch, tmp_path) -> None:
    """chat_access.bridge_viewer: the device header counts only with the
    core's bridge secret, from loopback; anything else is a 401."""
    from fastapi import HTTPException
    from starlette.requests import Request

    from domovoi.away import keys as away_keys

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    assert away_keys.read_bridge_secret() == secret

    def req(headers: dict[str, str], host: str = "127.0.0.1") -> Request:
        return Request({"type": "http", "method": "POST", "path": "/v1/phone/text", "client": (host, 1),
                        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})

    base = Viewer(admin=True)
    assert await chat_access.bridge_viewer(req({}), base) is base
    for headers, host in (
        ({chat_access.AWAY_DEVICE_HEADER: "android-x"}, "127.0.0.1"),
        ({chat_access.AWAY_BRIDGE_HEADER: secret}, "127.0.0.1"),
        ({chat_access.AWAY_BRIDGE_HEADER: "f" * 64, chat_access.AWAY_DEVICE_HEADER: "android-x"}, "127.0.0.1"),
        ({chat_access.AWAY_BRIDGE_HEADER: secret, chat_access.AWAY_DEVICE_HEADER: "android-x"}, "192.168.1.30"),
    ):
        with pytest.raises(HTTPException) as e:
            await chat_access.bridge_viewer(req(headers, host), base)
        assert e.value.status_code == 401
    away_keys.reset_bridge_secret()


# ─── The web's typed send ─────────────────────────────────────────────────


def _sse(body: str) -> list[tuple[str, Any]]:
    events = []
    for block in body.split("\n\n"):
        name, data = "message", ""
        for ln in block.split("\n"):
            if ln.startswith("event: "):
                name = ln[7:].strip()
            elif ln.startswith("data: "):
                data += ln[6:]
        if data:
            events.append((name, json.loads(data)))
    return events


def _done(body: str) -> dict[str, Any]:
    return [d for e, d in _sse(body) if e == "done"][-1]


@pytest.fixture
def web(monkeypatch, open_gate):
    """The web's typed send, its router hop answered by the real core app
    in-process (``hop.calls``; ``hop.down`` makes it unreachable,
    ``hop.status`` makes it answer that), its model a stub that records."""
    import web.backend.api.chat as chat_api

    hop = SimpleNamespace(calls=[], down=False, status=None, model_calls=0, timeout=None, before=None,
                          late=[])

    class _Hop:
        async def __aenter__(self):
            self.c = AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test")
            await self.c.__aenter__()
            return self

        async def __aexit__(self, *a):
            await self.c.__aexit__(*a)
            return False

        async def post(self, url, **kw):
            hop.calls.append({"url": url, "json": kw.get("json"), "headers": kw.get("headers") or {}})
            if hop.before is not None:
                await hop.before()
            if hop.down:
                raise httpx.ConnectError("connection refused")
            if hop.status is not None:
                return httpx.Response(hop.status, json={"detail": "x", "code": "busy" if hop.status == 409 else "x"})
            if hop.timeout == "never":
                raise httpx.ReadTimeout("the core took too long")
            if hop.timeout == "late":
                # The core answers a moment after the web gave up on it.
                async def answer_late():
                    await asyncio.sleep(0.2)
                    async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test") as c2:
                        await c2.post(url, **kw)

                hop.late.append(asyncio.create_task(answer_late()))
                raise httpx.ReadTimeout("the core took too long")
            return await self.c.post(url, **kw)

    async def _stream(messages, model, **kw):
        hop.model_calls += 1
        yield "From the model."

    async def _tags(*a, **kw):
        return []

    monkeypatch.setattr(chat_api, "domovoi_url", lambda: "http://test")
    monkeypatch.setattr(chat_api, "_core_client", lambda: _Hop())
    monkeypatch.setattr(chat_api.ollama_client, "chat_stream", _stream)
    monkeypatch.setattr(chat_api.ollama_client, "tags_or_none", _tags)
    monkeypatch.setattr(chat_api, "schedule_title_job", lambda *_a, **_k: None)
    return hop


@pytest.fixture
def tool_model(monkeypatch):
    """Every call the core makes to the tool model (the router's tool
    tier): typed chat must make none."""
    calls: list[str] = []
    real = ollama.OllamaStubClient.route

    async def route(self, transcript, *a, **kw):
        calls.append(transcript)
        return await real(self, transcript, *a, **kw)

    monkeypatch.setattr(ollama.OllamaStubClient, "route", route)
    return SimpleNamespace(calls=calls)


def _web() -> AsyncClient:
    from web.backend.main import app as web_app

    return AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test",
                       headers={"X-Requested-With": "domovoi-tests"})


def _texts(hop) -> list[str]:
    return [c["json"]["text"] for c in hop.calls if c["url"].endswith("/v1/phone/text")]


async def _send(c: AsyncClient, tid: int, content: str) -> dict[str, Any]:
    r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return _done(r.text)


@requires_db
@pytest.mark.asyncio
async def test_the_owners_announce_sequence_from_the_dashboard(db_session, web, rooms) -> None:
    shot = "Alex, Sam and Jo need another shot"
    said = [SHOT, "yes", "Announce that", "yes", "Announce it to the rooms please", "yes"]
    tid = await _thread()
    async with _web() as c:
        replies = [await _send(c, tid, s) for s in said]
        listed = (await c.get(f"/api/chat/threads/{tid}/messages")).json()["messages"]
    await _fanned_out()
    # Typed, each is read back first (owner, 2026-11-29); a yes announces it.
    assert [d["content"] for d in replies] == [_read_back(shot), "Broadcasting to the house."] * 3
    for done in replies:
        assert done["stats"]["model_role"] == "action" and done["stats"]["matched_handler"] == "intercom"
        assert done["retryable"] is False and done["source"] == "typed"
    assert web.model_calls == 0
    assert _texts(web) == said
    # Fast paths only is the core's rule, not a field the web sends (R7-CHAT-3).
    assert "fast_paths_only" not in web.calls[0]["json"] and web.calls[0]["json"]["plays_here"] is False
    for sat in rooms.values():
        assert sat.said == [shot] * 3
    # One row each: the typed one (the web's) and the reply (the core's).
    assert [(m["role"], m["content"]) for m in listed][:2] == [("user", SHOT), ("assistant", _read_back(shot))]
    assert len(listed) == 12


@requires_db
@pytest.mark.asyncio
async def test_a_bare_announce_that_asks_and_the_next_message_is_announced(db_session, web, rooms) -> None:
    tid = await _thread()
    async with _web() as c:
        asked = await _send(c, tid, "Announce that")
        told = await _send(c, tid, "Dinner is ready")   # no command words: the follow-up takes it there
        await _fanned_out()
        assert rooms["kitchen"].said == []
        done = await _send(c, tid, "yes")
    await _fanned_out()
    assert asked["content"] == "What should I announce?"
    assert told["content"] == _read_back("Dinner is ready")
    assert done["content"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == ["Dinner is ready"]
    assert web.model_calls == 0


@requires_db
@pytest.mark.asyncio
async def test_try_again_is_never_offered_on_an_action(db_session, web) -> None:
    tid = await _thread()
    async with _web() as c:
        await _send(c, tid, "set a timer for 5 minutes")
        r = await c.post(f"/api/chat/threads/{tid}/retry")
    assert r.status_code == 409 and r.json()["code"] == "not_retryable"


@requires_db
@pytest.mark.asyncio
async def test_a_satellite_setting_from_the_dashboard_is_the_fixed_line(db_session, web) -> None:
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "fix the wifi")
    assert done["content"] == phone_voice.CHAT_ROOM_SETTING_TEXT and web.model_calls == 0


@requires_db
@pytest.mark.asyncio
async def test_play_from_the_dashboard_plays_nowhere_and_says_so(db_session, web) -> None:
    await _a_song()
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "play glass harbor")
    assert done["content"] == phone_voice.CHAT_NO_PLAYER_TEXT and web.model_calls == 0


@requires_db
@pytest.mark.asyncio
async def test_the_core_down_busy_or_refusing_is_a_fixed_line_never_the_model(db_session, web) -> None:
    import web.backend.api.chat as chat_api

    tid = await _thread()
    async with _web() as c:
        web.down = True
        down = await _send(c, tid, "set a timer for 5 minutes")
        web.down, web.status = False, 409
        busy = await _send(c, tid, "announce dinner is ready")
        web.status = 403
        refused = await _send(c, tid, "add milk to the shopping list")
    assert down["content"] == chat_api.ROUTER_UNREACHABLE_TEXT
    assert down["content"].startswith("I can't do that from chat yet.")
    assert down["stats"] == {"model_role": "action", "error_code": "core_unreachable"}
    assert busy["content"] == chat_api.ROUTER_BUSY_TEXT and busy["stats"]["error_code"] == "core_busy"
    assert refused["content"] == chat_api.CHAT_CANT_TEXT and refused["stats"]["error_code"] == "core_refused"
    assert web.model_calls == 0
    assert all(not d["retryable"] for d in (down, busy, refused))


@requires_db
@pytest.mark.asyncio
async def test_a_plain_question_still_goes_to_the_model(db_session, web, monkeypatch, tool_model) -> None:
    import web.backend.api.chat as chat_api

    tid = await _thread()
    async with _web() as c:
        world = await _send(c, tid, "what is the capital of france?")
        # The state poll hasn't reached the core: no speculative hop.
        hello = await _send(c, tid, "hello there")
        monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
        # The core is up: it is asked (a plugin's fast path only it knows),
        # takes only its fast tiers, asks no model, and the chat's model
        # answers; nothing of the house's is written.
        poem = await _send(c, tid, "write me a poem about cats")
        web.down = True
        offline = await _send(c, tid, "write me a poem about dogs")
    for done in (world, hello, poem, offline):
        assert done["content"] == "From the model." and done["stats"]["model_role"] == "chat"
    assert _texts(web) == ["write me a poem about cats", "write me a poem about dogs"]
    assert web.model_calls == 4 and tool_model.calls == []
    rows = await _rows(tid)
    assert [r["role"] for r in rows] == ["user", "assistant"] * 4


@requires_db
@pytest.mark.asyncio
async def test_the_chats_own_steps_still_win(db_session, web, monkeypatch) -> None:
    """Memory, house facts, print and the photo search answer before the
    router hop, exactly as before: the core is never asked."""
    import web.backend.api.chat as chat_api
    from web.backend.api import chat_memory

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, images) VALUES "
            "(:t, 'user', 'a photo', CAST(:img AS JSONB))"
        ), {"t": tid, "img": json.dumps([{"token": uuid.uuid4().hex, "name": "receipt.jpg"}])})
        await s.commit()
    async with _web() as c:
        memory = await _send(c, tid, "remember that I like tea")
        facts = await _send(c, tid, "do you record me?")
        printed = await _send(c, tid, "print this")
        photos = await _send(c, tid, "show me photos of the dog")
    assert memory["stats"]["model_role"] == chat_memory.MODEL_ROLE
    assert facts["stats"]["model_role"] == "house_facts"
    assert printed["stats"]["model_role"] == "draft" and "receipt.jpg" in printed["content"]
    assert photos["stats"]["model_role"] == "media"
    assert _texts(web) == []


@requires_db
@pytest.mark.asyncio
async def test_a_follow_up_goes_back_to_the_house(db_session, web) -> None:
    """The house asked something back (stats.expect_followup): the next
    typed message answers it there, whatever it says."""
    tid = await _thread()
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, source, stats) VALUES "
            "(:t, 'user', 'play something', 'typed', NULL), "
            "(:t, 'assistant', 'Did you mean the album or the song?', 'typed', "
            "CAST('{\"model_role\": \"action\", \"expect_followup\": true}' AS JSONB))"
        ), {"t": tid})
        await s.commit()
    async with _web() as c:
        await _send(c, tid, "the second one")
        await _send(c, tid, "and how are you")   # the last reply asked nothing: the chat's
    assert _texts(web) == ["the second one"]


# ─── Away chat reaches the same hop ───────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_an_away_send_reaches_the_house_as_its_phone(away_db, monkeypatch, rooms, web) -> None:
    """chat.send "announce dinner is ready" from away: the bridge relays it
    into the home send, whose router hop names the phone its away key
    proved (with the core's bridge secret), and the core announces it in
    the phone's own private chat."""
    from domovoi.away import keys as away_keys
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import claimed, enroll, lines, phone
    from web.backend.api import away as away_api

    # The house: claimed, the real core gate (the household token the
    # bridge's request carries is forwarded), away chat on, a phone enrolled.
    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    monkeypatch.setattr(core_app.state, "active_sessions", dict(rooms), raising=False)

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    try:
        async with web_client() as c:
            base, _admin, _token = await claimed(c)
            p = await phone(c, base)
            await enroll(c, p)
            body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(),
                    "request": {"op": "chat.send", "chat_id": None, "client_id": str(uuid.uuid4()),
                                "text": "announce dinner is ready"},
                    "picture": ""}
            r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
            assert r.status_code == 200, r.text
            out = lines(r.content)
            await _fanned_out()
            final = out[-1]["b"]
            assert final["type"] == "done", out
            # Away is typed: read back first (owner, 2026-11-29), then a yes.
            assert final["message"]["content"] == _read_back("dinner is ready")
            assert rooms["kitchen"].said == []
            body["request"] = {"op": "chat.send", "chat_id": out[0]["b"]["chat_id"],
                               "client_id": str(uuid.uuid4()), "text": "yes"}
            r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
            assert r.status_code == 200, r.text
            yes = lines(r.content)
        await _fanned_out()
        assert yes[-1]["b"]["message"]["content"] == "Broadcasting to the house."
        call, _yes_call = web.calls
        assert call["json"]["phone_id"] == p["id"] and call["json"]["text"] == "announce dinner is ready"
        assert call["headers"][chat_access.AWAY_DEVICE_HEADER] == p["id"]
        assert call["headers"][chat_access.AWAY_BRIDGE_HEADER] == secret
        assert rooms["kitchen"].said == ["dinner is ready"]
        async with SessionLocal() as s:
            owner = (await s.execute(text(
                "SELECT owner_device_id FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.id "
                "WHERE m.content = 'announce dinner is ready'"
            ))).scalar_one()
        assert owner == p["id"]
    finally:
        away_keys.reset_bridge_secret()


HELLO = "Hey domovoi! testing out the away from home chat feature"


TIMER = "set a timer for 5 minutes"


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said, core, ends", [
    # The core defers a greeting (handled: false): the chat's model answers.
    (HELLO, None, ("done", "From the model.")),
    (HELLO, "down", ("done", "From the model.")),
    (HELLO, 403, ("done", "From the model.")),
    (HELLO, 404, ("error", "thread_not_found")),
    (TIMER, None, ("done", "Timer set for 5 minutes.")),
    (TIMER, "down", ("done", "ROUTER_UNREACHABLE_TEXT")),
    (TIMER, 403, ("done", "CHAT_CANT_TEXT")),
])
async def test_an_away_send_on_a_live_house_ends_with_its_reply(
    away_db, monkeypatch, rooms, web, said, core, ends,
) -> None:
    """The owner's first away send (main 16b76bb4): a NEW chat, on a house
    whose state poll has reached the core, so the typed chat's hop asks
    it even for a greeting no core fast path takes ("maybe"). The phone
    showed "Your house is busy" (``ERR unavailable``). Whatever the core
    answers, the lines the phone gets are RESP, then only the wire's
    events (delta, done, error: never the home page's ``status``), ending
    with the reply."""
    import web.backend.api.chat as chat_api
    from domovoi.away import keys as away_keys
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import claimed, enroll, lines, phone
    from web.backend.api import away as away_api

    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    web.down = core == "down"
    web.status = core if isinstance(core, int) else None
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    try:
        async with web_client() as c:
            base, _admin, _token = await claimed(c)
            p = await phone(c, base)
            await enroll(c, p)
            body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(),
                    "request": {"op": "chat.send", "chat_id": None, "client_id": str(uuid.uuid4()),
                                "text": said},
                    "picture": ""}
            r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
            assert r.status_code == 200, r.text
            out = lines(r.content)
        await _fanned_out()
        # The hop was made, as the phone its away key proved.
        assert _texts(web) == [said]
        assert web.calls[0]["headers"][chat_access.AWAY_DEVICE_HEADER] == p["id"]
        assert out[0]["k"] == "resp" and out[0]["b"]["user_message"]["content"] == said, out
        assert all(x["k"] == "event" and x["b"]["type"] in ("delta", "done", "error") for x in out[1:]), out
        assert [x["end"] for x in out] == [False] * (len(out) - 1) + [True], out
        kind, want = ends
        final = out[-1]["b"]
        assert final["type"] == kind, out
        if kind == "done":
            assert final["message"]["content"] == getattr(chat_api, want, want)
        else:
            assert final["code"] == want
    finally:
        away_keys.reset_bridge_secret()


@requires_db
@pytest.mark.asyncio
async def test_the_owners_polite_announce_from_away_is_read_back_then_broadcast(
    away_db, monkeypatch, rooms, web,
) -> None:
    """The owner's away chat (main cdd92e7a): "Hey domovoi! How are you?",
    then "can you make an announcement please? need to tell everyone at
    home that I am on my way". The chat's model answered it and nothing
    was announced. Now, as typed at home: the read-back, then "yes"
    broadcasts it in every room."""
    import web.backend.api.chat as chat_api
    from domovoi.away import keys as away_keys
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import claimed, enroll, lines, phone
    from web.backend.api import away as away_api

    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    monkeypatch.setattr(core_app.state, "active_sessions", dict(rooms), raising=False)
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    finals: list[dict[str, Any]] = []
    try:
        async with web_client() as c:
            base, _admin, _token = await claimed(c)
            p = await phone(c, base)
            await enroll(c, p)
            chat_id = None
            for said in ("Hey domovoi! How are you?", POLITE, "yes"):
                body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(),
                        "request": {"op": "chat.send", "chat_id": chat_id, "client_id": str(uuid.uuid4()),
                                    "text": said},
                        "picture": ""}
                r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
                assert r.status_code == 200, r.text
                out = lines(r.content)
                assert out[0]["k"] == "resp", out
                assert all(x["k"] == "event" and x["b"]["type"] in ("delta", "done", "error") for x in out[1:]), out
                chat_id = out[0]["b"]["chat_id"]
                finals.append(out[-1]["b"])
                if said == POLITE:
                    await _fanned_out()
                    assert all(sat.said == [] for sat in rooms.values())   # nothing until the yes
        await _fanned_out()
        assert [f["type"] for f in finals] == ["done"] * 3, finals
        hello, asked, done = (f["message"] for f in finals)
        assert hello["content"] == "From the model."
        assert asked["content"] == READ_BACK and asked["stats"]["matched_handler"] == "intercom"
        assert asked["stats"]["expect_followup"] is True
        assert done["content"] == "Broadcasting to the house."
        assert done["stats"]["matched_path"] == "confirmation"
        assert rooms["kitchen"].said == rooms["office"].said == ["I'm on my way"]
        # Each hop went as the phone its away key proved.
        assert _texts(web)[-2:] == [POLITE, "yes"]
        assert {call["headers"][chat_access.AWAY_DEVICE_HEADER] for call in web.calls} == {p["id"]}
    finally:
        away_keys.reset_bridge_secret()


# ─── The chat prompt's backstop ───────────────────────────────────────────


def test_the_chat_prompt_never_claims_a_house_action() -> None:
    p = ollama.chat_system_prompt()
    assert "If you were asked to do something in the house, it wasn't done" in p
    assert "never say you did it or will" in p and "saying it in a room" in p
    # No feature named (so it never says it can't set timers or print), and
    # no "Domovoi does those" in the third person.
    assert "timer" not in p.lower() and "does those" not in p
    # The memory and printing sentences stay.
    assert "You can't save or delete memories yourself" in p and "never say you can't print" in p
    assert "something in the house" not in ollama.voice_qa_system_prompt()


# ─── The reply's backstop (Core, 2026-11-28) ──────────────────────────────
#
# The chat model's final reply claims a house action and none ran this
# turn: the honest line replaces it (a ``replace`` event after what
# streamed), and the original stays in the stats for Testing. Narrow: a
# first-person action with a house word; everything else stays as written.

#: Replies that claim a house action the chat can't have done.
CLAIMS = [
    "I've announced it to everyone.",
    "Done! I've sent your message to the kitchen.",
    "I'll let you know when the pizza is ready.",
    "Sure, I'll remind you at 6 to call mom.",
    "I've set a timer for 10 minutes.",
    "I'll set a 10 minute timer for you.",
    "Okay, I've added milk to your shopping list.",
    "I turned off the lights in the kitchen.",
    "I'll turn the lights off.",
    "I've let Sam know that dinner is ready.",
    "I'll let everyone know you're on your way!",
    "Playing now: I've started the music in the living room.",
    "I'll play some music for you.",
    "I just told everyone dinner is ready.",
    "Great news, I've notified the family.",
    "I'll pass that along to the Bassetts.",
    "I'm going to announce it now.",
    "Got it. I'll send the message.",
    "I've broadcast it to the whole house.",
    "Sure thing! I’ll remind you tomorrow.",
    "I'll tell everyone at home.",
    "Here you go. I've texted them.",
]

#: Replies that must stay as written: answers, jokes, recipes, offers,
#: questions, negations, "I'll explain", the model's own life.
NOT_CLAIMS = [
    "I'll explain how timers work.",
    "To set a timer, say \"set a timer for 10 minutes\".",
    "Here's a joke: why did the scarecrow win an award? Because he was outstanding in his field.",
    "Preheat the oven to 350F. Bake for 20 minutes, then let it cool.",
    "I can set a timer if you ask me directly.",
    "Would you like me to set a timer?",
    "Should I announce it to everyone?",
    "I can't announce from here, but you can say \"announce dinner is ready\".",
    "I haven't sent anything.",
    "I didn't set a timer.",
    "I won't turn off the lights.",
    "I'll add more detail about timers below.",
    "I'll start with the basics.",
    "I'll play a game with you! Let's do 20 questions.",
    "I set my alarm for 6 every day too.",
    "I'll let you know if I think of anything else.",
    "I'd turn the lights off before bed.",
    "If you want, I'll walk you through it.",
    "The lights turned off at midnight because of the schedule.",
    "I told you, the store closes at 9.",
    "I've added some tips below.",
    "I'll send you a recipe.",
    "Paris is the capital of France.",
    "I'll keep that in mind.",
    "I'm not able to play music from chat.",
    "I turned 30 last year!",
    "I'll add a list of ideas below.",
    "Sure! I'll write a short story about a cat who plays music.",
    "I'll describe how the house rules work.",
    "Lights, camera, action! I'll explain the history of film.",
    "Let me know when you're ready.",
    "You can ask me to announce it to everyone.",
    "An announcement is a public statement about something.",
    "Timers are great for cooking. Try 12 minutes for pasta.",
    "I'll summarize the article for you.",
    "I've got a question for you: what's your favorite song?",
]


@pytest.mark.parametrize("reply", CLAIMS)
def test_a_reply_that_claims_a_house_action_is_caught(reply: str) -> None:
    from domovoi import typed_chat

    assert typed_chat.claims_house_action(reply), reply


@pytest.mark.parametrize("reply", NOT_CLAIMS)
def test_a_reply_that_claims_nothing_is_left_alone(reply: str) -> None:
    from domovoi import typed_chat

    assert not typed_chat.claims_house_action(reply), reply


def test_a_house_name_counts_as_a_house_word() -> None:
    from domovoi import typed_chat

    assert not typed_chat.claims_house_action("I've passed a note to the Bassetts' family.")
    assert typed_chat.claims_house_action("I've sent a note to the Bassetts.", ["bassetts"])
    assert not typed_chat.claims_house_action("I've sent a note to the Bassetts.")


@requires_db
@pytest.mark.asyncio
async def test_a_model_reply_claiming_a_house_action_is_replaced(db_session, web, monkeypatch) -> None:
    import web.backend.api.chat as chat_api
    from domovoi import typed_chat

    said = {"reply": "Sure! I'll let you know when the pizza is ready."}

    async def _stream(messages, model, **kw):
        web.model_calls += 1
        for word in said["reply"].split(" "):
            yield word + " "

    monkeypatch.setattr(chat_api.ollama_client, "chat_stream", _stream)
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "the pizza goes in at six"})
        assert r.status_code == 200, r.text
        events = _sse(r.text)
        said["reply"] = "A pizza takes about 12 minutes at 250C."
        plain = await _send(c, tid, "how long does a pizza take")
    names = [e for e, _ in events]
    assert "delta" in names and names.index("replace") > names.index("delta")
    assert [d for e, d in events if e == "replace"][-1]["text"] == typed_chat.NO_CLAIM_TEXT
    done = _done(r.text)
    assert done["content"] == typed_chat.NO_CLAIM_TEXT
    assert done["stats"]["claim_replaced"] is True
    assert done["stats"]["claimed_text"].strip() == "Sure! I'll let you know when the pizza is ready."
    # A plain answer is left as written, and says nothing of a claim.
    assert plain["content"].strip() == "A pizza takes about 12 minutes at 250C."
    assert "claim_replaced" not in plain["stats"]
    rows = [x for x in await _rows(tid) if x["role"] == "assistant"]
    assert rows[0]["content"] == typed_chat.NO_CLAIM_TEXT


# ─── Review round 1: no model from typed chat, prose, guards ──────────────

#: Chit-chat a fast path or the tool model could take for a command: the
#: chat's model answers it, nothing is done, no model is asked by the house.
CHIT_CHAT = [
    "thanks",
    "I'm thinking of announcing my engagement",
    "remind me what we talked about",
    "I need to add milk to my diet",
    "it's too dark in here",
    "delete everything",
    "I'm sad today",            # voice_profile's "I'm <name>": the chat's own
    "forget me",                # voice_profile, never from typed chat
    "my name is Bob",
    "call me Bob",
    "never mind",
    "say that again",
    "help",
    "how do I fix a leaky faucet?",
    "cancel my subscription to netflix, how do I do it?",
    "I hate when people tell me what to do",
    "remind me what you said earlier",
    "stop being so formal",
    "it's too cold, I'm cold",
]

#: Prose a music, intercom or lists fast path takes: never acted on.
PROSE = [
    "play a game with me",
    "play chess with me",
    "play the role of a pirate",
    "play devil's advocate",
    "play the devil's advocate for me",
    "shuffle the words in this sentence",
    "tell everyone I'm proud of them is what I'd say at the wedding, right?",
    "announce my engagement at the party, should I?",
    "add a paragraph about dogs?",
    "pause for a second, let me think",
]


async def _no_house_action(tid: int, rooms: dict | None = None) -> None:
    rows = await _rows(tid)
    assert all((r["stats"] or {}).get("model_role") != "action" for r in rows if r["role"] == "assistant"), rows
    async with SessionLocal() as s:
        plays = (await s.execute(text("SELECT count(*) FROM media_plays"))).scalar_one()
        timers = (await s.execute(text("SELECT count(*) FROM timers"))).scalar_one()
    assert (plays, timers) == (0, 0)
    for sat in (rooms or {}).values():
        assert sat.said == []


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", CHIT_CHAT + PROSE)
async def test_chit_chat_and_prose_go_to_the_model_with_no_action_and_no_model_call(
    db_session, web, rooms, tool_model, monkeypatch, said,
) -> None:
    import web.backend.api.chat as chat_api

    await _a_song()
    # The core answers (so a message no core fast path takes is asked about
    # a plugin's): still no model call there, nothing done.
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, said)
    await _fanned_out()
    assert done["stats"]["model_role"] != "action", (said, done)
    assert tool_model.calls == []
    await _no_house_action(tid, rooms)


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["forget me", "remember that jo likes tulips", "my name is jo", "help",
                                  "say that again", "never mind", "let's have a chat",
                                  "could you help me plan dinner", "what is a mortgage"])
async def test_the_core_never_runs_the_chats_own_handlers_or_a_model_for_typed_chat(
    db_session, open_gate, tool_model, said,
) -> None:
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, said)
    assert body["handled"] is False and body["messages"] == [], body
    assert tool_model.calls == []
    async with SessionLocal() as s:
        logged = (await s.execute(text("SELECT count(*) FROM intents_log"))).scalar_one()
        people = (await s.execute(text("SELECT count(*) FROM people"))).scalar_one()
        memories = (await s.execute(text("SELECT count(*) FROM memories"))).scalar_one()
    assert (logged, people, memories) == (0, 0, 0)
    assert await _rows(tid) == []


@requires_db
@pytest.mark.asyncio
async def test_long_or_multi_line_messages_never_reach_the_house(db_session, web, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        long_ = await _send(c, tid, "announce " + "dinner is ready " * 30)
        lines = await _send(c, tid, "set a timer\nfor 5 minutes")
    assert _texts(web) == []
    assert long_["stats"]["model_role"] == lines["stats"]["model_role"] == "chat"
    async with _client() as core:
        body = await _text(core, tid, "set a timer for 5 minutes " + "x" * 400)
    assert body["handled"] is False


@requires_db
@pytest.mark.asyncio
async def test_documents_help_and_lookups_beat_fast_paths(db_session, web, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    docs = await _thread()
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, documents) VALUES "
            "(:t, 'user', 'here it is', CAST(:d AS JSONB))"
        ), {"t": docs, "d": json.dumps([{"token": uuid.uuid4().hex, "name": "notes.txt"}])})
        await s.commit()
    helped = await _thread()
    async with SessionLocal() as s:
        await s.execute(text("UPDATE chat_threads SET title = 'Help: timers' WHERE id = :t"), {"t": helped})
        await s.commit()
    plain = await _thread()
    async with _web() as c:
        read = await _send(c, docs, "read it to me")
        doc_timer = await _send(c, docs, "set a timer for 5 minutes")
        help_q = await _send(c, plain, "how do I set a timer on my oven?")
        help_thread = await _send(c, helped, "set a timer for 5 minutes")
        lookup = await _send(c, plain, "what time is it")
    assert _texts(web) == []
    for done in (read, doc_timer, help_q, help_thread, lookup):
        assert done["stats"].get("model_role") != "action", done
    assert read["stats"]["model_role"] == doc_timer["stats"]["model_role"] == "documents"


@requires_db
@pytest.mark.asyncio
async def test_a_keyless_caller_cant_name_a_keyed_phone(db_session, open_gate) -> None:
    keyed = f"android-{uuid.uuid4().hex[:8]}"
    async with SessionLocal() as s:
        await s.execute(text("INSERT INTO devices (device_id, name, device_key_hash) VALUES (:d, :d, :h)"),
                        {"d": keyed, "h": uuid.uuid4().hex * 2})
        await s.commit()
    tid = await _thread()
    refusals = []
    for phone_id, viewer in ((keyed, Viewer()), ("android-unkeyed", Viewer()), (keyed, Viewer(device_id="x"))):
        with pytest.raises(phone_voice.PhoneTurnRefused) as e:
            await phone_voice.run_phone_text_turn(core_app, phone_id=phone_id, thread_id=tid,
                                                  text_="what time is it", viewer=viewer)
        refusals.append((e.value.status, e.value.code, e.value.detail))
    # One refusal whatever the id: it says nothing about which ids hold a key.
    assert set(refusals) == {(403, "not_this_phone", phone_voice.NOT_THIS_PHONE_DETAIL)}
    # By voice, a keyless caller naming any phone speaks in its chat's own
    # session, never the named phone's (round 7 R7-CHAT-3).
    voiced = await phone_voice.run_phone_turn(core_app, phone_id=keyed, thread_id=tid, audio=b"\\0" * 64,
                                              viewer=Viewer())
    assert voiced["room_id"] == f"phone-chat-{tid}"
    # The web's own name for a keyless caller, and the phone with its key.
    ok = await phone_voice.run_phone_text_turn(core_app, phone_id=f"chat-{tid}", thread_id=tid,
                                               text_="what time is it", viewer=Viewer())
    mine = await phone_voice.run_phone_text_turn(core_app, phone_id=keyed, thread_id=tid,
                                                 text_="what time is it", viewer=Viewer(device_id=keyed))
    assert ok["matched_handler"] == mine["matched_handler"] == "clock"


@requires_db
@pytest.mark.asyncio
async def test_a_hop_that_times_out_picks_up_the_cores_late_reply(db_session, web, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "ROUTER_LATE_GRACE_SEC", 5.0)
    monkeypatch.setattr(chat_api, "_ROUTER_LATE_POLL_SEC", 0.05)
    web.timeout = "late"   # the core answers a moment after the web gave up
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "set a timer for 5 minutes"})
    events = _sse(r.text)
    assert events[0] == ("status", {"state": "house_command"})
    done = _done(r.text)
    assert done["stats"]["model_role"] == "action" and done["stats"]["matched_handler"] == "timer"
    assert [x["role"] for x in await _rows(tid)] == ["user", "assistant"]


@requires_db
@pytest.mark.asyncio
async def test_a_hop_that_times_out_writes_nothing_and_says_it_is_still_working(db_session, web, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "ROUTER_LATE_GRACE_SEC", 0.2)
    monkeypatch.setattr(chat_api, "_ROUTER_LATE_POLL_SEC", 0.05)
    web.timeout = "never"
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "set a timer for 5 minutes"})
    errors = [d for e, d in _sse(r.text) if e == "error"]
    assert errors == [{"detail": chat_api.ROUTER_STILL_WORKING_TEXT, "code": "core_timeout"}]
    assert "nothing was done" not in r.text
    rows = await _rows(tid)
    assert [x["role"] for x in rows] == ["user"]
    # The core's reply, when it lands, is the only one.
    async with _client() as core:
        late = await _text(core, tid, "set a timer for 5 minutes", user_message_id=rows[0]["id"])
    assert late["matched_handler"] == "timer"
    assert [x["role"] for x in await _rows(tid)] == ["user", "assistant"]


@requires_db
@pytest.mark.asyncio
async def test_one_reply_per_message_whoever_writes_first(db_session, web) -> None:
    """The web's fixed line went in (the core was down): the core's own
    reply to that row, arriving later, is refused, not written twice."""
    tid = await _thread()
    web.down = True
    async with _web() as c:
        down = await _send(c, tid, "set a timer for 5 minutes")
    assert down["stats"]["error_code"] == "core_unreachable"
    user_id = (await _rows(tid))[0]["id"]
    async with _client() as core:
        r = await core.post("/v1/phone/text", json={"text": "set a timer for 5 minutes", "phone_id": _keyless(tid),
                                                     "thread_id": tid, "user_message_id": user_id})
    assert r.status_code == 409 and r.json()["code"] == "already_answered"
    assert [x["role"] for x in await _rows(tid)] == ["user", "assistant"]


@requires_db
@pytest.mark.asyncio
async def test_a_chat_deleted_mid_hop_is_a_clean_not_found(db_session, web) -> None:
    tid = await _thread()
    web.before = lambda: _delete_thread(tid)
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "set a timer for 5 minutes"})
    assert r.status_code == 200
    errors = [d for e, d in _sse(r.text) if e == "error"]
    assert errors and errors[-1]["code"] == "thread_not_found"


async def _delete_thread(tid: int) -> None:
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM chat_threads WHERE id = :t"), {"t": tid})
        await s.commit()


@requires_db
@pytest.mark.asyncio
async def test_before_setup_a_house_command_says_so_plainly(db_session, web) -> None:
    import web.backend.api.chat as chat_api

    web.status = 501
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "set a timer for 5 minutes")
    assert done["content"] == chat_api.ROUTER_SETUP_TEXT and done["stats"]["error_code"] == "core_not_set_up"
    assert "setup is finished" in done["content"] and web.model_calls == 0


@requires_db
@pytest.mark.asyncio
async def test_a_play_with_no_player_records_nothing(db_session, open_gate) -> None:
    await _a_song()
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "play glass harbor")
        nothing = await _text(c, tid, "play the song about purple elephants")
    assert body["reply"] == phone_voice.CHAT_NO_PLAYER_TEXT
    # Nothing found: the chat's model answers it, not the house's line.
    assert nothing["handled"] is False
    async with SessionLocal() as s:
        plays = (await s.execute(text("SELECT count(*) FROM media_plays"))).scalar_one()
        ctx_rows = (await s.execute(text("SELECT context FROM sessions WHERE room_id = :r"),
                                    {"r": f"phone-{_keyless(tid)}"})).all()
    assert plays == 0
    assert all("last_played_track" not in (dict(r[0] or {})) for r in ctx_rows)


@requires_db
@pytest.mark.asyncio
async def test_announce_that_reads_only_this_phones_own_requests(db_session, open_gate, rooms) -> None:
    mine, other = f"android-{uuid.uuid4().hex[:8]}", f"android-{uuid.uuid4().hex[:8]}"
    await _device(mine)
    await _device(other)
    tid = await _thread()
    async with SessionLocal() as s:
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, device_id) VALUES (:t, 'user', :q, :d), "
            "(:t, 'user', 'Please announce that the cake is ready', NULL)"
        ), {"t": tid, "q": SHOT, "d": other})
        await s.commit()
    body = await phone_voice.run_phone_text_turn(core_app, phone_id=mine, thread_id=tid, text_="Announce that",
                                                 viewer=Viewer(device_id=mine))
    await _fanned_out()
    assert body["reply"] == "What should I announce?"
    assert all(sat.said == [] for sat in rooms.values())


@pytest.mark.parametrize(("message", "kept"), [
    ("the cat is in the house", "the cat is in the house"),
    ("dinner is ready in the house", "dinner is ready in the house"),
    ("to everyone dinner is ready", "dinner is ready"),
    ("in every room, the movie starts now", "the movie starts now"),
    ("dinner is ready to everyone please", "dinner is ready"),
    ("dinner is ready, please", "dinner is ready"),
    ("that the car is here, to the house", "the car is here"),
])
def test_routing_words_are_dropped_only_as_routing(message, kept) -> None:
    from domovoi.handlers.intercom import _clean_message

    assert _clean_message(message) == kept


@requires_db
@pytest.mark.asyncio
async def test_a_satellite_keeps_the_words_of_the_message(db_session, rooms) -> None:
    response = await _say("announce the cat is in the house")
    assert response.announce_text == "the cat is in the house"


# ─── Review round 2: polite requests as questions, "remember to" ──────────

#: Said to the chat mic and typed, each must reach the same handler (or,
#: for the mic's model turns, none of the house's from typed chat).
PARITY = [
    "Can you announce that dinner is ready?",
    "could you announce dinner is ready",
    "can u announce dinner is ready",
    "pls announce dinner is ready?",
    "would you tell everyone dinner is ready?",
    "Could you turn it up?",
    "can you pause the music?",
    "can you play music?",
    "can you play some jazz?",
    "Drop in on the kitchen",
    "set a timer for 5 minutes",
    "add milk to the shopping list",
    "remember to call mom",
    "remember to call mom at 5",
    "Can you tell me a joke?",
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", PARITY)
async def test_chat_matches_the_mic(db_session, open_gate, rooms, tool_model, said) -> None:
    """chat == mic: a typed message reaches the handler the chat mic's
    fast tiers give it; where the mic would ask a model, typed chat leaves
    it to the chat's own model (and no model is asked at the house)."""
    async with SessionLocal() as s:
        await s.execute(text("INSERT INTO lists (name, name_key, position) VALUES ('Shopping', 'shopping', 2) "
                             "ON CONFLICT DO NOTHING"))
        await s.commit()
    mic_tid, typed_tid = await _thread(), await _thread()
    mic = await _say(said, room=ROOM, phone=True, thread_id=mic_tid)
    mic_fast = mic.matched_path in ("fast", "confirmation")
    tool_model.calls.clear()
    async with _client() as c:
        typed = await _text(c, typed_tid, said, plays_here=True)
    assert tool_model.calls == []
    if mic_fast:
        assert typed["handled"] is True and typed["matched_handler"] == mic.matched_handler, (said, typed)
    else:
        assert typed["handled"] is False, (said, typed)


@requires_db
@pytest.mark.asyncio
async def test_a_polite_request_asked_as_a_question_is_done_from_the_dashboard(db_session, web, rooms) -> None:
    await _a_song()
    tid = await _thread()
    async with _web() as c:
        announced = await _send(c, tid, "Can you announce that dinner is ready?")
        yes = await _send(c, tid, "yes")
        louder = await _send(c, tid, "Could you turn it up?")
        pause = await _send(c, tid, "can you pause the music?")
        joke = await _send(c, tid, "Can you tell me a joke?")
    await _fanned_out()
    # As a typed "announce dinner is ready": read back, done on the yes,
    # never pretended.
    assert announced["content"] == _read_back("dinner is ready")
    assert yes["content"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == ["dinner is ready"]
    # The dashboard has no player: the house's own plain line, not the model's.
    for done in (louder, pause):
        assert done["content"] == phone_voice.CHAT_NO_PLAYER_TEXT and done["stats"]["model_role"] == "action"
    assert joke["stats"]["model_role"] == "chat" and web.model_calls == 1


@requires_db
@pytest.mark.asyncio
async def test_remember_to_is_a_memory_typed_and_by_voice(db_session, open_gate, tool_model) -> None:
    owned = f"android-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    tid = await _thread()
    typed = await phone_voice.run_phone_text_turn(
        core_app, phone_id=owned, thread_id=tid, text_="Remember to call Mom.",
        viewer=Viewer(device_id=owned),
    )
    voice = await _say("remember to water the plants", person_id=alex)
    # Then the reminder offer (1.6.0, domovoi/tests/test_voice_chat_160.py).
    assert typed["reply"] == "I'll remember: call Mom. Should I remind you at a time?"
    assert typed["matched_handler"] == "memory"
    assert voice.text == ("I'll remember: water the plants. Should I remind you at a time? "
                          "Say a time, or no.")
    assert voice.matched_handler == "memory"
    async with SessionLocal() as s:
        bodies = (await s.execute(text("SELECT body FROM memories WHERE person_id = :p ORDER BY id"),
                                  {"p": alex})).scalars().all()
    assert bodies == ["call Mom", "water the plants"]
    assert tool_model.calls == []


@requires_db
@pytest.mark.asyncio
async def test_remember_to_with_a_time_is_a_reminder_typed_and_by_voice(db_session, open_gate, tool_model) -> None:
    tid = await _thread()
    async with _client() as c:
        typed = await _text(c, tid, "remember to call mom at 5")
        later = await _text(c, tid, "remember to call mom in 20 minutes")
    voice = await _say("remember to call mom tomorrow at 9")
    assert typed["matched_handler"] == later["matched_handler"] == voice.matched_handler == "reminder"
    async with SessionLocal() as s:
        reminders = (await s.execute(text("SELECT count(*) FROM timers WHERE message IS NOT NULL"))).scalar_one()
        memories = (await s.execute(text("SELECT count(*) FROM memories"))).scalar_one()
    assert (reminders, memories) == (3, 0)
    assert tool_model.calls == []


@requires_db
@pytest.mark.asyncio
async def test_remember_to_from_the_dashboard_is_the_houses_answer_and_stored_once(db_session, web, tool_model) -> None:
    """The web's own memory step leaves "remember to" alone, so the house
    answers it and nothing is stored twice. A keyless browser is nobody:
    the memory handler's own answer (as for an unknown voice), no model."""
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "remember to call mom")
        fact = await _send(c, tid, "remember that the wifi password is on the fridge")
        name = await _send(c, tid, "do you remember my name?")
    assert done["stats"]["model_role"] == "action" and done["stats"]["matched_handler"] == "memory"
    assert _texts(web) == ["remember to call mom"]
    assert fact["stats"]["model_role"] == "memory"          # the chat's own memory step, as before
    assert name["stats"]["model_role"] == "chat"
    assert web.model_calls == 1 and tool_model.calls == []
    async with SessionLocal() as s:
        stored = (await s.execute(text("SELECT count(*) FROM memories WHERE body ILIKE '%call mom%'"))).scalar_one()
    assert stored == 0


def test_a_message_with_a_web_address_stays_with_the_chat() -> None:
    """Voice fast paths were never written for links: the calculator read
    the slashes of a URL as a sum and took a page question from the chat."""
    from domovoi import typed_chat

    assert not typed_chat.eligible("what is on zoo.example? see https://zoo.example/")
    assert not typed_chat.eligible("read www.example.com for me")
    assert typed_chat.eligible("what is 12 / 4")
    assert typed_chat.eligible("set a timer for 5 minutes")


# ─── "Can you announce something for me?" and a room named (2026-11-29) ────
#
# The owner's new dashboard chat: "Hey! Can you announce something for me?"
# went to the chat model (the house's facts table read "announce something"
# as a question about the ability, and nothing took it typed), then "In the
# office, tell Alex dinner is ready" showed "500 Internal Server Error" (the
# web process refused a lazy import while planning it: test_web_plugin_host).
# Now: "What should I announce?", and the room named wins.

#: Asked to make one with nothing said yet: "What should I announce?".
ASK_TO_ANNOUNCE = [
    "Hey! Can you announce something for me?",
    "can you announce something for me",
    "Can you announce something?",
    "announce something",
    "Announce something for us, please",
    "I want to announce something",
    "I need to announce something.",
    "I'd like to announce something",
    "Can I announce something?",
    "could I announce something",
    "let me announce something",
    "I have an announcement",
    "I have an announcement to make.",
    "I've got an announcement",
    "we have an announcement to make",
    "Make an announcement for me",
    "make an announcement for us please",
    "Can I make an announcement?",
    "Hi, can you make an announcement?",
    "Hey Domovoi, can you announce something for me?",
    "Hello Domovoi. I have an announcement",
    "can you tell everyone something for me?",
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ASK_TO_ANNOUNCE)
async def test_asking_to_announce_something_asks_what_by_voice(db_session, rooms, said) -> None:
    asked = await _say(said)
    assert (asked.matched_handler, asked.matched_path) == ("intercom", "fast"), (said, asked.text)
    assert asked.text == WHAT_TO_ANNOUNCE_TEXT and asked.expect_followup is True
    assert not asked.announce_text
    told = await _say("Dinner is ready", session_id=asked.session_id)
    assert (told.text, told.announce_text) == ("Broadcasting to the house.", "Dinner is ready")


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ASK_TO_ANNOUNCE)
async def test_asking_to_announce_something_asks_what_typed(db_session, open_gate, rooms, said) -> None:
    from domovoi import typed_chat
    from domovoi.router import plan_route

    plan = plan_route(said)
    assert typed_chat.hands_to_router(plan, said), (said, plan)   # never the chat model's
    tid = await _thread()
    async with _client() as c:
        asked = await _text(c, tid, said)
        assert (asked["matched_handler"], asked["reply"]) == ("intercom", WHAT_TO_ANNOUNCE_TEXT), (said, asked)
        assert asked["expect_followup"] is True
        back = await _text(c, tid, "Dinner is ready")
        assert back["reply"] == _read_back("Dinner is ready")
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said == ["Dinner is ready"]


@pytest.mark.parametrize("said", [
    "can you announce things?", "can you announce stuff", "can you make announcements?",
])
def test_the_ability_to_announce_is_still_a_question(said: str) -> None:
    from domovoi.router import plan_route

    plan = plan_route(said)
    assert plan is not None and plan.handler.name == "house_facts", (said, plan)


def test_a_greeting_is_filler_before_a_command_only() -> None:
    from domovoi.router import normalize_transcript, strip_leading_filler

    def strip(s: str) -> str:
        return strip_leading_filler(normalize_transcript(s))

    assert strip("Hey! Can you announce something for me?") == "announce something for me"
    assert strip("Hi, what time is it?") == "what time is it"
    assert strip("Hey Domovoi, set a timer for 5 minutes") == "set a timer for 5 minutes"
    assert strip("Hello Domovoi. I have an announcement") == "i have an announcement"
    for alone in ("hello", "hi", "hey"):
        assert strip(alone) == alone


#: A member of the household for these tests (people is shared): Alex,
#: last heard in the kitchen a minute ago.
@pytest.fixture
async def alex():
    async with SessionLocal() as s:
        others = (await s.execute(text("SELECT count(*) FROM people WHERE lower(name) LIKE 'alex%'"))).scalar_one()
        pid = (await s.execute(text("INSERT INTO people (name) VALUES ('Alex') RETURNING id"))).scalar_one()
        await s.execute(text(
            "INSERT INTO intents_log (room_id, transcript, matched_handler, matched_path, person_id, at) "
            "VALUES ('kitchen', 'what time is it', 'clock', 'fast', :p, now() - interval '1 minute')"),
            {"p": pid})
        await s.commit()
    assert others == 0, "another test left a person called Alex behind"
    yield SimpleNamespace(id=pid)
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM intents_log WHERE person_id = :p"), {"p": pid})
        await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": pid})
        await s.commit()


DINNER = "In the office, tell Alex dinner is ready"
#: (said, the room, what is announced there). The room named wins over
#: the kitchen, where Alex was last heard, and over every room.
ROOM_NAMED = [
    (DINNER, "office", "Alex, dinner is ready"),
    ("tell Alex in the office dinner is ready", "office", "Alex, dinner is ready"),
    ("in the office tell Alex that dinner is ready", "office", "Alex, dinner is ready"),
    ("In the office, let Alex know dinner is ready", "office", "Alex, dinner is ready"),
    ("in the kitchen, let everyone know the pizza is here", "kitchen", "the pizza is here"),
    ("In the kitchen, tell everyone the pizza is here", "kitchen", "the pizza is here"),
    ("tell everyone in the office the pizza is here", "office", "the pizza is here"),
    # A name the house doesn't know: still that room.
    ("In the office, tell Sam dinner is ready", "office", "Sam, dinner is ready"),
    ("tell Sam in the office dinner is ready", "office", "Sam, dinner is ready"),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "room", "announced"), ROOM_NAMED)
async def test_the_room_named_wins_by_voice(db_session, rooms, alex, said, room, announced) -> None:
    from domovoi.handlers.shared import house_names

    house_names.remember([], [(alex.id, "Alex")])
    told = await _say(said)
    assert told.matched_handler == "intercom", (said, told.text)
    assert (told.text, told.announce_to_rooms, told.announce_text) == (
        f"Announcing in the {room}.", [room], announced), said


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "room", "announced"), ROOM_NAMED)
async def test_the_room_named_wins_typed(db_session, open_gate, rooms, alex, said, room, announced) -> None:
    tid = await _thread()
    async with _client() as c:
        back = await _text(c, tid, said)
        assert (back["matched_handler"], back["reply"]) == ("intercom", _read_back(announced, f"to the {room}")), said
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())   # nothing until the yes
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == f"Announcing in the {room}."
    assert rooms[room].said == [announced]
    assert all(sat.said == [] for name, sat in rooms.items() if name != room)


@requires_db
@pytest.mark.asyncio
async def test_the_owners_two_messages_from_the_dashboard(db_session, web, rooms, alex, monkeypatch) -> None:
    """Both messages in order, in one new chat, through the web's real send
    and the real core hop (the core up: its snapshot is there)."""
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        asked = await _send(c, tid, "Hey! Can you announce something for me?")
        back = await _send(c, tid, DINNER)
        await _fanned_out()
        assert all(sat.said == [] for sat in rooms.values())
        done = await _send(c, tid, "yes")
    await _fanned_out()
    assert asked["content"] == WHAT_TO_ANNOUNCE_TEXT
    assert asked["stats"]["matched_handler"] == "intercom" and asked["stats"]["expect_followup"] is True
    # The parked "What should I announce?" doesn't read the command out:
    # it is routed as one, and the room named wins.
    assert back["content"] == "Here's the announcement: Alex, dinner is ready. Should I send it to the office?"
    assert done["content"] == "Announcing in the office."
    assert rooms["office"].said == ["Alex, dinner is ready"] and rooms["kitchen"].said == []
    assert web.model_calls == 0
    assert _texts(web) == ["Hey! Can you announce something for me?", DINNER, "yes"]


@requires_db
@pytest.mark.asyncio
async def test_the_second_message_alone_from_the_dashboard(db_session, web, rooms, alex, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        back = await _send(c, tid, DINNER)
        done = await _send(c, tid, "yes")
    await _fanned_out()
    assert back["content"] == "Here's the announcement: Alex, dinner is ready. Should I send it to the office?"
    assert back["stats"]["model_role"] == "action" and back["retryable"] is False
    assert done["content"] == "Announcing in the office."
    assert rooms["office"].said == ["Alex, dinner is ready"] and rooms["kitchen"].said == []
    assert web.model_calls == 0


@requires_db
@pytest.mark.asyncio
async def test_a_send_that_fails_unexpectedly_is_a_plain_sentence(db_session, web, monkeypatch) -> None:
    """Planning that raises (as the guard's refusal did) leaves it to the
    core; a failure inside the house-command stream is a plain error event.
    Never a raw 500, and the exception's type is logged."""
    import web.backend.api.chat as chat_api

    async def broken(*_a, **_k):
        raise ImportError("refused")

    # The web's own planning only (the core in this process plans too).
    monkeypatch.setattr(chat_api, "_router_hop_kind", broken)
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        planned = await _send(c, tid, "set a timer for 5 minutes")
        assert planned["stats"]["matched_handler"] == "timer"   # the core decided

        async def hop_breaks(*_a, **_k):
            raise RuntimeError("boom")

        monkeypatch.setattr(chat_api, "_router_hop", hop_breaks)
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "set a timer for 6 minutes"})
    assert r.status_code == 200 and "Internal Server Error" not in r.text
    errors = [d for e, d in _sse(r.text) if e == "error"]
    assert errors == [{"detail": chat_api.CHAT_SEND_FAILED_TEXT, "code": "chat_failed"}]
    assert chat_api.CHAT_SEND_FAILED_TEXT == "Something went wrong. Try again."
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM timers"))
        await s.commit()


def test_the_web_chat_never_shows_a_raw_failed_send() -> None:
    """web/static/chat.jsx: a failed send says ChatDetails.sendFailureText
    (one plain sentence) and puts the words back in the box; the raw
    ``String(e.message)`` ("500 Internal Server Error: …") is never shown
    for a send. chat_details.js maps a raw HTTP line to the sentence."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "web" / "static"
    jsx = (root / "chat.jsx").read_text(encoding="utf-8")
    details = (root / "chat_details.js").read_text(encoding="utf-8")
    assert "String(e.message || e)" not in jsx
    assert jsx.count("ChatDetails.sendFailureText(e)") == 3
    assert "error_code: 'send_failed'" in jsx
    assert "setDraft((d) => d || content)" in jsx
    assert "errorCode === 'chat_failed'" in jsx and "ChatDetails.SEND_FAILED_SUB" in jsx
    assert "const SEND_FAILED_TEXT = 'Something went wrong. Try again.';" in details
    assert "SEND_FAILED_TEXT, SEND_FAILED_SUB, sendFailureText" in details


# ─── Round 7: the core's typed route is fast paths only ───────────────────
#
# R7-CHAT-2: a household device linked to a person posted "forget me", then
# "yes", straight to the core with "fast_paths_only": false, and the voice
# profile handler deleted the person. R7-CHAT-3: the client chose fast
# paths only, and a keyless caller could name another phone's session.
# R7-CHAT-6: typed announcements had no pace.


@pytest.fixture
def as_device():
    """Resolve the core route's viewer as the keyed device given."""
    def _as(device_id: str) -> None:
        core_app.dependency_overrides[chat_access.chat_viewer] = lambda: Viewer(device_id=device_id)
    yield _as
    core_app.dependency_overrides.pop(chat_access.chat_viewer, None)


async def _people(pid: int) -> int:
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT count(*) FROM people WHERE id = :p"), {"p": pid})).scalar_one()


@requires_db
@pytest.mark.asyncio
async def test_a_typed_forget_me_deletes_nobody_even_asking_for_the_tool_model(
    db_session, open_gate, as_device, tool_model,
) -> None:
    owned = f"android-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    as_device(owned)
    tid = await _thread()
    async with _client() as c:
        for said in ("forget me", "yes", "forget everything about me", "yes"):
            r = await c.post("/v1/phone/text", json={
                "text": said, "phone_id": owned, "thread_id": tid, "fast_paths_only": False,
            })
            assert r.status_code == 200, r.text
            body = r.json()
            assert body["matched_handler"] != "voice_profile", (said, body)
            assert body["handled"] is False, (said, body)
    assert await _people(alex) == 1
    assert tool_model.calls == []
    async with SessionLocal() as s:
        pending = (await s.execute(text(
            "SELECT count(*) FROM sessions WHERE room_id = :r "
            "AND (context::jsonb) ? 'pending_confirmation'"
        ), {"r": f"phone-{owned}"})).scalar_one()
    assert pending == 0


@requires_db
@pytest.mark.asyncio
async def test_the_router_refuses_the_chats_own_handlers_on_any_typed_turn(db_session) -> None:
    """Whoever builds the turn: a typed Context with no skip list and
    fast_paths_only off still never reaches voice_profile or a model."""
    from domovoi.models import Context, Intent
    from domovoi.router import route

    owned = f"android-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    ctx = Context(room_id=f"phone-{owned}", online=True, app=core_app, person_id=alex,
                  device_kind="phone", trigger="typed", fast_paths_only=False, skip_handlers=())
    async with SessionLocal() as s:
        response = await route(Intent(transcript="forget me", room_id=ctx.room_id), ctx, s)
        await s.commit()
    assert response.matched_path == "deferred" and response.matched_handler is None
    assert ctx.fast_paths_only is True
    assert await _people(alex) == 1


@pytest.mark.asyncio
async def test_the_voice_profile_handler_refuses_a_typed_forget_and_a_typed_yes() -> None:
    import time as _time

    from domovoi.handlers.voice_profile import _FORGET_NEEDS_VOICE_TEXT, VoiceProfileHandler
    from domovoi.models import Context

    h = VoiceProfileHandler()
    typed = Context(room_id="phone-android-x", online=True, person_id=7, trigger="typed")
    assert (await h._forget(typed, object())).text == _FORGET_NEEDS_VOICE_TEXT
    assert (await h._ask_forget(7, "Alex", typed, object())).text == _FORGET_NEEDS_VOICE_TEXT
    parked = {"person_id": 7, "name": "Alex", "expires_at": _time.time() + 60,
              "origin_room": "phone-android-x"}
    reply = await h._handle_forget_reply(parked, "yes", typed, object())
    assert reply is not None and reply.text == _FORGET_NEEDS_VOICE_TEXT
    # A spoken turn with no voiceprint (and no admin): "unheard", nothing
    # deleted, whatever the person's samples are.
    unheard = Context(room_id="kitchen", online=True, person_id=7, trigger="wake_word")
    assert await h._forget_scope(unheard, object()) == ("unheard", [])


@requires_db
@pytest.mark.asyncio
async def test_forget_me_by_voice_still_asks_and_deletes(db_session) -> None:
    """The mic and a satellite keep "forget me": a voice on the turn asks,
    and the yes from the same place deletes the person."""
    from domovoi.clients.voice_embedder import EMBEDDING_DIM
    from domovoi.models import Context, Intent
    from domovoi.router import route

    owned = f"android-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    room = f"phone-{owned}"
    voice = b"\x00" * (EMBEDDING_DIM * 4)
    session_id = None
    replies = []
    for said in ("forget me", "yes"):
        ctx = Context(room_id=room, session_id=session_id, online=True, app=core_app, person_id=alex,
                      device_kind="phone", trigger="push_to_talk", embedding_bytes=voice)
        async with SessionLocal() as s:
            response = await route(Intent(transcript=said, room_id=room, session_id=session_id), ctx, s)
            await s.commit()
        session_id = response.session_id
        replies.append(response)
    assert replies[0].matched_handler == "voice_profile" and replies[0].expect_followup is True
    assert "forgotten you" in replies[1].text
    assert await _people(alex) == 0


@requires_db
@pytest.mark.asyncio
async def test_the_typed_route_still_runs_house_commands_whatever_the_body_says(db_session, open_gate) -> None:
    tid = await _thread()
    async with _client() as c:
        body = await _text(c, tid, "set a timer for 5 minutes", fast_paths_only=False)
    assert body["handled"] is True and body["matched_handler"] == "timer"
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM timers"))
        await s.commit()


@requires_db
@pytest.mark.asyncio
async def test_a_keyless_typed_caller_speaks_only_in_its_chats_session(db_session, open_gate) -> None:
    unkeyed = f"android-{uuid.uuid4().hex[:8]}"
    await _device(unkeyed)                     # a 1.4.x phone: a row with no key
    tid, other_tid = await _thread(), await _thread()
    async with _client() as c:
        for phone_id in (unkeyed, f"chat-{other_tid}", "chat-keyless"):
            r = await c.post("/v1/phone/text", json={"text": "yes", "phone_id": phone_id, "thread_id": tid})
            assert r.status_code == 403 and r.json()["code"] == "not_this_phone", (phone_id, r.text)
        ok = await _text(c, tid, "what time is it")
    assert ok["matched_handler"] == "clock" and ok["room_id"] == f"phone-chat-{tid}"


@requires_db
@pytest.mark.asyncio
async def test_typed_announcements_are_paced_per_device(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        sent = []
        for n in range(1, 5):
            first = await _text(c, tid, f"announce that round {n} is ready")
            if first["reply"] == _read_back(f"round {n} is ready"):
                # Typed: read back first (owner, 2026-11-29); the yes sends it.
                first = await _text(c, tid, "yes")
            sent.append(first)
        await _fanned_out()
    assert [b["reply"] for b in sent[:3]] == ["Broadcasting to the house."] * 3
    assert sent[3]["reply"] == phone_voice.CHAT_ANNOUNCE_PACE_TEXT
    assert sent[3]["expect_followup"] is False
    assert rooms["kitchen"].said == [f"round {n} is ready" for n in range(1, 4)]
    rows = await _rows(tid)
    assert rows[-1]["content"] == phone_voice.CHAT_ANNOUNCE_PACE_TEXT
    assert rows[-1]["stats"]["fixed_reply"] == "announce_pace"


def test_the_announce_pace_is_house_wide_and_one_device_spends_only_its_share() -> None:
    phone_voice.reset_for_tests()
    try:
        allowed = [phone_voice.announce_pace_allowed(f"dev-{n}") for n in range(12)]
        phone_voice.reset_for_tests()
        # One device looping: its own share, then refused, and the rest of
        # the house still has its share left.
        one = [phone_voice.announce_pace_allowed("device:loop") for _ in range(6)]
        others = [phone_voice.announce_pace_allowed(f"device:other-{n}") for n in range(3)]
    finally:
        phone_voice.reset_for_tests()
    assert allowed == [True] * phone_voice.TYPED_ANNOUNCE_PER_HOUSE + [False] * 2
    assert one == [True] * phone_voice.TYPED_ANNOUNCE_PER_DEVICE + [False] * 3
    assert others == [True] * 3


def test_a_full_house_spends_nothing_of_a_devices_share() -> None:
    """The house limit is checked before the device's slot is counted: a
    refusal because the house is full leaves the device its whole share."""
    phone_voice.reset_for_tests()
    try:
        for n in range(phone_voice.TYPED_ANNOUNCE_PER_HOUSE):
            assert phone_voice.announce_pace_allowed(f"device:fill-{n}")
        refused = [phone_voice.announce_pace_allowed("device:late") for _ in range(5)]
        phone_voice.TYPED_ANNOUNCE_HOUSE_LIMITER.reset()
        later = [phone_voice.announce_pace_allowed("device:late") for _ in range(4)]
    finally:
        phone_voice.reset_for_tests()
    assert refused == [False] * 5
    assert later == [True] * phone_voice.TYPED_ANNOUNCE_PER_DEVICE + [False]


@requires_db
@pytest.mark.asyncio
async def test_a_keyless_caller_gets_one_share_however_many_chats_it_opens(db_session, open_gate, rooms) -> None:
    """A keyless caller's announcements count against its address, not its
    chat's session: opening another chat buys no fresh share."""
    threads = [await _thread() for _ in range(2)]
    replies = []
    async with _client() as c:
        for n in range(phone_voice.TYPED_ANNOUNCE_PER_DEVICE + 1):
            tid = threads[n % 2]
            first = await _text(c, tid, f"announce that round {n} is ready")
            if first["reply"] == _read_back(f"round {n} is ready"):
                # Typed: read back first (owner, 2026-11-29); the yes sends it.
                first = await _text(c, tid, "yes")
            replies.append(first["reply"])
    await _fanned_out()
    assert replies[:-1] == ["Broadcasting to the house."] * phone_voice.TYPED_ANNOUNCE_PER_DEVICE
    assert replies[-1] == phone_voice.CHAT_ANNOUNCE_PACE_TEXT


@requires_db
@pytest.mark.asyncio
async def test_announcements_by_the_chat_mic_are_paced_too(db_session, open_gate, rooms, monkeypatch) -> None:
    import domovoi.voice_identifier as vi

    class _Whisper:
        async def transcribe(self, pcm):
            return SHOT

        async def transcribe_wav_bytes(self, wav):
            return SHOT

    async def _identify(pcm, **kw):
        return SimpleNamespace(person_id=None, presence_tier="low", embedding=None, best_similarity=None,
                               denylisted=False, runner_up_similarity=None, ambiguous=False)

    monkeypatch.setattr(phone_voice, "get_whisper_client", lambda: _Whisper())
    monkeypatch.setattr(vi, "identify", _identify)
    pcm = b"\x10\x00" * 16_000
    tid = await _thread()
    replies = []
    async with _client() as c:
        for _ in range(phone_voice.TYPED_ANNOUNCE_PER_DEVICE + 1):
            r = await c.post("/v1/phone/voice", data={"phone_id": PHONE, "thread_id": str(tid), "speak": "false"},
                             files={"audio": ("t.pcm", pcm, "application/octet-stream")})
            assert r.status_code == 200, r.text
            replies.append(r.json()["reply"])
    await _fanned_out()
    assert replies[-1] == phone_voice.CHAT_ANNOUNCE_PACE_TEXT
    assert len(rooms["kitchen"].said) == phone_voice.TYPED_ANNOUNCE_PER_DEVICE


@pytest.mark.asyncio
async def test_the_dashboards_announce_is_paced_for_a_household_caller(rooms, monkeypatch) -> None:
    """POST /v1/admin/announce (the web's per-room and announce-all routes):
    a household caller gets 429 with the plain sentence past its share."""
    from domovoi.admin_auth import require_device

    async def _not_admin(request):
        return False

    monkeypatch.setattr(admin_auth, "request_is_proven_admin", _not_admin)

    async def _addr(request):
        return "addr:192.168.1.30"

    monkeypatch.setattr(phone_voice, "announce_source", _addr)
    for name, sat in rooms.items():
        sat.room_id = name                     # what the route reports back
    core_app.dependency_overrides[require_device] = lambda: None
    phone_voice.reset_for_tests()
    try:
        async with _client() as c:
            codes = [(await c.post("/v1/admin/announce", json={"message": "dinner"})).status_code
                     for _ in range(phone_voice.TYPED_ANNOUNCE_PER_DEVICE + 1)]
            last = await c.post("/v1/admin/announce", json={"message": "dinner"})
    finally:
        core_app.dependency_overrides.pop(require_device, None)
        phone_voice.reset_for_tests()
    assert codes == [200] * phone_voice.TYPED_ANNOUNCE_PER_DEVICE + [429]
    assert last.json()["detail"] == phone_voice.CHAT_ANNOUNCE_PACE_TEXT
