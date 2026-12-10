"""1.6.0 voice and chat items, each the same by voice and typed chat:

* "remember to call mom" (no time) saves the memory, then offers a
  reminder: "Should I remind you at a time?" (a voice turn adds "Say a
  time, or no."). A time sets it through the reminder handler's own fast
  paths; "no" ends politely; never the model (handlers/reminder.py
  ``offer_remind_at``);
* "is Sam home?" then "let them know …" / "tell them to …" goes to Sam
  (the room Sam was last heard in), not every room; with no recent person
  question, every room as before (handlers/shared/person_referent.py);
* "what time is it in the kitchen" is the house's time, never a place to
  look up online (handlers/clock.py).
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from domovoi import phone_voice
from domovoi.chat_access import Viewer
from domovoi.db.session import SessionLocal
from domovoi.handlers import reminder as reminder_mod
from domovoi.handlers.shared import house_names, person_referent
from domovoi.main import app as core_app
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_chat_actions import (  # noqa: F401 — fixtures
    WREN,
    _client,
    _device,
    _fanned_out,
    _read_back,
    _say,
    _text,
    _thread,
    open_gate,
    own_threads,
    rooms,
    tool_model,
    wren,
)

OFFER_VOICE = "Should I remind you at a time? Say a time, or no."
OFFER_TYPED = "Should I remind you at a time?"


async def _reminders() -> list[str]:
    async with SessionLocal() as s:
        return list((await s.execute(text(
            "SELECT message FROM timers WHERE message IS NOT NULL ORDER BY id"))).scalars().all())


async def _memories(pid: int) -> list[str]:
    async with SessionLocal() as s:
        return list((await s.execute(text(
            "SELECT body FROM memories WHERE person_id = :p ORDER BY id"), {"p": pid})).scalars().all())


async def _person(name: str) -> int:
    async with SessionLocal() as s:
        pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"), {"n": name})).scalar_one()
        await s.commit()
    return int(pid)


# ─── "Remember to …" offers a reminder ────────────────────────────────────


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["at 5", "5 pm", "in 20 minutes", "20 minutes", "tomorrow at 9",
                                  "um, at five please"])
async def test_remember_to_offers_a_reminder_and_a_time_sets_it_by_voice(
    db_session, tool_model, when,
) -> None:
    alex = await _person("Alex")
    offered = await _say("remember to call mom", person_id=alex)
    assert offered.matched_handler == "memory"
    assert offered.text == f"I'll remember: call mom. {OFFER_VOICE}"
    assert offered.expect_followup is True
    answered = await _say(when, session_id=offered.session_id)
    assert answered.matched_handler == "reminder", (when, answered.text)
    assert answered.text.startswith("I'll remind you") and "call mom" in answered.text
    assert await _reminders() == ["call mom"]
    assert await _memories(alex) == ["call mom"]     # still remembered
    assert tool_model.calls == []


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("no", ["no", "No thanks", "nope", "never mind", "not now"])
async def test_no_to_the_offer_keeps_only_the_memory(db_session, tool_model, no) -> None:
    alex = await _person("Alex")
    offered = await _say("remember to water the plants", person_id=alex)
    reply = await _say(no, session_id=offered.session_id)
    assert (reply.matched_handler, reply.text) == ("reminder", reminder_mod.REMIND_AT_NO_TEXT)
    assert not reply.expect_followup
    assert await _reminders() == []
    assert await _memories(alex) == ["water the plants"]
    assert tool_model.calls == []


@requires_db
@pytest.mark.asyncio
async def test_yes_to_the_offer_asks_when_then_sets_it(db_session, tool_model) -> None:
    alex = await _person("Alex")
    offered = await _say("remember to feed the cat", person_id=alex)
    yes = await _say("yes", session_id=offered.session_id)
    assert yes.text == "Sure. When should I remind you? Say a time, like seven thirty."
    assert yes.expect_followup is True
    done = await _say("in ten minutes", session_id=offered.session_id)
    assert done.matched_handler == "reminder" and "feed the cat" in done.text
    assert await _reminders() == ["feed the cat"]


@requires_db
@pytest.mark.asyncio
async def test_another_command_after_the_offer_is_just_that_command(db_session, tool_model) -> None:
    alex = await _person("Alex")
    offered = await _say("remember to call mom", person_id=alex)
    other = await _say("what time is it", session_id=offered.session_id)
    assert other.matched_handler == "clock"
    assert await _reminders() == []


@requires_db
@pytest.mark.asyncio
async def test_an_expired_offer_is_no_answer(db_session) -> None:
    handler = reminder_mod.ReminderHandler()
    data = {"prefixes": list(reminder_mod.remind_at_prefixes("call mom")), "expires_at": 0}
    from domovoi.models import Context

    assert await handler.handle_choice_reply(
        reminder_mod.REMIND_AT_KIND, data, "at 5", Context(room_id="kitchen"), db_session) is None


@requires_db
@pytest.mark.asyncio
async def test_with_a_time_already_there_is_no_offer(db_session, tool_model) -> None:
    alex = await _person("Alex")
    response = await _say("remember to call mom at 5", person_id=alex)
    assert response.matched_handler == "reminder" and "Should I remind you" not in response.text
    assert await _reminders() == ["call mom"]


@requires_db
@pytest.mark.asyncio
async def test_nobody_known_gets_no_offer(db_session, tool_model) -> None:
    response = await _say("remember to call mom")
    assert response.matched_handler == "memory" and "Should I remind you" not in response.text
    assert not response.expect_followup


@requires_db
@pytest.mark.asyncio
async def test_remember_to_offers_a_reminder_typed_too(db_session, open_gate, tool_model) -> None:
    owned = f"android-{uuid.uuid4().hex[:8]}"
    alex = await _device(owned, person="alex")
    tid = await _thread()

    async def typed(said: str) -> dict:
        return await phone_voice.run_phone_text_turn(
            core_app, phone_id=owned, thread_id=tid, text_=said, viewer=Viewer(device_id=owned))

    offered = await typed("Remember to call Mom.")
    # Typed: the question without the spoken cue (domovoi/asking.py).
    assert offered["reply"] == f"I'll remember: call Mom. {OFFER_TYPED}"
    assert offered["matched_handler"] == "memory" and offered["expect_followup"] is True
    done = await typed("at 5")
    assert done["matched_handler"] == "reminder" and "call Mom" in done["reply"], done
    again = await typed("remember to water the plants")
    no = await typed("no")
    assert no["reply"] == reminder_mod.REMIND_AT_NO_TEXT
    assert await _reminders() == ["call Mom"]
    assert await _memories(alex) == ["call Mom", "water the plants"]
    assert again["expect_followup"] is True
    assert tool_model.calls == []


# ─── "them": the person a question just asked about ───────────────────────


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["Is Wrenna home?", "where's Wrenna", "has Wrenna left yet",
                                      "do you know if Wrenna is up"])
async def test_let_them_know_after_a_question_about_someone_goes_to_them_by_voice(
    db_session, rooms, wren, question,
) -> None:
    house_names.remember([], [(wren.id, WREN)])
    await _say(question)
    told = await _say("let them know dinner's ready")
    assert told.matched_handler == "intercom"
    assert (told.text, told.announce_to_rooms, told.announce_text) == (
        "Announcing to Wrenna.", ["office"], "Wrenna, dinner's ready")
    come = await _say("tell them to come down for dinner")
    assert (come.text, come.announce_to_rooms, come.announce_text) == (
        "Announcing to Wrenna.", ["office"], "Wrenna, come down for dinner")


@requires_db
@pytest.mark.asyncio
async def test_without_a_recent_person_question_them_is_every_room(db_session, rooms, wren) -> None:
    house_names.remember([], [(wren.id, WREN)])
    # Another room's question isn't this room's "them".
    await _say("is Wrenna home", room="office")
    told = await _say("let them know dinner's ready")
    assert (told.text, told.announce_text) == ("Broadcasting to the house.", "dinner's ready")
    # A question about no person: nobody.
    await _say("is it raining")
    assert (await _say("let them know dinner's ready")).text == "Broadcasting to the house."
    # A question too long ago: nobody.
    await _say("is Wrenna home")
    async with SessionLocal() as s:
        await s.execute(text("UPDATE conversation_log SET at = now() - interval '10 minutes'"))
        await s.commit()
    assert (await _say("let them know dinner's ready")).text == "Broadcasting to the house."
    # A room named in the message wins over the referent.
    await _say("is Wrenna home")
    named = await _say("let them know in the kitchen dinner's ready")
    assert named.announce_to_rooms == ["kitchen"]


@requires_db
@pytest.mark.asyncio
async def test_let_them_know_after_a_question_about_someone_typed(db_session, open_gate, rooms, wren) -> None:
    house_names.remember([], [(wren.id, WREN)])
    tid = await _thread()
    async with SessionLocal() as s:
        # The question as the web's chat wrote it (its own model answered it).
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content) VALUES (:t, 'user', 'Is Wrenna home?'), "
            "(:t, 'assistant', 'I can''t tell who''s home.')"), {"t": tid})
        await s.commit()
    async with _client() as c:
        first = await _text(c, tid, "let them know dinner's ready")
        assert first["reply"] == _read_back("Wrenna, dinner's ready", "to Wrenna"), first
        yes = await _text(c, tid, "yes")
    await _fanned_out()
    assert yes["reply"] == "Announcing to Wrenna."
    assert rooms["office"].said == ["Wrenna, dinner's ready"] and rooms["kitchen"].said == []


def test_person_questions() -> None:
    house_names.remember([], [(7, "Sam Smith"), (8, "Alex")])
    for said in ("is sam home", "Where is Sam?", "has Alex eaten", "have you seen sam",
                 "did sam smith leave", "when's alex back"):
        assert person_referent.asks_about(said) is not None, said
    for said in ("is it raining", "what time is it", "where is the kitchen", "let sam know hi",
                 "is anyone home", "sam is home"):
        assert person_referent.asks_about(said) is None, said


# ─── "What time is it in the kitchen?" ───────────────────────────────────


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("said", ["what time is it in the kitchen", "What's the time in the living room?",
                                  "what time is it in here", "what time is it in Sam's room",
                                  "what time is it in the snug"])
async def test_a_room_in_a_time_question_is_the_houses_time(db_session, open_gate, said, monkeypatch) -> None:
    from datetime import datetime

    from domovoi.handlers import clock

    # One fixed time for both asks: the spoken and typed answers are compared
    # word for word, and a minute can turn over between them (CI saw 7:50 / 7:51).
    monkeypatch.setattr(clock, "_now", lambda: datetime(2026, 12, 10, 19, 50))
    house_names.remember([("snug", "The Snug")], [])
    voice = await _say(said)
    assert voice.matched_handler == "clock", (said, voice.text)
    assert "internet" not in voice.text
    tid = await _thread()
    async with _client() as c:
        typed = await _text(c, tid, said)
    assert typed["matched_handler"] == "clock" and typed["reply"] == voice.text == "It's 7:50 PM."


def test_a_city_in_a_time_question_is_still_a_question() -> None:
    from domovoi.router import first_fast_path, plan_route

    house_names.remember([("kitchen", "Kitchen")], [])
    for said in ("what time is it in tokyo", "what time is it in new york", "what's the time in london"):
        hit = first_fast_path(said)
        assert hit is None or hit[0].name != "clock", said
    # The web's typed-chat hop sees the room question as the house's.
    plan = plan_route("what time is it in the kitchen")
    assert plan is not None and plan.handler.name == "clock"
