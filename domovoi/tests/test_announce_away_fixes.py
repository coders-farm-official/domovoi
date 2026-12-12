"""The owner's away-chat announcements (2026-11-29), by voice, typed and
from away.

He typed, from away (typed chat over the house's onion; the house ran
main):

1. "can you announce that im omw home please?": "Broadcasting to the
   house." at once. Typed and away chat now read EVERY announcement back
   first, "announce …" too ("Here's the announcement: im omw home. Should I
   send it to every room?"); a yes announces it. Voice still announces at
   once.
2. "Nice! can you broadcast in the office that its working": went to the
   chat model, which wrote "Office informed: the announcement system is
   online." and announced nothing. (a) "Nice!" was no filler the router
   knew, so no fast path matched; (b) the backstop only knew first-person
   claims ("I've announced …"). Now "Nice!" is filler, the office is where
   it goes, and the backstop knows claims with no "I" and, by intent,
   replaces any model reply to a request shaped as a house action.
3. "announce in office its working and online": broadcast to EVERY room as
   the words "in office its working and online". Now the room said after
   "announce" / "broadcast" is where it goes (matched as the house names its
   rooms) and is never said; a room the house doesn't have is said so.
4. The room-targeted read-back names the room: "… Should I send it to the
   office?", and a yes announces there only.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from domovoi import admin_auth, chat_access
from domovoi import typed_chat
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import _db  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_chat_actions import (  # noqa: F401 — fixtures and helpers
    _client,
    _done,
    _fanned_out,
    _read_back,
    _say,
    _send,
    _sse,
    _text,
    _thread,
    _web,
    open_gate,
    own_threads,
    rooms,
    web,
)

OMW = "can you announce that im omw home please?"
NICE = "Nice! can you broadcast in the office that its working"
IN_OFFICE = "announce in office its working and online"


# ─── 1. A typed "announce …" is read back; voice announces at once ────────


@requires_db
@pytest.mark.asyncio
async def test_omw_by_voice_is_announced_at_once(db_session, rooms) -> None:
    response = await _say(OMW)
    assert response.matched_handler == "intercom"
    assert (response.text, response.announce_text) == ("Broadcasting to the house.", "im omw home")
    assert sorted(response.announce_to_rooms) == ["kitchen", "office"]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "announced"), [
    (OMW, "im omw home"),
    ("announce dinner is ready", "dinner is ready"),
    ("Broadcast that the car is here", "the car is here"),
    ("announce to everyone: pizza's here", "pizza's here"),
])
async def test_a_typed_announce_is_read_back_then_broadcast_on_a_yes(
    db_session, open_gate, rooms, said, announced,
) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, said, fast_paths_only=True)
        await _fanned_out()
        assert first["matched_handler"] == "intercom", first
        assert first["reply"] == _read_back(announced), first
        assert first["expect_followup"] is True
        assert all(sat.said == [] for sat in rooms.values())   # nothing until the yes
        yes = await _text(c, tid, "yes", fast_paths_only=True)
    await _fanned_out()
    assert yes["reply"] == "Broadcasting to the house."
    assert rooms["kitchen"].said == rooms["office"].said == [announced]


@requires_db
@pytest.mark.asyncio
async def test_no_to_a_typed_announce_announces_nothing(db_session, open_gate, rooms) -> None:
    tid = await _thread()
    async with _client() as c:
        await _text(c, tid, "announce dinner is ready", fast_paths_only=True)
        no = await _text(c, tid, "no", fast_paths_only=True)
    await _fanned_out()
    assert no["reply"] == "Okay, I won't announce anything."
    assert all(sat.said == [] for sat in rooms.values())


# ─── 2a, 3, 4. The room said after "announce" / "broadcast" ───────────────

#: (said, the room, what that room hears).
ROOM_SHAPES = [
    (NICE, "office", "its working"),
    (IN_OFFICE, "office", "its working and online"),
    ("announce in the kitchen that dinner is ready", "kitchen", "dinner is ready"),
    ("broadcast in the office that its working", "office", "its working"),
    ("broadcast to the kitchen dinner is ready", "kitchen", "dinner is ready"),
    ("broadcast in kitchen dinner is ready", "kitchen", "dinner is ready"),
    ("can you announce in the office that it's working", "office", "it's working"),
    ("announce to the kitchen: dinner is ready", "kitchen", "dinner is ready"),
    ("announce in the office, its working", "office", "its working"),
    ("broadcast a message to the kitchen saying dinner is ready", "kitchen", "dinner is ready"),
    ("Great! announce in the Office: back in five", "office", "back in five"),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "room", "heard"), ROOM_SHAPES)
async def test_the_room_said_is_where_it_goes_by_voice(db_session, rooms, said, room, heard) -> None:
    response = await _say(said)
    assert response.matched_handler == "intercom", (said, response.text)
    assert response.text == f"Announcing in the {room}."
    assert response.announce_to_rooms == [room]
    assert response.announce_text == heard   # never "in office …"


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "room", "heard"), ROOM_SHAPES)
async def test_the_room_said_is_read_back_typed_then_announced_there(
    db_session, open_gate, rooms, said, room, heard,
) -> None:
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, said, fast_paths_only=True)
        await _fanned_out()
        assert first["matched_handler"] == "intercom", (said, first)
        assert first["reply"] == _read_back(heard, f"to the {room}"), first
        assert all(sat.said == [] for sat in rooms.values())
        yes = await _text(c, tid, "yes", fast_paths_only=True)
    await _fanned_out()
    assert yes["reply"] == f"Announcing in the {room}."
    other = "kitchen" if room == "office" else "office"
    assert rooms[room].said == [heard] and rooms[other].said == []


@requires_db
@pytest.mark.asyncio
async def test_a_room_named_the_office_answers_to_office(db_session, open_gate, monkeypatch, rooms) -> None:
    """The house's own name for a room: "office" is the room "The Office"
    (room_id the_office), by voice and typed."""
    from domovoi.clients import mpd as mpd_mod
    from domovoi.handlers.shared import house_names

    sats = {"kitchen": rooms["kitchen"], "the_office": rooms["office"]}
    monkeypatch.setattr(mpd_mod, "_room_ports", {"kitchen": (6651, 8051), "the_office": (6652, 8052)})
    monkeypatch.setattr(core_app.state, "active_sessions", dict(sats), raising=False)
    monkeypatch.setattr(house_names, "refresh", _no_refresh)
    monkeypatch.setattr(house_names, "_NAMES", dict(house_names._NAMES))   # restored after
    house_names.remember([("kitchen", "Kitchen"), ("the_office", "The Office")], [])
    response = await _say(IN_OFFICE)
    assert response.announce_to_rooms == ["the_office"]
    assert response.announce_text == "its working and online"
    assert response.text == "Announcing in the office."
    tid = await _thread()
    async with _client() as c:
        first = await _text(c, tid, NICE, fast_paths_only=True)
    assert first["reply"] == _read_back("its working", "to the office")


async def _no_refresh(_session) -> None:
    return None


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "reply"), [
    ("announce in the garage that dinner is ready", "I don't know a room called garage, so I didn't announce anything."),
    ("broadcast to the shed: dinner is ready", "I don't know a room called shed, so I didn't announce anything."),
    ("announce in garage dinner is ready", "I don't know a room called garage, so I didn't announce anything."),
    ("broadcast to the boathouse dinner is ready", "I don't know which room you mean, so I didn't announce anything."),
])
async def test_a_room_the_house_doesnt_have_is_said_never_every_room(
    db_session, open_gate, rooms, said, reply,
) -> None:
    by_voice = await _say(said)
    assert by_voice.text == reply and not by_voice.announce_to_rooms
    tid = await _thread()
    async with _client() as c:
        typed = await _text(c, tid, said, fast_paths_only=True)
    await _fanned_out()
    assert typed["reply"] == reply and typed["expect_followup"] is False
    assert all(sat.said == [] for sat in rooms.values())


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "announced"), [
    ("announce in five minutes we leave", "in five minutes we leave"),
    ("announce to everyone dinner is ready", "dinner is ready"),
    ("announce in the morning we leave early", "in the morning we leave early"),
])
async def test_words_after_announce_that_name_no_room_are_the_message(db_session, rooms, said, announced) -> None:
    response = await _say(said)
    assert (response.text, response.announce_text) == ("Broadcasting to the house.", announced)


@requires_db
@pytest.mark.asyncio
async def test_announce_to_a_person_is_tell_that_person(db_session, rooms, monkeypatch) -> None:
    """"announce to Wren that dinner's ready" is "tell Wren that …": a
    person of the household, never a room called Wren."""
    from domovoi.handlers.shared import house_names

    monkeypatch.setattr(house_names, "refresh", _no_refresh)
    monkeypatch.setattr(house_names, "_NAMES", dict(house_names._NAMES))   # restored after
    house_names.remember([("kitchen", "Kitchen"), ("office", "Office")], [(9001, "Wren")])
    response = await _say("announce to Wren that dinner's ready")
    assert response.matched_handler == "intercom"
    assert "room called" not in response.text
    assert "Wren" in response.text   # who it is for, never where they are


# ─── 2a. "Nice!" and other approval words are filler ──────────────────────


@pytest.mark.parametrize(("said", "words"), [
    ("Nice! can you broadcast in the office that its working", "broadcast in the office that its working"),
    ("Great, announce dinner is ready", "announce dinner is ready"),
    ("Perfect. set a timer for 5 minutes", "set a timer for 5 minutes"),
    ("cool, cool. play some jazz", "play some jazz"),
    # No punctuation: a word of the request.
    ("cool down the room", "cool down the room"),
    ("great british bake off", "great british bake off"),
    ("nice", "nice"),
])
def test_an_approval_word_with_its_punctuation_is_filler(said: str, words: str) -> None:
    from domovoi.router import normalize_transcript, strip_leading_filler

    assert strip_leading_filler(normalize_transcript(said)) == words


@pytest.mark.parametrize("said", [OMW, NICE, IN_OFFICE, "broadcast to the office that its working"])
def test_typed_chat_hands_the_owners_sentences_to_the_house(said: str) -> None:
    from domovoi.router import plan_route

    plan = plan_route(said)
    assert plan is not None and plan.handler.name == "intercom", said
    assert typed_chat.hands_to_router(plan, said)


# ─── 2b. The backstop: claims with no "I", and by intent ──────────────────

#: Model replies that claim a house action with no "I".
CLAIMS_WITHOUT_I = [
    "Office informed: the announcement system is online.",
    "Announcement sent.",
    "Timer set for 10 minutes.",
    "Everyone notified!",
    "The kitchen has been told.",
    "Your reminder was set for 6pm.",
    "Broadcasting to the house.",
    "Announcing in the office now.",
    "Done! Message sent to Bassett House.",
    "Lights turned off in the kitchen.",
    "\"Office informed: it's working.\"",
]
#: Replies that stay as written.
PLAIN = [
    "The office is a great place to work.",
    "Messages sent between houses are encrypted end to end.",
    "Music played in the sixties was very different.",
    "Once the timer has been set, it beeps at the end.",
    "Kitchen updated in 2010 with new cabinets.",
    "Everyone was told to evacuate in 1906.",
    "Sending a message to a friend house is easy.",
    "A timer is a great way to keep track of cooking.",
    "The announcement system in schools uses speakers.",
    "The lights turned off at midnight because of the schedule.",
    "The lights turned off in the kitchen because the sensor tripped.",
    "Office hours are nine to five.",
]


@pytest.mark.parametrize("reply", CLAIMS_WITHOUT_I)
def test_a_claim_with_no_i_is_caught(reply: str) -> None:
    assert typed_chat.claims_house_action(reply), reply


@pytest.mark.parametrize("reply", PLAIN)
def test_ordinary_replies_are_not_claims(reply: str) -> None:
    assert not typed_chat.claims_house_action(reply), reply


def test_a_house_name_heads_a_claim() -> None:
    assert typed_chat.claims_house_action("Bassett House notified.", ["bassett house"])
    assert not typed_chat.claims_house_action("Bassett House notified.")


#: Requests shaped as a house action.
ACTION_SHAPED = [
    OMW, NICE, IN_OFFICE,
    "make an announcement in the office that it's working",
    "tell everyone dinner is ready",
    "tell the office its working",
    "set a timer for 10 minutes",
    "remind me to call mom",
    "add milk to the shopping list",
    "play some music",
    "turn off the lights",
    "send a message to the lake house",
]
#: Not action requests: questions about them, and everything else.
NOT_ACTION_SHAPED = [
    "can you announce things?",
    "how do timers work?",
    "tell me a joke",
    "what is the weather",
    "announce dinner is ready?",
    "play devil's advocate with me",
    "can you set timers?",
    "I need to remember to buy milk",
    "what does broadcast mean",
    "the office is cold",
]


@pytest.mark.parametrize("said", ACTION_SHAPED)
def test_a_request_for_a_house_action_is_action_shaped(said: str) -> None:
    assert typed_chat.action_shaped(said), said


@pytest.mark.parametrize("said", NOT_ACTION_SHAPED)
def test_a_question_about_one_or_other_chat_is_not(said: str) -> None:
    assert not typed_chat.action_shaped(said), said


def test_the_backstop_reason() -> None:
    names = ["office", "kitchen"]
    assert typed_chat.backstop_reason("Office informed: online.", "hello", names) == "claim"
    assert typed_chat.backstop_reason("Voice announcement: 'Hello, everyone!'",
                                      "make an announcement in the office that hi", names) == "action_request"
    assert typed_chat.backstop_reason("Office is now active and online.",
                                      "make an announcement in the office that hi", names) == "action_request"
    assert typed_chat.backstop_reason("Announcements reach every room.", "can you announce things?", names) is None
    assert typed_chat.backstop_reason("Timers count down.", "how do timers work?", names) is None
    assert typed_chat.backstop_reason("", "announce hi", names) is None


@requires_db
@pytest.mark.asyncio
async def test_a_model_reply_to_an_action_request_is_replaced(db_session, web, monkeypatch) -> None:
    """No fast path took it ("make an announcement in the office that …"
    names a room the house's own words for one don't), so the chat model
    answered: whatever it wrote is replaced, its words kept in the stats. A
    question about announcing keeps the model's answer."""
    import web.backend.api.chat as chat_api
    from domovoi.router import plan_route

    asked = "make an announcement in the office that it's working"
    assert plan_route(asked) is None   # the case this pins: no fast path
    said = {"reply": 'Voice announcement: "Hello, everyone! It is working."'}

    async def _stream(messages, model, **kw):
        web.model_calls += 1
        for word in said["reply"].split(" "):
            yield word + " "

    monkeypatch.setattr(chat_api.ollama_client, "chat_stream", _stream)
    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: None)
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": asked})
        assert r.status_code == 200, r.text
        replaced = _done(r.text)
        said["reply"] = "It means to send something out widely, like a radio show."
        plain = await _send(c, tid, "what does broadcast mean?")
    assert replaced["content"] == typed_chat.NO_CLAIM_TEXT
    assert replaced["stats"]["claim_replaced"] is True
    assert replaced["stats"]["claim_reason"] == "action_request"
    assert replaced["stats"]["claimed_text"].strip() == 'Voice announcement: "Hello, everyone! It is working."'
    assert [d for e, d in _sse(r.text) if e == "replace"][-1]["text"] == typed_chat.NO_CLAIM_TEXT
    assert plain["content"].strip() == "It means to send something out widely, like a radio show."
    assert "claim_replaced" not in plain["stats"]


# ─── The dashboard and away: the owner's sentences ────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_the_owners_sentences_from_the_dashboard(db_session, web, rooms) -> None:
    tid = await _thread()
    async with _web() as c:
        omw = await _send(c, tid, OMW)
        no = await _send(c, tid, "no")
        nice = await _send(c, tid, NICE)
        yes = await _send(c, tid, "yes")
        office = await _send(c, tid, IN_OFFICE)
        yes2 = await _send(c, tid, "yes")
    await _fanned_out()
    assert omw["content"] == _read_back("im omw home")
    assert no["content"] == "Okay, I won't announce anything."
    assert nice["content"] == _read_back("its working", "to the office")
    assert yes["content"] == "Announcing in the office."
    assert office["content"] == _read_back("its working and online", "to the office")
    assert yes2["content"] == "Announcing in the office."
    assert web.model_calls == 0
    assert rooms["office"].said == ["its working", "its working and online"]
    assert rooms["kitchen"].said == []


@requires_db
@pytest.mark.asyncio
async def test_the_owners_sentences_from_away(away_db, monkeypatch, rooms, web) -> None:  # noqa: F811
    """Away chat's sends are the web's typed sends (trigger "typed"), never
    voice: each announcement is read back, and a yes announces it there."""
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
    replies: list[str] = []
    try:
        async with web_client() as c:
            base, _admin, _token = await claimed(c)
            p = await phone(c, base)
            await enroll(c, p)
            chat_id = None
            for said in (OMW, "yes", NICE, "yes", IN_OFFICE, "no"):
                body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(),
                        "request": {"op": "chat.send", "chat_id": chat_id, "client_id": str(uuid.uuid4()),
                                    "text": said},
                        "picture": ""}
                r = await c.post("/api/away/bridge", json=body, headers={**base, away_api.BRIDGE_HEADER: secret})
                assert r.status_code == 200, r.text
                out = lines(r.content)
                chat_id = out[0]["b"]["chat_id"]
                final = out[-1]["b"]
                assert final["type"] == "done", out
                replies.append(final["message"]["content"])
                await _fanned_out()
        assert replies == [
            _read_back("im omw home"), "Broadcasting to the house.",
            _read_back("its working", "to the office"), "Announcing in the office.",
            _read_back("its working and online", "to the office"), "Okay, I won't announce anything.",
        ]
        assert rooms["kitchen"].said == ["im omw home"]
        assert rooms["office"].said == ["im omw home", "its working"]
        assert web.model_calls == 0
        assert {call["headers"][chat_access.AWAY_DEVICE_HEADER] for call in web.calls} == {p["id"]}
    finally:
        away_keys.reset_bridge_secret()
