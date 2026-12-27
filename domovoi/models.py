from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field


# A spoken turn. Whisper's longest plausible utterance is a few hundred
# characters and a room id is a slug, so these bounds are far above
# anything a real client sends — they exist so a body that is not a turn
# at all is rejected by the model instead of being carried into the
# router, the LLM prompt and the intents_log. The transport-level cap on
# the whole body is in domovoi/transport_guard.py (CORE-7).
MAX_TRANSCRIPT_CHARS = 4096
MAX_ROOM_ID_CHARS = 120
# How many keys one config push may carry. The satellite schema has a
# few dozen editable fields and the core's has a few hundred; nobody
# edits more than a screenful at a time.
MAX_CONFIG_CHANGES = 500

# What a wake-word phrase may contain. A phrase is words a person says
# out loud — letters, digits, spaces, and the punctuation that shows up
# inside a spoken name ("hey, jarvis", "o'brien", "wake-up"). Nothing
# else, because the phrase is handed to the operator's configured
# training command (wake_word_train_command), and a value that can carry
# quotes or shell metacharacters into that is not a phrase.
WAKE_PHRASE_PATTERN = r"^[A-Za-z0-9 ,.'-]+$"
MAX_WAKE_PHRASE_CHARS = 120

# A phone's turns are logged under ``phone-<device id>`` like any room
# (the chat mic, domovoi/phone_voice.py; the drop-in socket names its
# caller the same way). Such an id is never a satellite's room: nothing
# may resolve it to a room's music player or speak into it.
PHONE_ROOM_PREFIX = "phone-"

# ``Response.matched_path`` of a typed chat turn no fast tier took
# (``Context.fast_paths_only``): never recorded, the chat's model answers it.
DEFERRED_PATH = "deferred"


def is_phone_room(room_id: str | None) -> bool:
    """Whether ``room_id`` names a phone rather than a satellite's room."""
    return bool(room_id) and str(room_id).startswith(PHONE_ROOM_PREFIX)


class Intent(BaseModel):
    transcript: str = Field(..., max_length=MAX_TRANSCRIPT_CHARS)
    room_id: str | None = Field(default=None, max_length=MAX_ROOM_ID_CHARS)
    session_id: UUID | None = None
    synthesize: bool = False   # if true, /v1/intent returns audio/wav bytes


class Context(BaseModel):
    room_id: str | None = None
    # The satellite that heard this turn (a room may hold several); None for
    # a turn no satellite heard.
    satellite_id: str | None = None
    session_id: UUID | None = None
    online: bool = True
    bot_name: str = "Domovoi"
    # VoiceProfileHandler fills these in during the pre-router pass
    # (see ``streaming.StreamSession._process_utterance``). Handlers can
    # personalize responses with ``person_id``; the router stamps both
    # into ``intents_log`` for the audit trail. ``embedding_bytes`` is
    # the raw float32 vector for the current utterance, kept as bytes
    # so pydantic can carry it without arbitrary_types_allowed and so
    # it round-trips trivially into voice_profiles.embedding (BYTEA).
    # VoiceProfileHandler decodes via numpy.frombuffer when enrolling.
    person_id: int | None = None
    presence_tier: str | None = None  # "low" | "medium" | "high"
    embedding_bytes: bytes | None = None
    # The people this voice was too close to tell apart (the identifier's
    # "ambiguous", best first), so ``person_id`` is None although the voice
    # is someone known. Empty otherwise. "Who am I" reads it to say when
    # the two share a name (handlers/voice_profile.py).
    voice_candidates: list[int] = Field(default_factory=list)
    # How voice ID scored this utterance (``voice_identifier.OUTCOME_*``),
    # None when no voice was heard (a typed request). With ``person_id``
    # None it tells "nobody matched" from "the voice was never scored"
    # (too short, no embedding, timed out): a reply to the second must not
    # say the speaker is unknown (``voice_identifier.unheard_text``).
    voice_outcome: str | None = None
    # How much speech the utterance held, as the voice embedder measured it
    # (``IdentificationResult.speech_seconds``); None when unknown. The
    # introduction adds it up until it has heard enough of a new voice
    # (handlers/voice_profile.py).
    voice_speech_sec: float | None = None
    # What opened the mic for this utterance: "wake_word", "barge_in",
    # "followup", or "push_to_talk" (None on non-satellite paths like
    # /v1/intent). Stamped from the `utterance_start` frame and persisted to
    # conversation_log, because without it a turn's ORIGIN is invisible after
    # the fact — and "was this a real wake word or the satellite barging in
    # on its own TTS?" is the first question worth asking about a turn that
    # looks wrong. Reconstructing it from timestamps is guesswork.
    trigger: str | None = None
    # Most recent WiFi self-report from the originating Pi (rx_mbits,
    # tx_mbits, ssid). The streaming layer stamps it from
    # ``app.state.wifi_status[room_id]`` before routing so WifiHandler's
    # diagnostic path can speak without another round-trip. Empty dict
    # when the Pi hasn't pushed a status yet (first 60 s after connect).
    wifi_status: dict[str, Any] = Field(default_factory=dict)
    # Most recent output-volume self-report (0-100) from the originating
    # Pi's hardware mixer, stamped from ``app.state.satellite_volume[room_id]``
    # before routing. MusicHandler reads it to compute relative "turn it
    # up / down" bumps against the satellite's real level. None when the Pi
    # hasn't reported one yet.
    satellite_volume: int | None = None
    # Set while a call from a model that isn't on this computer runs
    # (domovoi/model_place.py): a handler holds back what it may not touch.
    model_call_remote: bool = False
    # The voice this room's satellite reports speaking in (voices
    # registry), stamped from ``app.state.satellite_voice[room_id]``. None
    # when the Pi hasn't reported a voice → the registry default is used.
    # VoiceHandler reads it to answer "what voice are you using".
    voice: str | None = None
    # FastAPI app reference for handlers that need to fan out
    # asynchronous announcements after the original response cycle has
    # ended (e.g. library enricher → "done!" announcement when the
    # worker finishes ~13 min later). The streaming layer stamps it;
    # background workers look up ``app.state.active_sessions[room_id]``
    # at announcement time so a Pi reconnect / disconnect across the
    # async boundary is handled cleanly. None when called via direct
    # /v1/intent (no streaming context).
    app: Any = None
    # The turn's stage stopwatch (domovoi.turn_timings.TurnTimings) on a
    # voice turn from a satellite; None everywhere else. The streaming
    # layer fills in speech-to-text and voice identification before
    # routing; router._persist_turn writes those with the turn's
    # intents_log row and leaves the row id on it, so the stages after
    # routing can be added to the same row once the reply is playing.
    # Typed Any (like `app`) so pydantic carries the object as-is: model_copy
    # is shallow, and every copy the router makes must share this one.
    timings: Any = None
    # A satellite's turn's pending conversation_log row
    # (domovoi.turn_history.HistoryEntry), written when its transcript
    # existed; router._persist_turn fills in that row instead of inserting
    # another. None everywhere else. Typed Any and shared across the
    # router's shallow copies, like `timings`.
    history_entry: Any = None
    # ``async (text) -> bool`` that speaks a short line on the satellite
    # right away, as the start of this turn's reply, while a slow stage is
    # still running ("One moment." while a model is slow to answer). Said
    # at most once per turn; the reply's own audio follows in the same
    # response. The streaming layer stamps it on a voice turn; None
    # everywhere else (the line is simply not said). Called through
    # domovoi/interim.py, which holds the rules every such line follows.
    speak_interim: Any = None
    # When routing of this voice turn began (time.monotonic()): no interim
    # line is said before the turn is interim.INTERIM_AFTER_SEC old. None
    # when unknown; the wait is then counted from where it starts.
    turn_started: float | None = None
    # What ``speak_interim`` actually said this turn, in order (the
    # interim line). The room's history lists everything a room says,
    # so the turn's conversation_log row carries these before the reply
    # (router.heard_text; S2-16). Shared across the router's shallow copies.
    interim_said: list[str] = Field(default_factory=list)
    # Whether the caller can speak a Q&A answer while it is being written.
    # The streaming layer sets it on a voice turn: route() then hands back
    # the answer as a stream (Response.qa_stream) instead of waiting for the
    # model's whole reply. False everywhere else (/v1/intent), which gets
    # the whole reply as before.
    stream_qa: bool = False
    # Whether whoever made this turn can answer a question back on the
    # same session. A spoken turn and /v1/intent can; the dashboard's play
    # box (main._admin_route_intent) cannot — it shows the reply text and
    # never sends a second turn, so a handler must not park a question
    # ("did you mean X?") for it and should do its best without asking.
    answerable: bool = True
    # A long capture (domovoi/overheard.py: 20 s / 60 words and more, or
    # cut off at the satellite's recording cap): no follow-up question is
    # offered ("Want me to check that online?", a memory to save). The
    # streaming layer sets it, with ``answerable=False``; False everywhere
    # else.
    long_capture: bool = False
    # A capture cut off at the recording cap after 20 s (overheard.py),
    # routed as the command at its start or as a question: the tool model
    # is not asked — an action must come from a fast path said first, not
    # from whatever the TV said after it. False everywhere else.
    capped_capture: bool = False
    # The command at the START of such a capture (overheard.COMMAND; 1.5.0,
    # noisy rooms, domovoi/loud_room.py): a fast path that only reads is
    # answered after "It's loud in here. I heard: ..."; one that would
    # change the house is asked about first ("Should I ...?") and runs
    # only on a yes. False everywhere else.
    loud_command: bool = False
    # The room is in a live drop-in (or was when this capture opened):
    # what the mic heard may hold the other room's voice, played on this
    # room's speaker. No follow-up listen, no voice learning, no
    # introduction; "stop" / "hang up" end the call first
    # (router._route_turn). The streaming layer sets it; False elsewhere.
    in_call: bool = False
    # The audio came from a microphone in another room than ``room_id``
    # (another device heard best, domovoi/wake_claims.py): who spoke is
    # still recognized, but no voice print is made or changed from it.
    far_mic: bool = False
    # This device's microphone was muted mid-command and another one finished
    # hearing it: nothing that opens a live microphone here may start.
    mic_muted: bool = False
    # "phone" for a push-to-talk turn from the app's chat mic
    # (domovoi/phone_voice.py); None for a satellite, /v1/intent and the
    # dashboard. A phone is its own device (owner decisions 2026-10-08):
    # media asked for by voice plays ON the phone (Response.device_actions),
    # timers and reminders go house-wide as if set with no room
    # (``satellite_room_id``), and a satellite's own settings (Wi-Fi, its
    # voice) are refused politely (Handler.satellite_only). It is also what
    # lets a turn add to a person's PHONE voice samples (V026,
    # handlers/voice_profile.py ``phone_chat_mic``). A future "phone as a
    # satellite" mode must NOT set it: that mode may not create or extend
    # phone profiles (owner decision 2026-10-12).
    device_kind: str | None = None
    # What the phone's own player is doing, as the app reported it with the
    # turn: {"title", "artist", "kind", "playing"} — any key may be missing.
    # Read by "what's playing" on a phone turn. Empty everywhere else.
    device_player: dict[str, Any] = Field(default_factory=dict)
    # Set on the copy of a turn's context that acts on ANOTHER room — "play
    # jazz in the garage" said in the dining room runs the play with
    # room_id "garage" (domovoi/handlers/music_rooms.py): the room, or the
    # phone, the person spoke in. A "did you mean …?" asked there remembers
    # the garage, so the answer plays there too. None on every other turn.
    asked_from_room: str | None = None
    # Set on the context of a play for several rooms at once ("shuffle
    # jazz everywhere", "play jazz upstairs"): the place as words a
    # read_place() reads again ("everywhere", "in upstairs"). A "did you
    # mean …?" asked on the way remembers it, so the "yes" plays for that
    # place too, not in the speaking room alone (INT-68, cycle 2). None on
    # every other turn.
    shared_place: str | None = None
    # The home-server chat a phone's chat-mic turn was said in
    # (domovoi/phone_voice.py), so "print it" there means that chat's draft
    # (handlers/printing.py, documents plan D4). None everywhere else.
    chat_thread_id: int | None = None
    # A TYPED chat turn (the text turn, domovoi/phone_voice.py): route()
    # takes only its fast tiers (a parked choice or confirmation, a fast
    # path) and never asks a model. When none takes the turn it stops
    # right after the fast paths and answers with ``matched_path``
    # :data:`DEFERRED_PATH` and no text, recording nothing, and the chat's
    # own model answers it (domovoi/typed_chat.py). False everywhere else.
    fast_paths_only: bool = False
    # The turn's room and session are only what the caller wrote in the
    # request body (POST /v1/intent), not proven by a satellite's own
    # connection, the phone's device key or the server's own button: such
    # a turn never answers a question parked by a handler that is about
    # who is speaking or a room's microphone (router.VOICE_BOUND_HANDLERS:
    # "forget me"'s yes, an introduction, a drop-in invitation; round 7
    # R7-VOICE-2). False everywhere else.
    caller_named_session: bool = False
    # Handlers whose fast paths this turn must not take (a typed turn: the
    # chat's own, domovoi/typed_chat.py); the turn goes on as if the path
    # hadn't matched. Empty everywhere else.
    skip_handlers: tuple[str, ...] = ()
    # The client has no player of its own (the dashboard's typed chat): a
    # media handler that would hand the phone a play records nothing of it
    # (no listening history, no "last played"). False everywhere else.
    no_player: bool = False
    # A phone turn from a device an admin marked as a shared screen (the
    # kitchen tablet; chat_access.Viewer.shared_screen, from its key): no
    # person filter and no place words in a photo search (R7-MEDIA-3).
    # Presentational, like the mark itself. False everywhere else.
    shared_screen: bool = False
    # The turn's words as said (or typed), before normalization: set by
    # route() from the Intent. The fast paths match the lowercased form;
    # a handler that says words back (the intercom's announcement) takes
    # their casing from here. None outside a routed turn.
    said: str | None = None
    # Whether the server proved, for THIS turn, that the asker holds a live
    # admin sign-in (N1, owner 2026-11-25). Set True in one place only, the
    # dashboard's play box (main._admin_route_intent), from
    # ``admin_auth.request_is_proven_admin(request)`` on that request: a
    # live Bearer session ("ok"), never the cookie alone, never "no admin
    # set up yet". (A dashboard chat, which builds no Context, asks the same
    # check per message: web/backend/api/chat.py _help_turn; 1.5.0's phone
    # admin grant sets this field on its own server path.)
    # Checked per turn and never cached, so a sign-in that
    # ended is a member from the next turn on. Never set by a voice turn
    # (a satellite, room mode, the phone chat mic — even one voice ID says
    # is the owner), /v1/intent, Friend Houses mail, timers or any
    # background work. It is not a field of Intent or any request body:
    # nothing a client sends can set it.
    #
    # WORDS ONLY: it picks the admin wording of an answer (the exact steps,
    # off_answers.turn_on_line), never whether anything may be done. Every
    # admin action keeps its own endpoint gate.
    proven_admin: bool = False
    # A typed turn from a GUEST (``admin_auth.request_is_guest`` on the
    # chat's hop: no household credential at all). Routines refuse it
    # (handlers/routines.py: the household runs routines). False for every
    # voice turn (house_facts.voice_turn_is_guest) and everywhere else.
    guest: bool = False
    # Set on the copy of a turn's context that routes the rest of a reply to
    # a parked question (Response.then_route; router._answer_choice): what
    # was actually said, and the question's own reply ("Thanks, Alex.").
    # The router routes only the rest; the turn's rows record the whole of
    # what was said, and the reply with the question's part in front. None
    # on every other turn.
    answered_first: tuple[str, str] | None = None

    @property
    def from_phone(self) -> bool:
        """This turn came from the app's chat mic, not a room."""
        return self.device_kind == "phone"

    @property
    def satellite_room_id(self) -> str | None:
        """The room whose satellite took this turn — None for a phone turn,
        which the handlers that keep things per room (timers, reminders)
        then treat as a turn with no room: house-wide."""
        return None if self.from_phone else self.room_id


class Response(BaseModel):
    text: str
    # A fixed line of the house's own that has to say a wake word (nothing
    # outside, stored or model-written left unfiltered in it): not filtered.
    own_words: bool = False
    # Parts of ``text`` that are fixed lines of the house's own and may name
    # it; everything around them is still filtered.
    own_lines: list[str] = Field(default_factory=list)
    session_id: UUID | None = None
    matched_handler: str | None = None
    # OPEN enum (design §6.4): core stamps fast / fast_offline / llm /
    # llm_offline / qa / error / confirmation / auto_search /
    # volatile_offer / chat; plugins may register more. Validated
    # app-side against domovoi.registered_values ("matched_path") in
    # router._persist_turn — not by a closed Literal, and no DB CHECK.
    matched_path: str | None = None
    online: bool = True
    data: dict[str, Any] = Field(default_factory=dict)
    # Music coordination — emitted as out-of-band control frames to the Pi
    # *after* response_end. "start" with a stream URL → Pi spawns its music
    # subprocess. "stop" → Pi kills it. None → no change to current state.
    music_action: Literal["start", "stop"] | None = None
    music_stream_url: str | None = None
    # Intercom fan-out — the streaming layer reads these after sending
    # the response to the requesting Pi and synthesizes ``announce_text``
    # into each listed room's WebSocket. ``announce_to_rooms = []`` means
    # no fan-out; populated by IntercomHandler with the resolved target
    # room list.
    announce_to_rooms: list[str] = Field(default_factory=list)
    announce_text: str | None = None
    # Follow-up signal — when set, the streaming layer adds an
    # ``expect_followup`` flag to the response_end frame, which tells
    # the Pi to skip its wake-word gate and capture the user's answer
    # immediately. Set by handlers that explicitly ask a question
    # ("did I get that right?", "what should I play?") and want the
    # response to count as a turn without "Hey Jarvis" friction.
    # Skipped when the response was interrupted — the bot's question
    # got cut off, so the user wasn't given a chance to answer it.
    expect_followup: bool = False
    # What this turn is remembered as in the conversation's context (the
    # chat model's history), when that must differ from ``text``: an answer
    # that quotes words from outside the house (a friend house's shared
    # list items) is remembered with a stand-in, so those words never
    # become the model's own (audit R6 FH-15). None: the text itself.
    history_text: str | None = None
    # The reply reads out words from outside the house (a friend house's
    # message or shared list, a friend app's text). A phone or typed chat
    # turn marks its reply row so (stats.outside_text, with history_text
    # beside it): the person sees the words, the chat model's history gets
    # the stand-in or a placeholder (web/backend/api/chat.py, R7-FH-1).
    outside_text: bool = False
    # Pi-side action to trigger after the response audio drains. The
    # streaming layer copies this into the response_end frame; the
    # satellite executes the action once playback has fully drained
    # so the spoken response ("OK, reconnecting now.") finishes before
    # any side-effect (e.g. WiFi reassociate, which briefly drops the
    # WS). Currently the only value is "reassociate_wifi" set by
    # WifiHandler — but the field is open-ended so future Pi-local
    # actions can reuse the same plumbing.
    pi_action: Literal["reassociate_wifi", "set_voice"] | None = None
    # Argument for ``pi_action`` when it needs one. For "set_voice" this is
    # the new voice name the satellite should persist (~/.domovoi/voice) and
    # re-report. Copied into the response_end frame alongside ``pi_action``.
    pi_action_arg: str | None = None
    # Per-response TTS voice override (a voice name from the registry). When
    # set, the streaming layer synthesizes THIS turn in that voice instead
    # of the room's current voice — used by VoiceHandler to sample a voice
    # ("here's how Ryan sounds") or to speak the switch confirmation in the
    # newly-selected voice before the satellite has re-reported it.
    voice_override: str | None = None
    # Master output volume (0-100) to apply on the originating satellite.
    # The streaming layer sends a ``set_volume`` frame *before* response_start
    # so the spoken confirmation itself plays at the new level. It drives the
    # Pi's hardware output gain (the ALSA ``PCM`` control on the XVF3800),
    # which scales BOTH the TTS playback and music — the single master
    # volume. Set by MusicHandler's volume commands.
    satellite_volume: int | None = None
    # Two-way drop-in (Feature 4). DropInHandler sets these; the streaming
    # layer acts on them AFTER the originating turn (mirroring announce_to_rooms)
    # because it — not the handler — owns the live StreamSession pairing and
    # the raw-PCM relay. "request": this room wants to drop in on ``dropin_room``
    # (streaming opens the call in auto mode, or prompts the target in confirm
    # mode). "accept": the target answered yes (from handle_confirmation);
    # ``dropin_room`` is the initiator to pair with. "end": tear down this
    # room's active call. ``dropin_peer_label`` is the spoken room name for
    # prompts. The relay audio itself never routes — it bypasses the router
    # and _persist_turn entirely; only the initiation/accept/hang-up turns are
    # logged (by the router) plus one dropin_calls audit row per call.
    # "call_person" (1.6.0 calls, domovoi/calls.py): this room rings a
    # person's phones; ``call_person`` carries who and which phones
    # ({"person_id", "name", "devices", "kids_room", "room_label",
    # "caller_person_id"}), as the handler checked them.
    dropin_action: Literal["request", "accept", "end", "call_person"] | None = None
    dropin_room: str | None = None
    dropin_peer_label: str | None = None
    # "accept" only: the ask the yes answered. Nothing else is connected.
    dropin_ask_id: str | None = None
    # The asking room was already a kids' room when it asked by voice: it
    # may still call out (kids_room.pairing_refusal ``voice_from``).
    dropin_from_kids_room: bool = False
    # The hang-up mark of both rooms when a drop-in was asked for
    # (dropin_common.hang_up_counts): a hang-up after it opens nothing.
    dropin_hang_ups: dict[str, int] | None = None
    call_person: dict[str, Any] | None = None
    # A Q&A answer still being written (domovoi.spoken_answer.StreamedQA),
    # handed to a caller that asked for one (Context.stream_qa). ``text`` is
    # empty until the caller has spoken it and called its ``finish``, which
    # records the turn and returns the final response. Never serialized.
    qa_stream: Any = Field(default=None, exclude=True)
    # Why the thing asked for did NOT happen, for a caller that is not a
    # person listening: ``text`` says it to the room ("I couldn't reach the
    # music player."), this says it to code. "unreachable" (the room's
    # music player didn't answer), "not_playing" (it answered, but nothing
    # was playing to act on), "no_speakers" (no room has a player yet).
    # The dashboard's and the app's room controls go through
    # main.admin_music_action, which answers non-2xx on it — before
    # 2026-10-01 a pause MPD never got answered 200, and both clients took
    # the room for paused. A voice turn says ``text`` as it always did.
    # Never serialized.
    failure: str | None = Field(default=None, exclude=True)
    # A reply to a parked question that also asked for something ("yes,
    # wrong song though. Play X" to "was that you, X?"): the question's
    # handler answered its part (``text``, may be empty) and puts the rest
    # here; the router routes it in the same turn as if said alone and
    # speaks its reply after ``text`` (router._answer_choice). Set only by a
    # handle_choice_reply. Never serialized.
    then_route: str | None = Field(default=None, exclude=True)
    # This start replaced the room's queue with something new (a song, a
    # playlist, a book, a plugin's stream), as against next / previous /
    # resume, which carry on the queue the room already had. A barge-in
    # over the reply undoes only a replacing start (TURN-18, streaming.py
    # `_undo_music_start`). Never serialized.
    replaced_queue: bool = Field(default=False, exclude=True)
    # What the phone itself should do for a phone turn (Context.from_phone):
    # the media a satellite would have played in its room, played on the
    # phone with the app's own player, and the transport and volume
    # commands for that player. Each is a dict with a "type" — "play"
    # (with "items", a list of {"kind", "id", "title", "artist", "album"}),
    # "pause", "resume", "stop", "next", "previous", or "volume" (with
    # "change": "up" | "down" | "set" and, for "set", "percent"). Empty on
    # every other turn; the phone endpoint hands them to the app as-is.
    device_actions: list[dict[str, Any]] = Field(default_factory=list)


class ConnectivityState(BaseModel):
    online: bool
    last_checked_at: datetime | None = None
    last_online_at: datetime | None = None
    target: str
    # The household's internet answer (INTERNET_ACCESS): "" = not answered.
    policy: Literal["", "always", "sometimes", "never"] = ""
    # Why `online` says what it says: the last dial reached the target
    # (connected), it didn't (offline), or the answer is "never" and the
    # probe doesn't dial at all (turned_off).
    reason: Literal["connected", "offline", "turned_off"] = "connected"


class HandlerInfo(BaseModel):
    name: str
    requires_network: Literal["no", "degraded", "yes"]
    tool_schema: dict[str, Any]
    fast_path_count: int
    # Registry metadata (design §4.2/§12): dispatch band, origin
    # ("core" or the plugin slug), and the registered display metadata
    # web filters / the Android tone map render from. `name` stays the
    # stable identifier that lands in intents_log.matched_handler.
    priority_band: int
    origin: str = "core"
    display: dict[str, Any] = Field(default_factory=dict)
    # What a person can say to use it: Handler.example_phrases, else the
    # "Example: '...'" clause of a plugin's tool description
    # (handlers/base.py example_phrases_of) — what the web manual page,
    # Home's hint and "what can you do" render from (design §12).
    example_phrases: list[str] = Field(default_factory=list)
    # Whether chat mode offers it as a tool (Handler.chat_exposed). A
    # plugin's is its manifest's [[handlers]] chat_exposed, which the
    # loader cross-checks against its code (contracts.py): LC-13, F-P014
    # read the tool schema with no way to tell.
    chat_exposed: bool = False
