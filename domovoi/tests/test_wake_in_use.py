"""Only the wake words a device listens for are left out of what is said
(``friend_houses.messages``)."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace

import pytest

from domovoi import phone_voice, router
from domovoi.config import settings
from domovoi.friend_houses import messages as fm
from domovoi.models import Response

_TRAINED = [("hey_biscuit", "hey biscuit", "Hey Biscuit"), ("alexa_house", "alexa", "Kitchen")]
_SAID = "Alexa and Jarvis, ask Biscuit and Domovoi."


def _db(rooms, words=_TRAINED):
    class _Session:
        async def execute(self, stmt):
            rows = rooms if "room_wake_words" in str(stmt) else words
            return SimpleNamespace(all=lambda: rows)

    @contextlib.asynccontextmanager
    async def session():
        yield _Session()

    return session


def _app(**state):
    return SimpleNamespace(state=SimpleNamespace(**state))


def _sess(device: str, word: str | None = None, words: list[str] | None = None):
    return SimpleNamespace(satellite_id=device, room_id=device, wake_word_reported=word,
                           wake_words_reported=words)


@pytest.fixture(autouse=True)
def _bot(monkeypatch):
    monkeypatch.setattr(settings, "bot_name", "Domovoi")


@pytest.mark.parametrize(("rooms", "state", "gone", "kept"), [
    # A room given Domovoi: the other words are names like any other.
    ([("den", "assigned", "domovoi_v1", None)], {},
     ["Domovoi"], ["Alexa", "Jarvis", "Biscuit"]),
    ([("den", "chosen", "hey_jarvis", ["hey_jarvis", "alexa_house"])], {},
     ["Jarvis", "Alexa"], ["Biscuit", "Domovoi"]),
    # A trained word takes only its whole phrase.
    ([("den", "chosen", "hey_biscuit", None)], {}, [], ["Alexa", "Jarvis", "Biscuit", "Domovoi"]),
    # What a device reports counts, the server's record or not.
    ([], {"active_satellites": {"k": _sess("k", "hey_jarvis_v0.1")}},
     ["Jarvis"], ["Alexa", "Domovoi"]),
    ([], {"satellite_wake_words": {"k": ["alexa"]}}, ["Alexa"], ["Jarvis", "Domovoi"]),
    # A word nothing here knows means every word.
    ([("den", "chosen", "alexa_gone", None)], {}, ["Alexa", "Jarvis", "Domovoi"], ["Biscuit"]),
    # A second device that says nothing, in a room with a given word.
    ([("den", "assigned", "domovoi_v1", None)],
     {"active_satellites": {"den": _sess("den", "domovoi_v1"), "k": _sess("k")}},
     ["Alexa", "Jarvis", "Domovoi"], ["Biscuit"]),
    # A waiting room also listens for its boot word.
    ([("den", "pending", "domovoi_v1", None)], {}, ["Jarvis", "Domovoi"], ["Alexa"]),
])
async def test_only_words_in_use_are_left_out(monkeypatch, rooms, state, gone, kept) -> None:
    monkeypatch.setattr(fm, "_db", _db(rooms))
    fm.attach(_app(**state))
    said = fm.unheard(_SAID, await fm.wake_phrases())
    assert all(w not in said for w in gone), said
    assert all(w in said for w in kept), said


@pytest.mark.parametrize("state", [
    {},                                                        # no word known at all
    {"active_satellites": {"k": _sess("k")}},                  # a device that says none
])
async def test_an_unknown_word_means_every_word(monkeypatch, state) -> None:
    rooms = [("den", "assigned", "domovoi_v1", None)] if state else []
    monkeypatch.setattr(fm, "_db", _db(rooms))
    fm.attach(_app(**state))
    said = fm.unheard(_SAID, await fm.wake_phrases())
    assert "Alexa" not in said and "Jarvis" not in said and "Domovoi" not in said


async def test_a_failed_read_keeps_the_last_answer(monkeypatch) -> None:
    fm._LAST_IN_USE.clear()
    def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(fm, "_db", broken)
    assert "alexa" in await fm.wake_phrases()                  # never read: every word
    monkeypatch.setattr(fm, "_db", _db([("den", "assigned", "domovoi_v1", None)]))
    assert await fm.wake_phrases() == ["domovoi"]
    monkeypatch.setattr(fm, "_db", broken)
    assert await fm.wake_phrases() == ["domovoi"] == fm.known_wake_phrases()


@pytest.mark.parametrize(("handler", "filtered"), [
    ("timer", True), ("spoken_audio", True), ("news", True), ("a_new_one", True), ("wifi", False),
])
async def test_replies_naming_outside_text_are_filtered(monkeypatch, handler, filtered) -> None:
    monkeypatch.setattr(fm, "_db", _db([("den", "chosen", "alexa_house", None)]))
    reply = Response(text="Timer set for 5 minutes, labeled alexa.", matched_handler=handler)
    router._unheard_reply(reply, await fm.wake_phrases())
    assert ("alexa" not in reply.text) is filtered


async def test_a_reply_whose_fixed_line_says_the_name_keeps_it(monkeypatch) -> None:
    monkeypatch.setattr(fm, "_db", _db([("den", "chosen", "domovoi_v1", ["domovoi_v1", "alexa_house"])]))
    reply = Response(text="I can't look up alexa while Domovoi is offline.", matched_handler="music")
    router._unheard_reply(reply, await fm.wake_phrases())
    assert "alexa" not in reply.text and "Domovoi" in reply.text


async def test_an_announcement_from_a_phone_is_filtered(monkeypatch) -> None:
    monkeypatch.setattr(fm, "_db", _db([("den", "chosen", "alexa_house", None)]))
    heard: list[str] = []

    class _Room:
        async def announce(self, text, **kwargs):
            heard.append(text)

    response = Response(text="ok", announce_to_rooms=["den"], announce_text="alexa says dinner")
    phone_voice._fan_out(_app(active_sessions={"den": _Room()}), response, "phone-1")
    await asyncio.gather(*list(phone_voice._BACKGROUND))
    assert heard == ["says dinner"]


async def test_an_announcement_is_filtered_unless_it_is_the_houses_own_line(monkeypatch) -> None:
    import inspect

    from domovoi.streaming import StreamSession

    signature = inspect.signature(StreamSession.announce)
    assert signature.parameters["own_words"].default is False


async def test_a_slow_database_is_not_waited_for(monkeypatch) -> None:
    async def stalled():
        await asyncio.sleep(30)
        return {"nothing"}

    monkeypatch.setattr(fm, "_words_in_use", stalled)
    monkeypatch.setattr(fm, "WAKE_READ_WAIT_SEC", 0.05)
    fm._LAST_IN_USE.clear()
    fm._LAST_IN_USE.add("alexa")
    loop = asyncio.get_running_loop()
    began = loop.time()
    reading = router._start_wake_read()
    assert await router._turn_wake_phrases(reading) == ["alexa"]     # a turn: no wait
    assert await fm.wake_phrases() == ["alexa"]                      # others: bounded
    assert loop.time() - began < 2
    for task in (reading, *fm._READING):
        task.cancel()


def test_a_reply_keeps_only_its_own_fixed_line() -> None:
    line = "Domovoi can't check the model server right now."
    said = router._unheard_around(f"Domovoi drop in. {line}", [line], ["domovoi"])
    assert said == f"drop in. {line}"


@pytest.mark.parametrize(("name", "phrase", "usual"), [
    ("Hey Colin", "hey ko lin", "hey colin"),
    ("Hey Siobhan (synthetic voices)", "hey shuh vawn", "hey siobhan"),
    ("Alexander", "alex sander", "alexander"),
    ("Hey Domovoi", "hey domovoi", None),           # the same: nothing to add
    ("Colin", "hey ko lin", None),                  # not how the phrase is written
    ("Kitchen", "hey ko lin", None),                # a label
    ("Ryan's word", "computer", None),
    ("Kitchen", "computer", None),
    ("Alex", "alexa", None),                        # a piece of the phrase
    ("Kitchen", "kitchen helper", None),
    ("Biscuit", "yo biscuit", None),
    ("House", "wake up house", None),
    ("Alexandra", "alex", None),
    ("Den", "garden", None),
    ("Ryan", "brian", None),
    ("Hey Mom", "hey ko lin", None),                # a label after a greeting
    ("Hey Dad", "hey ko lin", None),
    ("Hey, Colin!", "hey ko lin", "hey colin"),
    ("Hey Colin 2", "hey ko lin", "hey colin"),
    ("Hey Colin (synthet", "hey ko lin", "hey colin"),
    ("Okay Colin", "ok ko lin", "okay colin"),       # said as the name writes it
    ("Alexis", "alexa", None),
])
def test_the_usual_spelling_of_a_respelled_word(name, phrase, usual) -> None:
    assert fm._usual_spelling(name, phrase) == usual


@pytest.mark.parametrize(("rooms", "gone", "kept"), [
    ([("den", "chosen", "hey_colin", None)], ["Hey Colin", "hey ko lin"], ["Colin said"]),
    ([("den", "assigned", "domovoi_v1", None)], [], ["Hey Colin", "hey ko lin"]),   # not in use
])
async def test_both_spellings_of_a_word_in_use_are_left_out(monkeypatch, rooms, gone, kept) -> None:
    monkeypatch.setattr(fm, "_db", _db(rooms, [("hey_colin", "hey ko lin", "Hey Colin")]))
    fm.attach(_app())
    said = fm.unheard("Hey Colin and hey ko lin. Colin said hello.", await fm.wake_phrases())
    assert all(w not in said for w in gone), said
    assert all(w in said for w in kept), said
