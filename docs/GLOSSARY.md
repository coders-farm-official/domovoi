# Glossary

Every Domovoi term you'll meet in these docs, in the dashboard, or in the code — alphabetical, defined in plain English. Cross-references in *italics* point at other entries here.

**Room or satellite?** Two different things. A **room** is a place in the house: its name, voice, music queue, wake words, timers and quiet hours ("the Kitchen room"). A **satellite** is a device that gives a room an ability ("a satellite in the Kitchen"). Today's satellites are *voice satellites*: a Raspberry Pi, a spare PC or laptop, or a phone or tablet in the app's *room mode*. A room can hold several satellites (1.5.0). Some dashboard and app labels still name the device after its room ("prepare a room's SD card", "room mode"; the phone apps say "Use this phone in a room"); they mean the satellite. Spoken commands that say "satellite" or "room" both work.

---

**Acquisition** — a structured request to obtain media for the local library ("get me this song", by search text or URL). Acquisitions go into a queue table where a *fulfiller* picks them up; with no fulfiller installed they simply wait, visibly, until one is. See *media acquisition queue*.

**Admin session** — the bearer token you get by logging in with the admin password: it lasts 90 days at most, and from 1.4.0 it also signs out after 1 hour idle (an hour with no change made as admin). Risky operations on both the dashboard (port 6369) and the core API (port 6370) accept only this token; it's minted once against a shared table, so one login covers both.

**AEC (acoustic echo cancellation)** — removing the satellite's own speaker output from its microphone signal. The XVF3800 array does this on-chip, which is what makes reliable *barge-in* and open-mic *chat mode* possible; the 2-mic HAT has no AEC. (The wake greeting does not need it: the satellite plays it before it listens — see *wake acknowledgement*.)

**AI features** — the household's switch for everything that asks a language model ("AI chat and questions", in Settings → Chat & AI → Models; `AI_FEATURES` in `domovoi/.env`; on by default). Off, nothing asks a model: voice commands keep working on their usual phrases, and speech recognition, the voices and the *wake word* stay. See the [FAQ](FAQ.md#is-ai-optional).

**Band** — see *priority band*.

**Barge-in** — interrupting Domovoi while it's talking: the satellite keeps listening during TTS playback and cuts playback the moment it hears real speech (or, in the stricter mode, only the wake word). Tunable per satellite in `~/.domovoi/config.toml`.

**Bundled plugin** — a plugin that ships in the Domovoi repository itself and installs from there, rather than from a third-party zip. The radio plugin (`plugins/radio`, publisher Coders Farm) is the bundled reference example.

**Capability** — a named service a plugin *provides* or *consumes*, declared in its manifest (e.g. the radio plugin provides `now-playing-source:radio` and consumes `media-acquisition-queue`). Capabilities are how core matches features to whichever plugin implements them without knowing provider specifics.

**Chat mode** — an optional open-mic conversation mode ("let's have a chat"): turns flow back and forth without repeating the wake word, backed by a self-hosted Letta agent on the local Ollama. Off by default, and requires a full-duplex satellite (XVF3800) because the open mic needs *AEC*.

**Confirmation kind** — the namespaced label (`core.<kind>` or `<plugin-slug>.<kind>`) on a pending yes/no question Domovoi has asked you ("Should I remember that?"). Each session holds at most one pending confirmation, and the kind routes your "yes" back to the feature that asked.

**Container guard** — Domovoi watching the Docker containers it runs (the database, each room's music player, the search helper, plugin containers): one that stops or goes missing opens an incident with a banner (Settings → System → Health), and one that looks tampered with pauses risky changes until an admin reviews it. See [Container guard](CONTAINER_GUARD.md).

**Core** — the central voice service (`domovoi/`, FastAPI, port **6370**): speech-to-text → intent routing → handlers → text-to-speech, plus satellite WebSockets, persistence, background workers, and the plugin runtime. When docs say "the core" or "the Domovoi server," this is the process they mean.

**Dashboard** — the web management UI (`web/`, separate FastAPI process, port **6369**). It reads the same Postgres as the core and proxies live actions (restart a satellite, play music) to the core's admin endpoints.

**Dev install** — registering a plugin directory in place with `domovoi plugin dev <path>` for local development: same manifest validation as a real install, but no zip, no lockfile requirement, no trust screen. See [Plugin Development](PLUGIN_DEVELOPMENT.md).

**Device** — a browser or phone that has introduced itself to the server (`POST /api/devices/register`), identified by the id it already mints for resume positions (`browser-…`, `android-…`) and carrying a human NAME you can edit. The name is what a *room queue* shows in its "added by" tag and what a *queue block* can match on. Registering and renaming take the *household token*, so an unpaired client cannot introduce itself at all; within the household the id is still self-asserted, which is why a queue block is household policy rather than a security boundary. Not to be confused with a *satellite*, which serves a room, not a person.

**Drop-in** — a live two-way audio call into a room, through its satellite ("drop in on the kitchen"), relayed by the core as raw audio with no STT or TTS in the path. The receiving room either auto-answers or is asked first, depending on the configured accept mode. Usually room-to-room, but the Android app can also drop in *from your phone*: it joins the room's audio bridge over `WS /v1/dropin/{room_id}` as a call peer without registering as a satellite (see [API_REFERENCE.md](API_REFERENCE.md)).

**Event bus** — the core's in-process publish/subscribe channel (`core.*` events, `plugin.<slug>.*` for plugins). Fire-and-forget with no delivery guarantee — anything that must survive a crash uses a database queue instead, and bus-driven cleanup is always backed by a periodic reconciliation sweep.

**Fast path** — a hand-written regex pattern on a handler that matches a command directly ("set a timer for ten minutes") and dispatches with no LLM involved. Fast paths are the low-latency spine of the router; only unmatched utterances fall through to *tool routing* and Q&A.

**Fulfiller** (acquisition fulfiller) — a *provider plugin* that registers the `media-acquisition-fulfiller` capability: it claims pending rows from the *media acquisition queue*, obtains the media from an external source, and completes or fails the row.

**Flyway** — the migration tool that owns the database schema. Core migrations are append-only SQL files under `domovoi/db/migrations/`; you run them with `docker compose run --rm flyway`.

**Guest** — a phone or browser holding no household credential (not paired, not signed in) on a box that has finished setup. A guest may change the *room queue* of a room that is playing (add, remove one at a time, reorder — no clear, and never the song playing now) and pause, resume, skip or go back there (never stop), throttled per address, until an admin bans it (a *guest ban*). `GUEST_QUEUE_EDITING` turns it off.

**Guest ban** — an admin rule barring a *guest* from changing the music in every room, queue and playback alike. Matches the guest's self-asserted browser id OR its network address, and never applies to a paired device or an admin. Household policy, not a security boundary, like a *queue block*. Managed in Settings → Household → Phones & browsers → Guests, from the guests the core recorded acting this week.

**Handler** — the unit of voice functionality: a class that declares its *fast paths*, a tool schema for LLM routing, its network needs (`requires_network: no | degraded | yes`), and an offline fallback. Timers, music, intercom, news — each is a handler; plugins add more.

**Help desk** — Domovoi answering questions about Domovoi, in chat or by voice, from its own user manual, FAQ, troubleshooting guide, an entry for every dashboard error and installed plugins' help. It names the section it used, or says the manual doesn't cover the question. The **?** in the dashboard's top bar opens it. With *AI features* off it is a plain search. See the [FAQ](FAQ.md#how-do-i-ask-domovoi-for-help).

**Household token** — the shared secret a phone or browser presents so the server knows it belongs to the household (the `X-Device-Token` header; the API calls it the device token). An admin sees it under Settings → Household → Phones & browsers → Household token. It is not the *admin session*: it opens everyday features, not risky ones.

**ICY metadata** — the `StreamTitle` now-playing tags many internet radio streams embed. The radio plugin's ICY poller reads them as the cheap first tier of song detection, with audio sampling as the fallback.

**Intercom** — one-way announcements to one room or every room ("announce to the house: dinner's ready", "tell the kitchen the package arrived"). One-way; for two-way audio see *drop-in*.

**Intents log** — the audit table (`intents_log`) that records every routed voice turn: transcript, which handler matched, via which *matched path*, and who was speaking. Writing it is non-optional by design; the conversation log is its sibling.

**Internet answer** — the household's reply to "Will your Domovoi have internet?": **Yes, always**, **Sometimes** or **No, keep everything in the house** (Settings → Privacy → Internet; `INTERNET_ACCESS`). It sets the defaults of every online extra; **No** makes the server contact nothing outside your network. See [INTERNET.md](INTERNET.md).

**Letta** — the self-hosted agent framework that backs *chat mode*, running in its own container with its own database, entirely on the local Ollama. Only conversational turns touch it; normal commands never do.

**Listen along** — a paired phone at home playing the music of a room itself, on its speaker or headphones, as a listener of that room's queue (1.5.0). A listener is never one of a group's rooms: it follows the music when the queue moves to another room, stops when the music stops, and changes nothing when it leaves. The room's card shows "Sam's phone is listening along".

**Listening history** — the songs each room, browser and phone played, and for whom; what *Up next* learns from. Kept 1 year by default (Settings → Privacy → Listening history: 90 days, or Don't keep).

**Local-first** — Domovoi's core contract: the voice pipeline (wake word, STT, routing, LLM, local TTS) runs entirely on your hardware, every handler declares its network needs, and anything that needs the internet must degrade honestly when it's absent. See the [FAQ](FAQ.md#does-it-work-offline).

**Lookup** — a chat looking something up outside itself ("look up …", "what does this page say: https://…"). Domovoi's own manual and an offline library are searched first; before anything goes online, a card shows the exact words and where they go: Allow once, Allow in this chat, or Not now. See the [FAQ](FAQ.md#does-domovoi-look-things-up-online).

**Manifest** — a plugin's `domovoi-plugin.toml`: identity (slug, publisher, version), entry points, declared handlers and workers, capabilities, permissions and warnings, dependencies, web pages. It's what the install preview renders and what the runtime validates.

**Matched path** — how a turn got routed, as recorded in the *intents log*: `fast` (regex fast path), `llm` (LLM tool call), `qa` (LLM answer); offline fallbacks log `fast_offline` / `llm_offline`. Other core values include `confirmation`, `auto_search`, and `volatile_offer`. An open vocabulary — plugins can register their own values.

**Media acquisition queue** — the `media_acquisitions` table: the single funnel through which voice commands, dashboard actions, chat tools, and plugins request media, in a generic format no provider ever leaks into. States: `pending → claimed → done`, or `failed` / `unfulfillable`.

**MPD (Music Player Daemon)** — the per-room music engine. Each room gets its own MPD container (queue, current track, independent playback state), lazily created on the room's first connection: control ports start at **6650** and HTTP stream ports at **8050**, counting up per room. The satellite plays the room's HTTP stream through `mpg123`.

**music_ready handshake** — the start-of-playback protocol: the core queues the track paused, tells the Pi to spawn its stream player, waits for the Pi's `music_ready` frame, then unpauses — so the first second of a song doesn't stutter. A fallback timer resumes playback anyway if the frame never arrives.

**Noise gate** — the satellite-side loudness floor: frames quieter than a threshold are ignored even if they sound like speech, so the TV two rooms away doesn't trigger captures. Self-calibrating by default from real ambient audio.

**Now-playing source** — the registry entry a feature stamps when it starts external (non-library) playback in a room, so the dashboard's now-playing card, the sweeper, and favorites all work generically. The radio plugin registers `radio`; core never learns provider vocabulary.

**Ollama** — the local LLM server (port 11434). Domovoi runs up to three models through it: a small fast one for conversational Q&A, a larger schema-reliable one for *tool routing*, and a small vision model for pictures in chat (optional). With *AI features* off it runs none of them.

**One Chat** — the app's Chat: a single list that holds the chats on the home server (private to the device that started them unless shared with the household; the house's admins can read them all) and the ones on the phone itself, each marked with where it runs. The dashboard's chat is the home server's side of it.

**openWakeWord** — the on-satellite wake-word engine. Ships prebuilt models (`hey_jarvis`, an older install's default and every room's word until its server gives it one) and supports custom models trained from your own recorded clips.

**Piper** — the local neural TTS engine that speaks every reply, with the computer's own system voice as the fallback. Domovoi offers three public-domain Piper voices (Norman, Kristin, Linda), run on ONNX Runtime and fed by its own text-to-phoneme converter (`domovoi/phonemizer`, no espeak-ng). Voice models download once or can be uploaded on the dashboard's Voices page.

**Plugin schema** — the private Postgres schema (`plugin_<slug>`) where a plugin keeps its tables, with its own migration ledger. Plugins never run DDL against core tables; a linter enforces the boundary.

**Priority band** — a handler's explicit dispatch-order number: the router tries fast paths in ascending band order, so a greedy catch-all pattern in a late band can't poach phrasings from more specific handlers. Ties break deterministically (core first, then plugin slug).

**Provider plugin** — a separately installed plugin that connects Domovoi to an external media source, by acting as a *fulfiller*, a streaming search provider, or both. Core ships with none; the generic queue means you choose what, if anything, to install.

**Queue block** — an admin rule barring a *device* from editing a *room queue*, scoped to one room or all of them. Matches on device id OR device name, so it survives both a rename and a reinstall. Household policy, not a security boundary: a device id is self-asserted, so this settles who controls the kitchen speaker rather than keeping out an attacker. Managing blocks needs the admin password, which is what stops them being lifted from the blocked device.

**Realtime channel** — the live-update path from database to browser: a feature fires a Postgres NOTIFY on commit, the dashboard's listener maps it to a named channel (e.g. `radio.stations`) and pushes a fresh snapshot over WebSocket. Plugins declare theirs in the manifest.

**Release channel** — which updates a server follows: `stable` (releases only, the default for new installs) or `main` (every change as it lands). Chosen in Settings → System → About & updates, which also names the release the server runs (`1.3.0`, or `1.3.0 + 14 (abc1234)` between releases). The Android app has its own version number. See [LINUX_HOST.md](LINUX_HOST.md#release-channels).

**Room** — a place in the house: its name, voice, music queue, wake words, timers and quiet hours. Identified by the stable `room_id` in its satellite's config. Rooms are what the intercom, drop-in, music playback, and Settings → Household → Rooms address; a room can hold several *satellites* and has one *MPD* instance; every satellite in it plays the room's sound in sync.

**Room mode** — the Android app's feature that turns a phone or tablet into a *satellite* for a room (voice, plus the room screen, a display for that room): on its charger it listens for the *wake word*, answers, plays the room's music and takes announcements. See [Spare-device satellites](SPARE_DEVICE_SATELLITES.md#phones-and-tablets-room-mode).

**Room queue** — the play queue a room's speaker draws from. It lives in that room's *MPD* instance, not in the database, and it is SHARED: every household client sees the same list and can add to, reorder, or clear it (a *guest* only while the room is playing, and never clear). Domovoi annotates it rather than copying it — `room_queue_items` records which *device* added each entry, keyed by MPD's songid (stable across reorders, unlike a position), which is what the "added by" tag reads. Distinct from each client's own player queue, which never leaves that device.

**Satellite** — a device that gives a *room* an ability; today's are voice satellites, one per room. The classic one is a Raspberry Pi (Zero 2 W / Pi 4) with a ReSpeaker mic board, running the client in `satellite/`. It owns the local audio loop — wake word, VAD endpointing, *barge-in*, LEDs — and streams audio to the core over a WebSocket (`ws://<server>:6370`). Config lives in `~/.domovoi/config.toml` on the Pi; it runs as the `domovoi-satellite` systemd service. A spare Linux or Windows laptop or PC can be one too (the `generic_pc` profile, installed from the dashboard's **add a spare device**; no LEDs and no root helpers), and so can an Android phone through the app's room mode: see [SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md).

**Session context** — the per-room short-term memory in the `sessions` table: recent turns, the pending confirmation, expectation state ("waiting for a name"). It's what makes "yes", "repeat that", and follow-up questions work.

**Setup code** — the 8-word one-time code written to `~/.domovoi/setup-code.txt` on first boot (and printed by the core only when it runs in a terminal, never into the journal). Entering it on the dashboard proves you control the server and lets you set the admin password; the file is deleted once used. `python -m domovoi.main --reset-admin` regenerates it on a house that was never set up (on a claimed one it makes a reset code instead).

**Reset code** — 12 letters and numbers that set a new admin password without the old one: made by the Windows tray icon or by `--reset-admin` on a Linux server, typed under **Forgot password?**. One use, 15 minutes, five tries.

**Song recognition** — the library enricher identifying badly tagged songs by their audio fingerprint (AcoustID, with a free key in Settings → System → Advanced) and filling in names, year and genre from MusicBrainz. An answer is used only when it agrees with the song's own names: its title (from the tags, or the file name), and its artist when the song has a real one; never a cover, remix or instrumental the file doesn't name. Every name it changes is kept in a change history, so a whole run can be undone (see **Tag change**).

**Stub mode** — `USE_STUBS=true`: Whisper, Ollama, and TTS are replaced by deterministic fakes so the full test suite (and a hardware-less dev loop) runs without CUDA, models, or audio. The test config forces it on.

**Tag change** — one row of `library_tag_changes` (V088): a track's names, MusicBrainz ids, year and genre before and after song recognition, its repair or the re-match changed them, under the batch id of that run. Undoing a batch puts the old names back on tracks that still have the new ones, never on a track someone edited by hand. The files' own tags are never written.

**Tool routing** — the router's second tier: when no *fast path* matches, the tool-call model picks a handler and arguments from the handlers' tool schemas. Slower than a fast path, smarter about phrasing; logged as `matched_path = llm`.

**Trust screen** — the unskippable confirmation step of a plugin install: publisher, permissions, the plugin's own warnings, and the blunt statement that a plugin runs with full access to your server. No plugin code executes before you accept it.

**Up next** — what keeps the music going when the songs you asked for run out: the rest of the list a song came from, or similar songs from your library, each with why it was picked. Works in the browser, in the rooms and on the phone; the **autoplay** switch turns it off. Picks always come after the songs people add.

**VAD (voice activity detection)** — the classifier that decides which audio frames contain speech. The satellite uses it to find the end of your utterance and to detect *barge-in* during playback.

**Voice profile** — a locally stored voice embedding tied to a person, enrolled by introduction ("I'm Sarah") and matched on every utterance so Domovoi knows who's talking. Powers per-person memory and personalization; "forget me", said in that person's own voice, deletes it (a voice that only claimed the name loses just the samples it added).

**Wake acknowledgement** — what a satellite does when it hears the *wake word*, before it listens for the command: a spoken greeting from the greeting bank (the default), a short chime, or the light alone (`[wake] ack_mode`, per satellite, also in the dashboard's satellite Settings). The sound plays to its end and the mic audio under it is dropped, so the satellite cannot hear — and answer — its own greeting.

**Wake confirmation** — how long the *wake word* must be heard before a satellite wakes, in 80 ms steps (`[wake] patience_frames`, default 2): longer ignores short blips from a TV or phone. Per room, in its Settings tab, beside *wake sensitivity*.

**Wake sensitivity** — the score the *wake word* must reach for a satellite to wake (`[wake] threshold`, 0–1, default 0.7; higher wakes less). Per room, in its Settings tab; pushing a trained word sets it to that word's own value.

**Wake word** — the phrase that opens the mic. A new room is given the household's wake word ("Domovoi", `domovoi_v1`, on a new install; `hey_jarvis` on an older one); rooms that have a word keep it. Detection runs on the satellite via *openWakeWord*; custom words ("Hey Domovoi") are recorded, trained, and pushed to rooms from the dashboard's Settings → Voice → Wake words, with trained models synced into the Pi's `~/.domovoi/wake_models/` cache.

**Whisper** — the local speech-to-text model (`faster-whisper`): `small.en` on the CPU on a server set up by the installers, `large-v3` on CUDA by default on one set up by hand. All transcription happens on the server; no audio goes to any cloud STT.

**Worker** — a background loop in the core (or a plugin): the timer watcher, news fetcher, library enricher, playback-state sweeper, wake-word trainer, and friends. Plugins declare theirs in the manifest as `poll`, `longrun`, or `startup` workers.

**XVF3800** — the ReSpeaker XVF3800 USB 4-mic array, the premium satellite mic board: on-chip *AEC*, 60 dB auto gain, beamforming, and a 12-LED ring. The alternative is the simpler ReSpeaker 2-Mics Pi HAT. See [Satellite Hardware](SATELLITE_HARDWARE.md).

---

*Missing a term? The [Architecture](ARCHITECTURE.md) and [Plugin Development](PLUGIN_DEVELOPMENT.md) docs go deeper on most of these.*
