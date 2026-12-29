"""Phone turns in a chat — the chat mic (``POST /v1/phone/voice``) and
typed house commands (``POST /v1/phone/text``).

The Android chat screen has a mic button that opens a hold-to-talk view
(android ``ui/screens/chat/VoiceView.kt``): press and hold records, release
sends. The recording comes here and is answered the way a satellite turn
is — speech-to-text, voice identification, the same router, text-to-speech
— and both turns are written into the chat thread the phone is looking at
(``chat_messages`` with ``source = 'voice'``, V025), so spoken and typed
messages scroll together.

A phone is NOT a satellite (the same rule as the drop-in socket,
domovoi/phone_dropin.py): nothing here registers in
``app.state.active_sessions``, so no room's Pi is evicted, no wake-word
routing or music player is involved, and a phone id can never be taken
for a room. Turns are logged under ``phone-<device id>`` (intents_log,
conversation_log) like any room. The phone is its own device
(``Context.device_kind == "phone"``): media asked for plays on the phone
(``Response.device_actions``, handed to the app as ``actions``), timers and
reminders go house-wide, and a satellite's own settings are refused.

THE WAKE PHRASE. A satellite's transcript starts after its wake word, so
the router never sees one. People say it into a push-to-talk phone anyway
("Hey Domovoi, play suicide boys"), and a leading "hey domovoit," (as
speech-to-text spells it) keeps every start-anchored fast path from
matching: the turn went to the tool model with the name buried in it,
and on 2026-10-12 "play Suicide Boys" from a phone played a random song.
:func:`strip_wake_phrase` takes it off before routing; the chat thread
keeps what was said.

FOLLOW-UPS. Pending confirmations and parked choices live in the routing
session, and the session is kept per phone AND chat thread (process
memory, like a satellite's, which a reconnect also starts afresh): a
question Domovoi asks ("did you mean …?") is answered by the next press in
that thread — "yes" resumes it, as a satellite's follow-up capture would.

REQUEST (multipart/form-data):

  audio       the recording: 16 kHz mono PCM16 little-endian, raw (what
              the drop-in socket streams) or as a WAV file of that format;
              at most :data:`MAX_CLIP_SEC` seconds
  phone_id    the app's device id (``Prefs.deviceId``; the devices tier's
              id shape)
  thread_id   the chat thread the two messages go into
  player      optional JSON: what the phone's own player is doing,
              {"title", "artist", "kind", "playing"} — for "what's playing"
  speak       optional, "true" (default) or "false": "false" when the phone
              speaks the reply itself (its own voice pick, downloaded): no
              text-to-speech here, and ``audio`` comes back null

RESPONSE (200, JSON): see :func:`run_phone_turn`.

TYPED TURNS (``POST /v1/phone/text``, 1.5.0). The same turn without
speech-to-text or text-to-speech (:func:`run_phone_text_turn`; one routing
function, :func:`_route_phone_turn`, serves both): the web's typed send
hands it a house command, so typed chat does what the mic does. Same
session per phone and thread (a question asked by voice can be answered
typed, and back), same thread checks and refusals. Credited to the person
the caller's device KEY belongs to (no voice to identify); ``trigger``
``typed``, so it never adds a voice sample. The reply row is
``source = 'typed'``, ``stats.model_role = 'action'``; the typed row is
the web's (``user_message_id``), and the reply is written only while
that row has none, so nothing is written twice. A satellite's own setting
and a play for a player the client doesn't have get fixed lines
(:data:`CHAT_ROOM_SETTING_TEXT`, :data:`CHAT_NO_PLAYER_TEXT`).
Every typed turn is fast paths only (domovoi/typed_chat.py; round 7
R7-CHAT-2/3): only the router's fast tiers, never a model, never the
chat's own handlers ("forget me" among them), whatever the caller asks;
the router enforces it for any ``trigger == "typed"`` turn. A turn none
takes comes back ``handled: false`` with nothing written, and the web's
own chat model answers it (``Context.fast_paths_only``). A keyless
caller, typed or by voice, speaks only in its thread's own session
(``chat-<thread_id>``; a typed one must name it so), never a named
phone's. Announcements to other rooms are paced per device and
house-wide (:data:`TYPED_ANNOUNCE_LIMITER`).

AUTHENTICATION. The device tier with no pre-setup grace
(``admin_auth.require_device_after_setup``), as the drop-in socket: the
household ``X-Device-Token`` or an admin Bearer, and 501 before an admin
exists. The app reaches it through the web backend's
``POST /api/chat/threads/{thread_id}/voice`` on the server it is paired
with, which forwards the caller's token.
"""

from __future__ import annotations

import asyncio
import base64
import difflib
import io
import json
import logging
import re
import struct
import time
import wave
from collections import OrderedDict
from typing import Any
from uuid import UUID

from sqlalchemy import text

from domovoi import llm_endpoint
from domovoi import chat_access, held_announcements, typed_chat
from domovoi.admin_auth import SlidingWindowLimiter
from domovoi.chat_titles import first_words_title
from domovoi.clients.tts import get_tts_client
from domovoi.clients.whisper import (
    FULL_WINDOW_SEC,
    SHORT_WINDOW_SEC,
    SttUnavailableError,
    can_decode_full_window,
    for_turn as stt_for_turn,
    get_whisper_client,
    transcribe_full_window,
    transcribe_with_window,
)
from domovoi import stt_denoise
from domovoi.config import settings
from domovoi.db.session import session_scope
from domovoi.handlers.base import SATELLITE_SETTING_TEXT
from domovoi.models import DEFERRED_PATH, PHONE_ROOM_PREFIX, Context, Intent, Response
from domovoi.voice_identifier import OUTCOME_ERROR, speaker_is_confident
from domovoi.log_privacy import said

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
BYTES_PER_SEC = SAMPLE_RATE * 2
#: The longest recording one turn takes (the app stops recording here).
MAX_CLIP_SEC = 30
MAX_CLIP_BYTES = MAX_CLIP_SEC * BYTES_PER_SEC
#: Anything shorter is a tap, not speech: not transcribed, nothing written.
MIN_CLIP_SEC = 0.3
#: The devices tier's id shape (web/backend/api/devices.py _DEVICE_ID_RE).
PHONE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,63}\Z")
#: chat_threads.id is a BIGINT: anything past it is no thread at all.
MAX_THREAD_ID = 2**63 - 1
MAX_PLAYER_CHARS = 2048
_PLAYER_KEYS = ("title", "artist", "kind", "playing")

#: Said (and stored on the reply row) when the turn itself failed.
TURN_FAILED_TEXT = (
    "Domovoi couldn't answer that. Try again; if it keeps happening, an "
    "admin can find the reason in the server log."
)


class PhoneTurnRefused(Exception):
    """The turn was refused before anything was written; ``status`` and
    ``detail`` become the HTTP answer, ``code`` is for the app."""

    def __init__(self, status: int, detail: str, code: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code


# ─── Inputs ───────────────────────────────────────────────────────────────


def phone_room(phone_id: str) -> str:
    """The room id a phone's turns are logged under."""
    return phone_id if phone_id.startswith(PHONE_ROOM_PREFIX) else PHONE_ROOM_PREFIX + phone_id


def valid_phone_id(raw: str | None) -> str:
    ident = (raw or "").strip()
    if not PHONE_ID_RE.match(ident):
        raise PhoneTurnRefused(422, "phone_id is not a device id", "bad_phone_id")
    return ident


def pcm_from_upload(data: bytes) -> bytes:
    """The recording as 16 kHz mono PCM16: raw bytes as they came, or a
    WAV of exactly that format unwrapped. Anything else, or anything
    longer than :data:`MAX_CLIP_SEC`, is refused."""
    if data[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(data)) as w:
                if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SAMPLE_RATE):
                    raise PhoneTurnRefused(
                        415, "audio must be 16 kHz mono 16-bit PCM", "bad_audio_format",
                    )
                pcm = w.readframes(w.getnframes())
        except (wave.Error, EOFError, RuntimeError, ValueError, OSError, struct.error) as e:
            # RuntimeError: the wave module's own answer to a chunk whose
            # size runs past the end of the file.
            raise PhoneTurnRefused(400, "audio is not a readable WAV file", "bad_audio") from e
    else:
        pcm = data
    if len(pcm) % 2:
        pcm = pcm[:-1]
    if len(pcm) > MAX_CLIP_BYTES:
        raise PhoneTurnRefused(
            413, f"a voice turn is at most {MAX_CLIP_SEC} seconds", "clip_too_long",
        )
    return pcm


def parse_player(raw: str | None) -> dict[str, Any]:
    """The phone player's state the app sent along, reduced to the keys
    a handler reads; anything unreadable is simply nothing."""
    if not raw or len(raw) > MAX_PLAYER_CHARS:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(doc, dict):
        return {}
    out: dict[str, Any] = {}
    for key in _PLAYER_KEYS:
        value = doc.get(key)
        if key == "playing":
            if isinstance(value, bool):
                out[key] = value
        elif isinstance(value, str) and value.strip():
            out[key] = value.strip()[:300]
    return out


# ─── The wake phrase ──────────────────────────────────────────────────────

#: What may part a wake phrase from the request: spaces and punctuation,
#: dashes and an ellipsis included ("Hey Domovoi… play jazz").
_WAKE_SEP = r"\s,.!?;:\-…—–"
#: Punctuation proper: what must follow a name said WITHOUT a greeting, so
#: "Max, turn it up" loses its "Max," but "Max out the volume" is a request.
_WAKE_PUNCT = ",.!?;:-…—–"
#: A hesitation, then the greeting the name is said with ("hey", "ok").
_WAKE_HEAD_RE = re.compile(
    rf"[{_WAKE_SEP}]*(?:(?:um|uh|oh)[{_WAKE_SEP}]+)?(?:(?P<greet>hey|hi|hello|ok|okay)\b[{_WAKE_SEP}]*)?",
    re.IGNORECASE,
)
#: One word and whatever separates it from the next.
_WAKE_WORD_RE = re.compile(rf"(?P<word>[a-z]+)(?P<sep>[{_WAKE_SEP}]*)", re.IGNORECASE)
#: The names the wake phrase is said with; the household's own name for the
#: assistant (``settings.bot_name``) joins them.
_WAKE_NAMES = ("domovoi", "domo")
#: Names this long or longer may be heard approximately; a shorter one
#: ("Domo", a short household name such as "Max") counts only as said:
#: "dome" and "demo" are words of their own ("OK, dome light on").
_WAKE_FUZZY_MIN_LEN = 5
#: How close a heard word must sound to a name (difflib's ratio) after a
#: greeting: "domavoy" is 0.71 from "domovoi", "damuvoi" 0.71, "dominic" 0.57.
_WAKE_NEAR = 0.7
#: Without a greeting only a near-exact one counts ("domovoit", 0.93): a bare
#: word that merely starts like it may be the request itself.
_WAKE_NEAR_ALONE = 0.8


def _wake_names() -> tuple[str, ...]:
    own = re.sub(r"[^a-z]", "", (settings.bot_name or "").lower())
    return _WAKE_NAMES + ((own,) if len(own) >= 3 and own not in _WAKE_NAMES else ())


def _sounds_like_the_name(heard: str, *, greeted: bool) -> bool:
    heard = heard.lower()
    for name in _wake_names():
        if heard == name:
            return True
        if len(name) < _WAKE_FUZZY_MIN_LEN:
            continue
        # Speech-to-text keeps the first sound, give or take a d/t.
        if heard[0] != name[0] and {heard[0], name[0]} != {"d", "t"}:
            continue
        near = _WAKE_NEAR if greeted else _WAKE_NEAR_ALONE
        if difflib.SequenceMatcher(None, heard, name).ratio() >= near:
            return True
    return False


def _name_ends(said: str, word: re.Match[str], *, greeted: bool) -> bool:
    """Whether the name heard ends where ``word`` does: nothing glued to it
    ("Domovoi's playlist" is a request about Domovoi), and, said without a
    greeting, punctuation after it ("Max, turn it up", not "Max out …")."""
    after = said[word.end("word"):word.end("word") + 1]
    if after and (after.isalnum() or after in "'’"):
        return False
    return greeted or any(ch in _WAKE_PUNCT for ch in word.group("sep"))


def _strip_one_wake_phrase(said: str) -> str | None:
    """``said`` after one leading wake phrase, or None when it has none."""
    head = _WAKE_HEAD_RE.match(said)
    greeted = bool(head and head.group("greet"))
    at = head.end() if head else 0
    first = _WAKE_WORD_RE.match(said, at)
    if first is None:
        return None
    # The name heard as two words ("doma voy", "domo voi"): only a space
    # between them, a short second word, and no longer than the name
    # itself would be heard ("domovoi play" is the name and a request).
    second = _WAKE_WORD_RE.match(said, first.end())
    if (
        second is not None
        and first.group("sep")
        and first.group("sep").strip(" -") == ""
        and len(second.group("word")) <= 4
        and len(first.group("word")) + len(second.group("word")) <= len("domovoi") + 2
        and _sounds_like_the_name(first.group("word") + second.group("word"), greeted=greeted)
        and _name_ends(said, second, greeted=greeted)
    ):
        return said[second.end():]
    if _sounds_like_the_name(first.group("word"), greeted=greeted) and _name_ends(
        said, first, greeted=greeted,
    ):
        return said[first.end():]
    return None


def strip_wake_phrase(transcript: str) -> str:
    """``transcript`` without a leading wake phrase — "Hey Domovoit, play
    Suicide Boys." → "play Suicide Boys." — so the router reads a phone turn
    the way it reads a satellite's (see THE WAKE PHRASE above).

    Fuzzy, as speech-to-text spells the name: a greeting (hey / hi / hello /
    ok / okay) and a word that sounds like Domovoi ("Domovoit", "Domavoy",
    "doma voy"), or is "Domo" or the household's own name for the assistant
    (a short name only as said); or, without a greeting, a near-exact name
    with punctuation after it ("Domovoi, …"). Never a name with something
    glued to it ("Domovoi's playlist"). Said twice, both go. A transcript
    that is nothing BUT the wake phrase comes back as it was (there is no
    request to route instead)."""
    rest = transcript
    for _ in range(2):
        after = _strip_one_wake_phrase(rest)
        if after is None:
            break
        rest = after
    if rest is transcript or not any(ch.isalnum() for ch in rest):
        return transcript
    return rest.strip()


# ─── Sessions: one per phone and thread ───────────────────────────────────

_SESSIONS: "OrderedDict[tuple[str, int], UUID]" = OrderedDict()
_SESSIONS_CAP = 512
#: Phones with a turn in progress. A second press while the first is still
#: being answered is refused (409) rather than queued behind it.
_BUSY: set[str] = set()
#: Fan-outs (intercom announcements) still running after the reply.
_BACKGROUND: set[asyncio.Task[Any]] = set()


def session_for(room: str, thread_id: int) -> UUID | None:
    return _SESSIONS.get((room, thread_id))


def remember_session(room: str, thread_id: int, session_id: UUID | None) -> None:
    if session_id is None:
        return
    key = (room, thread_id)
    _SESSIONS[key] = session_id
    _SESSIONS.move_to_end(key)
    while len(_SESSIONS) > _SESSIONS_CAP:
        _SESSIONS.popitem(last=False)


def reset_for_tests() -> None:
    _SESSIONS.clear()
    _BUSY.clear()
    TYPED_ANNOUNCE_LIMITER.reset()
    TYPED_ANNOUNCE_HOUSE_LIMITER.reset()


# ─── Who spoke ────────────────────────────────────────────────────────────


async def _identify(pcm: bytes, room: str) -> Any:
    """Who spoke — matching only, against each person's PHONE samples
    when they have any, else their satellite samples
    (``samples="phone"``, V026). No ``room_id`` goes to the identifier,
    and a phone match never learns anyway: a phone never feeds the passive
    learning (``_learn_room``: after a run of confident matches it saves
    the clip as that person's sample for the "room"). A phone id is
    self-asserted and changes with every reinstall, so each would add a
    sample. Phone samples are added only on purpose: "my name is …" said
    here, then "yes" (handlers/voice_profile.py)."""
    from domovoi.voice_identifier import PHONE_SAMPLES, identify

    try:
        return await identify(pcm, room_id=None, samples=PHONE_SAMPLES)
    except Exception as e:  # noqa: BLE001 — best-effort, as on a satellite
        log.warning("phone voice: voice identification failed: %s", e)
        return None


def _speaker_score(ident: Any) -> float | None:
    """The score stored with the message: the match's when someone was
    named, the best near miss otherwise, nothing for an opted-out voice."""
    if ident is None or getattr(ident, "denylisted", False):
        return None
    score = getattr(ident, "best_similarity", None)
    if score is None:
        return None
    return max(-1.0, min(1.0, round(float(score), 4)))


# ─── Speech to text ───────────────────────────────────────────────────────


async def _transcribe(pcm: bytes, stages: dict[str, int]) -> str:
    """Whisper on the whole recording, with the satellite's second hearing:
    a short-window transcript headed for the tool model is decoded again on
    the 30 s path first (``StreamSession._wants_second_hearing``)."""
    from domovoi.router import (
        goes_to_the_tool_model,
        is_question_about_the_world,
        is_request_for_a_story,
    )

    try:
        # One engine for both hearings of this turn (a Mac whose speech
        # service shares the graphics chip: clients.whisper.for_turn).
        whisper = stt_for_turn(get_whisper_client())
    except SttUnavailableError as e:
        log.warning("phone voice: speech recognition is unavailable: %s", e)
        raise PhoneTurnRefused(
            503,
            "Speech recognition isn't running on this Domovoi. An admin can "
            "check the Whisper settings on the dashboard.",
            "stt_unavailable",
        ) from e
    t0 = time.perf_counter()
    # The noise-cleanup experiment (domovoi/stt_denoise.py), off by
    # default: what Whisper hears, never what voice ID or the history keep.
    pcm = await stt_denoise.for_stt(pcm)
    heard, window = await transcribe_with_window(whisper, pcm)
    heard = (heard or "").strip()
    # Decided on the request as it will be routed: a leading "hey Domovoi"
    # would send every turn to the tool model, and so to a second hearing.
    request = strip_wake_phrase(heard)
    if (
        window == SHORT_WINDOW_SEC
        and settings.whisper_short_window_recheck
        and can_decode_full_window(whisper)
        and goes_to_the_tool_model(request)
        and not is_question_about_the_world(request)
        and not is_request_for_a_story(request)
    ):
        try:
            again, _ = await transcribe_full_window(whisper, pcm)
            if any(ch.isalnum() for ch in again or ""):
                heard = again.strip()
                window = FULL_WINDOW_SEC
        except Exception as e:  # noqa: BLE001 — the first hearing stands
            log.warning("phone voice: the second hearing failed: %s", e)
    stages["stt_ms"] = int((time.perf_counter() - t0) * 1000)
    if window is not None:
        stages["stt_window_s"] = int(window)
    return heard


# ─── The reply's audio ────────────────────────────────────────────────────


async def _synthesize(response: Response) -> bytes | None:
    """The reply as WAV, in the household's default voice (or the voice a
    sample asked for). None when there is nothing to say or TTS failed:
    the reply still stands as text."""
    if not (response.text or "").strip():
        return None
    from domovoi.streaming import resolve_voice

    try:
        engine, voice = await resolve_voice(getattr(response, "voice_override", None))
        wav = await get_tts_client().synthesize(response.text, engine=engine, voice=voice)
    except Exception as e:  # noqa: BLE001
        log.warning("phone voice: text-to-speech failed: %s", e)
        return None
    return wav or None


# ─── After the reply: what reaches other rooms ────────────────────────────


#: Announcements a household credential can send into every room (round 7
#: R7-CHAT-6): typed chat, the chat mic and the dashboard's announce
#: (``POST /v1/admin/announce``, which the web's per-room and announce-all
#: routes use). At most this many a minute from one device (a keyless
#: caller: its address), checked with the house's before either counts, and this
#: many a minute in the whole house, so a lost phone or a script with the
#: household token can't loop announcements into every room, and one
#: device can't spend the whole house's share. A person announcing dinner
#: never comes near either. Satellites' own spoken intercom is not counted.
TYPED_ANNOUNCE_PER_DEVICE = 3
TYPED_ANNOUNCE_PER_HOUSE = 10
TYPED_ANNOUNCE_WINDOW_SEC = 60.0
TYPED_ANNOUNCE_LIMITER = SlidingWindowLimiter(
    max_per_window=TYPED_ANNOUNCE_PER_DEVICE, window_sec=TYPED_ANNOUNCE_WINDOW_SEC,
)
TYPED_ANNOUNCE_HOUSE_LIMITER = SlidingWindowLimiter(
    max_per_window=TYPED_ANNOUNCE_PER_HOUSE, window_sec=TYPED_ANNOUNCE_WINDOW_SEC,
)
#: The reply to an announcement over the pace: nothing was sent.
CHAT_ANNOUNCE_PACE_TEXT = (
    "That's a lot of announcements in a minute, so I didn't send this one. "
    "Try again in a minute."
)


def _announces(response: Response) -> bool:
    """The turn would play an announcement in other rooms (:func:`_fan_out`)."""
    return bool(getattr(response, "announce_to_rooms", None) and getattr(response, "announce_text", None))


def announce_pace_allowed(source: str) -> bool:
    """One more announcement from ``source`` fits the pace: the device's own
    share and the house's. Both are checked before either is counted, so a
    refusal by one spends nothing of the other; counted when it fits."""
    if not (TYPED_ANNOUNCE_LIMITER.has_room(source) and TYPED_ANNOUNCE_HOUSE_LIMITER.has_room("house")):
        return False
    TYPED_ANNOUNCE_LIMITER.allow(source)
    TYPED_ANNOUNCE_HOUSE_LIMITER.allow("house")
    return True


def _pace_source(device_id: str | None, room: str, caller_addr: str | None = None) -> str:
    """A phone turn's announcement source: its device (as an HTTP caller's
    key names it, :func:`announce_source`), else the caller's address (a
    keyless caller could otherwise get a fresh share per chat it opens),
    else its routing room."""
    if device_id:
        return f"device:{device_id}"
    if caller_addr:
        return f"addr:{caller_addr}"
    return f"room:{room}"


def _over_announce_pace(
    response: Response | None, device_id: str | None, room: str, caller_addr: str | None = None,
) -> bool:
    """The turn would announce into other rooms and is over the pace."""
    return response is not None and _announces(response) and not announce_pace_allowed(
        _pace_source(device_id, room, caller_addr))


async def announce_source(request: Any) -> str:
    """Who an HTTP announcement counts against: the device its key proves,
    else the caller's address (``admin_auth.request_source``, which takes
    the web's forwarded address for a dashboard hop)."""
    from domovoi.admin_auth import request_source

    try:
        async with session_scope() as s:
            found = await chat_access.device_for_key(s, chat_access.presented_device_key(request))
    except Exception:  # noqa: BLE001 — the address still counts
        found = None
    if found is not None:
        return f"device:{found[0]}"
    return f"addr:{request_source(request)}"


def _fan_out(app: Any, response: Response, room: str, thread_id: int | None = None) -> None:
    """Intercom ("tell the kitchen dinner's ready") works from a phone as
    from any room: the announcement goes to each target room's satellite,
    in the background so the phone hears its confirmation at once."""
    rooms = list(getattr(response, "announce_to_rooms", None) or [])
    message = getattr(response, "announce_text", None)
    if not rooms or not message:
        return
    sessions = getattr(getattr(app, "state", None), "active_sessions", None) or {}

    async def _announce(target: Any, target_room: str) -> None:
        from domovoi.friend_houses.messages import say_saved

        try:
            # Said in other rooms: without a wake word one of them listens for.
            await target.announce(
                await say_saved(message) or ".", kind="user",
                origin=held_announcements.Origin("chat", ask_room=room, thread_id=thread_id))
        except Exception as e:  # noqa: BLE001
            log.warning("phone voice: intercom from %s to %s failed: %s", room, target_room, e)

    for target_room in rooms:
        target = sessions.get(target_room)
        if target is None:
            continue
        task = asyncio.create_task(_announce(target, target_room))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)


# ─── The chat thread ──────────────────────────────────────────────────────

#: Whether user row ``:u`` of thread ``:t`` already has its reply.
ANSWERED_SQL = typed_chat.ANSWERED_SQL

_ROW_COLUMNS = (
    "id, role, content, images, model, error, created_at, stats, device_id, "
    "source, speaker_person_id, speaker_confidence, "
    "(SELECT name FROM devices d WHERE d.device_id = chat_messages.device_id) AS device_name, "
    "(SELECT name FROM people p WHERE p.id = chat_messages.speaker_person_id) AS speaker_name"
)


def message_dict(row: Any) -> dict[str, Any]:
    """A chat_messages row as the chat API reads it out (the web's
    ``_msg_dict``, plus the voice columns)."""
    d = dict(row)
    created = d.get("created_at")
    if created is not None and hasattr(created, "isoformat"):
        d["created_at"] = created.isoformat()
    if isinstance(d.get("stats"), str):
        d["stats"] = json.loads(d["stats"])
    score = d.get("speaker_confidence")
    if score is not None:
        d["speaker_confidence"] = round(float(score), 4)
    d["speaker_confident"] = (
        d.get("speaker_person_id") is not None and speaker_is_confident(d.get("speaker_confidence"))
    )
    return d


async def _thread_exists(thread_id: int) -> bool:
    """Whether the thread is still there (after a save failed: was it
    deleted meanwhile?). No caller's view: the turn was checked first."""
    async with session_scope() as s:
        return (await chat_access.load_thread(s, thread_id)) is not None


async def _check_thread(thread_id: int, viewer: chat_access.Viewer) -> None:
    """The caller may write into the thread (chat_access.thread_for), or
    the turn is refused before anything is heard: 404 for a thread it
    can't see (the same answer as a missing one), 403 when it may only
    read it."""
    async with session_scope() as s:
        _, refusal = await chat_access.check_thread(
            s, thread_id, viewer, chat_access.Action.WRITE, lock=False,
        )
    if refusal is None:
        return
    if refusal.status == 404:
        raise PhoneTurnRefused(404, "thread not found", "thread_not_found")
    raise PhoneTurnRefused(refusal.status, refusal.detail, refusal.code)


async def _write_turn(
    *,
    thread_id: int,
    device_id: str | None,
    transcript: str,
    reply: str,
    speaker_person_id: int | None,
    speaker_confidence: float | None,
    model: str | None,
    error: str | None,
    stats: dict[str, Any],
    source: str = "voice",
    user_row_id: int | None = None,
) -> list[dict[str, Any]]:
    """Both turns into the thread, as the typed send writes them (and the
    thread titled by its first message), then ``chat_changed`` so open
    dashboards and apps re-read it. ``source``: ``'voice'`` (the chat
    mic) or ``'typed'`` (the text turn). ``user_row_id``: the person's row
    is already in the thread (the web's typed send wrote it, and
    :func:`run_phone_text_turn` checked it): only the reply is written,
    and the thread was titled then.

    The speaker is re-read in the insert itself: the turn may have deleted
    them ("forget me"), or an admin may have while it was answered, and the
    person id voice identification gave before routing would then break
    the foreign key and lose both rows. A speaker who is gone is stored as
    nobody, with no score."""
    from sqlalchemy.exc import IntegrityError

    try:
        async with session_scope() as s:
            if user_row_id is not None:
                # The person's row, locked until the reply is in: a second
                # writer for it (the web's own line after a hop it gave up
                # on) waits, then finds the reply and writes nothing.
                user = (
                    await s.execute(
                        text(
                            f"SELECT {_ROW_COLUMNS} FROM chat_messages "
                            "WHERE id = :u AND thread_id = :t AND role = 'user' FOR UPDATE"
                        ),
                        {"u": user_row_id, "t": thread_id},
                    )
                ).mappings().first()
                if user is None:
                    # Gone (the chat was deleted while the turn was answered),
                    # or never this thread's.
                    raise PhoneTurnRefused(404, "message not found in this chat", "message_not_found")
            else:
                user = await _insert_user_row(s, thread_id=thread_id, transcript=transcript,
                                              device_id=device_id, source=source,
                                              speaker_person_id=speaker_person_id,
                                              speaker_confidence=speaker_confidence)
            # One reply per person's row: written only while it has none.
            assistant = (
                await s.execute(
                    text(
                        f"""
                        INSERT INTO chat_messages
                            (thread_id, role, content, model, error, stats, source)
                        SELECT :t, 'assistant', :c, :m, :e, CAST(:st AS JSONB), :src
                         WHERE NOT ({ANSWERED_SQL})
                        RETURNING {_ROW_COLUMNS}
                        """
                    ),
                    {
                        "t": thread_id, "c": reply, "m": model, "e": error,
                        "st": json.dumps(stats), "src": source, "u": user["id"],
                    },
                )
            ).mappings().first()
            if assistant is None:
                raise PhoneTurnRefused(409, "this message already has a reply", "already_answered")
            if user_row_id is None:
                # A chat whose first words were SPOKEN is a voice-made chat:
                # it stays on the device that started it (V133, owner: only
                # text chats follow). A chat the person typed or attached
                # something in first keeps following.
                unfollow = (
                    ", follow_person_id = CASE WHEN owner_device_id = :dev AND NOT EXISTS "
                    "(SELECT 1 FROM chat_messages m WHERE m.thread_id = :t AND m.id < :u) "
                    "THEN NULL ELSE follow_person_id END"
                    if source == "voice" and await chat_access.has_follow_columns(s) else ""
                )
                await s.execute(
                    text(
                        f"""
                        UPDATE chat_threads
                           SET updated_at = now(),
                               title = COALESCE(title, :c){unfollow}
                         WHERE id = :t
                        """
                    ),
                    # The first five words, as a typed first message is titled
                    # (domovoi/chat_titles.py); the web's title job may then
                    # write a better one.
                    {"t": thread_id, "c": first_words_title(transcript)}
                    | ({"dev": device_id, "u": user["id"]} if unfollow else {}),
                )
            else:
                await s.execute(text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"),
                                {"t": thread_id})
            await s.execute(text("SELECT pg_notify('chat_changed', 'message')"))
    except IntegrityError as e:
        if not await _thread_exists(thread_id):
            # The thread was deleted while the turn was being answered.
            raise PhoneTurnRefused(404, "thread not found", "thread_not_found") from e
        log.error("phone turn: the turn into thread %s could not be saved: %s", thread_id, e)
        raise PhoneTurnRefused(
            500, "Domovoi answered, but couldn't save the turn into this chat.", "save_failed",
        ) from e
    return [message_dict(user), message_dict(assistant)]


async def _insert_user_row(
    s: Any, *, thread_id: int, transcript: str, device_id: str | None, source: str,
    speaker_person_id: int | None, speaker_confidence: float | None,
) -> Any:
    """The person's row. The speaker is re-read in the insert itself (see
    :func:`_write_turn`)."""
    return (
        await s.execute(
            text(
                f"""
                INSERT INTO chat_messages
                    (thread_id, role, content, device_id, source,
                     speaker_person_id, speaker_confidence)
                VALUES (
                    :t, 'user', :c, :dev, :src,
                    (SELECT p.id FROM people p WHERE p.id = CAST(:sp AS BIGINT)),
                    CASE
                        WHEN CAST(:sp AS BIGINT) IS NOT NULL AND NOT EXISTS (
                            SELECT 1 FROM people p WHERE p.id = CAST(:sp AS BIGINT)
                        ) THEN NULL
                        ELSE CAST(:sc AS REAL)
                    END
                )
                RETURNING {_ROW_COLUMNS}
                """
            ),
            {
                # The device its key resolved to (chat_access), never the
                # self-asserted phone_id.
                "t": thread_id, "c": transcript, "dev": device_id, "src": source,
                "sp": speaker_person_id, "sc": speaker_confidence,
            },
        )
    ).mappings().first()




async def recent_requests(session: Any, ctx: Context, window_sec: float) -> list[tuple[str, float]]:
    """``(text, epoch)`` of the person's own recent messages in the chat a
    phone turn was said in (``ctx.chat_thread_id``, set only here after the
    thread was checked), newest first, within ``window_sec``: USER rows from
    this phone (a keyless typed caller's: those with no device), never a
    reply. For the intercom's
    "announce that" (handlers/intercom.py)."""
    if ctx.chat_thread_id is None or not str(ctx.room_id or "").startswith(PHONE_ROOM_PREFIX):
        return []
    device = str(ctx.room_id)[len(PHONE_ROOM_PREFIX):]
    # This phone's own rows; a keyless typed caller (the web names it
    # "chat-<thread>") has rows with no device, and only those are its.
    keyless = device.startswith(KEYLESS_PHONE_PREFIX)
    rows = (
        await session.execute(
            text(
                "SELECT content, EXTRACT(EPOCH FROM created_at) FROM chat_messages "
                "WHERE thread_id = :t AND role = 'user' "
                + ("AND device_id IS NULL " if keyless else "AND device_id = :d ")
                + "AND created_at > now() - make_interval(secs => :w) ORDER BY id DESC LIMIT 10"
            ),
            {"t": int(ctx.chat_thread_id), "w": float(window_sec), **({} if keyless else {"d": device})},
        )
    ).all()
    return [(str(r[0] or ""), float(r[1] or 0)) for r in rows]


async def recent_thread_questions(session: Any, ctx: Context, window_sec: float, limit: int) -> list[str]:
    """The latest ``limit`` user messages of the chat a phone turn was said
    in (``ctx.chat_thread_id``, set only here after the thread was checked),
    newest first, within ``window_sec``; never a reply. Only to find who
    "them" is in "let them know …" (handlers/shared/person_referent.py);
    nothing read here is said or stored."""
    if ctx.chat_thread_id is None:
        return []
    rows = (
        await session.execute(
            text(
                "SELECT content FROM chat_messages WHERE thread_id = :t AND role = 'user' "
                "AND created_at >= now() - make_interval(secs => :w) ORDER BY id DESC LIMIT :n"
            ),
            {"t": int(ctx.chat_thread_id), "w": float(window_sec), "n": int(limit)},
        )
    ).all()
    return [str(r[0] or "") for r in rows]


# ─── The turn ─────────────────────────────────────────────────────────────

#: The phone id the web's typed chat names a keyless caller's session with
#: ("chat-<thread id>"): no device is ever named so.
KEYLESS_PHONE_PREFIX = "chat-"

#: The longest typed message the text turn routes.
MAX_TEXT_CHARS = 2000

#: The text turn's fixed replies, written as the reply (never a model's):
#: what typed chat can't do yet, said plainly, with where it can be done.
CHAT_CANT_TEXT = "I can't do that from chat yet."
CHAT_ROOM_SETTING_TEXT = (
    CHAT_CANT_TEXT + " It's a setting on the room's speaker, so say it in that room."
)
CHAT_NO_PLAYER_TEXT = (
    CHAT_CANT_TEXT + " This chat has no music player of its own: name a room, "
    "like \"play jazz in the kitchen\", or say it to a room."
)


def _not_heard(reason: str, room: str) -> dict[str, Any]:
    return {
        "heard": False,
        "reason": reason,
        "transcript": "",
        "reply": "",
        "audio": None,
        "speaker": None,
        "expect_followup": False,
        "actions": [],
        "matched_handler": None,
        "matched_path": None,
        "session_id": None,
        "room_id": room,
        "messages": [],
        "error": None,
    }


def _check_thread_id(thread_id: int) -> None:
    if not 1 <= int(thread_id) <= MAX_THREAD_ID:
        raise PhoneTurnRefused(404, "thread not found", "thread_not_found")


#: The one refusal for a phone_id the caller may not use (round 7
#: R7-CHAT-3): the same whatever the id is, so it says nothing about
#: which ids hold a device key.
NOT_THIS_PHONE_DETAIL = "phone_id isn't this caller's"


async def _check_caller(
    thread_id: int, phone_id: str, viewer: chat_access.Viewer, *, typed: bool = False,
) -> None:
    """The caller may write into the thread, and a phone with a key speaks
    as itself only (``phone_id`` names the routing session, phone-<id>).
    A keyless caller has no device to speak as (round 7 R7-CHAT-3): its
    session is its chat's own, ``chat-<thread_id>``, never a named phone's,
    keyed or not. A typed one must name it so (what the web sends); a voice
    one (a 1.4.x app sends its own id) is routed there whatever it names
    (:func:`run_phone_turn`). One refusal, :data:`NOT_THIS_PHONE_DETAIL`."""
    await _check_thread(thread_id, viewer)
    if viewer.device_id is not None:
        if phone_id != viewer.device_id:
            raise PhoneTurnRefused(403, NOT_THIS_PHONE_DETAIL, "not_this_phone")
        return
    if typed and phone_id != f"{KEYLESS_PHONE_PREFIX}{int(thread_id)}":
        raise PhoneTurnRefused(403, NOT_THIS_PHONE_DETAIL, "not_this_phone")


async def _route_phone_turn(
    app: Any,
    *,
    room: str,
    thread_id: int,
    request: str,
    player: dict[str, Any],
    person_id: int | None,
    trigger: str,
    stages: dict[str, int],
    fast_paths_only: bool = False,
    skip_handlers: tuple[str, ...] = (),
    no_player: bool = False,
    voice: dict[str, Any] | None = None,
    hooks: Any = None,
    shared_screen: bool = False,
    guest: bool = False,
) -> tuple[Response | None, dict[str, str] | None]:
    """Route one phone turn, voice or typed, through the router satellites
    use, in this phone's session for this thread. ``voice``: the Context
    fields voice identification gave (none for a typed turn); ``hooks``:
    ``await hooks(session, response, ctx)`` in the turn's transaction (the
    voice profile hooks). Returns the response, or None and the error a
    failed turn is recorded with."""
    from domovoi.router import route

    probe = getattr(getattr(app, "state", None), "probe", None)
    session_id = session_for(room, thread_id)
    ctx = Context(
        room_id=room,
        session_id=session_id,
        online=bool(getattr(probe, "online", True)),
        bot_name=settings.bot_name,
        person_id=person_id,
        trigger=trigger,
        app=app,
        device_kind="phone",
        device_player=player,
        chat_thread_id=int(thread_id),
        fast_paths_only=fast_paths_only,
        skip_handlers=tuple(skip_handlers),
        no_player=no_player,
        shared_screen=shared_screen,
        guest=guest,
        **(voice or {}),
    )
    intent = Intent(transcript=request, room_id=room, session_id=session_id)

    response: Response | None = None
    error: dict[str, str] | None = None
    t0 = time.perf_counter()
    try:
        async with session_scope() as s:
            response = await route(intent, ctx, s)
            if hooks is not None:
                await hooks(s, response, ctx)
    except Exception:  # noqa: BLE001 — recorded in the thread, not lost
        log.exception("phone turn: the turn from %s failed", room)
        response = None
        error = {"detail": TURN_FAILED_TEXT, "code": "turn_failed"}
    stages["route_ms"] = int((time.perf_counter() - t0) * 1000)
    if response is not None:
        remember_session(room, thread_id, response.session_id)
    return response, error


def _plugin_of(handler_name: str | None) -> str | None:
    """The slug of the plugin whose handler is ``handler_name``, or None
    for a core handler (or a name not registered)."""
    if not handler_name:
        return None
    from domovoi.handlers import HANDLER_BY_NAME

    slug = getattr(HANDLER_BY_NAME.get(handler_name), "plugin_slug", None)
    return str(slug)[:60] if slug else None


def _turn_stats(
    stages: dict[str, int], started: float, role: str, response: Response | None,
    error: dict[str, str] | None,
) -> dict[str, Any]:
    """The reply row's ``stats``: the stage times, who answered, and whether
    Domovoi asked a question back (the next message in the thread answers
    it, as the next press does). A yes/no question also carries
    ``yes_no``: the web chat shows Yes and No buttons under it
    (domovoi/asking.py)."""
    from domovoi import asking

    stats: dict[str, Any] = {
        **stages,
        "model_role": role,
        "wall_ms": int((time.perf_counter() - started) * 1000),
    }
    if response is not None:
        stats["matched_handler"] = response.matched_handler
        stats["matched_path"] = response.matched_path
        if response.expect_followup:
            stats["expect_followup"] = True
            if asking.asks_yes_no(response.text or ""):
                stats["yes_no"] = True
        # What the chat model is given for this row instead of its words
        # (R7-FH-1): the reply's stand-in, and the mark of words from
        # outside the house (web/backend/api/chat.py, _MODEL_CONTENT_SQL).
        if response.history_text is not None:
            stats["history_text"] = response.history_text[:2000]
        if response.outside_text:
            stats["outside_text"] = True
        elif response.history_text is None:
            slug = _plugin_of(response.matched_handler)
            if slug:
                # A plugin's reply carries whatever the plugin fetched or
                # was sent (a video's title, a station's name): marked, with
                # a stand-in naming only the plugin (R7-FH-1).
                stats["outside_text"] = True
                stats["history_text"] = f"I answered with the {slug} plugin's reply."
    if error is not None:
        stats["error_code"] = error["code"]
    return {k: v for k, v in stats.items() if v is not None}


def _speaker_of(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Who the stored user row names: nobody when the turn forgot them."""
    row = messages[0]
    if row.get("speaker_person_id") is None:
        return None
    return {
        "person_id": row["speaker_person_id"],
        "name": row.get("speaker_name"),
        "confidence": row.get("speaker_confidence"),
        "confident": row["speaker_confident"],
    }


# ─── A spoken turn (the chat mic) ─────────────────────────────────────────


async def run_phone_turn(
    app: Any,
    *,
    phone_id: str,
    thread_id: int,
    audio: bytes,
    player: dict[str, Any] | None = None,
    speak: bool = True,
    viewer: chat_access.Viewer | None = None,
    caller_addr: str | None = None,
) -> dict[str, Any]:
    """Answer one push-to-talk turn. Raises :class:`PhoneTurnRefused` for
    a turn refused before anything was written. ``speak=False``: the phone
    speaks the reply itself, so none is synthesized (``audio`` is null).
    ``caller_addr``: the caller's address, what a keyless caller's
    announcements count against (:func:`_pace_source`).
    Otherwise returns::

        {
          "heard": true,               # false: nothing to answer (no rows)
          "reason": null,              # "too_short" | "blank" when not heard
          "transcript": "what time is it",
          "reply": "It's 9:05.",
          "audio": {"mime": "audio/wav", "b64": "..."} | null,
          "speaker": {"person_id": 3, "name": "Ana", "confidence": 0.86,
                      "confident": true} | null,
          "expect_followup": false,    # Domovoi asked a question
          "actions": [ {"type": "play", "items": [...]}, ... ],
          "matched_handler": "clock", "matched_path": "fast",
          "session_id": "…", "room_id": "phone-android-1a2b",
          "messages": [<user row>, <assistant row>],
          "error": null | {"detail": "…", "code": "turn_failed"}
        }
    """
    phone_id = valid_phone_id(phone_id)
    _check_thread_id(thread_id)
    room = phone_room(phone_id)
    pcm = pcm_from_upload(audio)
    # Who may speak into this chat: chat_access, from the caller's device
    # key (the web forwards it), never from phone_id. ``viewer`` None is
    # a keyless household caller.
    viewer = viewer or chat_access.Viewer()
    await _check_caller(thread_id, phone_id, viewer)
    if viewer.device_id is None:
        # A keyless caller proves no phone, so it speaks in its chat's own
        # session, as a keyless typed turn does (round 7 R7-CHAT-3): never a
        # named phone's, so it can't answer that phone's parked questions.
        room = phone_room(f"{KEYLESS_PHONE_PREFIX}{int(thread_id)}")
    if len(pcm) < MIN_CLIP_SEC * BYTES_PER_SEC:
        return _not_heard("too_short", room)
    if room in _BUSY:
        raise PhoneTurnRefused(
            409, "this phone's last turn is still being answered", "busy",
        )
    # An allowed caller's clip: the models start loading now, if they
    # aren't, beside speech recognition (Memory use, domovoi/smart_memory.py).
    from domovoi import smart_memory

    smart_memory.preload("phone mic")
    _BUSY.add(room)
    try:
        # A voice turn in progress (voice_activity.py): a home-server
        # document job waits between its parts until it ends.
        from domovoi import voice_activity

        async with voice_activity.turn("phone"):
            return await _answer(app, room=room, phone_id=phone_id, thread_id=thread_id,
                                 pcm=pcm, player=player or {}, speak=speak, device_id=viewer.device_id,
                                 shared_screen=viewer.shared_screen, caller_addr=caller_addr)
    finally:
        _BUSY.discard(room)


async def _answer(
    app: Any,
    *,
    room: str,
    phone_id: str,
    thread_id: int,
    pcm: bytes,
    player: dict[str, Any],
    speak: bool = True,
    device_id: str | None = None,
    shared_screen: bool = False,
    caller_addr: str | None = None,
) -> dict[str, Any]:
    from domovoi.streaming import run_voice_profile_hooks

    started = time.perf_counter()
    stages: dict[str, int] = {"audio_ms": int(len(pcm) * 1000 / BYTES_PER_SEC)}
    transcript = await _transcribe(pcm, stages)
    if not any(ch.isalnum() for ch in transcript):
        # A satellite's blank guard: nothing to route, nothing written.
        log.info("phone voice: blank recording from %s (%.1f s)", room, len(pcm) / BYTES_PER_SEC)
        return _not_heard("blank", room)
    # What is routed (and logged as the intent); the thread keeps what was said.
    request = strip_wake_phrase(transcript)

    t0 = time.perf_counter()
    ident = await _identify(pcm, room)
    stages["identify_ms"] = int((time.perf_counter() - t0) * 1000)
    person_id = getattr(ident, "person_id", None)
    embedding = getattr(ident, "embedding", None)

    async def _hooks(s: Any, response: Response, ctx: Context) -> None:
        await run_voice_profile_hooks(
            s, response=response, ctx=ctx, ident=ident, person_id=person_id,
            transcript=request, audio_seconds=len(pcm) / BYTES_PER_SEC,
        )

    response, error = await _route_phone_turn(
        app, room=room, thread_id=thread_id, request=request, player=player,
        person_id=person_id, trigger="push_to_talk", stages=stages, hooks=_hooks,
        shared_screen=shared_screen,
        voice={
            "presence_tier": getattr(ident, "presence_tier", None),
            "embedding_bytes": embedding.astype("float32").tobytes() if embedding is not None else None,
            "voice_candidates": list(getattr(ident, "candidates", ()) or ()),
            "voice_outcome": getattr(ident, "outcome", None) if ident is not None else OUTCOME_ERROR,
        },
    )
    if _over_announce_pace(response, device_id, room, caller_addr):
        # Over the announcement pace (R7-CHAT-6), as typed: nothing reaches
        # the rooms, and the reply says so instead of "Announced".
        log.info("phone voice: %s announcement over the pace; not sent", room)
        response.text = CHAT_ANNOUNCE_PACE_TEXT
        response.announce_to_rooms = []
        response.announce_text = None
        response.expect_followup = False
    reply = response.text if response is not None else ""

    t0 = time.perf_counter()
    # The phone that speaks the reply itself (its own voice pick) asked for
    # no audio: none is rendered, saving the time and the bytes.
    wav = await _synthesize(response) if response is not None and speak else None
    stages["tts_ms"] = int((time.perf_counter() - t0) * 1000)

    actions = list(getattr(response, "device_actions", None) or []) if response is not None else []
    expect_followup = bool(response is not None and response.expect_followup)
    if response is not None:
        _fan_out(app, response, room, thread_id)

    score = _speaker_score(ident)
    stats = _turn_stats(stages, started, "voice", response, error)
    messages = await _write_turn(
        thread_id=thread_id,
        device_id=device_id,
        transcript=transcript,
        reply=reply,
        speaker_person_id=person_id,
        speaker_confidence=score,
        # The Q&A model wrote a "qa" reply; a command's reply is Domovoi's own.
        model=llm_endpoint.model("qa") if response is not None and response.matched_path == "qa" else None,
        error=error["detail"] if error is not None else None,
        stats=stats,
    )
    log.info(
        "phone voice: %s thread=%s heard %r%s -> %s/%s (speaker %s %s) in %d ms",
        room, thread_id, said(transcript),
        f" (routed as {said(request)!r})" if request != transcript else "",
        getattr(response, "matched_handler", None), getattr(response, "matched_path", None),
        person_id, "-" if score is None else f"{score:.3f}", stats["wall_ms"],
    )
    return {
        "heard": True,
        "reason": None,
        "transcript": transcript,
        "reply": reply,
        "audio": (
            {"mime": "audio/wav", "b64": base64.b64encode(wav).decode("ascii")}
            if wav else None
        ),
        "speaker": _speaker_of(messages),
        "expect_followup": expect_followup,
        "actions": actions,
        "matched_handler": getattr(response, "matched_handler", None),
        "matched_path": getattr(response, "matched_path", None),
        "session_id": str(response.session_id) if response is not None and response.session_id else None,
        "room_id": room,
        "messages": messages,
        "error": error,
    }


# ─── A typed turn (POST /v1/phone/text) ───────────────────────────────────


async def _device_person(viewer: chat_access.Viewer) -> int | None:
    """The person the caller's device belongs to (``devices.owner_person_id``)
    — the device its KEY resolved to, never an id the caller names. None
    for a keyless caller, a shared screen (the whole household's), a device
    nobody owns, or a database without the column: the turn is then
    nobody's, as a voice the mic doesn't recognise."""
    if viewer.device_id is None or viewer.shared_screen:
        return None
    async with session_scope() as s:
        if not await chat_access._column_exists(s, "devices", "owner_person_id"):
            return None
        row = (
            await s.execute(
                text(
                    "SELECT p.id FROM devices d JOIN people p ON p.id = d.owner_person_id "
                    "WHERE d.device_id = :d"
                ),
                {"d": viewer.device_id},
            )
        ).first()
    return int(row[0]) if row is not None else None


async def _check_user_row(thread_id: int, user_message_id: int, said_text: str) -> None:
    """The typed row the reply answers: the person's row in this thread,
    saying what is routed, with no reply of its own yet (one reply per row:
    a second turn for it would double-write)."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    f"SELECT m.content, {ANSWERED_SQL} AS answered FROM chat_messages m "
                    "WHERE m.id = :u AND m.thread_id = :t AND m.role = 'user'"
                ),
                {"u": user_message_id, "t": thread_id},
            )
        ).first()
    if row is None or (row[0] or "").strip() != said_text:
        raise PhoneTurnRefused(404, "message not found in this chat", "message_not_found")
    if row[1]:
        raise PhoneTurnRefused(409, "this message already has a reply", "already_answered")


def _room_targeted(response: Response) -> bool:
    """A media reply that acted on a named room ("play jazz in the kitchen":
    handlers/room_commands.py), not on the phone's own player."""
    data = response.data if isinstance(response.data, dict) else {}
    return bool(data.get("room_id") or data.get("room"))


def _typed_reply(
    response: Response, plays_here: bool,
) -> tuple[str, list[dict[str, Any]], dict[str, Any]] | None:
    """The reply a typed turn writes, the actions handed back, and what the
    stats note about it; None when the chat's own model should answer
    instead. A satellite's own setting gets a fixed line. With no player of
    the client's own (``plays_here`` false, the dashboard): a play,
    transport or volume command for the phone's player gets a fixed line
    (and nothing of a play was recorded: ``Context.no_player``); the
    player's other answers ("what's playing", a play that found nothing:
    "play chess with me") are the chat's. A chat must not say it did what
    it can't."""
    text_ = response.text or ""
    actions = list(response.device_actions or [])
    if text_ == SATELLITE_SETTING_TEXT:
        return CHAT_ROOM_SETTING_TEXT, [], {"fixed_reply": "room_setting"}
    if plays_here:
        return text_, actions, {}
    dropped = {"fixed_reply": "no_player", "actions_dropped": [str(a.get("type")) for a in actions]}
    if response.matched_handler in typed_chat.MEDIA_HANDLERS and not _room_targeted(response):
        if actions or response.failure == "not_playing":
            # A play, transport or volume for the phone's player ("can you
            # pause the music?" asks it even with nothing playing there).
            return CHAT_NO_PLAYER_TEXT, [], dropped
        return None
    if actions:
        # Another handler's actions for the phone: nothing plays here either.
        return CHAT_NO_PLAYER_TEXT, [], dropped
    return text_, actions, {}


async def run_phone_text_turn(
    app: Any,
    *,
    phone_id: str,
    thread_id: int,
    text_: str,
    player: dict[str, Any] | None = None,
    viewer: chat_access.Viewer | None = None,
    user_message_id: int | None = None,
    plays_here: bool = False,
    caller_addr: str | None = None,
    guest: bool = False,
) -> dict[str, Any]:
    """Answer one TYPED turn as the chat mic answers a spoken one, without
    speech-to-text or text-to-speech: the same router, phone session per
    thread (so "yes" or "announce that" continues what the last turn
    asked), confirmations, guest and private-chat rules. Credited to the
    person the caller's device belongs to (:func:`_device_person`).

    ``user_message_id``: the typed row already in the thread (the web's
    send wrote it): only the reply is written, and only while that row has
    none. Without it, both rows are written (``source = 'typed'``).
    ``plays_here``: the client plays ``actions`` itself (as the app does
    for the mic); otherwise a play for the phone's player is not played,
    not recorded, and the reply says so (:func:`_typed_reply`).
    Always fast paths only, whatever the caller would like (round 7
    R7-CHAT-2/3; the router enforces it again for ``trigger == "typed"``):
    only the router's fast tiers, a parked question or a fast path (core
    or plugin), never a model, and never the chat's own handlers
    (domovoi/typed_chat.py: help, memory, voice enrolment and "forget me",
    …); a turn none takes is not answered or written (``handled: false``)
    and the caller's own model answers it. A keyless caller's ``phone_id``
    is ``chat-<thread_id>`` (:func:`_check_caller`).

    Returns :func:`run_phone_turn`'s answer without ``audio``, plus
    ``handled``. Raises :class:`PhoneTurnRefused` for a refused turn."""
    phone_id = valid_phone_id(phone_id)
    _check_thread_id(thread_id)
    room = phone_room(phone_id)
    said_text = (text_ or "").strip()
    if len(said_text) > MAX_TEXT_CHARS:
        raise PhoneTurnRefused(413, f"a typed turn is at most {MAX_TEXT_CHARS} characters", "text_too_long")
    viewer = viewer or chat_access.Viewer()
    await _check_caller(thread_id, phone_id, viewer, typed=True)
    if not any(ch.isalnum() for ch in said_text):
        return _not_handled(room, said_text, reason="blank")
    if not typed_chat.eligible(said_text):
        return _not_handled(room, said_text)
    if user_message_id is not None:
        await _check_user_row(thread_id, user_message_id, said_text)
    if room in _BUSY:
        raise PhoneTurnRefused(409, "this phone's last turn is still being answered", "busy")
    _BUSY.add(room)
    try:
        from domovoi import model_slots, voice_activity

        # Typed: its model calls queue behind a spoken turn's, ahead of
        # background work (domovoi/model_slots.py).
        with model_slots.as_priority(model_slots.TYPED):
            async with voice_activity.turn("phone"):
                return await _answer_text(
                    app, room=room, thread_id=thread_id, said_text=said_text, player=player or {},
                    device_id=viewer.device_id, person_id=await _device_person(viewer),
                    user_message_id=user_message_id, plays_here=plays_here, caller_addr=caller_addr,
                    shared_screen=viewer.shared_screen, guest=guest,
                )
    finally:
        _BUSY.discard(room)


def _not_handled(room: str, said_text: str, *, reason: str | None = None,
                 session_id: str | None = None) -> dict[str, Any]:
    """A typed turn the house leaves to the chat: nothing written."""
    out = _not_heard(reason or "", room)
    out.pop("audio", None)
    return {**out, "heard": reason is None, "reason": reason, "transcript": said_text,
            "session_id": session_id, "matched_path": DEFERRED_PATH, "handled": False}


async def _answer_text(
    app: Any,
    *,
    room: str,
    thread_id: int,
    said_text: str,
    player: dict[str, Any],
    device_id: str | None,
    person_id: int | None,
    user_message_id: int | None,
    plays_here: bool,
    shared_screen: bool = False,
    caller_addr: str | None = None,
    guest: bool = False,
) -> dict[str, Any]:
    from domovoi.router import plan_route

    started = time.perf_counter()
    stages: dict[str, int] = {}
    # The chat's own handlers, and a prose-prone one asked a question ("tell
    # everyone ... is what I'd say, right?"), are never this turn's to run.
    skip = typed_chat.skip_handlers(plan_route(said_text), said_text)
    response, error = await _route_phone_turn(
        app, room=room, thread_id=thread_id, request=said_text, player=player,
        person_id=person_id, trigger="typed", stages=stages, fast_paths_only=True,
        skip_handlers=skip, no_player=not plays_here, shared_screen=shared_screen,
        guest=guest,
    )
    session_id = str(response.session_id) if response is not None and response.session_id else None
    shaped = _typed_reply(response, plays_here) if response is not None else ("", [], {})
    if response is not None and (response.matched_path == DEFERRED_PATH or shaped is None):
        # No fast tier took it, or it was the phone player's: the caller's
        # model answers. Nothing written into the chat.
        log.info("phone text: %s thread=%s %r -> the chat answers (%s)", room, thread_id, said(said_text),
                 response.matched_handler or "no fast path")
        return _not_handled(room, said_text, session_id=session_id)

    reply, actions, notes = shaped
    expect_followup = bool(response is not None and response.expect_followup)
    if _over_announce_pace(response, device_id, room, caller_addr):
        # Over the typed announcement pace (R7-CHAT-6): nothing reaches the
        # rooms, and the reply says so instead of "Announced".
        log.info("phone text: %s announcement over the pace; not sent", room)
        reply, actions, notes = CHAT_ANNOUNCE_PACE_TEXT, [], {"fixed_reply": "announce_pace"}
        expect_followup = False
    elif response is not None:
        _fan_out(app, response, room, thread_id)
    stats = {**_turn_stats(stages, started, "action", response, error), **notes}
    messages = await _write_turn(
        thread_id=thread_id,
        device_id=device_id,
        transcript=said_text,
        reply=reply,
        speaker_person_id=None,
        speaker_confidence=None,
        model=None,
        error=error["detail"] if error is not None else None,
        stats=stats,
        source="typed",
        user_row_id=user_message_id,
    )
    log.info(
        "phone text: %s thread=%s %r -> %s/%s (person %s) in %d ms",
        room, thread_id, said(said_text),
        getattr(response, "matched_handler", None), getattr(response, "matched_path", None),
        person_id, stats["wall_ms"],
    )
    return {
        "heard": True, "reason": None, "transcript": said_text, "speaker": None,
        "room_id": room, "session_id": session_id,
        "handled": True,
        "reply": reply,
        "expect_followup": expect_followup,
        "actions": actions,
        "matched_handler": getattr(response, "matched_handler", None),
        "matched_path": getattr(response, "matched_path", None),
        "messages": messages,
        "error": error,
    }
