"""Round 7: what a phone or typed chat turn writes about words from outside
the house (R7-FH-1), and the shared-screen mark on a phone turn
(R7-MEDIA-3). DB-free.

A reply that read out a friend house's message (or a friend's list items,
a friend app's text, news headlines) is written into the chat thread for
the person to see, and marked: ``stats.outside_text`` and the reply's
stand-in, ``stats.history_text``. The web's history builder gives the chat
model the stand-in, never the words (test_lookup_routes covers that end).
"""

from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

import pytest

from domovoi import phone_voice
from domovoi.handlers.friend_houses import FriendHousesHandler
from domovoi.handlers.lists import ListsHandler
from domovoi.handlers.media_search import people_allowed
from domovoi.models import Context, Response


def _ctx(**kw) -> Context:
    return Context(room_id="phone-x", session_id=uuid.uuid4(), **kw)


def test_a_reply_with_outside_words_is_marked_in_its_row() -> None:
    reply = Response(text="From the Smiths: hi", matched_handler="friend_houses",
                     history_text="I read 1 friend house message aloud.", outside_text=True)
    stats = phone_voice._turn_stats({}, time.perf_counter(), "action", reply, None)
    assert stats["outside_text"] is True
    assert stats["history_text"] == "I read 1 friend house message aloud."
    assert "From the Smiths" not in str(stats)


def test_an_ordinary_reply_carries_no_mark() -> None:
    stats = phone_voice._turn_stats({}, time.perf_counter(), "action",
                                    Response(text="Timer set.", matched_handler="timer"), None)
    assert "outside_text" not in stats and "history_text" not in stats


def test_friend_houses_replies_with_a_stand_in_are_outside_words() -> None:
    h = FriendHousesHandler()
    read = h._reply(_ctx(), "From the Smiths: hi", history_text="I read 1 friend house message aloud.")
    assert read.outside_text is True
    assert h._reply(_ctx(), "No new messages.").outside_text is False


def test_a_friend_s_list_items_are_outside_words() -> None:
    h = ListsHandler()
    assert h._reply(_ctx(), "Groceries has: milk.", history_text="Groceries has: an item.").outside_text
    assert not h._reply(_ctx(), "Groceries has: milk.").outside_text


async def test_a_friend_app_s_words_are_outside_words() -> None:
    from domovoi.sdk import friend_houses as sdk_fh

    reply = Response(text="Sam played a card.", matched_handler="cards")
    await sdk_fh.guard_response(reply)
    assert reply.outside_text is True and reply.history_text == sdk_fh.STAND_IN


# ─── R7-MEDIA-3: a shared screen's phone turn ────────────────────────────


def test_a_shared_screen_never_searches_by_a_person() -> None:
    assert people_allowed(_ctx(device_kind="phone")) is True
    assert people_allowed(_ctx(person_id=3)) is True
    assert people_allowed(_ctx(device_kind="phone", shared_screen=True)) is False
    assert people_allowed(_ctx(person_id=3, device_kind="phone", shared_screen=True)) is False


@pytest.mark.parametrize("shared", [True, False])
async def test_a_phone_turn_carries_the_shared_screen_mark(monkeypatch, shared) -> None:
    seen: list[Context] = []

    async def route(intent, ctx, s):
        seen.append(ctx)
        return Response(text="ok", session_id=ctx.session_id, matched_handler="clock")

    @asynccontextmanager
    async def scope():
        yield object()

    import domovoi.router as router

    monkeypatch.setattr(router, "route", route)
    monkeypatch.setattr(phone_voice, "session_scope", scope)
    await phone_voice._route_phone_turn(
        None, room="phone-x", thread_id=1, request="what time is it", player={},
        person_id=None, trigger="typed", stages={}, shared_screen=shared)
    assert seen and seen[0].shared_screen is shared


async def test_the_media_handler_searches_without_places_on_a_shared_screen(monkeypatch) -> None:
    from domovoi.handlers import media_search as handler_mod
    from domovoi.media_understanding import ask

    asked: list[dict] = []

    async def find(s, q, *, people, cards_max=ask.CARDS_MAX, places=True):
        asked.append({"people": people, "places": places})
        return ask.Answer("none", ask.search.parse_query(q))

    monkeypatch.setattr(handler_mod.ask, "find", find)
    h = handler_mod.MediaSearchHandler()
    await h._answer(ask.Request(q="photos of portland"), _ctx(device_kind="phone", shared_screen=True), None)
    await h._answer(ask.Request(q="photos of portland"), _ctx(device_kind="phone"), None)
    assert asked == [{"people": False, "places": False}, {"people": True, "places": True}]
