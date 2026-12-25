# Domovoi Architecture

This document describes how Domovoi is put together: the processes it runs, the
ports they bind, how a voice command travels from a satellite microphone to a
spoken answer, and the registries and invariants that keep the whole thing
predictable. It is written for people working on Domovoi itself or building
plugins against it.

Deeper diagram-first walkthroughs of individual features live in
[`docs/uml/`](uml/):

| Focus | Doc |
|---|---|
| A voice turn end to end | [uml/voice-turn.md](uml/voice-turn.md) |
| The satellite WebSocket protocol | [uml/satellite-protocol.md](uml/satellite-protocol.md) |
| Plugin install / enable / upgrade lifecycle | [uml/plugin-lifecycle.md](uml/plugin-lifecycle.md) |
| Plugin runtime classes (Handler, Worker, SDK) | [uml/plugins-runtime.md](uml/plugins-runtime.md) |
| Library, playlists, MPD, acquisition queue | [uml/media-and-library.md](uml/media-and-library.md) |
| Admin auth: setup, login, gated requests | [uml/auth.md](uml/auth.md) |

Related reading: [API_REFERENCE.md](API_REFERENCE.md) for endpoint details,
[PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md) for the plugin author's view,
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md) for the threat model, and
[SATELLITE_HARDWARE.md](SATELLITE_HARDWARE.md) for the Pi side.

---

## 1. Processes and ports

Domovoi is a small constellation of processes on one home server, plus
satellites (Raspberry Pi boards, spare computers, phones) around the house.
The server is a Linux box, a Windows PC set up with the one-click installer
(the same stack inside a private WSL2 distro), or a native Windows install.
A GPU makes speech-to-text and the AI models faster; none is required.

```mermaid
flowchart LR
    subgraph House["Rooms"]
        SAT1["Satellite Pi<br/>(kitchen)"]
        SAT2["Satellite PC or phone<br/>(office)"]
        BROWSER["Browser /<br/>Android app"]
    end

    subgraph Server["Domovoi server"]
        CORE["Core voice service<br/>domovoi/ — FastAPI<br/>:6370"]
        WEB["Web dashboard backend<br/>web/ — FastAPI<br/>:6369"]
        PG[("Postgres (docker)<br/>host :6432 → 5432<br/>DBs: domovoi, domovoi_test")]
        OLLAMA["Ollama<br/>:11434<br/>chat, tool and<br/>vision models"]
        SEARX["SearXNG<br/>:6888"]
        LETTA["Letta (optional)<br/>host :6283"]
        MPD1["MPD container<br/>domovoi-mpd-kitchen<br/>ctrl 6650+N / http 8050+N"]
        MPD2["MPD container<br/>domovoi-mpd-office<br/>ctrl 6650+M / http 8050+M"]
    end

    SAT1 <-->|"WS /v1/stream/{room_id}<br/>PCM + JSON frames"| CORE
    SAT2 <-->|WS| CORE
    SAT1 -->|"mpg123 pulls<br/>MP3 http stream"| MPD1
    SAT2 --> MPD2
    BROWSER <-->|"HTTP + WS /ws/state"| WEB
    WEB -->|"reads/writes"| PG
    WEB -->|"proxies live-state actions<br/>to /v1/admin/*"| CORE
    CORE --> PG
    CORE --> OLLAMA
    CORE --> SEARX
    CORE -.-> LETTA
    CORE -->|"provisions + controls"| MPD1
    CORE --> MPD2
```

| Process | Port | What it is |
|---|---|---|
| **Core voice service** (`python -m domovoi.main`) | **6370** | FastAPI app. STT → intent routing → handlers → TTS, the satellite WebSocket endpoint, background workers, the plugin runtime, admin endpoints. Whisper (faster-whisper; CUDA when there is an NVIDIA GPU, otherwise the CPU) runs in-process. |
| **Web dashboard** (`python -m web.backend.main`) | **6369** | A separate FastAPI process. Reads the same Postgres directly; anything touching *live* state (connected satellites, now playing) is proxied to core admin endpoints. Serves the no-build React frontend. **Never runs the plugin runtime** (no handlers, workers or SDK): it mounts each enabled plugin's `web` module behind an import guard that lets plugin code reach only `domovoi.webkit` (`web/backend/plugin_host.py`). |
| **Postgres** (docker compose, `domovoi/docker-compose.yml`) | **6432** (host) → 5432 (container) | Databases `domovoi` and `domovoi_test`. The non-default host port lets Domovoi coexist with any Postgres already on 5432. |
| **Per-room MPD** (docker, lazy) | control **6650+N**, http-stream **8050+N** | One MPD daemon per satellite room so queues/volume are independent. Provisioned on first WebSocket connect for an unknown `room_id` by `domovoi/mpd_provisioner.py`; **not** in the compose file. Container `domovoi-mpd-<room>` maps host ports onto in-container 6600/8001. Assignments persist in the `mpd_rooms` table (allocation is `max + 1` from the bases, serialized by a Postgres advisory lock). Each container is labelled `domovoi.mpd-conf=<fingerprint>` with the `mpd.conf` it was made with (the file is mounted at create); one with another fingerprint is made again on the same data volume at the core's start while it isn't playing, else by the playback sweeper after a minute of quiet. |
| **Ollama** | 11434 | Two model slots — see below. |
| **SearXNG** | 6888 (default `SEARXNG_URL`) | Local metasearch for the "want me to check that online?" flows and for chat lookups ([§6](#chat-documents-lookups-and-help)). |
| **Letta** (docker, optional `chat` profile) | **6283** (host) → 8283 | The stateful agent behind spoken chat mode only (§2 step 4). The dashboard's Chat does not use it. It runs only under the `chat` compose profile; `LETTA_BASE_URL` points at it. |

**Two main Ollama models, not one.** `OLLAMA_MODEL` (default `llama3.2:3b`) answers
conversational Q&A — fast and cheap matters. `OLLAMA_TOOL_MODEL` (default
`qwen2.5:14b`) routes tool-call dispatch — schema adherence matters. They are
deliberately separate knobs. A third, `OLLAMA_VISION_MODEL`, answers chat
messages that carry a picture. With AI features off (§2) Ollama is not asked
at all.

Core settings load from environment variables and `domovoi/.env` in the repo
checkout — dashboard edits persist back to that file (see
[§8](#8-configuration)). `~/.domovoi/` on the server
holds runtime artifacts and per-plugin config: rendered greeting sounds, Piper
voice models, wake-word models and clips, plugin installs, data, and `.env`
files, plus the one-time setup code. Each Pi keeps its own config in
`~/.domovoi/`.

---

## 2. The voice turn pipeline

A full sequence diagram is in [uml/voice-turn.md](uml/voice-turn.md); the wire
protocol is in [uml/satellite-protocol.md](uml/satellite-protocol.md). In
prose:

1. **The Pi owns wake.** Wake-word detection (openWakeWord: the
   household's word, `hey_jarvis` or Coders Farm's published "Domovoi";
   custom wake words are trained in-product), VAD, noise gate, and barge-in detection all run on the
   satellite. A new room boots on `hey_jarvis` and, the first time it
   connects, the server pushes it the household's wake word
   (`domovoi/wake_default.py`: "Domovoi" on a new install); rooms that
   already have a word keep it. A room can wake on up to five words (V063,
   `room_wake_words.slugs`), capped by what the device says it can run
   (`wake_words_max` in its hello: 3 on a Pi Zero 2 W); the word that woke
   it rides on `utterance_start` and is kept as `conversation_log.wake_word`.
   On a wake it acknowledges first — a spoken greeting, a chime
   or the LED alone (`[wake] ack_mode`, per satellite) — plays that to the
   end, drops what its mic heard meanwhile, and only then listens.
   Captured audio streams to the core as 16 kHz mono int16 PCM between
   `utterance_start` / `utterance_end` frames on `WS /v1/stream/{room_id}`.
2. **STT.** The core transcribes the buffered utterance with Whisper
   (faster-whisper on CUDA or CPU; deterministic stub under `USE_STUBS=true`). If the
   Pi flagged `greeting_played`, a wake greeting that bled past the mic
   array's echo cancellation is stripped from the transcript (the Pi names
   the clip it played, `greeting_clip`, so only that line matches), and a
   transcript that is nothing but the greeting ends the turn unrouted. A
   current Pi plays the greeting before it opens the capture and says so
   (`ack_before_capture`): such a capture cannot be the greeting alone — a
   "Yes." in it is the person answering — so only the strip applies, as a
   safety net. Whisper loads
   once at boot and a failed load is never fatal: the core drops to
   `whisper_cpu_fallback_model` on cpu/int8, and failing that runs without
   STT — a turn then gets a spoken "can't understand speech" notice and is
   not routed (`domovoi/clients/whisper.py`; state on `/v1/admin/hardware`).
   **Speculative transcription:** the Pi only sends `utterance_end` after
   `listen.silence_timeout` (1.2 s) of silence, but its frames arrive as
   they are spoken, so at the first ~240 ms pause the core copies the
   buffer and starts Whisper on the copy (the voice embedding follows the
   decode, never beside it). At
   `utterance_end` it uses that transcript if and only if the Pi's last
   voiced frame is inside the copy — exact frame accounting, from
   `last_voiced_frame` in `utterance_end` (new satellites, which also send
   `speech_pause` hints) or from the silence timeout an older satellite
   reported in `config_status` (`domovoi/endpointing.py`); otherwise the
   whole buffer is transcribed as before. One Whisper call (or embedding)
   per room at a time. The silence and the transcription overlap instead
   of adding up (`speculative_stt_enabled`). On an English-only model a
   capture of up to 9 s — any command — decodes on a 10 s mel window
   instead of the 30 s one faster-whisper pads to, calling CTranslate2
   directly: about a quarter of the CPU time, falling back to the 30 s
   path for longer captures or a blank or unsure result
   (`whisper_short_window_enabled`). A short-window transcript the router
   would hand to the tool model (no fast path, not a yes/no, not a plain
   question: `router.goes_to_the_tool_model`) is heard a second time on
   the 30 s path and that text routed (`whisper_short_window_recheck`) —
   on far-field audio about one command outcome in ten differs between
   the two windows, and hearing these again scored above both.
   A question about the world (`router.is_question_about_the_world`) and
   a request for a joke or a story (`router.is_request_for_a_story`) are
   spared: the streamed router gives those up in ~0.7 s.
   **Early commit:** when that early transcript is a whole closed command,
   the core doesn't wait for the rest of the silence — it sends the
   satellite `end_capture` and answers. Only for satellites that declared
   `capture_control` in their hello (and report their pauses), only for
   wake-word and follow-up turns, only for a transcript the router's own
   dry run (`router.plan_route`) sends down a fast path that opted in with
   `FastPath.early_commit` — tier A for closed phrases ("pause the
   music", 350 ms hold), tier B for phrases a pause can split (a timer's
   duration, "volume 40", the clock, any one-word command, a whole yes/no
   to a parked question; 650 ms) — and only after the satellite's own
   detector has been silent that long since the last word
   (`domovoi/early_commit.py`; `early_commit_enabled`,
   `early_commit_tier_b`, and `[listen] early_commit` per satellite). On a
   greeting turn the copy is screened for the greeting exactly as the turn
   will be (the Pi names the clip in `speech_pause` too): from an older Pi,
   a copy that is only the greeting never commits.
   Anything said after the hold is lost, so the tiers are checked in CI
   against a corpus of real commands for a shorter prefix that is a
   different command (`domovoi/tests/test_early_commit.py`).
3. **Voice identification** (best-effort, pre-router): the utterance is
   embedded and scored against each enrolled person's voice (the centroid
   of their samples), yielding `person_id` + `presence_tier` in the turn's
   `Context`. Two people too close to tell apart name nobody, and only
   confident matches ever save a sample (`domovoi/voice_identifier.py`).
   A person's samples come in two sets (V026): satellite samples, which
   are all a satellite ever matches, and phone samples from the app's chat
   mic, which a phone turn matches first (falling back to the satellite
   set). Phone samples are only added on purpose ("my name is …" said into
   the chat mic), never learned. One name, one person: no enrolment path
   (a satellite's or the chat mic's "my name is …", a "this is my friend
   …" introduction, the People page's rename, face naming) makes a second
   person with a full name someone already has (1.6.0: case, Unicode case
   folding, NFC and spacing aside; `PeopleRepository.create`/`rename`); at
   a satellite "my name is X" for an existing X asks "Is that you?" — yes
   adds this voice to X, no is told to add a last initial or a nickname —
   and two people who share a name are never guessed between
   (`domovoi/handlers/voice_profile.py`). A name said aloud is matched as
   speech writes it (`person_names.person_key`: "Amber Bee" is Amber B,
   "Joe Junior" is Joe Jr); an exact full name wins ("Joe" is Joe, not Joe
   Jr), and a first name several people share is asked ("Amber B or Amber
   C?").
4. **Chat-mode bypass.** If the session is in conversational chat mode, the
   turn skips the command router entirely and goes to the Letta agent (or ends
   the chat on an exit phrase). Command mode pays only one session-context
   read for this check.
5. **Routing** (`domovoi/router.py`) — the stages below.
6. **TTS.** The response text is split into sentences and synthesized through
   the engine chain **piper → system**, both local, with per-sentence
   fallback. The Piper rung runs the voice's ONNX model directly, fed by
   Domovoi's own text-to-phoneme converter (`domovoi/phonemizer`: CMUdict,
   rules, a small model for unknown words and the household's "say it
   like" list; no espeak-ng). A sentence rendered at a different native
   rate is resampled to the announced rate. Sentence synthesis is pipelined
   so the Pi's playback buffer never drains between sentences.
7. **Post-turn coordination.** `response_end` carries `expect_followup` /
   `pi_action`; music suppressed by wake capture auto-resumes; intercom
   announcements fan out to target rooms.

### Router stages, in dispatch order

Verified against `domovoi/router.py` and `domovoi/streaming.py`. Each stage
either returns a response (logging the turn with the `matched_path` shown) or
falls through to the next.

| # | Stage | `matched_path` | What happens |
|---|---|---|---|
| 0 | **Pending-confirmation pre-empt** | `confirmation` | If the previous turn parked a `pending_confirmation` in the session context and this turn is a clear yes/no, the answer is dispatched to the owning handler's `handle_confirmation()` — but only for a `kind` the handler declares in `confirmation_kinds` (namespaced `core.<kind>` / `<slug>.<kind>`). One outstanding question per session; the payload is cleared one-shot. Ambiguous answers fall through and the payload survives one more turn. |
| — | *Filler strip* | — | Leading politeness ("please", "can you", "yeah,") is stripped so anchored fast-path regexes still match. Done **after** the yes/no pre-empt (a bare "yes" must still resolve a confirmation) and **before** fast paths. |
| 1 | **Fast paths, by priority band** | `fast` / `fast_offline` | The band-sorted handler registry is scanned; the first fast-path regex to match wins. The **offline gate**: a `requires_network="yes"` handler auto-falls back to `fallback_offline()` while offline; a `"degraded"` handler is gated *per fast path* — only paths marked `offline_ok=False` fall back. |
| 2 | **LLM tool-call** | `llm` / `llm_offline` | The tool-routing Ollama model sees each handler's `tool_schema` and may pick one; the handler's `execute_from_tool()` runs (or `fallback_offline()` if it needs the network and we're offline). A handler can withhold its schema for an utterance that provably can't be its own (`Handler.offers_tool`, `router.offered_tool_schemas`): double_check without a verification word (doubt said outright — "that can't be right", "check online" — counts), news without a news word, calculator and library only from a plain who/why/where question about the world, reminder and timer on talk about a timer or reminder ("my reminder didn't go off", "you have a reminder in 10 minutes") (`handlers/shared/tool_gate.py`) — a small tool model otherwise reads a bare factual question as a claim to verify or a subject to look up, and a remark about a reminder as a new one. Such utterances never reach the router, so every routed turn sees calculator, library, reminder and timer: the list varies only at its end. A plain question about the world (who/why/where with nothing about the house, the speaker or something pointed at), a request for a joke, fact, story or explanation, or talk about a timer or reminder skips this stage altogether and goes to the QA fallthrough (`answers_without_tools`). Gated schemas go last in the list — the usually-offered ones (calculator, library) before the on-request ones (double_check, news), so asking for a check or the news only appends a tool — to keep the prompt prefix Ollama caches stable; reminder and timer keep their band place among the ungated tools (`router._GATES_KEEP_BAND_PLACE`: moved to the end, qwen3:8b stopped routing "Can you check online?" to double_check); a call naming a withheld tool is treated as no call. The call is streamed and dropped at the first text that isn't a `<think>` block (no tool is coming; 0.9+ sends a real call parsed, so text that merely looks like one is text too) or at the first tool call, and capped at `num_predict` 256 when `think=false` went out on it; an Ollama older than 0.9 gets the plain request, and it — like a router allowed to think, or one whose `think` flag latched off — is capped at 1024, room for a hybrid model's reasoning before its call. `scripts/eval_routing.py` replays a fixed corpus (`scripts/routing_corpus.json`) against a live core or straight at Ollama (`--live-tools` adds a core's plugin tools). |
| 3 | **Auto-search short-circuit** | `auto_search` | For a time-sensitive question category, a *known* speaker who previously opted in to auto-search for that category gets an answer straight from SearXNG — skipping local QA entirely. |
| 4 | **Volatile-question gate** | `volatile_offer` / `qa` | For freshness-critical categories (weather, prices, scores, current events) the local model's confident-but-stale guess is exactly the failure mode, so Domovoi doesn't guess: online it asks "want me to check <subject>?" and parks a `core.self_doubt_offer` confirmation; offline it says plainly that it can't answer. |
| 5 | **QA fallthrough** | `qa` | General Q&A via the local Ollama QA model, with session history and a per-speaker profile prefix (memories, favorites, preferences). The answer is the model's plain-text reply, spoken whole — on a voice turn sentence by sentence as the model writes it (`Context.stream_qa` → `Response.qa_stream`, `domovoi/spoken_answer.py`), the turn recorded with the full text once it has been said; an empty reply is retried once (while nothing has been said; a cut tail is never spoken) and then answered with a short "no answer" line (the "language model isn't answering" line is only for a failed call). For a question, an answer that admits it may be out of date, or a heuristic category, appends "Want me to check that online?" as its own sentence (parking `core.self_doubt_offer`); an answer that already ends by offering to look it up has that offer parked instead. Otherwise, after a remark or a bit of chat only (never a question, a request or a command, a misheard one included, nor a reply that says it could not do it), the implicit memory extractor may surface one pending "should I remember that?" offer; an unanswered one comes back once. |

**AI features off** (`AI_FEATURES=false`, Settings → Chat & AI → Models;
`domovoi/ai_features.py`): tiers 2-5 never run. A turn no fast path took
(or one its fast path declined) is answered with a fixed line ("I can't
answer that one — I'm set up for home commands. Say 'what can you do' to
hear them.", or "I can't look that up with AI turned off." for a
time-sensitive category) as a `qa` turn, and nothing asks Ollama. The
background model users (warm-up, memory extraction, the news briefing
summary, the intro classifier, chat mode, the dashboard's chat) check the
same switch, and plugins' `sdk.http` clients refuse model requests.

**Every routed turn is persisted** by `router._persist_turn`: one `intents_log`
row (routing decision, latency, presence), one `conversation_log` row (full
user/assistant text), and an append to the session's `recent_turns`. This is
centralized and non-optional — see [Invariants](#9-invariants). What those
rows hold is the household's "keep voice history" choice (30, 90 or 365 days,
or forever; 90 by default): the core's `voice_history_pruner` deletes
everything older once a day, from both logs, the rooms' short-term
conversations and the satellite logs kept on the server (V030,
`domovoi/voice_history.py`).

A turn spoken to a satellite also carries a per-stage stopwatch
(`domovoi/turn_timings.py`, on `Context.timings`): capture length, the
silence waited out after the last word, speech-to-text (the call, and the
wait it actually cost), voice identification and the Whisper that ran are
written in that same `intents_log` insert (`timings`, V015), with whether a
speculative transcript was used and whether the core ended the capture
early (and on which tier); the routing transaction, the first reply
audio, the total from `utterance_end` and the last word to the first reply
audio are merged into the row by id once the reply is playing, off the
latency path. `latency_ms` stays the router's share alone.
`GET /v1/stats/latency` summarises the stages, numbers only.

In a room an admin opted in to **command recording** (V016, off for every
room by default), a routed wake-word or follow-up command also keeps its
audio and a sidecar (transcript, route, timings, why the satellite ended the
capture) under `~/.domovoi/captures/`, written after the reply is on its way
and deleted after 14 days (`domovoi/command_captures.py`). It exists to tune
end-of-turn detection; SECURITY_PRIVACY.md has what is never kept and who
can read it.

With `fastlane_mode=shadow` (off by default; the `fastlane` extra) a
second, streaming recognizer (`domovoi/fast_lane.py`, sherpa-onnx) reads
the same 30 ms frames while the person is still talking. One worker thread
serves every room: `StreamSession` opens a capture at `utterance_start`
(wake-word and follow-up turns only), feeds it each frame from `_on_audio`,
ends it at `utterance_end`, and just before routing asks it what it would
have done. When its partial transcript was a complete closed command
(a tiered fast path, matched the router's way) followed by the tier's hold
of quiet (350 ms, or 650 ms for numbers, the clock and bare words), it
logs that decision against Whisper's transcript and adds `fastlane_*` keys
to the turn's `timings`. It never routes, replies or ends a capture: the
turn is exactly the same with it on or off.

---

## 3. Handler priority bands

Dispatch order is **ascending `priority_band`**; ties break core-before-plugin,
then plugin slug, then handler name (`domovoi/handlers/base.py::registry_sort_key`).
There is no hand-ordered list — every handler carries its own band. The core
map (from `domovoi/handlers/__init__.py`):

| Band | Handler | Why it sits here |
|---|---|---|
| 100 | `dismiss` | Brush-offs win before anything acts |
| 105 | `help` | "What can you do" / "help": whole closed questions, answered from the live handler list |
| 106 | `help_desk` | "How do I …" about Domovoi itself, answered from its own manual (§6, "The help desk"); no earlier band has a "how do I" pattern |
| 110 | `voice_profile` | "I'm Sarah" before any greedy capture |
| 120 | `wifi` | "Fix the wifi" wins over any future "fix" |
| 121 | `guest_wifi` | "What's the Wi-Fi password?": never says it, offers to print or show the guest Wi-Fi card; before printing's "print …" |
| 130 | `voice` | Device-control cluster near the top |
| 140 | `reminder` | Before timer ("remind" collision) |
| 150 | `calculator` | Digit-anchored, well before media |
| 160 | `timer` | |
| 170 | `clock` | |
| 175 | `calendar` | After clock ("what's tomorrow" is the date); before library's "do I have X" ("anything on Friday") |
| 177 | `cooking` | Cooking mode (1.6.0): "let's cook banana bread", "stop cooking", anchored on "cook"/"cooking". Its session's "next", "repeat", "go back", "how much flour" are not fast paths: the router asks `handlers/cooking.py` `session_fast_path` first, and it answers only while that room (or chat) cooks |
| 178 | `lists` | The household's lists (V048): "add X to my to-do list", "what's on the shopping list", "cross X off". Every pattern ends on the word "list" (or starts with "cross off" / "tick off"), so playlists, the queue and the library are never poached; "play list" / "song list" are declined. Before documents' "read me the X" |
| 180 | `repeat` | Clusters with double_check |
| 190 | `double_check` | Owns "verify" / "are you sure" |
| 200 | `dropin` | Immediately before intercom |
| 210 | `intercom` | Before voice_notes ("tell the kitchen X") |
| 220 | `chat_mode` | |
| 222 | `printing` | "Print …", "scan this", ink and paper, "set up the printer"; anchored at the verb, after `chat_mode` and before `voice_notes`; "scan for new music" stays music's |
| 225 | `documents` | "Read me the lease", "take a letter to the landlord"; before `voice_notes`, whose "write …" note capture took "write a letter" as a note; the read path claims a turn only when it will answer it: a document's exact name, a strong document word (document, file, PDF, lease, contract, …), or "letter" with a letter in Documents that fits, decided from an in-memory index of Documents' names; notes, news and its "the latest", books, podcasts, the calendar, reminders, timers and lists are never its |
| 230 | `voice_notes` | |
| 240 | `memory` | |
| 250 | `homelab` | |
| 260 | `news` | Before all greedy media |
| 270 | `spoken_audio` | Anchored media before playlist/music; its room path ("… in the garage") comes first within it |
| 280 | *(radio plugin)* | Before music so "play 97.5 fm" isn't poached |
| 290 | `playlist` | Before music's `^play` catch-all |
| 295 | `music_alias` | "When I say X I mean Y" names, before music's `^play` |
| 300 | `music` | Greedy `^play` catch-all; its room paths ("… in the garage") come first within it |
| 305 | `media_search` | 1.5.0: "show me photos of the beach from last summer", "find the video where we sang happy birthday": an asking verb (show me, find, search, do we have, are there) and a photo or video word right after it; never "play" (music's), "print" (printing's) or "… in my library" (library's). Its tool is offered only when the turn says photo, picture, video or clip |
| 310 | `library` | "Find X in my library" before a greedier "find X" |
| 900 | *(media-provider plugin)* | Greedy `^find` catch-all — LAST band |

Named ranges for plugins: **100–199** brush-off/identity (anchored patterns
only), **200–269** device control & comms, **270–349** anchored media,
**350–899** general plugin space (the default home), **900–999** greedy
catch-alls (required for any unanchored `(.+)$` fast path — enforced at plugin
install time).

Ordering is correctness: a greedy pattern in a low band silently poaches other
handlers' phrasings.

---

## 4. Workers and startup hooks

Background work uses two declarative shapes (`domovoi/workers/base.py`), run by
the `WorkerRunner` singleton (`domovoi/plugins_runtime/workers.py`). Core and
plugin workers are identical in shape; the runner keys everything by **owner**
(a plugin slug, or `core`) so disable/uninstall tears down exactly one owner's
set.

* **`Worker`** (poll shape) — implements only `async tick()`. Declarative
  attributes resolved live each tick: `interval_setting` (the settings field
  holding the cadence — required), `enabled_setting`, `stub_suppressed`
  (skipped entirely under `USE_STUBS=true`), `requires_online` (skip ticks,
  keep cadence, while offline). A raising tick is caught, logged, and counted
  — it never kills the loop.
* **`LongRunWorker`** (persistent-connection shape) — implements
  `async run(shutdown)`. In-loop reconnects are the worker's own job; the
  runner restarts a crashed `run()` with exponential backoff (1 s doubling to
  a 60 s cap, reset after 10 minutes healthy).
* **Startup hooks** — named (`<slug>.<name>`), ordered via `after=`, and
  connectivity-gated: a `requires_online` hook fires immediately when online,
  else on the first `core.connectivity_changed → online` event. Core lifespan
  milestones (e.g. `core.library_index`) are markable so plugin hooks can
  sequence after them.

Worker health (state, last tick, last error, consecutive failures, next
attempt) is surfaced per plugin on `GET /v1/plugins/<slug>/status`.

Everything runs on the **single core event loop** — deliberately. In-memory
state assumptions (registries, `app.state` caches) stay valid because there is
exactly one process and one loop that mutate them.

Blocking work leaves the loop through **named, bounded thread pools**
(`domovoi/executors.py`, `executors.run("speech", fn)`), never the default
`asyncio.to_thread` pool: `speech` (Whisper and the voice embedder, 8),
`tts` (4), `downloads` (2), `plugins` (2), `tags` (reading audio files' tags
with `domovoi/media_tags`, 2), `pictures` (3), `sheets` (1) and `documents`
(2). A saturated pool makes only its own work wait; the default pool, which
database connects need, stays free. The web process uses the same pools.

Core's own workers live in `domovoi/workers/`:

* **Voice and the house:** the timer watcher, memory extractor, wake-word
  trainer, news fetcher, the calendar-link refresher
  (`calendar_feed_refresher`, V055), the chat video runner (`chat_video`,
  V064; §6 "Chat"), and the pruners for command recordings, guest
  sightings and voice history.
* **Library and media:** the library indexer and enricher, the playback-state
  sweeper, the media-plays and listening-history pruners
  (`media_plays_pruner`, `music_listens_pruner`), the podcast feed poller,
  the audiobook indexer and per-room audiobook positions, the MusicBrainz
  alias, year and genre fetches (`library_alias_fetch`,
  `library_year_fetch`), the tag backfill (`library_tag_backfill`), cover
  art (`library_cover_art`, V058), ListenBrainz similar artists and
  popularity (`listenbrainz_fetch`, V056), the three lyrics workers
  (`lyrics_scan`, `lyrics_fetch`, `lyrics_index`; §6 "Lyrics") and the three
  printing workers (§6 "Printing and scanning").
* **The Up next extender** (`up_next_extender`, V053): the rooms' listen
  logger (`listen_logger.py`, which it replaces in `domovoi/main.py`) with Up
  next on top. One read of each room's music player every
  `playback_sweeper_interval_sec` writes the listening history and, for a
  room with an active Up next session, finds the session's picks in the
  queue, takes out picks removed by "less like this" or Autoplay off (never
  the song playing), appends the next batch by exact file once five or fewer
  songs are left, trims the queue to 50 songs behind the current one, and
  ends the session when the room stopped, sat idle two hours or had its
  queue replaced. The logic is `domovoi/up_next/rooms.py`, which the room
  start paths call too. A streaming-search provider's song
  (`sdk.playback.play_url` from a plugin holding that capability) arms the
  room's session as it is queued (`rooms.follow_stream`: a `continue` mix
  over the library songs of the stream's artist when they match, else
  `library` with no seed), and the extender appends the first batch once the
  stream has played 15 s and, when its length is known, has a minute or less
  left. A playlist played in a room is the room's whole queue
  (`handlers/shared/room_playlist.py` loads the first 50 songs at once and
  the rest in the background, then arms a `continue` session with the
  playlist as its source). The queue is a copy: nothing that edits a room's
  queue writes the playlist it came from. The same read notices a player
  that restarted (MPD's `uptime` went down): MPD restores a state file up
  to two minutes old, so a daemon that died as a song ended comes back
  playing that song from its middle. `domovoi/player_restarts.py` puts it
  back (the next song from its top, or the same song where it was) and
  logs `music player for room=… restarted`.
* **The container guard** (`container_guard`, `domovoi/container_guard/`):
  every 30 s it compares the Docker containers the core expects — the
  compose stack, each room's music player, every plugin's declared
  containers — against what Docker reports, records failures and signs of
  tampering in `container_incidents` (V024), and while a tamper incident is
  open freezes plugin installs, satellite upgrades and updates. See
  [CONTAINER_GUARD.md](CONTAINER_GUARD.md).

---

## 5. Database ownership

One Postgres instance, two databases (`domovoi`, `domovoi_test`), and a strict
ownership split:

* **Core owns the `public` schema.** Migrations are Flyway
  (`domovoi/db/migrations/`, run via `docker compose run --rm flyway` /
  `flyway-test`), append-only, with `V001__baseline.sql` frozen once cut.
* **Each plugin owns exactly one schema: `plugin_<slug>`.** Plugin migrations
  are plain `V###__name.sql` files run by the core-owned
  `PluginMigrationRunner` (`domovoi/plugins_runtime/migrations.py`), not
  Flyway. The runner:
  * keeps a ledger at `plugin_<slug>.schema_history` (version, filename,
    checksum, applied_at);
  * creates a `NOLOGIN` role `plugin_<slug>` (idempotent; the application's
    DB user is a superuser or holds `CREATEROLE`) with `USAGE` on `public`
    and `ALL` on the plugin schema, and wraps each file in one transaction
    with `SET LOCAL search_path = "plugin_<slug>"` (the plugin schema
    only) + `SET LOCAL ROLE plugin_<slug>` — an unqualified name cannot
    reach `public`, and the role has no privilege on core tables, `COPY`,
    `ALTER SYSTEM` or role creation;
  * applies to **both** databases — prod first, then `domovoi_test`; a fresh
    install is both-or-neither;
  * validates sha256 checksums — an already-applied file that changed on disk
    refuses to run (append-only, no down-migrations);
  * enforces an install-time **SQL lint**: no `CREATE SCHEMA`, no
    `CREATE EXTENSION`, no DDL or DML naming `public.` or a foreign
    `plugin_*` schema, no cross-schema `REFERENCES`, no `SET/RESET ROLE`,
    `DO`, `COPY`, `ALTER SYSTEM`, `CREATE ROLE` or `LOAD`. (A tripwire in
    front of the role; plugins are trusted code once installed, but a
    migration file is confined to its schema by Postgres, not by review.)

The runner runs at install or upgrade **confirm** (not at stage), at
**enable**, and on **every core boot** as a catch-up for each enabled plugin,
bundled ones included; never at disable.

At run time a plugin reaches its own tables through `sdk.db.session_scope()`
(`domovoi/sdk/facade.py`), which sets `search_path = plugin_<slug>, public`
for the transaction. The core's own `domovoi.db.session.session_scope()`
has the default path, so unqualified plugin table names fail there; core
tables go through SDK APIs, not raw SQL.

Plugins never run DDL against core tables. Cross-schema references are **soft
refs** (e.g. `media_acquisitions.attach_to_playlist_id` has no FK); consumers
re-check at use time and reconcile periodically.

**Open enums** (`domovoi/registered_values.py`): extensible vocabulary columns
(`intents_log.matched_path`, `library_tracks.source`, `media_plays.source`,
`voices.engine`, `media_acquisitions.status`) carry no CHECK constraint, so
plugins can add values without core DDL. Validation happens app-side against
an in-process registry at write time; the `registered_values` *table* is an
informational mirror for DBAs, never consulted on the hot path.

---

## 6. The extension seams

Four in-process registries form the boundary between core and plugins. All are
process-wide singletons; all record registrations against an owner slug so
plugin disable/uninstall is a clean teardown. The class-level view is in
[uml/plugins-runtime.md](uml/plugins-runtime.md).

### Event bus (`domovoi/events.py`)

Fire-and-forget, with per-subscriber exception isolation — each delivery is
its own asyncio task, so a broken subscriber never blocks the emitter or its
peers. **No delivery guarantee, no cross-event ordering, no replay.** The
`core.*` event catalog (v1) is a closed, versioned set — emitting an unknown
`core.*` name raises; plugin events are the open namespace
`plugin.<slug>.<event>` (the SDK force-prefixes the slug).

The normative consequence: any state kept consistent *only* by a bus
subscription may go stale across a crash. Bus-driven cleanup must pair the
subscription (the fast path) with a **periodic reconciliation sweep** (the
correct path). The bus is latency; the sweep is truth.

### Capability registry (`domovoi/capabilities.py`)

Core never imports provider code. Providers register implementations under
well-known capability slugs; core call sites `resolve()` at use time and
**degrade gracefully when nothing is registered** — absence is a supported
state, never an error. The seams core consumes today:

* `streaming-search-provider` — the music handler's local-miss cascade and
  smart-skip; absent ⇒ "I don't have <song>" (offering the artist when the
  library has them), never a mention of providers.
* `media-acquisition-fulfiller` — presence check for the acquisition queue's
  voice copy (the queue itself always accepts rows).
* `now-playing-matcher` — favorites attribution.

Determinism: an explicit `prefer()` pin wins; otherwise ascending registration
slug.

### Media acquisition queue (`domovoi/acquisitions.py`)

A durable Postgres-backed queue (`media_acquisitions`) for "get this media
into my library" requests. Four producers — voice handlers, the web
add-by-query/url endpoints, chat tools, and plugins — enqueue **structured**
requests (`{kind: query|url, text, metadata, …}`), never a provider wire
format. Registered fulfillers (media-provider plugins) claim rows with
`SELECT … FOR UPDATE SKIP LOCKED` and complete or fail them (retry with
backoff up to `acquisition_max_attempts`, or terminal
`failed`/`unfulfillable`). Each acquisition also has a budget that no plugin's
own limits decide: a claimed row running past `acquisition_max_seconds` is
failed for good by the `acquisition_budget_sweeper` worker, and a completion
past that time or with a file bigger than `acquisition_max_bytes` is refused
and its file removed.

Graceful absence: enqueue always succeeds; with no fulfiller enabled, rows sit
`pending` and the user hears *"I've noted that down, but downloading isn't set
up on this house."* Installing a fulfiller later drains the backlog — a
feature, not a bug. Dedup is three-layered: library fuzzy match (pg_trgm) at
enqueue, live-queue identity via a partial-unique `dedup_key` index, and the
fulfiller's own post-resolve knowledge. Every state change fires
`pg_notify('acquisitions_changed', …)` in the caller's transaction and emits a
`core.acquisition_*` event. Full ER + flow in
[uml/media-and-library.md](uml/media-and-library.md).

### Now-playing registry (`domovoi/now_playing.py`)

Any feature that starts external playback in a room stamps
`(source slug, opaque data)`; the streaming layer, the playback-state sweeper,
the web now-playing card, and favorites all read and clear stamps
**generically** — core never learns a provider's vocabulary. Sources must be
explicitly registered (stamping with an unregistered source raises); one stamp
per room, replace semantics; storage is in-memory on the core process.
Per-source `register_matcher` hooks drive "favorite what's playing"
attribution, walked in ascending slug order.

### Spoken names (`domovoi/handlers/shared/spoken_names.py`, `library_match.py`)

Whisper writes what it hears ("suicide boys", "generation"); the library
stores how an artist styles a name (`$uicideboy$`, `GENER8ION`). A substring
search between the two misses, so "play X" first goes through a **spoken-name
resolver** that matches names by how they SOUND, and only then through the
MPD text search that was always there.

* **One normalization** (`spoken_names.py`, pure, safe in both processes):
  `spoken_forms` gives every way a name may be said (accents and lookalike
  letters folded with anyascii, `$` → s, `!` inside a word → i, `&`/`+` →
  "and", dotted initials joined, numbers as words both ways, a digit inside a
  word read as a letter, as its number word and as its sound — `n9ne` → nine,
  `gener8ion` → generation; leading zeros also said, "0417" → "zero four
  seventeen"; "Pt." also "part"). The readings are generated lazily, fewest
  departures from the primary first, and stop at eight — a name of sixty
  two-reading words costs what a short one does. `alias_key` — the primary
  form, space-less, "the" dropped — is the **frozen identity** of a name
  (`KEY_VERSION`): two aliases with one key are the same alias. Number words
  are hand-written (no LGPL dependency); Double Metaphone comes from the BSD
  `Metaphone` package. `speakable` leaves emoji and other symbols out of a
  readback (anyascii would say "💿" as ":cd:").
* **The index** (`spoken_index.py`, pure; `library_match.py` holds the one
  process-wide instance). Entities: an `artist` (every spelling merged by
  `alias_key`, all rows whose credit names it), a whole multi-artist `credit`,
  a `title` per primary artist, an `album` per folder, and a `track` (one row —
  only ever a song alias's target). Each is indexed under all its spoken forms
  (exact table + one rapidfuzz pool per type, de-duplicated), plus one
  "title artist" phrase per title for requests whose "by" Whisper dropped.
  Forms of three letters or fewer match exactly only (TI, U2). ~0.3 s to build
  for 5,232 tracks; queries p50 ≈ 10 ms / p95 ≈ 25 ms there (gate run, dev i9).
* **The scorer** is an untuned ranker with fixed
  constants: exact spoken form = 1.0, else 0.6 × spelling + 0.4 × sound; an
  entity that leaves a content word of the request unexplained is never played
  outright; "X by Y" weighs title 0.6 / artist 0.4 and also scores the whole
  phrase ("stand by me" stays a title); one leading carrier ("songs by", "the
  album", "the song") narrows the kinds, and the unstripped request is scored
  too. Decision: ≥ `music_match_play_threshold` (0.90) plays; ≥
  `music_match_ask_threshold` (0.75) asks; else nothing. Exact ties rank
  household alias > library name > a credit FRAGMENT > MusicBrainz alias,
  then the bigger entity; two entities of one type tied at the top (the same
  title by two artists) are asked about. A fragment is a performer the
  library only ever names as one part of a ","/"&" credit ("Fire" of
  "Earth, Wind & Fire", "The Creator" of "Tyler, The Creator"): it plays on an
  exact match only when no real name says the same, and a near match to it
  is at most asked about. A one-word request plays on a near match only when
  it is also spelled close (ratio ≥ 0.9 — "wallows" never plays "Walls"),
  and a request of more than 24 words is no name at all. Single-function
  hooks for later phases: `_candidate_pool` (narrowing — linear in library
  size today: p95 ≈ 25 ms at 5k tracks, ≈ 100 ms at 20k), `_score` (a
  household-plays prior), `resolve`'s query (N-best).
* **Freshness**: every request reads a one-query fingerprint of
  `library_tracks` (count, max id, newest `added_at`/`enriched_at`) and
  `library_aliases` (count, max id, newest `updated_at`). Changed aliases are
  folded in on the spot (the next turn hears a new "also called"); a changed
  library is rebuilt in a worker thread in the background (2 s debounce) while
  the old index answers — inline when the library is ≤ 1,000 tracks. A change
  the fingerprint cannot see — the provider pipeline re-ingesting a track and
  renaming its row in place (`LibraryAPI.ingest_track`) — calls
  `library_match.invalidate(library=True)`. Boot hook `core.spoken_index`
  (after `core.library_index`) warms it. No V019 table → library names only,
  one warning. Any error → "none" and today's search.
* **The hook** is `MusicHandler._play`, the funnel every "play X" goes through
  (fast paths, tool router, chat mode, the dashboard's play box): a sure match
  plays **by exact file path** (`MPDClient.prepare_files`; rows outside
  `music_dir` fall back to `prepare_tracks`); a middle-band match goes to the
  did-you-mean dialog when it is there; anything else runs the old cascade (MPD
  tag search → filename → podcast → streaming provider → "couldn't find")
  — whose filename leg no longer counts a hit inside a bracketed video id
  (`[FQKdHGgKygo]` is no match for "kygo"). `music_match_enabled = False` is
  the old path. `prepare_files` appends the new songs and drops the old
  queue only once one was accepted, so a refused batch never loses what was
  playing.
* **Playing a match** (`MusicHandler.play_candidate`): an artist or credit
  queues ALL its tracks shuffled (≤ 500), an album its tracks in file order, a
  title or track the one song. A queue of two or more is what "next" and
  "previous" follow (`_skip_in_queue`), so they stay with the artist and the
  queue ends after its last song. The play is recorded with its
  `library_track_id`. The reply says a speakable name — the household's own
  words when the match was exact ("Playing Suicide Boys, shuffled."), else a
  household or MusicBrainz alias that sounds like the name, else the tag made
  sayable (`speakable`: "P!nk" → "Pink", "T.I." → "T I"). Never echoed: a
  household name that is also something else's library name (the reply
  says the target's own name, so a takeover can be heard).
* **Did you mean** (`handlers/music_choice.py`, kind `core.music_choice`,
  parked through the confirmation mechanism for 60 s): "Did you mean X, or
  Y?" accepts yes (also "uh, yes", "mm-hmm", "either one"), "the first /
  second / other one", plain no ("OK." — and the same words are not asked
  about again in that conversation for 5 minutes: they go on to today's
  search), "no, play Z" / "I meant Z", and a bare name
  (`library_match.match_reply` — a parked title or album is also named by
  its artist). After a "no", the same words never pick the candidate just
  turned down ("no, I said subtract" goes to today's search, not to
  SBTRKT). A bare reply that is neither a candidate nor a name the library
  knows ("good night") is not about the question: it drops it and routes
  normally, as does anything else. Only a whole "yes" ends the capture
  early; a bare "no" waits for the correction that often follows it. The
  mechanism is generic and core-only: a handler lists
  the confirmation kinds whose reply may be free text in `choice_kinds` and
  answers them in `handle_choice_reply`; `route()` checks a parked choice
  FIRST, then the yes/no pre-empt, then the fast paths (so "no, play X" is
  not read as a plain "no"). The router checks an in-memory set of sessions
  with a parked choice (`confirmations.CHOICE_PARKED`), so ordinary turns
  gain no DB read. Never asked from the dashboard's play box or chat mode
  (`Context.answerable`).
* **Household aliases** ("also called", V019 `library_aliases`): one row per
  name → target, so an artist, album or song has any number of names; a
  unique `alias_key` means each name means ONE thing household-wide (re-using
  it answers "replace it?"). Any paired device adds; removing or replacing
  someone else's needs an admin (household policy — device ids are
  self-asserted). Dashboard chips in the track drawer, REST under
  `/api/music/aliases`, and voice ("when I say X I mean Y", "forget that
  name", "what else is X called", band 295 — its "Do you mean …?" about a
  target is a choice too, so "no, I mean Y" works). A phrase whose subject
  is not in the library ("what else is the moon called", "when I say
  goodnight I mean turn off the lights") is DECLINED: the fast path returns
  None and `route()` goes on to the tool model and Q&A as if it had not
  matched — the router's general "a fast path / a tool call may decline"
  rule. The web writes plain rows; the core sees them through the
  fingerprint. Open reads name the device that added a name only to a
  caller on the device tier.
* **MusicBrainz aliases** (`workers/library_alias_fetch.py`): off until the
  internet answer is "always" or "sometimes" (`music_alias_fetch_enabled`
  follows it; switchable without a restart), online only,
  through the shared 1 request/s MusicBrainz client. A hit must name the
  library's spelling; a strict filter drops legal names, non-English and
  non-Latin forms, and for people any alias sharing a word with their legal
  name or not sounding like the stage name; it never takes a key a library
  name or a household alias holds. Only a 200 with a JSON body is a verdict:
  a 5xx, an HTML 200 or a 4xx is an error row (retried after 2^attempts
  hours, five times at most), never "no such artist"; one artist whose
  result cannot be saved gets an error row and the batch goes on.
* **Genre and year** (V050, `domovoi/library_genres.py`): the indexer reads
  them with the title (the original year first, then the date; every genre
  value, split and normalised into `genre_keys`). It never updates a row it
  has, so `workers/library_tag_backfill.py` re-reads the rows whose
  `tags_version` is below the reader's, 50 a tick, locally; the web counts
  the rows at the version for the Genres tab's "reading genres… N of M".
  `workers/library_year_fetch.py` then asks MusicBrainz for the
  `first-release-date` of a track that has a recording id and no year:
  the id only, through the same paced client, under `library_enricher_enabled`,
  never under Internet "never" and only while online; a tag year always
  wins. Since V052 the same request (`inc=genres+artist-credits+releases+
  release-groups`) also gives a track whose file names no genre the
  top-voted MusicBrainz genres (recording, else release group, else
  artist; `clients/musicbrainz.py` `recording_genres`), `genre_source =
  'musicbrainz'`; the backfill's read of a file genre replaces it.
* **The gate** (`scripts/eval_spoken_match.py`, test `spoken_gate`): the
  frozen held-out request set, parsed as production parses it, measures the
  resolver — and is never used to tune it. It reports every group over all
  transcripts and over the ones production routes to music (the ordinary
  floor is on the latter: a misheard "play" is the parser's loss),
  and in production mode with the dialog on and off.

### Lyrics (`domovoi/lyrics/`, `workers/lyrics_*.py`, `handlers/shared/lyric_search.py`)

Lyrics are shown in the players (line by line when they are timed) and are
a way to ask for a song ("play the song that goes …"). They are the
household's: served on the household tier only, never logged, never on an
open page, the realtime socket or the core snapshot (counts and states
only).

* **Storage (V021).** `track_lyrics` holds one row per library track, with
  three sources in the owner's order: the owner's own `.lrc` beside the song
  (same base name, any case, names compared in Unicode NFC; an unambiguous
  "Artist - Title.lrc" too, which a `.lrc` of Domovoi's own never hides),
  the lyrics inside the file (ID3 SYLT/USLT, Vorbis LYRICS/UNSYNCEDLYRICS/
  SYNCEDLYRICS, MP4 `©lyr`, WM/Lyrics, APE — the first TIMED one, else the
  first with words; LRC-formatted text counts as timed, and a SYLT frame
  synced by syllable is joined into lines), then LRCLIB. A `.lrc` that is
  not LRC is read as plain lyrics, its ID tags left out.
  What is SHOWN is derived, never written: the owner's `.lrc` whatever it
  holds, else timed beats plain, and within a kind the file's tags beat
  LRCLIB (generated columns + the view `track_lyrics_shown`). Timed lyrics
  are `[[ms, "line"], …]` with the file's `[offset:]` applied.
  `track_lyric_lines` is lyric search's index. Each of the three workers
  writes only its own columns, so they never undo each other.
* **`lyrics_scan`** (always on, local disk only, every 5 minutes): lists each
  folder once per tick, re-reads a song only when its own or its `.lrc`'s
  size or change stamp changed (the mtime; on POSIX the later of mtime and
  ctime, so a chmod that makes a file readable is seen), in batches of 100
  inside `sidecar.SIDECAR_LOCK`, at most 120 s a tick. A file it cannot
  read gives no verdict (a song read before keeps what was stored; it is
  tried again next tick). It never writes a file.
* **`lyrics_fetch`** (LRCLIB, opt-in): its default follows the internet
  answer (`PROFILE_DEFAULTS`: on for always and sometimes, off for never,
  off while unanswered; a hand-set value wins), and it re-checks that, the
  answer itself, the connectivity probe and shutdown before every request
  (`egress` choke point, `clients/lrclib.py`: ~1 request/s, the Domovoi
  User-Agent, 2 MiB cap, no retries; an answer too big for the row is
  recorded as `save:too_large` before anything is sent to the database). It
  asks `/api/get` by title, artist,
  album and length, then `/api/search` accepted only within −2…+3 s and on
  matching names. Only an ANSWER stamps a row (a rate limit, an outage or
  the internet turned off leave it as it was); "not found" is asked again
  after 28 days, doubling to 112. Songs played in the last 30 days go first.
* **The `.lrc` writer** (`lyrics/sidecar.py`, run by `lyrics_fetch`):
  LRCLIB's TIMED lyrics are also saved as `<stem>.lrc` beside a song that
  has none — and never for a song whose lyrics come from the household's
  own `.lrc`, an "Artist - Title" one included (`lyrics_write_lrc`, only
  while LRCLIB is on), marked `[re:Domovoi]` and recorded by its sha256. A
  song renamed since (a plugin re-filing a download) gets a new file under
  its new name. A file is Domovoi's own only
  when the name AND the hash match what it wrote: every other `.lrc` is the
  household's, read as source 1 and never written; Domovoi's own file that
  the household edits or deletes is left alone for good. New files go
  through an exclusive temp file and a hard link (never clobbering); a
  refresh re-checks ownership right before `os.replace`. Nothing is ever
  deleted or renamed. The library indexer ignores `.lrc`.
* **`lyrics_index`** (always on, every 10 s) keeps `track_lyric_lines`
  current: every distinct shown line and every pair of consecutive lines,
  normalized by `spoken_names.lyric_words`, with how often it is sung.
* **Lyric search** (`library_match.resolve_lyrics` → `lyric_search.py`):
  candidate lines through the trigram GIN index (`<%`; for a phrase of up
  to five words a strict look at 0.55 first, the wide one at 0.45 only when
  the strict one finds fewer than the 80 lines the scorer reads — provably
  the same answer, much faster for short phrases of common words), then a
  word
  alignment that tolerates a word left out, added, swapped or misheard,
  weighted to the chorus (a line sung once counts 0.97). The same play
  (0.90) and ask (0.75) bands as names, the same did-you-mean dialog. Three
  modes: **explicit** ("play the song that goes …", the first fast paths of
  music, also with the artist named — "the song by X that goes …", "the X
  song that goes …", "… by X" — read with and without that artist as a
  filter; and the tool router's `lyrics` argument; a song the library lacks
  goes to an installed streaming provider while online, as any "play …"
  did before; before that, `handlers/shared/lyric_guess.py` asks the
  house's Ollama for up to three guesses, tried against the library and,
  where LRCLIB is on, checked against its lyrics), **identify** ("what's the
  song that goes …": names it and offers to play it), and **fallback** — the
  last resort of `MusicHandler._play`, after the spoken-name resolver and
  MPD's tag and file-name searches found nothing and before the podcast /
  streaming cascade: it plays only an EXACT phrase of six words or more and
  otherwise at most asks. `lyrics_search_enabled` switches all three off.
* **The web** (`web/backend/api/lyrics.py`): `GET
  /api/music/library/{id}/lyrics`, `/api/music/now-playing/{room}/lyrics`
  (the room's MPD position with the lyrics, for room playback) and
  `/api/music/lyrics/status` (the Jobs card), all `require_device_read`
  and `no-store`; the `lyrics.changed` channel carries counts only. Players
  follow local playback on their own clock and a room on MPD's elapsed time
  re-anchored by the 2 s poll, with a per-room timing nudge.
* **The gate** (`scripts/eval_lyric_search.py`): a held-out request set
  built from the household's library and LRCLIB, kept outside the repo
  (it holds real lyrics), measured once and never used to tune anything.

### Music in another room (`handlers/music_rooms.py`, `handlers/shared/rooms.py`, `room_music.py`)

A music command may end with a place: "play jazz in the garage", "put
Weezer on in the office", "stop / pause / skip / turn it up in the
garage", "what's playing in the garage", "… in here", "… everywhere"
(a shared queue, see Groups below), a named group ("… upstairs"), or
say it first: "in the garage, play jazz". Three of `MusicHandler`'s fast
paths read them, after the lyric paths (a lyric is read whole) and before
"play X by Y" and the `^play (.+)` catch-all, so the catch-all no longer
searches for "jazz in the garage" in the asking room. Never an early
commit (open slots); a pause before the place still commits a closed
control ("stop the music … in the garage") on its short hold, as before
(owner decision 2026-10-15: the controls stay instant). Tip for people:
to stop, pause or skip in another room, say the room first ("in the
garage, stop the music").

* **Which place.** `rooms.household_rooms` lists the house's rooms: every
  room id in `satellites`, `mpd_rooms` or `satellite_pairings`, plus the
  rooms connected now (room-mode phones and laptop satellites included;
  the chat mic's `phone-…` ids never). A place matches a room's id or its
  label from Settings → Rooms, with "the", case, spaces/underscores,
  a plural or possessive "s" and word order forgiven — nothing fuzzier.
  Every split of the words is tried, the longest place first; a place
  that is no room and doesn't sound like one ("the boys in the band",
  "live at carnegie hall") leaves the turn to today's paths unchanged.
  Satellites sharing a label: the connected voice satellite with a player.
* **Song or room.** A play whose whole object is a sure name in the
  library (the spoken-name resolver) is that name, here — unless the words
  before the place are a name too, when Domovoi asks ("Did you mean
  Dancing in the Garage by …? Say no to play dancing in the garage
  instead.", the `core.music_room_or_title` yes/no). "play in the garage"
  (no words before the place) is always the song.
* **The rules.** Another room: a satellite connected without a pairing
  token may only pause, resume, skip, go back or ask what's playing, and
  only while that room is actively playing (the guest rule,
  `guest_queue.py`); a play, a stop or a volume change there is refused,
  as intercom and drop-in refuse it. A play, resume, skip or
  volume change needs the target's satellite connected. A play in a room
  without a running music player starts one (`mpd_provisioner.ensure_room`
  by the room's own id — one container per room, as the container guard
  expects — and only for a room the house has). `/v1/intent` has no
  satellite to reach and says so. An unknown room that sounds like one
  ("the attic") is answered with the rooms the house has.
* **Doing it.** The command runs on a copy of the turn's context with the
  target's `room_id` (`Context.asked_from_room` = where it was asked, so a
  "did you mean …?" parks `play_room` and its answer plays there too);
  the target's `music_start` / `music_stop` and `set_volume` go to ITS
  satellite (`room_music.deliver_later`, beside the reply, through the
  same `dispatch_music` the dashboard's casts use), and the reply is said
  where it was asked ("Playing Weezer in the garage, shuffled."). The
  asking room's own music resumes after the turn as after any other.
  Playlists go through too ("play my road trip playlist in the garage").
* **Groups** (1.3.0, `music_groups.py`, V060): rooms that share one
  queue. One room's MPD is the HOST, and
  each MEMBER's satellite plays the host's stream (no new container, no
  satellite change). `clients/mpd.get_mpd_client_for` and
  `mpd_stream_url_for` route a member to its host, so "play X", skip,
  queue edits, pause and resume in any room are the group's; NOW_PLAYING
  stamps, `music_pause` and Up next's target are kept by the host;
  `own_mpd_client` / `iter_mpd_clients` see each player once (rescans,
  the listen logger and Up next's extender, which skip members). Joining
  pauses the member's own player (its queue kept). "Stop" in a room leaves
  the group (`MusicHandler._leave_group`; `sdk.playback.stop` too); the
  host leaving hands the queue (files, place, Up next session, a person's
  pause) to the earliest member. A member's `music_failed` never pauses
  the host. The sweeper ends a group whose host's player stopped (two
  looks) and drops a member offline 30 minutes. Named groups (lasting
  sets of rooms) are places for `rooms.read_place` (kind `group`; a
  room's name wins) and need no "in" (`music_rooms.GroupPlacePattern`,
  which matches only a group the house has). Voice: "play X everywhere /
  upstairs / in the north wing", "play this in the office too", "share
  this with …", "join the kitchen", "leave the group", "just in here",
  "which rooms are playing this". "Stop" in a room of a group stops the
  whole group and ends its shared queue (`MusicHandler._stop_group`), as
  pause pauses it; "stop here" / "stop the music in here" / "… in the
  office only" stop one room, which leaves (`STOP_HERE_RE`,
  `STOP_ONLY_RE`; owner 2026-11-15). Memory is the truth; the tables mirror
  it for the web process (now-playing and the queue show `group`) and for
  a restart.
* **Listen along** (1.5.0, `music_listeners.py`, V089): a paired phone at
  home plays a room's music itself, as a LISTENER keyed by its
  `device_id` — never a member, so routing (`host_of`), voice, the
  hand-off order and "the last room plays on alone" are untouched, and a
  listener neither keeps a shared queue alive nor ends one. Join records
  the host of what the room hears; the phone plays that player's live MP3
  stream (`own_stream_url_for`'s port through
  `lan_address.stream_url_for_phone`, always on the address it dialed:
  unlike a satellite's, `MPD_HTTP_BASE` never changes what a phone is
  given, since the apps play only a stream on the paired house's host), so a skip, a new
  "play X" or a queue edit reaches it with no resync, a second or three
  behind the rooms. A hand-off (`music_groups._hand_off`) moves the
  listeners to the new host, and so does a room playing alone joining
  another room's shared queue; a member room leaving, or the dashboard
  ending the shared queue, doesn't. A person's stop reaching the host (the
  voice reply's `music_stop`, `room_music.dispatch_music`) marks them
  `stopped` (`ended` for a skip past the last song, whose reply carries
  `data.queue_ended`); the host's player found stopped by itself for a few
  seconds (the sweeper, `music_groups.upkeep` ending a group, or a
  heartbeat) marks them `ended`; each phone hears it on its next 15-second
  heartbeat. The end of a join and every heartbeat check the host again
  (`music_listeners.follow`). At most 32 phones listen at once; device ids
  must have the devices tier's shape. A phone with no heartbeat for 60 s
  is dropped; a restart reloads the mirror and gives each phone 60 s from
  boot. Memory changes never wait; each mirror write then copies memory as
  it is (`_sync`), so racing changes can't leave a row behind. Household tier only (a guest
  phone can't listen along in 1.5.0), home network only (away chat has no
  op for it). The cards and the group list carry
  `listeners: [{device_id, name}]` from the mirror; `name` is
  `music_listeners.listener_name`: "Sam's phone" (or "Sam's browser")
  for a device linked to a person (`devices.owner_person_id`), else the
  device's own name, else "A phone".
* **Podcasts and audiobooks** (`handlers/spoken_audio_rooms.py`, the
  first fast path of `spoken_audio` at band 270, which would otherwise
  read the place as part of a show's or a book's name): "play the latest
  episode of X in the garage", "play the audiobook X in the office",
  "resume the podcast in the kitchen", "play my audiobook in the office"
  ("play my audiobook" alone is now a resume, not a music search). The
  same place reading and checks (`handlers/room_commands.py`, shared with
  music); a show or book whose whole name ends in the place, and whose
  words before it name nothing else, is that show or book, here. It plays
  with the target room's own resume position for the person (positions
  never roam) and without the asking conversation's session; only
  commands that start playback take a room. Radio stations by voice don't:
  the radio plugin's paths (band 280) take the place as part of a station's
  name. A station is played in another room from the plugin's Stations page
  or a phone, through a plugin route that checks the room with
  `sdk.playback.ensure_room` (SDK 1.10).
* **Everywhere.** A stop or a pause applies to every room that is playing;
  a play is "one room at a time".
* **The tool.** The `music` tool's optional `room` argument takes the same
  place for phrasings no fast path reads.

### Printing and scanning (`domovoi/printing/`, `handlers/printing.py`)

Network printers (IPP Everywhere, AirPrint, Mopria) and eSCL scanners, with
no drivers and no CUPS. The core owns it, because voice needs it; the web
proxies its routes (`/v1/printers`, `/v1/print`, `/v1/scan` →
`web/backend/api/printers.py`), resolving Files and Documents paths itself.

| Module | What it is |
|---|---|
| `ipp.py` | Our IPP/2.0 codec: every value tag incl. collections (`media-col`), `rangeOfInteger` and `resolution`; a strict, capped decoder |
| `http11.py` | A small HTTP/1.1 client: the vetted address only, `Content-Length` bodies, the TLS certificate pin checked before anything is sent |
| `client.py` | The IPP operations: Get-Printer-Attributes, Validate-Job, Create-Job + Send-Document (Print-Job fallback), Get-Job-Attributes, Cancel-Job, Identify-Printer |
| `lan_target.py` | The LAN-only check every address passes (the home subnet only; docs/SECURITY_PRIVACY.md) |
| `mdns.py`, `discovery.py` | A one-shot mDNS look (group mode and legacy unicast at once), saved printers followed by UUID, the /24 sweep on "Look again", typed addresses |
| `capabilities.py`, `options.py` | What a printer can do, its status in plain words and its supplies (`printer-supply`, else `marker-*`); options resolved against it, paper by country, the format to send (PDF, else PWG Raster, else URF) |
| `raster.py` | PWG Raster and URF encoders, back sides per `sheet-back`, and an independent strict reader |
| `render.py`, `render_worker.py`, `templates.py` | Page drawing in a short-lived worker process with a time limit: pypdfium2 for PDFs, ReportLab for the test page, text, tables, pictures and scan PDFs (DeviceRGB only) |
| `jobs.py`, `store.py` | Preview, limits, send, follow, cancel, the job log (V033) and spoken failures |
| `escl.py`, `scans.py` | The eSCL client and scan sessions into `Documents/Scans/`; `register_reader` is the seam for reading a scanned page's text; nothing registers a reader yet (letters from photos go through Chat, below) |
| `routes.py` | The tiers: device read, device, admin |

The `printing` handler (band 222) owns "print …", "scan this", the ink and
paper questions and "set up the printer"; every voice print confirms first.
The `documents` handler (band 225, `domovoi/voice_docs/`) reads a household
document aloud in parts and takes a letter by dictation into a chat draft
saved in Documents → From Chat; it shares this package's Documents lookup.
Three core workers (`workers/printing.py`): printer status every 10
minutes, jobs in flight every 15 seconds, and the 90-day job log plus
forgotten scan sessions.

### Chat, documents, lookups and help

Source: `web/backend/api/chat*.py`, `domovoi/doc_extract/`, `domovoi/doc_qa/`,
`domovoi/lookup*.py`, `domovoi/help_desk/`. Chat is a feature of the **web process**, not of the voice router. The
app's One Chat has two places a chat can run: **on this phone** (an on-device
model that never calls the server) and **on home server**, the threads
described here, which every paired device shares.

* **Threads.** `web/backend/api/chat.py` (`/api/chat`) keeps `chat_threads`
  and `chat_messages` (V007) in Postgres and streams each reply as
  server-sent events straight from the local Ollama: the chat model, or the
  vision model when the message carries pictures (stored under
  `~/.domovoi/chat_uploads/`, shown to no other model). A title is the first
  five words of the first message, then a title of at most five words the
  chat model writes in the background after the first reply; a name a person
  gave is never written over (V034, `domovoi/chat_titles.py`). Rename,
  archive and search (`GET /api/chat/threads?q=`) are thread calls; pinning
  is kept on each phone. Deleting a thread deletes its pictures and
  documents. With AI features off, sending is refused and the Chat page is
  hidden. The household's conversations are read at the device-read tier.
* **Voice in a thread.** The app's chat mic posts a recording to the core's
  `POST /v1/phone/voice` (`domovoi/phone_voice.py`), which answers it like a
  satellite turn (speech-to-text, voice identification, the same router,
  text-to-speech) without registering a satellite session, and writes both
  rows into the thread with `source = 'voice'` (V025). Spoken chat mode (§2,
  step 4) is a separate path through the Letta agent.
* **What a send does, in order** (`_answer`): a request to write a resume,
  cover letter or letter, to revise the chat's draft, or to print it is a
  draft turn (below); a thread with documents is answered from them; photos
  that ask what a letter says go to the letter reader (below); a question
  about Domovoi that the help desk holds an answer for is answered from the
  help; a lookup request goes to the lookup flow; anything else goes to the
  model.
* **Documents (V036, V038).** A chat takes a PDF, Word (.docx),
  OpenDocument (.odt), Excel (.xlsx), CSV, text or markdown file.
  `domovoi/doc_extract/` reads it in a short-lived worker process with a time
  and memory cap into labelled parts (a page, a section, 40 spreadsheet
  rows); the file is somebody else's bytes, so zips and XML are screened and
  nothing opens a network connection. `domovoi/doc_qa/` cuts the parts into
  passages, ranks them with a BM25 of its own and builds a prompt in which
  the passages are a marked block of data, never instructions; the reply is
  then checked, so only citations of passages that were given survive, and
  "I couldn't find that in the document" is recognized. A summary of a
  document longer than one pass is a **job** (`chat_doc_jobs`,
  `web/backend/api/chat_doc_jobs.py`): it reads the document part by part,
  waits while a voice turn is being answered (`GET /v1/voice/activity`),
  keeps its notes as it goes, and can be stopped and carried on. The
  attachment and the text read from it stay on the server
  (`~/.domovoi/chat_uploads/documents/`) with the chat. A phone can ask the
  server only to read a PDF's text (`POST /api/chat/documents/extract`,
  nothing kept) or to run a private summary job that lives in the web
  process's memory and is deleted when it ends.
* **Videos (V064).** A home-server chat takes one short video a message
  (`web/backend/api/chat_videos.py`: MP4, MOV or WebM, up to 3 minutes and
  2 GB). The core's `media_understanding` worker (`domovoi/media_understanding/`,
  which took over from the 1.4.0 `chat_video` worker in 1.5.0; the job
  itself is `domovoi/chat_video/`) watches one
  video at a time in the house, at the lowest priority and pausing for any
  voice turn: it transcribes the sound with the server's speech-to-text and
  has the vision model describe a few frames, then writes a summary into
  the chat. The video and its frame grabs are deleted once it has been
  watched; only the text stays. It needs ffmpeg on the server.
* **Exact sums and heads-ups.** The model is not asked to add up numbers it
  was given. For "calculate exactly" over a spreadsheet or a long document it
  only lists the numbers or dates the question needs, each with the passage
  it came from; the app reads them under a strict allowlist, checks each
  against its page, and does the sum, average, difference or days-between
  itself (`domovoi/doc_qa/calc.py`). Anything it cannot read with certainty
  refuses the whole calculation in a fixed sentence that names the entry.
  Before a result the app knows is shaky (a scanned page, another language, a
  sum spread through a long document, a rewrite of the whole thing, a blurry
  or handwritten photo) a short heads-up card says so, decided from the
  wording and the documents by code, never by the model, and from a measured
  table (`domovoi/doc_qa/headsup.py`, `chat-weak-spots.json`); the card shows
  once per chat per kind and can be silenced on each device.
* **Drafts (V039).** A home-server chat can write a resume, a cover letter or
  a letter when asked, and revise it ("shorter"). The model writes markdown
  in a fixed skeleton for the kind; it never lays anything out. Our own
  template code (`domovoi/drafts/`: templates, line breaking and pagination,
  a PDF writer on ReportLab and a .docx writer on python-docx, and a
  word-level diff between versions) turns a version into a file, and the same
  rules run on the phone. `web/backend/api/chat_drafts.py` keeps every
  version in `chat_drafts` and `chat_draft_versions`, which are deleted with
  the chat. A file exists only when a version is saved: into Documents →
  From Chat, through the Documents write policy (the per-device block and the
  secret-name filter), then read back and compared with the draft; "print it"
  goes through the printing preview. The Liberation fonts (SIL Open Font
  License 1.1) sit in `domovoi/drafts/fonts/` beside their licence text.
  Nothing is sent anywhere. These routes need no model, so saving works with
  AI features off.
* **Letters from photos.** Photos in a home-server chat that ask what a
  letter says or what to do about it (`domovoi/doc_qa/letter.py`,
  `web/backend/api/chat_letters.py`) are read in steps: the vision model says
  printed or handwritten, transcribes each photo, and the chat model explains
  the transcript in plain words that name no figure. Every date and amount
  shown is a sentence quoted from the letter's own transcript, under its
  photo, and a reference number is shown only character for character, so a
  wrong figure cannot be displayed. The chat keeps the transcript (the
  household's own chat, which already holds the photo) and deletes it with the
  chat. A phone whose own model cannot read photos sends one to
  `POST /api/chat/letters/read`, which reads it in memory and keeps nothing.
* **Lookups (V037).** A chat may look things up, with permission. The model
  can only propose one (`LOOK_UP: <words>` or `READ_PAGE: <https address>`;
  common phrasings such as "look up …" skip the model) and the chat decides
  what happens. Sources register under the `lookup-source` capability
  (`domovoi/lookup.py`; `ctx.add_lookup_source` for a plugin) in three
  classes, asked in this order: **local** (Domovoi's own help and an
  allowlisted offline library such as Kiwix; they never leave the box, so
  they need no permission and work with the internet answer "never"),
  **api** (Wikipedia and Wikidata) and **web** (the other search engines, or
  the household's own search). The core fixes a source's class when it
  registers, so a plugin cannot move itself up. Anything that would leave the
  house shows a permission card first (allow once, allow in this chat, not
  now; `chat_threads.internet_allowed`, or the household's "always allow"),
  and every byte that does leave goes through `domovoi/egress.py`. Results
  are data: the model is given at most three passages in a fenced block, told
  to answer only from them, and the sources line under the reply is written
  by code. The query words are not logged. `domovoi/lookup_web.py` holds the
  internet sources; the phone app follows the same rules and reaches them
  through `POST /api/chat/lookup`. See
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#looking-things-up-chat-lookups).
* **The help desk** (`domovoi/help_desk/`, V035). Domovoi answers questions
  about Domovoi from what it knows for certain: the manual, `FAQ.md`,
  `TROUBLESHOOTING.md`, the dashboard's error-code entries and the help
  file an installed plugin names in its manifest, cut into passages and
  searched with a small BM25 of its own. It is a local lookup source, so it
  needs no permission and works with AI features off.
  `GET /api/help/search` (the "?" in the top bar) is that search alone, with
  no model. In chat, a question about Domovoi whose answer the help holds
  (and any thread titled "Help: …") is answered from the passages found and
  ends with the sections they came from, written by code; when the help
  does not cover it the reply is "The manual doesn't cover that." Live facts
  (version, rooms, the internet answer, plugins) and redacted, read-only
  summaries of the system's own records back "what is wrong?" questions, and
  "Report a problem" builds a summary the person reads and copies: nothing is
  sent or kept. By voice, the `help_desk` handler (band 106) speaks the best
  passage's first sentences and ends "The full answer is in the manual."
  It asks nothing and sends nothing (the send-to-your-phone offer was
  removed in 1.5.0). The send path it used (`domovoi/help_desk/delivery.py`,
  `help_deliveries`) now carries only a voice photo search's results to the
  asker's own phones.

### Server identity and the signed file channels (`domovoi/server_identity.py`)

Each install has an Ed25519 key pair (`~/.domovoi/server-identity.json`,
0600); its fingerprint (`SHA256:…`) is shown on the dashboard and baked
into prepared satellite images. It signs two things. A **challenge** on
`GET /v1/health?challenge=` (optionally bound to the address the caller
dialed), so a satellite can tell its own server from anything else on port
6370. And the **file-channel manifests** satellites mirror: code
(`/v1/satellite-code`), plugin payloads (`/v1/satellite-plugins`), sounds
(`/v1/sounds`), trained wake models (`/v1/wake-models`) and the shared wake
base models (`/v1/wake-base`). Each has a `manifest.sig` envelope carrying
the list, a per-channel `serial` and `issued_at`, so a pinned satellite
refuses a list its server did not sign and an older list replayed to it.
The plain `manifest` endpoints remain for devices that predate signing.

A new room device set up with the server address left blank asks every
Domovoi server it finds for approval and joins only the one that proves it
knows the six-digit code the device shows, through a SPAKE2 exchange over
the room socket (`satellite/pairing_proof.py`, imported by the core too;
V062). The health challenge's `pairing_proof` line, signed with the rest,
says which exchange the server speaks, so it cannot be stripped on the way.
Threat model:
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#asking-every-house-an-approval-the-device-can-check-140).

### Media understanding (1.5.0)

What Domovoi works out about the photos and videos in Pictures and Videos
(user guide: [PHOTOS_AND_VIDEOS.md](PHOTOS_AND_VIDEOS.md)). Code in
`domovoi/media_understanding/`, tables from V078.

* **Catalogue.** The `media_catalog` poll worker walks the libraries by
  `stat()` alone (hourly, and after a rescan) and keeps one `media_items`
  row per image or video, with a fingerprint (size plus the first and last
  1 MB) so a moved file keeps its results. Excluded folders
  (`media_excluded`) are never entered.
* **Runner.** `media_understanding` (`runner.py`) is the one background
  job, built on `VoiceFirst`: chat videos first, then the backlog in the
  night window, and by day only new arrivals. Each analyser is a registered
  stage with saved progress (`media_item_stages`), so a restart carries on;
  an item gets three attempts. `budget.py` times the vision model and sets
  the frames per video (adaptive, or an admin's manual cap). Switches live
  in `household_settings` key `media_understanding` (`switches.py`).
* **Analysers.** Photos: `photo_date` (EXIF date and, with places on, GPS
  and the town from the offline GeoNames list, `geocode.py`) and
  `photo_caption` (caption, tags, text by Tesseract). Videos: scan, faces,
  transcript, frames and summary (`videos.py`). Faces: `faces.py` and
  `face_engine.py` (YuNet and SFace on ONNX Runtime), fetched once by
  `face_models.py`.
* **Tables.** `media_items`, `media_frames`, `media_segments`,
  `media_summaries` (all deleted with the item), `media_faces`,
  `face_groups`, `face_denylist` (tied to no person; kept when faces go
  off), `media_runner_state`.
* **Search.** Each item's words (tags, captions, text, names, transcript,
  summary, place) are one `search_doc` tsvector with a GIN index, and file
  and folder names have a trigram index. `search.py` turns a person, a time
  and a place out of the question with plain code, not a model.
  `GET /api/media/search`, the `media_search` voice handler (band 305), the
  chat step (`ask.py`) and room screens all use it. There is no vector
  extension; faces are compared in the core.

Routes and fields: [API_REFERENCE.md](API_REFERENCE.md#35c1b-photos-and-videos-media-understanding-150).

---

## 7. Realtime: how a DB change reaches the dashboard

The web backend (`web/backend/realtime.py`) runs two cooperating tasks:

* a **poll loop** that snapshots Postgres + the core's admin snapshot every
  1.5 s (`WEB_POLL_INTERVAL_SEC`), diffs against the previous snapshot, and
  pushes change events to subscribed dashboard WebSockets;
* a **LISTEN task** holding one long-lived asyncpg connection that `LISTEN`s
  on every mapped NOTIFY channel and, on a notification, triggers the matching
  snapshot immediately — sub-second freshness for things like acquisition
  status flips.

The contract on the write side is **commit-coupled NOTIFY**: mutation sites
call `SELECT pg_notify('<channel>', '<reason>')` *in the same transaction* as
their UPDATE/INSERT. Postgres delivers NOTIFY only on COMMIT, so a rollback
never produces a phantom event.

Core channels map NOTIFY → realtime like `acquisitions_changed →
acquisitions`, `playlists_changed → playlists`, `library_changed →
library.indexer`, `library_cover_changed → library.cover` (a track's cover version moved, V059),
`wake_words_changed → wake_words`, `timers_changed →
timers` (a timer set, cancelled or fired), `chat_changed → chat.changed` (a
thread or message written, so a second open dashboard's list stays fresh),
`plugins_changed` (the plugin registry), and more. One channel has no NOTIFY: `files` (the filesystem
libraries, which have no DB index) counts the web's own writes and, on the
poll tick, folder-mtime changes under listings someone is viewing
(`web/backend/api/listing_cache.py`). Enabled plugins add their own pairs via manifest
`[[realtime]]` entries — the web process wires them from the manifest JSONB in
the `plugins` table and **never imports plugin code**.

The poll loop stays authoritative: LISTEN is an accelerator, not a
replacement. A missed notification is caught by the next 1.5 s poll.

The plugin registry is the exception: nothing polls it. The web re-reads it
on every `plugins_changed`, once each time its LISTEN connection
(re)connects (whatever changed while nothing listened), and after every
plugin action it proxies to the core, before answering. A change to the
plugin channel set adds and removes listeners on the live connection; it
never reconnects, so a `plugins_changed` sent meanwhile is not lost.

---

## 8. Configuration

Three layers, all visible in code:

1. **`Settings`** (`domovoi/config.py`) — a pydantic `BaseSettings` loaded
   from environment variables and `domovoi/.env` (pinned to an absolute path
   so it loads regardless of cwd). This is the single source of typed config
   for the core; the web process imports the same object for shared values.
2. **`FieldSpec` registry** (`domovoi/config_schema.py`) — the editable-config
   layer for the dashboard's settings UI. Each spec names a real `Settings`
   field (a test asserts they never drift) and adds a label, group, tooltip,
   bounds, a `section` (`common`, or `advanced` behind a warning fold), and a
   **tier** describing how a change applies:
   * `hot` — mutate the live singleton; consumers re-read per tick/call.
   * `reapply` — mutate + run registered reapply hooks (below).
   * `restart` — persisted to `.env` (via `domovoi/config_env_writer.py`) but
     read only at startup; the API reports it in `restart_required` and the UI
     badges it.
3. **Reapply hooks** (`domovoi/reapply.py`) — `tier="reapply"` fields run
   registered callbacks after the settings mutation (reset the TTS client,
   reset the Ollama client, re-set the log level) instead of the endpoint
   hardcoding which subsystem each field pokes. Hooks are deduped per write
   batch, and a hook failure never aborts the write. Plugin config fields go
   through a parallel per-slug registry
   (`domovoi/plugins_runtime/config_bridge.py`, the `ctx.on_reapply` path).

Satellites have their own TOML config (`satellite/config.toml.example`,
installed to `~/.domovoi/config.toml` on the Pi). The dashboard edits it
remotely: the server pushes a `set_config` frame; the Pi merges changes
preserving comments, writes a `.bak`, and self-restarts.

### The internet answer, and the egress choke point

`INTERNET_ACCESS` (`always` | `sometimes` | `never`, unset by default;
[INTERNET.md](INTERNET.md)) does two jobs.

* **It sets defaults.** `config.PROFILE_DEFAULTS` lists the settings that
  follow the answer (the news worker, MusicBrainz names, podcast
  downloads, the library enricher, the extra voices). A model validator
  fills each one only when nobody set it — not in the environment, not in
  `.env` — so a hand-set value always wins; Settings → Privacy → Internet can hand a
  field back by commenting its `.env` line out. Unset fills nothing.
* **It is a gate.** `domovoi/egress.py` is the one place the answer is read
  (process environment, then `domovoi/.env`, cached on the file's mtime),
  in both processes, so the core and the web process never disagree. Under
  `never` every way out goes through it:
  * `net_safety.check_outbound_url` asks it first, so every caller of the
    outbound-URL check (feeds, streams, ICY, add-by-URL, a model registry)
    refuses a non-local host before any DNS lookup;
  * the SDK's and the web plugin host's HTTP clients carry its request
    hook, so plugins are covered without an edit;
  * the paths that never went through `net_safety` call it directly:
    `egress.require_destination(url)` for a URL,
    `egress.require_internet("what")` for egress without one (a SearXNG
    search, `git fetch`, a docker build, pip). The connectivity
    probe stops dialing (`reason: turned_off`), which closes every
    `ctx.online` path too.

  A refusal is `egress.InternetTurnedOff`, a subclass of
  `net_safety.UnsafeOutboundURL`, so existing `except` clauses refuse rather
  than crash; HTTP routes answer `egress.http_exception()` (`409`,
  `X-Domovoi-Refusal: internet-off`). The rule that comes with it: a
  refusal is never recorded as a permanent failure (no feed marked dead,
  no track "no match"). "Local" means no DNS and no guessing: an IP literal
  in a private, loopback or link-local range, `localhost`, a single-label
  name, or a `.local`/`.lan`/`.home.arpa`/`.internal` name. The SearXNG
  container follows the answer through the `internet_access` reapply hook
  (`domovoi/searxng_service.py`), never at boot.

---

## 9. Invariants

These are load-bearing. Tests enforce most of them; breaking any of them is a
bug even if nothing fails immediately.

* **Local-first.** Every handler declares
  `requires_network: "no" | "degraded" | "yes"`. Anything not `"no"` must
  implement `fallback_offline()` — enforced by
  `domovoi/tests/test_registry.py`. The router consults `ctx.online` (fed by
  the connectivity probe) and applies the offline gate described above. The
  house keeps working when the internet doesn't.
* **One way out.** Anything that can reach past the house network goes
  through `domovoi/egress.py` (directly, or via `net_safety`, the SDK's
  HTTP client or the probe), so `INTERNET_ACCESS=never` means none of it
  leaves. A new outbound path that skips it is a bug.
* **Intent logging is non-optional.** Every routed turn writes one
  `intents_log` row AND one `conversation_log` row, centrally in
  `router._persist_turn`. No routing path may skip it.
* **The DB is migration-only.** Core: Flyway, append-only, `V001` frozen.
  Plugins: own schema, own runner, checksummed, both DBs. Nobody mutates
  schema at runtime.
* **Tests must use the test DB.** `domovoi/tests/conftest.py` takes
  `TEST_DATABASE_URL` (or derives `<dbname>_test` from `DATABASE_URL`),
  stops when neither is set, and refuses a database whose name doesn't end
  in `_test` (`domovoi/tests/db_guard.py`). It also forces `USE_STUBS=true`,
  making Whisper/Ollama/TTS deterministic fakes.
* **MPD is lazy-provisioned per room** by `domovoi/mpd_provisioner.py`; the
  `mpd_rooms` table is the source of truth for port/container assignments.
  Not in the compose file.
* **Handler ordering is correctness.** Priority bands are explicit; greedy
  catch-all patterns must sit in the last band (900+) or they silently poach
  other handlers' phrasings. Plugin bands are contract-checked at install.
* **DLL bootstrap order (Windows host).** `domovoi/bootstrap.py` registers
  NVIDIA DLL directories **before** anything imports
  `ctranslate2`/`faster-whisper`. Import order in `domovoi/main.py` is
  deliberate; the plugin loader asserts `bootstrap.dlls_registered` before
  importing any plugin module, so a reordering fails loudly at boot.
* **`NullPool` stays** in `domovoi/db/session.py`. One connection per session:
  sidesteps cross-event-loop reuse errors in tests (Windows
  ProactorEventLoop) and stale-socket pain after a Postgres restart. This is
  a low-QPS homelab service; the ~5 ms per-connection overhead is immaterial.
* **Single process, single loop.** Registries, worker state, and `app.state`
  caches are in-memory and not thread-safe by design. Durability belongs in
  Postgres (queue tables, commit-coupled NOTIFY), not in the bus or in RAM.
* **Commit-coupled NOTIFY.** `pg_notify` fires in the same transaction as the
  data change, never after or outside it.
* **Web process stays out of the plugin runtime.** It reads plugin state from
  the `plugins` table (manifest JSONB) and talks to core over HTTP. It never
  loads handlers, workers or the SDK; the only plugin code it imports is each
  enabled plugin's `web` module, behind the import guard in
  `web/backend/plugin_host.py` (plugin code may reach `domovoi.webkit` only).
