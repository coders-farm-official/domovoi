"""One name, one person — on every enrolment and identification path.

2026-10-15 (wf/voice-id-dupes). The phone's chat mic had the rule first
(test_phone_voice_profile.py): "my name is X" for an X who exists asks to
add the voice to X, and two people called X are never guessed between. A
satellite still enrolled a second X. Now:

* a satellite's "my name is X", for an X who exists and isn't who the
  voice was matched as, asks "I already know someone called X. Is that
  you?"; a yes on the very next turn adds the clip to X's SATELLITE
  samples, tagged with the room; a no enrols a new X from the same clip
  at once (owner decision 2026-10-15), and the two are then namesakes;
* the yes to "Did I get that right?" / "was that X?" re-checks the name,
  under a lock (two enrolments of one new name at once make one person);
* two people called X: nobody is guessed, and the answer says what to do
  (an admin renames or removes one in Settings, under People);
* "who am I" says when someone else has your name, and when your voice
  matches two people (with or without the same name); "forget me" never
  guesses whose profile to delete;
* the People page: the roster says who shares a name (``namesakes``), and
  its rename refuses a name someone else has (409), admin tier.

The satellite turns run through a real StreamSession (the
test_music_under_capture harness), the real router, handler and
identifier, on the lane's database; Whisper says what each test scripts,
and the voice is the stub embedder's (same PCM, same vector; another PCM,
an unrelated one). The phone turns use the chat-mic harness.
"""

from __future__ import annotations

import asyncio
from uuid import UUID

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from domovoi import streaming, voice_identifier
from domovoi.clients.voice_embedder import StubVoiceEmbedder
from domovoi.config import settings
from domovoi.db.repositories import (
    PeopleRepository,
    SessionRepository,
    VoiceDenylistRepository,
    VoiceProfilesRepository,
)
from domovoi.db.session import SessionLocal, session_scope
from domovoi.handlers.voice_profile import VoiceProfileHandler, _b64_embedding
from domovoi.models import Context
from domovoi.tests.conftest import requires_db
from domovoi.tests.music_choice_testkit import clear_choice_parked
from domovoi.tests.test_music_under_capture import ROOM, Room, _wav
from domovoi.tests.test_phone_voice import _client, _thread
from domovoi.tests.test_phone_voice_profile import (  # noqa: F401 — fixtures
    _say,
    open_gate,
    whisper,
)
from domovoi.voice_identifier import identify as real_identify

pytestmark = requires_db

# One PCM per voice-and-mic (the stub embedder: same bytes, same vector).
PRIYA_OFFICE = np.full(16_000, 1111, dtype=np.int16).tobytes()
PRIYA_HERE = np.full(16_000, 2222, dtype=np.int16).tobytes()
STRANGER = np.full(16_000, 3333, dtype=np.int16).tobytes()
JORDAN = np.full(16_000, 4444, dtype=np.int16).tobytes()

ROOM_QUESTION = "I already know someone called Priya. Is that you? Say yes or no."
#: What a satellite's introduction asks once the voice is saved, while it
#: has heard less than eight seconds of it (2026-11-16).
COUNT_TEXT = "Last bit: count from one to ten for me, at your normal voice."
SORT_IT_OUT = "An admin can rename or remove one of them in Settings, under People."


def _more_than_one(name: str) -> str:
    return (
        f"There's more than one {name}, so I won't guess which one is you. "
        f"{SORT_IT_OUT} Then tell me your name again."
    )


async def _vec(pcm: bytes) -> bytes:
    return (await StubVoiceEmbedder().embed(pcm)).astype(np.float32).tobytes()


async def _person(name: str, *samples: tuple[bytes, str]) -> int:
    """A person with a satellite sample per ``(pcm, room)``, each a good
    one (5 s of speech): a room with only short samples of a recognized
    voice goes on to learn it there (test_voice_intro_longer.py)."""
    async with SessionLocal() as s:
        pid = int((await s.execute(
            text("INSERT INTO people (name) VALUES (:n) RETURNING id"), {"n": name},
        )).scalar_one())
        repo = VoiceProfilesRepository(s)
        for pcm, room in samples:
            await repo.add(
                person_id=pid, embedding=await _vec(pcm),
                model=repo.EMBEDDING_MODEL_TAG, room_id=room, sample_seconds=5.0,
            )
        await s.commit()
    return pid


async def _samples(pid: int) -> list[tuple[str, str | None]]:
    async with SessionLocal() as s:
        rows = (await s.execute(
            text("SELECT source, room_id FROM voice_profiles WHERE person_id = :p ORDER BY id"),
            {"p": pid},
        )).all()
    return [(r[0], r[1]) for r in rows]


async def _people() -> list[tuple[int, str]]:
    async with SessionLocal() as s:
        rows = (await s.execute(text("SELECT id, name FROM people ORDER BY id"))).all()
    return [(int(r[0]), r[1]) for r in rows]


class SatelliteRoom(Room):
    """A satellite whose turns are heard as ``said`` in ``voice``, then
    identified and routed for real."""

    def __init__(self) -> None:
        super().__init__()
        self.said = ""
        self.voice = STRANGER
        self.utt = 0

    async def say(self, said: str, voice: bytes | None = None, *, trigger: str = "wake_word") -> dict:
        """One whole capture; returns its response_end frame, with the
        reply's text and handler (its response_start frame) added."""
        self.said = said
        if voice is not None:
            self.voice = voice
        self.utt += 1
        before = len(self.texts())
        await self.turn(trigger=trigger, utt=self.utt)
        sent = self.texts()[before:]
        ends = [f for f in sent if f["type"] == "response_end"]
        assert len(ends) == 1, sent
        starts = [f for f in sent if f["type"] == "response_start"]
        return {
            **ends[0],
            "text": starts[-1]["text"] if starts else None,
            "matched_handler": starts[-1].get("matched_handler") if starts else None,
            "frames": sent,
        }

    async def pending(self):
        async with session_scope() as s:
            ctx = await SessionRepository(s).get_context(self.sess.session_id) or {}
        return ctx.get("pending_confirmation")


@pytest.fixture
async def room(monkeypatch, db_session):
    """db_session only for its TRUNCATE; each turn opens its own session
    (streaming.session_scope), as on a satellite."""
    clear_choice_parked()
    voice_identifier._CONFIDENT_HITS.clear()
    r = SatelliteRoom()

    class _Whisper:
        async def transcribe(self, pcm):
            return r.said

        async def transcribe_wav_bytes(self, wav):
            return r.said

    class _TTS:
        async def synthesize(self, text, engine=None, voice=None):
            return _wav(0.05)

    async def _identify(pcm, embedding=None, **kw):
        # The capture's frames are silence; the voice is the scripted one.
        return await real_identify(r.voice, room_id=kw.get("room_id"))

    async def _any_voice(name):
        return (None, None)

    async def _hooks(self, s, *, response, **kw):
        return None

    monkeypatch.setattr(streaming, "get_whisper_client", lambda: _Whisper())
    monkeypatch.setattr(streaming, "get_tts_client", lambda: _TTS())
    monkeypatch.setattr(streaming, "resolve_voice", _any_voice)
    monkeypatch.setattr(streaming.StreamSession, "_voice_profile_hooks", _hooks)
    monkeypatch.setattr("domovoi.voice_identifier.identify", _identify)
    yield r
    for entry in r.app.state.pending_music_start.values():
        entry["task"].cancel()
    clear_choice_parked()
    voice_identifier._CONFIDENT_HITS.clear()


def _reply(frame: dict) -> str:
    assert frame["text"] is not None, frame["frames"]
    return frame["text"]


# ─── The harness reads what it should ─────────────────────────────────────


async def test_the_harness_hears_the_scripted_voice(room) -> None:
    priya = await _person("Priya", (PRIYA_HERE, ROOM))
    end = await room.say("Who am I?", PRIYA_HERE)
    assert _reply(end) == "You're Priya."
    end = await room.say("Who am I?", STRANGER)
    assert _reply(end) == "I don't recognize your voice yet."
    assert await _samples(priya) == [("satellite", ROOM)]


# ─── "my name is X" at a satellite, for an X who exists ───────────────────


async def test_my_name_at_a_satellite_for_someone_known_asks_then_adds_a_room_sample(
    room, monkeypatch,
) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    asked = await room.say("My name is Priya.", PRIYA_HERE)
    # This room's mic doesn't know him: the office sample is too far.
    assert _reply(asked) == ROOM_QUESTION
    assert asked["expect_followup"] is True
    pending = await room.pending()
    assert pending["kind"] == "core.room_voice_add" and pending["person_id"] == priya
    assert await _samples(priya) == [("satellite", "office")]

    # The answer comes in the follow-up; the QUESTION's clip is the one
    # saved, whoever says the yes.
    done = await room.say("Yes.", STRANGER, trigger="followup")
    # Saved at once; then the introduction asks for more of the voice
    # (2026-11-16), and a command instead of counting ends it.
    assert _reply(done) == COUNT_TEXT
    assert await _people() == [(priya, "Priya")]
    assert await _samples(priya) == [("satellite", "office"), ("satellite", ROOM)]
    assert (await room.pending())["stage"] == "count"

    # The stub's two clips of one person are unrelated vectors (a real
    # voice's are not), so his centroid scores ~0.71 against either: take
    # the threshold below that to see the room now name him.
    monkeypatch.setattr(settings, "voice_profile_match_threshold", 0.65)
    later = await room.say("Who am I?", PRIYA_HERE)
    assert _reply(later) == "You're Priya."
    # A phone sample was never written.
    async with SessionLocal() as s:
        assert (await s.execute(
            text("SELECT count(*) FROM voice_profiles WHERE source = 'phone'"),
        )).scalar_one() == 0


NEW_NAMESAKE = (
    "Okay, I've added you as a new Priya. An admin can give one of you a "
    "different name in Settings, under People."
)


async def test_no_enrols_a_new_namesake_from_the_same_clip(room) -> None:
    """Owner decision 2026-10-15: "no" to "Is that you?" is a different
    Priya, added at once (no "tell me your full name" first). From then
    on "my name is Priya" from a voice neither of them is matched as meets
    the two-namesakes refusal; the one the voice names is told so."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    asked = await room.say("My name is Priya.", STRANGER)
    assert _reply(asked) == ROOM_QUESTION
    # The QUESTION's clip is the new person's, whoever says the no — and a
    # no in a voice unlike it isn't mixed in (2026-11-16: an answer that
    # sounds like the introduction is more of the voice).
    no = await room.say("No.", PRIYA_HERE, trigger="followup")
    assert _reply(no) == f"{NEW_NAMESAKE} {COUNT_TEXT}"
    people = await _people()
    assert [n for _, n in people] == ["Priya", "Priya"]
    newcomer = people[1][0]
    assert await _samples(priya) == [("satellite", "office")]
    assert await _samples(newcomer) == [("satellite", ROOM)]
    async with SessionLocal() as s:
        blob = (await s.execute(
            text("SELECT embedding FROM voice_profiles WHERE person_id = :p"), {"p": newcomer},
        )).scalar_one()
    np.testing.assert_allclose(
        np.frombuffer(bytes(blob), dtype=np.float32),
        np.frombuffer(await _vec(STRANGER), dtype=np.float32), atol=1e-6,
    )
    assert (await room.pending())["stage"] == "count"

    # The first Priya, unknown to this room's mic: never guessed.
    again = await room.say("My name is Priya.", PRIYA_HERE)
    assert _reply(again) == _more_than_one("Priya")
    assert again["expect_followup"] is False
    # The newcomer from a mic that doesn't know their voice either.
    other_mic = np.full(16_000, 4444, dtype=np.int16).tobytes()
    assert _reply(await room.say("My name is Priya.", other_mic)) == _more_than_one("Priya")
    # The newcomer as this room hears them: named by voice, not a guess.
    # (Its one sample is the one-second introduction's, so the room goes on
    # to learn it better: still no third Priya.)
    assert _reply(await room.say("My name is Priya.", STRANGER)) == (
        "I already know you, Priya. Let me learn your voice better here: count "
        "from one to ten for me, at your normal voice."
    )
    assert len(await _people()) == 2
    assert await _samples(priya) == [("satellite", "office")]
    assert await _samples(newcomer) == [("satellite", ROOM)]


async def test_a_no_after_the_other_was_forgotten_just_enrols(room) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", STRANGER)
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": priya})
        await s.commit()
    no = await room.say("No.", STRANGER, trigger="followup")
    assert _reply(no) == f"Got it, Priya. {COUNT_TEXT}"
    people = await _people()
    assert [n for _, n in people] == ["Priya"]
    assert await _samples(people[0][0]) == [("satellite", ROOM)]


async def test_an_opted_out_voice_is_not_enrolled_by_the_rooms_no(room) -> None:
    await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    async with SessionLocal() as s:
        await VoiceDenylistRepository(s).add(
            embedding=await _vec(PRIYA_HERE), model=VoiceDenylistRepository.EMBEDDING_MODEL_TAG,
        )
        await s.commit()
    no = await room.say("No.", STRANGER, trigger="followup")
    assert _reply(no) == "I wasn't able to save that voice profile."
    assert [n for _, n in await _people()] == ["Priya"]


async def test_a_late_no_enrols_nobody(room, monkeypatch) -> None:
    from domovoi.handlers import voice_profile

    monkeypatch.setattr(voice_profile, "VOICE_ADD_TTL_SEC", -1.0)
    await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    late = await room.say("No.", PRIYA_HERE, trigger="followup")
    assert _reply(late) == (
        "That was a while ago, so I didn't add it. Say your name again if you'd like me to."
    )
    assert [n for _, n in await _people()] == ["Priya"]


async def test_two_people_with_the_name_at_a_satellite_are_never_guessed_between(room) -> None:
    dad = await _person("Alex", (PRIYA_OFFICE, "office"))
    son = await _person("alex", (STRANGER, "office"))
    asked = await room.say("My name is Alex.", PRIYA_HERE)
    assert _reply(asked) == _more_than_one("Alex")
    assert asked["expect_followup"] is False
    assert await room.pending() is None
    yes = await room.say("Yes.", PRIYA_HERE)
    assert yes["matched_handler"] != "voice_profile"
    assert await _samples(dad) == [("satellite", "office")]
    assert await _samples(son) == [("satellite", "office")]
    assert len(await _people()) == 2


async def test_someone_the_voice_already_names_is_told_so(room) -> None:
    """The voice named this Priya (not a guess), so there is nothing to
    ask, even with a second Priya in the house."""
    priya = await _person("Priya", (PRIYA_HERE, ROOM))
    await _person("Priya", (PRIYA_OFFICE, "office"))
    end = await room.say("My name is Priya.", PRIYA_HERE)
    assert _reply(end) == "I already know you, Priya."
    assert await _samples(priya) == [("satellite", ROOM)]


async def test_the_room_question_is_answered_by_the_next_turn_or_not_at_all(room) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    other = await room.say("What time is it?", PRIYA_HERE, trigger="followup")
    assert other["matched_handler"] == "clock"
    assert await room.pending() is None
    late = await room.say("Yes.", PRIYA_HERE)
    assert late["matched_handler"] != "voice_profile"
    assert await _samples(priya) == [("satellite", "office")]


async def test_the_room_question_runs_out(room, monkeypatch) -> None:
    from domovoi.handlers import voice_profile

    monkeypatch.setattr(voice_profile, "VOICE_ADD_TTL_SEC", -1.0)
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    late = await room.say("Yes.", PRIYA_HERE, trigger="followup")
    assert _reply(late) == (
        "That was a while ago, so I didn't add it. Say your name again if you'd like me to."
    )
    assert await _samples(priya) == [("satellite", "office")]


async def test_an_opted_out_voice_is_not_added_by_the_rooms_yes(room) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    # Opted out between the question and the yes (the identifier would
    # have hidden an opted-out voice from the question itself).
    async with SessionLocal() as s:
        await VoiceDenylistRepository(s).add(
            embedding=await _vec(PRIYA_HERE), model=VoiceDenylistRepository.EMBEDDING_MODEL_TAG,
        )
        await s.commit()
    no = await room.say("Yes.", STRANGER, trigger="followup")
    assert _reply(no) == "I wasn't able to save that voice profile."
    assert await _samples(priya) == [("satellite", "office")]


async def test_a_person_forgotten_before_the_rooms_yes_is_not_brought_back(room) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    await room.say("My name is Priya.", PRIYA_HERE)
    async with SessionLocal() as s:
        await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": priya})
        await s.commit()
    done = await room.say("Yes.", PRIYA_HERE, trigger="followup")
    assert _reply(done) == "I can't find Priya any more, so I didn't save that."
    assert await _people() == []
    async with SessionLocal() as s:
        assert (await s.execute(text("SELECT count(*) FROM voice_profiles"))).scalar_one() == 0


@pytest.mark.asyncio
async def test_the_room_question_takes_no_answer_from_a_chat_mic(db_session) -> None:
    """A satellite's question is answered by a satellite: the same yes
    from a phone's chat mic writes nothing (and a phone-asked one is never
    a room's)."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    handler = VoiceProfileHandler()
    vec = np.frombuffer(await _vec(PRIYA_HERE), dtype=np.float32)
    asked_here = {
        "name": "Priya", "person_id": priya, "embedding_b64": _b64_embedding(vec),
        "origin": "satellite", "origin_room": ROOM,
    }
    chat_mic = Context(room_id="phone-android-1", device_kind="phone", trigger="push_to_talk")
    satellite = Context(room_id=ROOM, trigger="followup")
    elsewhere = "I asked that somewhere else, so I won't take the answer here."
    async with SessionLocal() as s:
        r1 = await handler._handle_room_voice_add(asked_here, True, chat_mic, s)
        r2 = await handler._handle_room_voice_add(
            {**asked_here, "origin": "phone", "origin_room": "phone-android-1"}, True, chat_mic, s,
        )
        r3 = await handler._handle_room_voice_add(
            {**asked_here, "origin": "phone", "origin_room": "phone-android-1"}, True, satellite, s,
        )
        r4 = await handler._handle_room_voice_add(asked_here, False, chat_mic, s)
        await s.commit()
    assert r1.text == r2.text == r3.text == r4.text == elsewhere
    assert await _samples(priya) == [("satellite", "office")]
    assert len(await _people()) == 1


# ─── Enrolment proper: the yes re-checks the name ────────────────────────


async def test_a_name_taken_between_the_question_and_the_yes_gets_the_sample_not_a_twin(room) -> None:
    asked = await room.say("My name is Ana.", PRIYA_HERE)
    assert _reply(asked) == "Nice to meet you! How do you spell that? Say the letters one at a time."
    ana = await _person("Ana", (PRIYA_OFFICE, "office"))   # enrolled elsewhere meanwhile
    done = await room.say("Yes.", PRIYA_HERE, trigger="followup")
    assert _reply(done) == COUNT_TEXT
    assert await _people() == [(ana, "Ana")]
    assert await _samples(ana) == [("satellite", "office"), ("satellite", ROOM)]


@pytest.mark.asyncio
async def test_two_enrolments_of_one_new_name_at_once_make_one_person(db_session) -> None:
    """The name lock: without it both see "nobody called Ana" and both
    create one (the second holds its transaction open past the first's
    check)."""
    handler = VoiceProfileHandler()

    async def enrol(pcm: bytes, room_id: str) -> str:
        vec = np.frombuffer(await _vec(pcm), dtype=np.float32)
        async with SessionLocal() as s:
            r = await handler._enroll("Ana", vec, Context(room_id=room_id), s)
            await asyncio.sleep(0.3)   # the transaction stays open a while
            await s.commit()
        return r.text

    replies = await asyncio.gather(enrol(PRIYA_HERE, "kitchen"), enrol(STRANGER, "office"))
    people = await _people()
    assert [n for _, n in people] == ["Ana"]
    assert sorted(replies) == sorted([
        "Got it, Ana.", "Done — I'll know your voice in this room now, Ana.",
    ])
    assert sorted(r for _, r in await _samples(people[0][0])) == ["kitchen", "office"]


async def _park_was_that(
    sid: UUID, name: str, voice: bytes, introducer: int, *, expires_in: float = 60.0,
) -> None:
    """A satellite's "By the way, was that <name>?" (third-party intro), as
    maybe_inject_third_party_ask parks it: only ``introducer`` may answer
    it, for ``expires_in`` seconds."""
    import time

    from domovoi.confirmations import request_confirmation

    vec = np.frombuffer(await _vec(voice), dtype=np.float32)
    async with SessionLocal() as s:
        await request_confirmation(
            s, sid, kind="core.third_party_intro_confirm", handler="voice_profile",
            data={
                "name": name, "cluster_centroid_b64": _b64_embedding(vec), "cluster_idx": 0,
                "origin": "satellite", "origin_room": ROOM,
                "introducer_person_id": introducer, "expires_at": time.time() + expires_in,
            },
        )
        await s.commit()


async def test_was_that_x_at_a_satellite_adds_to_the_existing_x(room) -> None:
    alex = await _person("Alex", (PRIYA_OFFICE, "office"))
    jordan = await _person("Jordan", (JORDAN, ROOM))
    await room.say("What time is it?", JORDAN)
    await _park_was_that(room.sess.session_id, "Alex", PRIYA_HERE, jordan)
    yes = await room.say("Yes.", JORDAN, trigger="followup")
    assert _reply(yes) == "Done — I'll know your voice in this room now, Alex."
    assert await _people() == [(alex, "Alex"), (jordan, "Jordan")]
    assert await _samples(alex) == [("satellite", "office"), ("satellite", ROOM)]


async def _claim_marks(pid: int) -> list[tuple[bool, int | None]]:
    """(claimed, claimed_by_person_id) of each of ``pid``'s samples."""
    async with SessionLocal() as s:
        rows = (await s.execute(
            text(
                "SELECT claimed_at IS NOT NULL, claimed_by_person_id FROM voice_profiles"
                " WHERE person_id = :p ORDER BY id"
            ),
            {"p": pid},
        )).all()
    return [(bool(r[0]), r[1]) for r in rows]


async def test_was_that_x_answered_by_x_is_never_xs_own_voice(room) -> None:
    """Round 7 final R7F-VOICECHAT-1: Alex introduces "Alex" and answers
    yes in his own recognised voice. The buffered stranger's voice is saved
    as a claim with no claimant: never claimed by Alex, which would count
    as Alex's own voice (and so pass "forget me" as Alex)."""
    alex = await _person("Alex", (PRIYA_OFFICE, ROOM))
    await room.say("What time is it?", PRIYA_OFFICE)
    await _park_was_that(room.sess.session_id, "Alex", STRANGER, alex)
    yes = await room.say("Yes.", PRIYA_OFFICE, trigger="followup")
    assert _reply(yes) == "Done — I'll know your voice in this room now, Alex."
    assert await _claim_marks(alex) == [(False, None), (True, None)]
    async with SessionLocal() as s:
        samples = await VoiceProfilesRepository(s).person_samples(
            alex, VoiceProfilesRepository.EMBEDDING_MODEL_TAG,
        )
    assert [x.own for x in samples] == [True, False]


async def test_was_that_x_takes_only_the_introducers_yes(room) -> None:
    """R7-VOICE-5: Alex answering a question Jordan's introduction raised
    saves nothing, even about Alex."""
    from domovoi.handlers.voice_profile import _NOT_INTRODUCER_TEXT

    alex = await _person("Alex", (PRIYA_OFFICE, ROOM))
    jordan = await _person("Jordan", (JORDAN, ROOM))
    await room.say("What time is it?", JORDAN)
    await _park_was_that(room.sess.session_id, "Alex", STRANGER, jordan)
    yes = await room.say("Yes.", PRIYA_OFFICE, trigger="followup")
    assert _reply(yes) == _NOT_INTRODUCER_TEXT
    assert await _samples(alex) == [("satellite", ROOM)]


async def test_was_that_x_expires(room) -> None:
    """R7-VOICE-5: the introducer's yes after the question's time saves
    nothing."""
    from domovoi.handlers.voice_profile import _INTRO_EXPIRED_TEXT

    alex = await _person("Alex", (PRIYA_OFFICE, "office"))
    jordan = await _person("Jordan", (JORDAN, ROOM))
    await room.say("What time is it?", JORDAN)
    await _park_was_that(room.sess.session_id, "Alex", PRIYA_HERE, jordan, expires_in=-1)
    yes = await room.say("Yes.", JORDAN, trigger="followup")
    assert _reply(yes) == _INTRO_EXPIRED_TEXT
    assert await _samples(alex) == [("satellite", "office")]


async def test_was_that_x_at_a_satellite_never_guesses_between_two(room) -> None:
    await _person("Alex", (PRIYA_OFFICE, "office"))
    await _person("Alex", (STRANGER, "office"))
    jordan = await _person("Jordan", (JORDAN, ROOM))
    await room.say("What time is it?", JORDAN)
    await _park_was_that(room.sess.session_id, "Alex", PRIYA_HERE, jordan)
    yes = await room.say("Yes.", JORDAN, trigger="followup")
    assert _reply(yes) == _more_than_one("Alex")
    assert len(await _people()) == 3
    async with SessionLocal() as s:
        assert (await s.execute(
            text("SELECT count(*) FROM voice_profiles WHERE room_id = :r AND person_id <> :j"),
            {"r": ROOM, "j": jordan},
        )).scalar_one() == 0


# ─── "who am I" / "forget me" ────────────────────────────────────────────


async def test_who_am_i_says_when_someone_else_has_your_name(room) -> None:
    await _person("Priya", (PRIYA_HERE, ROOM))
    await _person("Priya", (PRIYA_OFFICE, "office"))
    end = await room.say("Who am I?", PRIYA_HERE)
    assert _reply(end) == f"You're Priya. I know more than one Priya, though. {SORT_IT_OUT}"


async def test_who_am_i_with_a_voice_that_matches_two_priyas(room) -> None:
    """The duplicate the old satellite path made: two Priyas with
    Priya's voice, so the identifier can name neither."""
    first = await _person("Priya", (PRIYA_HERE, "office"))
    second = await _person("Priya", (PRIYA_HERE, ROOM))
    heard = await real_identify(PRIYA_HERE, room_id=ROOM)
    assert heard.person_id is None and heard.ambiguous
    assert sorted(heard.candidates) == sorted([first, second])
    end = await room.say("Who am I?", PRIYA_HERE)
    assert _reply(end) == (
        f"Your voice matches more than one Priya, so I can't tell which one you are. {SORT_IT_OUT}"
    )
    # And "my name is Priya" won't pick either.
    asked = await room.say("My name is Priya.", PRIYA_HERE)
    assert _reply(asked) == _more_than_one("Priya")


async def test_who_am_i_with_a_voice_close_to_two_different_people(room) -> None:
    await _person("Priya", (PRIYA_HERE, "office"))
    await _person("Chevy", (PRIYA_HERE, "office"))
    end = await room.say("Who am I?", PRIYA_HERE)
    assert _reply(end) == (
        "Your voice is close to two people I know, so I won't guess which one you are. "
        "Tell me your name, and I'll learn your voice better."
    )


async def test_forget_me_never_guesses_whose_profile_to_delete(room) -> None:
    await _person("Priya", (PRIYA_HERE, "office"))
    await _person("Priya", (PRIYA_HERE, ROOM))
    end = await room.say("Forget me.", PRIYA_HERE)
    assert _reply(end) == (
        "Your voice is close to two people I know, so I won't guess whose voice to "
        "forget. An admin can remove a person in Settings, under People."
    )
    assert len(await _people()) == 2
    plain = await room.say("Forget me.", STRANGER)
    assert _reply(plain) == "I don't have a voice profile for you to forget."


async def test_who_am_i_from_the_phone_with_a_voice_that_matches_two_priyas(
    db_session, open_gate, whisper,
) -> None:
    """The chat mic's turn carries the identifier's candidates too
    (domovoi/phone_voice.py): with no phone samples, a phone turn is
    matched on the satellite ones, here both Priyas'."""
    await _person("Priya", (PRIYA_HERE, "office"))
    await _person("Priya", (PRIYA_HERE, "kitchen"))
    tid = await _thread()
    async with _client() as c:
        said = await _say(c, tid, whisper, "Who am I?", PRIYA_HERE)
    assert said["speaker"] is None
    assert said["reply"] == (
        f"Your voice matches more than one Priya, so I can't tell which one you are. {SORT_IT_OUT}"
    )


@pytest.mark.asyncio
async def test_the_identifier_names_its_candidates_only_when_it_cannot_choose(db_session) -> None:
    priya = await _person("Priya", (PRIYA_HERE, "office"))
    chevy = await _person("Chevy", (PRIYA_HERE, "office"))
    sam = await _person("Sam", (STRANGER, "kitchen"))
    tied = await real_identify(PRIYA_HERE, room_id="office")
    assert tied.ambiguous and tied.person_id is None
    assert sorted(tied.candidates) == sorted([priya, chevy])
    clear = await real_identify(STRANGER, room_id="kitchen")
    assert clear.person_id == sam and not clear.ambiguous and clear.candidates == ()
    nobody = await real_identify(PRIYA_OFFICE, room_id="office")
    assert nobody.person_id is None and nobody.candidates == ()


# ─── The People page ─────────────────────────────────────────────────────


def _web_people(*names: str) -> list[int]:
    from domovoi.db.session import engine

    async def _seed() -> list[int]:
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE people RESTART IDENTITY CASCADE"))
            ids = []
            for n in names:
                ids.append(int((await conn.execute(
                    text("INSERT INTO people (name) VALUES (:n) RETURNING id"), {"n": n},
                )).scalar_one()))
            return ids

    return asyncio.run(_seed())


def _web():
    from web.backend.main import app as web_app

    return TestClient(web_app, headers={"X-Requested-With": "test"})


def test_the_roster_says_who_shares_a_name() -> None:
    alex, alex2, sam = _web_people("Alex", " alex ", "Sam")
    with _web() as c:
        listed = {p["id"]: p["namesakes"] for p in c.get("/api/people").json()}
        assert listed == {alex: 1, alex2: 1, sam: 0}
        assert c.get(f"/api/people/{alex2}").json()["namesakes"] == 1
        assert c.get(f"/api/people/{sam}").json()["namesakes"] == 0


def test_rename_refuses_a_name_someone_else_has_and_sorts_out_a_pair() -> None:
    alex, alex2, sam = _web_people("Alex", "Alex", "Sam")
    with _web() as c:
        taken = c.patch(f"/api/people/{sam}", json={"name": "  ALEX "})
        assert taken.status_code == 409, taken.text
        assert taken.json()["detail"].startswith("Someone else is already called ALEX.")
        assert c.get(f"/api/people/{sam}").json()["name"] == "Sam"

        # Two Alexes: renaming one tells them apart, for the roster and voice.
        done = c.patch(f"/api/people/{alex2}", json={"name": " Alex   Junior "})
        assert done.status_code == 200, done.text
        assert done.json()["name"] == "Alex Junior" and done.json()["namesakes"] == 0
        assert {p["id"]: p["namesakes"] for p in c.get("/api/people").json()} == {
            alex: 0, alex2: 0, sam: 0,
        }
        # A person's own name in another case is not "someone else's".
        own = c.patch(f"/api/people/{alex}", json={"name": "ALEX"})
        assert own.status_code == 200 and own.json()["name"] == "ALEX"

        assert c.patch("/api/people/999999", json={"name": "Zed"}).status_code == 404
        assert c.patch(f"/api/people/{sam}", json={"name": "   "}).status_code == 422
        assert c.patch(f"/api/people/{sam}", json={"name": "x" * 61}).status_code == 422
        assert c.patch(f"/api/people/{sam}", json={"name": "Sam\x1bSmith"}).status_code == 422
        # Whitespace of any kind is a single space.
        assert c.patch(f"/api/people/{sam}", json={"name": "Sam\n\tSmith"}).json()["name"] == "Sam Smith"


@pytest.mark.asyncio
async def test_after_the_rename_my_name_finds_the_one_person(db_session) -> None:
    """What the spoken refusal tells the household to do works: once an
    admin renames one Alex, "my name is Alex" asks about the other."""
    dad = await _person("Alex", (PRIYA_OFFICE, "office"))
    son = await _person("Alex", (STRANGER, "office"))
    async with SessionLocal() as s:
        assert await PeopleRepository(s).rename(son, "Alex Junior") == "renamed"
        assert await PeopleRepository(s).rename(dad, "alex junior") == "taken"
        sid = await SessionRepository(s).get_or_create(None, ROOM)
        await s.commit()
        ctx = Context(
            room_id=ROOM, session_id=sid, trigger="wake_word",
            embedding_bytes=await _vec(PRIYA_HERE),
        )
        r = await VoiceProfileHandler()._start_self_intro("Alex", ctx, s)
        await s.commit()
    assert r.text == "I already know someone called Alex. Is that you? Say yes or no."


# ─── Round 7 R7-VOICE-1: a claim never deletes or holds ───────────────────


async def _rows_of(pid: int) -> list[tuple[int, str | None, bool, float | None]]:
    """``(id, room, claimed, sample_seconds)`` of the person's samples."""
    async with SessionLocal() as s:
        rows = (await s.execute(text(
            "SELECT id, room_id, claimed_at IS NOT NULL, sample_seconds FROM voice_profiles "
            "WHERE person_id = :p ORDER BY id"
        ), {"p": pid})).all()
    return [(int(r[0]), r[1], bool(r[2]), None if r[3] is None else float(r[3])) for r in rows]


async def _short_sample(pid: int, pcm: bytes, room: str, secs: float | None = 1.0) -> int:
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        sid = await repo.add(person_id=pid, embedding=await _vec(pcm), model=repo.EMBEDDING_MODEL_TAG,
                             room_id=room, sample_seconds=secs)
        await s.commit()
    return int(sid)


async def test_a_name_claim_in_a_room_of_short_samples_adds_beside_and_deletes_nothing(room) -> None:
    """An unknown voice says "my name is Priya", yes: Priya's short sample
    here stays, and the claim goes beside it (no "learn your voice better
    here" collection that would replace it)."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    short = await _short_sample(priya, PRIYA_HERE, ROOM)
    assert _reply(await room.say("My name is Priya.", STRANGER)) == ROOM_QUESTION
    done = await room.say("Yes.", STRANGER, trigger="followup")
    assert "learn your voice better here" not in _reply(done)
    pending = await room.pending()
    assert pending is None or "replace_ids" not in pending
    rows = await _rows_of(priya)
    assert short in [r[0] for r in rows]                       # her own sample is kept
    claims = [r for r in rows if r[2]]
    assert len(claims) == 1 and claims[0][1] == ROOM          # the claim, beside it


async def test_a_learning_collection_from_a_claim_never_deletes_the_persons_samples(db_session) -> None:
    """The save step itself: only the person's own recognised voice, or a
    "was that you?" it passed, replaces their short samples."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    short = await _short_sample(priya, PRIYA_HERE, ROOM)
    vec = np.frombuffer(await _vec(STRANGER), dtype=np.float32)
    clips = [[_b64_embedding(vec), 6.0]]
    from domovoi.handlers.voice_profile import _CLAIMED_BY_KEY, _LEARN_ROOM_KEY

    handler = VoiceProfileHandler()
    base = {_LEARN_ROOM_KEY: ROOM, "replace_ids": [short], "have_secs": 1.0}
    async with SessionLocal() as s:
        # A claim (an unknown voice, or somebody else's): beside, nothing deleted.
        for claimed_by in (None, priya + 1000):
            saved = await handler._save_learned_room({**base, _CLAIMED_BY_KEY: claimed_by}, priya, clips, s)
            assert saved is not None
        await s.commit()
    assert short in [r[0] for r in await _rows_of(priya)]
    async with SessionLocal() as s:
        # Her own voice: replaces, as designed.
        mine = np.frombuffer(await _vec(PRIYA_HERE), dtype=np.float32)
        await handler._save_learned_room({**base, _CLAIMED_BY_KEY: priya}, priya,
                                         [[_b64_embedding(mine), 6.0]], s)
        await s.commit()
    assert short not in [r[0] for r in await _rows_of(priya)]


async def _held(person_id: int, room_id: str) -> bool:
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        rows = await repo.all_for_model(repo.EMBEDDING_MODEL_TAG, with_claims=True)
    return person_id in voice_identifier.held_to_room([(r[1], r[2], r[3], r[4], r[5]) for r in rows], room_id)


async def test_a_claimant_recognised_or_checked_as_the_person_still_deletes_nothing(db_session) -> None:
    """Round 7 delta: a voice that claimed Priya several times can come to
    be recognised as her (her mean includes its claims) and pass "was that
    you, Priya?". Its collection is held against her OWN samples: nothing of
    hers is deleted, it is saved as part of its claim, and it never holds
    her to the room."""
    from domovoi.handlers.voice_profile import _CHECK_SCORE_KEY, _CLAIMED_BY_KEY, _LEARN_ROOM_KEY

    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    short = await _short_sample(priya, PRIYA_HERE, ROOM)
    stranger = await _vec(STRANGER)
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        for room_id in ("garage", "office", "garage"):
            await repo.add(person_id=priya, embedding=stranger, model=repo.EMBEDDING_MODEL_TAG,
                           room_id=room_id, sample_seconds=2.0, claimed=True, claim_room=room_id)
        await s.commit()
    clips = [[_b64_embedding(np.frombuffer(stranger, dtype=np.float32)), 6.0]]
    for passed in ({_CLAIMED_BY_KEY: priya, _CHECK_SCORE_KEY: 0.8}, {_CLAIMED_BY_KEY: priya}):
        data = {_LEARN_ROOM_KEY: ROOM, "replace_ids": [short], "have_secs": 1.0, **passed}
        async with SessionLocal() as s:
            saved = await VoiceProfileHandler()._save_learned_room(data, priya, clips, s)
            await s.commit()
        assert saved is not None
        async with SessionLocal() as s:
            claim_of = (await s.execute(text("SELECT claim_of FROM voice_profiles WHERE id = :i"),
                                        {"i": saved})).scalar_one()
        assert claim_of is not None
    assert short in [r[0] for r in await _rows_of(priya)]
    assert not await _held(priya, ROOM)
    # Her real voice still replaces her short sample there, and holds her.
    mine = [[_b64_embedding(np.frombuffer(await _vec(PRIYA_HERE), dtype=np.float32)), 6.0]]
    data = {_LEARN_ROOM_KEY: ROOM, "replace_ids": [short], "have_secs": 1.0,
            _CLAIMED_BY_KEY: priya, _CHECK_SCORE_KEY: 0.8}
    async with SessionLocal() as s:
        await VoiceProfileHandler()._save_learned_room(data, priya, mine, s)
        await s.commit()
    assert short not in [r[0] for r in await _rows_of(priya)]
    assert await _held(priya, ROOM)


@pytest.mark.parametrize("own_left", [True, False], ids=["an own sample left", "only relearned ones left"])
async def test_a_room_relearned_from_her_own_voice_stays_hers_for_the_next_room(db_session, own_left) -> None:
    """A room learned from Priya's own recognised voice carries a claim mark
    naming her: it is her own sample (VoiceSample.own, as all_for_model's
    by_claim reads it). After her only short sample was relearned, her real
    voice learning another room is still hers: claim_of None, and held,
    even with a stranger's claim on her elsewhere."""
    from domovoi.handlers.voice_profile import _CHECK_SCORE_KEY, _CLAIMED_BY_KEY, _LEARN_ROOM_KEY

    priya = await _short_person_in(ROOM)
    if own_left:
        await _short_sample(priya, PRIYA_HERE, "office")
    stranger = await _vec(STRANGER)
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        await repo.add(person_id=priya, embedding=stranger, model=repo.EMBEDDING_MODEL_TAG,
                       room_id="garage", sample_seconds=2.0, claimed=True, claim_room="garage")
        await s.commit()
    mine = [[_b64_embedding(np.frombuffer(await _vec(PRIYA_HERE), dtype=np.float32)), 6.0]]
    [(short, _room, _c, _s)] = [r for r in await _rows_of(priya) if r[1] == ROOM]
    handler = VoiceProfileHandler()
    async with SessionLocal() as s:
        first = await handler._save_learned_room(
            {_LEARN_ROOM_KEY: ROOM, "replace_ids": [short], "have_secs": 1.0, _CLAIMED_BY_KEY: priya},
            priya, mine, s)
        await s.commit()
    office = [r[0] for r in await _rows_of(priya) if r[1] == "office"]
    async with SessionLocal() as s:
        second = await handler._save_learned_room(
            {_LEARN_ROOM_KEY: "office", "replace_ids": office, "have_secs": 1.0,
             _CLAIMED_BY_KEY: priya, _CHECK_SCORE_KEY: 0.8},
            priya, mine, s)
        await s.commit()
    async with SessionLocal() as s:
        rows = (await s.execute(text("SELECT id, claim_of FROM voice_profiles WHERE id = ANY(:i)"),
                                {"i": [first, second]})).all()
        samples = await VoiceProfilesRepository(s).person_samples(priya, VoiceProfilesRepository.EMBEDDING_MODEL_TAG)
    assert {int(r[0]): r[1] for r in rows} == {first: None, second: None}
    assert {s.id for s in samples if s.own} >= {first, second}
    assert await _held(priya, ROOM) and await _held(priya, "office")
    assert [r[1] for r in await _rows_of(priya) if r[1] == "office"] == ["office"]   # her short one replaced


async def _short_person_in(room_id: str) -> int:
    async with SessionLocal() as s:
        pid = int((await s.execute(text("INSERT INTO people (name) VALUES ('Priya') RETURNING id"))).scalar_one())
        await s.commit()
    await _short_sample(pid, PRIYA_HERE, room_id)
    return pid


async def test_claims_on_a_person_in_one_room_are_capped(db_session) -> None:
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    stranger = await _vec(STRANGER)
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        ids = [await repo.add(person_id=priya, embedding=stranger, model=repo.EMBEDDING_MODEL_TAG,
                              room_id=ROOM, sample_seconds=2.0, claimed=True, claim_room=ROOM)
               for _ in range(5)]
        await s.commit()
    rows = await _rows_of(priya)
    kept = [r[0] for r in rows if r[1] == ROOM]
    assert kept == ids[-VoiceProfilesRepository.ROOM_CLAIM_CAP:]   # the oldest went
    assert [r[1] for r in rows if not r[2]] == ["office"]           # her own untouched


async def test_a_room_learned_after_a_passed_check_holds_the_person_there(db_session) -> None:
    """"Was that you, X?" proved X's voice: the room it learns is X's own
    (claimed_by X), so its long sample holds X to the room; a claim's long
    sample beside it does not."""
    from domovoi.handlers.voice_profile import _CHECK_SCORE_KEY, _CLAIMED_BY_KEY, _LEARN_ROOM_KEY

    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    short = await _short_sample(priya, PRIYA_HERE, ROOM)
    vec = np.frombuffer(await _vec(PRIYA_HERE), dtype=np.float32)
    data = {_LEARN_ROOM_KEY: ROOM, "replace_ids": [short], "have_secs": 1.0,
            _CLAIMED_BY_KEY: priya, _CHECK_SCORE_KEY: 0.8}
    async with SessionLocal() as s:
        saved = await VoiceProfileHandler()._save_learned_room(data, priya, [[_b64_embedding(vec), 6.0]], s)
        await s.commit()
    assert saved is not None and short not in [r[0] for r in await _rows_of(priya)]
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        rows = await repo.all_for_model(repo.EMBEDDING_MODEL_TAG, with_claims=True)
    mine = [r for r in rows if r[0] == saved]
    assert mine and mine[0][5] is False                       # not a claim's
    matching = [(r[1], r[2], r[3], r[4], r[5]) for r in rows]
    assert priya in voice_identifier.held_to_room(matching, ROOM)


def test_a_claimed_long_sample_never_holds_the_person_to_the_room() -> None:
    blob = b"\0" * 8
    own_long = (7, blob, "kitchen", 6.0, False)
    claimed_long = (7, blob, "kitchen", 6.0, True)
    assert voice_identifier.held_to_room([claimed_long], "kitchen") == set()
    assert voice_identifier.held_to_room([own_long], "kitchen") == {7}
    # Rows without the claim flag (an older caller) still read as before.
    assert voice_identifier.held_to_room([(7, blob, "kitchen", 6.0)], "kitchen") == {7}


async def test_room_learning_from_a_claimed_voice_adds_beside_the_short_samples(db_session, monkeypatch) -> None:
    """A run of confident matches in a room where the person's samples are
    short: a voice recognised only through a claim learns the room as part
    of that claim, and never replaces the person's own samples there."""
    from domovoi.handlers.voice_profile import VoiceProfileHandler as _H
    from domovoi.voice_identifier import VoicePrint, _Decision, _learn_room

    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        await repo.add(person_id=priya, embedding=await _vec(STRANGER), model=repo.EMBEDDING_MODEL_TAG,
                       room_id="garage", sample_seconds=5.0, claimed=True, claim_room="garage")
        await s.commit()
    short = await _short_sample(priya, PRIYA_HERE, ROOM)
    voice_identifier._CONFIDENT_HITS.clear()
    voice_identifier._CONFIDENT_VOICES.clear()

    async def _no_replace(*a, **k):
        raise AssertionError("a claimed voice never replaces a room's samples")

    monkeypatch.setattr(_H, "_save_learned_room", _no_replace)
    voice = VoicePrint(current=np.frombuffer(await _vec(STRANGER), dtype=np.float32), speech_sec=2.0)
    confident = _Decision(priya, priya, 0.99, None, None, False, True)
    for _ in range(settings.voice_profile_drift_reenroll_after):
        await _learn_room(priya, ROOM, voice, set(), confident)
    rows = await _rows_of(priya)
    assert short in [r[0] for r in rows]
    async with SessionLocal() as s:
        learned = (await s.execute(text(
            "SELECT count(*) FROM voice_profiles WHERE person_id = :p AND room_id = :r AND claim_of IS NOT NULL"
        ), {"p": priya, "r": ROOM})).scalar_one()
    assert learned == 1
    voice_identifier._CONFIDENT_HITS.clear()
    voice_identifier._CONFIDENT_VOICES.clear()


# ─── Round 7 R7-VOICE-2: a parked question answers only its own room ──────


async def test_a_caller_named_session_never_answers_a_rooms_voice_question(room, monkeypatch) -> None:
    """"forget me"'s yes (or "Is that you?"'s) through POST /v1/intent with
    the room's session id is not an answer: the question stays parked for
    the room, and nobody is added or deleted."""
    from domovoi.main import app as core_app
    from domovoi import admin_auth

    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    assert _reply(await room.say("My name is Priya.", STRANGER)) == ROOM_QUESTION
    parked = await room.pending()
    assert parked["kind"] == "core.room_voice_add"
    from types import SimpleNamespace

    # The route reads the running core's connectivity probe.
    monkeypatch.setattr(core_app.state, "probe", SimpleNamespace(online=True), raising=False)
    core_app.dependency_overrides[admin_auth.require_device] = lambda: None
    try:
        async with _client() as c:
            r = await c.post("/v1/intent", json={
                "transcript": "yes", "room_id": ROOM, "session_id": str(room.sess.session_id),
            })
    finally:
        core_app.dependency_overrides.pop(admin_auth.require_device, None)
    assert r.status_code == 200, r.text
    assert r.json().get("matched_handler") != "voice_profile"
    assert (await room.pending()) == parked                    # still the room's to answer
    assert [x[2] for x in await _rows_of(priya)] == [False]   # nothing added
    # The room itself still can.
    done = await room.say("Yes.", STRANGER, trigger="followup")
    assert _reply(done) == COUNT_TEXT


async def test_the_forget_me_yes_needs_the_proven_room(db_session) -> None:
    import time as _time

    from domovoi.handlers.voice_profile import _ELSEWHERE_TEXT

    h = VoiceProfileHandler()
    parked = {"person_id": 7, "name": "Priya", "expires_at": _time.time() + 60, "origin_room": ROOM}
    named = Context(room_id=ROOM, online=True, caller_named_session=True)
    r = await h._handle_forget_reply(parked, "yes", named, object())
    assert r is not None and r.text == _ELSEWHERE_TEXT


# ─── Round 7 final: self-named claims (V093) ─────────────────────────────


def test_v093_marks_no_existing_row_checked() -> None:
    """R7F-VOICECHAT-4: rows from before V093 get false, so a self-named
    claim written earlier keeps its old meaning (a claim)."""
    from pathlib import Path

    sql = (Path(__file__).resolve().parents[1] / "db" / "migrations"
           / "V093__voice_self_claim_checked.sql").read_text(encoding="utf-8")
    assert ("ALTER TABLE voice_profiles ADD COLUMN IF NOT EXISTS self_claim_checked "
            "BOOLEAN NOT NULL DEFAULT false;") in sql
    assert "DELETE" not in sql.upper().replace("DELETED", "")


async def _own_and_claim(pid: int) -> tuple[list[bool], list[bool]]:
    """(own per person_samples, by_claim per all_for_model) of ``pid``'s
    satellite samples, oldest first."""
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        own = [x.own for x in await repo.person_samples(pid, repo.EMBEDDING_MODEL_TAG)
               if x.source == "satellite"]
        rows = sorted(r for r in await repo.all_for_model(repo.EMBEDDING_MODEL_TAG, with_claims=True)
                      if r[1] == pid)
    return own, [bool(r[5]) for r in rows]


async def test_an_unchecked_self_named_claim_is_never_own(db_session) -> None:
    """R7F-VOICECHAT-1/-4: a claim naming the person themselves, written
    without the room-learning check (a row from before this version, or
    any writer but _save_learned_room), is a claim: not their own voice, so
    it never holds them to a room nor passes "forget me" as them. Nothing
    deletes it: the per-room claim cap leaves self-named rows alone."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    stranger = await _vec(STRANGER)
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        # As main wrote it before V093 (the default false), and as a writer
        # that names the person without the check would now.
        old = await repo.add(person_id=priya, embedding=stranger, model=repo.EMBEDDING_MODEL_TAG,
                             room_id=ROOM, sample_seconds=5.0, claimed=True, claim_room=ROOM,
                             claimed_by=priya)
        await s.commit()
    assert await _own_and_claim(priya) == ([True, False], [False, True])
    assert not await _held(priya, ROOM)
    # Claims by an unknown voice past the room's cap: the self-named row stays.
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        for _ in range(VoiceProfilesRepository.ROOM_CLAIM_CAP + 1):
            await repo.add(person_id=priya, embedding=stranger, model=repo.EMBEDDING_MODEL_TAG,
                           room_id=ROOM, sample_seconds=2.0, claimed=True, claim_room=ROOM)
        await s.commit()
    assert old in [r[0] for r in await _rows_of(priya)]


async def test_only_the_checked_room_save_writes_an_own_self_named_claim(db_session) -> None:
    """The flag is the repository's to honour: a self-named claim counts as
    own only when the writer says it held the clip against the person's own
    samples (``self_claim_checked``, _save_learned_room alone passes it)."""
    priya = await _person("Priya", (PRIYA_OFFICE, "office"))
    async with SessionLocal() as s:
        repo = VoiceProfilesRepository(s)
        await repo.add(person_id=priya, embedding=await _vec(PRIYA_HERE), model=repo.EMBEDDING_MODEL_TAG,
                       room_id=ROOM, sample_seconds=5.0, claimed=True, claim_room=ROOM,
                       claimed_by=priya, self_claim_checked=True)
        # The flag never makes a claim by somebody else own.
        other = int((await s.execute(text("INSERT INTO people (name) VALUES ('Jordan') RETURNING id"))).scalar_one())
        await repo.add(person_id=priya, embedding=await _vec(STRANGER), model=repo.EMBEDDING_MODEL_TAG,
                       room_id="hall", sample_seconds=5.0, claimed=True, claim_room="hall",
                       claimed_by=other, self_claim_checked=True)
        await s.commit()
    assert await _own_and_claim(priya) == ([True, True, False], [False, False, True])


def test_every_self_named_claim_writer_is_guarded() -> None:
    """R7F-VOICECHAT-1, every writer: the handler passes the repository's
    ``self_claim_checked`` in exactly one place (_save_learned_room), and
    nothing else in the core does."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    hits = []
    for f in root.rglob("*.py"):
        if "tests" in f.parts:
            continue
        for m in re.finditer(r"self_claim_checked=", f.read_text(encoding="utf-8")):
            hits.append(f.relative_to(root).as_posix())
    assert hits == ["handlers/voice_profile.py"]
