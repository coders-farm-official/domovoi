"""Phone voice samples (V026): "my name is …" from the app's chat mic.

Owner design, 2026-10-12. A voice reaches a phone's mic and a satellite's
far-field mic very differently, so a person keeps two sets of samples
(``voice_profiles.source``): ``satellite`` and ``phone``.

* "my name is X" from the chat mic, where X already exists, never makes a
  second X: Domovoi asks "Add this phone's voice to X?", and "yes" on the
  next press stores the clip as one of X's PHONE samples; "no" changes
  nothing. A new name enrols as today, into the phone set.
* Satellites match satellite samples only — the test below fails if a
  phone sample reaches a satellite centroid. A phone turn matches a
  person's phone samples when they have any, else their satellite ones.
* No passive learning from phone turns; at most
  ``voice_profile_phone_sample_cap`` phone samples per person.
* Only the chat mic: a future "phone as a satellite" mode may not create
  or extend phone profiles (``voice_profile.phone_chat_mic``).

Speech-to-text is faked (the scripted transcripts); the voice embedder is
the stub (same PCM, same vector), and everything else — the identifier,
the router, the handler, the database — is real.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from domovoi import admin_auth, phone_voice, voice_identifier
from domovoi.clients.voice_embedder import StubVoiceEmbedder
from domovoi.config import settings
from domovoi.db.repositories import VoiceProfilesRepository
from domovoi.db.session import SessionLocal
from domovoi.handlers.voice_profile import phone_chat_mic
from domovoi.main import app as core_app
from domovoi.models import Context
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_phone_voice import ROOM, _client, _thread, _turn, _Whisper
from domovoi.voice_identifier import PHONE_SAMPLES, identify, phone_matching_samples


async def _parked(session_id: str) -> dict:
    """The question parked in a routing session, or {}."""
    from uuid import UUID

    from domovoi.db.repositories import SessionRepository

    async with SessionLocal() as s:
        ctx = await SessionRepository(s).get_context(UUID(session_id)) or {}
    return ctx.get("pending_confirmation") or {}

# One PCM per voice-and-mic: the stub embedder gives the same vector for
# the same bytes and an unrelated one (cosine near 0) for any other.
PRIYA_PHONE = np.full(16_000, 1234, dtype=np.int16).tobytes()
PRIYA_ROOM = np.full(16_000, 5678, dtype=np.int16).tobytes()
STRANGER = np.full(16_000, 9999, dtype=np.int16).tobytes()
JORDAN = np.full(16_000, 4321, dtype=np.int16).tobytes()


@pytest.fixture
def whisper(monkeypatch):
    fake = _Whisper()
    monkeypatch.setattr(phone_voice, "get_whisper_client", lambda: fake)
    return fake


@pytest.fixture
def open_gate():
    # The phone presents its device key (keyless callers speak in their
    # chat's own session: round 7 R7-CHAT-3).
    from domovoi import chat_access
    from domovoi.tests.test_phone_voice import PHONE

    core_app.dependency_overrides[admin_auth.require_device_after_setup] = lambda: None
    core_app.dependency_overrides[chat_access.chat_viewer] = lambda: chat_access.Viewer(device_id=PHONE)
    phone_voice.reset_for_tests()
    voice_identifier._CONFIDENT_HITS.clear()
    yield
    core_app.dependency_overrides.pop(chat_access.chat_viewer, None)
    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)
    phone_voice.reset_for_tests()
    voice_identifier._CONFIDENT_HITS.clear()


async def _vec(pcm: bytes) -> bytes:
    return (await StubVoiceEmbedder().embed(pcm)).astype(np.float32).tobytes()


async def _person(name: str, *, satellite: bytes | None = None, phone: bytes | None = None) -> int:
    """A person, with a satellite sample (room 'kitchen') and/or a phone
    sample made from those PCMs."""
    async with SessionLocal() as s:
        pid = int((await s.execute(
            text("INSERT INTO people (name) VALUES (:n) RETURNING id"), {"n": name},
        )).scalar_one())
        repo = VoiceProfilesRepository(s)
        if satellite is not None:
            await repo.add(
                person_id=pid, embedding=await _vec(satellite),
                model=repo.EMBEDDING_MODEL_TAG, room_id="kitchen", sample_seconds=1.0,
            )
        if phone is not None:
            await repo.add(
                person_id=pid, embedding=await _vec(phone),
                model=repo.EMBEDDING_MODEL_TAG, room_id="phone-android-old", sample_seconds=None,
                source="phone",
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


async def _people_named(name: str) -> int:
    async with SessionLocal() as s:
        return int((await s.execute(
            text("SELECT count(*) FROM people WHERE lower(name) = lower(:n)"), {"n": name},
        )).scalar_one())


async def _say(c, tid: int, whisper: _Whisper, said: str, pcm: bytes) -> dict:
    whisper.texts = [said]
    r = await _turn(c, tid, audio=pcm)
    assert r.status_code == 200, r.text
    return r.json()


# ─── Pure ─────────────────────────────────────────────────────────────────


def test_a_phone_turn_scores_each_person_on_their_phone_set_when_they_have_one() -> None:
    rows = [
        (1, 10, b"a-sat", "kitchen", "satellite"),
        (2, 10, b"a-phone", "phone-x", "phone"),
        (3, 20, b"b-sat", "kitchen", "satellite"),
        (4, 20, b"b-sat2", "office", "satellite"),
        (5, 30, b"c-phone", "phone-y", "phone"),
    ]
    assert sorted(phone_matching_samples(rows)) == sorted([
        (10, b"a-phone"), (20, b"b-sat"), (20, b"b-sat2"), (30, b"c-phone"),
    ])


def test_only_the_chat_mic_may_touch_phone_samples() -> None:
    chat_mic = Context(room_id=ROOM, device_kind="phone", trigger="push_to_talk")
    assert phone_chat_mic(chat_mic)
    # A satellite's turn — and so a future "phone as a satellite" mode,
    # which would come through a satellite's stream — may not.
    assert not phone_chat_mic(Context(room_id="kitchen", trigger="wake_word"))
    assert not phone_chat_mic(Context(room_id="kitchen", trigger="push_to_talk"))
    assert not phone_chat_mic(chat_mic.model_copy(update={"room_id": "kitchen"}))
    assert not phone_chat_mic(chat_mic.model_copy(update={"trigger": "wake_word"}))
    assert not phone_chat_mic(chat_mic.model_copy(update={"device_kind": None}))


# ─── Matching ─────────────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_satellite_matching_never_sees_a_phone_sample(db_session, open_gate) -> None:
    """Priya's satellite centroid is his satellite sample alone, however
    many phone samples he has (with a phone sample in it his own room
    voice would score ~0.7, not 1.0); and a person whose only sample is
    a phone sample is nobody to a satellite."""
    priya = await _person("Priya", satellite=PRIYA_ROOM, phone=PRIYA_PHONE)
    await _person("Pat", phone=STRANGER)

    heard = await identify(PRIYA_ROOM, room_id="kitchen")
    assert heard.person_id == priya
    assert heard.best_similarity == pytest.approx(1.0, abs=1e-4)

    # Pat's phone sample IS this clip; a satellite never scores it.
    pat = await identify(STRANGER, room_id="kitchen")
    assert pat.person_id is None and pat.best_similarity < 0.5
    assert (await identify(PRIYA_PHONE, room_id="kitchen")).person_id is None


@requires_db
@pytest.mark.asyncio
async def test_a_phone_turn_matches_phone_samples_first_and_learns_nothing(
    db_session, open_gate, monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "voice_profile_match_threshold", 0.95)
    monkeypatch.setattr(settings, "voice_profile_drift_near_threshold_margin", 0.01)
    monkeypatch.setattr(settings, "voice_profile_drift_reenroll_after", 1)
    priya = await _person("Priya", satellite=PRIYA_ROOM, phone=PRIYA_PHONE)
    ana = await _person("Ana", satellite=STRANGER)

    assert (await identify(PRIYA_PHONE, samples=PHONE_SAMPLES)).person_id == priya
    # Priya has phone samples, so his satellite one is not what a phone
    # turn is held against...
    assert (await identify(PRIYA_ROOM, samples=PHONE_SAMPLES)).person_id is None
    # ...and Ana, with none, is matched on her satellite sample.
    assert (await identify(STRANGER, samples=PHONE_SAMPLES)).person_id == ana
    # Confident matches, even with a room id handed in: nothing is saved.
    for _ in range(4):
        await identify(PRIYA_PHONE, room_id="phone-android-x", samples=PHONE_SAMPLES)
        await identify(STRANGER, room_id="phone-android-x", samples=PHONE_SAMPLES)
    assert await _samples(priya) == [("satellite", "kitchen"), ("phone", "phone-android-old")]
    assert await _samples(ana) == [("satellite", "kitchen")]


# ─── "my name is …" from the chat mic ─────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_my_name_from_the_phone_for_someone_known_asks_then_adds_a_phone_sample(
    db_session, open_gate, whisper,
) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        # The phone mic's Priya is nobody yet: the satellite sample is too far.
        assert asked["speaker"] is None
        assert asked["reply"] == "Should I add this phone's voice to Priya? Say yes or no."
        assert asked["expect_followup"] is True
        assert await _samples(priya) == [("satellite", "kitchen")]

        done = await _say(c, tid, whisper, "Yes.", STRANGER)
        assert done["matched_path"] == "confirmation"
        assert done["reply"] == "Done — I'll know your voice on the phone now, Priya."
        # No second Priya; the QUESTION's clip went into his phone set,
        # not the "yes" (said here by someone else entirely).
        assert await _people_named("Priya") == 1
        assert await _samples(priya) == [("satellite", "kitchen"), ("phone", ROOM)]

        later = await _say(c, tid, whisper, "Who am I?", PRIYA_PHONE)
    assert later["speaker"]["person_id"] == priya
    assert later["reply"] == "You're Priya."
    # His satellite centroid did not move: the phone clip is nobody there.
    assert (await identify(PRIYA_PHONE, room_id="kitchen")).person_id is None
    assert (await identify(PRIYA_ROOM, room_id="kitchen")).best_similarity == pytest.approx(1.0, abs=1e-4)


@requires_db
@pytest.mark.asyncio
async def test_no_to_adding_the_phone_voice_changes_nothing(db_session, open_gate, whisper) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        await _say(c, tid, whisper, "my name is priya", PRIYA_PHONE)
        no = await _say(c, tid, whisper, "No.", PRIYA_PHONE)
        assert no["reply"] == "Okay, I won't add it."
        later = await _say(c, tid, whisper, "Who am I?", PRIYA_PHONE)
    assert await _people_named("Priya") == 1
    assert await _samples(priya) == [("satellite", "kitchen")]
    assert later["speaker"] is None


@requires_db
@pytest.mark.asyncio
async def test_a_new_name_from_the_phone_enrols_into_the_phone_set(db_session, open_gate, whisper) -> None:
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Ana.", PRIYA_PHONE)
        assert asked["reply"] == "Nice to meet you, Ana. That's A, N, A. Did I get that right? Say yes or no."
        done = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
        assert done["reply"] == "Got it, Ana."
        later = await _say(c, tid, whisper, "Who am I?", PRIYA_PHONE)
    async with SessionLocal() as s:
        ana = int((await s.execute(text("SELECT id FROM people WHERE name = 'Ana'"))).scalar_one())
    assert await _samples(ana) == [("phone", ROOM)]
    assert later["speaker"]["person_id"] == ana
    # A satellite does not know her from a phone sample.
    assert (await identify(PRIYA_PHONE, room_id="kitchen")).person_id is None


@requires_db
@pytest.mark.asyncio
async def test_phone_samples_are_capped_oldest_first(db_session, open_gate, whisper, monkeypatch) -> None:
    monkeypatch.setattr(settings, "voice_profile_phone_sample_cap", 2)
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    clips = [np.full(16_000, v, dtype=np.int16).tobytes() for v in (101, 202, 303)]
    tid = await _thread()
    async with _client() as c:
        for clip in clips:
            asked = await _say(c, tid, whisper, "My name is Priya.", clip)
            assert asked["reply"] == "Should I add this phone's voice to Priya? Say yes or no."
            await _say(c, tid, whisper, "Yes.", clip)
    async with SessionLocal() as s:
        kept = (await s.execute(
            text("SELECT embedding FROM voice_profiles WHERE person_id = :p AND source = 'phone' ORDER BY id"),
            {"p": priya},
        )).scalars().all()
    assert [bytes(e) for e in kept] == [await _vec(clips[1]), await _vec(clips[2])]
    assert [s for s in await _samples(priya) if s[0] == "satellite"] == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_a_person_forgotten_before_the_yes_is_not_brought_back(db_session, open_gate, whisper) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        async with SessionLocal() as s:
            await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": priya})
            await s.commit()
        done = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert done["reply"] == "I can't find Priya any more, so I didn't save that."
    assert await _people_named("Priya") == 0
    async with SessionLocal() as s:
        assert (await s.execute(text("SELECT count(*) FROM voice_profiles"))).scalar_one() == 0


@requires_db
@pytest.mark.asyncio
async def test_on_a_satellite_my_name_never_takes_the_phone_path(db_session, open_gate) -> None:
    """A satellite's "my name is X" for an X who exists asks the ROOM's
    question (one name, one person — test_voice_id_namesakes.py has the
    rest), never the phone's, and parks no phone sample."""
    from domovoi.db.repositories import SessionRepository
    from domovoi.handlers.voice_profile import VoiceProfileHandler

    await _person("Priya", satellite=PRIYA_ROOM)
    async with SessionLocal() as s:
        sid = await SessionRepository(s).get_or_create(None, "kitchen")
        await s.commit()
        ctx = Context(
            room_id="kitchen", session_id=sid, trigger="wake_word",
            embedding_bytes=await _vec(PRIYA_PHONE),
        )
        r = await VoiceProfileHandler()._start_self_intro("Priya", ctx, s)
        await s.commit()
        pending = (await SessionRepository(s).get_context(sid))["pending_confirmation"]
    assert r.text == "I already know someone called Priya. Is that you? Say yes or no."
    assert pending["kind"] == "core.room_voice_add" and pending["origin"] == "satellite"


# ─── Review fixes (2026-10-12) ────────────────────────────────────────────


def test_an_enrolment_question_is_answered_only_where_it_was_asked() -> None:
    from domovoi.handlers.voice_profile import _answered_where_asked, _origin

    chat_mic = Context(room_id=ROOM, device_kind="phone", trigger="push_to_talk")
    other_phone = chat_mic.model_copy(update={"room_id": "phone-android-other"})
    kitchen = Context(room_id="kitchen", trigger="wake_word")
    asked_on_phone = _origin(chat_mic)
    assert _answered_where_asked(asked_on_phone, chat_mic)
    assert not _answered_where_asked(asked_on_phone, other_phone)
    assert not _answered_where_asked(asked_on_phone, kitchen)
    asked_in_kitchen = _origin(kitchen)
    assert _answered_where_asked(asked_in_kitchen, kitchen)
    assert not _answered_where_asked(asked_in_kitchen, chat_mic)
    # Parked before the rule: a satellite's question.
    assert _answered_where_asked({}, kitchen) and not _answered_where_asked({}, chat_mic)


@pytest.fixture
def intent_gate():
    """/v1/intent past its gate, with the connectivity probe the app's
    startup would have made."""
    from types import SimpleNamespace

    had_probe = hasattr(core_app.state, "probe")
    old_probe = getattr(core_app.state, "probe", None)
    core_app.state.probe = SimpleNamespace(online=False)
    core_app.dependency_overrides[admin_auth.require_device] = lambda: None
    yield
    core_app.dependency_overrides.pop(admin_auth.require_device, None)
    if had_probe:
        core_app.state.probe = old_probe
    else:
        del core_app.state.probe


@requires_db
@pytest.mark.asyncio
async def test_a_yes_from_elsewhere_on_the_phones_session_saves_nothing(
    db_session, open_gate, whisper, intent_gate,
) -> None:
    """The review's replay: the phone asks "Did I get that right?" and a
    /v1/intent "yes" from the kitchen, carrying the phone's session id,
    answers it. It used to file the phone clip as Ana's SATELLITE sample
    (a satellite then matched the phone clip as Ana at 1.0)."""
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Ana.", PRIYA_PHONE)
        assert asked["reply"] == "Nice to meet you, Ana. That's A, N, A. Did I get that right? Say yes or no."
        replay = await c.post(
            "/v1/intent",
            json={"transcript": "yes", "room_id": "kitchen", "session_id": asked["session_id"]},
        )
    assert replay.status_code == 200, replay.text
    # Not an answer at all (round 7 R7-VOICE-2): the turn names the
    # phone's session but proves nothing; the question stays the phone's.
    assert replay.json()["matched_handler"] != "voice_profile"
    assert (await _parked(asked["session_id"]))["handler"] == "voice_profile"
    assert await _people_named("Ana") == 0
    async with SessionLocal() as s:
        assert (await s.execute(text("SELECT count(*) FROM voice_profiles"))).scalar_one() == 0
    assert (await identify(PRIYA_PHONE, room_id="kitchen")).person_id is None


@requires_db
@pytest.mark.asyncio
async def test_add_this_phones_voice_answered_from_elsewhere_saves_nothing(
    db_session, open_gate, whisper, intent_gate,
) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        assert asked["reply"] == "Should I add this phone's voice to Priya? Say yes or no."
        replay = await c.post(
            "/v1/intent",
            json={"transcript": "yes", "room_id": "kitchen", "session_id": asked["session_id"]},
        )
    assert replay.json()["matched_handler"] != "voice_profile"   # not an answer (R7-VOICE-2)
    assert (await _parked(asked["session_id"]))["handler"] == "voice_profile"   # still the phone's
    assert await _samples(priya) == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_two_people_with_the_name_are_never_guessed_between(db_session, open_gate, whisper) -> None:
    """Dad and son are both Alex: the son's "my name is Alex" from the
    phone used to put his clip on whichever Alex was heard last."""
    from domovoi.db.repositories import PeopleRepository

    dad = await _person("Alex", satellite=PRIYA_ROOM)
    son = await _person("alex", satellite=STRANGER)
    async with SessionLocal() as s:
        assert [pid for pid, _ in await PeopleRepository(s).find_by_name(" ALEX ")] == [dad, son]
        assert await PeopleRepository(s).find_by_name("Nobody") == []
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Alex.", PRIYA_PHONE)
        yes = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert asked["reply"] == (
        "There's more than one Alex, so I won't guess which one is you. "
        "An admin can rename or remove one of them in Settings, under People. "
        "Then tell me your name again."
    )
    assert asked["expect_followup"] is False
    assert yes["matched_handler"] != "voice_profile"
    assert await _samples(dad) == [("satellite", "kitchen")]
    assert await _samples(son) == [("satellite", "kitchen")]
    assert await _people_named("Alex") == 2


@requires_db
@pytest.mark.asyncio
async def test_the_phone_voice_question_is_answered_by_the_next_press_or_not_at_all(
    db_session, open_gate, whisper,
) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        other = await _say(c, tid, whisper, "What time is it?", PRIYA_PHONE)
        assert other["matched_handler"] == "clock"
        late = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert late["matched_handler"] != "voice_profile"
    assert await _samples(priya) == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_the_phone_voice_question_runs_out(db_session, open_gate, whisper, monkeypatch) -> None:
    from domovoi.handlers import voice_profile

    monkeypatch.setattr(voice_profile, "VOICE_ADD_TTL_SEC", -1.0)
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    tid = await _thread()
    async with _client() as c:
        await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        late = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert late["reply"] == (
        "That was a while ago, so I didn't add it. Say your name again if you'd like me to."
    )
    assert await _samples(priya) == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_an_opted_out_voice_is_not_added_by_the_phones_yes(db_session, open_gate, whisper) -> None:
    from domovoi.db.repositories import VoiceDenylistRepository

    priya = await _person("Priya", satellite=PRIYA_ROOM)
    async with SessionLocal() as s:
        await VoiceDenylistRepository(s).add(
            embedding=await _vec(PRIYA_PHONE), model=VoiceDenylistRepository.EMBEDDING_MODEL_TAG,
        )
        await s.commit()
    tid = await _thread()
    async with _client() as c:
        asked = await _say(c, tid, whisper, "My name is Priya.", PRIYA_PHONE)
        assert asked["reply"] == "Should I add this phone's voice to Priya? Say yes or no."
        no = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert no["reply"] == "I wasn't able to save that voice profile."
    assert await _samples(priya) == [("satellite", "kitchen")]


async def _park_was_that(
    sid: str, name: str, voice: bytes, introducer: int, *, expires_in: float = 60.0,
) -> None:
    """The phone's "By the way, was that <name>?" (third-party intro), as
    maybe_inject_third_party_ask parks it on a chat-mic turn: only
    ``introducer`` may answer it, for ``expires_in`` seconds."""
    import time
    from uuid import UUID

    from domovoi.confirmations import request_confirmation
    from domovoi.handlers.voice_profile import _b64_embedding

    vec = np.frombuffer(await _vec(voice), dtype=np.float32)
    async with SessionLocal() as s:
        await request_confirmation(
            s, UUID(sid), kind="core.third_party_intro_confirm", handler="voice_profile",
            data={
                "name": name, "cluster_centroid_b64": _b64_embedding(vec), "cluster_idx": 0,
                "origin": "phone", "origin_room": ROOM,
                "introducer_person_id": introducer, "expires_at": time.time() + expires_in,
            },
        )
        await s.commit()


@requires_db
@pytest.mark.asyncio
async def test_was_that_x_on_the_phone_adds_to_the_existing_x(db_session, open_gate, whisper) -> None:
    priya = await _person("Priya", satellite=PRIYA_ROOM)
    jordan = await _person("Jordan", phone=STRANGER)
    tid = await _thread()
    async with _client() as c:
        first = await _say(c, tid, whisper, "What time is it?", STRANGER)
        await _park_was_that(first["session_id"], "Priya", PRIYA_PHONE, jordan)
        yes = await _say(c, tid, whisper, "Yes.", STRANGER)
    assert yes["reply"] == "Done — I'll know your voice on the phone now, Priya."
    assert await _people_named("Priya") == 1
    assert await _samples(priya) == [("satellite", "kitchen"), ("phone", ROOM)]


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


@requires_db
@pytest.mark.asyncio
async def test_was_that_x_answered_by_x_on_the_phone_is_never_xs_own(
    db_session, open_gate, whisper,
) -> None:
    """Round 7 final R7F-VOICECHAT-1: Priya introduces "Priya" and answers
    yes herself. The buffered voice (a stranger's) goes in as a claim with
    no claimant, never as one claimed by Priya, which would count as her
    own voice."""
    priya = await _person("Priya", phone=PRIYA_PHONE)
    tid = await _thread()
    async with _client() as c:
        first = await _say(c, tid, whisper, "What time is it?", PRIYA_PHONE)
        await _park_was_that(first["session_id"], "Priya", STRANGER, priya)
        yes = await _say(c, tid, whisper, "Yes.", PRIYA_PHONE)
    assert yes["reply"] == "Done — I'll know your voice on the phone now, Priya."
    assert await _claim_marks(priya) == [(False, None), (True, None)]


@requires_db
@pytest.mark.asyncio
async def test_was_that_x_on_the_phone_takes_only_the_introducers_yes(
    db_session, open_gate, whisper,
) -> None:
    """R7-VOICE-5: a yes from a voice that is not the introducer's saves
    nothing."""
    from domovoi.handlers.voice_profile import _NOT_INTRODUCER_TEXT

    priya = await _person("Priya", satellite=PRIYA_ROOM)
    jordan = await _person("Jordan", phone=PRIYA_PHONE)
    tid = await _thread()
    async with _client() as c:
        first = await _say(c, tid, whisper, "What time is it?", STRANGER)
        await _park_was_that(first["session_id"], "Priya", STRANGER, jordan)
        yes = await _say(c, tid, whisper, "Yes.", STRANGER)
    assert yes["reply"] == _NOT_INTRODUCER_TEXT
    assert await _samples(priya) == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_was_that_x_on_the_phone_expires(db_session, open_gate, whisper) -> None:
    """R7-VOICE-5: the introducer's yes after the question's time saves
    nothing."""
    from domovoi.handlers.voice_profile import _INTRO_EXPIRED_TEXT

    priya = await _person("Priya", satellite=PRIYA_ROOM)
    jordan = await _person("Jordan", phone=STRANGER)
    tid = await _thread()
    async with _client() as c:
        first = await _say(c, tid, whisper, "What time is it?", STRANGER)
        await _park_was_that(first["session_id"], "Priya", PRIYA_PHONE, jordan, expires_in=-1)
        yes = await _say(c, tid, whisper, "Yes.", STRANGER)
    assert yes["reply"] == _INTRO_EXPIRED_TEXT
    assert await _samples(priya) == [("satellite", "kitchen")]


@requires_db
@pytest.mark.asyncio
async def test_was_that_x_on_the_phone_never_guesses_between_two(db_session, open_gate, whisper) -> None:
    await _person("Alex", satellite=PRIYA_ROOM)
    await _person("Alex", satellite=STRANGER)
    jordan = await _person("Jordan", phone=JORDAN)
    tid = await _thread()
    async with _client() as c:
        first = await _say(c, tid, whisper, "What time is it?", JORDAN)
        await _park_was_that(first["session_id"], "Alex", PRIYA_PHONE, jordan)
        yes = await _say(c, tid, whisper, "Yes.", JORDAN)
    assert yes["reply"].startswith("There's more than one Alex")
    assert await _people_named("Alex") == 2
    async with SessionLocal() as s:
        assert (await s.execute(
            text("SELECT count(*) FROM voice_profiles WHERE source = 'phone' AND person_id <> :j"),
            {"j": jordan},
        )).scalar_one() == 0


# ─── V026 ─────────────────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_v026_applies_again_cleanly_and_files_old_phone_rows_as_phone(db_session) -> None:
    from sqlalchemy.exc import IntegrityError

    from domovoi.db.session import engine

    sql = (
        Path(phone_voice.__file__).parent / "db" / "migrations" / "V026__phone_voice_samples.sql"
    ).read_text(encoding="utf-8")
    statements = [
        st for st in sql.split(";")
        if any(ln.strip() and not ln.strip().startswith("--") for ln in st.splitlines())
    ]
    assert len(statements) == 3
    pid = await _person("Priya")
    async with SessionLocal() as s:
        for room in ("kitchen", "phone-android-1a2b", "phone_room", "phonebooth"):
            # As a phone's "my name is" wrote them before V026 — and two
            # satellite rooms whose names only start like a phone's.
            await s.execute(
                text(
                    "INSERT INTO voice_profiles (person_id, embedding, model, room_id) "
                    "VALUES (:p, :e, 'eres2net-vox-v1', :r)"
                ),
                {"p": pid, "e": await _vec(PRIYA_ROOM), "r": room},
            )
        await s.commit()
    for _ in range(2):
        async with engine.begin() as conn:
            for st in statements:
                await conn.exec_driver_sql(st)
    assert await _samples(pid) == [
        ("satellite", "kitchen"), ("phone", "phone-android-1a2b"),
        ("satellite", "phone_room"), ("satellite", "phonebooth"),
    ]
    async with SessionLocal() as s:
        with pytest.raises(IntegrityError):
            await s.execute(
                text(
                    "INSERT INTO voice_profiles (person_id, embedding, model, source) "
                    "VALUES (:p, :e, 'eres2net-vox-v1', 'tablet')"
                ),
                {"p": pid, "e": await _vec(PRIYA_ROOM)},
            )


# ─── The People page's listing ────────────────────────────────────────────


@requires_db
def test_the_profiles_listing_says_which_set_and_an_admin_deletes_a_phone_sample() -> None:
    import asyncio

    from domovoi.db.session import engine
    from web.backend.main import app as web_app

    async def _seed() -> int:
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE people RESTART IDENTITY CASCADE"))
            pid = int((await conn.execute(
                text("INSERT INTO people (name) VALUES ('Priya') RETURNING id"),
            )).scalar_one())
            for room, source in (("kitchen", "satellite"), ("phone-android-1a2b", "phone")):
                await conn.execute(
                    text(
                        "INSERT INTO voice_profiles (person_id, embedding, model, room_id, source) "
                        "VALUES (:p, :e, 'eres2net-vox-v1', :r, :s)"
                    ),
                    {"p": pid, "e": b"\0" * 1024, "r": room, "s": source},
                )
            return pid

    pid = asyncio.run(_seed())
    with TestClient(web_app) as c:
        listed = c.get(f"/api/people/{pid}/profiles")
        assert listed.status_code == 200, listed.text
        by_source = {row["source"]: row for row in listed.json()}
        assert set(by_source) == {"satellite", "phone"}
        assert by_source["phone"]["room_id"] == "phone-android-1a2b"
        assert "embedding" not in by_source["phone"]
        gone = c.delete(
            f"/api/people/{pid}/profiles/{by_source['phone']['id']}",
            headers={"X-Requested-With": "test"},
        )
        assert gone.status_code == 204, gone.text
        assert [row["source"] for row in c.get(f"/api/people/{pid}/profiles").json()] == ["satellite"]
