# Domovoi core service

The core service package. It answers by voice (speech to text → intent
routing → handlers → text to speech, with WebSocket streaming for the
satellites) and in chat, reads documents, looks things up, prints and
scans on the home network, keeps the library and the household's data in
Postgres, runs the background workers, and hosts the plugin runtime. This
README is the package-internals reference — run-it and use-it
documentation lives in the repo-root `README.md` and `docs/`; repo-wide
conventions live in `AGENTS.md`. The package map near the end says where
each part lives.

## Run locally (Windows, PowerShell)

The Domovoi server's `pyproject.toml` lives at the **repo root** (one level above this directory), so `pip install -e` and `python -m domovoi.main` must be run from there. Docker commands run from this directory where the compose file lives. This page is the quick version; [docs/CONTRIBUTING.md](../docs/CONTRIBUTING.md#development-setup) has the full setup, and a Windows PC that runs Domovoi from the installer is a different thing ([docs/WINDOWS_HOST.md](../docs/WINDOWS_HOST.md)).

```powershell
# From the repo root (one level up):
cd ..

# 1. Install Python deps (Python 3.11+)
pip install -e ".[dev]"

# 2. Make domovoi/.env on a fresh checkout (random database password and the
#    two helper-container secrets; compose refuses to run without them).
#    An existing .env is never touched.
python -m domovoi.env_bootstrap

# 3. Bring up Postgres + run migrations (switch to domovoi/ for compose)
cd domovoi
docker compose up -d postgres
docker compose run --rm flyway

# 4. Start the app natively from the repo root (the speech models run on a
#    GPU with CUDA, or on the CPU: see below; the app itself is not containerized)
cd ..
python -m domovoi.main
```

Or in one shot (scripts handle the cd dance for you):

```powershell
./domovoi/scripts/dev.ps1
```

## Run locally (bash / git-bash)

```bash
./domovoi/scripts/dev.sh
```

## Smoke test

`POST /v1/intent` is on the device tier: after first-run setup it needs the
household token (`~/.domovoi/device-token.txt`) as `X-Device-Token`, or an
admin Bearer. Before setup it needs no header. The read-only calls below it
(`/v1/handlers`, `/v1/connectivity`, `/v1/health`) need nothing.

```bash
TOKEN="$(cat ~/.domovoi/device-token.txt)"

# Set a timer
curl -X POST http://localhost:6370/v1/intent \
  -H "Content-Type: application/json" -H "X-Device-Token: $TOKEN" \
  -d '{"transcript":"set a timer for 5 minutes","room_id":"kitchen"}'

# Clock — time / date / day-of-week / year / month / tomorrow / yesterday
curl -X POST http://localhost:6370/v1/intent \
  -H "Content-Type: application/json" -H "X-Device-Token: $TOKEN" \
  -d '{"transcript":"what time is it","room_id":"kitchen"}'
curl -X POST http://localhost:6370/v1/intent \
  -H "Content-Type: application/json" -H "X-Device-Token: $TOKEN" \
  -d '{"transcript":"what is the date today","room_id":"kitchen"}'

# List registered handlers
curl http://localhost:6370/v1/handlers

# Connectivity state
curl http://localhost:6370/v1/connectivity

# Health
curl http://localhost:6370/v1/health
```

### CUDA runtime (NVIDIA hosts)

The cuBLAS/cuDNN wheels Whisper needs on CUDA live in their own `cuda`
extra, so a CPU-only or non-NVIDIA host doesn't pull ~2-3 GB it will never
load:

```bash
pip install -e ".[real-clients,cuda]"
```

Without an NVIDIA GPU, skip it and set `whisper_device=cpu`
(`whisper_compute_type=auto` then runs int8) — see
[docs/CPU_HOST.md](../docs/CPU_HOST.md). A `cuda` device on a machine that
can't do CUDA logs a message naming the fix and starts on
`whisper_cpu_fallback_model` (`small.en`, cpu, int8) instead; the Models
page shows a banner until the settings are fixed.

### Voice ID's speaker model

Voice identification embeds each utterance with 3D-Speaker's ERes2Net
(VoxCeleb, 192 numbers; Apache-2.0 code and weights) on ONNX Runtime, with
a numpy Kaldi filter bank in front (`domovoi/clients/speaker_encoder.py`).
No torch and no extra package since 1.3.0 (Resemblyzer before): the
`voice-profile` extra is empty, kept so older install commands still work.

The model is a 25 MB file, not in the repo. The core fetches it once, on
its first start, from a pinned URL (the sherpa-onnx project's release),
checked against a pinned size and SHA-256, into the voice-models directory
(`VOICE_MODELS_DIR`, `~/.domovoi/piper_voices`, beside the Piper voices).
`provision.sh` fetches it ahead with the voices. Under
`INTERNET_ACCESS=never` nothing is fetched: copy the file there by hand,
or voice ID names nobody, and the People page says why.

Fetch it and check it loads:

```bash
python -c "from domovoi.clients.speaker_encoder import download_model, SpeakerEncoder; SpeakerEncoder(download_model())"
# Prints nothing when the model is there and loads.
```

### Voice-profile command vocabulary

Local speaker identification + enrollment. The pre-router hook in
`streaming.py` runs a speaker embedding (ERes2Net, 192-dim float32) on every
utterance, matches it against `voice_profiles` rows, and stamps
`person_id` + `presence_tier` onto the Context (and into `intents_log`
for the audit trail). The handler covers the user-facing parts.

| Ask | Behavior |
|---|---|
| "I'm Sarah" / "my name is Sarah" / "call me Sarah" / "this is Sarah" / "I am Sarah" | Asks "Nice to meet you, Sarah. Did I get that right?" — parks `pending_confirmation` in session context AND flags `expect_followup` on the response, so the user can answer "yes" / "no" without saying the wake word again. The next clear "yes" enrolls Sarah's embedding into `voice_profiles`. "No" cancels with no DB write. A name someone already has is never made twice: the room asks "I already know someone called Sarah. Is that you?" first. |
| "Domovoi, this is my friend Alex" / "this is Alex" / "meet Alex" | When a *known* person says it, parks a `third_party_expectation`: unknown voices heard in that window are clustered, and on the introducer's next turn Domovoi asks "By the way, was that Alex?"; the introducer's yes enrolls that voice. When Domovoi doesn't know who is speaking it just says hello and enrolls nothing, since the introducer's voice is on the wire, not the introduced person's. |
| "who am I" / "do you know me" / "do you know who I am" | Reads back the current speaker from `ctx.person_id`, or "I don't recognize your voice yet." |
| "forget me" / "forget my voice" / "don't save my voice" / "delete my voice profile" | Asks first, and does nothing unless the next turn (same room or phone, within a minute) says yes. On a yes, for a voice that matches the person's own samples, it deletes what that person said (their `conversation_log` and `intents_log` rows and the short-term conversation of the sessions those turns were in), then the `people` row, whose voice samples, memories and favorites go with it. A voice that was recognized only through samples a name claim added loses just those samples and is told what was kept. |

Enrollment requires:
* a session_id (programmatic `/v1/intent` calls without a WebSocket
  context can't park `pending_confirmation`, so they get a friendly
  "couldn't quite save your voice" response and skip enrollment);
* an embedding (clips below `VOICE_PROFILE_MIN_UTTERANCE_SEC` produce
  no vector — a second of speech is the least a stable voice embedding
  needs) and the speaker model on the server (without it, "my name is …"
  says that voices can't be recognized right now, and why to look on the
  People page).

The handler intentionally does *not* fast-path on `i'm hungry` /
`i'm tired` and similar "I'm <adjective>" false positives — the
captured "name" is checked against a small adjective blocklist (in
`_clean_name`) and rejected before it can reach DB.

Audit query for the "stranger during empty house" case:
`SELECT at, room_id, transcript FROM intents_log WHERE
presence_tier = 'high' AND person_id IS NULL ORDER BY at DESC`.

### Intercom command vocabulary

Fan-out announcements to one or more rooms' Pi satellites. The
core service synthesizes the announcement once and injects it into each
target room's WebSocket as a normal `response_start` / PCM /
`response_end` cycle, so no satellite-side protocol changes were needed.
Music in target rooms is auto-resumed after the announcement plays
(same mechanism as the wake-word music-resume).

| Ask | Behavior |
|---|---|
| "announce: dinner is ready" | Broadcast to every connected satellite |
| "announce dinner is ready" | Same — colon optional for the bare-broadcast form |
| "announce to the house: pizza arrived" | Broadcast (recipient phrase resolves to all rooms) |
| "announce to the kitchen: someone's at the door" | Targets one room; recipient form **requires** a colon or comma |
| "announce in the garage: power is back" | Same shape, "in" instead of "to" |
| "broadcast: ..." | Alias for "announce" |
| "tell everyone the package is here" | Broadcast — bare-form alias |
| "tell the house pizza arrived" | Broadcast |
| "let everyone know dinner's ready" / "let the house know that …" | Broadcast |
| "make an announcement" / "can I make an announcement" | Asks "What should I announce?"; the next words are the announcement |
| "can you make an announcement please? need to tell everyone at home that I am on my way" | Broadcasts "I'm on my way" |
| "let them know dinner's ready" / "tell them that …" | Broadcast, as "let everyone know" ("let them know" alone asks what). Right after a question about someone ("is Sam home?", "where's Sam?", within the last few turns and three minutes), "them" is that person: told as "let Sam know …" would be (1.6.0) |
| "tell the kitchen dinner's ready" / "let the garage know …" | One room, when the house has a room by that name ("Announcing in the kitchen."); its satellite offline: "The kitchen isn't connected right now. Should I announce it to every room instead?" (yes broadcasts) |
| "let Sam know dinner's ready" / "tell Sam that …" | A person of the household: announced ("Sam, dinner's ready") in the room Sam was last heard in, within 15 minutes, and answered "Announcing to Sam." (typed: "Here's the announcement: … Should I send it to Sam?"): no reply ever says which room someone is in. Not known: "I don't know which room Sam is in. Should I announce it to every room?" (typed: "I don't know which room Sam is in. Here's the announcement: … Should I send it to every room?") |
| "let the Bassetts know …" / "tell the Bassetts …" | A friend house: Friend Houses reads the message back and sends it on "yes" |
| "tell everyone a joke" / "tell the house a story about …" / "… a fun fact" | Asks first: "I'll say a joke in every room. Should I go ahead?" (by voice, then "Say yes or no."); on "yes" the Q&A model makes one (a story cut at about 600 characters, wake phrases taken out) and it is broadcast; "no": "Okay.". AI off: the house's AI-off line, nothing announced |
| "tell grandma that …" / "let grandma know …" | No one the house can reach: "I can't send messages to grandma. I can announce it at home, or message a friend house." |

Typed in a chat (at home or away), every announcement is read back first,
"announce …" and "broadcast …" included ("Here's the announcement: … Should I send it to every
room?", or "to the kitchen?") and goes out on "yes"; by voice it goes out at once.

"announce in the office that …", "broadcast to the kitchen …", "announce in office …" go to
that room only (matched as the house names its rooms: "office" is "The Office"), and the
room is never part of what is said. A room the house doesn't have is said so ("I don't know
a room called garage, so I didn't announce anything."), never every room. "announce to Sam
that …" is "tell Sam that …".

"Tell X …" takes a room, a person or a friend house only by a name the
house knows (`domovoi/handlers/shared/house_names.py`), so QA phrasings
like "tell me a joke", "tell Sam a joke" or "tell the time" are never
hijacked; "let X know …" and "tell X that …" are a message for X whoever X
is. "Let me know when the pizza is ready" is no announcement: the house
can't sense the pizza, so it offers a timer ("I can't tell when it's
ready, but I can set a timer. How long should it be?"), and the reply sets one.

LLM tool routing handles the natural-language variants the regex doesn't
catch via `{room: <id|"all">, message: <body>}`.

### Reminder command vocabulary

Reminders are timers with a non-null `message`. When one goes off, every
online satellite announces it (the room it was set in, and each other room
that hasn't turned on "Only reminders for this device"), and the phone and
the dashboard notify from the same record: see
`domovoi/timer_delivery.py`. The message is spoken aloud, not just logged.

| Ask | Example response |
|---|---|
| "remind me to call mom in 10 minutes" | "I'll remind you to call mom in 10 minutes." |
| "remind me to take the trash out in 1 hour" | "I'll remind you to take the trash out in 1 hour." |
| "remind me to check the oven in 90 seconds" | "I'll remind you to check the oven in 90 seconds." |
| "remind me to call mom in ten minutes" / "remind me to take the trash out in an hour" / "remind me to check the oven in an hour and a half" | Same duration grammar as timers: digits or words, "a minute" / "an hour", halves, and "1 hour and 30 minutes". |
| "remember to call mom" (no time) | Saved as a memory, then offered as a reminder: "I'll remember: call mom. Should I remind you at a time? Say a time, or no." The answer ("at 5", "5 pm", "in 20 minutes", "tomorrow at 9") sets it as "remind me to call mom …" would; "no" keeps only the memory. The same in typed chat, without the spoken cue (1.6.0) |
| "what reminders do I have" / "list my reminders" | Reads back the next reminder + count |
| "cancel my reminder to call mom" | Substring-match cancel (Whisper rarely matches the original label exactly) |
| "cancel my reminders" | Cancels every reminder in the current room |

Clock times work too: "remind me at 6 pm to take the bins out", "remind
me to call mom tomorrow at 7", "remind me tomorrow morning", "wake me up at
7" and "set an alarm for 6:30". The time is placed on the household's wall
clock (the server's own time zone, the one "what time is it" answers from):
the next time it comes, so "at 6 pm" said at 23:20 is tomorrow's.

### Voice notes command vocabulary

Quick text capture against the `voice_notes` table. Notes are stamped
with the room they were captured from and the wall-clock time.

| Ask | Behavior |
|---|---|
| "jot down: replace the air filter" | Inserts a note (colon optional) |
| "write down call the plumber" | Same — alternate verb |
| "save a note: pizza is here" | Same |
| "note that the printer is out of toner" | Same |
| "what did I jot down today" | Read back recent notes — windows: today, yesterday, this week, recently |
| "what was my last note" / "read my last note" | Most-recent single note |

### Homelab command vocabulary

Spoken status of Domovoi itself. Reads `nvidia-smi` (degrades to "no GPUs
detected" without it), Ollama's `/api/ps` for currently-loaded models,
and `clients.mpd._room_ports` for connected satellites.

| Ask | Example response |
|---|---|
| "what's domovoi doing" / "what's my domovoi doing" / "what's domovoi up to" | "GPU 12% load, 4.0 of 16.0 gigabytes VRAM used, hottest at 65 degrees. Llama3.2:3b and qwen2.5:14b loaded. 2 satellites connected." |
| "what's the server doing" / "what's my server doing" | Same |
| "how's domovoi" / "how's my domovoi" / "how is domovoi doing" | Same |
| "is domovoi busy" / "is my domovoi busy" | Same |
| "system status" / "domovoi status" / "my domovoi status" / "homelab status" / "gpu status" | Same |

Detail (per-GPU breakdown, full model list, room list) is logged at INFO
level so the user can scroll the Domovoi server terminal — the spoken
response stays compact since long status reads are tedious through TTS.

### Clock command vocabulary

The `clock` handler answers a small set of time-of-day / calendar
questions against the Domovoi server's local wall clock. Fully local
(`requires_network="no"`); no Pi-side or external state needed.

| Ask | Example response |
|---|---|
| "what time is it" / "what's the time" / "tell me the time" / "current time" / "do you have the time" / "do you know what time it is" | "It's 3:47 PM." |
| "what time is it in the kitchen" / "… in here" / "… in Sam's room" (a room of the house, or an everyday room word) | The house's own time, as above (1.6.0); "what time is it in Tokyo" is still a question for the model |
| "what's the date" / "what's today's date" / "what's the date today" / "what's today" / "today's date" / "what date is it" | "It's Monday, May 4th, 2026." |
| "what day is it" / "what day is today" / "what day of the week is it" | "It's Monday." |
| "what year is it" / "what's the year" / "current year" | "It's 2026." |
| "what month is it" / "what's the month" / "current month" | "It's May." |
| "what's tomorrow" / "what's tomorrow's date" / "tomorrow's date" / "what day is tomorrow" | "Tomorrow is Tuesday, May 5th." |
| "what was yesterday" / "yesterday's date" / "what day was yesterday" | "Yesterday was Sunday, May 3rd." |

Phrasings the regexes don't catch route through the LLM tool-call path
via `{kind: time|date|day_of_week|year|month|tomorrow|yesterday}`.

### Timer command vocabulary

Plain countdown timers (no spoken message — a chime and the label, announced
in every room like a reminder, see "Reminder command vocabulary"). Reminders are a sibling of this: `timers.message IS NOT NULL`
becomes a reminder, otherwise it's a bare timer. Both share the same DB
table and watcher worker.

| Ask | Behavior |
|---|---|
| "set a timer for 5 minutes" / "timer for 30 seconds" / "set a timer for ten minutes" / "timer for an hour and a half" / "timer for 1 hour and 30 minutes" | Creates a timer; "Timer set for 5 minutes." Amounts may be digits or words ("forty-five"), with "a minute", "an hour" and halves ("half an hour", "one and a half hours") understood. |
| "set a timer for 1 hour for the laundry" / "timer for 10 minutes called pasta" / "timer for 2 hours named oven" | Labeled timer; the label round-trips into cancel + status. |
| "cancel the timer" / "stop the timer" | Cancels the next-firing timer in the room. |
| "cancel the timer for pasta" / "cancel the pasta timer" / "stop the timer named oven" | Substring-match cancel by label. |
| "how much time left on the timer" / "how long left on the timer" | Reads remaining duration: "3 minutes left on the pasta timer." |

Units accepted: `second(s)`, `minute(s)`, `hour(s)`. For a time of day, use a
reminder or an alarm ("remind me to X at 5pm", "set an alarm for 6:30").

### Calculator command vocabulary

Deterministic local computation — arithmetic, percentages, unit
conversion, date/time math, tip/split. `requires_network="no"`: every
answer is computed locally, never delegated to Ollama (the LLM is
unreliable above two-digit arithmetic). Sits between `ReminderHandler`
and `MusicHandler` in the dispatch chain so math fast paths intercept
math questions before they can fall through to the QA path.

**Arithmetic** — `simpleeval` under the hood (never builtin `eval`),
restricted to `+`, `-`, `*`, `/`, `**`, parens, and `sqrt()`. Spoken
math vocabulary normalizes to operators:

| Ask | Behavior |
|---|---|
| "what's 47 times 89" / "calculate 5 plus 3" / "compute sqrt(144)" | Voice-friendly answer: *"That's 4,183."* with thousands separators. |
| "100 divided by 7" / "47 plus 89 minus 12" | Bare form (must start with a digit); floats round to 4 significant figures. |
| "5 squared" / "5 cubed" / "5 to the power of 3" | Powers via `**`. |
| "square root of 144" | `sqrt()`. |
| "10 divided by 0" | *"I can't divide by zero."* |
| Operand > 1e15 | Rejected before evaluation so misheard "googolplex" can't hang the math. |

**Percentages** — three shapes:

| Ask | Behavior |
|---|---|
| "47% of 89" / "what's 20% of 50" / "47 percent of 89" | `X/100 * Y` — money formatting (2 dp) when the input had `$`; otherwise 1 dp. |
| "what percent of 80 is 20" | `part/total * 100`. |
| "8% tax on $47" / "20% off $89" | Final amount AND the delta: *"That's $48.60 — $3.60 in tax."* |

**Unit conversions** — small hand-rolled table in
`clients/units.py` covering weight (oz/lb/g/kg), distance
(in/ft/yd/mi/mm/cm/m/km), volume (tsp/tbsp/cup/pint/qt/gal/mL/L, US
customary), temperature (F/C/K — affine), and time (sec/min/hr/day/
week). Plurals and abbreviations are accepted ("ounces", "feet",
"inches"). Unknown units respond *"I don't know that unit."*

| Ask | Behavior |
|---|---|
| "how many oz in 100 grams" / "how many ounces are in 100 grams" | *"That's 3.53 oz."* |
| "convert 100 grams to oz" / "convert 5 feet to cm" | Same. |
| "100 grams in oz" | Short form — must use names from the unit table, otherwise no match. |

**Date / time math** — Domovoi's local clock; a per-person timezone
preference is a future hook (no schema for it yet, so v1 is local-time
only). Holidays come from `clients/holidays.py` (Christmas, New Year's,
July 4th, Halloween, Valentine's Day; Thanksgiving is computed as the
4th Thursday of November rather than hard-coded). `next_occurrence`
always returns the next future date — December 26th asks for next
year's Christmas. Dates follow the Home location's country; a holiday that country
doesn't keep says so first ("Thanksgiving isn't a UK holiday. In the US
it's …").

| Ask | Behavior |
|---|---|
| "90 days from today" / "in 90 days" / "5 days ago" | Forward / back date arithmetic. |
| "4 hours from now" / "in 4 hours" / "12 hours ago" | Datetime arithmetic; response includes the wall-clock time. |
| "days until christmas" / "how many days until halloween" | Days to next occurrence + the actual date. |
| "next friday" / "next monday" | Next future Monday/Tuesday/.../Sunday — "next Monday" said ON a Monday rolls forward 7 days. |

**Tip / split** — restaurant arithmetic:

| Ask | Behavior |
|---|---|
| "20% tip on $50" | *"$10.00 tip on $50.00, total $60.00."* |
| "split $200 4 ways" | *"Each person owes $50.00."* (rejects 0 people gracefully) |
| "split $200 4 ways with 20% tip" | Combined: total after tip, divided per person. |

**Anti-poach note**: the bare arithmetic regex anchors on a leading
digit, so `play 47 times by some artist` cannot match (starts with
"play") — MusicHandler later in the chain still wins for `play`-
prefixed transcripts. The `how many X in Y Z` unit regex anchors on
known unit names, so `how many songs in my library` does not poach
either; that one continues falling through to LibraryHandler.

**LLM tool routing**: the tool schema exposes a single `calculator`
tool with an `action` discriminator (`arithmetic` / `percentage` /
`unit_convert` / `date_math` / `tip_split`), mirroring the
MemoryHandler / ReminderHandler shape. `execute_from_tool` validates
and dispatches.

**Deferred** (future follow-up, NOT shipped here): stats over a list
("mean of 10, 20, 30"), geometry formulas ("area of a circle radius
5"), ratios / proportions, number-base conversions ("47 in binary").

### Music command vocabulary

Local music playback via the per-room MPD daemon. `requires_network="no"` —
all data is on the Domovoi server's filesystem, served back to the Pi over
HTTP from MPD's httpd output. Volume is per-room: each MPD instance
maintains independent state.

| Ask | Behavior |
|---|---|
| "play creep by radiohead" / "play sunny day from akon" | Search-and-play with explicit artist; falls through to an installed streaming-provider plugin if not in the local library. |
| "play creep" | Free-text play; tag search → filename search → streaming-provider search-and-stream (when a provider plugin is installed). |
| "play a song" / "play me a song" / "play something" / "play anything" / "play some music" / "play random" / "shuffle" / "shuffle my library" / "shuffle my music" / "surprise me" | **Random play** from your local library. Picks one track at random from `library_tracks` via `ORDER BY RANDOM() LIMIT 1` and plays it via MPD tag search. No external round-trip — empty library responds with a nudge to add something first. |
| "pause" / "pause the music" / "pause music" | Pause MPD (state retained, resume with "resume"). |
| "resume" / "continue" / "continue the music" | Resume from where pause left off. |
| "stop" / "stop the music" | Stop playback (loses position; "resume" will not restart). |
| "next" / "skip" / "next song" / "next track" / "skip this" / "skip it" / "skip this one" / "skip this song" / "skip this track" | **Smart skip.** When a streaming-provider search just played its top result, re-runs the stored query through the provider seam and streams the next result whose cleaned title differs from the currently-playing one. Catches the "5 different Poker Face uploads in a row" case. Falls through to playlist advance / random library pick / plain `mpd.next()` otherwise. |
| "previous" / "back" / "previous track" / "go back" | Step back in the queue. |
| "what's playing" / "what is playing" / "what song is this" / "who sang that" / "who sings this" | Reads the current title + artist. |
| "set the volume to 5" / "volume 8" | Set volume on a **1–10 knob** (1 ≈ 50%, the usable floor; 10 = max; numbers above 10 cap at 10, below 1 floor at 1). Drives the satellite's hardware output gain, so it controls Domovoi's voice **and** music together; reply echoes the number ("Volume set to 5."). |
| "volume up" / "louder" / "turn it up" | Steps up one notch on the 1–10 scale. |
| "volume down" / "quieter" / "turn it down" | Steps down one notch; never below 1 (50%). |
| "rescan my library" / "update the music library" / "scan for new music" | Triggers an MPD `update` AND re-runs the library indexer. Synchronous (~1 second on a typical library); response is past-tense with actual counts: *"Rescan complete — found 764 tracks, 12 new since last scan."* |

**How smart-skip works.** Whenever a registered streaming-search
provider plays a result (the music-fallthrough path), the query and the
playing title are stamped into session context (`last_stream_query` /
`last_stream_title` + `last_play_source`). On a skip, the handler
re-runs the query through the provider's `search`, skipping any
candidate the provider's `likely_same` heuristic says matches the
currently-playing title. First genuinely-different track plays. When
the results are exhausted, the bot says it's run out and suggests a
different search.

**Random play caveats.** The library random pick selects from
`library_tracks`, which is the core's metadata view. If a track
you expected isn't picked, run "rescan my library" to make sure MPD's
own DB knows about it. Random play also clears the stale
stream-skip keys so a subsequent "skip" doesn't accidentally jump back
into an old external search.

### Library indexer

`library_tracks` is the core's metadata view of what's on disk
in `MUSIC_DIR`. Two paths populate it:

* **Media-provider plugins** (via `sdk.library.ingest_track`) write a
  row for every track downloaded via "add to my library"
  (`added_via='voice'`).
* **`library_indexer`** (`domovoi/workers/library_indexer.py`)
  walks `MUSIC_DIR` and inserts a row for any audio file no provider
  wrote — drag-and-dropped MP3s, rsynced collections,
  pre-existing libraries (`added_via='manual'`).

Without the indexer, manually-placed files would only appear in MPD's
own tag DB; `library_tracks` would stay empty and break random play,
"how many songs", and add-to-library dedup against
hand-placed files.

**Metadata extraction**: the indexer reads ID3 / Vorbis / MP4 / WMA tags
with Domovoi's own tag reader (`domovoi/media_tags`) first. If title or artist is missing or empty, it falls back
to filename parsing (the same `Artist - Title.mp3` pattern every
ingest path uses — `domovoi/library_naming.py`). Worst case, a file with no tags and no separator in its
name gets indexed with `title=<bare stem>, artist=NULL` — still
findable by title-substring search.

**When it runs**:

* **Once at domovoi startup** as a fire-and-forget background
  task. First run on a populated library can take a few seconds for
  hundreds of files, microseconds for already-indexed re-runs.
* **On the voice "rescan my library" / "update the music library"
  command** — alongside the per-room MPD `update`. The voice response
  reports the count of new tracks added: *"Rescanning your library —
  added 12 new tracks to the index."*

**Idempotency**: `INSERT ... ON CONFLICT (file_path) DO NOTHING`, so
re-runs are cheap. The indexer doesn't currently detect deletions —
removed files leave stale rows. A future cleanup pass could delete
rows whose `file_path` no longer exists; not a priority since deleted
files just won't be selectable by random play (MPD search misses).

**Supported audio extensions**: `.mp3`, `.m4a`, `.mp4`, `.flac`,
`.ogg`, `.oga`, `.opus`, `.wav`, `.wma`, `.aac`, `.alac`. Anything
else in `MUSIC_DIR` (cover art, lyrics, scripts, junk) is skipped.

### Library enrichment (acoustic fingerprinting)

After the indexer populates `library_tracks` with tag + filename
metadata, the **enricher** (`domovoi/workers/library_enricher.py`)
identifies each track acoustically and writes back canonical metadata:

```
   library_tracks row (NULL artist / sloppy title / no MB-ID)
              ↓
   ┌──────────────────────┐
   │  AcoustID layer      │  Chromaprint fingerprint → AcoustID API
   │  (open standard)     │  → MusicBrainz recording ID + title + artist
   └──────────┬───────────┘  Score < 0.7 → discarded
              ↓ miss / threshold / no API key / no fpcalc
   ┌──────────────────────┐
   │  Shazam layer        │  Send raw audio via shazamio → Shazam's API
   │  (catalog fallback)  │  → title + artist + album
   └──────────┬───────────┘
              ↓ either match
   UPDATE library_tracks SET title = COALESCE(:new, title), ...
                              enriched_at = NOW()
```

**An answer must agree with the file's names** (since 2026-11-13,
`names_agree`). A fingerprint answer is used only when its title or artist
matches the row's; when the row has a real artist, the answer's artist must
match it, and an answer that adds "instrumental", "remix", "cover" and the
like to the title is refused. AcoustID's candidates are tried best first
and the first that agrees wins. With none, the row keeps its names and is
stamped `disagreed`. Rows an older enricher renamed wrongly are put back by
`POST /v1/admin/library/enrich/repair` (admin; the dashboard proxies it),
which never touches hand-edited (`manual`) rows.

`COALESCE` on UPDATE means the indexer's existing data is preserved
when the API returns NULL for a field. A match and a genuine "no match"
both stamp `enriched_at` (and `enrich_outcome`, V020) so the same tracks
don't get re-hammered on every restart. A network error, a refused key or
the internet being turned off is **not** a "no match": the track is left
for the next pass, and five errors in a row end the sweep. With neither an
AcoustID key nor the Shazam add-on the sweep does nothing and stamps
nothing. Tracks stamped by an older enricher that had no provider at all
are re-queued once by themselves when a provider appears; for those, a
match only fills fields that are empty, so names corrected by hand are
kept. To force re-attempt of no-match tracks (e.g. after AcoustID's
catalog grows) — only the ones a provider answered "no match" for, never
a track whose tags were edited by hand (`manual`):

```sql
UPDATE library_tracks SET enriched_at = NULL
WHERE enrich_outcome = 'no_match';
```

**When it runs**:

* **Once at domovoi startup** as a background task chained after
  the indexer. Skipped when the connectivity probe says we're offline
  — no point burning the polite rate limit window hitting failing
  endpoints — and when the server is answered `never` to the internet
  question (`INTERNET_ACCESS`, docs/INTERNET.md), where
  `LIBRARY_ENRICHER_ENABLED` also defaults to off.
* **On the voice "enrich my library" / "fingerprint my music" / "tag
  my library" command** — same worker, kicked from a fast path that
  returns immediately with a queued-count + ETA. When the worker
  finishes, a result-summary announcement is fanned to the originating
  room's Pi via the same `StreamSession.announce()` plumbing reminders
  use. The user hears two utterances: the immediate "fingerprinting
  now, I'll let you know when done" reply and the deferred "library
  enrichment done — identified X of Y tracks" callback.
* **Idempotent** via `enriched_at` filter — re-runs only process
  tracks where `enriched_at IS NULL`.

**Setup (one-time)**:

1. **Get a free AcoustID application key.** Register an
   *application* at
   [acoustid.org/new-application](https://acoustid.org/new-application)
   (~30 seconds, no payment / approval) and use **that application's API
   key**: the key on your AcoustID user page is a *user* key, which the
   lookup API refuses (the enricher logs "AcoustID refused the key — it
   must be an APPLICATION key" and stops the sweep). Paste it into the
   dashboard, Settings → Advanced → Library → **AcoustID key**
   (admin; **test the key** asks AcoustID whether it takes it), or set
   `ACOUSTID_API_KEY=<the application key>` in `domovoi/.env` and
   restart. The dashboard never shows a saved key again. Without a
   key the enricher still works via shazamio alone (the `shazam` extra),
   but you skip the open / MusicBrainz-IDs path; with neither, it does
   nothing.
2. **Install Chromaprint's `fpcalc` binary.**
   - **Windows**: `choco install chromaprint`, OR download from
     [acoustid.org/chromaprint](https://acoustid.org/chromaprint),
     extract `fpcalc.exe`, add its directory to PATH.
   - **Linux**: `apt install libchromaprint-tools` or equivalent.
   - **Verify**: `fpcalc -version` should print a version string.
   Without `fpcalc`, the enricher logs one warning and falls back to
   shazamio for that run.
3. **Already-installed Python deps**: `pyacoustid` and `shazamio` are
   in the `real-clients` extra. Reinstall with
   `pip install -e ".[real-clients]"` if you set this up before
   2026-05-07.

**Rate limiting**: The enricher waits `LIBRARY_ENRICHER_DELAY_SEC`
(default 1.0) between API calls. A first run on a 764-track library
takes ~13 minutes and runs detached — voice / music handlers stay
responsive throughout.

**What it doesn't do (deferred)**:
- MusicBrainz album lookup from the recording ID it gets back.
  Provider download pipelines have a similar partial-MB-enrichment
  path; both could be unified into a single resolver helper later.
- Cleanup of stale `library_tracks` rows pointing at deleted files —
  the indexer doesn't remove them, the enricher just stamps
  `enriched_at` and moves on. A future cleanup worker could delete
  rows whose `file_path` no longer exists.

Music auto-resumes after non-music turns: if music is playing in the
kitchen and you ask "what time is it," the wake-word capture briefly
kills mpg123 on the Pi; after the response, the core emits a
`music_start` so playback respawns automatically.

### Library command vocabulary

Metadata queries against the local music library — what's in it, when
something was added, total counts. Does NOT play music — that's
MusicHandler's job. `requires_network="no"`.

| Ask | Example response |
|---|---|
| "find creep in my library" / "search for creep in my library" / "search creep in my library" | "Found Creep by Radiohead and one other in your library." |
| "do I have creep" / "is creep in my library" / "have I got creep in my library" | "Yes — Creep by Radiohead." or "I don't have anything matching 'creep' in your library." |
| "what did I add today" / "what did I add yesterday" / "what did I add this week" / "what did I add recently" | Counts + names a few of the most-recent additions. |
| "how many songs" / "how many tracks" / "how many albums" / "how many songs do I have" / "library count" | "You have 412 tracks across 38 albums in your library." |
| "enrich my library" / "fingerprint my music" / "tag my library" / "clean up my library" / "fix my music tags" | Kicks the AcoustID + Shazam enrichment worker. Replies immediately with queued count + ETA: *"Got it — fingerprinting 764 tracks now. This'll take about 13 minutes; I'll let you know when it's done."* When the worker finishes (~13 min later for a fresh library), an announcement is fanned to the originating room's Pi: *"Library enrichment done — identified 743 of 764 tracks, 21 couldn't be matched."* See "Library enrichment" below for setup. |

Bare "find X" (no "in my library") is deliberately left for a
media-provider plugin's greedy band-900 catch-all, since "find lofi"
is more often a search request than a library check.

### External media search & download

Online search-and-stream and download-to-library are **plugin
features**: a media-provider plugin registers the
`streaming-search-provider` capability (consumed by the music
cascade/smart-skip above) and/or an acquisition fulfiller that drains
the core `media_acquisitions` queue. Core stays provider-agnostic —
"add X to my library" style requests enqueue a generic acquisition;
with no provider installed the bot answers with the graceful-absence
copy and the request waits in the queue until one is.

Downloads land in `${MUSIC_DIR}/<artist>/<title>.mp3` (Windows-strict
sanitized via `sdk.library.ingest_track`) and trigger an MPD update on
every room so the track is immediately playable without a manual
rescan.

**Add-to-library dedup** runs three checks so you don't end up with
duplicates:

1. **Exact** — the provider's `(source, source_id)` is already in
   `library_tracks` (you previously downloaded *this exact upload*).
2. **In flight** — a live acquisition with the same provider-namespaced
   `dedup_key` is already `pending`/`claimed` (unique partial index).
3. **Fuzzy title** — a track with a similar title exists in the library
   from a different upload (live vs. studio, different cover, etc.);
   the provider's handler asks "should I add it too?" through the
   standard `pending_confirmation` mechanism.

### Yes/no confirmations across handlers

Several handlers ask follow-up yes/no questions (voice profile
enrollment, a provider plugin's duplicate prompt, and more). The flow:

1. The handler stamps `pending_confirmation = {"handler": ..., "kind":
   ..., ...}` into `sessions.context` and sets `Response.expect_followup
   = True`.
2. The streaming layer adds `expect_followup: true` to the
   `response_end` frame; the satellite's mic thread skips the wake-word
   gate on the next capture.
3. The router's pending-confirmation pre-empt routes the user's reply
   directly to the handler's `handle_confirmation` method, bypassing
   the normal fast-path / LLM dispatch.
4. The pending payload is cleared after one routed turn (yes or no).

**Robustness:** step 3 fires regardless of whether step 2's WS hop
worked — even if the satellite missed the followup signal (because the
user's speech echoed off the speaker and triggered a false barge-in
mid-question, for example), the user can say "Hey Jarvis, yes" and the
parked confirmation still resolves.

### When followup capture doesn't seem to work

If the bot asks a question but the satellite doesn't auto-listen
afterwards, three diagnostic log filters distinguish the most common
causes:

```bash
# On the Pi:
journalctl -u domovoi-satellite --since "10 min ago" | grep -E "(expect_followup|barge-in|follow-up:)"
```

| What you see | What it means | Fix |
|---|---|---|
| **"expect_followup armed"** + **"capturing reply without wake-word gate"** in sequence | The mechanism is working. If the user *still* didn't get a reply captured, look for **"follow-up: no reply within timeout"** further down — they hesitated too long. | Bump `[listen] followup_pre_speech_timeout` from 8.0 to 12.0+ in `~/.domovoi/config.toml`. |
| **"expect_followup armed"** but **no** "capturing reply" line, plus **"barge-in detected"** in between | Speaker echo of the bot's own question triggered a false barge-in mid-question; the core interrupted the response and dropped the followup flag. Pi log will also show `"barge-in fired while expect_followup was armed; treating user's audio as a barge..."` | Raise `[barge_in] min_speech_ms` to 500–700 ms, or set `[barge_in] require_wake_word` back to `true` (the default) to disable VAD-based barge entirely. Headphones eliminate the echo path entirely. |
| Neither line appears | The handler that responded didn't set `Response.expect_followup = True`. Either the handler doesn't support followups (most don't yet — voice profile and provider duplicate-confirm prompts today) or the response was the LLM Q&A fallthrough (no followup support). | Expected for handlers that don't ask questions. If you think the handler *should* support followup, file a follow-up. |

The pending-confirmation router pre-empt means yes/no confirmations
still work even when the Pi-side followup capture misfires — just say
the wake word again and the parked payload resolves. The `expect_followup`
mechanism is the ergonomic optimization, not the correctness guarantee.

### WiFi command vocabulary

Voice triggers for the satellite-side WiFi self-heal (added after a
Wi-Fi link latched at 1 Mbit/s and chopped the speech). The autonomous
watcher polls `iw dev wlan0 link` every 60 s and
reassociates when rx bitrate dips below 5 Mbit/s; these voice commands
let the user kick that flow without waiting for the next poll, or read
the current rate. `requires_network="no"` — the action is fully Pi-local;
the core only owns the routing.

| Ask | Example response |
|---|---|
| "fix the wifi" / "fix wifi" / "reset the wifi" / "reconnect the wifi" / "refresh the wifi" / "restart the wifi" / "cycle the wifi" / "bounce the wifi" / "reassociate" / "fix the network" / "fix the connection" / "fix your wifi" / "please fix the wifi" / "can you fix the wifi" | "OK, reconnecting now." — sets `pi_action="reassociate_wifi"` on the response_end frame. The Pi waits for playback to drain, then runs `sudo wpa_cli -i wlan0 reassociate`. The WS briefly drops; the satellite's reconnect logic handles it. Bypasses the watcher's 5-minute cooldown — user intent overrides safety throttle. |
| "how's the wifi" / "how's your wifi" / "how is your wifi" / "how's the network" / "how's the connection" / "what's the wifi rate" / "what's your wifi speed" / "what's the wifi signal" / "are you having wifi issues" / "are you connected to wifi" | "WiFi is connected at 43 megabits per second to Maple Wifi 2.0." Reads from the core's per-room cache, refreshed every poll by the satellite. If no reading yet (Pi just connected): "I don't have a recent WiFi reading from this room yet. Give me about a minute and ask again." |

When the Pi has been disconnected from the Domovoi server for >30 s OR a
reassociate has failed to recover, the next wake word plays a
pre-rendered local MP3 ("Sorry, I'm having trouble reaching the network.
Try moving me closer to the WiFi router, or have someone check on me
later.") instead of streaming. The MP3 is regenerated by the core
at startup whenever the voice changes
(`domovoi/canned_sounds.py`), so it always sounds like the bot's
configured voice. Provisioning step 6.7 in `satellite/PROVISIONING.md`
covers the one-line sudoers entry the satellite needs to run wpa_cli
without a password prompt.

### Double-check command vocabulary

Voice-triggered fact verification. Pulls the assistant's previous
response from session context, extracts one verifiable claim from it
via Ollama, queries SearxNG, then re-prompts Ollama with the claim +
search results to render a verdict. `requires_network="yes"` — needs
both SearxNG (locally hosted) and the public web behind it.

| Ask | Behavior |
|---|---|
| "double check that" / "double-check that" / "can you double check that" | Verifies the claim from the bot's previous response. |
| "verify that" / "verify this" / "verify it" / "fact check that" / "fact-check that" | Same. |
| "are you sure" / "are you sure about that" | Same — accepts informal verification triggers. |
| "is that right" / "is that correct" / "is that true" / "is that accurate" | Same. |
| "really?" | Same — shortest form. |

**Verdicts**: three possible outcomes, each spoken differently:
- *"Yes, that checks out. <reason>."* — CONFIRMED
- *"Actually no, that doesn't check out. <reason>."* — REFUTED
- *"I'm not sure either way. <reason>."* — AMBIGUOUS (search results were inconclusive or sources conflicted)

URLs aren't spoken — they belong in `Response.data` for the audit
trail. `intents_log` records the matched_path so a later "what did
the bot just verify?" query is straightforward.

**Graceful failures** (each with its own response, none speak a
verdict):
- No session context yet → "I don't have anything recent to double-check."
- Last response had no factual claim (e.g., "Got it, playing music") → "There's nothing in that response to fact-check."
- SearxNG returns no results → "I couldn't find anything about that."
- SearxNG isn't running (nothing listens at `SEARXNG_URL`) → "I can't search the web right now — my search helper isn't running." — never "I checked online", because no search ran. The core logs once how to start it.
- SearxNG answers with an error → "I couldn't reach my search helper just now. Try again in a moment."
- Offline (`requires_network="yes"` triggers `fallback_offline`) → "I can't check that right now — I don't have internet."
- The server is answered `never` to the internet question → "I'm set to stay off the internet, so I can't check that." (no query is sent: SearxNG is local, but the engines it asks are not).

**Risk callout**: the verifier prompt explicitly demands "AMBIGUOUS"
for weak evidence to defend against the model rubber-stamping its
own previous claim. Parse failures also default to AMBIGUOUS rather
than picking a verdict by accident.

### Proactive web-search offer

Beyond the user-triggered "double check that" phrasing, the QA
fallthrough proactively offers a web search when it suspects its
own answer is stale. Two signals drive the offer (either one fires):

1. **Heuristic categorizer** (`domovoi/uncertainty.py`) — pattern-
   matches the question against four time-sensitive categories:
   `current_events`, `prices_finance`, `sports_scores`, `general_recent`.
2. **The answer admits it may be stale** — for something the user
   actually asked (a closing "?" or a question word), an answer that
   says so in its own words ("I don't have real-time info, but…", "as
   of my last update…") (`answer_admits_staleness`). The QA answer is
   plain text: it used to be the `answer` field of a JSON object, and a
   small model closes that string early (a joke without its punchline,
   "I don" for "I don't…"), and the self-reported doubt flag that came
   with it fired on background speech rather than on stale facts.
   An answer that ends by offering to look it up itself ("…can I
   look that up for you?") counts too (`answer_offers_lookup`): its
   offer is parked as-is, so a yes is kept and nothing is asked twice.

When either signal fires, the bot speaks its answer and tacks on
"Should I check that online?" as a sentence of its own (by voice, then
"Say yes or no."). A yes routes via the existing
`pending_confirmation` flow to `DoubleCheckHandler.handle_confirmation`
which runs SearxNG on the **question itself** (not just a claim) and
re-prompts Ollama with the results to synthesize a cited answer.

**Per-speaker auto-search prefs** (`web_search_prefs` table):
after `AUTO_SEARCH_OFFER_THRESHOLD` (default 3) yeses in the same
category from the same known speaker (`person_id IS NOT NULL`), the
bot tacks on a meta-offer: *"want me to do that automatically from
now on?"*. A yes flips `auto_search=TRUE` and future questions in
that category skip the offer entirely — they route straight to the
SearxNG-synth path with `matched_path="auto_search"`. Anonymous
speakers never accumulate prefs and get the offer every time.

**Offline behavior**: the offer is suppressed when `ctx.online=False`
(no point offering what we can't deliver). Plain QA still runs.

### SearxNG setup

The DoubleCheckHandler depends on a locally-hosted SearxNG
instance: the `searxng` service in `domovoi/docker-compose.yml`, its
image pinned by digest. It follows the internet answer
(`INTERNET_ACCESS`; `domovoi/searxng_service.py`): saving `always` or
`sometimes` starts it in the background, `never` stops it, and
`dev.sh` / `dev.ps1` and the Linux update unit start it for
`always` / `sometimes` too. It is never touched at core boot.
`DOMOVOI_MANAGE_SEARXNG=0` leaves it alone. By hand:

```bash
cd domovoi
docker compose up -d searxng
```

The container is bound to `127.0.0.1:6888` (NOT `0.0.0.0`) so the LAN
can't hit it — only the core running on the same host. The
JSON API is enabled via the mounted `searxng/settings.yml`. Verify
with:

```bash
curl -s "http://localhost:6888/search?q=eiffel+tower&format=json" | head -c 200
```

(Should return a JSON object with a `results` array.) The web UI is
also reachable at `http://localhost:6888` if you want to inspect
which engines responded.

`SEARXNG_URL` is configurable via env (`.env`); default is
`http://localhost:6888`.

### Conversational chat mode (#8, opt-in)

This is the spoken, open-mic mode on a satellite. It is not the Chat page
in the dashboard and the app (typed and spoken chats with a history, which
does not use Letta); that one lives in `web/backend/api/chat.py` and
`domovoi/chat_titles.py`.

A wake-word-triggered **open-mic conversation** backed by a self-hosted
[Letta](https://docs.letta.com) agent running on the **local** Ollama —
distinct from the default command mode, which stays on the fast-path
router. Only conversational turns hit Letta; command-mode latency is
completely untouched (the per-turn `conversational_mode` check is a cheap
session-context read). The whole feature is gated off by default
(`chat_mode_enabled=False`); flip it only after the bring-up below.

> ⚠️ **SPIKE — validate before relying on it.** The live path (real
> Letta client + tool-calling on the local Ollama) is an unproven
> integration: the Letta + Ollama + pgvector bring-up and local-model
> tool-calling reliability have NOT been validated end-to-end on Domovoi.
> Treat this as experimental. Tests exercise the STUB client only
> (`LettaStubClient`) — Letta is not running in CI. Smoke-test the
> plumbing (agent creation actually hits Ollama; tool-calls dispatch back
> to the real handlers) before enabling it in a daily-driver setup.

**1. Pull the required Ollama models** (on the Domovoi host, where Ollama
runs natively — NOT inside the Letta container):

```bash
ollama pull qwen2.5:14b        # the conversational LLM (letta_model)
ollama pull nomic-embed-text   # embeddings — REQUIRED on self-hosted Letta
```

Self-hosted Letta on Docker **requires** an embedding model for its
archival-memory search; `nomic-embed-text` is served through the same
local Ollama. Use tagged models and avoid heavy quantization (Letta's
guidance: don't go below Q5).

**2. Bring up the Letta server** (opt-in — it is deliberately NOT part of
the default `docker compose up`, and nothing in the core depends
on it):

```bash
cd domovoi
docker compose up -d letta
```

The `letta` service (in `domovoi/docker-compose.yml`) runs
`letta/letta`, pinned by digest, published on `127.0.0.1:6283` (loopback
only — the core is its only client). Its password is `LETTA_TOKEN` from
`domovoi/.env`, which compose hands the container as
`LETTA_SERVER_PASSWORD` and the core signs in with. It **bundles its own
Postgres+pgvector**
in the `letta-pgdata` volume and self-manages its own schema — it is NOT
pointed at the core's Flyway-owned Postgres (that would collide
with the migration-only invariant, since Letta auto-migrates its tables).
It reaches the host-native Ollama via
`OLLAMA_BASE_URL=http://host.docker.internal:11434/v1`.

> **Windows note (host.docker.internal):** Domovoi runs natively on
> Windows, so the Letta container reaches the host's Ollama via the magic
> DNS name `host.docker.internal` (Docker Desktop provides it). The `/v1`
> suffix is required — it's Ollama's OpenAI-compatible endpoint. On Linux
> you'd instead use `--network host` + `localhost:11434/v1`.

**3. Install the SDK and flip the flag.** The Letta client dep lives in an
opt-in extra so non-chat deployments don't carry it:

```bash
pip install -e ".[chat]"   # or ".[dev,real-clients,chat]"
```

Set `CHAT_MODE_ENABLED=true` in `domovoi/.env` (or
`settings.chat_mode_enabled`). With the flag off — or `USE_STUBS=true` —
the core uses `LettaStubClient` and never touches the Letta
server, so the suite and a stock deployment run untouched.

**How it works at runtime.** Saying an enter phrase ("let's have a chat",
"can we chat", "let's talk") flips a per-session `conversational_mode`
flag (stored in `sessions.context` JSONB alongside `pending_confirmation`
— no migration) and sends the satellite a `chat_start` frame so it opens
its mic (AEC board required — see below). From then on, the streaming
layer routes each utterance to Letta (`ensure_agent` + `chat_stream`)
instead of the command router, piping the assistant's text deltas through
the same per-sentence TTS path command mode uses. An exit phrase ("that's
all", "thanks goodbye", "stop", "never mind") clears the flag, sends a
`chat_end` frame, and returns to command mode. Conversational turns log
`matched_path="chat"` in `intents_log` / `conversation_log` (the matched_path CHECKs
allow it).

**Tool bridge.** Inside a conversation, Letta can call back into the
core's **already-existing** handlers (radio, homelab, timer,
music, library, …) plus an in-network **SearxNG** lookup
(`domovoi/clients/searxng.py`, NOT Letta's built-in Exa web search).
The bridge (`domovoi/letta_tools.py`) is generic — it derives tool
defs from each handler's `tool_schema`, so future handlers are exposed
automatically. Smart-home control is out of scope. The live tool-call
execution is part of the spike — verify it dispatches correctly before
relying on it.

**Pi requirement.** Open-mic chat needs an **AEC / full-duplex** mic board
(`DeviceProfile.supports_full_duplex`) so the satellite can hear you over
its own speaker — i.e. the ReSpeaker XVF3800 USB array, not the bare HAT.
On a non-AEC board the server still enters chat mode but the satellite
declines the open mic and emits a `chat_end`. See `[chat]` in
`satellite/config.toml.example`.

**Live-stream requirement + idle exit.** Chat mode is an open-MIC mode, so
the entry handler only accepts it when a satellite is actually streaming
this room (`app.state.active_sessions`) — a bare `POST /v1/intent` has no
mic behind it and is declined. Once open, the silence watchdog auto-ends a
chat that goes quiet for `chat_silence_timeout_sec` (30 s) with a
`chat_end` frame, so a forgotten open mic can't run forever.

### LLM fallthrough (general Q&A)

This path exists only while the household's AI switch is on (`AI_FEATURES`,
Settings → Chat & AI → Models; `domovoi/ai_features.py`). With it off nothing in
Domovoi asks a language model: voice commands still run on their fixed
phrases, and a question gets "I can't answer that one — I'm set up for home
commands. Say 'what can you do' to hear them."

When no handler's fast-path regex matches and no tool-call dispatch
fires either, the router hands the transcript to the configured Ollama
model with the chat-style system prompt. This is the catch-all "ask me
anything" path — "tell me a joke," "what's the capital of Bolivia,"
"explain entropy in one sentence." Conversation history threads through
`sessions.context.recent_turns` so multi-turn follow-ups (within the
prompt budget) carry context.

`requires_network="no"` because Ollama runs on Domovoi itself; the
core's `online` flag only gates handlers whose work actually
needs the public internet (external search / provider plugins).

## Tests

### Test database setup (one-time)

Pytest runs against a **separate** database (`domovoi_test`) so it
never touches real data. The test conftest TRUNCATEs `library_tracks`,
`voice_profiles`, `voice_notes`, `download_jobs`, etc. before each
test — running pytest against the prod DB would wipe everything.

The conftest derives the test URL from `DATABASE_URL` by appending
`_test` to the dbname and refuses to run if the resolved URL doesn't
end in `_test`. Set `TEST_DATABASE_URL` (or `DATABASE_URL`) every time:
with neither the run stops, and a database on port 6432 (the port an
installed Domovoi's live Postgres uses) also needs
`DOMOVOI_TEST_DB_ON_6432=1` (`tests/db_guard.py`; see
[docs/CONTRIBUTING.md, "Running the tests"](../docs/CONTRIBUTING.md#running-the-tests)).

**Fresh installs** get the test DB created automatically by the
`db/init/01-create-test-db.sql` script that fires on Postgres' first
boot. **Existing installs** (you have a populated `pgdata` volume from
before this change) need a one-time bootstrap:

```bash
cd domovoi

# 1. Bring up Postgres + run prod migrations as usual
docker compose up -d postgres
docker compose run --rm flyway

# 2. Create the test DB on the same Postgres instance (one-time)
docker exec domovoi-postgres psql -U domovoi -d postgres \
    -c "CREATE DATABASE domovoi_test;"

# 3. Migrate the test DB to the same schema as prod
docker compose run --rm flyway-test
```

After this, every new V###__*.sql migration needs to be applied to
**both** databases:

```bash
docker compose run --rm flyway       # prod
docker compose run --rm flyway-test  # test
```

### Running the suite

```bash
# pytest runs from the repo root (where pyproject.toml lives):
pytest
pytest -n 4     # in parallel: each worker on its own copy of the test DB
```

`pytest -n`, the bash harnesses' container runner and the known-failures
summary are described in
[docs/CONTRIBUTING.md, "Running the tests"](../docs/CONTRIBUTING.md#running-the-tests).

The conftest's safety belt will refuse to run if the resolved test DB
name doesn't end in `_test` — the assertion fires before any test
touches the DB. If you ever see `Refusing to run tests against
database 'domovoi'`, your `TEST_DATABASE_URL` is misconfigured
(or absent) and `DATABASE_URL` doesn't have a dbname the auto-deriver
recognized; either unset `TEST_DATABASE_URL` and use the standard
`domovoi_test` convention, or set it explicitly to a test database.

The suite has over six hundred test modules, one or more per
module under test (`tests/test_<module>.py`; a handler's are
`tests/test_<name>_handler.py`). The contract every handler must keep is
`tests/test_registry.py` (no DB); the end-to-end `POST /v1/intent` path
against real Postgres is `tests/test_integration.py`.

## Auditing conversation history

`conversation_log` is a flat row-per-turn audit table written by
the router on every routed exchange — separate from `intents_log`
(routing decisions only) and from `sessions.context.recent_turns`
(prompt-budget-bounded history threaded into Ollama). Every turn lands
exactly one row regardless of whether the path was fast / fast_offline
/ llm / llm_offline / qa / confirmation. Useful for:

* **Multi-turn debugging** — survives `sessions` table churn, so even
  if a session expires or a row vanishes mid-conversation, the audit
  trail stays intact. `SELECT user_text, assistant_text FROM
  conversation_log WHERE room_id = 'garage' AND at > NOW() - INTERVAL
  '1 hour' ORDER BY at` reconstructs the exact transcript.
* **Per-room / per-person review** — joinable to `people` via
  `person_id` (`ON DELETE SET NULL` so anonymized rows stay), and to
  `intents_log` if you want both routing + content.

Capped only by retention policy (none currently — add a vacuum worker
when the table gets unwieldy). A person's own turns are deleted when they
say "forget me" (see "Voice-profile command vocabulary"), and the voice
history settings (Settings → Privacy → Keep voice history) can prune older ones.

## Environment variables

All config is env-driven via `.env` (see `.env.example`):

| Var | Default | Purpose |
|-----|---------|---------|
| `DATABASE_URL` | `postgresql+asyncpg://domovoi:domovoi@localhost:6432/domovoi` | DB connection. A fresh install gets a random password here (see `POSTGRES_PASSWORD`) |
| `POSTGRES_PASSWORD` | *(random, written on first bootstrap)* | Read by `docker-compose.yml` (not by the core) when Postgres initialises its volume and on every Flyway run; must match the password inside `DATABASE_URL`. Written by `python -m domovoi.env_bootstrap`, which `dev.sh`/`dev.ps1` run first and which never touches an existing `.env`. Absent → compose falls back to `domovoi`. Rotation: docs/LINUX_HOST.md |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama server |
| `SEARXNG_URL` | `http://localhost:6888` | SearxNG (DoubleCheckHandler) |
| `INTERNET_ACCESS` | *(unset)* | `always` \| `sometimes` \| `never`: whether this box uses the internet, which sets the defaults of the online extras (docs/INTERNET.md). Unset = the behaviour before the setting existed. Settings → Privacy → Internet in the dashboard |
| `AI_FEATURES` | `true` | Whether Domovoi may use its chat models at all (AI chat and questions). `false`: voice commands still run on their fixed phrases, speech recognition and the voices stay, a question gets a fixed "set up for home commands" answer and Chat is hidden. Settings → Chat & AI → Models |
| `CONNECTIVITY_PROBE_TARGET` | `1.1.1.1:443` | `host:port` probed every 30 s (not dialed at all under `INTERNET_ACCESS=never`). Keep it on an internet address |
| `CONNECTIVITY_PROBE_INTERVAL_SEC` | `30` | Poll interval |
| `CONNECTIVITY_PROBE_TIMEOUT_SEC` | `2` | Per-probe timeout |
| `BOT_NAME` | `Domovoi` | Bot identity (used in responses) |
| `LOG_LEVEL` | `INFO` | Standard library logging level |
| `GUEST_QUEUE_EDITING` | `true` | Guests (a phone or browser with no household token) may change the queue of a room that is playing and pause / resume / skip / go back there — never clear, stop or start a room — until an admin bans them (Settings → Phones & browsers → Guests). `false` = the household token or an admin only, as before. Editable live in Settings |
| `ADMIN_RELOAD_WINDOW_MIN` | `60` | Minutes after the last admin change in a browser (signing in counts) that a reload of the dashboard (or a new tab in that browser) stays signed in with no password prompt; only that browser's session cookie can resume it, and signing out, revoking the session or a password change ends it. Afterwards a reload is view only until you sign in again. `0` = every reload is view only. `0`–`60`: the admin sign-in itself signs out after 1 hour idle (`ADMIN_IDLE_TIMEOUT_MIN`, a constant in `domovoi/config.py`). Editable live in Settings |
| `HOME_PROBLEMS_VISIBILITY` | `everyone` | Who sees the dashboard Home page's "needs attention" rows: `everyone` (household members see the ones that explain what they notice, an admin sees all), `summary` (one neutral line) or `admins` (only an admin). Editable live in Settings |
| `CHAT_MODE_ENABLED` | `false` | Master gate for conversational chat mode. Off → `LettaStubClient`, Letta never contacted |
| `CHAT_SILENCE_TIMEOUT_SEC` | `30.0` | Auto-exit an open-mic conversation after this much silence |
| `LETTA_BASE_URL` | `http://localhost:6283` | Self-hosted Letta server (the `letta` compose service) |
| `LETTA_TOKEN` | *(random, written on first bootstrap)* | SDK token = the server's `LETTA_SERVER_PASSWORD` (compose hands Letta the same value). Generated per install by `python -m domovoi.env_bootstrap`; `--repair` adds one to an older `.env`, and compose refuses to run without it. The core's own default (`domovoi-local`, the old shared value) only matters for a Letta started some other way |
| `LETTA_MODEL` | `ollama/qwen2.5:14b` | Letta LLM handle (local Ollama) |
| `LETTA_EMBEDDING_MODEL` | `ollama/nomic-embed-text:latest` | Letta embedding handle — REQUIRED on self-hosted Letta |

## Adding a new handler

1. **Create** `domovoi/handlers/<your_handler>.py`:

   ```python
   from domovoi.handlers.base import Handler, HandlerDisplay
   from domovoi.models import Context, Intent, Response

   class YourHandler(Handler):
       name = "your_handler"
       priority_band = 400       # required; see the band map in handlers/__init__.py
       display = HandlerDisplay(label="Your handler", tone="info")   # required
       requires_network = "no"   # or "degraded" | "yes"

       tool_schema = {
           "name": "your_handler",
           "description": "What this handler does.",
           "parameters": {"type": "object", "properties": {...}, "required": [...]},
       }

       def __init__(self) -> None:
           self.fast_paths = [
               # (re.Pattern, method-on-Handler)
           ]

       async def execute(self, intent, ctx, session) -> Response:
           ...

       async def execute_from_tool(self, args, ctx, session) -> Response:
           ...

       # REQUIRED if requires_network != "no":
       async def fallback_offline(self, intent, ctx, session) -> Response:
           return Response(text="I can't do that right now — no internet.")
   ```

2. **Register** it in `domovoi/handlers/__init__.py`:

   ```python
   from domovoi.handlers.your_handler import YourHandler
   _CORE_HANDLERS = [..., YourHandler()]   # order here does not matter
   ```

   The registry sorts on `(priority_band, core first, plugin slug, name)`;
   add a `# band rationale:` comment beside `priority_band` and a line to the
   band map at the top of that file.

3. **Tests:**
   - `test_registry.py` automatically checks that your handler implements `fallback_offline` if needed.
   - Add handler-specific tests in `tests/test_<your_handler>.py`.

4. **Schema:** if you need new tables or columns, write a **new** migration file with the next free number in `domovoi/db/migrations/` (`V039__<desc>.sql` and up at the time of writing). Never edit a migration that has shipped.

## Package map

The permanent conventions are in the repo-root `AGENTS.md`. Where the parts
of this package live (each module's own docstring is the detail):

| Where | What |
|---|---|
| `main.py`, `config.py`, `config_schema.py`, `bootstrap.py` | The FastAPI app and its lifespan, the settings model, the editable-settings registry the dashboard's Settings reads, and the Windows DLL bootstrap (never reorder its imports) |
| `streaming.py`, `router.py`, `models.py` | The satellite WebSocket, the intent router, and the `Context` / `Intent` / `Response` types |
| `handlers/` | The voice and chat commands, one module each, registered by priority band (`handlers/__init__.py` has the band map); `handlers/shared/` holds what several share |
| `workers/` | Background workers: library indexing and enrichment, lyrics, news, podcasts, timers, pruners, wake-word training, printing, the container guard |
| `clients/` | Wrappers for Whisper, Piper, Ollama, MPD, MusicBrainz, SearXNG, Letta and the like |
| `db/` | Flyway migrations (`db/migrations/V###__*.sql`), repositories, the session factory |
| `sdk/`, `plugins_runtime/`, `plugin_http.py`, `webkit.py`, `capabilities.py`, `events.py` | The plugin SDK, the loader, installer, manifest and contract checks, and the web-side kit (see `docs/PLUGIN_DEVELOPMENT.md`) |
| `chat_titles.py`, `phone_voice.py`, `ai_features.py` | The Chat page's rules shared with the app: titles, the phone's chat mic, and the household's AI switch |
| `help_desk/` | Domovoi as its own help desk: the manual, FAQ, troubleshooting guide and installed plugins' help files, searched and answered from only what they say |
| `lookup.py`, `lookup_web.py`, `lookup_answer.py` | Lookup sources (local, api, web), the permission-first lookup chat uses, and the answer rules |
| `doc_extract/`, `doc_qa/` | Text out of an attached document (PDF, Word, ODF, Markdown, text, spreadsheets) in a capped worker process, and finding and answering from it. In `doc_qa/`: `calc.py` ("calculate exactly": the model lists the numbers, our code does the sum and refuses what it can't read strictly), `headsup.py` (the short card before a task the app has measured as shaky) and `letter.py` (a photographed letter: transcribed, then explained with the dates and amounts quoted from the letter itself) |
| `drafts/` | Chat drafts: the model writes content, our template code makes the `.docx` or PDF (four templates, every version kept); the bundled Liberation fonts and their licence sit in `drafts/fonts/` |
| `voice_docs/`, `handlers/documents.py` | Documents by voice in any room: "read me the lease", and "take a letter to the landlord" (dictation becomes a letter draft saved in Documents, never sent anywhere) |
| `printing/` | Printing and scanning on the home network: IPP, AirPrint, Mopria, eSCL; our own protocol code, with pypdfium2 and ReportLab for pages |
| `egress.py`, `internet_profile.py`, `net_safety.py`, `searxng_service.py` | The internet answer and everything that must obey it |
| `phonemizer/` | Text to phonemes for the Piper voices, without espeak-ng (its own README) |
| `media_tags/`, `lyrics/` | Our own audio tag reader, and lyrics (embedded, sidecar, optional LRCLIB) |
| `container_guard/` | Watches the Docker containers Domovoi and its plugins expect |
| `satellite_*.py`, `satellite_media/`, `usb_stick/`, `join_page/` | Satellite pairing, upgrades, bundles, prepared SD media, the room stick, and the page that hands out the app |
| `voice_*.py`, `wake_*.py` | Voice identification and history, voice settings, wake-word evaluation and training |
| `admin_auth.py`, `auth.py`, `server_identity.py`, `transport_guard.py` | The admin account and sessions, server identity (signing), and request guards shared by both processes |
