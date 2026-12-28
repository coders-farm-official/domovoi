# Satellite wire protocol (v0.1)

The satellite ↔ core contract on `WS /v1/stream/{room_id}` — bidirectional,
mixed text (JSON control frames) + binary (raw PCM). This page mirrors the
authoritative contract comment at the top of `domovoi/streaming.py`; if the
two ever disagree, the code comment wins.

**Audio format, both directions:** 16 kHz mono int16 little-endian PCM for
capture. The server declares the actual TTS sample rate per response in
`response_start` (piper ≈ 22 kHz, system varies); clients
resample if their playback device can't take it directly.

**Ownership:** the Pi owns wake-word detection, VAD, noise gate, and barge-in
detection. The server owns STT, intent routing, TTS, and the response
lifecycle.

## Connect and a normal turn

```mermaid
sequenceDiagram
    autonumber
    participant Pi as Satellite Pi
    participant S as Core (StreamSession)

    Pi->>S: (WS connect /v1/stream/kitchen)
    Note over S: hello gate — nothing is provisioned, registered<br/>or acknowledged until an accepted hello arrives.<br/>No hello within SATELLITE_HELLO_TIMEOUT_SEC (5 s) → close
    Pi->>S: hello {room_id, wake_word, synced_sha,<br/>supports_full_duplex, pairing_token,<br/>sat_type?, mic_enabled?, speech_pause?,<br/>capture_control?, announce_after_session_end?,<br/>supports?, board?, wake_words?, wake_words_max?}
    Note over S: pairing check (V002): a matching token is accepted,<br/>a first-time token is parked for approval (the default)<br/>or claims the room when SATELLITE_PAIRING_STRICT is off.<br/>Mismatch / missing token → error + close.
    Note over S: ensure_room("kitchen") — lazily provisions<br/>this room's MPD container, then registers the session
    S-->>Pi: ready {protocol_version:"0.1", room_id,<br/>bot_name, audio_sample_rate_in:16000, features}
    Pi->>S: config_status {config}          — cached per room
    Pi->>S: volume_status {level}           — cached per room
    Pi->>S: voice_status {voice}            — cached per room

    loop every ~60 s
        Pi->>S: wifi_status {rx_mbits, tx_mbits, ssid}
    end

    Note over Pi: wake word fires
    Note over Pi: acknowledge ([wake] ack_mode): greeting or chime<br/>plays to the end, mic audio under it dropped
    Pi->>S: utterance_start {trigger:"wake_word", utt}
    Pi->>S: binary PCM …
    Pi->>S: speech_pause {utt, frame, last_voiced_frame} (features only)
    Note over S: copy the buffer, start Whisper on it<br/>(then the voice embedding)
    Pi->>S: binary PCM (the rest of the silence) …
    Pi->>S: utterance_end {greeting_played, greeting_clip, ack_before_capture,<br/>utt, frames, last_voiced_frame, exit_reason, voiced_frames, ...}
    Note over S: last voiced frame inside the copy → use its transcript,<br/>otherwise transcribe the whole buffer
    S-->>Pi: transcript {text}
    S-->>Pi: response_start {text, matched_handler, matched_path,<br/>session_id, online, audio_sample_rate}
    S-->>Pi: binary PCM (TTS) …
    S-->>Pi: response_end {interrupted, expect_followup,<br/>pi_action?, pi_action_arg?}
```

## Client → server frames

| Frame | Payload | Meaning |
|---|---|---|
| `hello` | `room_id`, `wake_word`, `synced_sha`, `supports_full_duplex`, `pairing_token`, `sat_type?`, `mic_enabled?`, `supports?`, `board?`, `form_factor?`, `wake_words?`, `wake_words_max?` | **Must be the first frame.** The server creates and sends nothing for the room — no MPD provisioning, no `active_sessions` entry, no `ready` — until a `hello` has passed the pairing check; a socket that sends no `hello` within `SATELLITE_HELLO_TIMEOUT_SEC` (default 5 s), or sends any other frame first (`error{reason:"hello_required"}`), is closed with code 1008 and leaves no room behind. `supports_full_duplex` reports on-chip AEC (XVF3800 true, 2-Mic HAT false) — the server refuses drop-ins for rooms that can't capture while playing. `synced_sha` is the code-version label from the Pi's last satellite-code sync, used to flag out-of-date satellites on the dashboard. `pairing_token` (optional) is the Pi's per-device WS-auth secret (`~/.domovoi/pairing_token`); the server stores only its sha256 and binds the room to it **trust-on-first-use** — see [Pairing (WS auth)](#pairing-ws-auth) below. `sat_type` (optional, `"voice"`\|`"video"`, default voice) declares the satellite kind; when explicitly present it's also persisted to the `satellites` table so offline rooms keep their type. `mic_enabled` (optional, default true) reports whether the voice-input stack runs — false on mic-less video builds; the server then refuses wake-recording/drop-in/chat for the room. `speech_pause` (optional, default false) says this client reports its own pauses (`speech_pause` / `speech_resume`) and each capture's last voiced frame whenever `ready.features` lists `"speech_pause"`; the server then uses those instead of judging pauses from the audio. `capture_control` (optional, default false) says this client stops a capture on `end_capture` — only then is it ever ended early ([Early commit](#early-commit)); a Pi sends its `[listen] early_commit` setting here. `announce_after_session_end` (optional, default false) says a `response_start` clears the client's barge-in drop (`stop_playback`), so an announcement that arrives after a reconnect or a failed turn plays; the server cannot hear whether audio played, so for a client without it (satellite code from before 06f486b) it logs one WARNING per connection that timer and reminder announcements there will be silent until the satellite is upgraded. `prev_health` (optional, 2026-10-09, at most 16 KB) is the record the previous life of the satellite's process left in `~/.domovoi/last-health.json`: its last health sample, `prev_boot_id` (the kernel boot id it ran under, so a reboot can be told from a service restart), `offline_diag` (one entry per failed connect while it was disconnected — timestamp, failure class (`dns`, `tcp_refused`, `tcp_timeout`, `tls`, `handshake`, `close_<code>`, `closed_before_ready`), whether the gateway and the core answered, the Wi-Fi link and NetworkManager state, the action taken; at most 50), the self-check `actions` it took and `last_exit_reason` (why it exited, or `shutdown: requested` for a restart someone asked for). The server keeps it — only from a `hello` whose `pairing_token` matched the room, and at most 16 KB of it whichever field is large — as the room's last outage (memory and V022 `satellite_outages`, the last 20 per room; the same record carried again is stored once), logs it at WARNING (INFO for a requested shutdown), and the satellite carries it in every `hello` until a `ready` that lists `"health"` acknowledges it. An older server ignores the field, and its `ready` does not count as the acknowledgement. `supports` (optional list) and `board` (optional slug, e.g. `"linux_pc"`) say what the device can do and what it is: see [Declared abilities](#declared-abilities-supports-and-board). `form_factor` (optional, 1.5.0, a room-mode board only: `android_room`, `ios_room`) is `"phone"` or `"tablet"`; anything else, or none (an app from before 1.5.0), counts as `"phone"`. The server keeps it on the connection (and by satellite id until it restarts) and shows it as the satellite's `kind` in `GET /api/rooms`. Without `supports` — every Pi before 1.5.0 — nothing changes. A 1.5.0 Pi sends a list so it can name `wake_claim`: everything a hello without one is assumed to have, plus `wake_claim` (`PI_SUPPORTS` in satellite/client.py, `room_turns.pi_hello_supports` in the fixtures), so it loses nothing it had. `wake_words` (optional list, 1.4.0) names every word the device listens for, main word (`wake_word`) first; `wake_words_max` (optional int, 1-5) how many words it can run at once (satellite/wake_words.py: a Pi Zero 2 W 3, anything else 5; a phone in room mode 3 when it is 32-bit or has ~2 GB of memory or less, else 5, android roommode/WakeWords.kt). The server never sends it more than that and keeps the number (`room_wake_words.device_max`, V063); a device without the key runs one word and is sent its main word only. |
| `utterance_start` | `trigger: "wake_word" \| "barge_in" \| "push_to_talk" \| "followup" \| "wake_clip"`, `utt?`, `backlog_ms?`, `wake_ms?`, `wake_score?`, `wake_word?` | Begins an utterance; cancels any in-flight response. `backlog_ms` / `wake_ms`: the [capture clock](#the-capture-clock). `wake_score` (after a wake word, 0..1, satellites from 2026-11-09): the wake's peak openWakeWord score, kept on the turn's history row (`conversation_log.wake_score`, V044). `wake_word` (after a wake word, 1.4.0): which of the room's words fired, kept on the same row (`conversation_log.wake_word`, V063) and logged by the core. `wake_clip` marks a wake-word **training clip** (dashboard-initiated recording mode): the following PCM is saved as a positive clip WAV, never transcribed or routed. `utt` (optional) is the client's own number for this capture, increasing per connection; the capture's hints and its `utterance_end` repeat it, so a message about an older capture is recognisably stale. |
| `utterance_end` | `greeting_played`, `greeting_clip?`, `ack_before_capture?`, `ack_voiced_frames?`, `ack_skipped_talking?`, `utt?`, `frames?`, `last_voiced_frame?`, `first_voiced_frame?`, `exit_reason?`, `voiced_frames?`, `trailing_silent_frames?`, `silence_limit_frames?`, `sat_ms?`, `backlog_ms?` | Ends the utterance; the server transcribes and routes (or saves the clip). `greeting_played` tells the server to strip a wake greeting that bled past the AEC, and to drop a turn whose transcript is nothing but that greeting. `greeting_clip` (optional, sent with `greeting_played`) names the clip that played (`greet_<hash>.mp3`), so the server matches only that line; without it the whole enabled greeting bank is used. `ack_before_capture` (optional, sent only as `true`) says the wake acknowledgement — greeting or chime — played to its end BEFORE this capture opened, and the Pi dropped what its mic heard meanwhile (see [The wake acknowledgement](#the-wake-acknowledgement)): the server still strips a leading greeting copy (the safety net for an echo tail) but never drops the turn as greeting-only, since such a capture cannot hold the whole greeting. `ack_voiced_frames` (optional, with `ack_before_capture`) counts the frames the Pi's speech test called voice among those it dropped under the acknowledgement and its tail — someone talking over the greeting; the core keeps it with the other counts. `ack_skipped_talking` (optional, sent only as `true`) says the person was still talking when the wake word fired, so no acknowledgement played and the capture opened at once with what the mic heard after the wake word (see [The wake acknowledgement](#the-wake-acknowledgement)). `frames` (30 ms frames this capture sent), `last_voiced_frame` (0-based index of the last one the Pi's detector called speech) and `exit_reason` (`vad_silence_after_speech` \| `max_record_seconds` \| `shutdown` \| `server_endpoint`) let the server tell exactly whether a transcript it started at a pause covers everything said (see [Speculative transcription](#speculative-transcription)). An older satellite, which plays the greeting over its capture, may also send `no_speech_after_greeting`: a capture that heard voice only under the greeting and then waited out its `[greeting] reply_wait`, with a null `last_voiced_frame`. `voiced_frames`, `trailing_silent_frames` (the silent run it ended on) and `silence_limit_frames` (the run that ends one) complete the counts. Numbers only; with the reason, the core keeps them solely in the sidecar of an **opted-in room's command recording** (see SECURITY_PRIVACY.md). On a `server_endpoint` exit a satellite from 2026-09-30 on adds `voiced_after_end_ms` and `listened_after_end_ms`: it kept reading its mic, sending nothing, until its own silence timeout would have ended the capture (or the reply's audio may be playing), and says when speech came back after its last frame (0: it didn't) and how long it listened — see [Early commit](#early-commit). `first_voiced_frame` (1.5.0; 0-based index of the first frame the detector called speech, `null` when it heard none) lets the server transcribe a capture cut off at its cap from where the command began — see [Noisy rooms](#noisy-rooms-first_voiced_frame-150). An older server ignores them all: they are new fields on an existing frame, which is safe both ways. A new frame TYPE would not be: an older core answers an unknown type with `error`, which the satellite treats as the end of the turn. |
| `speech_pause` | `utt`, `frame`, `last_voiced_frame`, `greeting_played`, `greeting_clip?`, `ack_before_capture?`, `sat_ms?`, `backlog_ms?` | **Only when `ready.features` lists `"speech_pause"`.** The capture has had 8 silent frames (240 ms; the Pi's `[listen] speech_pause_ms`, 90-600 in whole frames) after speech: `frame` is how many frames it has sent, `last_voiced_frame` the last voiced one. Once per silence run. The server may start transcribing. `greeting_played` / `greeting_clip` / `ack_before_capture` as in `utterance_end`: the early-commit check screens the copy for the greeting the way the turn will. |
| `speech_resume` | `utt`, `frame`, `sat_ms?`, `backlog_ms?` | **Only when `ready.features` lists `"speech_pause"`.** Speech came back after a reported pause. Sent *before* the audio of the frame that resumed it (`frame` is the frames sent before it), so every frame the server receives while a pause stands is one the Pi called silence — the early-commit hold is counted on exactly that. |
| `barge_in` | — | Sent during TTS playback; cancels the in-flight response task. |
| `noisy_capture` | — | The Pi's noise-gate auto-tune found the capture unusably loud and bailed. The server answers with a stock apology TTS instead of transcribing. |
| `wifi_status` | `rx_mbits`, `tx_mbits`, `ssid`, `signal_dbm?`, `mode?` | Periodic link self-report (60 s default), cached per room for the "how's your wifi?" diagnostic and the dashboard. Since 2026-10-12: `signal_dbm` (the received signal, -120..0; what the dashboard colours by: at or above -60 good, -60 to -70 fair, below -70 weak — the rates are of the last frame, and an idle link reads the 1 Mbit/s beacon rate) and `mode` (`managed`, or `ap` while the radio hosts the setup hotspot). New fields on an existing frame: an older core ignores them, an older satellite omits them. |
| `health` | `seq`, `ts`, `rss_kb`, `hwm_kb`, `threads`, `fds`, `cpu_pct`, `sys_cpu_pct`, `load1/5/15`, `mem_free_kb`, `mem_avail_kb`, `swap_free_kb`, `soc_temp_c`, `throttled`, `throttled_flags`, `uptime_s`, `proc_uptime_s`, `boot_id`, `nm_state`, `gateway`, `gateway_ok`, `default_route`, `core_ok`, `core_host_ok`, `mic_expected`, `mic_fps`, `mic_q`, `playback_q`, `send_q`, `wake_loop_age_s`, `awaiting_response_s`, `idle`, `ws`, `ws_down_for_s`, `reconnects`, `wifi`, `log_ring`, `log_spool`, `battery?`, `mic_blocked?`, `reboot_needed?`, `net_step?`, `hostname?` | **Only when `ready.features` lists `"health"`** (2026-10-09). The satellite's health sample, one a minute (`[health] sample_interval_sec`), at most 4 KB: process memory and fds, CPU, load, free memory, SoC temperature and the `vcgencmd get_throttled` flags, uptime and the kernel's boot id, mic frames per second and the wake loop's heartbeat age (the two self-checks that catch a deaf-but-online unit), queue depths, the WebSocket state and reconnects since boot, the Wi-Fi link and NetworkManager state, whether the default gateway answers (`gateway_ok`: TCP on 53/80/443, a refusal counts, else an ICMP echo), whether there is a default route at all (`default_route`), and whether the core accepts a TCP connect (`core_ok`) or its host answers at all (`core_host_ok`, a refusal counts). Every host fact is optional (`null` when the file or tool is missing). The core keeps the latest per room — and does not drop it when the room disconnects, since the last sample before an outage is the point — stores 24 h per room (V022; at most one row per 20 s per session) and logs every tenth at INFO. Numbers and short strings only, never speech. A spare device sends its battery as one object, laptop and phone alike: `battery` = `{percent, charging, on_power}` (percent 0–100; `charging` true while the level goes up; `on_power` true while the charger is plugged in, which is also what a battery held full or at a charge limit looks like), and leaves it out when it has no battery (S0, 2026-10-12; S1 2026-10-13 is what sends it: a laptop from `/sys/class/power_supply`). It may add `mic_blocked` (true when the OS hands the mic silence — Android's mic privacy toggle). A Pi sends neither. The dashboard shows them in the room's health block, and asks for a charge limit when a battery sits at 98 % or more on the charger. Since 2026-10-12 `wifi` may carry `signal_dbm` and `mode` (as in `wifi_status`), and `reboot_needed` says why the satellite wants one reboot (it was upgraded, and the network settings root applies at boot are not in place yet; `null` when nothing is pending). Since the same day's follow-up a satellite also sends `net_step`, what that boot-time step did on this boot (`{state, detail, when, at, version, early?}`; `state` one of `applied`, `unchanged`, `skipped`, `failed`, `not_run`, `not_installed`, `running`; `detail` at most 240 characters; `version` 0–10000, else `null`; `early`, when there is something to say, how the unit that sets the name before the network stands, at most 200 characters; an unknown state is dropped), and `hostname`, the unit's host name now (a DNS-style name of at most 64 characters, else dropped). Since 2026-11-09 a satellite also sends `awaiting_response_s`: how long it has been waiting for the core's first answer (a transcript, `working`, a reply or an error) to its last request, `0` when it isn't waiting; it gives up at `[listen] response_deadline_sec` (75 s). A new field, safe both ways. Any other key is dropped, as always. |
| `log_push` | `lines`, `offline`, `dropped?` | **Only when `ready.features` lists `"log_push"`** (2026-10-09). Log lines for the per-room log the core retains on disk (1 MB per room plus one rotation, under `satellite_logs_dir`). On reconnect the satellite sends what it spooled to `~/.domovoi/log-spool.txt` while it was disconnected (256 KB ring file) as frames flagged `offline: true`, then clears the spool; while connected it sends the lines logged since the last push every 30 s (`[health] log_push_interval_sec`). At most 32 KB a frame; a push that would exceed it drops lines and says how many in `dropped`. The core prefixes each line with its receive time and `[offline]` for spooled lines, and rate-limits per room (a burst for the spool, a trickle for the live push); over budget is dropped quietly, never answered with `error`. |
| `problem_report` | `events: [{id, at, code}]` | **Only when `ready.features` lists `"problem_report"`** (a paired session). The satellite's own red lights since it last could say, at most 20: `at` in epoch seconds, `code` one of `too_loud`, `no_reply`, `reply_stalled` (the client's own deadline closed a reply, [A reply always ends](#a-reply-always-ends)), `unreachable_at_wake`, `no_microphone`, `startup_failed`, `wifi_join_failed`. Anything else is dropped. The house answers `problem_ack {ids}` for the entries it stored (or can never store); the satellite deletes only those and sends the rest again. A time that cannot be (before 2020, or ahead) is stored as the arrival time, marked; one older than 30 days is dropped and acknowledged. Kept with the satellite's link history (V131). |
| `diag_result` | `probe`, `ok`, `text`, `at` | 1.5.0. The answer to a `diag_request`: `ok` false for a probe that failed or a name the device refused (`text` "unknown probe: refused", `probe` "?" for a name that isn't one). `text` at most 4000 characters, control characters, the pairing token and anything secret-looking replaced (satellite/diagnostics.py); the core cleans it again. Only sent in answer to a `diag_request`. |
| `support_opened` / `support_refused` | `session_id`, `signed` (doc: `reason?`) | 1.5.0; only from a device that declared `support_shell`, in answer to `support_open`. Refused when the device didn't declare it, one is already open, it is in a drop-in call or recording wake-word clips, the limits are out of range, or the open names another support key. All five carry only `type`, `session_id` and `signed` (`algorithm`, `doc`, `signature`): the device's Ed25519 signature with its **support key** over `domovoi-support-v1` `\n` `satellite-to-server` `\n` and the canonical doc (`kind`, `satellite_id`, `nonce` from this connection's hello, `session_id`, `seq` rising on every frame the device sends on the connection, and the fields named here). The core checks it against the key it pinned for the satellite and refuses an unsigned, tampered, replayed, out-of-order, other-kind, other-satellite, other-connection or other-session frame: logged without content, never counted as a stray, never acted on. |
| `support_output` | `session_id`, `signed` (doc: `data` base64) | 1.5.0. The shell's output: at most 16 KB a frame and 64 KB a second (the device stops reading the PTY when over). Accepted only for the session open on this connection; others are dropped and counted, and 20 close the socket. |
| `support_echo` | `session_id`, `signed` (doc: `on`) | 1.5.0. Whether the shell is reading a hidden line changed (ECHO off with the line discipline canonical: `sudo`, `passwd`, `read -s`); input meanwhile (its first line) is logged as `[hidden input: N bytes]`. |
| `support_closed` | `session_id`, `signed` (doc: `reason`, `exit_code?`) | 1.5.0. The device ended the session itself: `exit`, `time_limit`, `idle`, `input_stalled`. Not sent for one the core closed. A forged one ends nothing; a close that never arrives runs into the session's limits. |
| `logs_chunk` | `request_id`, `seq`, `data`, `final`, `stats?` | One slice of the log tail the core asked for with `get_logs` (chunked, `seq` from 0 in order, `stats` on the frame marked `final`). Only sent in answer to a `get_logs`. |
| `volume_status` | `level` (0–100) | Current hardware output volume, on connect and after each `set_volume`. Lets relative "turn it up" work against the real level. |
| `voice_status` | `voice` | Which registered voice this room speaks in, on connect and after `set_voice`. Ignored from a device whose `supports` leaves out `voice`: the server keeps that room's voice (see `ready.room_voice`). |
| `config_status` | `config` (flat `section.key` map) | The Pi's effective editable config, on connect — feeds the dashboard's per-satellite Settings tab. Cleared on disconnect. |
| `display_status` | `on`, `kiosk_alive`, `brightness` (0–100 \| null), `idle_mode` | **Video satellites only.** Screen power state, kiosk-browser liveness, backlight percent (null when the hardware exposes none), and the configured idle behavior. Sent after connect, after each applied `set_display`, and when the kiosk watcher observes a liveness flip. Cached per room; cleared on disconnect. |
| `mic_dsp_state` | `preset`, `applied`, `factory`, `readback`, `ok`, `error`, `at` | **1.4.1; only when `ready.features` lists `"mic_dsp"`.** The DSP preset and what `xvf_host` read back from the chip afterwards (`{PARAM: [values]}`), after `ready`, after each `set_mic_dsp` and after the mic is reopened. Bounded by `domovoi/mic_dsp.clean_state` and cached per room for the dashboard. |
| `music_ready` | — | The Pi's player subprocess has primed against MPD's always-on silence stream; the server resumes MPD so song frames land in a primed buffer (kills the first-second stutter) — unless a person paused that room's music (`domovoi/music_pause.py`: the player comes back on the paused stream, MPD stays paused until a person resumes, stops or starts something). Older satellites that never send it still get music via a fallback timer, which follows the same rule. |
| `music_failed` | `stream_url`, `reason`, `attempts` | **Only when `ready.features` lists `"music_failed"`.** The Pi's stream player was refused or dropped and the Pi has stopped retrying (it retries a refused stream with a short backoff for ~8 s after the start); its music LEDs are back to idle. `reason` is mpg123's last stderr line, or `bad_url` (with `attempts: 0`) for a `music_start` whose `stream_url` was not an http(s) URL. The server logs these bounded and quoted. Never sent for an attempt a `music_stop`, a newer `music_start`, a wake or a response superseded. The server pauses the room's MPD so it doesn't play on to nobody, unless a newer `music_start` handshake is pending or the room has stopped or moved on; `resumable_music` is kept, so the next turn's auto-resume tries again. |
| `dropin_end` | — | Pi-side end of an active drop-in call (hardware button / client hang-up). The *spoken* "hang up" instead routes as a normal utterance. |
| `dropin_ready` | — | **Since 2026-11-12; only in answer to a `dropin_start` marked `await_ready`.** The reply that was still playing when the call started ("Dropping in on the kitchen.", or the target's "Okay, connecting you with the office.") has played out and the call is open here; the server now sends this room the start chime and the peer's audio. A satellite waits at most 8 s for its playback; the server opens the call there anyway after `DROPIN_READY_WAIT_SEC` (10 s). A stray one is ignored. |
| `chat_end` | — | Pi-side exit of conversational chat mode (e.g. a non-AEC board refusing `chat_start`). Clears the mode server-side. |
| `room_control` | `action: "pause" \| "resume" \| "skip" \| "previous" \| "stop_ringing"`, `fire_id` (with `stop_ringing` only) | **1.4.0; only when `ready.features` lists `"room_display"`.** A button on the room's screen ([The room display](#the-room-display-room_display)). No room in it: the socket is the authority. Never answered; the next `room_display` shows the result. Anything else, an action the last `room_display` did not offer, or more than 5 at once (then one per 0.5 s) is ignored. |
| `wake_claim` | `claim`, `word`, `score`, `floor_dbfs`, `barge_in?` | **1.5.0; only when `ready.features` lists `"wake_claim"` and `room.claim` is true.** See [One turn per wake word](#one-turn-per-wake-word-wake_claim-150). |
| `quiet_end` | `claim`, `frames`, `reason` | **1.5.0.** A quiet stream is over (same section). |
| `ping` | — | Keep-alive probe; answered with `pong`. |
| *binary* | raw PCM | Normally meaningful only between `utterance_start`/`utterance_end`. **During a drop-in** the Pi streams every mic frame continuously (no framing) and the server relays each frame verbatim to the peer room — except while an utterance is active (a mid-call wake command like "hang up"), which is captured for STT instead. |

## Server → client frames

| Frame | Payload | Meaning |
|---|---|---|
| `ready` | `protocol_version:"0.1"`, `room_id`, `bot_name`, `audio_sample_rate_in:16000`, `features`, `server_names?`, `room_voice?` | Handshake complete — sent only **after** the `hello` passed the pairing check and the room's MPD daemon was provisioned. A socket that never says `hello` never receives it. `reply_beat_sec` (seconds; [A reply always ends](#a-reply-always-ends)) says the server sends `reply_beat` while a response is open. `features` lists the message types this server understands beyond 0.1 (`["speech_pause", "end_capture", "music_failed", "health", "log_push", "problem_report"]`; `health`, `log_push` and `problem_report`, which write to the database and to disk for the room, only to a session whose `hello` was token-authenticated — a tokenless one is not told about them, and the server ignores them from it). A client ignores a feature it does not know; see [Adding to the protocol](#adding-to-the-protocol). A satellite from 2026-10-09 on also takes a `ready` that lists `"health"` as the acknowledgement of the `prev_health` its `hello` carried (it deletes its copy; an older core's `ready` leaves it carried, since that core never recorded the field), and as the moment to push its offline log spool when `"log_push"` is listed. Since 2026-10-12 `server_names` lists the names this host answers to on the LAN (`["<hostname>.local"]`, empty when the host name is not usable); a satellite keeps them and tries them first, after `domovoi.local`, when it has to find its server again — resolving each itself and holding every address to the pinned server identity (satellite/discovery.py). Since 2026-10-17 `room_voice` (a voice name, or null for the server's own voice) is sent only to a device whose `supports` leaves out `voice` (a phone in room mode): such a device keeps no voice choice, so the server keeps the room's (`satellites.voice`, V031; "switch to Ryan" said in the room sets it) and renders the room's replies, announcements and greetings in it; the device mirrors that voice's clips (`GET /v1/sounds/manifest.sig?voice=<name>`). |
| `working` | `stage` | **Since 2026-11-09; only to a client that has `turn_progress` (every Pi).** Sent every 30 s from the start of a turn until its first reply frame (`response_start` or audio): the server is still working on the request (`stage`, plain words: "recognising speech", "working out the reply", …). A satellite treats it as the server's first answer (its `[listen] response_deadline_sec`, 75 s) and restarts its reply backstop (`[listen] response_backstop_sec`, 240 s) on it. An older satellite ignores the type. |
| `end_capture` | `utt` | **Only to a client whose `hello` declared `capture_control`.** Stop the capture numbered `utt` now: the server has heard a whole command and is answering it ([Early commit](#early-commit)). A client ignores one whose `utt` is not the capture it is running — a late `end_capture` must not end the next (follow-up) capture. It still sends `utterance_end` with `exit_reason:"server_endpoint"`, which the server reads only to record speech that came after it stopped listening (a client from 2026-09-30 on listens on for that first, sending nothing), and it skips the noisy-capture check on that exit. An older satellite ignores the type. |
| `problem_ack` | `ids` | **Only in answer to a `problem_report`.** The ids of the entries the house stored, or can never store (an unknown code, or older than 30 days): the satellite deletes only those and offers the rest again. |
| `transcript` | `text` | What Whisper heard, before routing. |
| `response_start` | `text`, `matched_handler`, `matched_path`, `session_id`, `online`, `audio_sample_rate` | A spoken response begins; PCM follows at the announced rate. |
| `response_end` | `interrupted`, `expect_followup`, `pi_action?`, `pi_action_arg?` | Response finished (or was cut off). `expect_followup` asks the Pi to capture the user's reply without a fresh wake word. A current Pi ignores one that arrives during a capture with no `response_start` since that capture began — the end of an announcement or reply the capture cut off, which the server sends after the capture's `utterance_start` — so it does not end the new turn's wait for its own reply; once the capture's `utterance_end` has gone (or the server sent `end_capture` for it), a bare `response_end` ends the turn as before (a blank capture). `pi_action` requests a Pi-local side effect after playback drains: `reassociate_wifi`, `set_voice` (arg = voice name), or `restart`. An announcement's `response_end` may carry one too: the dashboard's voice picker sends `set_voice` on its spoken confirmation ("Okay, I'll speak in Norman's voice now.", in the new voice), the change "switch to Norman's voice" makes. |
| `reply_beat` | — | Sent every `ready.reply_beat_sec` (8 s) while a response is open, between its `response_start` and `response_end`: the reply is still coming. A client ignores one with no response open; an older client ignores the type. |
| `set_volume` | `level` (0–100), `at_us`? | Set the Pi's hardware output volume. Sent **before** `response_start` so the spoken confirmation plays at the new level. Scales both TTS and music. 1.5.0: a spoken volume change goes to every device of the room; a device that plays room audio also gets `at_us` (the room-audio server clock, docs/ROOM_AUDIO_PROTOCOL.md §9) and applies it then, so the room's speakers change together. |
| `music_start` | `stream_url` | Start the Pi's music player against the room's MPD http stream. Arms the `music_ready` handshake. Sent only after the server has checked that the stream answers `HTTP 200` (and opened it if not, up to `MUSIC_STREAM_READY_TIMEOUT_SEC`, 3 s): mpg123 gives up on a refused port at once, and a room whose MPD has not played since its daemon started has no stream open yet. Every send goes through `streaming.send_music_start`, and the server sends it only to a room that can take it (`StreamSession.music_block`): no capture live, no turn being answered, no question waiting for its answer (`expect_followup`: until the answer's capture ends, the follow-up capture's audio stops, or 9 s after the question's estimated end), no announcement on its way, not in a call, chat mode or a wake-word recording — otherwise it holds the start and sends it once the room is free. A current Pi (2026-10-01 on) also holds a `music_start` that arrives while a turn is in progress (from the wake word until it listens for the next one: the acknowledgement, every capture, the reply, a follow-up window), or during chat mode, a drop-in or a wake-word recording, and plays it once that is over; an older Pi starts the player as soon as its speaker is free, whatever it is doing. Either way the player starts only once the speaker is free (the reply's last sentence is often still playing), and the start is dropped if a `music_stop`, a wake word, a barge-in or a `response_start` lands in the wait; a newer `music_start` does not drop it. A `stream_url` that is not an `http(s)://` URL (no whitespace or control characters) is refused and never reaches the player's command line; a current Pi reports it as `music_failed` with `reason:"bad_url"`. |
| `music_stop` | — | Stop music playback. |
| `sounds_changed` | `room_voice?` | Greeting/canned clips were re-rendered; the Pi re-syncs its sound cache. A device whose voice the server keeps also gets it when the room's voice changes, with `room_voice` as in `ready`. |
| `start_wake_recording` | `wake_word_id`, `slug`, `clip_seconds`, `target_count` | Enter wake-word clip-recording mode: suspend the wake loop, capture positive clips framed with `trigger:"wake_clip"`. |
| `stop_wake_recording` | — | Leave clip-recording mode early (dashboard Stop). |
| `set_wake_word` | `slug`, `threshold`?, `words`? | Push a trained model: the Pi writes the slug to its wake sidecar (`~/.domovoi/wake`), writes `threshold` (when present, 0-1) into `[wake] threshold` with the same merge and `.bak` as `set_config` (absent: the setting stays), syncs the model from `/v1/wake-models`, and self-restarts. Older satellites kept the threshold in `~/.domovoi/wake_threshold`, which overrode the setting; current ones move that file into `[wake] threshold` at start and delete it. The slug is simultaneously the model file stem, the effective wake word, and the openWakeWord prediction key. `words` (1.4.0, only to a device whose `hello` sent `wake_words_max`, never longer than it): the room's whole list, `[{slug, threshold?}]`, `slug` first; the device keeps it in `~/.domovoi/wake_words.json` and loads every word, each at its own threshold (none: `[wake] threshold`). Without `words` the device runs `slug` alone. |
| `wake_models_changed` | — | Served wake models changed; the Pi re-syncs its `~/.domovoi/wake_models` cache. |
| `diag_request` | `probe` | 1.5.0. Run one read-only diagnostics probe, by NAME only (`recent_logs`, `network`, `system`, `audio`, `versions`, `service`; `mic_dsp` only to a device that also declared `mic_dsp`), on a device that declared `diagnostics`; answered by `diag_result`. No other field: nothing from the core reaches a subprocess or a file path. The core rate-limits it per satellite and keeps one request per probe in flight. |
| `support_allow` | `signed` (doc: `kind`, `satellite_id`, `nonce`, `satellite_key`, `issued_at`, `allowed`) | 1.5.0; after `ready` and whenever an admin flips the switch. `allowed` is true only when the switch is on AND the hello's `support_key` is the pinned one (pinned when the device's pairing was approved, the version-3 exchange below binding it; for a device paired before that, when the switch was first turned on). A device presenting another key gets `allowed: false` and nothing else changes on its connection; the dashboard's room drawer says to re-pair it. Every frame the server signs names that key (`satellite_key`); the device refuses one naming any key other than its own. The device's own copy of **Allow support sessions** for this connection; it refuses every open until it holds a signed `allowed: true`, and a signed `false` ends an open session. |
| `support_open` | `session_id`, `signed` (doc: `kind`, `satellite_id`, `nonce`, `satellite_key`, `issued_at`, `session_id`, `cols`, `rows`, `max_sec`, `idle_sec`) | 1.5.0; only to a device that declared `support_shell`. Start a PTY as the service account; the device refuses `max_sec` over 3600 and keeps its own time and idle limits. Answered by `support_opened` / `support_refused`. |
| `support_input` | `session_id`, `signed` (doc: `kind`, `satellite_id`, `nonce`, `satellite_key`, `issued_at`, `session_id`, `seq`, `active`, `data` base64 at most 4 KB) | 1.5.0. Bytes for the shell; `seq` only goes up; `active` (a key press or paste) is what resets the idle limit. |
| `support_resize` | `session_id`, `cols`, `rows` | 1.5.0. The terminal's size. |
| `support_close` | `session_id`, `reason` | 1.5.0. End it: the device hangs up the shell's process group and restarts its own service. The device also ends it on any socket drop and never resumes one. |
| `get_logs` | `request_id`, `max_bytes` | Ask a device that declared `logs` for the tail of its in-memory log ring; answered by `logs_chunk` frames. The only request/response pair in the protocol. |
| `set_config` | `changes` (flat `section.key` map) | Push dashboard-edited config: the Pi merges into `config.toml` (preserving comments), validates, writes a `.bak`, and self-restarts. Every satellite takes only the settings the dashboard's form lists, by exact key, and refuses an audio device name that is not a plain ALSA device (`satellite/remote_config.py`, `satellite/alsa_names.py`); a spare computer also refuses `wifi.`, `leds.`, `mic_gain.` and `display.`. |
| `set_display` | `action: "on" \| "off" \| "restart_kiosk"` | **Video satellites only** (the admin endpoint refuses other rooms with `409`). Switch the panel's power via the configured `[display] power_method` (wlopm → xset → backlight under `auto`), or bounce `domovoi-kiosk.service`. The Pi applies and re-reports via `display_status`. |
| `set_mic_dsp` | `preset: "factory" \| "B" \| "C" \| "D"` | **1.4.1; only to a device that declared `mic_dsp`, from an admin.** A preset NAME; the device writes that preset's rows from its own fixed table with `xvf_host` (runtime only, never the chip's flash) and answers with `mic_dsp_state`. An unknown name is refused, nothing written. |
| `mic_dsp_mark` | `text` | **1.4.1; `mic_dsp`, admin.** A test marker (control characters escaped, at most 120 characters) the device writes to its log with a timestamp. Never answered. |
| `restart` | — | Ask the satellite to restart its own systemd service (`domovoi-satellite.service`), draining TTS playback first. |
| `upgrade` | `expected_sha`, `manifest_path`, `files_base`, `reconnect_timeout_sec` | Self-serve code sync: tarball the current tree (rollback backup), mirror the manifest (per-file sha256 verification), record `expected_sha`, restart. If the Pi doesn't reconnect within the timeout, its on-Pi watchdog rolls back to the tarball. |
| `dropin_start` | `peer_room`, `peer_label`, `audio_sample_rate:16000`, `full_duplex`, `await_ready?`, `listen_in?`, `listener?` | Enter open-mic mode: stream every mic frame (unframed) for relay and play inbound binary PCM straight through at **16 kHz** (not the last TTS rate). The wake loop keeps running so "hang up" works. `await_ready: true` (2026-11-12, only to a client whose `hello` declared `dropin_ready`): finish the reply still playing first, then enter and send `dropin_ready`; the server sends this room nothing of the call (no start chime, no relay) until then. Without it a client enters at once, and the call's audio follows at once. `listen_in: true` (1.6.0): a kids' room listen-in; `listener` names who listens (null: an admin with no person) and `peer_label` is that name or "a phone". A satellite holds its solid red call light; a room-mode screen shows "<listener> is listening" until `dropin_end` (docs/API_REFERENCE.md, "Kids' room listen-in"). |
| `dropin_end` | `reason` | Exit open-mic mode; restore the wake loop and any suppressed music. |
| `chat_start` | — | Enter conversational chat mode: the Pi loops normal STT→reply turns **without re-waking** between them. No peer relay — each utterance routes to the Letta agent. Requires an AEC board; a non-AEC Pi must refuse (send `chat_end`). |
| `chat_end` | `reason` | Exit chat mode; restore the wake loop. |
| `error` | `message`, `reason?` | Something went wrong; paired with a terminal `response_end` when a response task fails so the Pi's mic never stays parked. Carries `reason:"pairing_rejected"` when the `hello` pairing check refuses the connection, or `reason:"hello_required"` when the first frame was not a `hello` (the socket is then closed either way). |
| `pong` | — | Reply to `ping`. |
| `wake_grant` | `claim`, `turn`, `role`, `stream_ms?` | **1.5.0; only to a device that declared `wake_claim`.** The answer to a claim (same section). |
| `capture_keep` | `claim`, `turn` | **1.5.0; `wake_claim`.** This quiet stream was picked: keep capturing (same section). |
| `room_display` | `sent_at_ms`, `now_playing`, `timers`, `ringing` | **1.4.0; only to a paired device that declared `room_display`.** What the room's screen shows: its music, its timers and alarms, one going off. Once after `ready`, then on change, at most one a second ([The room display](#the-room-display-room_display)). |
| *binary* | raw PCM | TTS audio at `audio_sample_rate`. During a drop-in: live 16 kHz relay audio from the peer room. |

> `music_start` / `music_stop` are emitted by the music-coordination code
> (`domovoi/streaming.py`, post-response) rather than listed in the module's
> header contract comment — they are part of the live protocol all the same.

## A reply always ends

**The server:** no `response_start` is left without its `response_end` on the
same socket (an apology after "Just a moment." may start again inside the one
response, which one `response_end` closes), however the reply ends: finished, talked
over, cancelled by a new capture or a timer, a voice that failed part-way, or
any other error (then `interrupted: true`, sometimes after an `error`). While
a response is open the server sends `reply_beat` (`ready.features` lists
`reply_beat`); one whose audio has stopped
for longer than a turn may ever take (about ten minutes) is given up and
ended. Only a dead socket ends a response without the frame.

**The client** holds a deadline of its own, in case. It is measured from the
last thing received of the open response (audio, `response_start`,
`reply_beat`), and from when queued audio has played, never from the start
of the reply: **25 s** when `ready` carried `reply_beat_sec` (three missed
beats), **120 s** when it didn't (an older server may be silent for a whole
cold model load after "Just a moment."), and about 15 minutes with beats but
no audio. When it passes, the client closes the response itself, silently,
and listens for the wake word again. It drops no audio, and audio that does
arrive afterwards is played.

## Declared abilities (`supports`) and `board`

Spare-device satellites (S0, 2026-10-12). Every satellite in the field is a
Pi, and the core has always assumed Pi abilities. A Linux laptop or an
Android phone in room mode can do some of that and not the rest, so a
`hello` may say which (`domovoi/satellite_abilities.py`):

* **`supports`** (optional list of names, below). The core sends a frame,
  and the dashboard offers an action, only when the ability behind it is
  listed. **A `hello` without the key keeps today's behaviour exactly**:
  every Pi is taken to have every ability marked *assumed* below, as it
  always was. The key's presence decides: a device that sends it — even
  empty, `null` or malformed — gets only what it named. Unknown names are
  ignored (logged once per connection), never an error, so a newer device
  can list an ability an older core doesn't know.
* **`board`** (optional): a slug of letters, digits and `_ . -`, at most 64
  (`linux_pc`, `android_room`; anything else is dropped with a warning).
  Kept in `satellites.board` (V003) when a request is approved and on every
  accepted `hello` that carries one; a `hello` without it never clears it,
  so USB adoption's board for a Pi survives that Pi's hellos. The
  dashboard badges `linux_pc` and `android_room` (and any board of a
  device that declared a list); a Pi card has no badge, as before.
* **The boolean keys still work.** `supports_full_duplex`, `speech_pause`,
  `capture_control`, `announce_after_session_end`, `dropin_ready` and
  `room_audio` set to `true` count the same as listing `full_duplex`,
  `speech_pause`, `capture_control`, `announce_after_session_end`,
  `dropin_ready` and `room_audio`; the
  core takes the union of the two. All but `announce_after_session_end` are
  behaviours negotiated per connection, so they are never *assumed*: for a
  Pi they come from the booleans exactly as before.
* No `PROTOCOL_VERSION` bump: both keys are optional new fields on an
  existing message, which an older core ignores.

| Name | Assumed without `supports` | What it unlocks |
|---|---|---|
| `restart` | yes | `restart` frame; the dashboard's **Restart satellite**; `pi_action: "restart"` |
| `code_sync` | yes | `upgrade` frame (the satellite-code channel); **Upgrade satellite** |
| `plugin_payloads` | yes | plugins' satellite payloads applied during a code sync (run as root on a Pi). A device with `code_sync` but not this gets `upgrade` with `"plugin_payloads": false`: sync the code, apply no payload |
| `config` | yes | `set_config`; the drawer's **Settings** tab (`GET`/`PATCH .../config`, 409 without it) |
| `wifi` | yes | `pi_action: "reassociate_wifi"` ("reconnect your wifi" is refused out loud without it); the `wifi.*` settings |
| `mic_gain` | yes | the `mic_gain.*` settings |
| `leds` | yes | the `leds.*` settings |
| `display` | yes | `set_display` (also needs `sat_type` video); the `display.*` settings |
| `logs` | yes | `get_logs` (the live ring). Without it the logs route answers like an offline room — the retained log — with `live_supported: false` |
| `wake_clips` | yes | `start_wake_recording` / `stop_wake_recording` (**Record** on Settings → Wake words) |
| `wake_models` | yes | `set_wake_word`, `wake_models_changed` (**Push to room**) |
| `sounds` | yes | `sounds_changed`; the `sounds.*` settings |
| `voice` | yes | `pi_action: "set_voice"` (the device keeps "switch to voice X"). Without it the server keeps the room's voice instead: `ready.room_voice`, `sounds_changed.room_voice`, and the device's `voice_status` is ignored |
| `time_sync` | yes | nothing is pushed: the device steps its own clock and zone from `GET /v1/time` after `ready` (a Pi through its root helper). Listed so a device can say it does |
| `chat_mode` | yes | `chat_start` / `chat_end`, which also need `full_duplex`: a device that declares echo cancellation for drop-ins is not put into chat mode unless it lists this too |
| `announce_after_session_end` | yes (a Pi without the flag still gets announcements, with the WARNING above) | out-of-turn announcements: timers, reminders, intercom, broadcasts. A device that declared a list without it is never added to another room's timer, and one set in its own room is recorded `failed` / `unsupported` instead of waited on |
| `full_duplex` | no — `supports_full_duplex` | drop-in calls (`dropin_start` / `dropin_end`) and, with `chat_mode`, chat mode |
| `speech_pause` | no — `speech_pause` | the core reads the device's `speech_pause` / `speech_resume` and last voiced frame |
| `capture_control` | no — `capture_control` | `end_capture` (early commit, which also needs `speech_pause`) |
| `turn_progress` | yes | `working` (2026-11-09): every 30 s while a request is still being worked out, so the device's reply backstop doesn't give up on a slow but working server |
| `room_display` | no, and no boolean key: only a device that lists it, on a socket paired with its token | 1.4.0: the `room_display` frame and the `room_control` frame back ([The room display](#the-room-display-room_display)); `ready.features` then lists `"room_display"` |
| `room_audio` | no — `room_audio` | 1.5.0: the device plays the room's synced sound from `/v1/room-audio/{satellite_id}` ([docs/ROOM_AUDIO_PROTOCOL.md](../ROOM_AUDIO_PROTOCOL.md)); the room's music, replies and timers reach it there |
| `diagnostics` | no — `diagnostics` | 1.5.0: `diag_request` (one read-only probe by name, answered by `diag_result`) and the drawer's **Diagnostics** tab. The Pi and spare-computer client sends the key from 1.5.0 on; a phone in room mode doesn't |
| `dropin_ready` | no — `dropin_ready` | 2026-11-12: `dropin_start` marked `await_ready`: the device finishes the reply announcing the call before it opens it, and the server holds the call's audio to it until its `dropin_ready` (see the frame tables). Without it the call's audio follows `dropin_start` at once, which cut that reply off |
| `support_shell` | no — `support_shell` (a Pi sends `true` only on a prepared card whose account can't use sudo; a spare computer or phone never does in 1.5.0) | 1.5.0: `support_open` / `support_input` / `support_resize` / `support_close` (an admin's support session; [SECURITY_PRIVACY.md](../SECURITY_PRIVACY.md#support-sessions-an-admins-shell-on-one-satellite)). A device that declares it also sends `support_nonce` (32 hex digits, new on every connection) and `support_key` (base64 of its 32-byte Ed25519 support public key) in the hello; it declares it only when it holds that key and can build the shell's sandbox |
| `mic_dsp` | no — `mic_dsp` (a Pi sends `true` only on an XVF3800 with `xvf_host` installed) | 1.4.1: `set_mic_dsp` and `mic_dsp_mark` (admin-only microphone DSP presets, [below](#microphone-dsp-presets-mic_dsp)); `ready.features` then lists `"mic_dsp"`, and only then does the device send `mic_dsp_state` |
| `wake_claim` | no, and no boolean key: only a device that lists it | 1.5.0: the device claims each wake in a room whose `claim` is true and takes `wake_grant`, `capture_keep` and the `claim` form of `end_capture` ([One turn per wake word](#one-turn-per-wake-word-wake_claim-150)) |

Always sent, whatever the list: `ready`, `error`, `pong`, `transcript`,
`response_start` / PCM / `response_end` for the device's own turns,
`set_volume`, `music_start`, `music_stop`.

Every refusal happens before anything is sent: the core's admin routes
answer **409** with the reason ("… can't take a restart: its hello didn't
declare 'restart'") before touching anything, and the session's own send
methods refuse again underneath (`satellite_abilities.NotDeclared`), so no
path reaches the socket.

**Shared fixtures.** [`satellite-fixtures.json`](satellite-fixtures.json)
holds a 2-Mic HAT Pi, an XVF3800 Pi, a `linux_pc`, a `windows_pc` and an
`android_room`:
each one's `hello`, the `ready` the core answers a paired one with (minus
`bot_name`), a `health` frame and what the core keeps of it, and what the
core may send it (`frames_sent` / `frames_never`, the `upgrade` extra
field, the settings sections hidden, the `pi_action`s kept, the dashboard
actions offered). The core's tests (`domovoi/tests/test_satellite_supports.py`)
and the Pi client's (`satellite/tests/test_protocol_fixtures.py`) read it,
and the room modes' tests, Android's JVM tests (`android/.../roommode/RoomProtocolTest.kt`)
and the iPhone's (`ios/.../DomovoiKitTests/RoomProtocolTests.swift`), do too,
so the implementations can't drift apart. The `android_room` entry
is what the app's room mode sends on a phone with an echo canceller (one
without leaves `full_duplex` out, and so gets no drop-ins); the iPhone's
room mode sends the same hello with `board: ios_room`. Since 1.5.0 every
device names itself (`satellite_id`, the path's id; the Pi and PC entries
are the hellos from before 1.5.0, kept so an older device stays covered:
a 1.5.0 one adds the `rooms` section's `hello_adds`), and sends
`requested_room` until its first `ready` when its enrolment had an `in=`
(the phone entry's code had none, so it leaves the key out); the `linux_pc`
and `windows_pc` entries are what a spare Linux or Windows computer sends
(`satellite/pc_engine.py` `hello_fields()`). Change them with the code that
sends them. Tokens and codes in it are placeholders.

A phone in room mode runs openWakeWord on ONNX Runtime with the same
models as a Pi; it fetches the base models from the core's signed
`/v1/wake-base` channel (docs/API_REFERENCE.md) and a pushed wake word from
`/v1/wake-models`, as a Pi does.

## Rooms and satellites (`satellite_id`, `ready.room`, 1.5.0)

A **room** is a place; a **satellite** is a device in one room, and several
satellites can share a room. The path's id (`/v1/stream/{id}`, the hello's
`room_id`) is the **device's** id for life; which room it is in is the
server's assignment. Every device from before 1.5.0 has an id equal to its
room's. The frames, the rule and their examples are the fixtures' `rooms`
section (`docs/uml/satellite-fixtures.json`), read by the core's tests
(`domovoi/tests/test_rooms_fixtures.py`) and the Pi and PC client's
(`satellite/tests/test_rooms_client.py`).

| Direction | Frame / key | Meaning |
|---|---|---|
| device → core | hello `satellite_id` | The device's id, exactly the path's. Every 1.5.0 device sends it: a Pi and a spare computer (`satellite/client.py`) and the phones' room mode. It marks a client that takes the `room` frame: an admin's move reaches it without a reconnect, and a change of `claim` reaches it at all. A hello without it (an older device) is closed 1001 on a move and comes back in its new room. Any other value: `error {reason: "satellite_id_mismatch"}` and close 1008. An older core ignores the key. |
| device → core | hello `requested_room` | The room its enrolment's `in=` asked to join (Pi and PC: `[satellite] requested_room`). Sent only until the device's first `ready`; then the device forgets it (the Pi and PC clear it in `config.toml` too). Only a room id under the rule below; anything else is left out. |
| core → device | `ready.satellite_id`, `ready.room` | `room`: `{room_id, name, shared, claim}`, the room the device is in. An older core sends neither; the device then carries on as before (no claims, nothing shown). |
| core → device | `room` | `{"type": "room", "room": {...}}`: the device was moved, or its room's `claim` changed. The device carries on, connected; the core sends the new room's wake words, voice and sounds as for any room. |
| core → device | `error` `satellite_id_mismatch` | Said to the person in plain words ("the Domovoi server did not recognise this device …"), retried like any refusal, nothing stored changed. |

**One room-id rule** for every room id that comes in from outside: an
enrolment's `in=`, the hello's `requested_room`, the dashboard's `in_room`,
`ready.room.room_id`, an API path or body. It is `domovoi/room_ids.py`
`is_room_id`: lowercase ASCII letters, digits, `_` and `-`, starting with a
letter or digit, at most 32 characters (`^[a-z0-9][a-z0-9_-]{0,31}\Z`).
The stricter `^[a-z][a-z0-9_]{0,31}` is only for an id a device MAKES from
its name: the Wi-Fi setup portal named rooms like `living-room` and
`2nd-bedroom`, and "Add a satellite to the Living-room" must work for them.
An id from before either rule (capitals, spaces) is never a room a device
can be added to; such a room can only be deleted.

**The room's name.** `room.name` is the room's name, or `null` when the
core could not read the room's row. A missing key, `null` and a blank
string all mean "no name": keep the name last shown for the same `room_id`;
after a move to another `room_id`, or with none known, say "this room" (a
spare computer's tray falls back to the name it was set up with). Never
show `room_id` as a name. The web dashboard reads names from `GET
/api/rooms`, never from `ready`.

## One turn per wake word (`wake_claim`, 1.5.0)

A room may hold several satellites, and rooms marked as hearing each other
(`room_hear_links`) count as one group. One "hey Domovoi" heard by several of
them is ONE turn: one acknowledgement, one answer, transcribed once from the
microphone that heard the person best. Code: `domovoi/wake_claims.py`
(arbitration and the mic score), `domovoi/streaming.py` (the frames).

**Who claims.** A device that lists `wake_claim` in its hello `supports`
(never assumed, no boolean key) gets `"wake_claim"` in `ready.features`,
and claims at a wake only while its room says `claim: true`. `ready.room`
and the `room` frame carry it:

```json
{"room_id": "kitchen", "name": "Kitchen", "shared": true, "claim": true}
```

`claim` is true when the device's room, or a room linked to it, holds
another satellite. The server re-sends the `room` frame (same room) to a
device that named its `satellite_id` in its hello whenever `claim` changes
for it (a satellite connected into its group, or moved). With `claim`
false the device wakes exactly as before: chime, `utterance_start`, no
claim, **zero added delay**.

**The frames.**

| Direction | Frame | Payload | Meaning |
|---|---|---|---|
| device → core | `wake_claim` | `claim` (int, the device's own counter, increasing per connection), `word` (the slug that fired), `score` (0..1, the wake's peak score), `floor_dbfs` (number or null), `barge_in` (bool, optional) | Sent the moment the wake word fires; the device HOLDS its chime and its music stop until the answer. `floor_dbfs`: the room's level just before the wake phrase — the median 30 ms frame level (dBFS) of the ~2 s before it, the last ~0.9 s (the phrase itself) left out (`pre_wake_floor` in the noise spike's `satellite/adaptive_gate.py`); null when the device has too little of it. `barge_in`: the wake fired while the room's answer was playing (informational; the core decides from its own state). |
| core → device | `wake_grant` | `claim`, `turn` (string), `role`: `"owner"` or `"quiet"`, `stream_ms` (quiet only) | The answer, sent AT ONCE: the first claim of a group owns the turn — no window, no wait. **Owner**: chime (or greet) and capture exactly as today; its `utterance_start` carries `claim`. **Quiet**: no chime, no greeting, no music stop, the LED fades; stream the command as heard, at most `stream_ms` (2000) of it. `stream_ms: 0`: stand down and stream nothing. |
| device → core | *binary* (quiet) | 30 ms frames, 16 kHz mono int16 LE | A quiet device streams its mic from the grant on, with no `utterance_start`: the core knows the socket is in its quiet stream. |
| core → device | `capture_keep` | `claim`, `turn` | This quiet stream was picked, or kept as the standby or passed the turn ("A muted owner's turn passes on"): keep capturing past `stream_ms` until the device's own end of speech (its normal capture-end rules, the 30 s cap included), still with no chime. |
| core → device | `end_capture` | `claim` | This quiet stream was NOT picked (or its turn ended): stop streaming now and throw the audio away. (The `utt` form of `end_capture`, early commit, is unchanged.) |
| device → core | `quiet_end` | `claim`, `frames` (frames streamed), `reason`: `"limit"` (`stream_ms` reached) \| `"stopped"` (`end_capture`) \| `"vad_silence_after_speech"` \| `"max_record_seconds"` (after `capture_keep`) \| `"muted"` / `"call"` (muted, or a call opened on the device: the server uses none of the stream) | The quiet stream is over. The device listens for its wake word again after a 1 s cooldown. |
| core → owner | `response_start` | adds `room_audio: true` | The answer plays from every speaker of the room on the synced playout ([ROOM_AUDIO_PROTOCOL.md](../ROOM_AUDIO_PROTOCOL.md)); no PCM follows on this socket. Only when the owner itself plays room audio in a room with another live device. Announcements (timers, alarms, intercom) use the same two fields. |
| core → owner | `response_end` | adds `play_end_us` (with `room_audio`) | When the answer's last sample leaves the speakers, on the room-audio server clock (µs): open a follow-up mic, and end the LED's speaking state, then. |

**Fail open.** No `wake_grant` within 150 ms: the device acts as owner. A
`quiet` grant that arrives after that: the device stops capturing and goes
idle; the core drops that capture anyway (as for older devices, below). A device that
hasn't sent its `utterance_start` yet sends `quiet_end` (`frames: 0`), which
lets the core's quiet stream go.

```mermaid
sequenceDiagram
    autonumber
    participant A as Kitchen (near)
    participant B as Kitchen phone (far)
    participant S as Core
    A->>S: wake_claim {claim:7, word, score:0.91, floor_dbfs:-52.0}
    S-->>A: wake_grant {claim:7, turn:"t12", role:"owner"}
    B->>S: wake_claim {claim:3, word, score:0.88, floor_dbfs:-47.5}
    S-->>B: wake_grant {claim:3, turn:"t12", role:"quiet", stream_ms:2000}
    Note over A: chime, then capture as today
    A->>S: utterance_start {trigger:"wake_word", claim:7, utt:41, ...}
    B->>S: (PCM, quiet stream)
    A->>S: (PCM)
    Note over S: first stream with 1.5 s (or the owner's end):<br/>score = p90 level minus own floor, pick one
    S-->>B: end_capture {claim:3}
    B->>S: quiet_end {claim:3, frames:52, reason:"stopped"}
    A->>S: utterance_end {...}
    Note over S: STT once, on the picked stream
    S-->>A: response_start {..., room_audio:true}
    S-->>A: response_end {..., play_end_us}
```

**Revoked while capturing.** When the late `quiet` arrives after the
capture's `utterance_start`, the device stops streaming at the next frame
and still sends `utterance_end` (`exit_reason: "server_endpoint"`), as after
any `end_capture`. The core closed the claim's quiet stream at that
`utterance_start` and drops the capture as a duplicate, whether or not the
owner is still capturing: a claim it answered `quiet` is never a capture
(`end_capture` `{utt}`, `capture_control`). It answers the `utterance_end`
with `response_end` `{"ignored": true, "duplicate": true}`. A `quiet_end`
here does nothing and does NOT replace the `utterance_end`, without which
the core holds the capture open until the next `utterance_start`.

**When the owner's capture is over.** At its `utterance_end`, and also when
the core ends it early (`end_capture` `{utt}`), when it is thrown away
(`noisy_capture`, an alarm, a call), when the device cancels it, starts a
follow-up or push-to-talk capture, or disconnects. From then on the core
sends no `capture_keep` for that turn (except to pass it on, below). A quiet stream nothing will read is
told `end_capture` `{claim}`; the device stops and may still send
`quiet_end`.

**A muted owner's turn passes on.** When the owner cancels with
`reason: "muted"` mid-capture (`utt`, or `claim` alone before its capture
began), the core passes the turn to another device hearing the same wake that
is not muted, in a call or disconnected: the picked quiet stream; else the
*standby* (when the owner is picked, the next best quiet stream also gets
`capture_keep`, its audio held in memory and dropped unread when the owner's
capture ends); else, before the pick, the best live quiet stream (told
`capture_keep`). The turn waits for that stream's `quiet_end` and uses it only
when the reason is `"vad_silence_after_speech"` or `"max_record_seconds"`;
otherwise, or with no such device, it ends with no answer. Nothing of the
muted device is used. The answer is still the owner's (its session, its
room), so the owner may receive a `response_start` after its cancel, with
`expect_followup` false. A passed-on command starts no drop-in, call, chat
or letter, asks for no follow-up and ends a chat already on (the muted
microphone would be the one in it), and a call that pairs the owner
while the turn still waits drops it. Mute is per device; there is no room-wide
mute.
Reason `"call"` never passes a turn on. No device change is needed.

**Audio behind a cancel.** During a drop-in, audio outside a capture is
relayed to the other room, and a device may have had a frame or two of a
cancelled command queued. So after `capture_cancel` (any form),
`noisy_capture`, or `quiet_end` with `reason` `"muted"` or `"call"`, the
server drops the next 0.3 s of audio (9600 bytes) that device sends outside a
capture. Counted in audio, not wall time; `utterance_start` ends it. A device
needs to do nothing new. There is no frame for muting the call itself: the
device stops sending audio.

**Cancelled captures (`capture_cancel`).** A device that stops a capture it
owns with no `utterance_end` (muted; a call opened before or during it;
chat or wake-word recording took the microphone before it began) says so at
once, when `ready.features` lists `"capture_cancel"`. A command that began
during a call (the wake word, "hang up") is not cancelled by that call, and
neither is one the server has already ended. The frame:
`{"type": "capture_cancel", "claim": N, "utt": N, "reason": "muted"|"call"|"stopped"}`.
`muted` is for a person's Mute only; a device that is only stopping (room mode
ending) says `stopped`, which the server takes as a plain cancel.
`utt` is sent once `utterance_start` has gone, `claim` when the wake was
claimed; either may be alone. With neither (a wake given up before its
capture, nothing claimed) the server only brings back what the wake paused.
Nothing of it is answered, kept or used (early speech recognition may have
decoded its start in memory).

**A muted microphone is never opened.** A device whose `supports` lists
`mic_state` is told so in `ready.features` and sends
`{"type": "mic_state", "muted": true|false}` after every `ready` and at every
change. Until the first one after `ready`, the server holds a drop-in or a
call to that device for up to 2 s; `capture_cancel`, `quiet_end`, health
samples and wake words don't change what it knows of such a device. For the
others it takes `capture_cancel` / `quiet_end` with reason
`muted`, the health sample's `mic_expected` (older devices, up to a minute
late: its `muted` field, else `mic_expected`), and, for a device without
`mic_state`, a wake word as proof the microphone is open. The last known state is
kept per device across reconnects (after a server restart, from the last stored
health sample). A drop-in, a call to the room or a listen-in to it is refused
(`target_muted`, or `listen_stopped` with that code and a `detail` for a
listen-in) unless another device of the room can take it; a mute during one
ends it (`dropin_end` reason `target_muted` to a phone); a call a person
answered stays up, and the phone gets `peer_mic` `{muted, detail}` and hears
it said.

**Mute ends listening.** A device that is muted while in chat mode, awaiting
a reply or a follow-up, or recording wake-word clips sends `chat_end`
`{"reason": "muted"}` (in chat) and `capture_cancel` `{"reason": "muted"}`.
On any `capture_cancel` or `quiet_end` with `reason: "muted"` the server ends
that session's chat mode (`chat_end`), wake-word recording and follow-up
window, and drops captures with `trigger` `followup` or `chat` until a wake
word (or push to talk).

**Mute and quiet streams.** A call that opens on a quiet device ends its
stream with `reason: "call"`, used like `"muted"`. A device muted while or
after it streamed
quietly says so: `quiet_end` with `reason: "muted"` while streaming, else
`capture_cancel` `{claim, reason: "muted"}` (within 60 s). The server uses
none of that stream, and likewise none of a stream that ended without a
`quiet_end`; it transcribes the owner's own capture instead, or ends the
turn as a false wake when the owner heard no speech.

A late mute that may not have arrived (the link was down) is sent once more
right after the next `ready`, within 60 s of the mute; the server matches it
by device and claim.

**When a call opens** the server itself drops what each device of the call
was saying: a live capture (`end_capture` `{utt}`; its remaining audio is
neither answered nor relayed, and its `utterance_end` gets `ignored`), a
wake claimed but not yet capturing, and a live quiet stream (`end_capture`
`{claim}`). A command that starts in the call is a normal turn. While the call
is still opening (its reply playing, before `dropin_ready`) a wake is heard
but only "hang up" is acted on. A dropped capture whose audio had stalled is
still answered when its `utterance_end` comes (a bare `response_end`).

**A server without `capture_cancel`** is sent nothing for a cancelled
capture: it drops it at the next `utterance_start`. It ignores the `muted`
reason, so a muted quiet stream it had already picked is still used.

**A late start from a device that doesn't claim.** Such a device may play
its greeting (up to 4 s) before `utterance_start`, after another device's
command has already ended. Its `wake_ms` says when it heard the wake: heard
before that capture ended (give or take 0.25 s), the start is dropped as a
duplicate (`end_capture`, then `ignored`) and the answer goes on. A wake heard
after it is a new one and interrupts the answer as ever. A turn that turns out
to need no answer and says nothing (talk not meant for the house, a false wake,
a blank capture with no apology) is forgotten, and a late start for that wake
that arrives afterwards is served.

**The pick.** Each stream is scored on its first 1.5 s (50 frames): the
90th-percentile frame level (dBFS) minus that device's own `floor_dbfs` —
the command's loudness over that device's background, so a phone's or an
XVF3800's gain doesn't decide. The core decides as soon as any stream has
1.5 s, or at the owner's `utterance_end`, whichever is first; a stream with
under 0.3 s by then, or no floor, is not scored; ties and an unscorable
field go to the owner. The owner keeps capturing whichever stream is picked
(the turn's LED and follow-ups are its own); when a quiet stream wins, the
owner's speculative transcript and early commit are dropped and the turn
waits (at most 15 s) for that stream's `quiet_end`. **Streams not picked
are never kept or transcribed**: their frames live in memory only until
the pick, and nothing of them is written anywhere. The turn's history row
names the owner (`conversation_log.satellite_id`) and the picked mic
(`mic_satellite_id`).

**Which claims join a turn.** A claim from the group while its turn is
capturing joins it: quiet and streaming within 1.5 s of the turn's first
claim, `stream_ms: 0` after that. A claim while the group's answer is
playing is a **barge-in**: the answer stops on every speaker (a timed
`flush` on room audio, the owner's reply cancelled) and the claim owns a
new turn; its `utterance_start` says `trigger: "barge_in"`. Otherwise the
claim owns a new turn.

**Barge-in.** In a room with `claim` true every listener keeps its wake
detector running while the room speaks and barges in with a `wake_claim`
(not `barge_in`), so ANY satellite of the room can interrupt the answer. An
XVF3800's echo canceller takes the other speakers' synced copies of the
answer as part of its own echo, so the owner's mic still hears the wake
word over it. A `barge_in` frame from any device of the room (an older one)
also stops the room's answer on every speaker.

**Older devices** (no `wake_claim`): they wake, chime and capture as
before. When another device's turn is already capturing in the group, the
core drops the duplicate: `end_capture {utt}` when the device has
`capture_control`, then at its `utterance_end` a `response_end
{interrupted:true, expect_followup:false, ignored:true, duplicate:true}`
(no `response_start`); nothing is transcribed or stored. An older device
that wakes first owns the turn as before; claims during it get
`stream_ms: 0` (it sends no floor, so there is nothing to compare). Its
answer comes from its own speaker.

**Single rooms.** A room with one satellite and no links: `claim` false,
nothing above happens, the answer plays on the device's own socket as
today.

## Noisy rooms (`first_voiced_frame`, 1.5.0)

At a party the satellite's capture never meets its silence timeout and
ends at `[listen] max_record_seconds` (`exit_reason: "max_record_seconds"`).
A 1.5.0 satellite adds `first_voiced_frame` to that `utterance_end` (and
to every other one): the 0-based index, among the capture's `frames`, of
the first frame its detector called speech.

For a wake-word or follow-up capture that ran to its cap after at least
20 s, and whose `frames` agrees with what the server holds, the server
transcribes only 0.3 s before that frame to 5 s after it
(`domovoi/loud_room.py`): the command, said first, and little of the room.
The turn is then screened as before (`domovoi/overheard.py`):

| What the start is | What happens |
|---|---|
| A command that only reads (`Handler.read_only`, or phrased as a question) | Answered after "It's loud in here. I heard: <command>." |
| A command that would change the house (every other fast path, plugins included) | Not run. "It's loud in here. Should I <command>?", parked as `pending_confirmation` kind `core.loud_command` with `expect_followup: true`; a yes within 60 s runs it, a no answers "Okay, I won't." |
| A question to the assistant | Answered (Q&A only, no tools), as before |
| Anything else | Ignored (`response_end` with `ignored: true`), as before |

A satellite without the field, or with counts that don't match, is
transcribed whole, as before. Shared fixtures: `noisy_rooms` in
[satellite-fixtures.json](satellite-fixtures.json). Denoising before
speech recognition is an experiment only (owner answer, 1.5.0) and is not
on any path.

**A household boot default for the DSP (seam).** `MIC_DSP_DEFAULT_PRESET`
(`settings.mic_dsp_default_preset`) names a preset from the table below
that the core sends (`set_mic_dsp`) to an XVF3800 satellite reporting
`factory` in its `mic_dsp_state`. It is empty, and nothing is sent: a
preset becomes the default only if the hour-long noisy-room test shows it
helps.

## Microphone DSP presets (`mic_dsp`)

1.4.1, admin only. An XVF3800 satellite with `xvf_host` installed sends
`"mic_dsp": true` in its hello; an admin then picks a preset for it in the
room's Settings tab. The core sends only the preset's name
(`set_mic_dsp`), checked against `domovoi/mic_dsp.PRESETS`; the satellite
checks it again against its own table (`satellite/mic_dsp.PRESETS`) and
writes exactly that table's rows:

| Preset | Writes |
|---|---|
| `factory` | nothing, or the values read from the chip before the first change |
| `B` | `PP_AGCMAXGAIN 31.6` |
| `C` | B + `PP_MIN_NS 0.05`, `PP_MIN_NN 0.05` |
| `D` | C + `PP_AGCONOFF 0`, `PP_AGCGAIN 10` |

Before each preset the satellite writes the factory values back, so
presets never stack. The factory values and the chosen preset are kept in
`~/.domovoi/mic_dsp.json` on the satellite, written before the chip is
touched (a preset that can't be saved is refused). A preset other than
factory is applied again after every `ready` (a reconnect or restart) and
after the self-check reopens the microphone (a USB replug); at factory
nothing runs and `ready` only reports. Each `xvf_host` call has 5 s before
its process group is killed. After each change the satellite reads the five
parameters back and sends `mic_dsp_state`. Nothing is saved to the chip's
flash: unplugging the array brings its own values back.

## The room display (`room_display`)

1.4.0: a phone or tablet in room mode shows what the room is playing, its
controls, and its timers and alarms (`domovoi/room_display.py`). A room
phone holds only its room key, which the core takes on this socket's
`hello` and on no HTTP route, so all of it goes over the socket. Only a
device that lists `room_display` in `supports`, on a socket whose `hello`
proved its room with the pairing token, gets any of it: `ready.features`
then lists `"room_display"`. A Pi never does; nothing else changes for it.

**`room_display`** (server → room):

```json
{"type": "room_display",
 "sent_at_ms": 123456789,
 "now_playing": {"state": "play", "title": "Ember Waltz", "artist": "Hearth Cats",
                 "album": "Embers", "source": "library", "art": "/v1/music/cover/42",
                 "duration_sec": 201.0, "elapsed_sec": 42.0,
                 "controls": ["pause", "skip", "previous"]},
 "timers": [{"id": 7, "kind": "timer", "label": "pasta", "remaining_ms": 299000, "total_ms": 600000},
            {"id": 9, "kind": "alarm", "label": "7 AM alarm", "remaining_ms": 32400000, "total_ms": 36000000}],
 "ringing": null,
 "media": null,
 "guest_wifi": null,
 "cooking": null}
```

* `sent_at_ms`: this server's monotonic clock in ms: for ordering frames
  only, never a time of day.
* `now_playing`: null when the room's player is stopped or the room has
  none. In a group it is the group host's music, the same in every member.
  `state` `play` \| `pause`; `title`, `artist`, `album` strings or null
  (a stream has only a title: the station's); `source` `library` \|
  `radio` \| `sleep` \| `podcast` \| `audiobook` \| `other`; `art` the
  library song's cover on the open `GET /v1/music/cover/{track_id}` (see
  docs/API_REFERENCE.md), null for anything else, never guessed;
  `duration_sec` null for a stream; `elapsed_sec` at `sent_at_ms` (the phone
  counts it on while playing).
* `controls`: only what works in this room right now: `pause` while
  playing, `resume` while paused; `skip` when the queue has a next song;
  `previous` for a song in a queue (back one, or the first one again from
  its start). A stream (the radio) has only `pause` / `resume`.
* `timers`: this room's timers and alarms, soonest first, at most 20; never
  a reminder (anyone in the room can read the screen) and never another
  room's. `kind` `timer` \| `alarm` (an alarm is what "set an alarm" and
  "wake me up" make: a label like "7 AM alarm"); `label` null for a timer
  set without one; `remaining_ms` at `sent_at_ms`; `total_ms` the whole
  length.
* `ringing`: `{fire_id, kind, label}` for a timer or alarm going off in
  this room that nobody has acknowledged, within the window "stop the
  timer" takes (announced here in the last 30 s, set here and fired in the
  last 30 s, or still waiting its turn here); else null.

* `guest_wifi` (1.6.0, `domovoi/guest_wifi.py`): the guest Wi-Fi card, for
  two minutes after someone in this room answered "show" to the house's
  offer ("Should I print the guest Wi-Fi card, or show it on a screen?"),
  else null: `{ssid, password, security, security_label, qr_text, qr,
  expires_in_ms}`. `password` is null for an open network; `qr_text` is the
  `WIFI:` text and `qr` its QR code as rows (one string per row, `#` dark,
  no quiet zone: leave four modules of white around it). Hide it after
  `expires_in_ms` even if no frame comes. A client from before 1.6.0
  ignores the key.

* `cooking` (1.6.0, `domovoi/recipes/cooking.py`): while this room cooks a
  saved recipe ("let's cook banana bread"), the step it is on, else null:
  `{recipe_id, title, step, of, text, section}` (`step` counts from 1,
  `of` is how many steps, `section` the heading the step sits under or
  null). Show `text` large, with "Step 3 of 7" and the title. It changes
  with "next", "go back" and the rest, and goes after "stop cooking" or
  six idle hours. The strings are a saved recipe's (maybe from a web
  page): draw them as text, never markup. A client from before 1.6.0
  ignores the key.

* `media` (1.5.0, `domovoi/room_media.py`): photo and video results asked
  for by voice in this room ("show me photos of the beach"), else null:

  ```json
  {"id": 7, "said": "I found 12 photos that might show the beach, from last summer. They're on the Photos page.",
   "count": 12, "more": false, "expires_in_ms": 90000,
   "items": [{"kind": "image", "thumb": "/v1/room-media/Zk3…", "caption": "A beach with a red umbrella.",
              "date": "2025-07-14", "at_s": null},
             {"kind": "video", "thumb": "/v1/room-media/q9P…", "caption": null,
              "date": "2025-08-02", "at_s": 42.0}]}
  ```

  At most 6 items. `id` is new for each set of results. `thumb` is a path on
  this core (`GET /v1/room-media/{token}`, open: the random token is the
  credential, it names one item and works only while these results are
  shown, 90 seconds unless replaced or cleared sooner; answered
  `no-store`). `caption` is
  what the picture MIGHT show, a picture model's words and untrusted text:
  draw it as text, never markup, as "Might show: …". `date` is
  `YYYY-MM-DD` or null; `at_s` a video's best moment in seconds, or null.
  The results go with the next frame sent for any other reason (null
  then), when newer results replace them (a new `id`), or after
  `expires_in_ms` even if no frame comes. Results filtered by a person's
  face are never sent for a guest's voice. A client from before 1.5.0
  ignores the key; nothing else in the frame changed.

Sent once after `ready`, then whenever it changes (this room's or its group
host's music, its timers or alarms, one going off, photo results), at most one a second.
Time passing is not a change; a seek, or a position or end more than 2.5 s
from where the last frame put it, is.

**`room_control`** (room → server), no room in it:

* `{"type": "room_control", "action": "pause" | "resume" | "skip" | "previous"}`
  goes the way the dashboard's `POST /v1/admin/music/{action}/{room}` goes:
  the spoken equivalent routed for this room (so it acts on the group in a
  group, as saying it there would) with the same `intents_log` row. Only an
  action the last `room_display` offered is taken.
* `{"type": "room_control", "action": "stop_ringing", "fire_id": N}`
  acknowledges fire `N` in this room (a timer or an alarm; the same
  acknowledgement "stop the timer" makes) and ends its announcement here if
  it is being spoken.

A bare "stop" said in the room while a timer or alarm is ringing there does
the same (and leaves the music playing; the next "stop" stops it); with
nothing ringing it is the music's, as before. "Stop the timer" also stops a
ringing alarm. Volume stays where it was: `volume_status` / `set_volume`.

## Enrolling a spare device (`domovoi-room:1`)

Since 1.5.0 the payload may carry an optional `in=<room id>`: "Add a
satellite to the Kitchen" makes `room=Kitchen%202&in=kitchen`, where `room`
names the device and `in` the existing room it joins. A device that reads it
(`satellite/enrolment.py` `Enrolment.in_room`; the Pi and PC installers
write it as `[satellite] requested_room`; the phone apps' room mode keeps
it with the room until its first `ready`, Android's roommode/RoomStore.kt
and the iPhone's RoomMode/RoomStore.swift) sends it in its hello as
`requested_room`. The phone shows the room by name before
it joins ("This phone will join the Kitchen", the name being `room` without
the number the core added) and, from `ready.room` on, the server's name. A parser from before ignores it (unknown keys are
ignored) and connects as `kitchen_2`; the server remembered the invitation
and pre-selects the Kitchen on the approval card either way. A value that
is not a room id under the one rule ("Rooms and satellites" above: the
portal's `living-room` is one) is ignored like an unknown key.

Spare-device satellites (S1, 2026-10-13). A Linux laptop or a phone in
room mode is told which core it belongs to by an **enrolment payload**, a
URI the dashboard shows under Settings → Rooms → **Add a spare
device** (admin only): inside a one-line Linux install command, and as a QR
code for a phone.

```
domovoi-room:1?core=<core base URL>&fp=<server fingerprint>&room=<room name>
```

* `core`: the core's base URL as the device dials it, `http` or `https`
  only (e.g. `http://192.168.1.20:6370`), and on the home network: an
  RFC 1918 IPv4 address, an IPv6 unique-local or link-local one, or a name
  ending in `.local`, `.home.arpa`, `.lan` or `.internal` (the core's own
  LAN names) — never loopback, a public address or
  a public name, https or not, so a code shown on some web page cannot send
  a room's microphone out of the house (`not_home_network`). The satellite
  socket is the same host and port with `ws`/`wss`.
* `fp`: the core's Ed25519 fingerprint as `satellite/server_identity.py`
  writes it (`SHA256:` and 43 characters of unpadded base64).
* `room`: the room name as typed (at most 64 code points). The device
  connects as the room id derived from it, which always meets the core's
  own rule `^[a-z][a-z0-9_]{0,31}$` (`satellite/enrolment.py`
  `room_id_for`: NFKD, combining marks and apostrophes dropped, ASCII
  lower-case, every other run of characters one `_`, `room_` in front of a
  leading digit), so "Kid's Room & Den" is `kids_room_den` and "2nd
  Bedroom" `room_2nd_bedroom`.

Every value is percent-encoded UTF-8, and a `+` is a plus sign, never a
space (this is a URI, not a form). Unknown keys are ignored; a key given
twice is refused. **The payload carries no secret**: it adds the pin, not
an approval. The device holds the core to `fp` from its first connect
(the address-bound `/v1/health` challenge, before anything is written),
and is still parked until someone types its approval code in the
dashboard, exactly like a Pi.

**The QR code carries it inside a join link** (2026-10-15):
`<core>/join#<payload>`, e.g.
`http://192.168.1.20:6370/join#domovoi-room:1?core=…`. A phone's own
camera opens it in the browser, where the core's join page (`GET /join`)
hands the phone the Android app and opens it as the room; the payload is
the URL's fragment, which no browser sends to a server. Both parsers take
either form: a text starting `http://` or `https://` is a join link, whose
fragment is parsed as a payload and whose part before `#` must be exactly
that payload's core plus `/join` (`malformed` otherwise; `not_enrolment`
when there is no `#` or the path is not `/join`).

The grammar, the reason codes a refusal carries (`not_enrolment`,
`unsupported_version`, `malformed`, `missing_core`, `missing_fp`,
`missing_room`, `bad_core`, `not_home_network`, `bad_fp`, `bad_room`) and
99 worked cases
(valid and invalid, with the room ids, join links included) are in
[`spare-device-enrol-fixture.json`](spare-device-enrol-fixture.json). The
Python parser (`satellite/tests/test_enrolment.py`) and the Android room
mode's Kotlin parser are both tested against it. What the install command
does with it, and why it is safe enough on a LAN without TLS:
[../SPARE_DEVICE_SATELLITES.md](../SPARE_DEVICE_SATELLITES.md) and
[../SECURITY_PRIVACY.md](../SECURITY_PRIVACY.md).

## The local control channel (engine ↔ tray)

Spare-device satellites (S1, 2026-10-13). Not part of the wire protocol
with the core: this is how programs on the satellite's own machine talk to
the running engine. On a laptop the engine runs headless (a `systemd
--user` service, or a system service on a headless box) and an optional
tray shows it; the CLI (`python -m satellite.client --status`,
`--approval-code`, `--mute`, `--unmute`, `--pending`, `--approve`,
`--decline`) and the installer use the same channel.

* **Transport.** Linux: the Unix socket `~/.domovoi/control.sock`, made
  0600 inside the 0700 config dir; a peer whose uid (`SO_PEERCRED`) is
  neither the engine's nor root is closed at once. Off on the Pi profiles
  (a Pi is exactly as before); on for `generic_pc`. Windows (`windows_pc`,
  2026-10-13): the named pipe `\\.\pipe\domovoi-satellite-<account SID>`
  with the same framing (`satellite/control_win.py`): a DACL granting that
  account alone, `PIPE_REJECT_REMOTE_CLIENTS`, the name claimed with
  `FILE_FLAG_FIRST_PIPE_INSTANCE`, and each end refusing a peer process of
  another account.
* **Framing.** UTF-8 JSON, one object per line, at most 16 KiB. A request
  is `{"verb": …, "req": <optional id, echoed>, …arguments}` and gets
  exactly one response line, in order: `{"ok": true, …}` or `{"ok": false,
  "error": <code>, "message": …}`. `watch` then keeps the connection and
  adds `{"event": "status", …}` lines on every change — the tray's
  mic-live indicator rides on it.
* **Verbs.** `status`, `watch`, `mute`, `unmute`, `volume` (read, or
  `level` / `delta`), `code` (the approval code while waiting), `logs-path`,
  `identify` (play the chime), and for the "ask me" permission `approve` /
  `decline` a pending `update`, `restart`, `config` or `wake_word`.
* **Engine seams** (`satellite/engine_platform.py`): the player argv
  (`AudioOut`; on Windows `python -m satellite.win_player`, with the wake
  acknowledgement played inside the engine), the volume (`VolumeBackend`:
  amixer on a Pi, `wpctl` / `pactl` on a desktop, Core Audio on Windows),
  the self-restart (`ServiceControl`: sudo'd `systemctl` on a Pi, exit 75
  on a laptop, which its unit — or on Windows its supervisor,
  `satellite/win_service.py` — restarts) and the control transport. A Pi's
  are byte for byte what they were.

The verbs, errors, status fields and worked exchanges are in
[`satellite-control-fixture.json`](satellite-control-fixture.json), which
`satellite/tests/test_control_protocol.py` holds `satellite/control.py` to.

## Adding to the protocol

`ready.features` also carries the room-socket flags from
`domovoi/feature_flags.py` (`where=ROOM`), for behaviour a device can't tell
by asking: `hang_up_while_opening` (a wake while a call is still opening is
heard and only "hang up" is acted on), listed only by a core that has it.
Ignore names you don't know.

Both sides must keep working against the other's older version:

* **New fields on an existing message** need nothing: every handler on both
  sides reads the keys it knows and ignores the rest (the core's `hello`
  and `utterance_start` branches, the Pi's `ready` branch).
* **A new server → client message type** is safe: an older satellite logs
  an unknown type at debug level and carries on.
* **A new client → server message type is NOT safe on its own.** An older
  server answers any unknown type with `error`, and the satellite treats
  `error` as the end of the turn (it releases the mic, flashes the ring and
  drops playback). So a satellite sends a new type only when the server's
  `ready.features` lists it — and forgets the list when the session ends,
  because the next server may be older.

## Speculative transcription

The Pi ends a capture only after `listen.silence_timeout` (1.2 s by default)
of silence, but its frames reach the server as they are spoken. At the first
~240 ms pause after speech the server copies the buffer and starts Whisper
on the copy (and, once the transcript is out, the voice embedding); at
`utterance_end` it uses that
transcript **if and only if** the Pi's last voiced frame is inside the copy.

* The pause: the Pi's own `speech_pause` when it sends one; otherwise the
  server judges it from the frames' loudness against the utterance's own
  speech level (`domovoi/endpointing.py`, `LevelPauseDetector`). This only
  decides *when* to start — a wrong guess costs a wasted decode.
* Whether the copy covers everything: exact frame accounting. A new Pi says
  which frame was its last voiced one in `utterance_end`; for an older one
  the server works it out from the `listen.silence_timeout` it reported in
  `config_status` — its capture loop ends exactly `silence_limit` frames
  after its last voiced frame, so the index is `frames - silence_limit - 1`
  (not for a capture that hit `max_record_seconds`). A satellite that
  reports neither gets no speculative transcript.
* Speech after the copy: the copy is dropped, and the next pause takes a
  new one once the running decode finishes — a room never has two Whisper
  calls in flight. A new `utterance_start` or a `noisy_capture` discards
  the copy. At most three copies per utterance.
* Whichever transcript is used goes through the same greeting strip,
  greeting-only drop, self-echo guard and blank-capture guard.

`speculative_stt_enabled=false` turns it off. The turn's timing row says
whether it was used (`stt_reused`) and what it cost (`speculative_ms`).

### The capture clock

Whether that transcript started when it should have is on the turn too.
A satellite stamps the messages it already sends with fields an older
server ignores: `utterance_start` carries `backlog_ms` (mic audio it had
captured and not yet read when it opened the capture: how far behind the
room it starts) and, after a wake word, `wake_ms` (the wake word to this
message, the acknowledgement included); `speech_pause`, `speech_resume`
and `utterance_end` carry `sat_ms` (since that `utterance_start`, on the
Pi's monotonic clock) and `backlog_ms` again. The server adds what only it
can see: each frame's arrival against the pace the audio was spoken at,
the pause's arrival, and when the decode started and how long it waited
for the room's decoder (an earlier copy's decode or voice embedding). The turn's `intents_log.timings` row keeps the
numbers (`turn_timings.CAPTURE_TIMING_KEYS`) and `GET /v1/stats/latency`
summarizes them under `capture_timing`. `decode_start_ms` — the decode's
start after the last voiced frame — is the one to watch: about the pause
length (240 ms) when nothing is late. When it isn't, `sat_*_backlog_ms`
points at the satellite, `frame_lag_*_ms` / `pause_net_ms` at the network,
`decode_wait_ms` / `pause_to_decode_ms` at the server. Arrivals are
stamped in the server's receive loop, so a stall of the server's event
loop shows up as `frame_lag_*_ms` / `pause_net_ms` too: when every room
lags at the same moments, it is the server, not the network.

## Early commit

When the early transcript is a whole, closed command, the rest of the
silence buys nothing, so the server ends the capture itself:

```mermaid
sequenceDiagram
    participant Pi as Satellite (capture_control)
    participant S as Core
    Pi->>S: utterance_start {trigger:"wake_word", utt:7}
    Pi->>S: binary PCM … ("pause the music")
    Pi->>S: speech_pause {utt:7, frame:40, last_voiced_frame:31}
    Note over S: Whisper on the copy → "Pause the music."<br/>router dry run: music pause, tier A
    Pi->>S: binary PCM (silence) …
    Note over S: the Pi's detector silent ≥ 350 ms since frame 31
    S-->>Pi: end_capture {utt:7}
    S-->>Pi: transcript / response_start / PCM / response_end
    Note over Pi: reads its mic on, sending nothing,<br/>until its own silence timeout (or speech)
    Pi->>S: utterance_end {utt:7, exit_reason:"server_endpoint",<br/>voiced_after_end_ms:0, listened_after_end_ms:270, …}
    Note over S: read only to record speech after the commit
```

All of these must hold:

1. The client declared `capture_control` **and** reports its pauses
   (`speech_pause`) — the hold is measured on its own detector, frame for
   frame. Any other client is never sent `end_capture` (it would keep
   capturing while the reply plays).
2. The trigger is `wake_word` or `followup` — never `chat`, `barge_in`,
   `wake_clip` or a command in the middle of a drop-in.
3. The transcript fully matches, by the router's own dry run
   (`router.plan_route`: normalization, the parked yes/no confirmation,
   filler strip, band order — nothing dispatched), a fast path that opted
   in with `FastPath.early_commit`, or is a whole yes/no answer to a parked
   question; no sentence punctuation inside it, not trailing off, not
   ending on a word no command ends on (`domovoi/early_commit.py`). Not in
   chat mode. On a turn that played the wake greeting the copy is first
   screened for it exactly as the turn will be (`greeting_clip` from the
   `speech_pause`): a copy that is nothing but the greeting never commits —
   unless the `speech_pause` also says `ack_before_capture`, when the copy
   cannot be the greeting alone (below).
4. The Pi's last voiced frame is inside the transcribed copy, and it has
   been silent since for the hold: tier A `early_commit_hold_a_ms` (350 ms;
   closed phrases — pause, stop the music, volume up/down, next song, timer
   status), tier B `early_commit_hold_b_ms` (650 ms; timers and reminders
   with a duration, `volume N`, the clock, calculations, and **every
   one-word command**).

Whatever is said after the hold is lost — "set a timer for ten minutes …
for the pasta" gets no label. Tiers are core-only (a plugin's is ignored)
and are checked in CI against a corpus of real commands: a tier-A command
may never be a shorter prefix of a different fast-path command; a
continuation that turns it into a question for the language model
("pause the music … in the kitchen") is the accepted cost, and the
known ones ("what time is it … in Tokyo") are kept to tier B
(`domovoi/tests/test_early_commit.py`). `early_commit_enabled=false`
stops it everywhere, `early_commit_tier_b=false` keeps it to tier A, and a
satellite's `[listen] early_commit=false` stops it for that room. The
server logs every early commit, and a warning when the late
`utterance_end` shows the person was still talking. The frames already on
their way when the satellite stopped only cover its first 30-90 ms
(`post_commit_voiced_ms` on the turn's timing row), so a satellite from
2026-09-30 on keeps reading its mic after the capture — sending nothing —
until its own silence timeout would have ended it, and reports
`voiced_after_end_ms` (when speech came back, 0 when it didn't) and
`listened_after_end_ms`. It stops early once the reply's audio may be
playing, so its own voice isn't taken for the person's. The server
records them past its own stop as `post_commit_resume_ms` /
`post_commit_listened_ms`; `GET /v1/stats/latency` counts `cut_in` and
`watched` under `early_commit`. From an older satellite `cut_in` is a
lower bound.

## The wake acknowledgement

A satellite acknowledges its wake word BEFORE it opens the capture, the
way its `[wake] ack_mode` says: `greeting` (a clip from the greeting bank,
the default), `chime` (a 0.24 s chime made on the Pi) or `none` (the LED
alone). The player runs to its end — mpg123 or aplay, capped at 4 s and
1.5 s — while the Pi drops every mic frame it takes in, then drops 210 ms
more for the output path and the room, and only then sends
`utterance_start` and the capture. Nothing said over the acknowledgement
reaches the server. When music was playing the greeting is skipped (the
chime is not); follow-up, barge-in, chat, drop-in and wake-clip captures
never have one.

Before it plays anything the Pi looks at what its mic heard since the wake
word: what was already queued, topped up from the mic to 360 ms. The first
180 ms are a guard (the wake word's own last syllable and echo); if at
least 3 of the next 6 frames (90 of 180 ms) pass the capture's own speech
test, the person is talking straight through ("Domovoi, play X" in one
breath): nothing plays, not even the chime, and the capture opens at once
with all those frames as its start, reporting `ack_skipped_talking: true`
and no `ack_before_capture`. Such a start is proof of speech only when it
is clearly speech (at least 4 of the 6 deciding frames voiced, their median
level at least 10 dB over the room's pre-wake floor): then a command said
wholly inside it ("Domovoi, stop") ends at the silence timeout and is
transcribed. Otherwise the capture's false-wake limit (`exit_reason:
"no_speech_after_wake"`) still applies until the person says something
after it. While this device's reply or the room's audio is playing no
window is read or judged (its echo is no evidence) and the acknowledgement
plays as above. After local music
the decision uses only frames read after the music stopped, and none is
kept. A pause (a breath, silence, a 300 ms gap) gets the acknowledgement
as above. Nothing is recorded while a sound plays.

What the capture reports about it, on `speech_pause` and `utterance_end`:

| Acknowledgement | `greeting_played` | `greeting_clip` | `ack_before_capture` |
|---|---|---|---|
| spoken greeting | `true` | the clip | `true` |
| chime | `false` | — | `true` |
| none, or skipped (music, no clips, no player) | `false` | — | — |
| skipped: still talking (`ack_skipped_talking: true`) | `false` | — | — |
| an older satellite's greeting, played over the capture | `true` | the clip | — |

The server strips a leading greeting copy from any `greeting_played`
transcript — for a greeting that played first, that is the safety net for
an echo tail that outlasted the drain, and its clause-boundary rule keeps
it off a sentence that merely begins like a greeting. It drops a turn that
is nothing but the greeting, and holds back an early commit on such a
copy, only when `ack_before_capture` is absent: a capture that opened
after the greeting cannot be the greeting alone, and a "Yes." in it is the
person answering. An older server ignores `ack_before_capture` and screens
the way it always did.

## Drop-in (open-mic relay) lifecycle

```mermaid
sequenceDiagram
    participant A as Pi A (initiator)
    participant S as Core
    participant B as Pi B (target)

    A->>S: "drop in on the office" (normal routed utterance)
    Note over S: DropInHandler pairs the two StreamSessions,<br/>writes a dropin_calls audit row.<br/>Refused if either room lacks AEC<br/>(supports_full_duplex=false).
    S-->>A: response_start … "Dropping in on the office." … response_end
    S-->>A: dropin_start {peer_room:"office", audio_sample_rate:16000, await_ready:true}
    S-->>B: dropin_start {peer_room:"kitchen", …}
    S-->>B: start chime (16 kHz PCM)
    Note over A: still playing the reply: the call opens<br/>when it has played out (at most 8 s)
    A->>S: dropin_ready
    S-->>A: start chime (16 kHz PCM)
    Note over S: until A's dropin_ready nothing of the call goes to A<br/>(hello key dropin_ready, a client without it<br/>gets no await_ready and the chime at once)
    par continuous relay
        A->>S: binary mic PCM (unframed)
        S-->>B: relayed verbatim
    and the other direction
        B->>S: binary mic PCM
        S-->>A: relayed
    end
    Note over S: near-silent frames are gated (relay noise gate)<br/>and don't reset the silence-timeout watchdog.<br/>Relayed audio is NEVER persisted.
    A->>S: utterance_start … "hang up" … utterance_end
    Note over S: a mid-call wake command is captured for STT<br/>instead of relayed, and DropInHandler ends the call
    S-->>A: dropin_end {reason}
    S-->>B: dropin_end {reason}
```

## Connection lifecycle notes

* **Keep-alives:** uvicorn pings each Pi every 10 s (20 s pong timeout since
  2026-10-12; it was 5 s, and one pong late on busy Wi-Fi dropped a live
  satellite), so a silently dead WS surfaces as a disconnect within ~30 s
  and the stale session is evicted.
* **One session per room:** a second connect for the same `room_id`
  overwrites the first (reconnects stay functional; only the newest
  connection receives broadcasts). Cached per-room state (wifi, volume,
  voice, config, AEC flag, synced SHA) is cleared on disconnect and
  re-reported on reconnect.
* **Hello gate:** the bare WebSocket handshake creates nothing. The
  server waits for the client's first frame, which must be a `hello`, and
  runs the pairing check on it before it provisions, registers, or
  acknowledges the room. A socket that sends nothing within
  `SATELLITE_HELLO_TIMEOUT_SEC` (default 5 s), sends another frame
  first, or fails pairing is closed (1008) without an `mpd_rooms` row,
  an `active_sessions` entry, or a `ready` — so a LAN probe can neither
  mint rooms nor evict a live satellite.
* **MPD provisioning** happens after the accepted `hello` and before
  `ready`, so the first music command can't race a slow first-boot
  `docker run`. Failures are non-fatal — the room just has no music
  until fixed.

## Pairing (WS auth)

The `hello` frame's optional `pairing_token` authenticates *which device is
this room* (V002), closing the hole where any LAN host could connect as an
existing room and be treated as its satellite. The model is **lenient
trust-on-first-use**; the server stores only the token's sha256 (in
`satellite_pairings`) and applies five cases when a `hello` is processed:

| `hello` presents | server has | outcome |
|---|---|---|
| a token | no pairing row | **PARK** for approval (strict, the default); **PAIR** — claim the room, accept — when strict is off |
| a token | matching hash | accept, bump `last_seen_at` |
| a token | a different hash | **REFUSE** — `error{reason:"pairing_rejected"}`, close |
| no token | a pairing row | **REFUSE** — a paired room requires its token |
| no token | no pairing row | **REFUSE** (strict, the default); accept, unauthenticated, when strict is off |

`SATELLITE_PAIRING_STRICT` (default `true`) requires a token for **every**
room and parks each first pairing for approval. Turned off, the last row
accepts an older tokenless satellite, which may then use only its own room:
it can start no drop-in and announce into no other room. A refusal sends the
error frame (if the socket is still open) and closes the connection without
provisioning or relaying anything. Resetting a room's pairing (admin-gated
`DELETE /v1/admin/satellites/{room_id}/pairing`) deletes the row so the next
connect re-pairs — needed after re-flashing a Pi or moving a room to new
hardware. Approving the re-pair pins the support key the device presents
then (1.5.0, "Version 3" below), replacing the one pinned before. Full model + the first-connect race caveat:
[../SECURITY_PRIVACY.md](../SECURITY_PRIVACY.md#satellite-pairing-ws-auth).

### An approval the device can check (1.4.0)

A device with no server address and no server key asks every server whose
`/v1/health` SIGNS `pairing_proof >= 1` (for a `pairing-proof.` challenge,
[../API_REFERENCE.md](../API_REFERENCE.md)) (satellite/house_pairing.py) and
checks the approval itself — SPAKE2, `satellite/pairing_proof.py`. Its
frames, all before `ready`:

| Direction | Frame | Payload | Meaning |
|---|---|---|---|
| device → core | `hello` | `pairing_token` (this server's own: `HMAC-SHA256(device token, server fingerprint)`), `approval_pake` (`X`, 512 hex chars), `pairing_proof: 2` or `3` (1.5.0, only to a server that SIGNED that version or more), `support_key` (when the device has one; version 3 binds it), **no** `approval_code` | Park (or refresh) a proof request. Never pairs on trust, strict or not; a malformed `approval_pake`, or a `pairing_proof` other than absent, `1`, `2` or `3`, is `error{reason:"approval_pake_invalid"}`. A room already paired takes the ordinary token check. |
| core → device | `error` | `reason:"awaiting_approval"`, `proof:true`, no `code` | Parked; nothing typed for it yet. The device asks again in ten seconds. |
| core → device | `approval_challenge` | `pake` (`Y`) | A code was typed on the dashboard: run the exchange with it. The typed code is used up only by a confirmation that does not check out (a guess); a run the device declines, does not answer within 20 s or leaves puts it back for the next visit. |
| device → core | `approval_confirm` | `tag` (64 hex) | The device's confirmation. The core checks it in constant time within 20 s. |
| device → core | `approval_decline` | `reason` (`busy`, `budget`) | The device will not answer now: another server's exchange is running or one has approved it, its answer budget is spent, or it is holding this server back after a run that proved nothing. The core keeps the typed code (original typing time) and counts nothing; answered `error{reason:"approval_declined"}`. After its confirmation the device waits 6 s for `approval_proof` and accepts nothing else, and a whole visit is bounded at 30 s. |
| core → device | `error` | `reason:"approval_code_mismatch"` | The confirmation did not check out (a different code was typed). Counted on the request; nothing is bound. |
| core → device | `approval_proof` | `tag` (64 hex) | Sent only after the device's confirmation checked out, with the room already bound; the device checks it before believing anything, then `ready` follows. A `ready` without a valid `approval_proof` first is ignored by the device. |
| device → core | `hello` | `pairing_token` (as parked), `approval_withdraw:true` | Another server approved the device: drop this request. Answered `error{reason:"approval_withdrawn", withdrawn}`; only the token the request was parked with removes it, and a pairing is never touched. |

Other new refusals: `approval_unavailable` (the core could not record or
run the exchange; it fails closed), `approval_throttled` (the per-source
limit, consulted before any arithmetic; withdrawals count too).

**Version 2: the exchange binds the pairing token (1.5.0).** The frames
are the same; what changes is the transcript both sides hash into the key
`K` the two tags come from. Version 1:
`"domovoi-pairing-proof-v1" || lp(room_id) || lp(fingerprint) || lp(X) || lp(Y) || lp(Z) || lp(w)`.
Version 2:
`"domovoi-pairing-proof-v2" || lp(SHA-256(pairing_token)) || lp(room_id) || lp(fingerprint) || lp(X) || lp(Y) || lp(Z) || lp(w)`
— `lp` is an 8-byte little-endian length then the bytes; the token hash
is the 32 raw bytes of the SHA-256 of the `pairing_token` string (UTF-8)
as it appears in the `hello`; group elements and `w` are 256 bytes
big-endian; `K = SHA-256(transcript)`, the device's tag
`HMAC-SHA256(K, "device confirms")`, the server's
`HMAC-SHA256(K, "server confirms")`. The device hashes the token it sent,
the core the token it received, so a `hello` whose token was replaced on
the way makes the device's confirmation fail (`approval_code_mismatch`)
and nothing is bound.

**Version 3: the exchange binds the support key too (1.5.0).** The
transcript is version 2's with the hello's `support_key` added right
after the token hash, under its own context:
`"domovoi-pairing-proof-v3" || lp(SHA-256(pairing_token)) || lp(support_key) || lp(room_id) || lp(fingerprint) || lp(X) || lp(Y) || lp(Z) || lp(w)`
— `support_key` is the hello's string exactly as sent, UTF-8 (the base64
of the device's 32-byte Ed25519 support public key), and empty for a
device that sends none. When the run approves the device the core pins
that key (`satellites.support_key`): the key the operator approved is the
one the device holds, and a `hello` whose key was swapped, added or
stripped on the way fails the run (`approval_code_mismatch`), binding and
pinning nothing. An approval by an older version pins no key (and drops
one pinned for an earlier pairing of that device id); a request approved
by its code (the device's `approval_code` in its hello) pins the key that
parked hello carried.

* A 1.5.0 core signs `pairing_proof=3` in `/v1/health` and runs the
  version a `hello` names: 3 or 2 for `pairing_proof: 3` or `2`, 1 for
  one without it.
* A 1.5.0 device runs version 3, adding `pairing_proof: 3`, only for a
  server whose SIGNED advert is 3 or more; version 2 (`pairing_proof: 2`)
  for one that signed 2; with a server that signed 1 it sends no
  `pairing_proof` and runs version 1.
* The shared fixtures carry the version and version-2 and version-3 tag
  vectors (`pairing_proof` in [`satellite-fixtures.json`](satellite-fixtures.json)),
  read by `satellite/tests/test_pairing_proof.py`.

See [voice-turn.md](voice-turn.md) for what happens between `utterance_end`
and `response_start`, and [../SATELLITE_HARDWARE.md](../SATELLITE_HARDWARE.md)
for the supported boards.
