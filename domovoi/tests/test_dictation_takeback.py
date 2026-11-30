"""Dictated words for someone else (owner, 2026-11-29, from his house's logs).

Bug A: "Send a message to Bassett House. Update your stuff. No. Never mind.
Never mind." was read back as a message to send ("says: . update your
stuff. no. … never mind."): lowercased, a stray ". " in front, and the
"never mind" ignored. A cancel inside a dictated body now takes the whole
thing back (messages, announcements, list items, notes, reminders), the
words keep their casing, and the name's full stop is no part of them.

Bug B: "Send a message to Bassett House asking them if they've updated yet."
was read back as "asking them if they've updated yet": reported speech is
now the message it reports ("Have you updated yet?").

domovoi/handlers/shared/dictation.py has the rules. DB-free: the friend
list, the wake phrases and the parked question are stand-ins.
"""

from __future__ import annotations

import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from domovoi.handlers import friend_houses as fhv
from domovoi.handlers.shared import dictation
from domovoi.models import Context
from domovoi.tests.conftest import fast_path_winner

OWNER_A = "Send a message to Bassett House. Update your stuff. No. Darn it. Never mind. Never mind."
OWNER_B = "Send a message to Bassett House asking them if they've updated yet."

BASSETT = SimpleNamespace(local_name="Bassett House", id="fb")
LAKE = SimpleNamespace(local_name="The Lake House", id="fl")


# ─── the cancel rule ──────────────────────────────────────────────────────


@pytest.mark.parametrize("body", [
    "update your stuff. no. darn it. never mind. never mind",
    "Update your stuff. No. Darn it. Never mind. Never mind.",
    "update your stuff never mind",          # typed, or unpunctuated speech
    "update your stuff nevermind",
    "dinner's ready, cancel that",
    "dinner's ready. Cancel.",
    "no, never mind then",
    "Never mind.",
    "cancel",
    "forget it, I'll call them",
    "see you at six, scratch that",
    "we're late. Actually, forget about it.",
    "running late - never mind",
])
def test_a_cancel_takes_the_words_back(body: str) -> None:
    assert dictation.cancels(body)


@pytest.mark.parametrize("body", [
    "We have to cancel.",
    "cancel the party",
    "the meeting is cancelled",
    "Never mind the mess, come on in.",
    "don't forget it's Sunday",
    "dinner's at six",
    "",
])
def test_a_message_that_only_mentions_cancelling_is_kept(body: str) -> None:
    assert not dictation.cancels(body)


# ─── reported speech ──────────────────────────────────────────────────────


@pytest.mark.parametrize("body,message", [
    ("asking them if they've updated yet.", "Have you updated yet?"),
    ("asking them whether they've updated yet", "Have you updated yet?"),
    ("asking them if they have eaten", "Have you eaten?"),
    ("asking them if they like pizza", "Do you like pizza?"),
    ("asking if they want to come over", "Do you want to come over?"),
    ("asking them if they finished their homework", "Have you finished your homework?"),
    ("asking them if they got the package", "Did you get the package?"),
    ("asking if they're coming on Sunday", "Are you coming on Sunday?"),
    ("asking if theyre coming", "Are you coming?"),
    ("asking if they’ll be home", "Will you be home?"),
    ("asking whether they can make it", "Can you make it?"),
    ("asking them to bring their chairs", "Can you bring your chairs?"),
    ("asking to call us back", "Can you call us back?"),
    ("telling them that dinner's at six", "Dinner's at six"),
    ("telling them dinner's at six", "Dinner's at six"),
    ("telling them they left their keys here", "You left your keys here"),
    ("to say that we're running late", "we're running late"),
    ("saying see you soon", "see you soon"),
    ("they should come down", "You should come down"),
    ("their ride is here", "Your ride is here"),
    # Left as said: the subject isn't the listeners, or it isn't reported.
    ("asking if the party is still on", "asking if the party is still on"),
    ("the kids said they're tired", "the kids said they're tired"),
    ("tell me when you're home", "tell me when you're home"),
])
def test_reported_speech_is_the_message_it_reports(body: str, message: str) -> None:
    assert dictation.reported_speech(body, addressed=True) == message


def test_an_announcement_about_someone_keeps_its_they() -> None:
    # "announce that they're here": about someone else, not for the listeners.
    assert dictation.reported_speech("they're here", addressed=False) == "they're here"
    assert dictation.reported_speech("they're here", addressed=True) == "You're here"


def test_the_words_keep_the_casing_and_closing_mark_they_were_said_with() -> None:
    said = "Send a message to the Lake House. Dinner's at Six."
    assert dictation.as_said("dinner's at six", said) == "Dinner's at Six."
    assert dictation.as_said("are you coming", "Message the Smiths, Are you coming?") == "Are you coming?"
    assert dictation.as_said("hello", None) == "hello"
    assert dictation.as_said("not there", "something else") == "not there"


# ─── Friend Houses: the name, its full stop, and the body ─────────────────


def test_the_full_stop_after_the_name_is_no_part_of_the_message() -> None:
    assert fhv.split_friend("the lake house. dinner's at six", [LAKE]) == (LAKE, "dinner's at six")
    assert fhv.split_friend("bassett house. update your stuff", [BASSETT]) == (BASSETT, "update your stuff")
    # After a full stop the words are a sentence of their own: its "that" stays.
    assert fhv.split_friend("bassett house. that was fun", [BASSETT]) == (BASSETT, "that was fun")
    # Before, a comma or colon and "saying"/"that" are still taken off.
    assert fhv.split_friend("bassett house, saying hi", [BASSETT]) == (BASSETT, "hi")


def test_a_name_said_with_an_apostrophe_is_cut_where_it_ends() -> None:
    smiths = SimpleNamespace(local_name="The Smiths", id="fs")
    assert fhv.split_friend("the smiths' house hello there", [smiths]) == (smiths, "hello there")


@pytest.fixture
def friends(monkeypatch):
    """Friend Houses on, with the Lake House and Bassett House as friends;
    the parked questions kept in a list."""
    from domovoi.config import settings
    from domovoi.friend_houses import messages as fm

    monkeypatch.setattr(settings, "friend_houses_enabled", True, raising=False)
    monkeypatch.setattr(fhv, "_NAMES", {"forms": frozenset(), "at": float("-inf"), "task": None})
    forms = frozenset(f.replace("'", "") for x in (LAKE, BASSETT) for f in fhv.spoken_forms(x.local_name))
    monkeypatch.setitem(fhv._NAMES, "forms", forms)
    monkeypatch.setitem(fhv._NAMES, "at", time.monotonic() + 1e9)

    async def _friends(session):
        return [LAKE, BASSETT]

    async def phrases():
        return ["hey jarvis", "domovoi"]

    parked: list[dict] = []

    async def request_confirmation(session, session_id, *, kind, handler, data=None, prompt=None):
        parked.append({"kind": kind, **(data or {})})

    monkeypatch.setattr(fhv, "_friends", _friends)
    monkeypatch.setattr(fm, "wake_phrases", phrases)
    monkeypatch.setattr(fhv, "request_confirmation", request_confirmation)
    return parked


async def _turn(said: str, trigger: str, session=None):
    """``said`` routed to its first fast path, as the router hands it over
    (normalized, filler off; ``ctx.said`` the words as said)."""
    from domovoi.router import first_fast_path, normalize_transcript, strip_leading_filler

    hit = first_fast_path(strip_leading_filler(normalize_transcript(said)))
    assert hit is not None, said
    handler, fp, m = hit
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True, said=said, trigger=trigger)
    return handler.name, await fp.method(handler, m, ctx, session)


@pytest.fixture
def rooms(monkeypatch):
    from domovoi.clients import mpd as mpd_module

    monkeypatch.setattr(mpd_module, "_room_ports", {"kitchen": (6600, 8001), "office": (6601, 8002)})


VOICE, TYPED = "wake_word", "typed"
CUE = " Say yes or no."


def test_the_owners_sentences_route_to_friend_houses(friends) -> None:
    assert fast_path_winner(OWNER_A) == "friend_houses"
    assert fast_path_winner(OWNER_B) == "friend_houses"


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", [VOICE, TYPED])
async def test_bug_a_the_owners_sentence_sends_nothing(friends, trigger) -> None:
    name, r = await _turn(OWNER_A, trigger)
    assert name == "friend_houses"
    assert r.text == "Okay, I won't send it." and not r.expect_followup
    assert friends == []


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [
    "Send a message to Bassett House. Never mind.",
    "message the lake house dinner's at six, never mind",
    "Text Bassett House running late. Cancel that.",
    "Let the Lake House know that we're coming. Scratch that.",
    "send Bassett House a message saying hi, forget it",
])
async def test_every_way_to_send_takes_a_cancel(friends, said) -> None:
    name, r = await _turn(said, VOICE)
    assert (name, r.text) == ("friend_houses", "Okay, I won't send it."), said
    assert friends == []


@pytest.mark.asyncio
@pytest.mark.parametrize("said,message", [
    ("Send a message to the Lake House. We have to cancel.", "We have to cancel."),
    ("message the Lake House never mind the mess, come on in", "never mind the mess, come on in"),
])
async def test_a_message_about_cancelling_is_still_sent(friends, said, message) -> None:
    name, r = await _turn(said, VOICE)
    assert name == "friend_houses" and friends[-1]["text"] == message, said


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", [VOICE, TYPED])
async def test_a_message_for_someone_taken_back_is_not_sent(rooms, trigger) -> None:
    name, r = await _turn("let Sam know dinner's ready, never mind", trigger)
    assert (name, r.text) == ("intercom", "Okay, I won't send it.")
    assert not r.announce_to_rooms


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger,cue", [(VOICE, CUE), (TYPED, "")])
async def test_the_message_keeps_its_casing_and_no_leading_dot(friends, trigger, cue) -> None:
    name, r = await _turn("Send a message to the Lake House. Dinner's at Six.", trigger)
    assert name == "friend_houses"
    assert r.text == f"Your message to The Lake House says: Dinner's at Six. Should I send it?{cue}"
    assert friends[0]["text"] == "Dinner's at Six."


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger,cue", [(VOICE, CUE), (TYPED, "")])
async def test_bug_b_reported_speech_is_read_back_as_the_message(friends, trigger, cue) -> None:
    name, r = await _turn(OWNER_B, trigger)
    assert name == "friend_houses"
    assert r.text == f"Your message to Bassett House says: Have you updated yet? Should I send it?{cue}"
    assert friends[0]["text"] == "Have you updated yet?"


@pytest.mark.asyncio
@pytest.mark.parametrize("said,message", [
    ("Send a message to Bassett House asking them if they like pizza.", "Do you like pizza?"),
    ("Send a message to Bassett House asking if they're coming on Sunday.", "Are you coming on Sunday?"),
    ("Send a message to Bassett House asking them to bring their chairs.", "Can you bring your chairs?"),
    ("Send a message to Bassett House telling them that dinner's at six.", "Dinner's at six."),
    ("Send a message to Bassett House to say that we're running late.", "we're running late."),
    ("Send a message to Bassett House saying see you soon.", "see you soon."),
    ("Ask Bassett House if they're coming on Sunday.", "Are you coming on Sunday?"),
    ("Ask the Lake House to call us back.", "Can you call us back?"),
    ("Message the Lake House they left their jacket here.", "You left your jacket here."),
])
async def test_every_reported_speech_form_by_voice(friends, said, message) -> None:
    name, r = await _turn(said, VOICE)
    assert name == "friend_houses", said
    assert friends and friends[-1]["text"] == message, said
    assert f"says: {message} Should I send it? Say yes or no." in r.text


# ─── announcements ────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", [VOICE, TYPED])
@pytest.mark.parametrize("said", [
    "announce that dinner is ready, never mind",
    "Announce dinner is ready. Never mind.",
    "tell everyone dinner's ready, cancel that",
    "let everyone know the pizza's here. Scratch that.",
    "tell them to come down, never mind",
])
async def test_an_announcement_taken_back_announces_nothing(rooms, said, trigger) -> None:
    name, r = await _turn(said, trigger)
    assert name == "intercom", said
    assert r.text == "Okay, I won't announce anything." and not r.announce_to_rooms, said
    assert not r.expect_followup


@pytest.mark.asyncio
async def test_tell_everyone_that_they_is_said_to_them(rooms) -> None:
    name, r = await _turn("tell everyone that they should come down", VOICE)
    assert name == "intercom"
    assert r.announce_text == "You should come down"
    name, r = await _turn("Tell everyone their rides are here.", VOICE)
    assert r.announce_text == "Your rides are here"


@pytest.mark.asyncio
async def test_announce_that_they_is_about_someone_else(rooms) -> None:
    # "announce that they're here": the guests, not the listeners.
    name, r = await _turn("announce that they're here", VOICE)
    assert name == "intercom" and r.announce_text == "they're here"


@pytest.mark.asyncio
async def test_announce_asking_everyone_is_a_question(rooms) -> None:
    name, r = await _turn("announce asking everyone if they've seen my keys", VOICE)
    assert name == "intercom" and r.announce_text == "Have you seen my keys?"


@pytest.mark.asyncio
async def test_typed_tell_everyone_reads_back_the_rewritten_words(rooms, monkeypatch) -> None:
    import domovoi.confirmations as confirmations

    async def request_confirmation(*a, **k):
        return None

    monkeypatch.setattr(confirmations, "request_confirmation", request_confirmation)
    # A session stand-in: typed chat reads back only with one to park in.
    name, r = await _turn("tell everyone that they should come down", TYPED, session=object())
    assert name == "intercom"
    assert r.text == "Here's the announcement: You should come down. Should I send it to every room?"


# ─── lists, notes, reminders ──────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("said,reply", [
    ("add to my shopping list milk, never mind", "Okay, I won't add it."),
    ("add milk and eggs. Never mind.", "Okay, I won't add it."),
    ("jot down call the plumber. Never mind.", "Okay, I won't save it."),
    ("remind me in ten minutes to call Sam, never mind", "Okay, I won't set it."),
])
async def test_free_text_taken_back_keeps_nothing(said, reply) -> None:
    # No database: anything kept would have needed one.
    name, r = await _turn(said, VOICE)
    assert r.text == reply, (name, said)
