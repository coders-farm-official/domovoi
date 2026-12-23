"""A play request the house half heard (handlers/music_misheard.py): a
misheard "play", a tool call with nothing to play, a title nobody said.
None of them ever plays or shuffles without a yes.

The router runs for real on the lane's database; the tool model, the library
resolver and the play itself are fakes (music_choice_testkit). Every name is
made up except "Through Heaven's Eyes", the request that was misheard."""

from __future__ import annotations

import pytest

from domovoi import router as router_mod
from domovoi.handlers.music import MusicHandler
from domovoi.handlers.music_misheard import (
    asked_for_anything,
    grounded,
    misheard_play_rest,
)
from domovoi.handlers.shared import house_names
from domovoi.models import Context, Intent, Response
from domovoi.router import first_fast_path, route
from domovoi.tests.conftest import requires_db
from domovoi.tests.music_choice_testkit import KITES, cand, clear_choice_parked, install

SONG = "through heaven's eyes"


# ─── Which turns read as a misheard "play" (pure) ─────────────────────────


@pytest.mark.parametrize("said, rest", [
    (f"clay {SONG}", SONG),
    (f"stay {SONG}", SONG),
    (f"stay, {SONG}", SONG),
    (f"clay {SONG} please", SONG),
    (f"slay {SONG}", SONG),
    ("plays velvet kites", "velvet kites"),
    ("plate glass harbor", "glass harbor"),
    ("pay paper lantern parade", "paper lantern parade"),
    ("lay glass harbor in the kitchen", "glass harbor in the kitchen"),
])
def test_a_misheard_play_is_recognised(said, rest) -> None:
    assert misheard_play_rest(said) == (said.split()[0].strip(","), rest)


@pytest.mark.parametrize("said", [
    "stay quiet", "stay with me tonight", "stay here", "stay up late with us",
    "pay the bill", "pay attention to me", "pay my rent", "lay down", "lay off the salt",
    "slay the dragon", "clay pots are heavy", "clay is wet", "clay, turn off the lights",
    "clay what time is it", "stay, can you hear me", "played that already",
    f"play {SONG}", "playback the recording", "claymation is fun", "stay",
    "clay. through heaven's eyes",
    "clay " + "very " * 20 + "long",
])
def test_ordinary_speech_is_left_alone(said) -> None:
    assert misheard_play_rest(said) is None, said


def test_no_fast_path_owns_the_owners_mishears() -> None:
    assert first_fast_path(f"clay {SONG}") is None
    assert first_fast_path(f"stay {SONG}") is None


@pytest.mark.parametrize("said", [
    "surprise me", "play some music", "play anything", "put on some music",
    "can you put on something relaxing", "i want to hear some songs", "shuffle my music",
    "throw on some tunes in the dining room", "domovoi, play us a song please",
])
def test_a_request_for_anything(said) -> None:
    assert asked_for_anything(said, ["Dining Room"]), said


@pytest.mark.parametrize("said", [f"clay {SONG}", "put on that lantern one", "play velvet kites"])
def test_a_request_that_named_something(said) -> None:
    assert not asked_for_anything(said, ["Dining Room"]), said


@pytest.mark.parametrize("name, said", [
    ("Through Heaven's Eyes", f"clay {SONG}"),
    ("T.I.", "play the new ti song"),
    ("Eminem", "put on some ominem"),
    ("$uicideboy$", "play suicide boys"),
    ("Bohemian Rhapsody", "that queen rhapsody one"),
    ("Sum 41", "put on sum forty one"),
    ("東京", "play the tokyo one"),
])
def test_a_name_that_was_said(name, said) -> None:
    assert grounded(name, said), (name, said)


@pytest.mark.parametrize("name, said", [
    ("Mariah Carey", f"clay {SONG}"),
    ("All I Want for Christmas", "stay through heaven's eyes"),
])
def test_a_name_nobody_said(name, said) -> None:
    assert not grounded(name, said), (name, said)


# ─── Through the router ───────────────────────────────────────────────────


class _Model:
    """A tool model that answers ``call``; a Q&A model with one line."""

    def __init__(self) -> None:
        self.call = None
        self.routed: list[str] = []

    async def route(self, transcript, tool_schemas):
        self.routed.append(transcript)
        return self.call

    async def qa_with_uncertainty(self, transcript, history=None, profile_prefix=None):
        from domovoi.clients.ollama import QAWithUncertainty

        return QAWithUncertainty(answer="From the model.", needs_verification=False, candidate_claim="")


class House:
    def __init__(self, session, fake, model, plays, shuffles) -> None:
        self.session, self.fake, self.model = session, fake, model
        self.plays, self.shuffles = plays, shuffles
        self.session_id = None

    async def say(self, said: str, trigger: str = "wake_word", **ctx_kw) -> Response:
        ctx = Context(room_id="kitchen", session_id=self.session_id, trigger=trigger, **ctx_kw)
        out = await route(Intent(transcript=said, room_id="kitchen"), ctx, self.session)
        self.session_id = out.session_id
        return out


@pytest.fixture
async def house(monkeypatch, db_session):
    clear_choice_parked()
    fake = install(monkeypatch)
    model = _Model()
    plays: list[dict] = []
    shuffles: list[bool] = []
    real_play = MusicHandler._play

    async def _play(self, query, ctx, session, **kw):
        res = await fake.resolve_request(session, query)
        if res.decision != "none":
            return await real_play(self, query, ctx, session, **kw)
        plays.append(dict(query))
        return Response(text="Searched.", session_id=ctx.session_id, matched_handler="music")

    async def _shuffle(self, ctx, session):
        shuffles.append(True)
        return Response(text="Shuffling.", session_id=ctx.session_id, matched_handler="music")

    monkeypatch.setattr(MusicHandler, "_play", _play)
    monkeypatch.setattr(MusicHandler, "_play_random", _shuffle)
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: model)
    yield House(db_session, fake, model, plays, shuffles)
    clear_choice_parked()


def nothing_played(h: House) -> bool:
    return not h.plays and not h.shuffles and not h.fake.played


@requires_db
@pytest.mark.parametrize("word", ["clay", "stay"])
async def test_the_owners_mishear_asks_then_plays_on_yes(house, word) -> None:
    out = await house.say(f"{word.title()} through Heaven's eyes.")
    assert out.text == f"Did you mean play {SONG}? Say yes or no."
    assert out.expect_followup and out.matched_handler == "music"
    assert nothing_played(house) and house.model.routed == []
    out = await house.say("Yes.", trigger="followup")
    assert house.plays == [{"any": SONG}]


@requires_db
async def test_no_to_the_question_plays_nothing(house) -> None:
    await house.say(f"Clay {SONG}")
    out = await house.say("No.", trigger="followup")
    assert out.text == "OK." and nothing_played(house)


@requires_db
async def test_a_library_match_is_asked_about_never_played_silently(house) -> None:
    house.fake.plays["paperlanternparade"] = KITES     # a sure match
    out = await house.say("Pay paper lantern parade.")
    assert out.text.startswith("Did you mean ") and out.text.endswith("Say yes or no.")
    assert nothing_played(house)
    await house.say("yes", trigger="followup")
    assert house.fake.played_labels == [KITES.label]


@requires_db
@pytest.mark.parametrize("said", [
    "stay with me tonight", "stay quiet", "pay the bill", "pay paper lantern parade",
    "lay paper lantern parade",
])
async def test_chat_without_a_library_match_is_unchanged(house, said) -> None:
    out = await house.say(said)
    assert "Did you mean" not in out.text and nothing_played(house)


@requires_db
async def test_a_whole_turn_that_is_a_song_title_is_not_a_mishear(house) -> None:
    house.fake.plays["staylantern"] = KITES        # the whole turn is a name
    house.fake.plays["lantern"] = KITES
    out = await house.say("stay lantern")
    assert "Did you mean" not in out.text and nothing_played(house)


@requires_db
async def test_a_person_called_clay_is_not_a_misheard_play(house) -> None:
    house_names.remember([], [(1, "Clay")])
    out = await house.say(f"Clay {SONG}")
    assert "Did you mean" not in out.text


@requires_db
@pytest.mark.parametrize("trigger, extra", [
    ("typed", {}), ("wake_word", {"answerable": False}), ("wake_word", {"long_capture": True}),
])
async def test_nobody_is_asked_who_cannot_answer(house, trigger, extra) -> None:
    out = await house.say(f"clay {SONG}", trigger=trigger, **extra)
    assert "Did you mean" not in (out.text or "")


@requires_db
async def test_a_tool_play_with_nothing_asks_what_to_play(house) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play"}}
    out = await house.say("Put on that lantern one.")
    assert out.text == "What should I play?" and out.expect_followup
    assert nothing_played(house)
    out = await house.say("Paper lantern parade.", trigger="followup")
    assert house.plays == [{"any": "paper lantern parade"}]


@requires_db
@pytest.mark.parametrize("reply, plays, shuffles", [
    ("surprise me", [], 1),
    ("some music", [], 1),
    ("never mind", [], 0),
    ("no", [], 0),
    ("forget it", [], 0),
    ("thank you", [], 0),
    ("no, play velvet glass", [{"any": "velvet glass"}], 0),
    ("no, velvet glass", [{"any": "velvet glass"}], 0),
    ("no scrubs", [{"any": "no scrubs"}], 0),
    ("play velvet glass", [{"any": "velvet glass"}], 0),
])
async def test_what_the_reply_to_what_should_i_play_does(house, reply, plays, shuffles) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play"}}
    await house.say("put on that lantern one")
    house.model.call = None
    await house.say(reply, trigger="followup")
    assert house.plays == plays and len(house.shuffles) == shuffles


@requires_db
async def test_a_new_turn_after_the_question_is_not_taken_as_a_song(house) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play"}}
    await house.say("put on that lantern one")
    house.model.call = None
    await house.say("glass lighthouse")     # a wake word: a turn of its own
    assert nothing_played(house)


@requires_db
@pytest.mark.parametrize("said, args", [
    ("surprise me please", {"action": "play"}),
    ("put on some music", {"action": "play"}),
    ("could you throw on some tunes", {"action": "play", "title": "some music"}),
])
async def test_asking_for_anything_still_shuffles(house, said, args) -> None:
    house.model.call = {"handler": "music", "args": args}
    await house.say(said)
    assert len(house.shuffles) == 1


@requires_db
async def test_a_tool_play_with_a_likely_song_offers_it(house) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play"}}
    out = await house.say("throw on glass harber")
    assert out.text.startswith("Did you mean Glass Harbor") and nothing_played(house)


@requires_db
async def test_an_artist_nobody_said_is_asked_about_not_played(house) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play", "artist": "Mariah Carey"}}
    # "waiter" is no misheard word: this turn reaches the tool model.
    out = await house.say("Waiter through heaven's eyes.")
    assert out.text == "Did you mean Mariah Carey? Say yes or no."
    assert nothing_played(house)
    await house.say("yes", trigger="followup")
    assert house.plays == [{"artist": "Mariah Carey"}]


@requires_db
async def test_saying_no_to_an_unheard_title(house) -> None:
    house.model.call = {"handler": "music",
                        "args": {"action": "play", "title": "Obsessed", "artist": "Mariah Carey"}}
    out = await house.say("waiter through heaven's eyes")
    assert out.text == "Did you mean Obsessed by Mariah Carey? Say yes or no."
    out = await house.say("no", trigger="followup")
    assert out.text == "OK." and nothing_played(house)


@requires_db
async def test_nobody_to_ask_is_told_not_shuffled(house) -> None:
    house.model.call = {"handler": "music", "args": {"action": "play"}}
    out = await house.say("put on that lantern one", answerable=False)
    assert out.text == "Tell me the song or the artist to play."
    assert not out.expect_followup and nothing_played(house)


def test_the_new_questions_are_declared() -> None:
    from domovoi.handlers.music_misheard import MISHEARD_KIND, UNHEARD_KIND, WHAT_TO_PLAY_KIND

    assert {MISHEARD_KIND, UNHEARD_KIND, WHAT_TO_PLAY_KIND} <= set(MusicHandler.confirmation_kinds)
    assert WHAT_TO_PLAY_KIND in MusicHandler.choice_kinds

