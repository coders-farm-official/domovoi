"""WebSocket streaming endpoint for Pi satellites.

Wire protocol v0.1 — `/v1/stream/{satellite_id}`. Bidirectional, mixed text+binary.

Rooms with several satellites (1.5.0): the path segment is the DEVICE's
id; the server decides which room it is in (`satellites.room_id`,
domovoi/room_devices.py). Every device from before 1.5.0 has an id equal
to its room's, so an old client that sends its old room id keeps working
and its pairing token is unchanged. A device that is new to the house
gets a room of its own named by its id, unless the approval puts it in
another. A tokenless device (strict pairing off) may be a room on its own
but never joins a room that already has a device: refused with
`error {reason:"tokenless_shared_room"}`.

Audio format on both directions: 16 kHz mono int16 little-endian PCM.
Server declares the actual TTS sample rate per response in the
`response_start` frame (Piper ≈ 22 kHz, system varies);
clients should resample if their playback device can't accept it directly.

Client → Server
  text  hello              {"type":"hello","room_id":...,"wake_word":...,"synced_sha":...,"supports_full_duplex":bool,
                            "sat_type":"voice"|"video","mic_enabled":bool}
                           — MUST be the first frame. The server creates
                           and sends NOTHING for the room (no MPD
                           provisioning, no active_sessions entry, no
                           `ready`) until a hello has passed the pairing
                           check. A socket that sends no hello within
                           `satellite_hello_timeout_sec` (default 5 s), or
                           sends any other frame first, is closed (1008)
                           with nothing left behind.
                           `supports_full_duplex` (optional) reports whether
                           the board has on-chip AEC (XVF3800 true, 2-Mic HAT
                           false). The server caches it per room and refuses a
                           drop-in for any room that can't capture-while-playing
                           without howling. `synced_sha` (optional) supersedes
                           the old `client_version` field: it's the version
                           label the Pi recorded after its last satellite-code
                           sync (None if it has never synced). The server
                           caches it per room so the dashboard can flag
                           satellites behind the core's SHA.
                           `sat_type` (optional, default "voice") declares the
                           satellite kind — "video" for screen-bearing kiosk
                           builds. Cached per room AND persisted to the
                           `satellites` table when EXPLICITLY present (an old
                           client omitting it never resets a stored type).
                           `mic_enabled` (optional, default true) reports
                           whether the voice-input stack (wake word/VAD/
                           capture) is running; false on mic-less builds. The
                           server refuses wake-recording/drop-in/chat for
                           mic-disabled rooms. Both cleared on disconnect.
                           `speech_pause` (optional, default false) says the
                           satellite reports its own pauses (`speech_pause` /
                           `speech_resume` below) and its last voiced frame in
                           `utterance_end` whenever `ready.features` lists
                           "speech_pause"; the server then uses those instead
                           of judging pauses from the audio itself.
                           `capture_control` (optional, default false) says the
                           satellite honours `end_capture` (below). Only then
                           does the server ever end a capture early — for any
                           other client the reply would play into a capture
                           that is still open.
                           `announce_after_session_end` (optional, default
                           false) says a `response_start` ends whatever
                           `stop_playback` was stopping, so an announcement
                           after a reconnect plays (satellite 06f486b). The
                           server logs a WARNING per connection without it:
                           it cannot hear that such a satellite played
                           silence and records the announcement as spoken.
                           `dropin_ready` (optional, default false,
                           2026-11-12) says a `dropin_start` marked
                           `await_ready` waits for the reply still playing
                           and is answered with `dropin_ready` (below).
                           `supports` (optional list, 2026-10-12) names what
                           the device can do (domovoi/satellite_abilities.py:
                           restart, code_sync, plugin_payloads, config, wifi,
                           mic_gain, leds, display, logs, wake_clips,
                           wake_models, sounds, voice, time_sync, chat_mode,
                           announce_after_session_end, full_duplex,
                           speech_pause, capture_control). The server sends a
                           frame, or offers a dashboard action, only when its
                           ability is listed. WITHOUT the key — every Pi — it
                           assumes everything it has always sent, and reads
                           the three negotiated behaviours (full duplex,
                           speech pause, capture control) from their boolean
                           keys exactly as before. The boolean keys above
                           still work and count the same as listing the name.
                           `board` (optional, e.g. "linux_pc",
                           "android_room") names the hardware kind; kept in
                           `satellites.board` on approval and on every hello
                           that carries it. Neither bumps PROTOCOL_VERSION.
                           `form_factor` (optional, 1.5.0, room-mode boards
                           only): "phone" or "tablet"; anything else, or
                           none (an older app), is "phone". The rooms API's
                           `kind` follows it.
                           `wake_words` (optional list, 1.4.0) names every
                           word the device listens for, main word first;
                           `wake_words_max` (optional int) how many it can
                           run at once (Pi Zero 2 W 3, else 5;
                           satellite/wake_words.py). The server never sends
                           more words than that, and a device without the
                           key is sent its main word only
                           (domovoi/wake_default.py). Kept in
                           `satellites.wake_max` (V073).
                           `satellite_id` (optional, 1.5.0): the device's id;
                           when present it must equal the path's
                           (`error {reason:"satellite_id_mismatch"}` and 1008
                           otherwise). A hello with it marks a client that
                           takes the `room` frame on a move.
                           `requested_room` (optional, 1.5.0, a room id from
                           an enrolment's `in=`): the room a device that parks
                           for approval asks to join. It pre-selects the
                           approval card's room; a person still decides.
                           Devices send it only until their first `ready`.
                           Both ids follow domovoi/room_ids.py `is_room_id`.
  text  wake_claim         {"type":"wake_claim","claim":N,"word":...,"score":F,"floor_dbfs":F|null,"barge_in":bool}
                           — 1.5.0, one turn per wake word: ONLY from a
                           device that listed `wake_claim` in `supports`
                           (then `ready.features` lists it) and only while
                           its `room.claim` is true. The first claim of the
                           room's group owns the turn at once (`wake_grant`
                           role owner); later ones are quiet and stream up
                           to 2 s of the command (binary frames, no
                           utterance_start) until `quiet_end`
                           {"claim","frames","reason"}. The core scores each
                           stream (level over the device's own floor), keeps
                           one (`capture_keep` to a quiet winner) and drops
                           the rest (`end_capture` {"claim"}). A claim while
                           the room's answer plays is a barge-in.
                           Full contract: docs/uml/satellite-protocol.md,
                           "One turn per wake word"; domovoi/wake_claims.py.
  text  quiet_end          see wake_claim.
  text  mic_state          {"type":"mic_state","muted":bool} — ONLY when
                           `ready.features` lists "mic_state": after `ready` and
                           at every change of the device's Mute
                           (domovoi/mic_state.py).
  text  capture_cancel     {"type":"capture_cancel","claim":N,"utt":N,"reason":...}
                           — ONLY when `ready.features` lists "capture_cancel":
                           the device stopped a capture it owns (muted) and
                           sends no `utterance_end`. `utt`: the capture it had
                           started; `claim`: the turn it owns. Either may be
                           alone. Nothing of it is answered, kept or used.
  text  utterance_start    {"type":"utterance_start","trigger":"wake_word"|"barge_in"|"push_to_talk"|"followup"|"wake_clip",
                            "utt":N,"backlog_ms":N,"wake_ms":N,"wake_score":F,"wake_word":...,"claim":N}
                           — `claim` (1.5.0): the claim this owner capture
                           answers (see wake_claim). A capture from an older
                           device while another device's turn in the group
                           is capturing is dropped: `end_capture` (with
                           capture_control), then `response_end`
                           {"ignored":true,"duplicate":true}.
                           — `wake_word` (optional, 1.4.0, after a wake word
                           only): which of the room's words fired, kept on
                           the turn's history row (conversation_log.wake_word,
                           V063) and in the core's log.
                           — `wake_score` (optional, 0..1, after a wake word
                           only): the wake's peak openWakeWord score
                           (satellite/wake_gate.py), kept on the turn's
                           history row (conversation_log.wake_score, V044).
                           — `utt` (optional): the satellite's own number for
                           this capture, increasing per connection. Echoed in
                           the capture's hints and its `utterance_end`, so a
                           message about an older capture is recognisably
                           stale.
                           — `backlog_ms` / `wake_ms` (optional, whole ms):
                           the capture clock. `backlog_ms` is mic audio the
                           satellite had captured and not yet read when it
                           opened the capture (how far behind the room it
                           starts); `wake_ms`, after a wake word only, the
                           wake word to this message. Recorded on the turn
                           (_CaptureClock, turn_timings.CAPTURE_TIMING_KEYS);
                           `speech_pause` / `speech_resume` / `utterance_end`
                           carry `sat_ms` (since this message, on the
                           satellite's monotonic clock) and `backlog_ms`.
                           — trigger "wake_clip" (Feature 5) marks a positive
                           wake-word TRAINING clip: the Pi is in dashboard-
                           initiated recording mode and the following PCM is a
                           ~2 s sample of the wake phrase, NOT a command. The
                           server writes it as a clip WAV and bumps the clip
                           count instead of transcribing/routing (it doesn't
                           special-case the trigger — it just buffers as usual
                           and the recording-mode branch in utterance_end
                           diverts the audio).
  text  utterance_end      {"type":"utterance_end","greeting_played":bool,
                            "greeting_clip":str,"ack_before_capture":true,"utt":N,
                            "frames":N,"last_voiced_frame":N|null,
                            "first_voiced_frame":N|null,"exit_reason":...,
                            "voiced_frames":N,"trailing_silent_frames":N,
                            "silence_limit_frames":N,"sat_ms":N,"backlog_ms":N}
                           — `greeting_played` (optional) marks turns where
                           the Pi played a wake greeting, so the server
                           strips a greeting that bled past the AEC out of
                           the transcript, and drops a turn that is nothing
                           but the greeting. `greeting_clip` (optional) names
                           the clip that played (greet_<hash>.mp3) so only
                           that line is matched; absent, the whole greeting
                           bank is. `ack_before_capture` (optional, sent only
                           as true) says the wake acknowledgement — greeting
                           or chime — finished BEFORE this capture opened and
                           the mic audio under it was dropped: the strip
                           still runs, the greeting-only drop does not (such
                           a capture cannot be the greeting alone). Absent —
                           an older satellite, which played the greeting over
                           the capture — both run.
                           `frames` (the 30 ms frames this capture sent),
                           `last_voiced_frame` (0-based index of the last one
                           its detector called speech) and `exit_reason`
                           ("vad_silence_after_speech", "max_record_seconds",
                           "shutdown", "server_endpoint"; an older satellite
                           may send "no_speech_after_greeting")
                           are optional too:
                           with them the server knows exactly whether a
                           speculative transcript covers everything said (see
                           "Speculative transcription" below). The reason and
                           the frame counts (all frames, the voiced ones, the
                           silent run it ended on and the run that ends one)
                           are also kept, numbers only, in an opted-in room's
                           command recording (domovoi/command_captures.py). An
                           older core reads greeting_played alone. `sat_ms` /
                           `backlog_ms`: the capture clock (utterance_start).
  text  speech_pause       {"type":"speech_pause","utt":N,"frame":N,"last_voiced_frame":N,
                            "greeting_played":bool,"greeting_clip":str,
                            "ack_before_capture":true,"sat_ms":N,"backlog_ms":N}
                           — ONLY when `ready.features` lists "speech_pause".
                           The capture has just had 8 silent frames (240 ms;
                           the satellite's `[listen] speech_pause_ms`, 90-600)
                           after speech: `frame` is the frames sent so far,
                           `last_voiced_frame` the last voiced one. Once per
                           silence run. The server may start transcribing.
                           `greeting_played` / `greeting_clip` /
                           `ack_before_capture` as in `utterance_end`, for
                           the early-commit check. `sat_ms` / `backlog_ms`:
                           the capture clock (utterance_start).
  text  speech_resume      {"type":"speech_resume","utt":N,"frame":N,"sat_ms":N,"backlog_ms":N}
                           — ONLY when `ready.features` lists "speech_pause".
                           Speech came back after a `speech_pause`. Sent
                           BEFORE the audio of the frame that resumed it
                           (`frame` = frames sent before it), so every frame
                           that arrives while a pause stands is one the
                           satellite called silence — the early-commit hold
                           counts on that.
  text  barge_in           {"type":"barge_in"} — sent during TTS playback
  text  noisy_capture      {"type":"noisy_capture"} — Pi-side noise-gate auto-tune
                           detected an unusably-loud capture and bailed.
                           Server should respond with a stock apology TTS
                           rather than transcribing the audio buffer.
  text  problem_report     {"type":"problem_report","events":[{"id":n,
                            "at":epoch_s,"code":...}, ...]} — only when `ready.features`
                           lists "problem_report": the satellite's own red
                           lights, codes from a closed list
                           (domovoi/link_history.py SATELLITE_WORDS)
  text  wifi_status        {"type":"wifi_status","rx_mbits":N,"tx_mbits":N,"ssid":...,
                            "signal_dbm":N,"mode":"managed"|"ap"}
                           — Pi pushes its current link every poll
                           (60 s default) so WifiHandler's diagnostic
                           ("how's your wifi?") can answer without a
                           round-trip. Server caches per-room. signal_dbm
                           and mode since 2026-10-12 (absent = older Pi).
  text  volume_status      {"type":"volume_status","level":N} — Pi reports
                           its current hardware output volume (0-100) on
                           connect and after each set_volume. Server caches
                           per-room so MusicHandler's relative "turn it up"
                           bumps against the satellite's real level.
  text  voice_status       {"type":"voice_status","voice":NAME} — Pi reports
                           which registered voice it speaks in, on connect
                           and after a set_voice action. Server caches
                           per-room and synthesizes that room's responses +
                           greetings in it. None/unknown → registry default.
                           Ignored from a device whose `supports` leaves out
                           "voice": the server keeps that room's voice
                           (domovoi/room_voice.py, see `room_voice` below).
  text  logs_chunk         {"type":"logs_chunk","request_id":str,"seq":int,
                            "data":str,"final":bool,"stats":{...}?}
                           - one slice of the log tail requested by `get_logs`,
                           chunked because a 10 MB frame is a bad bet at both
                           ends. `seq` starts at 0 and must arrive in order;
                           `stats` rides the frame marked `final`.
  text  diag_result        {"type":"diag_result","probe":str,"ok":bool,"text":str,"at":float}
                           - the answer to a `diag_request` (one read-only probe,
                           satellite/diagnostics.py). Capped and scrubbed on the
                           device, and again here (domovoi/satellite_diagnostics.py).
  text  support_opened     {"type":"support_opened","session_id":ID}
  text  support_refused    {"type":"support_refused","session_id":ID,"reason":str}
  text  support_output     {"type":"support_output","session_id":ID,"seq":N,"data":b64}
                           - at most 16 KB a frame and 64 KB/s
  text  support_echo       {"type":"support_echo","session_id":ID,"on":bool}
  text  support_closed     {"type":"support_closed","session_id":ID,"reason":str,"exit_code":N?}
                           - a support session's answers (domovoi/support_sessions.py),
                           only from a device that declared support_shell and only
                           for the session open on this connection.
  text  config_status      {"type":"config_status","config":{"section.key":val,...}}
                           — Pi reports its current EFFECTIVE editable config
                           (flat, keyed by section.key) on connect. Server
                           caches per-room so the dashboard's per-satellite
                           Settings tab can render real values. Cleared on
                           disconnect.
  text  music_ready        {"type":"music_ready"} — sent after the Pi's
                           mpg123 subprocess has spawned and primed its
                           buffer against MPD's always-on silence stream.
                           Server responds by calling `mpd.resume()` so
                           song frames flow into an already-primed buffer
                           — eliminates the first-second underrun
                           stutter that comes from joining a real-time
                           MP3 stream mid-song. Old satellites that
                           don't send this still get music — the server
                           falls back to an unconditional resume after
                           `music_prepare_fallback_sec`.
  text  music_failed       {"type":"music_failed","stream_url":...,
                            "reason":"<mpg123's last stderr line>",
                            "attempts":N}
                           — ONLY when `ready.features` lists
                           "music_failed". The Pi's stream player was
                           refused or dropped and it has stopped retrying
                           (it retries a refused stream for ~8 s); its
                           music LEDs are off again. Also (attempts 0)
                           for a music_start it dropped before it played:
                           a wake, a barge-in or a reply stopped it while
                           it waited, or the speaker never came free.
                           Never for one the server's own music_stop or a
                           newer music_start superseded. The server pauses
                           MPD (so it doesn't play on to nobody) and
                           cancels the music_ready fallback of the start
                           that failed, unless a start for another stream
                           is pending or the room has moved on; a "play"
                           then sends music_start again.
  text  dropin_end         {"type":"dropin_end"} — Pi asks to end the
                           active drop-in call (a hardware button or a
                           client-detected hang-up). The spoken "hang up"
                           path instead routes a normal utterance to
                           DropInHandler, which ends the call server-side.
  text  dropin_ready       {"type":"dropin_ready"} — ONLY in answer to a
                           `dropin_start` marked `await_ready`: the reply
                           that was playing when the call started has played
                           out and the call is open on the satellite. Until
                           it (or DROPIN_READY_WAIT_SEC) the server sends that
                           room nothing of the call — no start chime, no
                           relay from the peer.
  text  mic_dsp_state      {"type":"mic_dsp_state","preset":str,"applied":{P:[v]},
                            "factory":{P:[v]},"readback":{P:[v]},"ok":bool,
                            "error":str|null,"at":iso}
                           — an XVF3800 that declared mic_dsp: its DSP preset
                           and what the chip read back after applying it.
                           Sent after connect, after each set_mic_dsp and
                           after a reopened (replugged) mic. Bounded by
                           domovoi/mic_dsp.clean_state, cached per room.
  text  display_status     {"type":"display_status","on":bool,"kiosk_alive":bool,
                            "brightness":int|null,"idle_mode":"clock"|"blank"|"art"}
                           — video satellites only: reports screen power
                           state, whether the kiosk browser process is
                           alive, backlight brightness percent when the
                           hardware exposes one (else null), and the
                           configured idle behavior. Sent after connect,
                           after each applied set_display, and whenever the
                           kiosk-alive watcher observes a change. Cached
                           per room for the dashboard; cleared on
                           disconnect.
  text  ping               {"type":"ping"}
  bytes                    raw PCM. Normally meaningful only between
                           utterance_start/utterance_end. DURING A DROP-IN
                           (open-mic mode) the Pi streams every mic frame
                           continuously with NO utterance framing, and the
                           server relays each frame verbatim to the peer
                           room — except while an utterance IS active (a
                           mid-call wake-word command like "hang up"), when
                           the server captures it for STT instead of relaying.

Server → Client
  text  ready              {"type":"ready","protocol_version":"0.1","room_id":...,"bot_name":...,"audio_sample_rate_in":16000,
                            "features":["speech_pause","end_capture","music_failed"],
                            "server_names":["<host>.local"]}
                           — sent only AFTER the client's hello was accepted
                           (and the room's MPD daemon provisioned). A socket
                           that never says hello never receives it.
                           `features` lists the message types this server
                           understands beyond protocol 0.1. A satellite sends
                           a new type only when it is listed: an older server
                           answers any unknown type with `error`, which the
                           satellite takes as the end of the turn. New fields
                           on existing messages need no listing — both sides
                           ignore fields they don't know.
                           `room_voice` (NAME or null) only for a device whose
                           `supports` leaves out "voice" (a phone in room
                           mode): the voice the server keeps for the room and
                           renders its speech in (null: the server's own), so
                           the device mirrors that voice's clips
                           (GET /v1/sounds/manifest.sig?voice=NAME).
                           1.5.0: `satellite_id` (the device) and `room`
                           {"room_id":...,"name":...,"shared":bool}: the room
                           the device is in, its name, and whether other
                           devices share it. `room_id` stays the room's id.
                           `name` is null when the core could not read the
                           room's row: the device keeps the name it last had
                           for that room id, or says "this room"; it never
                           shows the id as a name.
  text  room              {"type":"room","room":{"room_id":...,"name":...,"shared":bool}}
                           — 1.5.0: an admin moved this device to another
                           room (POST /v1/admin/satellites/{id}/room). Sent
                           only to a device whose hello carried
                           `satellite_id`; it carries on in the new room. An
                           older device is closed 1001 instead and comes back
                           into its new room on reconnect.
                           `room.claim` (1.5.0, also in `ready.room`): claim
                           every wake (`wake_claim`): another satellite is
                           in the room or a linked one. The `room` frame is
                           sent again, same room, when it changes.
  text  wake_grant         {"type":"wake_grant","claim":N,"turn":...,"role":"owner"|"quiet","stream_ms":N}
                           — 1.5.0, the answer to `wake_claim` (sent at once).
  text  capture_keep       {"type":"capture_keep","claim":N,"turn":...}
                           — 1.5.0: this quiet stream was picked; keep
                           capturing to the end of the command.
                           `end_capture` {"claim":N}: a quiet stream not
                           picked; stop and discard.
                           `response_start` `room_audio:true` /
                           `response_end` `play_end_us`: the answer plays on
                           the room's synced playout, not this socket.
  text  end_capture        {"type":"end_capture","utt":N}
                           — stop capturing now: the server has heard a whole
                           command (early commit, see below) and is answering.
                           Sent only to a satellite whose hello declared
                           `capture_control`, and only for a capture that
                           carried `utt`; the satellite ignores one whose
                           `utt` is not the capture it is running (a late one
                           must not end the next capture). It still sends
                           `utterance_end` (exit_reason "server_endpoint"),
                           which the server reads only to log whether speech
                           came after it stopped listening. An older
                           satellite ignores the type.
  text  transcript         {"type":"transcript","text":...}
  text  set_volume         {"type":"set_volume","level":N} — set the Pi's
                           hardware output volume (0-100). Sent BEFORE
                           response_start so the spoken confirmation plays
                           at the new level. Scales both TTS and music.
                           1.5.0: `at_us` (room-audio server clock) for a
                           device that plays room audio: every device of
                           the room gets the frame and applies it then
                           (domovoi/room_sound.py).
  text  sounds_changed     {"type":"sounds_changed"} — the core
                           re-rendered the sound clips (a greeting was
                           edited); the Pi re-syncs its sound cache. Carries
                           `room_voice` as in `ready` for a device whose voice
                           the server keeps; also sent when that changes.
  text  start_wake_recording {"type":"start_wake_recording","wake_word_id":N,
                           "slug":...,"clip_seconds":F,"target_count":N}
                           — Feature 5. Enter wake-word clip-recording mode:
                           suspend the normal wake loop and capture
                           `target_count` positive clips of ~`clip_seconds`
                           each, framing each one with utterance_start
                           (trigger="wake_clip") / PCM / utterance_end so the
                           server saves it to the training set.
  text  stop_wake_recording {"type":"stop_wake_recording"} — Feature 5. Leave
                           clip-recording mode early and resume the normal
                           wake loop. Sent on a dashboard Stop (recording also
                           self-terminates once target_count clips are sent).
  text  set_wake_word      {"type":"set_wake_word","slug":...} — Feature 5.
                           Push a trained model: the Pi writes `slug` to its
                           wake sidecar (~/.domovoi/wake), syncs the model
                           from /v1/wake-models, then self-restarts to load
                           it. `slug` is the model file stem AND the Pi's new
                           effective wake word AND the openWakeWord
                           prediction-dict key — they must all agree.
                           `words` (optional, 1.4.0): the room's whole list,
                           [{"slug","threshold"}], `slug` first, at most the
                           hello's `wake_words_max`; sent only to a device
                           whose hello gave `wake_words_max`. Without it the
                           device runs `slug` alone.
  text  wake_models_changed {"type":"wake_models_changed"} — Feature 5. The
                           served wake models changed; the Pi re-syncs its
                           ~/.domovoi/wake_models cache from /v1/wake-models.
  text  get_logs           {"type":"get_logs","request_id":str,"max_bytes":int}
                           - ask the satellite for the tail of its in-RAM log
                           ring. The ONLY request/response pair in this
                           protocol; answered by `logs_chunk` frames below.
  text  diag_request       {"type":"diag_request","probe":NAME} - run one read-only
                           diagnostics probe, a name from
                           satellite_diagnostics.PROBES and nothing else; only
                           to a device that declared `diagnostics`. Answered by
                           `diag_result`.
  text  support_open       {"type":"support_open","session_id":ID,"cols":N,"rows":N,
                            "max_sec":N,"idle_sec":N}
  text  support_input      {"type":"support_input","session_id":ID,"data":b64} (<= 4 KB)
  text  support_resize     {"type":"support_resize","session_id":ID,"cols":N,"rows":N}
  text  support_close      {"type":"support_close","session_id":ID,"reason":str}
                           - an admin's support session (a PTY as the service
                           account), only to a device that declared support_shell.
  text  set_config         {"type":"set_config","changes":{"section.key":val,...}}
                           — push web-edited config to the Pi. It merges the
                           changes into config.toml (preserving comments),
                           validates the result parses + writes a .bak, then
                           self-restarts to apply (see `restart` below).
  text  set_mic_dsp        {"type":"set_mic_dsp","preset":"factory"|"B"|"C"|"D"}
                           — admin only, and only to a hello that declared
                           mic_dsp: a preset NAME from the satellite's fixed
                           table (satellite/mic_dsp.py); never parameters.
                           Runtime only, answered by mic_dsp_state.
  text  mic_dsp_mark       {"type":"mic_dsp_mark","text":str} — admin only,
                           mic_dsp: a test marker (escaped, <=120 chars) the
                           satellite writes to its log with a timestamp.
  text  set_display        {"type":"set_display","action":"on"|"off"|"restart_kiosk"}
                           — video satellites only: switch the screen on/off
                           (wlopm / xset dpms / backlight sysfs, per the
                           [display] power_method config) or restart the
                           kiosk browser service. The Pi applies the action
                           and re-reports via display_status. Only ever sent
                           to sessions whose hello declared sat_type=video.
  text  restart            {"type":"restart"} — the core asks this
                           satellite to restart its own systemd service
                           (e.g. a config change that only takes effect on
                           a fresh process). The Pi drains TTS playback,
                           then runs a sudo'ed `systemctl --no-block
                           restart domovoi-satellite.service` (see the
                           self-restart sudoers entry in
                           satellite/PROVISIONING.md).
  text  upgrade            {"type":"upgrade","expected_sha":...,"manifest_path":...,
                           "files_base":...,"reconnect_timeout_sec":N}
                           — the core asks this satellite to sync its
                           own code and self-restart. The Pi tarballs its
                           satellite/ tree (rollback backup), mirrors the
                           manifest at `manifest_path` (downloading each
                           changed file from `files_base/<rel>` and verifying
                           its sha256 against the manifest), records
                           `expected_sha` as its new synced version label,
                           then restarts. `manifest_path`/`files_base` are
                           domovoi-relative PATHS only — the Pi derives
                           the HTTP base from its own live WS URL (as the
                           sound sync does). If it doesn't reconnect within
                           `reconnect_timeout_sec`, its on-Pi watchdog rolls
                           back to the tarball.
  text  response_start     {"type":"response_start","text":...,"matched_handler":...,"matched_path":...,"session_id":...,"online":...,"audio_sample_rate":24000}
  text  response_end       {"type":"response_end","interrupted":bool,"expect_followup":bool,"pi_action":?,"pi_action_arg":?,"ignored":true?}
                           — `ignored` (optional, sent only as true, since
                           2026-11-09): the capture was background talk and
                           got no answer (domovoi/overheard.py); the
                           satellite pauses its wake word for [wake]
                           cooldown_sec. An older satellite ignores it.
                           — `pi_action` (optional) requests a Pi-local
                           side-effect after playback drains: "reassociate_wifi"
                           (WifiHandler), "set_voice" (VoiceHandler, with
                           `pi_action_arg` = the new voice name), or
                           "restart" (bounce the satellite service).
  text  dropin_start       {"type":"dropin_start","peer_room":...,"peer_label":...,"audio_sample_rate":16000,"full_duplex":bool}
                           — enter open-mic mode: stream every mic frame
                           continuously (no utterance_start/_end) so the
                           server relays it to the peer room, and play inbound
                           binary PCM straight through at `audio_sample_rate`
                           (16 kHz — NOT the last response_start rate, or it
                           chipmunks) without the response_start/response_end
                           lifecycle. openWakeWord keeps running so "hey
                           jarvis, hang up" can end the call.
                           `await_ready: true` (only to a satellite whose
                           hello said `dropin_ready`): finish the reply still
                           playing, then enter and send `dropin_ready`.
  text  dropin_end         {"type":"dropin_end","reason":...} — exit open-mic
                           mode, restore the wake-word loop and any suppressed
                           music.
  text  chat_start         {"type":"chat_start"} — enter CONVERSATIONAL chat
                           mode (Feature 8): a wake-word-triggered open mic
                           where the satellite loops normal STT→reply turns
                           WITHOUT re-waking between them. Unlike dropin_start
                           there is NO peer relay — each captured utterance is
                           a normal turn (utterance_start/PCM/utterance_end)
                           that the server routes to a Letta agent and answers
                           with TTS. Requires an AEC board (supports_full_duplex);
                           a non-AEC Pi must refuse and bounce back to idle. The
                           server clears chat mode + sends chat_end when the user
                           says an intent-explicit exit phrase ("stop",
                           "we're done", "end the chat").
  text  chat_end           {"type":"chat_end","reason":...} — exit chat mode,
                           restore the wake-word loop. Mirrors dropin_end.
  text  problem_ack        {"type":"problem_ack","ids":[n,...]} — the
                           `problem_report` entries the house stored (or
                           can never store): the satellite deletes only those
  text  error              {"type":"error","message":...,"reason"?:...}
                           — `reason:"pairing_rejected"` when the hello's
                           pairing check refused the socket;
                           `reason:"hello_required"` when the first frame
                           was not a hello. Both are followed by a close.
  text  pong               {"type":"pong"}
  bytes                    raw PCM TTS audio at audio_sample_rate. During a
                           drop-in, inbound bytes are instead live 16 kHz relay
                           audio from the peer room (see dropin_start).

Pi owns: wake-word detection, VAD, noise gate, barge-in detection.
Server owns: STT, intent routing, TTS, response lifecycle.

A `barge_in` (or a new `utterance_start` while a response is still streaming)
cancels the in-flight response task; clients then see a final
`response_end` with `interrupted=true`.

Speculative transcription (early endpointing, part A). The satellite ends a
capture only after `listen.silence_timeout` (1.2 s by default) of silence,
but its frames are here as they are spoken. So at the first ~240 ms pause
after speech — the satellite's own `speech_pause`, or for one that doesn't
send it `endpointing.LevelPauseDetector` on the frames — the server copies
the buffer and starts Whisper on the copy (then, once the transcript is
out, the voice embedding). At
`utterance_end` it uses that transcript if and only if no frame the
satellite called speech came after the copy: exact frame accounting, from
`last_voiced_frame` in `utterance_end` or, for a satellite that doesn't
report it, from the silence timeout it reported in `config_status`
(`endpointing.last_voiced_from_timeout`). Otherwise the copy is dropped
and the whole buffer is transcribed as before. One Whisper call (or voice
embedding) per room at a time, speculative or not; a new `utterance_start`
discards the copy.
The greeting strip, the greeting-only drop, the self-echo guard and the
blank-capture guard run on whichever transcript is used. Off with
`speculative_stt_enabled=false`.

Early commit (part B). When that early transcript is a whole, closed
command, waiting out the rest of the silence buys nothing: the server ends
the capture itself (`end_capture`) and answers. Only for a satellite that
declared `capture_control` and reports its pauses, only for wake_word and
follow-up turns (never chat, barge-in, a wake-word training clip or a
mid-call command), only when the transcript fully matches a fast path that
opted in (`FastPath.early_commit`, judged by `domovoi/early_commit.py` on
the router's own dry run, a parked yes/no answer included), and only once
the satellite's own detector has heard no speech for the tier's hold since
the last voiced frame — which must be inside the transcribed copy. On a
greeting-played turn the copy is screened for the wake greeting exactly as
the turn will be: one that is nothing but the greeting never commits (unless
the greeting played before the capture, `ack_before_capture`). Tier A
(closed phrases) holds `early_commit_hold_a_ms` (350), tier B (a duration,
a number, a clock question, any one-word command) `early_commit_hold_b_ms`
(650). A `noisy_capture` for a committed capture is ignored; the
satellite's late `utterance_end` is read only to log speech that came after
the commit. Off with `early_commit_enabled=false` (tier B alone:
`early_commit_tier_b=false`); per satellite, `[listen] early_commit=false`
on the Pi stops it declaring `capture_control`.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import logging
import math
import re
import secrets
import socket
import time
import wave
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from uuid import UUID

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import text

from domovoi.clients.ollama import SpokenGuard
from domovoi import model_place, outside_gate
from domovoi.untrusted_text import shown
from domovoi import ai_features, asking, command_captures, feature_flags, join_problems, lan_address
from domovoi import fast_lane
from domovoi import room_ids
from domovoi.interim import while_waiting as _interim_while_waiting
from domovoi import smart_memory, voice_activity
from domovoi.handlers import dropin as dropin_handler
from domovoi.admin_auth import SlidingWindowLimiter, proxy_trusted, token_sha256
from domovoi.clients.letta import get_letta_client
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
    whisper_runtime,
)
from domovoi.config import settings
from domovoi.connectivity import ConnectivityProbe
from domovoi.db.repositories import (
    RoomsRepository,
    SatelliteApprovalRepository,
    SatelliteHealthRepository,
    SatelliteOutageRepository,
    SatellitePairingRepository,
    SatellitesRepository,
    SessionRepository,
)
from domovoi.db.session import session_scope
from domovoi.dropin_common import starts_live_audio
from domovoi.early_commit import TIER_A, early_commit_for
from domovoi.endpointing import (
    FRAME_MS,
    LevelPauseDetector,
    last_voiced_from_timeout,
    pcm_dbfs,
)
from domovoi.models import Context, Intent
from domovoi.music_pause import note_paused_by_person, paused_by_person
from domovoi.now_playing import NOW_PLAYING
from domovoi.router import (
    goes_to_the_tool_model,
    heard_text,
    is_question_about_the_world,
    is_request_for_a_story,
    route,
    TURN_FAILED_TEXT,
)
from domovoi import dropin_common, held_announcements
from domovoi import announce_chime, quiet_hours, room_battery, satellite_abilities, satellite_health, satellite_upgrades
from domovoi import satellite_diagnostics
from domovoi.satellite_abilities import Abilities, NotDeclared
from domovoi.satellite_media.overlay import APPROVAL_CODE_DIGITS
from domovoi.timer_delivery import AnnounceInterrupted, AnnounceNotStarted
from domovoi.turn_timings import (
    TurnTimings,
    merge_post_route,
    timings_for_row,
    whisper_block,
)
from domovoi.log_privacy import said
from domovoi import link_history, loud_room, overheard, room_devices, room_display, room_invites, room_sound, stt_denoise
from domovoi import mic_state, turn_history, turn_watchdog, wake_claims, wake_default
from domovoi.turn_watchdog import (
    STAGE_IDENTIFY,
    STAGE_REPLY,
    STAGE_SECOND_HEARING,
    STAGE_STT,
    STAGE_STT_SLOT,
    TurnStalled,
)

log = logging.getLogger(__name__)

# CORE-3 — per-source budget for approval requests. Parking a room name is
# the one unauthenticated write a stranger on the LAN can still cause, and
# the approvals list is a surface a person reads: without a ceiling, one
# address can fill it with invented rooms and bury the device someone is
# actually standing next to. Twenty in ten minutes is far more than a
# satellite retrying its own connect needs (it backs off between tries)
# and far less than a sweep wants. In memory, like the login backoff.
APPROVAL_HELLO_MAX_PER_WINDOW = 20
APPROVAL_HELLO_WINDOW_SEC = 600.0
APPROVAL_HELLO_LIMITER = SlidingWindowLimiter(
    max_per_window=APPROVAL_HELLO_MAX_PER_WINDOW,
    window_sec=APPROVAL_HELLO_WINDOW_SEC,
)
# 1.4.0 — a device that PROVES approvals (satellite/pairing_proof.py) comes
# back every ten seconds while it waits, because the code typed on the
# dashboard is checked on its next visit, not at the click. Its visits
# refresh its OWN request — they add no room name to the list — so they
# spend this budget, per source, instead of the one above: a new name still
# costs what it always did.
APPROVAL_REFRESH_MAX_PER_WINDOW = 90
APPROVAL_REFRESH_LIMITER = SlidingWindowLimiter(
    max_per_window=APPROVAL_REFRESH_MAX_PER_WINDOW,
    window_sec=APPROVAL_HELLO_WINDOW_SEC,
)
# How long the core waits for the device's `approval_confirm` after sending
# its `approval_challenge`. The device's side is a few modular
# exponentiations — about a second on a Pi Zero 2 W.
APPROVAL_CONFIRM_TIMEOUT_SEC = 20.0

# CORE-22 — how long the first device to park a room name holds it against
# a DIFFERENT device. Inside the window a second device is refused as a
# conflict (the row on the dashboard keeps describing the device that made
# it); after it, a different device's request REPLACES the row, token hash
# and code together, so a request nobody can approve — a LAN host parking
# "kitchen" with a code no person will ever be told — cannot hold the name
# for good. The replacement carries the new device's own code, so the
# operator, who types the code the device in the room is saying, can only
# ever approve that device. Three minutes is long enough to read a code off
# a satellite and type it, short enough that the real device, which keeps
# retrying, gets its turn back quickly.
APPROVAL_TAKEOVER_SEC = 180.0

# The largest first frame read as a hello, before anything about the
# device is known. A real hello is a few KiB (its prev_health record is
# bounded at 16 KiB on the device); anything bigger is closed unread.
HELLO_MAX_CHARS = 64 * 1024

# The setup portal minted FOUR digits until SAT-5 (2026-09-22), and a
# satellite keeps the code it was given in ~/.domovoi/approval_code for
# good, sending it in every hello. A unit onboarded before then still
# brings four, and must still be able to park and be approved by them
# (the dashboard's approval card takes four or more digits for the same
# reason) — after a pairing reset, say.
LEGACY_APPROVAL_CODE_DIGITS = 4


def _clean_support_key(value: Any) -> str | None:
    """A support key in canonical form (domovoi/support_sessions.py), or
    None."""
    from domovoi import support_sessions

    return support_sessions.clean_key(value)


def _hello_support_key(ctrl: dict[str, Any]) -> str | None:
    """The support key a hello presents (canonical), or None."""
    return _clean_support_key(ctrl.get("support_key"))


def _is_approval_code(code: str) -> bool:
    """:data:`APPROVAL_CODE_DIGITS` ASCII digits, or the
    :data:`LEGACY_APPROVAL_CODE_DIGITS` an older satellite still carries:
    the shapes a Domovoi satellite has ever been given, and that a person
    can read off the device and type (``str.isdigit`` alone would also
    take superscripts and other scripts' digits)."""
    return (
        len(code) in (APPROVAL_CODE_DIGITS, LEGACY_APPROVAL_CODE_DIGITS)
        and code.isascii()
        and code.isdigit()
    )


# Set once when the pairing check hits a missing satellite_pairings table
# (V002 not applied yet) so we log an actionable hint ONCE instead of on
# every hello. Reset only by a process restart.
_pairing_table_warned = False

# In-flight post-route timing writes (StreamSession._finish_turn_timings).
# Each runs outside its turn's task so a barge-in can't cancel it; held
# here until done, because the event loop keeps only weak references.
_TIMING_WRITES: set[asyncio.Task[None]] = set()
# How long a closing session waits for the writes it started (its turn's
# history, timings, recording) before it lets go of them. A turn cancelled
# by the close starts its own history write as it unwinds (INTERRUPTED),
# after the close began: without the wait, a loop that ends with the
# session (a stopping core, a test's loop) closed under a write that was
# between its UPDATE and its COMMIT. Nothing is cancelled here; the core's
# stop cancels what is still running (drain_writes, lifespan teardown).
SESSION_CLOSE_WRITES_SEC = 3.0
# What a cancelled write gets to roll back and let go of its connection.
WRITE_CANCEL_GRACE_SEC = 1.0


async def drain_writes(
    tasks: Iterable[asyncio.Task[Any]] | None = None,
    *,
    timeout: float,
    cancel: bool = True,
) -> int:
    """Wait up to ``timeout`` for this loop's held writes (``tasks``, or
    every one in _TIMING_WRITES) to finish; with ``cancel``, cancel what is
    left and give it WRITE_CANCEL_GRACE_SEC to roll back. Returns how many
    were still running at the deadline. A write cancelled this way rolls
    back (db.session.session_scope), so a stopping core never closes its
    loop under a half-written transaction that holds row locks."""
    loop = asyncio.get_running_loop()
    pending = {
        t for t in (_TIMING_WRITES if tasks is None else tasks)
        if not t.done() and t.get_loop() is loop and t is not asyncio.current_task()
    }
    if not pending:
        return 0
    _, late = await asyncio.wait(pending, timeout=max(0.0, timeout))
    if late and cancel:
        for t in late:
            t.cancel()
        await asyncio.wait(late, timeout=WRITE_CANCEL_GRACE_SEC)
    return len(late)


# How often a turn still being worked out says so to its satellite (the
# `working` frame; StreamSession._start_working_beat).
WORKING_EVERY_SEC = 30.0

# The reply guarantee: every `response_start` is followed by exactly one
# `response_end`, however the reply ends. While a response is open the
# device is sent `reply_beat` this often, so a device can tell a reply
# that is still coming (a slow model after "One moment.") from one that
# will never finish: `ready.reply_beat_sec` says so, and a device closes a
# reply itself after about three beats of nothing.
REPLY_BEAT_SEC = 8.0


def reply_stall_sec() -> float:
    """How long an open response may go with no audio before the server
    ends it itself: the longest a turn may legitimately take once routing
    has started (a cold model load and two model calls)."""
    return turn_watchdog.routing_cap()
# Same for opted-in rooms' command recordings (StreamSession._keep_capture).
_CAPTURE_WRITES: set[asyncio.Task[str | None]] = set()
#: Paused music waiting for another device's turn to be over.
_MUSIC_WAITS: set[asyncio.Task[None]] = set()
# Same for the music restart that follows an announcement
# (StreamSession._restart_music_after_announce): it runs after `announce`
# has returned, so a broadcast loop never waits on a room's stream.
_ANNOUNCE_MUSIC_RESTARTS: set[asyncio.Task[None]] = set()
# What such a restart gets on top of MUSIC_STREAM_READY_TIMEOUT_SEC (the
# stream wait's own limit) for sending the frame and arming the handshake.
_ANNOUNCE_MUSIC_RESTART_MARGIN_SEC = 2.0
# How often such a restart looks again while another announcement is on its
# way to the room, and how long past TIMER_ANNOUNCE_MAX_WAIT_SEC (a queued
# timer delivery's own cap) it keeps waiting.
_ANNOUNCE_MUSIC_QUEUE_POLL_SEC = 0.1
_ANNOUNCE_MUSIC_QUEUE_MARGIN_SEC = 30.0
# Same for a room's held music_start (StreamSession.hold_music_start): the
# session forgets it the moment anything supersedes it, its own send
# included, while it may still be running.
_MUSIC_HOLDS: set[asyncio.Task[None]] = set()


def _is_missing_pairing_table(exc: Exception) -> bool:
    """True when ``exc`` is 'relation satellite_pairings does not exist' — the
    signature of a not-yet-applied migration, worth a distinct one-time hint
    rather than a per-connect warning flood."""
    orig = getattr(exc, "orig", None)
    if type(orig).__name__ == "UndefinedTableError":
        return "satellite_pairings" in str(orig)
    text = str(exc).lower()
    return "satellite_pairings" in text and "does not exist" in text


# Same one-time-hint latch for the V003 satellites inventory table.
_satellites_table_warned = False


def _is_missing_satellites_table(exc: Exception) -> bool:
    """True when ``exc`` is 'relation satellites does not exist' (V003 not
    applied yet) — one actionable hint, not a per-hello warning flood."""
    orig = getattr(exc, "orig", None)
    if type(orig).__name__ == "UndefinedTableError":
        return "satellites" in str(orig)
    text = str(exc).lower()
    return "satellites" in text and "does not exist" in text


def _signal_dbm(value: Any) -> float | int | None:
    """A received-signal reading from a satellite: a number between -120
    and 0 dBm, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or not -120 <= value <= 0:
        return None
    return value


def _wifi_mode(value: Any) -> str | None:
    """``managed`` / ``ap`` (or another short `iw` type) from a satellite."""
    if not isinstance(value, str) or not value:
        return None
    return value.strip().lower()[:16] or None


_HOST_LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def advertised_server_names() -> list[str]:
    """The names a satellite may find this server by, best first: the
    network name Domovoi holds now (``domovoi2.local``,
    domovoi/lan_name/), then ``<hostname>.local`` — the mDNS name avahi
    publishes for this host — when the host name is a usable single label
    (an FQDN's first label otherwise; left out for ``localhost`` or an
    address). A satellite resolves each one and still checks the server's
    key at the address it reached."""
    out: list[str] = []
    try:
        from domovoi.lan_name.service import claimed_name

        claimed = claimed_name()
    except Exception:  # noqa: BLE001 - a name never breaks a satellite's hello
        claimed = None
    if claimed:
        out.append(claimed)
    try:
        host = socket.gethostname().strip().rstrip(".").lower()
    except OSError:
        return out
    first = host.split(".", 1)[0]
    if not first or first in ("localhost", "localhost-localdomain") or not _HOST_LABEL.match(first):
        return out
    if f"{first}.local" not in out:
        out.append(f"{first}.local")
    return out


PROTOCOL_VERSION = "0.1"
PCM_INPUT_SAMPLE_RATE = 16_000  # Whisper requirement; clients must send at this rate

# A timer or reminder said over a live call (`_announce_into_call`): sent in
# chunks this long, at most this far ahead of real time, and the call stays
# muted this much longer than the audio (the speaker's own buffer).
CALL_ALARM_CHUNK_MS = 40
CALL_ALARM_LEAD_SEC = 0.12
#: How long the last frames of a quiet stream a call stopped are thrown
#: away, should its `quiet_end` not come.
CALL_DROPPED_STREAM_SEC = 5.0
#: And the longest a capture a call dropped is swallowed.
CALL_DROPPED_CAPTURE_SEC = 35.0
#: After a stall, how long the rest of a dropped sentence is thrown away once
#: audio comes again (its `utterance_end` ends this sooner).
CALL_STALL_TAIL_SEC = 2.0
#: A wake given up while another device of the room is busy: how often the
#: paused music looks whether it may come back, and when it does regardless.
MUSIC_WAIT_POLL_SEC = 0.5
MUSIC_WAIT_MAX_SEC = 45.0
CALL_ALARM_TAIL_SEC = 0.5

# `make_way_for_alarm`: how long a reply gets to stop when told to, and how
# long afterwards a wake-word recording does not hold the line back.
ALARM_CANCEL_WAIT_SEC = 2.0
ALARM_OVER_RECORDING_SEC = 15.0
# One sentence of an announcement gets this long to synthesize (Piper has
# no limit of its own); past it the announcement failed for TTS, not for
# the satellite.
ANNOUNCE_SYNTH_TIMEOUT_SEC = 30.0
# Said after the timer or reminder that took the place of a command.
ALARM_LOST_COMMAND_LINE = "I didn't hear your request. Please say it again."
# That line is dropped if the alarm hasn't got through this long after.
ALARM_LOST_LINE_KEEP_SEC = 120.0
# In a call, the dropped capture's microphone stays off the far end until the
# satellite says the capture ended; never longer than this.
ALARM_DROPPED_MUTE_SEC = 30.0
# How long after a wake-word recording's last clip the satellite is asked
# for the ones a timer spoiled (its clip loop ends 0.6 s after that clip).
WAKE_REASK_DELAY_SEC = 1.5

#: How long a line about a call waits for a room that is busy.
CALL_LINE_WAIT_SEC = 20.0
#: A call-log write given up on is left to finish this long (its row is
#: then finished) before it is cancelled.
CALL_ROW_ORPHAN_SEC = 60.0
#: The longest another satellite's wake acknowledgement (greeting or chime,
#: then its mic tail) keeps a call's microphone from being relayed, when its
#: capture never opens. The satellite may take 3 s to stop its music and
#: caps the greeting at 4 s.
WAKE_ACK_HOLD_SEC = 9.0
#: The most one satellite's wake claims may keep a call's microphone quiet,
#: in any window this long: past it, its claims no longer do.
WAKE_ACK_BUDGET_SEC = 60.0
WAKE_ACK_WINDOW_SEC = 600.0
#: Announcements held for a room whose speaker is on a call: how many, how
#: long they stay worth saying, and how often the room is looked at. What
#: people said to announce and the server's own notices are counted apart,
#: so a notice never pushes a person's line out.
HELD_ANNOUNCE_MAX = 5
HELD_NOTICE_MAX = 3
HELD_ANNOUNCE_MAX_SEC = 30 * 60.0
HELD_ANNOUNCE_POLL_SEC = 0.5
HELD_ANNOUNCE_RETRY_SEC = 3.0
#: A held line a timer cut off with less than this much of it (past the
#: chime) played is said again after the timer, at most HELD_REPEAT_MAX
#: times. Never one that was played nearly whole.
HELD_BARELY_HEARD_SEC = 2.0
HELD_REPEAT_MAX = 2
DEFAULT_AUDIO_CHUNK_BYTES = 16 * 1024
MAX_UTTERANCE_BYTES = 60 * PCM_INPUT_SAMPLE_RATE * 2  # 60s of int16 PCM

# What this server understands beyond protocol 0.1, listed in `ready`. A
# satellite sends a new message type only when it is listed here (see the
# `ready` entry in the module docstring for why).
CORE_FEATURES: tuple[str, ...] = (
    "speech_pause", "end_capture", "music_failed",
    # 2026-10-09: the satellite's minute-by-minute health sample, and its
    # log lines pushed to the retained per-room log (domovoi/satellite_health.py).
    "health", "log_push",
    # The satellite's own problems, red lights the house can't see
    # (satellite/problem_ring.py, domovoi/link_history.py).
    "problem_report",
)
# Listed in `ready` only for a session whose hello proved its room with the
# pairing token (`token_authenticated`): these two write to the database and
# to disk for the room. A tokenless session (strict pairing off, or the
# lenient fallback) is never told about them, so a current satellite there
# neither sends them nor lets go of its `prev_health` record; and the
# handlers drop them from such a session regardless.
AUTHENTICATED_FEATURES: frozenset[str] = frozenset({"health", "log_push", "problem_report"})

# A drop-in leg whose satellite declared `dropin_ready` (hello key, see
# domovoi/satellite_abilities.py) finishes the reply it is still playing
# ("Dropping in on the kitchen.") before it opens the call, and says so with
# `dropin_ready`; until then nothing of the call is sent to it (the start
# chime, the peer's relay audio). The satellite gives up waiting on its own
# playback after 8 s; this is the core's backstop for a `dropin_ready` that
# never comes (2026-11-12: the call's audio used to cut the announcement off).
DROPIN_READY_WAIT_SEC = 10.0

# The hello boards of the Python satellite (satellite/client.py): a Pi names
# none, a spare PC names its kind. Only these get the silent response that
# ends a reply's wait during a call (StreamSession._needs_reply_release).
PY_SATELLITE_BOARDS: frozenset[str | None] = frozenset({None, "linux_pc", "windows_pc"})
# Phones in room mode (android_room, ios_room): they may end a capture with
# no utterance_end at all (muted mid-command). See _quiet_capture_over_sec.
ROOM_PHONE_BOARDS: frozenset[str] = frozenset({"android_room", "ios_room"})
# In a call, audio coming again after a capture's audio stopped this long is
# the call's, and the capture is over — for a device that always ends its
# captures with utterance_end (a gap shorter than this is the link).
QUIET_CAPTURE_OVER_SEC = 6.0
# After a device cancels or mutes a capture, frames it had already queued can
# still arrive; in a call they would fall through to the relay and be heard in
# the other room. That much of its audio is dropped: 0.3 s (ten 30 ms frames)
# of 16 kHz mono 16-bit. Counted in audio, not wall time, so a stalled link
# can't outlast it, and each cancel costs at most this much call audio (plus
# the rest of the frame that crosses the line).
CANCELLED_TAIL_BYTES = 9600

# When a room can take an out-of-turn announcement (a timer or reminder
# going off elsewhere, domovoi/timer_delivery.py): StreamSession.
# announce_block. A capture whose last audio frame is older than this is
# over — a follow-up capture that times out with no speech sends
# utterance_start but never utterance_end.
ANNOUNCE_CAPTURE_FRESH_SEC = 1.5
# Just connected: give the satellite a moment to settle after `ready`.
ANNOUNCE_CONNECTING_SEC = 3.0
# The last reply asked a question (expect_followup): hold this long past
# the estimated end of its playback for the answer to start.
ANNOUNCE_FOLLOWUP_HOLD_SEC = 9.0
# A beat after any playback ends before the next announcement starts.
ANNOUNCE_SETTLE_SEC = 1.0

# A reply that changes something once it has been said (TURN-18, F-V019:
# a `pi_action`, the music it starts, an intercom, a drop-in, chat mode)
# ends its turn only once its audio has played, by the estimate
# (`_playout_until`) plus this much: the satellite's playback prebuffer
# (`[playback] tts_prebuffer_sec`, 0.5 s), the barge-in's own detection
# (`[barge_in] min_speech_ms`, 250 ms) and the network. A barge-in in that
# wait cancels the turn like one mid-reply, so the change never happens.
# A short reply used to be all on the socket, its response_end and
# pi_action with it, before the satellite had played its first word.
REPLY_EFFECT_GRACE_SEC = 1.0
# ...never longer than this, whatever the estimate says.
REPLY_EFFECT_HOLD_MAX_SEC = 30.0
# A reply shorter than the satellite's prebuffer does not start playing
# until its response_end arrives: holding that would hold the reply.
REPLY_EFFECT_MIN_AUDIO_SEC = 0.6
# A barge-in this soon after a turn that started music ended (the reply's
# audio outlived the estimate) still undoes that start.
LATE_BARGE_MUSIC_SEC = 3.0


@dataclass
class _TurnMusicStart:
    """A voice turn's music start, kept for a barge-in that lands while it
    is being sent or just after the turn (`_undo_late_music_start`).
    ``handshake`` is the room's music_ready entry the turn expects to find:
    while ``sending``, the one that was there before it armed its own;
    after, its own. ``audio_mark``: the room's `_audio_sent_sec` then — a
    newer reply or announcement since means a barge-in is over that."""

    url: str
    handshake: Any
    sending: bool
    at: float
    audio_mark: float


def _music_start_undoable(response: Any, had_resume: bool) -> bool:
    """Whether a barge-in over this turn's reply undoes its music start
    (TURN-18): a start the turn sends (not one held for a follow-up
    question), and one that REPLACED the room's queue — or one in a room
    that had nothing to resume before the turn. Next, previous and resume
    carry on the queue the person already had; undoing them would lose
    the room's music."""
    if response is None or getattr(response, "music_action", None) != "start":
        return False
    if not getattr(response, "music_stream_url", None):
        return False
    if getattr(response, "expect_followup", False) or getattr(response, "dropin_action", None):
        return False
    return bool(getattr(response, "replaced_queue", False)) or not had_resume


def forget_room_wake_state(app: Any, room_id: str, *, keep_word: bool) -> None:
    """Drop a room's in-memory wake facts from its devices' hellos
    (TURN-23): the words they run (`satellite_wake_words`) and how many
    they can (`satellite_wake_max`) once nobody speaks for the room, and
    with ``keep_word`` False the room's last known word too
    (`satellite_wake_word`, kept past a disconnect) — when the room itself
    is deleted."""
    state = getattr(app, "state", None)
    names = ["satellite_wake_words", "satellite_wake_max", "satellite_wake_holders"]
    if not keep_word:
        names.append("satellite_wake_word")
    for name in names:
        table = getattr(state, name, None)
        if isinstance(table, dict):
            table.pop(room_id, None)


def _reply_effects(response: Any) -> list[str]:
    """What a voice turn's reply changes once it has been said, each skipped
    when the turn was interrupted: the `pi_action` the satellite runs after
    playback, the music it starts, the intercom to other rooms, the drop-in,
    the chat mode's open mic. A music stop is not one — a stop stands even
    when talked over."""
    if response is None:
        return []
    kinds: list[str] = []
    if getattr(response, "pi_action", None):
        kinds.append("pi_action")
    if (
        getattr(response, "music_action", None) == "start"
        and getattr(response, "music_stream_url", None)
        # Held for a follow-up question: no music_start goes this turn.
        and not getattr(response, "expect_followup", False)
    ):
        kinds.append("music_start")
    if getattr(response, "announce_to_rooms", None) and getattr(response, "announce_text", None):
        kinds.append("intercom")
    if getattr(response, "dropin_action", None):
        kinds.append("dropin")
    if getattr(response, "matched_handler", None) == "chat_mode":
        kinds.append("chat_start")
    return kinds

# A music_start a room cannot take yet is HELD, not dropped, and sent once
# the room is free (StreamSession.hold_music_start, music_block): a capture
# is open, a turn is being answered, a question's follow-up window is open
# (the reply asked something and the satellite is listening for the answer
# without a wake word), an announcement is on its way, or the room is in a
# call, chat mode or a wake-word recording. mpg123 started under an open
# capture is heard by it as continuous speech, so the capture runs to
# `max_record_seconds` and the lyrics get answered (dining room,
# 2026-09-30). Checked this often...
MUSIC_HOLD_POLL_SEC = 0.25
# ...and given up on after this long: a room busy for ten minutes (a long
# chat, a wake-word recording session) has moved on, and its next turn
# auto-resumes the music anyway.
MUSIC_HOLD_MAX_SEC = 600.0

# The turns a server may end early: a command after the wake word, or the
# answer to a question it just asked. Never a chat turn (Letta, long
# replies), a barge-in, or anything else.
EARLY_COMMIT_TRIGGERS = frozenset({"wake_word", "followup"})

_WAKE_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


def _shown_mac(raw: object) -> str | None:
    """A first hello's ``mac`` as the approval card may show it: a hardware
    address, else nothing. The device has proved nothing yet."""
    if isinstance(raw, str) and re.fullmatch(r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}", raw):
        return raw
    return None


def _shown_sat_type(raw: object) -> str:
    """A first hello's ``sat_type`` as the card may show it: one of the two
    there are."""
    return raw if raw in ("voice", "video") else "voice"


def _clean_wake_slug(raw: object) -> str | None:
    """A hello's ``wake_word``: an openWakeWord model stem ("hey_jarvis", a
    trained word's slug), or None for anything else (absent, not a string,
    not slug-shaped)."""
    if isinstance(raw, str) and _WAKE_SLUG_RE.match(raw.strip()):
        return raw.strip()
    return None


# A hello's ``synced_sha``: the version label the device recorded after its
# last code sync (a short SHA, maybe "-dirty"; older labels have a version
# and a SHA in brackets). Printable, short, one line.
_SYNCED_SHA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+()-]{0,63}\Z")


def _clean_synced_sha(raw: object) -> str | None:
    """A hello's ``synced_sha`` when it is a short version label, else None
    (absent, not a string, too long, or with characters no label has)."""
    if isinstance(raw, str) and _SYNCED_SHA_RE.match(raw.strip()):
        return raw.strip()
    return None


def _stage_code(stage: str | None) -> str:
    """Which part of a turn failed, for the link history's codes."""
    if stage in (STAGE_STT, STAGE_STT_SLOT, STAGE_SECOND_HEARING):
        return "speech"
    if stage == STAGE_IDENTIFY:
        return "voice_id"
    return "reply" if stage == STAGE_REPLY else "other"


# Speculative decodes per utterance, at most. Each is a full Whisper pass
# (faster-whisper pads every call to a 30 s window, so a partial costs what
# a whole one does), and a capture that keeps pausing and resuming — a TV,
# a long hesitant question — must not become decodes back to back. Past
# the cap the turn transcribes after `utterance_end`, as it always did.
SPECULATIVE_MAX_DECODES = 3

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")

# ─── Conversational chat mode (Feature 8) ─────────────────────────────────
# Exit phrases that END an active conversational chat (clear
# ``conversational_mode``, send a ``chat_end`` frame, speak a short goodbye).
# Matched against the lower-cased, punctuation-stripped transcript of a turn
# that arrives while the session is already in chat mode — at that point the
# router is bypassed, so this is the ONLY thing standing between "keep talking
# to Letta" and "we're done". Deliberately kept to INTENT-EXPLICIT leave phrases
# only — stop / done / end-the-chat. Courtesy + wind-down phrases ("thanks",
# "thank you", "goodbye", "bye", "that's all", "never mind") are EXCLUDED on
# purpose: they're too easily said mid-conversation without meaning to leave, and
# an accidental exit is worse than occasionally needing one more explicit "stop".
# A bare "stop"/"done" as the WHOLE turn still ends it — chat mode owns the turn,
# so there's no router collision like DropInHandler's end regex.
# Whole-turn exit phrases — short and a little ambiguous, so they only end
# the chat when they ARE the whole turn (a bare "stop"/"done" said mid-
# conversation is an exit only when it's all the user said).
_CHAT_EXIT_WHOLE_RE = re.compile(
    r"^(?:let'?s )?(?:"
    r"stop(?: (?:chatting|talking|the chat))?"
    r"|(?:i'?m |we'?re )?(?:all )?done(?: (?:chatting|talking|now))?"
    r")$"
)
# Explicit multi-word exit COMMANDS — unambiguous enough to honor even when
# tacked onto the end of a sentence ("take care and have a great day, end
# the chat"), so these are SEARCHED anywhere in the turn, not anchored. This
# was the #1 reason a user couldn't leave chat mode: they kept appending
# "end the chat" to a goodbye and the old whole-turn-anchored regex never
# matched it — only a bare "stop" got them out. "talking"/"stop" stay out of
# the anywhere-search set (too easy to say mid-conversation, e.g. "stop
# talking about that"); they remain whole-turn-only above.
_CHAT_EXIT_COMMAND_RE = re.compile(
    r"\b(?:"
    r"(?:let'?s )?(?:end|exit|quit|leave) (?:the )?(?:chat|conversation)"
    r"|(?:exit|quit|leave) chat(?: mode)?"
    r"|end (?:the )?chat(?: mode)?"
    r")\b"
)


def _is_chat_exit(transcript: str) -> bool:
    """True if a chat-mode turn's transcript asks to leave chat mode.
    Normalizes the way the router does (lower-case, strip trailing
    punctuation) so the regex sees the same shape regardless of how the
    caller passes the transcript. A whole-turn short phrase ("stop", "done")
    OR an explicit exit command anywhere in the turn ("…, end the chat")
    counts."""
    norm = transcript.lower().strip().rstrip(".,!?")
    return bool(
        _CHAT_EXIT_WHOLE_RE.match(norm) or _CHAT_EXIT_COMMAND_RE.search(norm)
    )


def _utc_iso() -> str:
    """Now, UTC, to the second (a wake clip's take / recorded time)."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class WakeRecordingState:
    """Live state of an in-progress wake-word clip-recording session
    (Feature 5). Set on a :class:`StreamSession` while the server is
    collecting positive clips from this satellite; ``None`` otherwise.

    While set, each ``utterance_end`` writes the buffered PCM as one
    ``clip_NNN.wav`` under ``<wake_clips_dir>/<slug>/`` and bumps the
    wake word's ``clip_count`` — STT / routing are skipped entirely (the
    Pi is feeding training audio, not commands). ``slug`` is the
    load-bearing identifier the whole feature keys off of (= the served
    ``<slug>.onnx`` stem and the Pi's effective wake word)."""

    wake_word_id: int
    slug: str
    clip_seconds: float
    target_count: int
    clips_written: int = 0
    # The clips of the request now running that arrived, and how many of
    # them a timer spoiled (they are asked for again, `_count_clip`).
    # ``batch`` 0: the first request, of `target_count`.
    batch: int = 0
    clips_in: int = 0
    clips_spoiled: int = 0
    # Takes APPEND (2026-11): the number the next clip is written under.
    # 0 = work it out from the folder at the first clip
    # (wake_clip_quality.next_clip_number: after the highest clip there).
    next_index: int = 0
    # When this take was started, kept in each clip's sidecar.
    take_started_at: str | None = None


# ADD-2. How much more than the requested ``max_bytes`` a satellite's
# answer may come to before the pull is abandoned. The Pi is asked for at
# most N bytes of log; what comes back is that text inside JSON frames,
# so it is legitimately somewhat larger — escaping, and the tail of a
# chunk that straddled the boundary. Twice the ask plus 64 KiB covers a
# worst case of every character escaping to six; anything beyond it is
# not an answer to the question that was asked.
LOG_REASSEMBLY_SLACK = 2.0
LOG_REASSEMBLY_FLOOR = 64 * 1024


@dataclass
class _LogRequest:
    """One in-flight `get_logs` → `logs_chunk`… exchange.

    This is the ONLY request/response pair in an otherwise one-way
    protocol, so the correlation id, reassembly buffer and expected
    sequence live here rather than in a general mechanism with a single
    caller. ``future`` resolves on the chunk marked ``final``, or takes an
    exception if the satellite disconnects, misorders the series, or
    sends more than ``max_chars`` in total.

    ``max_chars`` is the point of the cap: the core asks for at most
    ``max_bytes`` of log, and until this existed nothing enforced that on
    the way back — a session could answer a single pull with frames for
    as long as the timeout allowed, straight into core memory.
    """

    future: "asyncio.Future[dict[str, Any]]"
    max_chars: int = 0
    chunks: list[str] = field(default_factory=list)
    next_seq: int = 0
    total_chars: int = 0

    def accept(self, data: str) -> bool:
        """Take one chunk, or refuse the whole request. Refusing stops
        the accumulation as well as failing the future — the buffer is
        dropped, not kept around holding what arrived so far."""
        if self.max_chars and self.total_chars + len(data) > self.max_chars:
            self.chunks.clear()
            self.future.set_exception(RuntimeError(
                f"satellite log exceeded the {self.max_chars}-character cap "
                f"for this request"
            ))
            return False
        self.total_chars += len(data)
        self.chunks.append(data)
        return True


def _silent_music_rooms(app: Any) -> set[str]:
    """The rooms whose satellite said its music is not playing
    (`music_failed`) and has not said otherwise since (`music_ready`)."""
    rooms = getattr(app.state, "music_satellite_silent", None)
    if rooms is None:
        rooms = set()
        app.state.music_satellite_silent = rooms
    return rooms


def satellite_music_silent(app: Any, room_id: str) -> bool:
    """Whether this room's satellite reported its music not playing (a
    `music_failed` for what the room is meant to play) and no `music_ready`
    or music_stop has come since. The room's MPD state can't say it: the
    dashboard reads MPD, and MPD may be playing to nobody. A "play" in
    such a room sends music_start again (handlers/music.py `_simple_ack`)
    instead of only resuming MPD, which would change nothing there."""
    if app is None:
        return False
    return room_id in _silent_music_rooms(app)


def _sent_music_urls(app: Any) -> dict[str, str]:
    """Per room, the stream URL its last music_start carried."""
    sent = getattr(app.state, "music_sent_url", None)
    if sent is None:
        sent = {}
        app.state.music_sent_url = sent
    return sent


def note_satellite_music_silent(app: Any, room_id: str, silent: bool) -> None:
    if app is None:
        return
    rooms = _silent_music_rooms(app)
    if silent:
        rooms.add(room_id)
    else:
        rooms.discard(room_id)


async def _resume_mpd_for_room(room_id: str) -> None:
    """Best-effort `mpd.resume()` for a room. No-op when MPD isn't reachable.

    `resume()` is a no-op when MPD is already playing, so this is safe
    to call from both the music_ready ack path and the fallback timer
    even when they race (only one will win the pending-entry pop).
    """
    from domovoi.clients.mpd import get_mpd_client_for

    try:
        mpd = get_mpd_client_for(room_id)
        await mpd.resume()
    except Exception as e:
        log.warning("music handshake: resume failed for room=%s: %s", room_id, e)


async def schedule_music_resume_fallback(app: Any, room_id: str, url: str) -> None:
    """Register a pending music_ready entry + start the fallback timer.

    Cancels any existing pending entry for this room first so a back-to-
    back "play X, play Y" sequence doesn't leave two timers racing.

    The fallback fires after `settings.music_prepare_fallback_sec` and
    calls `mpd.resume()` — unless a person paused the room's music
    (domovoi/music_pause.py), which neither it nor `consume_music_ready`
    undoes. Covers:
      * old satellites that don't speak the `music_ready` frame,
      * a Pi that drops WiFi between music_start and music_ready,
      * the admin path emitting music_start with no Pi connected
        (resumable_music still records the URL for a later reconnect,
        but MPD shouldn't sit paused indefinitely on the assumption
        that someone eventually shows up to consume it).
    """
    pending: dict[str, dict[str, Any]] = app.state.pending_music_start
    existing = pending.get(room_id)
    if existing is not None:
        prior_task = existing.get("task")
        if prior_task is not None and not prior_task.done():
            prior_task.cancel()

    async def _fallback_resume() -> None:
        try:
            await asyncio.sleep(settings.music_prepare_fallback_sec)
        except asyncio.CancelledError:
            # music_ready arrived in time and cancelled us. Clean exit.
            raise
        if paused_by_person(app, room_id):
            log.info(
                "music handshake: no music_ready from room=%s within %.1fs; "
                "its music was paused by a person, leaving MPD paused",
                room_id, settings.music_prepare_fallback_sec,
            )
            cur = pending.get(room_id)
            if cur is not None and cur.get("task") is asyncio.current_task():
                pending.pop(room_id, None)
            return
        log.info(
            "music handshake: no music_ready from room=%s within %.1fs; "
            "resuming MPD as fallback",
            room_id, settings.music_prepare_fallback_sec,
        )
        try:
            await _resume_mpd_for_room(room_id)
        finally:
            cur = pending.get(room_id)
            if cur is not None and cur.get("task") is asyncio.current_task():
                pending.pop(room_id, None)

    task = asyncio.create_task(
        _fallback_resume(), name=f"music-fallback-{room_id}"
    )
    pending[room_id] = {"url": url, "task": task}


def _dialed_host(session: Any) -> str | None:
    """The address the satellite dialed to reach this server: its Host
    header, else this end of the socket. None when unknown (tests' fake
    sessions)."""
    ws = getattr(session, "ws", None)
    try:
        host = ws.url.hostname if ws is not None else None
    except Exception:  # noqa: BLE001 — no scope, no Host: fall back
        host = None
    if not host:
        server = (getattr(ws, "scope", None) or {}).get("server") if ws is not None else None
        host = server[0] if server else None
    return host or None


def _plain_players(app: Any) -> dict[str, Any]:
    """room id -> the satellite last sent the room's plain music_start (none
    while the room's music is on the synced playout)."""
    players = getattr(app.state, "plain_players", None)
    if players is None:
        players = app.state.plain_players = {}
    return players


async def send_music_start(
    app: Any,
    session: Any,
    room_id: str,
    url: str,
    *,
    still_wanted: Callable[[], bool] | None = None,
) -> bool:
    """Tell a satellite to start streaming ``url``: the ONE way every
    music_start leaves the core (a voice turn's start, the auto-resume after
    a turn, an intercom tail, a drop-in restore, every admin/dashboard cast).

    Three steps, in this order:

    1. Make sure the room's stream is serving (``ensure_stream_serving``).
       The satellite's mpg123 connects the moment the frame arrives and gives
       up at once on a refused port, and a room whose MPD has not played
       since its daemon started has no stream open after a paused prepare —
       office, 2026-09-30: the first cast after the daemons restarted played
       to nobody. One local request when the stream is already up; bounded
       by ``music_stream_ready_timeout_sec`` otherwise. Never blocks the
       frame: the satellite retries, and the fallback below resumes MPD.
    2. Send the frame.
    3. Arm the music_ready handshake (``schedule_music_resume_fallback``).

    ``still_wanted``, for a caller whose start can outlive the moment it was
    decided (the restart after an announcement runs on its own): asked after
    the stream wait, with nothing awaited between it and the send, and a
    False sends nothing and arms nothing. Returns whether the frame went.

    This sends; it does not decide whether the room can take the frame now.
    Everything but a turn's own start at the end of its reply goes through
    `StreamSession.start_music` / `hold_music_start`, which hold a start
    while the room is listening, answering or asking (`music_block`).
    """
    from domovoi.clients.mpd import ensure_stream_serving

    try:
        await ensure_stream_serving(room_id, url)
    except Exception as e:  # noqa: BLE001 — a check must never cost the start
        log.warning("music stream: readiness check failed for room=%s: %s", room_id, e)
    if still_wanted is not None and not still_wanted():
        log.info(
            "music stream: room=%s moved on while its stream was readied; "
            "no music_start", room_id,
        )
        return False
    # 1.5.0: a room whose device plays room audio gets its music on the
    # synced playout, every speaker at once (domovoi/room_sound.py); the
    # frame below is for devices that can't.
    if await room_sound.start_music(app, session, room_id, url):
        _sent_music_urls(app)[room_id] = url
        _plain_players(app).pop(room_id, None)
        for dev in room_sound.unsynced_music_devices(app, room_id):
            peer_url = lan_address.stream_url_for_peer(url, _dialed_host(dev))
            await dev._safe_send_text({"type": "music_start", "stream_url": peer_url})
        return True
    url = lan_address.stream_url_for_peer(url, _dialed_host(session))
    await session._safe_send_text({"type": "music_start", "stream_url": url})
    session.plain_music_url = url
    _plain_players(app)[room_id] = session
    _sent_music_urls(app)[room_id] = url
    await schedule_music_resume_fallback(app, room_id, url)
    return True


async def consume_music_failed(
    app: Any, room_id: str, ctrl: dict[str, Any], *, proved: bool = False,
) -> None:
    """Handle a ``music_failed`` frame: the satellite could not play the
    stream, or dropped a start before it played (a wake word or a reply
    stopped it while it waited, or the speaker never came free), and has
    stopped trying (its music LEDs are off again).

    Without it the core cannot tell a playing room from a silent one: the
    music_ready fallback unpauses MPD five seconds after a music_start, so
    the room plays on to nobody and the dashboard reads "playing". So MPD
    is paused — which also keeps the place in the song for the next start
    (a turn's auto-resume re-sends music_start from ``resumable_music``,
    which is left alone) — and the room is marked silent, so a "play" there
    sends music_start again (`satellite_music_silent`).

    Whose failure it is:

    * A pending handshake for THIS stream: the start that failed is the
      pending one (2026-11-22, office: an mpg123 that gives up within its
      one-second connect grace reports well inside the 5 s window). Its
      fallback is cancelled — it would only resume MPD into a silent room —
      and MPD is paused. (A report from an older start for the same stream
      that crossed a newer music_start on the wire lands here too; that
      newer start's own music_ready then resumes MPD, see
      `consume_music_ready`.)
    * A pending handshake for ANOTHER stream: a newer start is in flight,
      whose own music_ready or fallback decides. Nothing is done.
    * No handshake pending: the room's music (it played, then dropped) —
      only if the room is still meant to be playing that stream; a stopped
      room (no resumable entry) or another stream has moved on.
    """
    url = str(ctrl.get("stream_url") or "")
    reason = str(ctrl.get("reason") or "")[:300]
    attempts = ctrl.get("attempts")
    # Satellite-supplied: bounded, and quoted (%r) so a newline cannot
    # forge a journal line. A URL longer than any stream URL the core hands
    # out matches no resumable entry below either.
    from domovoi.player_relay import url_hash

    # A warning only for a device that proved its key: otherwise the words
    # are anybody's (domovoi/untrusted_text.py).
    # ``proved``: the device that SENT this showed its pairing key (not the
    # room's speaker, which may be another one).
    log.info("music: the satellite's reason: %r", reason or "?")
    log.warning(
        "music: satellite in room=%s could not play %s (%s attempt(s)): %r",
        room_id, url_hash(url) if url else "?",
        attempts if proved and isinstance(attempts, int) and not isinstance(attempts, bool)
        else "?",
        (reason or "?") if proved else "not shown: the satellite hasn't proved its key",
    )
    if not url:
        return
    pending: dict[str, dict[str, Any]] = app.state.pending_music_start
    entry = pending.get(room_id)
    resumable: dict[str, str] = app.state.resumable_music
    if entry is not None and entry.get("url") != url:
        return
    if entry is None and (
        room_id not in resumable
        # The satellite names the URL it was sent: `send_music_start` swaps
        # in the host it dialed, so `resumable_music`'s may differ.
        or url not in (resumable[room_id], _sent_music_urls(app).get(room_id))
    ):
        return
    from domovoi import music_groups

    if music_groups.share_of(room_id) is not None:
        # One room of a shared queue (a group) failing pauses nobody: the
        # player is the host's and the other rooms are listening to it.
        log.info("music: room=%s is in a shared queue; its player plays on", room_id)
        return
    if entry is not None:
        # This start's own failure: its fallback must not resume MPD.
        pending.pop(room_id, None)
        task = entry.get("task")
        if task is not None and not task.done():
            task.cancel()
        log.info(
            "music handshake: room=%s could not play the stream it was just "
            "sent; no fallback resume", room_id,
        )
        if room_id not in resumable:
            return
    note_satellite_music_silent(app, room_id, True)
    from domovoi.clients.mpd import get_mpd_client_for

    try:
        await get_mpd_client_for(room_id).pause()
        log.info("music: paused MPD for room=%s; nobody is listening to it", room_id)
    except Exception as e:  # noqa: BLE001 — best-effort, like resume
        log.warning("music: pause after music_failed failed for room=%s: %s", room_id, e)


async def consume_music_ready(app: Any, room_id: str) -> None:
    """Handle an incoming `music_ready` frame: cancel fallback, resume MPD."""
    pending: dict[str, dict[str, Any]] = app.state.pending_music_start
    was_silent = satellite_music_silent(app, room_id)
    # The satellite is playing the stream again, whatever it said before.
    note_satellite_music_silent(app, room_id, False)
    entry = pending.pop(room_id, None)
    if entry is None:
        if not was_silent or room_id not in app.state.resumable_music:
            # No prepared track waiting — either the fallback timer just
            # fired or the Pi double-sent. Either way, nothing to do.
            log.debug(
                "music handshake: music_ready from room=%s without pending entry",
                room_id,
            )
            return
        # A failure report from an older start crossed this start on the
        # wire and was taken for its own (`consume_music_failed`), which
        # paused MPD and cancelled its fallback. This start plays: resume.
        log.info(
            "music handshake: music_ready from room=%s after a reported failure; "
            "resuming MPD", room_id,
        )
    else:
        task = entry.get("task")
        if task is not None and not task.done():
            task.cancel()
    if paused_by_person(app, room_id):
        # The satellite's player is back on the (paused) stream, so a
        # person's "resume" is heard at once; until then it stays paused.
        log.info(
            "music handshake: music_ready from room=%s; its music was paused "
            "by a person, leaving MPD paused", room_id,
        )
        return
    if entry is not None:
        log.info("music handshake: music_ready from room=%s; resuming MPD", room_id)
    await _resume_mpd_for_room(room_id)


def _split_sentences(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    return [p for p in _SENTENCE_SPLIT.split(text) if p]


def _spoken_parts(text: str) -> tuple[list[str], set[int]]:
    """``text``'s sentences as :func:`_split_sentences` cuts them, paragraph
    by paragraph, and the indexes of the sentences that end a paragraph
    (not the last): after those the speech leaves a longer silence
    (``tts.PARAGRAPH_SILENCE_SEC``), so a list read out loud, such as the
    news headlines, is heard item by item."""
    from domovoi.clients.tts import split_paragraphs

    sentences: list[str] = []
    ends: set[int] = set()
    for paragraph in split_paragraphs(text):
        if sentences:
            ends.add(len(sentences) - 1)
        sentences.extend(_split_sentences(paragraph))
    return sentences, ends


def _paragraph_silence(sample_rate: int) -> bytes:
    """The gap between two paragraphs of a spoken reply, as int16 PCM."""
    from domovoi.clients.tts import PARAGRAPH_SILENCE_SEC

    return bytes(2 * int(PARAGRAPH_SILENCE_SEC * sample_rate))


def _wav_to_pcm(wav_bytes: bytes) -> tuple[bytes, int]:
    """Strip WAV header → (raw int16 PCM, sample_rate). Empty WAV → (b"", 16000)."""
    if not wav_bytes:
        return b"", PCM_INPUT_SAMPLE_RATE
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sr = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
        return pcm, sr
    except wave.Error as e:
        log.warning("malformed WAV from TTS (%d bytes): %s", len(wav_bytes), e)
        return b"", PCM_INPUT_SAMPLE_RATE


def _resample_pcm(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Linear-resample int16 mono PCM from ``src_rate`` to ``dst_rate``.

    A response announces ONE ``audio_sample_rate`` (the first sentence's) at
    ``response_start`` and the Pi plays the whole PCM stream at that rate. If
    a later sentence falls back to a different TTS engine (piper 22 kHz →
    the system voice on a Piper failure mid-response), its PCM is at a
    different native rate — played back at the announced rate it runs too
    fast/slow, garbling the tail of the response. Converting every sentence
    to the announced rate keeps playback correct without a wire-protocol /
    satellite change. Linear interpolation is inaudible for speech at these
    near-ratios; a no-op when the rates already match or the PCM is empty."""
    if src_rate == dst_rate or not pcm:
        return pcm
    import numpy as np

    samples = np.frombuffer(pcm, dtype=np.int16)
    if samples.size == 0:
        return pcm
    n_dst = max(1, int(round(samples.size * dst_rate / src_rate)))
    src_idx = np.linspace(0.0, samples.size - 1, num=n_dst)
    resampled = np.interp(src_idx, np.arange(samples.size), samples.astype(np.float32))
    return np.rint(resampled).astype(np.int16).tobytes()


# Floor below which a "wake_clip" utterance is dropped rather than written —
# guards against a zero/near-zero-frame clip (a fluke utterance_end with no
# audio) landing as a bogus positive and inflating the clip count. ~0.3 s.
_MIN_WAKE_CLIP_BYTES = int(0.3 * PCM_INPUT_SAMPLE_RATE * 2)


def _write_wav_clip(path: Path, pcm: bytes) -> None:
    """Write raw 16 kHz mono int16 PCM as a WAV file (Feature 5 wake-word
    clips). Clone of ``scripts/record_wake_word_clips.py:_save_wav`` — the
    same header (1 channel, sampwidth=2, 16000 Hz) the openWakeWord trainer
    expects of its positive set, so on-Pi and recorded-on-a-satellite clips
    are byte-format identical. The parent dir is created if missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(PCM_INPUT_SAMPLE_RATE)
        w.writeframes(pcm)


def _iter_chunks(data: bytes, size: int = DEFAULT_AUDIO_CHUNK_BYTES) -> list[bytes]:
    if not data:
        return []
    return [data[i : i + size] for i in range(0, len(data), size)]


# RMS level of a 16-bit-LE PCM frame in dBFS (full-scale = 0.0; empty or
# silent → a -120 floor). Used by the drop-in relay noise gate to skip
# forwarding near-silent frames (bounced cross-room echo / room tone); the
# speculative-transcription pause detector reads the same measure.
_pcm_dbfs = pcm_dbfs


@dataclass
class _Heard:
    """A transcription of (all or part of) a capture: Whisper's raw text,
    and the voice embedding computed from the same audio, when it was.

    Only the embedding: it is the expensive, side-effect-free part of voice
    identification (``voice_identifier.embed_voice``). The matching touches
    ``last_seen`` and the drift counter, so it runs once, in the turn —
    never on a copy the turn may throw away.

    A speculative copy's embedding is computed AFTER its decode, never
    beside it (the two share the CPU, and the transcript is what the early
    commit and the turn wait on): ``embed_task`` is still running when the
    transcript is handed over, and the turn awaits it just before voice
    identification (:meth:`StreamSession._copy_embedding`)."""

    text: str
    stt_ms: int
    whisper: dict[str, Any] | None
    # False: nothing was embedded from this audio; the turn embeds it.
    embedded: bool = False
    embedding: Any = None
    # The copy's embedding, still being computed: resolves to the
    # (embedded, embedding) pair above.
    embed_task: asyncio.Task[tuple[bool, Any]] | None = None
    # The mel window (seconds) Whisper decoded this on — 10 for a short
    # capture, 30 otherwise — when the client says (clients/whisper.py).
    window_s: int | None = None


@dataclass
class _Speculation:
    """One speculative decode of a capture, started at a pause (see the
    module docstring). ``frames`` is how many frames the copy holds — the
    turn may use it only when the satellite's last voiced frame is below
    that."""

    serial: int                 # the utterance it belongs to
    frames: int
    task: asyncio.Task[_Heard | None] | None = None
    # The Whisper call's own time, once it has returned.
    stt_ms: int | None = None
    # Early commit: (tier, hold_ms) once judged, or () for "never" — the
    # decision is made once per copy (StreamSession._commit_decision).
    commit: tuple[str, int] | tuple[()] | None = None
    # For the turn's timing record (_CaptureClock.flags): when the pause
    # this copy was taken for reached the server (time.perf_counter()),
    # what the satellite's clock said on it (`sat_ms` / `backlog_ms`), the
    # last voiced frame it named, and — once the Whisper call is under way —
    # when that call started and how long it first waited for this room's
    # decoder.
    pause_rx: float | None = None
    pause_clock: dict[str, int] = field(default_factory=dict)
    last_voiced: int | None = None
    decode_started: float | None = None
    decode_wait_ms: int | None = None


# 30 ms frames, in seconds, for the capture clock's schedule arithmetic.
_FRAME_SEC = FRAME_MS / 1000


def _sat_clock(ctrl: dict[str, Any], *keys: str) -> dict[str, int]:
    """The satellite's own timing numbers on a control message (see the
    `utterance_start` / `speech_pause` / `utterance_end` entries in the
    module docstring): whole non-negative milliseconds, anything else
    dropped. An older satellite sends none."""
    out: dict[str, int] = {}
    for key in keys:
        v = ctrl.get(key)
        if type(v) is int and 0 <= v < 3_600_000:
            out[key] = v
    return out


def _lag_ms(seconds: float) -> int:
    return max(0, int(round(seconds * 1000)))


@dataclass
class _CaptureClock:
    """When one capture's messages reached the server, against the pace
    its audio was spoken at — the numbers that say whether a speculative
    transcript started late, and whose fault that was (the satellite, the
    network or this server). Numbers only; see ``flags``.

    The schedule: frame ``k`` (0-based) of a live capture cannot arrive
    before ``t0 + k × 30 ms``, where ``t0`` is when its first frame could
    have. ``lo``, the smallest ``arrival − k × 30 ms`` over the frames so
    far, is the best estimate of ``t0`` (plus the network's floor), and a
    frame's lag is how far past ``lo + k × 30 ms`` it arrived. A capture
    that starts with a backlog — the satellite busy while the person was
    already talking — sends its first frames in a burst, and they show it
    as lag; so does a frame the network held up."""

    start_rx: float                          # utterance_start received
    sat_start: dict[str, int] = field(default_factory=dict)   # its backlog_ms / wake_ms
    first: float | None = None
    lo: float | None = None
    hi: float | None = None
    # The end: when utterance_end arrived (None for a capture this server
    # ended itself), the frames held then, and its sat_ms / backlog_ms.
    end_rx: float | None = None
    end_frames: int = 0
    end_sat: dict[str, int] = field(default_factory=dict)

    def frame(self, index: int, now: float) -> None:
        off = now - index * _FRAME_SEC
        if self.first is None or self.lo is None or self.hi is None:
            self.first = self.lo = self.hi = off
            return
        if off < self.lo:
            self.lo = off
        elif off > self.hi:
            self.hi = off

    def _due(self, frames: int) -> float | None:
        """When the last of ``frames`` frames was due on the schedule."""
        if self.lo is None or frames <= 0:
            return None
        return self.lo + (frames - 1) * _FRAME_SEC

    def flags(self, spec: _Speculation | None) -> dict[str, int]:
        """The ``intents_log.timings`` keys for this capture
        (turn_timings.CAPTURE_TIMING_KEYS), with ``spec`` the copy the
        turn used or else the latest one. Each is left out when it can't
        be known — an older satellite sends no clock of its own, a capture
        with no pause has no copy."""
        out: dict[str, int] = {}
        if self.first is not None and self.lo is not None and self.hi is not None:
            out["frame_lag_first_ms"] = _lag_ms(self.first - self.lo)
            out["frame_lag_max_ms"] = _lag_ms(self.hi - self.lo)
        if "backlog_ms" in self.sat_start:
            out["sat_start_backlog_ms"] = self.sat_start["backlog_ms"]
        if "wake_ms" in self.sat_start:
            out["sat_wake_ms"] = self.sat_start["wake_ms"]
        end_due = self._due(self.end_frames)
        if self.end_rx is not None and end_due is not None:
            out["end_rx_lag_ms"] = _lag_ms(self.end_rx - end_due)
        if "backlog_ms" in self.end_sat:
            out["sat_end_backlog_ms"] = self.end_sat["backlog_ms"]
        if spec is None or spec.pause_rx is None:
            return out
        pause_due = self._due(spec.frames)
        if pause_due is not None:
            out["pause_rx_lag_ms"] = _lag_ms(spec.pause_rx - pause_due)
        if spec.decode_started is not None:
            out["pause_to_decode_ms"] = _lag_ms(spec.decode_started - spec.pause_rx)
            if spec.last_voiced is not None and self.lo is not None:
                out["decode_start_ms"] = _lag_ms(
                    spec.decode_started - (self.lo + spec.last_voiced * _FRAME_SEC)
                )
        if spec.decode_wait_ms is not None:
            out["decode_wait_ms"] = spec.decode_wait_ms
        if "backlog_ms" in spec.pause_clock:
            out["sat_pause_backlog_ms"] = spec.pause_clock["backlog_ms"]
        sat_ms = spec.pause_clock.get("sat_ms")
        if sat_ms is not None:
            out["sat_pause_ms"] = sat_ms
            # Signed: how much longer the pause took to get here than the
            # utterance_start did, beyond the satellite's own gap between
            # sending them — the network's share.
            out["pause_net_ms"] = int(round((spec.pause_rx - self.start_rx) * 1000)) - sat_ms
        return out


@dataclass
class _Committed:
    """A capture this server ended early, until the satellite's own
    `utterance_end` for it arrives (read only to log speech after the
    commit) or the next utterance starts."""

    serial: int
    utt: Any
    frames: int                 # frames the server had when it committed
    tier: str
    timings: TurnTimings | None = None


def _elapsed_ms(t0: float) -> int:
    return max(0, int(round((time.perf_counter() - t0) * 1000)))


# A satellite's after-the-end numbers (`voiced_after_end_ms`,
# `listened_after_end_ms`) are bounded by its silence timeout (at most 5 s);
# anything else is not a report of that watch.
_AFTER_END_MAX_MS = 10_000


# An hour of 30 ms frames: more than any capture a satellite sends.
_CAPTURE_FRAMES_MAX = 3_600_000 // FRAME_MS


def _frame_count(value: Any) -> bool:
    return type(value) is int and 0 <= value <= _CAPTURE_FRAMES_MAX


def _after_end_ms(value: Any) -> int | None:
    if type(value) is not int or not 0 <= value <= _AFTER_END_MAX_MS:
        return None
    return value


def _cancel_copy_embedding(spec: "_Speculation") -> None:
    """Cancel a finished copy's voice embedding (``_Heard.embed_task``) if
    it hasn't finished. One already running in its thread still runs to the
    end — the decode slot is held until it does (``_one_at_a_time``) — but
    one still waiting for the slot never starts."""
    task = spec.task
    if task is None or not task.done() or task.cancelled() or task.exception() is not None:
        return
    heard = task.result()
    embed = getattr(heard, "embed_task", None)
    if embed is not None and not embed.done():
        embed.cancel()


def _consume_outcome(fut: "asyncio.Future[Any]") -> None:
    # A decode nobody awaits any more (its turn was cancelled, its copy
    # discarded) must not log "exception was never retrieved".
    if not fut.cancelled():
        fut.exception()


async def resolve_voice(voice_name: str | None) -> tuple[str | None, str | None]:
    """Resolve a voice ``name`` to ``(engine, model_ref)`` for per-call TTS.

    ``name`` is what a room reports speaking in (``app.state.satellite_voice``)
    or a per-response override. Unknown / None falls back to the registry
    default. ``(None, None)`` when nothing is registered yet (pre-seed) or
    the DB is unreachable — the caller then synthesizes with the TTS
    client's construct-time globals, i.e. today's behavior."""
    from domovoi.db.repositories import VoicesRepository

    try:
        async with session_scope() as s:
            repo = VoicesRepository(s)
            v = await repo.get_by_name(voice_name) if voice_name else None
            if v is None:
                v = await repo.get_default()
    except Exception as e:
        log.debug("voice resolve failed for %r: %s", voice_name, e)
        return (None, None)
    if v is None:
        return (None, None)
    return (v["engine"], v["model_ref"])


async def run_voice_profile_hooks(
    s: Any,
    *,
    response: Any,
    ctx: Context,
    ident: Any,
    person_id: int | None,
    transcript: str,
    audio_seconds: float,
) -> None:
    """The voice-profile hooks that run in the transaction that records
    a turn: after route() for a whole reply, after the answer has been
    said for a streamed one (the conversation_log row they may rewrite
    exists only then). Shared by a satellite's turn
    (``StreamSession._voice_profile_hooks``) and a phone's
    (domovoi/phone_voice.py)."""
    # Third-party intro hybrid hook. Two mutually-exclusive
    # paths run in the same transaction as routing so the
    # post-state is consistent:
    #   * unknown voice + active expectation → buffer this
    #     turn into the expectation's candidate clusters.
    #   * introducer voice + buffered clusters → maybe
    #     append "By the way, was that <name>?" to the
    #     response and park pending_confirmation.
    # The hooks no-op cleanly when no expectation is parked.
    from domovoi.handlers.voice_profile import (
        buffer_unknown_voice_turn,
        maybe_ask_room_check,
        maybe_inject_third_party_ask,
    )
    if getattr(ctx, "in_call", False) or starts_live_audio(response):
        # A turn that opens a drop-in or an announcement asks nothing back
        # (its follow-up listen and the call would fight over the mic and
        # speaker), and a capture made during a call may hold the other
        # room's voice from this room's speaker: nothing of it is buffered
        # for an introduction, and no "was that you?" is asked.
        return
    ctx_with_session = ctx.model_copy(
        update={"session_id": response.session_id}
    )
    said_before = response.text
    if (
        person_id is None
        and ident is not None
        and ident.embedding is not None
        # Another room's microphone: not kept to enrol anyone from.
        and not ctx.far_mic
        # Respect the opt-out: a denylisted ("never save my voice")
        # speaker must not be buffered into a third-party enrollment
        # cluster, or someone else's introduction could re-enroll
        # them without consent.
        and not ident.denylisted
        # A voice too close to two known people to name is still
        # someone known, not the newcomer being introduced.
        and not ident.ambiguous
    ):
        await buffer_unknown_voice_turn(
            s,
            session_id=response.session_id,
            transcript=transcript,
            embedding=ident.embedding,
            audio_seconds=audio_seconds,
        )
    elif person_id is not None:
        await maybe_inject_third_party_ask(
            s,
            ctx=ctx_with_session,
            response=response,
        )
    if person_id is None:
        # A voice just under the bar for one known person, in a room that
        # has never learned them: "By the way, was that you, X?", once a
        # day at most (handlers/voice_profile.py, maybe_ask_room_check).
        await maybe_ask_room_check(
            s, ctx=ctx_with_session, response=response, ident=ident,
        )
    if response.text != said_before:
        # The conversation_log row for this turn was
        # written by route() with the *pre-injection*
        # text. Update it so the audit trail matches
        # what the user actually hears. Targets the
        # most recent row for this session — safe
        # because we're inside the same transaction
        # and no concurrent turn can interleave.
        from sqlalchemy import text as sql_text
        await s.execute(
            sql_text(
                """
                UPDATE conversation_log
                SET assistant_text = :t
                WHERE id = (
                    SELECT id FROM conversation_log
                    WHERE session_id = :sid
                    ORDER BY id DESC
                    LIMIT 1
                )
                """
            ),
            {"t": heard_text(ctx, response.text), "sid": str(response.session_id)},
        )


#: What :func:`_first_or_end` returns for an answer with no sentence.
_NO_SENTENCE = object()


async def _first_or_end(sentences: Any) -> Any:
    """The first item of the async iterator ``sentences``, or
    :data:`_NO_SENTENCE` when it has none (a StopAsyncIteration can't
    cross a task boundary as an ordinary result)."""
    try:
        return await sentences.__anext__()
    except StopAsyncIteration:
        return _NO_SENTENCE


class _InterimSpeech:
    """A short line spoken as the opening of a turn's reply while the rest
    of the turn is still being worked out — "One moment." while a model is
    slow to answer (``Context.speak_interim``, called through
    domovoi/interim.py, which holds the rules: never early, once per
    turn). It opens the turn's one response: a response_start and its audio
    now; the reply's audio follows later in the same response, at the same
    rate, with no second response_start. Said at most once per turn. A TTS
    failure just means it isn't said."""

    def __init__(self, session: "StreamSession", voice: str | None) -> None:
        self._session = session
        self._voice = voice
        self.started = False
        self.text = ""
        self.sample_rate = 0

    async def say(self, text: str, *, handler: str = "interim") -> bool:
        """True when the line went out (it is listed in the room's history
        then); False when it was not said. ``handler`` labels the
        response_start frame (``matched_handler``): the core's own line
        keeps the default, a plugin's ``sdk.speech.interim`` line carries
        the plugin's handler name (SDK 1.20), the music search's "music".
        Only a label: the spoken words never carry it."""
        if self.started:
            return False
        sess = self._session
        try:
            engine, voice = await resolve_voice(self._voice)
            pcm, sr = _wav_to_pcm(
                await get_tts_client().synthesize(text, engine=engine, voice=voice)
            )
        except Exception as e:  # noqa: BLE001
            log.warning("stream %s: interim line TTS failed: %s", sess.room_id, e)
            return False
        self.started, self.text, self.sample_rate = True, text, sr
        await sess._safe_send_text({
            "type": "response_start",
            "text": text,
            "matched_handler": handler,
            "matched_path": "system",
            "session_id": str(sess.session_id) if sess.session_id else None,
            "online": True,
            "audio_sample_rate": sr,
        })
        for chunk in _iter_chunks(pcm):
            try:
                await sess._send_pcm(chunk)
            except Exception:
                return True  # Pi went away mid-line; the turn's own send path will notice
            sess._note_audio_sent(len(chunk), sr)
        return True


def _awaits_dropin_ready(sess: Any) -> bool:
    """Whether this drop-in leg's satellite declared `dropin_ready`: it
    finishes the reply it is playing before it opens a call, and says
    `dropin_ready` when it has. A phone leg, and every satellite from
    before 2026-11-12, opens at once and gets the call's audio at once."""
    abilities = getattr(sess, "abilities", None)
    return isinstance(abilities, Abilities) and abilities.allows("dropin_ready") is True


def _room_chime_off(other: Any) -> bool:
    """Whether the leg whose peer is ``other`` must NOT hear the call's
    chimes: ``other`` is a kids' room listen-in whose room had its chime
    turned off by an admin (domovoi/kids_listen.py). Every other call,
    and a listen-in with the chime on (the default), chimes as always."""
    return getattr(other, "kids_room_chime", True) is False


async def _send_dropin_start_chime(sess: Any) -> None:
    """The soft "connected" chime, down the call's own 16 kHz path."""
    from domovoi.dropin_chimes import START_CHIME_PCM
    if _room_chime_off(getattr(sess, "dropin_peer", None)):
        return
    try:
        await sess.ws.send_bytes(START_CHIME_PCM)
    except Exception as e:
        log.debug("drop-in: start chime to %s failed: %s", sess.room_id, e)
        return
    # A phone leg (PhoneDropinSession) has no speaker estimate.
    note = getattr(sess, "_note_audio_sent", None)
    if note is not None:
        note(len(START_CHIME_PCM), PCM_INPUT_SAMPLE_RATE)



def _requested_room(ctrl: dict[str, Any]) -> str | None:
    """The room a parked device asks to join (hello ``requested_room``,
    from an enrolment's ``in=``; 1.5.0): a room id, else nothing. It only
    pre-selects the approval card's room; a person still decides. A device
    that sends none (an older app) may still have been invited into a room
    by "Add a satellite" (domovoi/room_invites.py)."""
    raw = ctrl.get("requested_room")
    return raw if room_ids.is_room_id(raw) else None


async def _invited_room(s: Any, satellite_id: str) -> str | None:
    try:
        return await room_invites.room_for(s, satellite_id)
    except Exception as e:  # noqa: BLE001 — parks without a pre-selected room
        log.debug("rooms: invitation for %s unreadable: %s", satellite_id, e)
        return None


class StreamSession:
    """Per-connection state machine.

    The receive loop is the only thing that touches `audio_buf` /
    `utterance_active` — when an utterance ends, it spawns a response task and
    keeps draining the socket so a mid-response `barge_in` is delivered
    promptly. The response task owns all server-→client traffic for its turn.
    """

    def __init__(self, ws: WebSocket, room_id: str) -> None:
        self.ws = ws
        # The WebSocket path segment is the DEVICE's id (1.5.0). Its room
        # is the server's assignment (``satellites.room_id``), read once
        # pairing passes (`_bind_room`); until then the two are the same,
        # as they are for every device from before rooms held several.
        self.satellite_id = room_id
        self.room_id = room_id
        # Whether the hello named its `satellite_id` (a 1.5.0 client): such
        # a device takes a `room` frame on a move; an older one is closed
        # 1001 and comes back into its new room.
        self.knows_rooms = False
        self.mic_enabled = True
        # The room's row as `_bind_room` read it (name, device count).
        self._room_row: dict[str, Any] | None = None
        self.session_id: UUID | None = None
        self.audio_buf = bytearray()
        self.utterance_active = False
        self.dropped_overflow = False
        # Set when the hello frame's pairing check refused the connection
        # (V002) — the receive loop breaks so a rejected impostor's socket
        # tears down promptly after the error frame + close.
        self._pairing_refused = False
        # What the hello declared it can do (`supports`, and the boolean
        # keys before it) and the board it named (domovoi/satellite_abilities.py).
        # A hello without `supports` is a Pi: every frame the core has
        # always sent goes to it, exactly as before. Read by every send
        # below that a device may not handle.
        self.abilities: Abilities = satellite_abilities.LEGACY
        self.board: str | None = None
        # A room-mode device's own word for what it is (the hello's top-level
        # `form_factor`, 1.5.0): "phone" or "tablet", cleaned by
        # satellite_abilities.clean_form_factor. None for every other board.
        self.form_factor: str | None = None
        # Whether the hello's pairing check matched (or claimed) this room
        # with a token. False for a socket accepted with none (strict
        # pairing off, or the check could not run): such a socket announces
        # only its own room's timers and reminders (timer_delivery.py), since
        # any LAN device can open /v1/stream/<a new room name>.
        self.token_authenticated = False
        # The room display (domovoi/room_display.py): started after `ready`
        # for a paired device that declared `room_display`, else None.
        self.room_display: room_display.RoomDisplayFeed | None = None
        self._response_task: asyncio.Task[None] | None = None
        # The response on the socket (the reply guarantee, REPLY_BEAT_SEC).
        self._reply_open = False
        self._reply_owner: asyncio.Task[Any] | None = None
        self._reply_audio_at = 0.0
        self._reply_beat_task: asyncio.Task[None] | None = None
        self._giving_up: set[asyncio.Task[Any] | None] = set()
        # The writes this session started in tasks of their own (_hold_write):
        # its close waits for them (_wait_for_own_writes).
        self._held_writes: set[asyncio.Task[Any]] = set()
        # ── Out-of-turn announcements (announce(), announce_block) ────
        # `_playout_until`: monotonic estimate of when the audio already
        # sent to this room stops playing (bytes / rate, see
        # `_note_audio_sent`). `_followup_hold_until`: a reply that asked a
        # question holds announcements until its answer can start.
        # `_connected_at`: when `ready` went out. `_last_audio_at`: the last
        # mic frame, which tells a live capture from a follow-up capture
        # that timed out without an utterance_end. One announcement at a
        # time per room (`_announce_lock`); its frame-sending half runs as
        # `_announce_task`, which a new capture cancels like a reply.
        self._playout_until: float = 0.0
        # Seconds of audio ever sent to this room's speaker: a turn's
        # reply is the difference across it (`_hold_reply_effects`).
        self._audio_sent_sec: float = 0.0
        # The last turn's music start, for a barge-in landing while it is
        # sent or just after (`_undo_late_music_start`).
        self._turn_music_start: _TurnMusicStart | None = None
        # The response task a real barge-in cancelled (not a plain wake
        # word): only a barge-in undoes a music start (TURN-18).
        self._barged_task: asyncio.Task[None] | None = None
        # Marks this session's writes of the room's wake facts, so only the
        # session that wrote them clears them (TURN-23).
        self._wake_token = object()
        # The room whose wake facts this session holds since its hello.
        self._wake_room: str | None = None
        self._followup_hold_until: float = 0.0
        self._connected_at: float = 0.0
        self._last_audio_at: float = 0.0
        self._announce_lock = asyncio.Lock()
        self._announce_task: asyncio.Task[None] | None = None
        self._announce_cut = False
        # The line being sent was cut by a timer (`make_way_for_alarm`), and
        # since when and how much audio of it went out (`_cut_barely_heard`).
        self._announce_cut_by_alarm = False
        self._announce_audio_at = 0.0
        self._announce_audio_sec = 0.0
        self._announce_chime_sec = 0.0
        self._announce_all_sent = False
        # Numbers the music restarts that follow announcements here, so an
        # older one still waiting on the stream steps aside for a newer one
        # (see `_restart_music_after_announce`).
        self._announce_music_seq = 0
        # announce() calls that have not returned yet: the one holding
        # `_announce_lock`, and any queued behind it or still synthesizing
        # its first sentence. A music restart waits while there are any.
        self._announce_callers = 0
        # The room's one held music_start (`hold_music_start`): a start the
        # room could not take when it was decided, sent once nothing here is
        # listening, answering or asking (`music_block`). Any music frame
        # that goes out to the room supersedes it (`_safe_send_text`).
        self._music_hold_task: asyncio.Task[None] | None = None
        # The stream that held start is for, and when it gives up (None
        # with no hold). Kept after the hold's task stepped aside for a
        # newer socket, so the close can carry it (`_carry_held_music`).
        self._music_hold_url: str | None = None
        self._music_hold_until = 0.0
        # `ready` has gone out: frames other than it may follow.
        self._ready_sent = False
        # ── Two-way drop-in (Feature 4) ──────────────────────────────
        # When paired, `dropin_peer` is the live StreamSession on the
        # other end of the call. While it's set (and no utterance is
        # actively being captured), `_on_audio` relays raw mic PCM to
        # the peer instead of buffering it for STT. `dropin_call_id` is
        # the shared `dropin_calls` audit row; `_dropin_last_audio` is
        # the monotonic timestamp of the last relayed frame (either
        # direction), read by the silence-timeout watchdog.
        self.dropin_peer: "StreamSession | None" = None
        self.dropin_call_id: int | None = None
        self._dropin_last_audio: float = 0.0
        self._dropin_silence_task: asyncio.Task[None] | None = None
        # Set from `dropin_start` until this satellite's `dropin_ready`
        # (or DROPIN_READY_WAIT_SEC): it is still playing the reply that
        # announced the call, so nothing of the call is sent to it yet.
        # Only for a satellite whose hello declared `dropin_ready`.
        self._dropin_awaiting_ready: bool = False
        self._dropin_ready_task: asyncio.Task[None] | None = None
        # Audio still to be dropped after a cancelled or muted capture
        # (CANCELLED_TAIL_BYTES).
        self._cancelled_tail_bytes = 0
        # The `utt` of a follow-up capture a drop-in took the mic from
        # (`_drop_followup_capture`; "?" when it had none): its late
        # utterance_end gets an empty reply instead of a turn.
        self._dropped_followup_utt: Any = None
        # The silent response after a reply in a call is going out
        # (`_release_reply_wait_in_call`): no call audio to this room.
        self._releasing_reply: bool = False
        # A timer or reminder is being said over a call in this room
        # (`announce(over_call=True)`), until these monotonic times: this
        # microphone's audio isn't relayed (the far end doesn't hear the
        # alarm), and no call audio goes to this speaker while it says one.
        self._call_mic_muted_until: float = 0.0
        # Until when this satellite may be playing its wake greeting or
        # chime (`_neighbour_speaking`); 0 once its capture opens.
        self._wake_ack_until: float = 0.0
        self._call_alarm_until: float = 0.0
        # A timer or reminder interrupted a wake-word recording at this time
        # (`make_way_for_alarm`); 0 when none has.
        self._alarm_over_recording_at: float = 0.0
        # A timer dropped a command capture here (`make_way_for_alarm`),
        # until the next one: its stray `noisy_capture` is not answered; the
        # satellite is still owed an end to that turn; and the person has
        # not yet been told the command was not heard.
        self._timer_took_capture: bool = False
        self._timer_owes_reply: bool = False
        self._timer_owes_line: bool = False
        self._timer_took_at: float = 0.0
        # In a call: the dropped capture is still arriving, not to be relayed.
        self._timer_mic_muted_until: float = 0.0
        # Announcement sentences being synthesized right now.
        self._announce_synths: int = 0
        # ── Conversational chat mode (Feature 8) ─────────────────────
        # In-memory mirror of sessions.context["conversational_mode"], refreshed
        # at the top of every turn so the tool bridge + watchdog can read it
        # without a DB hit. The DB context stays authoritative across reconnects.
        self.conversational_mode: bool = False
        # What was said in the chat turn now being answered, else "": the
        # chat model's tool calls are held to it (letta_tools).
        self.chat_turn_words: str = ""
        self._chat_silence_task: asyncio.Task[None] | None = None
        self._chat_last_activity: float = 0.0
        # ── Wake-word clip recording (Feature 5) ─────────────────────
        # When set, the server is collecting positive training clips from
        # this satellite (a dashboard-initiated "Record on <room>"). Each
        # utterance_end writes one clip WAV + bumps clip_count instead of
        # transcribing/routing. None when not recording. See
        # `WakeRecordingState`.
        self.wake_recording: WakeRecordingState | None = None
        # Trigger of the in-flight utterance (captured at utterance_start).
        # The clip-vs-command divert at utterance_end keys off THIS immutable
        # value, not the live `wake_recording`, so a stop_wake_recording racing
        # the final clip can never route a training clip through STT/route().
        self._utterance_trigger: str | None = None
        self._wake_score: float | None = None
        # Which of the room's words opened the latest capture (V063).
        self._wake_fired: str | None = None
        # The hello's `wake_words` / `wake_words_max` (1.4.0); None until
        # a hello said them.
        self.wake_words_reported: list[str] | None = None
        self.wake_max: int | None = None
        # Whether a drop-in call was live at ANY point of the in-flight
        # utterance: set at utterance_start when already in a call, and by
        # _begin_dropin when one starts mid-capture. Read at utterance_end so
        # a call the peer hung up before the capture closed still keeps that
        # capture (the other room's audio on this speaker) out of an opted-in
        # room's command recordings (domovoi/command_captures.py).
        self._utterance_in_call: bool = False
        # Text of the reply most recently sent to this room's speaker.
        # Kept so a barge-triggered utterance can be checked against what the
        # satellite was saying when the mic opened — on a board whose AEC is
        # underperforming, the "interruption" is sometimes its own voice.
        # Best-effort and intentionally not cleared on response_end: the echo
        # arrives just AFTER the reply ends, so the value has to outlive it.
        self._last_spoken_text: str = ""
        # In-flight `get_logs` pulls, keyed by request id. Per-session (not
        # app.state) because the exchange is meaningless across a reconnect:
        # a new socket can't answer the old one's request.
        self._log_requests: dict[str, _LogRequest] = {}
        # In-flight `diag_request` probes, keyed by probe name: a second
        # ask for the same probe while one is out shares its answer.
        self._diag_requests: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # ── Speculative transcription (early endpointing, part A) ────
        # See the module docstring. `_utt_serial` numbers this socket's
        # utterances so a copy from an earlier one is never mistaken for
        # the current one's; `_utt_frames` counts the frames buffered for
        # the current one — the same count the satellite keeps, frame for
        # frame, which is what makes the reuse check exact.
        self._utt_serial = 0
        self._utt_frames = 0
        # The satellite's own number for the capture (utterance_start.utt).
        self._utt_id: Any = None
        # hello.speech_pause: the satellite reports its own pauses and its
        # last voiced frame, so the loudness detector isn't needed.
        self._speech_hints = False
        # Whether the current utterance may be transcribed speculatively
        # (decided at utterance_start), and the detector finding its pauses
        # when the satellite doesn't report them.
        self._spec_on = False
        self._pause_detector: LevelPauseDetector | None = None
        # The satellite's latest `speech_pause` for this utterance as
        # (frames at the hint, last voiced frame), until `speech_resume`.
        self._pi_pause: tuple[int, int] | None = None
        # The latest copy and every one taken this utterance (for the
        # turn's record); a pause that arrived while one was decoding.
        self._spec: _Speculation | None = None
        self._spec_history: list[_Speculation] = []
        self._spec_wanted = False
        # This room's Whisper call in flight, speculative or not: the next
        # one waits for it, so a room never runs two at once.
        self._decode_inflight: asyncio.Future[str] | None = None
        # When (time.monotonic) the call in the decode slot started: how
        # long it has held the slot (`_one_at_a_time`'s bound).
        self._decode_started_at: float | None = None
        # The running turn's reply guard (`_process_utterance_turn`): the
        # turn's task and its asyncio.timeout, disarmed by the first reply
        # frame (`_reply_started`).
        self._reply_guard: tuple[asyncio.Task[Any] | None, Any] | None = None
        # The `working` heartbeat of the running turn (`_start_working_beat`).
        self._working_task: asyncio.Task[None] | None = None
        # When the utterance's messages and frames arrived, against the pace
        # it was spoken at (see _CaptureClock), and the latest pause: when
        # it reached the server and what the satellite's clock said on it.
        self._clock: _CaptureClock | None = None
        self._pause_rx: float | None = None
        self._pause_clock: dict[str, int] = {}
        # ── Early commit (part B) ─────────────────────────────────────
        # hello.capture_control: the satellite honours `end_capture`.
        self._capture_control = False
        # Whether the current utterance may be ended early (decided at
        # utterance_start), and the session state its dry run needs —
        # the parked confirmation and the chat-mode flag — read once per
        # utterance while the person is still talking.
        self._commit_on = False
        self._commit_ctx_task: asyncio.Task[tuple[Any, bool] | None] | None = None
        # greeting_played as the satellite's latest `speech_pause` said it,
        # the clip it named (greeting_clip) and whether that greeting
        # finished before the capture opened (ack_before_capture) — the
        # early-commit check screens the copy for the greeting the way the
        # turn will.
        self._hint_greeting = False
        self._hint_greeting_clip: str | None = None
        self._hint_ack_before = False
        # The capture ended early, until its late `utterance_end`.
        self._committed: _Committed | None = None
        # The streaming fast lane's view of the capture in flight
        # (domovoi/fast_lane.py, shadow mode: it decides nothing here).
        # None whenever fastlane_mode is off.
        self._fastlane: fast_lane.LaneCapture | None = None
        # ── One turn per wake word (1.5.0, domovoi/wake_claims.py) ────
        # This device's quiet stream of another device's turn, from its
        # `wake_grant` (role quiet) to its `quiet_end`; its frames go to
        # the arbiter, never to `audio_buf`.
        self.quiet_stream: Any = None
        # The claim answered `quiet` (never a capture of this device's).
        self.quiet_claim: int | None = None
        # The room this capture's microphone was in when it opened.
        self._utt_room_id: str | None = None
        # The arbiter's turn whose capture just ended with an answer to come.
        self.ended_mark: str | None = None
        self._said_didnt_catch = False
        # A call took this device mid-command: between the pairing and its
        # `dropin_start`, the claim that was waiting for its capture, and how
        # long a stopped quiet stream's last frames are thrown away.
        self._call_opening = False
        self._call_dropped_claim: int | None = None
        # When a capture a call dropped is over whatever still arrives.
        self._dup_until = math.inf
        # The rest of a stalled, dropped sentence: None, waiting for its
        # first frame; 0, nothing to throw away; else until when.
        self._tail_until: float | None = 0.0
        # A wake while a call is still opening may only hang it up.
        self._hang_up_only = False
        self._call_swallow_until = 0.0
        # The claim this device owns a turn by (its `wake_grant` owner).
        self.owner_claim: int | None = None
        # The reply task of a turn passed on from this muted device, while it
        # still waits for the other device's audio.
        self._passed_task: asyncio.Task | None = None
        # The running turn has reached routing (or chat): it may have acted.
        self._turn_acted = False
        # The device said it was muted, and no wake word has been heard since:
        # nothing that listens without one may go on or start.
        self._mute_heard = False
        # Muted since the last chat check: a stored chat flag is from before.
        self._chat_muted_out = False
        # The capture in flight is a duplicate of another device's turn:
        # nothing of it is kept; its utterance_end gets `ignored`.
        self._dup_capture = False
        # The turn's answer plays on the room's synced playout (from the
        # response_start that said `room_audio` to its response_end), at
        # this rate; when its last sample leaves the speakers (server µs).
        self._room_reply = False
        self._room_reply_rate = 0
        self._room_play_end_us = 0.0
        # The stream URL of the plain `music_start` this device was last
        # sent and still plays with its own player (None: none, or the
        # room's music moved to the playout; domovoi/room_sound.py).
        self.plain_music_url: str | None = None
        # A device that can't play in sync but takes the room's music
        # anyway (a bridged device's opt-in; nothing sets it yet).
        self.unsynced_music_opt_in = False
        # The `room.claim` this device was last told.
        self._claim_flag_sent: bool | None = None

    async def run(self) -> None:
        await self.ws.accept()
        # ── Hello gate ───────────────────────────────────────────────────
        # NOTHING about this room exists until a `hello` frame has arrived
        # and passed the pairing check: no MPD provisioning, no
        # active_sessions entry, no `ready`. Before this gate the bare WS
        # handshake alone did all three — any LAN device could connect to
        # /v1/stream/<anything>, receive `ready`, and leave an mpd_rooms
        # row + ports behind without ever being asked for a token (seen
        # live on 2026-09-15 as a `probe-no-hello` room on the dashboard),
        # and a probe for an EXISTING room evicted its real satellite from
        # active_sessions. A socket that sends no hello within
        # `satellite_hello_timeout_sec`, sends anything else first, or
        # fails pairing is closed here with nothing created.
        if not await self._await_hello():
            return
        # Spin up the per-room MPD daemon before sending `ready` so the
        # first music command after connect doesn't race a slow first-boot
        # `docker run`. ensure_room is idempotent — known rooms hit the
        # in-memory cache and return in microseconds. New rooms allocate
        # ports + spawn a container. Failures here are non-fatal: we log
        # and continue so non-music handlers still work.
        if not settings.use_stubs:
            try:
                from domovoi.mpd_provisioner import ensure_room
                await link_history.bounded_player_setup(ensure_room, self.room_id)
            except Exception as e:
                log.warning(
                    "MPD provisioning failed for room=%s (music will be unavailable): %s",
                    self.room_id, e,
                )
        # Register so IntercomHandler / TimerWatcher can reach this Pi by
        # room_id. A second connect for the same room overwrites the first
        # — misconfig stays functional but only the latest connection
        # receives broadcasts.
        # Track whether this session previously overwrote a stale entry
        # — when it does, the prior connection's finally block will
        # find `sessions.get(room_id) is not self_prev` and skip
        # eviction, but it's still useful for ops to see "kitchen
        # reconnected" in the log rather than silently swapping.
        # Registered from here on, so a timer delivery can see this session
        # before `ready` goes out: count the handshake as `connecting` too,
        # never as an idle room an announcement may start in. Set again
        # when `ready` is sent. 1.5.0: registered as its DEVICE
        # (`active_satellites`); it speaks for the room (`active_sessions`)
        # unless another device of the room already does
        # (domovoi/room_devices.py).
        self._connected_at = time.monotonic()
        # Before anything can find this session: a call waits for its Mute.
        mic_state.expect_report(self)
        existing = room_devices.registry(self.ws.app).register(self)
        self._note_link("connected")
        # CORE-43: the address of a room that passed pairing may fetch the
        # household's own wake models (domovoi/wake_model_access.py).
        from domovoi import wake_model_access
        wake_model_access.remember_room_peer(self.ws)
        if existing is not None and existing is not self:
            log.info(
                "ws %s connected (replacing prior session — likely a reconnect)",
                self.room_id,
            )
            # CORE-7: and CLOSE the one we replaced. Dropping it from the
            # registry only stopped it receiving broadcasts — the socket
            # itself stayed open, holding its utterance buffer and
            # uvicorn's frame buffer, and only a TCP timeout or the ping
            # watchdog would ever reclaim it. Reconnect in a bad-wifi loop
            # and those accumulate. 1001 "going away": the server is
            # dropping THIS session, and the Pi's normal backoff reconnect
            # is the right response. Best-effort — the peer is usually
            # already gone, which is why it reconnected at all. A genuine
            # duplicate-room misconfig now flaps visibly instead of
            # leaving a silent session that receives nothing forever.
            await existing._close_quietly(1001)
        else:
            log.info("ws %s connected", self.room_id)
        ready: dict[str, Any] = {
            "type": "ready",
            "protocol_version": PROTOCOL_VERSION,
            "room_id": self.room_id,
            # 1.5.0: the device's own id and the room it is in. An older
            # client ignores both.
            "satellite_id": self.satellite_id,
            "room": await self._room_info(),
            "bot_name": settings.bot_name,
            "audio_sample_rate_in": PCM_INPUT_SAMPLE_RATE,
            "features": self._ready_features(),
            # Seconds between `reply_beat` frames while a response is open.
            # An older client ignores it.
            "reply_beat_sec": REPLY_BEAT_SEC,
            # The names this server answers to on the LAN, so a satellite
            # can find it again by name when its address moves. A hint the
            # satellite resolves itself and then holds to the server
            # identity like any address (satellite/discovery.py).
            "server_names": advertised_server_names(),
        }
        if not self.abilities.allows("voice"):
            # A device that keeps no voice of its own (a phone in room
            # mode): the voice the server keeps for this room, restored now
            # that this session is the room's, and said here so the device
            # mirrors that voice's greeting clips (None: the server's own).
            ready["room_voice"] = await self._restore_room_voice()
        # A device that says its Mute says it next: the wait counts from here.
        mic_state.expect_report(self)
        await self._safe_send_text(ready)
        self._connected_at = time.monotonic()
        self._ready_sent = True
        # A satellite that offers support sessions is told, signed for this
        # connection, whether its switch is on (domovoi/support_sessions.py).
        if getattr(self, "support_nonce", None) and self.abilities.allows("support_shell"):
            from domovoi import support_sessions

            asyncio.create_task(support_sessions.send_allow_state(self.ws.app, self))
        # 1.5.0: a device joining a room may make its neighbours claim.
        try:
            await self.push_claim_flags()
        except Exception as e:  # noqa: BLE001 — never holds up a connect
            log.debug("wake claims: claim flags not pushed: %s", e)
        # A music_start the room's previous socket was holding when it
        # closed (a Wi-Fi blip mid-turn) is held again here.
        self._take_carried_music()
        # A timer or reminder that went off while this room was away (or
        # during a core restart) is announced now, if it is still within
        # its grace window. Non-blocking: it schedules its own work.
        delivery = getattr(self.ws.app.state, "timer_delivery", None)
        if delivery is not None:
            try:
                delivery.on_room_connected(self.room_id)
            except Exception as e:  # noqa: BLE001
                log.debug("timer delivery: room-connected hook failed for %s: %s",
                          self.room_id, e)
        # A screen in the room (a phone in room mode): its music, timers and
        # alarms, from now until the socket closes. Only for what `ready`
        # listed `room_display` to.
        if room_display.ABILITY in ready["features"]:
            self.room_display = room_display.RoomDisplayFeed(self)
            self.room_display.start()
        close_code: int | None = None
        try:
            while True:
                msg = await self.ws.receive()
                kind = msg.get("type")
                if kind == "websocket.disconnect":
                    close_code = msg.get("code")
                    break
                if msg.get("bytes") is not None:
                    await self._on_audio(msg["bytes"])
                elif msg.get("text") is not None:
                    try:
                        ctrl = json.loads(msg["text"])
                    except json.JSONDecodeError:
                        await self._safe_send_text({"type": "error", "message": "invalid json"})
                        continue
                    await self._on_control(ctrl)
                    # A refused pairing (V002) closed the socket inside the
                    # hello handler; stop reading so the connection tears down.
                    if self._pairing_refused:
                        break
        except WebSocketDisconnect as e:
            close_code = e.code
        except Exception as e:
            # Non-disconnect errors land here. Log at warning so a
            # ping-timeout / unexpected close is visible — the
            # `websockets` library raises ConnectionClosed{Error,OK}
            # which we want to see when debugging WS-vs-wifi issues.
            log.warning("ws %s receive loop ended with %s: %s",
                        self.room_id, type(e).__name__, e)
        finally:
            # A turn cut off from here on lost its room, not a talk-over:
            # its history row says so (TURN-28).
            self._socket_closed = True
            self._note_close(close_code)
            if self.room_display is not None:
                feed, self.room_display = self.room_display, None
                await feed.stop()
            if self._response_task and not self._response_task.done():
                self._response_task.cancel()
            # A music_start held for this socket has nobody to go to — on
            # this socket. The room still wants its music: the next session
            # for the room gets it (`_carry_held_music`).
            self._carry_held_music()
            self._drop_music_hold()
            # A turn this device owned, or its quiet stream of one, ends.
            wake_claims.arbiter(self.ws.app).forget(self)
            # Nobody is left to use a speculative transcript.
            self._discard_speculation()
            self._committed = None
            if self._decode_inflight is not None and not self._decode_inflight.done():
                self._decode_inflight.cancel()
            self._fastlane = fast_lane.close(self._fastlane)
            # Tear down any live drop-in this session was in so the peer
            # isn't left streaming into a void (and its suppressed music is
            # restored). Runs regardless of whether a reconnect overwrote us
            # — a stale session still holds the pairing until we clear it.
            if self.dropin_peer is not None:
                try:
                    await self._end_dropin(ended_by=self.room_id, status="ended")
                except Exception as e:
                    log.warning(
                        "drop-in: teardown on disconnect failed for %s: %s",
                        self.room_id, e,
                    )
            # Drop any in-progress wake-word recording (Feature 5). The Pi is
            # gone, so there's nothing to stop on its end — just clear our
            # state so a reconnect starts clean. Clips already written survive.
            if self.wake_recording is not None:
                log.info(
                    "wake recording: connection dropped mid-record for %s "
                    "(slug=%s, %d clips captured)",
                    self.room_id, self.wake_recording.slug,
                    self.wake_recording.clips_written,
                )
                self.wake_recording = None
            # Fail any in-flight log pull now. The remaining chunks are
            # never coming, so waiting out the full timeout would only make
            # the dashboard look hung when the real answer is "it left".
            for pending in self._log_requests.values():
                if not pending.future.done():
                    pending.future.set_exception(
                        ConnectionError("satellite disconnected mid-log-transfer")
                    )
            self._log_requests.clear()
            for fut in self._diag_requests.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("satellite disconnected"))
                    fut.exception()
            self._diag_requests.clear()
            # A support session on this connection ends now and never
            # resumes on a reconnect (domovoi/support_sessions.py).
            try:
                from domovoi import support_sessions

                await support_sessions.get_manager(self.ws.app).connection_dropped(self)
            except Exception as e:  # noqa: BLE001
                log.warning("support session teardown failed for %s: %s", self.room_id, e)
            # Deregister, but only if we're still the active session for
            # this room. A reconnect that overwrote us shouldn't have its
            # entry yanked when the stale instance unwinds.
            was_room_speaker = self.ws.app.state.active_sessions.get(self.room_id) is self
            were_active = room_devices.registry(self.ws.app).unregister(self)
            if were_active:
                self._note_link(f"disconnected (code {close_code})")
            # False when a reconnect has said hello and isn't registered yet:
            # what is cached under this id is then already the new one's.
            owns_facts = self._release_device_facts()
            if was_room_speaker and self.room_id not in self.ws.app.state.active_sessions:
                # Nobody is left speaking for the room: its reported voice
                # goes too (re-reported via voice_status on connect; until
                # then the room falls back to the default).
                self.ws.app.state.satellite_voice.pop(self.room_id, None)
            # The words its devices said they run and how many they can
            # (TURN-23): live device facts, re-reported in the next hello;
            # offline, the dashboard reads the room's stored copy
            # (room_wake_words: slugs, device_max). Cleared when the last
            # session that said hello for the room closes, whichever device
            # wrote them last; a reconnect's new socket, past its hello but
            # not registered yet, still holds them. The room's last known
            # word (`satellite_wake_word`) stays: the user manual and wake
            # tuning name it for an offline room; it goes when the room is
            # deleted (forget_room_wake_state).
            self._release_wake_facts()
            if were_active:
                log.info("ws %s disconnected; evicted from active_sessions", self.satellite_id)
            if were_active and owns_facts:
                # Drop the cached WiFi reading too — a Pi that's been gone
                # for any length of time is not authoritative on its
                # current rate. Skip when we were already overwritten by
                # a newer session, which has its own (fresher) data.
                self.ws.app.state.wifi_status.pop(self.satellite_id, None)
                # Same for the cached output volume — a reconnecting Pi
                # re-reports its real level via volume_status on connect.
                self.ws.app.state.satellite_volume.pop(self.satellite_id, None)
                # And the reported config — re-reported via config_status on
                # connect (so the Settings tab shows "satellite offline"
                # rather than stale values for a disconnected Pi).
                self.ws.app.state.satellite_config.pop(self.satellite_id, None)
                self.ws.app.state.satellite_full_duplex.pop(self.satellite_id, None)
                # And the reported code version — re-reported in the hello
                # frame on reconnect.
                self.ws.app.state.satellite_synced_sha.pop(self.satellite_id, None)
                # And the reported satellite type / mic state — re-reported in
                # the hello frame on reconnect (the persistent copy lives in
                # the `satellites` table for offline display).
                self.ws.app.state.satellite_sat_type.pop(self.satellite_id, None)
                self.ws.app.state.satellite_mic_enabled.pop(self.satellite_id, None)
                # And the screen/kiosk state — re-reported via display_status
                # on reconnect (video satellites only).
                self.ws.app.state.satellite_display.pop(self.satellite_id, None)
                # And the mic DSP state — re-reported via mic_dsp_state.
                getattr(self.ws.app.state, "satellite_mic_dsp", {}).pop(self.satellite_id, None)
            # Last, with the room already let go: the turn cancelled above
            # and the writes this session started get to finish
            # (bounded), so the loop can't end under a half-written one.
            await self._wait_for_own_writes()

    async def _on_audio(self, data: bytes) -> None:
        # Before any early return: announce_block reads it to tell a live
        # capture from one that went quiet without an utterance_end.
        now = time.monotonic()
        previous_audio_at, self._last_audio_at = self._last_audio_at, now
        if now < self._call_swallow_until and not self.utterance_active:
            return  # the tail of a quiet stream a call stopped
        if self._tail_until != 0.0 and not self.utterance_active:
            if self._tail_until is None:
                self._tail_until = now + CALL_STALL_TAIL_SEC
            if now < self._tail_until:
                return  # the rest of a sentence a call dropped
            self._tail_until = 0.0
        # 1.5.0: a quiet stream of another device's turn (wake_claims): to
        # the arbiter, which keeps it only until the pick.
        if self.quiet_stream is not None and (
            await wake_claims.arbiter(self.ws.app).on_quiet_audio(self, data)
        ):
            return
        if self._dup_capture:
            # A duplicate capture ends with its `utterance_end`. One that
            # went quiet without it (muted, or a client that just stopped)
            # must not go on swallowing this room's side of a later call.
            if self.dropin_peer is None or (
                    now - previous_audio_at < self._quiet_capture_over_sec()
                    and now < self._dup_until):
                return
            self._dup_capture = False
            by_call = self._dup_until != math.inf
            await self._drop_followup_capture(None, why="its duplicate capture went quiet")
            if by_call:
                # Its sentence stalled: what comes now is still its rest.
                self._tail_until = None
                await self._on_audio(data)
                return
        # The last frames of a capture the device cancelled or muted: not
        # for the other room of a call (nor anyone else).
        if self._cancelled_tail_bytes > 0 and not self.utterance_active:
            self._cancelled_tail_bytes -= len(data)
            return
        # ── Drop-in relay (Feature 4) ───────────────────────────────
        # While paired AND not capturing a command utterance, every raw
        # mic frame is forwarded verbatim to the peer room's socket — no
        # STT, no utterance buffer, no _persist_turn. This branch sits
        # BEFORE the utterance gate because open-mic audio is continuous
        # and unframed. A mid-call wake-word command (e.g. "hey jarvis,
        # hang up") sends utterance_start, which sets `utterance_active`
        # — so the very same audio path falls through to normal buffering
        # below and the command reaches the router (DropInHandler ends
        # the call). The peer's own frames keep flowing the other way.
        peer = self.dropin_peer
        if (
            peer is not None and self.utterance_active
            and (self._response_task is None or self._response_task.done())
            and now - previous_audio_at >= self._quiet_capture_over_sec()
        ):
            # Audio again after a capture went quiet with no utterance_end
            # (a phone muted mid-command cancels its turn that way): that
            # capture is over, and this is the call's audio. Left open, the
            # room's mic would be buffered for a turn for the rest of the
            # call instead of relayed.
            await self._drop_followup_capture(self._utt_id, why="its capture went quiet")
        if peer is not None and not self.utterance_active:
            # Relay noise gate: don't forward near-silent frames (bounced
            # cross-room echo / room tone between nearby rooms), and DON'T
            # reset the silence timer for them — so genuine quiet lets
            # dropin_silence_timeout_sec fire. -120 ~ disabled.
            gate = float(getattr(settings, "dropin_relay_gate_dbfs", -120.0))
            if gate > -120.0 and _pcm_dbfs(data) < gate:
                return
            # A device that says when it is unmuted again. An older one stops
            # sending by itself, and its audio coming back is the unmute.
            if mic_state.is_muted(self) and self.abilities.allows(mic_state.ABILITY):
                return  # muted: a call it stays in gets none of it
            self._dropin_last_audio = asyncio.get_running_loop().time()
            if now < max(self._call_mic_muted_until, self._timer_mic_muted_until):
                return  # an alarm is being said in this room
            if self._neighbour_speaking(now):
                return  # another satellite here is answering someone
            if getattr(peer, "_dropin_awaiting_ready", False) is True:
                # The peer is still playing the reply that announced the
                # call: its speaker isn't the call's yet (`dropin_ready`).
                return
            holds = getattr(peer, "holds_call_audio", None)
            if holds is not None and holds(now) is True:
                # The other room is capturing a command ("hey jarvis, hang
                # up"): this room's voice stays off its speaker until the
                # capture ends, so the command's transcript, its voice ID
                # and anything learned from it hold that room's speaker
                # alone. Nor does it play over that room's reply, or come
                # between the reply and the silent response that ends the
                # satellite's wait for it (`holds_call_audio`).
                return
            try:
                await peer.ws.send_bytes(data)
            except Exception as e:
                log.warning(
                    "drop-in relay %s→%s failed; tearing down: %s",
                    self.room_id, peer.room_id, e,
                )
                await self._end_dropin(ended_by="system", status="failed")
            return
        if not self.utterance_active or self.dropped_overflow:
            return
        if len(self.audio_buf) + len(data) > MAX_UTTERANCE_BYTES:
            self.dropped_overflow = True
            log.warning(
                "stream %s: utterance exceeded %d bytes; further audio dropped",
                self.room_id,
                MAX_UTTERANCE_BYTES,
            )
            return
        if self._clock is not None:
            self._clock.frame(self._utt_frames, time.perf_counter())
        self.audio_buf.extend(data)
        self._utt_frames += 1
        if self.owner_claim is not None:
            # The turn's own stream, scored against the quiet ones.
            await wake_claims.arbiter(self.ws.app).on_owner_audio(self, data)
        # The streaming fast lane (domovoi/fast_lane.py, shadow only) reads
        # the same frames, before anything below can end the capture.
        if self._fastlane is not None:
            self._fastlane.feed(data)
        # A satellite that doesn't report its own pauses: find the first
        # short one from the frames themselves.
        if self._pause_detector is not None and self._pause_detector.feed(data):
            self._pause_rx = time.perf_counter()
            self._pause_clock = {}
            self._on_pause()
        # Every silent frame after a reported pause brings the hold closer.
        if self._commit_on and self._pi_pause is not None:
            self._maybe_commit()

    # ── Speculative transcription (early endpointing, part A) ─────────

    def _speculation_possible(self, trigger: str | None) -> bool:
        """Whether an utterance starting now may be transcribed early: only
        when the reuse check can be exact — the satellite reports its last
        voiced frame, or it told us the silence timeout its capture ends
        on. A wake-word training clip is never a command."""
        if not settings.speculative_stt_enabled or trigger == "wake_clip":
            return False
        if self._speech_hints:
            return True
        cfg = self.ws.app.state.satellite_config.get(self.satellite_id) or {}
        try:
            return float(cfg.get("listen.silence_timeout")) > 0
        except (TypeError, ValueError):
            return False

    def _reset_utterance_tracking(self, trigger: str | None) -> None:
        """A new utterance: forget the last one's copies (a decode still
        running finishes on its own and is ignored) and decide whether this
        one is transcribed early."""
        self._utt_serial += 1
        self._utt_frames = 0
        # This utterance's speech-to-text engine, chosen at its first
        # decode (_turn_whisper).
        self._stt_turn = None
        self._pi_pause = None
        self._pause_rx = None
        self._pause_clock = {}
        self._spec = None
        self._spec_history = []
        self._spec_wanted = False
        self._spec_on = self._speculation_possible(trigger)
        self._pause_detector = (
            LevelPauseDetector() if self._spec_on and not self._speech_hints else None
        )
        self._committed = None
        self._hint_greeting = False
        self._hint_greeting_clip = None
        self._hint_ack_before = False
        self._commit_on = self._early_commit_possible(trigger)
        self._commit_ctx_task = (
            asyncio.create_task(
                self._read_commit_context(), name=f"commit-context:{self.room_id}"
            )
            if self._commit_on
            else None
        )

    def _take_clock(
        self, *, end_rx: float | None, end_sat: dict[str, int],
    ) -> _CaptureClock | None:
        """The utterance's capture clock, closed at its end (``end_rx``:
        when utterance_end arrived, None when this server ended it) and
        handed to the turn; the session keeps none until the next
        utterance_start."""
        clock, self._clock = self._clock, None
        if clock is not None:
            clock.end_rx = end_rx
            clock.end_frames = self._utt_frames
            clock.end_sat = end_sat
        return clock

    def _discard_speculation(self) -> None:
        """Drop this utterance's copies and stop looking for pauses. The
        current decode task is cancelled, and so is a finished copy's voice
        embedding that hasn't run yet: nobody will read either."""
        spec = self._spec
        if spec is not None and spec.task is not None and not spec.task.done():
            spec.task.cancel()
        elif spec is not None:
            _cancel_copy_embedding(spec)
        self._spec = None
        self._spec_history = []
        self._spec_wanted = False
        self._spec_on = False
        self._pause_detector = None
        self._pi_pause = None
        self._commit_on = False
        ctx_task = self._commit_ctx_task
        if ctx_task is not None and not ctx_task.done():
            ctx_task.cancel()
        self._commit_ctx_task = None

    def _in_pause(self) -> bool:
        if self._speech_hints:
            return self._pi_pause is not None
        return self._pause_detector is not None and self._pause_detector.in_pause

    def _on_pause(self) -> None:
        """The capture just paused after speech: copy what we have and start
        transcribing it — unless a decode is already running, in which
        case the copy is taken when it finishes (a room never runs two)."""
        if not (self.utterance_active and self._spec_on) or self.dropped_overflow:
            return
        spec = self._spec
        if spec is not None and spec.task is not None and not spec.task.done():
            self._spec_wanted = True
            return
        self._start_speculation()

    def _start_speculation(self) -> None:
        self._spec_wanted = False
        if len(self._spec_history) >= SPECULATIVE_MAX_DECODES:
            return
        spec = _Speculation(
            serial=self._utt_serial, frames=self._utt_frames,
            pause_rx=self._pause_rx, pause_clock=dict(self._pause_clock),
            last_voiced=self._pi_pause[1] if self._pi_pause is not None else None,
        )
        spec.task = asyncio.create_task(
            self._speculate(spec, bytes(self.audio_buf)),
            name=f"speculative-stt:{self.room_id}",
        )
        spec.task.add_done_callback(lambda _t, s=spec: self._on_speculation_done(s))
        self._spec = spec
        self._spec_history.append(spec)

    def _on_speculation_done(self, spec: _Speculation) -> None:
        if spec is not self._spec or not self.utterance_active:
            return
        # A pause came and went while this one was decoding. If the
        # capture is paused again now, take the next copy straight away.
        if self._spec_wanted and self._in_pause():
            self._start_speculation()
        else:
            self._spec_wanted = False
            # On slow hardware the decode outlasts the hold: the silence
            # is already long enough by the time the transcript exists.
            self._maybe_commit()

    def _turn_whisper(self) -> Any:
        """The Whisper client for this utterance: ``get_whisper_client()``
        with, on a Mac whose speech service shares the graphics chip with
        the language models, the engine chosen once at the utterance's
        first decode (clients.whisper.for_turn), so the early decode, the
        final one and the second hearing all go to the same one. Raises
        SttUnavailableError like get_whisper_client."""
        turn = getattr(self, "_stt_turn", None)
        if turn is None:
            turn = stt_for_turn(get_whisper_client())
            self._stt_turn = turn
        return turn

    async def _speculate(self, spec: _Speculation, pcm: bytes) -> _Heard | None:
        """Transcribe a copy of the capture so far, then start embedding
        the voice in it. Never raises: None means "no speculative
        transcript", and the turn transcribes the whole capture as it
        always did.

        The transcript is returned as soon as it exists — the early commit
        and the turn are waiting for it — and the embedding runs after the
        decode, in the room's decode slot (``_one_at_a_time``), never
        beside it: at the same time the two share the CPU, which slowed a
        10 s-window decode by ~80 ms (240 → 321 ms, measured). Embedding
        first instead costs ~60 ms of the decode's start. The turn awaits
        the embedding only at voice identification."""
        try:
            whisper = self._turn_whisper()
        except SttUnavailableError:
            return None
        marks: dict[str, Any] = {}
        try:
            text, spec.stt_ms, window = await self._whisper_call(whisper, pcm, marks=marks)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(
                "stream %s: speculative transcription failed; the turn will "
                "transcribe the whole capture: %s", self.room_id, e,
            )
            return None
        finally:
            # For the capture clock: when the decode really started, and
            # how long it first waited for this room's decode slot.
            spec.decode_started = marks.get("started")
            spec.decode_wait_ms = marks.get("wait_ms")
        heard = _Heard(
            text=text,
            stt_ms=spec.stt_ms or 0,
            whisper=whisper_block(whisper_runtime()),
            window_s=window,
        )
        # A copy shorter than the embedder's minimum gets no embedding: the
        # whole capture (the copy plus its trailing silence) may clear it,
        # and whether a turn gets an embedding at all must not depend on
        # when the copy was taken. The turn embeds its own audio then.
        #
        # Nor does a copy that is already superseded: another pause came
        # while it decoded (`_spec_wanted`), so there was speech after it
        # and no turn can use it, or a new utterance has started — and its
        # embedding, in the decode slot, would only hold up the next copy's
        # decode (~75 ms on two small-CPU cores; seconds while the voice encoder is still
        # loading after a boot). (A copy the turn is waiting for is no
        # longer `self._spec` — utterance_end hands it over — so that is
        # not a sign of anything.)
        superseded = self._spec_wanted or spec.serial != self._utt_serial
        if not superseded and (
            len(pcm) >= settings.voice_profile_min_utterance_sec * PCM_INPUT_SAMPLE_RATE * 2
        ):
            heard.embed_task = asyncio.create_task(
                self._embed_copy(pcm), name=f"speculative-embed:{self.room_id}",
            )
        return heard

    async def _embed_copy(self, pcm: bytes) -> tuple[bool, Any]:
        """The voice embedding of a speculative copy, in the room's decode
        slot. Pure: nothing here may count as having heard somebody, since
        this copy may never be used. On any failure the turn embeds the
        audio itself, exactly as it would have without this."""
        from domovoi.voice_identifier import embed_print

        try:
            return True, await self._one_at_a_time(lambda: embed_print(pcm))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.debug("stream %s: speculative voice embedding failed: %s", self.room_id, e)
            return False, None

    async def _copy_embedding(self, heard: _Heard) -> None:
        """Wait for a speculative copy's embedding (usually long done: it
        takes ~40-140 ms after the decode, by CPU) and put it on ``heard``. Shielded:
        a barge-in cancelling the turn must not cancel the embedding, which
        holds the room's decode slot until its thread ends."""
        task = heard.embed_task
        if task is None:
            return
        try:
            heard.embedded, heard.embedding = await asyncio.shield(task)
        except asyncio.CancelledError:
            # This turn being cancelled (a barge-in) propagates; the
            # embedding alone having been cancelled (its slot torn down)
            # just means the turn embeds its own audio.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
            heard.embedded, heard.embedding = False, None
        except Exception:  # _embed_copy never raises; belt and braces
            heard.embedded, heard.embedding = False, None

    async def _one_at_a_time(self, start: Any) -> Any:
        """Run ``start()`` (a coroutine factory: a Whisper decode or a voice
        embedding) in this room's decode slot — never alongside another
        of its own. Whatever is already running (a speculative decode, its
        embedding, or a call a cancelled turn left behind) is waited out
        first: faster-whisper can't stop a decode midway, and two at once
        would only share the CPU.

        The call itself is shielded from whoever awaits it: the real
        clients run in a worker thread (``asyncio.to_thread``), which a
        cancel can't stop, so a cancelled caller (a discarded copy, a
        barge-in) must leave ``_decode_inflight`` pending until the thread
        is really done — otherwise the next call would start beside it.

        The wait is bounded (incident 2026-11-09, the turn watchdog): a
        call that has held the slot for ``voice_stt_timeout_max_sec`` is
        stuck — its thread can't be stopped — and every later call here
        raises :class:`TurnStalled` (``STAGE_STT_SLOT``) instead of waiting
        behind it for good; at once, once the holder is that old. Nothing
        starts beside it: a stuck decode most likely holds what the next
        one would need."""
        limit = max(0.1, float(settings.voice_stt_timeout_max_sec))
        while (prev := self._decode_inflight) is not None and not prev.done():
            since = getattr(self, "_decode_started_at", None)
            held = time.monotonic() - since if since is not None else 0.0
            if held >= limit:
                raise TurnStalled(STAGE_STT_SLOT, limit)
            waiting = asyncio.timeout(limit - held)
            try:
                async with waiting:
                    await asyncio.wait({prev})
            except TimeoutError:
                if waiting.expired():
                    raise TurnStalled(STAGE_STT_SLOT, limit) from None
                raise
        fut = asyncio.ensure_future(start())
        fut.add_done_callback(_consume_outcome)
        self._decode_inflight = fut
        self._decode_started_at = time.monotonic()
        return await asyncio.shield(fut)

    async def _whisper_call(
        self, whisper: Any, pcm: bytes, *, marks: dict[str, Any] | None = None,
        full_window: bool = False,
    ) -> tuple[str, int, int | None]:
        """One Whisper call in the room's decode slot (``_one_at_a_time``).
        Returns the text, the call's own time (not counting the wait for
        the slot) and the mel window it decoded on, when the client says.
        ``marks``, when given, gets the wait for the slot (``wait_ms``)
        and the moment the call itself started (``started``,
        perf_counter), so a decode that queued behind another decode or
        a copy's embedding isn't mistaken for one that started late.
        ``full_window``: faster-whisper's 30 s path whatever the length
        (the second hearing; only for a client that has it)."""
        waited = time.perf_counter()
        # A free slot is no wait at all: with nothing in it, the call
        # starts with no await in between (``_one_at_a_time`` only awaits
        # a call still running), and the clock across those few lines is
        # this thread losing the GIL, not a queue — 1 ms on a loaded CI
        # runner read as a decode that queued.
        prev = self._decode_inflight
        queued = prev is not None and not prev.done()
        t0: list[float] = []

        def _start() -> Any:
            t0.append(time.perf_counter())
            if marks is not None:
                marks["wait_ms"] = _elapsed_ms(waited) if queued else 0
                marks["started"] = t0[0]
            if stt_denoise.current_mode() != "off":
                return _cleaned()
            if full_window:
                return transcribe_full_window(whisper, pcm)
            return transcribe_with_window(whisper, pcm)

        async def _cleaned() -> tuple[str, int | None]:
            # The noise-cleanup experiment (domovoi/stt_denoise.py), off
            # by default: only what Whisper hears changes, and any error
            # falls back to the raw capture.
            audio = await stt_denoise.for_stt(pcm)
            if full_window:
                return await transcribe_full_window(whisper, audio)
            return await transcribe_with_window(whisper, audio)

        text, window = await self._one_at_a_time(_start)
        return text, _elapsed_ms(t0[0]), window

    def _on_speech_hint(self, t: str, ctrl: dict[str, Any]) -> None:
        """`speech_pause` / `speech_resume` from the satellite. Frames and
        control messages share one ordered queue on the satellite, so by
        the time a hint is read here the buffer holds exactly the frames
        it describes — a count that disagrees means the hint is not about
        this buffer, and it is ignored."""
        if not (self._speech_hints and self.utterance_active):
            return
        utt = ctrl.get("utt")
        if utt is not None and self._utt_id is not None and utt != self._utt_id:
            return
        if t == "speech_resume":
            self._pi_pause = None
            return
        frame, last = ctrl.get("frame"), ctrl.get("last_voiced_frame")
        if not (
            type(frame) is int and frame == self._utt_frames
            and type(last) is int and 0 <= last < frame
        ):
            log.debug(
                "stream %s: ignoring a speech_pause for frame %r (buffer has %d)",
                self.room_id, frame, self._utt_frames,
            )
            self._pi_pause = None
            return
        self._pi_pause = (frame, last)
        self._pause_rx = time.perf_counter()
        self._pause_clock = _sat_clock(ctrl, "sat_ms", "backlog_ms")
        self._hint_greeting = bool(ctrl.get("greeting_played"))
        clip = ctrl.get("greeting_clip")
        self._hint_greeting_clip = clip if self._hint_greeting and isinstance(clip, str) else None
        self._hint_ack_before = ctrl.get("ack_before_capture") is True
        self._on_pause()
        self._maybe_commit()

    def _last_voiced_frame(self, ctrl: dict[str, Any]) -> int | None:
        """The index of the capture's last voiced frame, when it can be
        known exactly (see ``endpointing``), else None."""
        if self.dropped_overflow:
            return None
        if "last_voiced_frame" in ctrl:
            # The satellite says so. Its frame count must agree with ours,
            # or the numbers aren't about the same frames.
            frames, last = ctrl.get("frames"), ctrl.get("last_voiced_frame")
            if (
                type(frames) is int and frames == self._utt_frames
                and type(last) is int and 0 <= last < frames
            ):
                return last
            return None
        cfg = self.ws.app.state.satellite_config.get(self.satellite_id) or {}
        timeout = cfg.get("listen.silence_timeout")
        if timeout is None:
            return None
        return last_voiced_from_timeout(
            self._utt_frames, timeout, cfg.get("listen.max_record_seconds"),
        )

    def _reusable_speculation(self, last_voiced: int | None) -> _Speculation | None:
        """The utterance's latest copy, if every voiced frame is in it."""
        spec = self._spec
        if (
            spec is None
            or spec.serial != self._utt_serial
            or last_voiced is None
            or last_voiced >= spec.frames
        ):
            return None
        return spec

    # ── Early commit (early endpointing, part B) ──────────────────────

    def _early_commit_possible(self, trigger: str | None) -> bool:
        """Whether an utterance starting now may be ended early: see the
        module docstring for every condition that must hold."""
        return bool(
            settings.early_commit_enabled
            and self._capture_control
            and self._speech_hints
            and self._spec_on
            and trigger in EARLY_COMMIT_TRIGGERS
            and self._utt_id is not None
            and self.dropin_peer is None
            and self.wake_recording is None
            and not self.conversational_mode
        )

    async def _read_commit_context(self) -> tuple[Any, bool] | None:
        """What the router dry run needs from the session: the parked
        ``pending_confirmation`` (a yes/no answer resumes it) and whether
        the session is in chat mode (then nothing commits early). A read,
        nothing more; None when it can't be read — then nothing commits
        early either."""
        if self.session_id is None:
            return None, False
        try:
            async with session_scope() as s:
                ctx = await SessionRepository(s).get_context(self.session_id) or {}
        except Exception as e:
            log.debug("stream %s: early commit can't read the session: %s", self.room_id, e)
            return None
        return ctx.get("pending_confirmation"), bool(ctx.get("conversational_mode"))

    def _commit_decision(self, spec: _Speculation, heard: _Heard) -> tuple[str, int] | None:
        """(tier, hold_ms) when this copy's transcript may end the capture
        early, else None. Judged once per copy — except while the session
        read is still out, when the answer is "not yet"."""
        if spec.commit is not None:
            return spec.commit or None
        ctx_task = self._commit_ctx_task
        if ctx_task is None or not ctx_task.done():
            return None
        context = None
        if not ctx_task.cancelled() and ctx_task.exception() is None:
            context = ctx_task.result()
        decision: tuple[str, int] | tuple[()] = ()
        if context is not None and not context[1]:
            text = heard.text
            # This runs inside the socket's receive loop (an audio frame, a
            # hint) or a done-callback: whatever goes wrong here — a parked
            # confirmation payload of an odd shape, say — means "don't end
            # early", never a dropped satellite connection.
            try:
                greeting_only = False
                if self._hint_greeting:
                    # Screened exactly as the turn will screen it. A copy
                    # that is nothing but the wake greeting coming back
                    # through the mic never ends the capture — the turn
                    # would drop it, and the request the person makes after
                    # the greeting would go into a closed microphone. (The
                    # greeting "Yes?" would otherwise answer a parked
                    # question.) A later copy, with the request in it, is
                    # judged afresh.
                    text, greeting_only = self._screen_greeting(
                        text, self._hint_greeting_clip,
                        before_capture=self._hint_ack_before,
                    )
                ec = None if greeting_only else early_commit_for(text, pending=context[0])
                if ec is not None:
                    if ec.tier == TIER_A:
                        decision = (ec.tier, int(settings.early_commit_hold_a_ms))
                    elif settings.early_commit_tier_b:
                        decision = (ec.tier, int(settings.early_commit_hold_b_ms))
            except Exception as e:
                log.warning(
                    "stream %s: early-commit check failed; this capture runs to "
                    "the satellite's own silence timeout: %s", self.room_id, e,
                )
                decision = ()
        spec.commit = decision
        return decision or None

    def _maybe_commit(self) -> None:
        """End the capture now if everything allows it: a finished copy of
        this utterance whose transcript commits early, every voiced frame
        inside it, and the satellite's own detector silent for the hold."""
        if not (self._commit_on and self.utterance_active) or self.dropped_overflow:
            return
        pause, spec = self._pi_pause, self._spec
        if pause is None or spec is None or spec.serial != self._utt_serial:
            return
        task = spec.task
        if task is None or not task.done() or task.cancelled() or task.exception() is not None:
            return
        heard = task.result()
        last_voiced = pause[1]
        if heard is None or last_voiced >= spec.frames:
            return
        decision = self._commit_decision(spec, heard)
        if decision is None:
            return
        tier, hold_ms = decision
        silence_ms = (self._utt_frames - 1 - last_voiced) * FRAME_MS
        if silence_ms < hold_ms:
            return
        self._commit_early(spec, tier=tier, hold_ms=hold_ms, silence_ms=silence_ms)

    def _commit_early(
        self, spec: _Speculation, *, tier: str, hold_ms: int, silence_ms: int
    ) -> None:
        """Stop listening: close the utterance exactly as `utterance_end`
        would, and start the turn — which tells the satellite
        (`end_capture`) before anything else."""
        received_at = time.perf_counter()
        self.utterance_active = False
        # The turn's capture is over here, before any `utterance_end`.
        self.ended_mark = None
        wake_claims.arbiter(self.ws.app).capture_over(self, answered=True)
        arbiter_turn = self.ended_mark
        # No utterance_end to time: the server ended this one itself.
        clock = self._take_clock(end_rx=None, end_sat={})
        # The fast lane's capture ends here too (its lead is measured to
        # the moment listening stopped, whoever stopped it); a command it
        # hadn't decided yet is "preempted", not missed.
        if self._fastlane is not None:
            self._fastlane.finish(ended_at=received_at, preempted=True)
        pcm = bytes(self.audio_buf)
        self.audio_buf.clear()
        trigger = self._utterance_trigger
        self._utterance_trigger = None
        in_call = self._utterance_in_call or self.dropin_peer is not None
        self._utterance_in_call = False
        speculations = self._spec_history
        self._spec = None
        self._spec_history = []
        self._spec_on = False
        self._pause_detector = None
        self._commit_on = False
        committed = _Committed(
            serial=self._utt_serial, utt=self._utt_id, frames=self._utt_frames, tier=tier,
        )
        # For an opted-in room's command recording: the satellite's own
        # utterance_end comes after this, so the sidecar describes the
        # capture as the server ended it — the frames it holds (the whole
        # recording) and the silent run since the last voiced one.
        capture_meta = command_captures.capture_meta(
            {
                "exit_reason": "server_endpoint",
                "frames": committed.frames,
                "trailing_silent_frames": silence_ms // FRAME_MS,
            },
            in_call=in_call,
        )
        self._committed = committed
        log.info(
            "early commit room=%s trigger=%s tier=%s hold_ms=%d silence_ms=%d frames=%d",
            self.room_id, trigger, tier, hold_ms, silence_ms, committed.frames,
        )
        self._response_task = asyncio.create_task(
            self._process_utterance(
                pcm,
                greeting_played=self._hint_greeting,
                trigger=trigger,
                received_at=received_at,
                greeting_clip=self._hint_greeting_clip,
                ack_before_capture=self._hint_ack_before,
                reuse=spec,
                speculations=speculations,
                endpoint_silence_ms=silence_ms,
                early_commit=committed,
                hold_ms=hold_ms,
                capture_meta=capture_meta,
                capture_clock=clock,
                wake_score=self._wake_score, wake_word=self._wake_fired,
                audio_room_id=self._utt_room_id,
                arbiter_turn=arbiter_turn,
            )
        )

    def _note_late_utterance_end(self, ctrl: dict[str, Any]) -> None:
        """The satellite's own `utterance_end` for a capture this server
        already ended. Nothing to do but record whether the person was still
        talking — the misfire the hold is meant to prevent, made visible.

        Two kinds of evidence. The frames already on their way when the
        satellite stopped (its `last_voiced_frame` past the server's count:
        ``post_commit_voiced_ms``) cover only the first 30-90 ms. A
        satellite from 2026-09-30 on also reads its mic on, sending nothing,
        until its own silence timeout would have ended the capture, and
        says whether speech came back (``voiced_after_end_ms``) and how long
        it listened (``listened_after_end_ms``): recorded past the server's
        stop as ``post_commit_resume_ms`` / ``post_commit_listened_ms``.
        An older satellite sends neither, and then a pause the hold misjudged
        by more than ~90 ms is never seen."""
        committed = self._committed
        if committed is None or ctrl.get("utt") != committed.utt:
            return
        self._committed = None
        last, frames = ctrl.get("last_voiced_frame"), ctrl.get("frames")
        # Satellite-supplied: whole frame counts within an hour of audio
        # (the bound `_sat_clock` puts on its clock numbers), or nothing is
        # recorded. Unbounded, one frame could write a number no float holds
        # into the turn's timings, and the open latency summary read it.
        if not (_frame_count(last) and _frame_count(frames)):
            return
        late: dict[str, int] = {
            "post_commit_voiced_ms": max(0, last - committed.frames + 1) * FRAME_MS,
        }
        # Frames the satellite sent after the server's count: the watch
        # starts where they end.
        in_flight_ms = max(0, frames - committed.frames) * FRAME_MS
        listened = _after_end_ms(ctrl.get("listened_after_end_ms"))
        if listened is not None:
            late["post_commit_listened_ms"] = in_flight_ms + listened
            resumed = _after_end_ms(ctrl.get("voiced_after_end_ms"))
            if resumed:
                late["post_commit_resume_ms"] = in_flight_ms + resumed
        timings = committed.timings
        if timings is not None:
            timings.stages.update(late)
            if timings.intents_log_id is not None:
                # The turn's row exists, and its post-route write may already
                # have gone (the watch holds this message back by up to the
                # satellite's silence timeout): write these on their own.
                self._merge_late_stages(timings.intents_log_id, late)
        voiced_after_ms = late["post_commit_voiced_ms"]
        resume_ms = late.get("post_commit_resume_ms")
        if voiced_after_ms:
            log.warning(
                "early commit room=%s tier=%s cut in on speech: the satellite "
                "heard speech %d ms past the point the server stopped "
                "listening (%d frames sent, the server had %d). If this "
                "repeats, turn early_commit_tier_b off or raise the hold.",
                self.room_id, committed.tier, voiced_after_ms, frames, committed.frames,
            )
        elif resume_ms:
            log.warning(
                "early commit room=%s tier=%s cut in on speech: the person "
                "spoke again %d ms after the server stopped listening, before "
                "the satellite's own silence timeout would have ended the "
                "capture. If this repeats, turn early_commit_tier_b off or "
                "raise the hold.",
                self.room_id, committed.tier, resume_ms,
            )

    def _merge_late_stages(self, row_id: int, late: dict[str, int]) -> None:
        """Write a committed turn's late stages into its row, in a task of
        its own (held like the post-route write, best-effort)."""
        write = asyncio.create_task(
            self._write_post_route_timings(row_id, dict(late)),
            name=f"turn-timings-late:{self.room_id}",
        )
        self._hold_write(write)

    def _named(self) -> str:
        """This socket's device, for a warning: its name when the house has a
        satellite of that name or the socket proved its pairing, never a name
        only the caller vouches for (domovoi/untrusted_text.py)."""
        if getattr(self, "token_authenticated", False) or link_history.is_known(
                getattr(self.ws, "app", None), self.satellite_id):
            return self.satellite_id
        log.info("the device not named above: %s", shown(self.satellite_id, 40))
        return "(a device this house doesn't know)"

    async def _read_names(self) -> None:
        """Before :meth:`_named` judges a name: the house's satellites, as of
        now (just after a start they haven't been read yet). Never raises."""
        await link_history.refresh_for(getattr(self.ws, "app", None), self.satellite_id)

    async def _await_hello(self) -> bool:
        """Block until the client's FIRST frame arrives and is an accepted
        `hello`.

        Returns True once the hello handler (``_on_control`` → pairing check
        + per-room caches) has accepted it, so the caller may provision,
        register and send `ready`. Returns False when the socket should be
        dropped with nothing created: no frame within
        ``settings.satellite_hello_timeout_sec``, a first frame that is not a
        hello, a pairing refusal (the hello handler already sent the error
        and closed), or a disconnect. Every False path leaves the socket
        closed and touches no app.state.
        """
        timeout = float(settings.satellite_hello_timeout_sec)

        async def _first_frame() -> dict[str, Any] | None:
            msg = await self.ws.receive()
            if msg.get("type") == "websocket.disconnect":
                return None
            text = msg.get("text")
            if text is None:
                # Binary before hello — nobody we know streams audio first.
                return {"type": "<binary>"}
            if len(text) > HELLO_MAX_CHARS:
                return {"type": "<oversized>"}
            try:
                ctrl = json.loads(text)
            except json.JSONDecodeError:
                return {"type": "<invalid json>"}
            return ctrl if isinstance(ctrl, dict) else {"type": "<non-object>"}

        try:
            # One deadline around the whole wait (not per receive) so a
            # cancelled receive can never swallow a frame we then act on.
            ctrl = await asyncio.wait_for(_first_frame(), timeout)
        except asyncio.TimeoutError:
            await self._read_names()
            log.warning(
                "ws %s sent no hello within %.1fs; closing without "
                "provisioning or registering the room",
                self._named(), timeout,
            )
            await self._close_quietly(1008)
            return False
        except WebSocketDisconnect:
            return False
        if ctrl is None:
            log.info("ws %s disconnected before hello", self.room_id)
            return False
        if ctrl.get("type") != "hello":
            await self._read_names()
            log.warning("ws %s first frame was not hello; closing", self._named())
            log.info("ws first frame was %s", shown(ctrl.get("type"), 32))
            await self._safe_send_text({
                "type": "error",
                "reason": "hello_required",
                "message": "first frame must be hello",
            })
            await self._close_quietly(1008)
            return False
        # The existing hello handler: pairing check (V002) + per-room
        # caches. Its semantics are unchanged — tokenless legacy accept
        # when strict pairing is off, approval parking, refusals — it just
        # now runs BEFORE anything is provisioned or registered.
        await self._on_control(ctrl)
        if self._pairing_refused:
            # The hello handler sent the error frame and closed the socket.
            return False
        return True

    async def _close_quietly(self, code: int) -> None:
        try:
            await self.ws.close(code=code)
        except Exception:
            # Already gone; nothing useful to do.
            pass

    def _hello_source(self) -> str:
        """Rate-limit identity for this connection.

        Same rule as :func:`admin_auth.request_source`: the forwarded
        address counts only when the peer itself is trusted, because
        otherwise it is a header anyone can rotate for a fresh bucket. A
        stand-in socket with no peer at all keys on ``"unknown"`` rather
        than raising — a throttle must never be the thing that breaks a
        connection path."""
        try:
            client = getattr(self.ws, "client", None)
            peer = getattr(client, "host", None) or "unknown"
            headers = getattr(self.ws, "headers", None) or {}
            fwd = headers.get("x-forwarded-for") if hasattr(headers, "get") else None
            if fwd and proxy_trusted(peer):
                return fwd.split(",")[0].strip()
            return peer
        except Exception:  # pragma: no cover — defensive
            return "unknown"

    async def _park_for_approval(
        self,
        s: Any,
        ctrl: dict[str, Any],
        *,
        token_hash: str,
        code: str | None,
    ) -> bool:
        """Park an unpaired room's first connect for a human to approve.

        Always returns False: parking is not an accepted connection. The
        device is told why, and with which code, so it can say the code out
        loud — the customer reads it off the unit and types it into the
        dashboard, which is what ties the row on screen to the device in
        the room.

        Four things guard this path:

        * a per-source-IP budget, so one address cannot fill the approvals
          list with room names;
        * a code the device brings must be one the operator could ever
          type — six ASCII digits, or the four an older satellite carries — or
          nothing is parked (CORE-22);
        * :meth:`SatelliteApprovalRepository.request` refusing a device
          that is not the one already parked under this room name, for
          :data:`APPROVAL_TAKEOVER_SEC`; after that a different device's
          request replaces the row, token and code together, so being first
          with an unapprovable request no longer holds a room name;
        * a code minted here when the device brought none, so there is
          always something for the operator to match.
        """
        if not room_ids.is_room_id(self.satellite_id):
            # The socket route refuses these already; never park one.
            log.warning("pairing: approval request refused — not a room id")
            await self._safe_send_text({"type": "error", "reason": "bad_room_id"})
            return False
        if code is not None and not _is_approval_code(code):
            # Refused before the budget is spent and before anything is
            # written: no satellite was ever given this code — one that is
            # not all digits can never be approved (the approve route takes
            # digits only), and no device says one of any other length — so
            # parking it would only take the room name away from the device
            # that IS there.
            join_problems.bad_code(self.satellite_id)
            log.warning(
                "pairing: room=%s approval request refused — the code it "
                "brought is not %d digits (or the %d of an older satellite)",
                self._named(), APPROVAL_CODE_DIGITS, LEGACY_APPROVAL_CODE_DIGITS,
            )
            await self._safe_send_text({
                "type": "error",
                "reason": "approval_code_invalid",
                "message": (
                    f"an approval code is {APPROVAL_CODE_DIGITS} digits — "
                    "set the room up again to get a new one"
                ),
            })
            return False
        if not APPROVAL_HELLO_LIMITER.allow(self._hello_source()):
            join_problems.throttled(self._hello_source())
            log.warning(
                "pairing: room=%s approval request throttled for this source",
                self._named(),
            )
            await self._safe_send_text({
                "type": "error",
                "reason": "approval_throttled",
                "message": "too many approval requests — try again shortly",
            })
            return False
        if not code:
            from domovoi.satellite_media.overlay import generate_approval_code

            code = generate_approval_code()
        approvals = SatelliteApprovalRepository(s)
        outcome, parked_code = await approvals.request(
            self.satellite_id,
            token_hash=token_hash,
            code=code,
            mac=_shown_mac(ctrl.get("mac")),
            # Bounded like the accepted hello's (it is shown on the
            # approval card and kept on approval).
            board=satellite_abilities.clean_board(ctrl.get("board")),
            sat_type=_shown_sat_type(ctrl.get("sat_type")),
            takeover_after_sec=APPROVAL_TAKEOVER_SEC,
            requested_room=(_requested_room(ctrl)
                                or await _invited_room(s, self.satellite_id)),
            # Pinned when the operator approves (support sessions, 1.5.0):
            # it rides the same hello as the token this approval binds.
            support_key=_hello_support_key(ctrl),
            source=self._hello_source(),
        )
        if outcome == "full":
            await self._approvals_full()
            return False
        if outcome == "conflict":
            join_problems.name_taken(self.satellite_id)
            log.warning(
                "pairing: room=%s REFUSED — a different device is already "
                "waiting for approval under that room name",
                self._named(),
            )
            await self._safe_send_text({
                "type": "error",
                "reason": "approval_conflict",
                "message": (
                    "another device is already waiting for approval for this "
                    "room — reject that request on the dashboard, or wait "
                    f"{int(APPROVAL_TAKEOVER_SEC // 60)} minutes and this one "
                    "takes its place"
                ),
            })
            return False
        log.info(
            "pairing: room=%s awaiting approval (code shown to the operator)",
            self.satellite_id,
        )
        # The code on FILE rides back, not the one just offered: on a retry
        # the row keeps the code the customer was already shown, and the
        # device must say that one. It lets a device that minted no code of
        # its own say the core's. The socket closes straight after and
        # nothing is provisioned.
        await self._safe_send_text({
            "type": "error",
            "reason": "awaiting_approval",
            "message": "waiting for approval on the dashboard",
            "code": parked_code or code,
        })
        return False

    async def _approvals_full(self) -> None:
        """Too many requests already wait on a human: this one is told to
        try again later, the way a throttled request is."""
        log.warning(
            "pairing: room=%s approval request refused — too many requests "
            "are already waiting", self._named(),
        )
        await self._safe_send_text({
            "type": "error",
            "reason": "approval_throttled",
            "message": "too many devices are waiting for approval — try again shortly",
        })

    async def _proof_pairing(self, ctrl: dict[str, Any], token_hash: str) -> bool | None:
        """The hello of a device that PROVES approvals (1.4.0).

        Such a device (``approval_pake`` in its hello: its half of the
        exchange in ``satellite/pairing_proof.py``) never sends its code.
        It may be asking several Domovoi servers at once, and it accepts
        only the one that proves it knows the code a person read off the
        device and typed into that server's dashboard. Returns None when the
        room is already paired (the ordinary token check decides, cases 2
        and 3 of :meth:`_validate_pairing`), else the verdict:

        * nothing typed for it yet → park (or refresh) the request with no
          code on file, answer ``awaiting_approval`` with ``proof: true``;
        * a code typed for it → run the exchange now
          (:meth:`_prove_approval`);
        * ``approval_withdraw: true`` → another house approved the device:
          drop its request here, if the token is the one it parked with.

        Every failure refuses. Strict or lenient pairing makes no difference
        here: this path never pairs on trust.

        CORE-41: the per-source limiter is consulted BEFORE anything costs
        arithmetic — checking the device's element is a 2048-bit modular
        exponentiation — and that arithmetic runs off the event loop. A
        withdraw counts against the same per-source budget as a new name."""
        withdraw = ctrl.get("approval_withdraw") is True
        pake = ctrl.get("approval_pake")
        source = self._hello_source()
        try:
            async with session_scope() as s:
                row = await SatellitePairingRepository(s).get_pairing(self.satellite_id)
                if row is not None:
                    if withdraw:
                        await self._safe_send_text({
                            "type": "error", "reason": "approval_withdrawn",
                            "withdrawn": False,
                        })
                        return False
                    return None
                existing = None if withdraw else await SatelliteApprovalRepository(s).get(
                    self.satellite_id
                )
        except Exception as e:  # noqa: BLE001 — fail CLOSED, whatever the posture
            return await self._proof_unavailable(e)
        refresh = existing is not None and secrets.compare_digest(
            str(existing.get("token_hash") or ""), token_hash
        )
        limiter = APPROVAL_REFRESH_LIMITER if refresh else APPROVAL_HELLO_LIMITER
        if not limiter.allow(source):
            join_problems.throttled(source)
            log.warning(
                "pairing: room=%s approval %s throttled for this source", self._named(),
                "withdrawal" if withdraw else "request",
            )
            await self._safe_send_text({
                "type": "error", "reason": "approval_throttled",
                "message": "too many approval requests — try again shortly",
            })
            return False
        if withdraw:
            try:
                async with session_scope() as s:
                    gone = await SatelliteApprovalRepository(s).withdraw(self.satellite_id, token_hash)
            except Exception as e:  # noqa: BLE001
                return await self._proof_unavailable(e)
            log.info(
                "pairing: room=%s request %s by its device (another server approved it)",
                self.satellite_id, "withdrawn" if gone else "already gone",
            )
            await self._safe_send_text({
                "type": "error", "reason": "approval_withdrawn", "withdrawn": gone,
            })
            return False
        from satellite import pairing_proof

        proof_version = ctrl.get("pairing_proof", 1)
        if (isinstance(proof_version, bool) or not isinstance(proof_version, int)
                or proof_version not in pairing_proof.SUPPORTED):
            log.warning(
                "pairing: room=%s approval request refused — it asks for an "
                "approval exchange version this server does not run", self._named(),
            )
            await self._safe_send_text({
                "type": "error", "reason": "approval_pake_invalid",
                "message": "the approval exchange version is not supported",
            })
            return False
        if await asyncio.to_thread(pairing_proof.decode, pake) is None:
            log.warning(
                "pairing: room=%s approval request refused — its approval_pake "
                "is not a valid exchange message", self._named(),
            )
            await self._safe_send_text({
                "type": "error", "reason": "approval_pake_invalid",
                "message": "the approval exchange message is not valid",
            })
            return False
        entered: tuple[str, Any] | None = None
        try:
            async with session_scope() as s:
                approvals = SatelliteApprovalRepository(s)
                outcome, _code = await approvals.request(
                    self.satellite_id,
                    token_hash=token_hash,
                    code=None,
                    mac=_shown_mac(ctrl.get("mac")),
                    board=satellite_abilities.clean_board(ctrl.get("board")),
                    sat_type=_shown_sat_type(ctrl.get("sat_type")),
                    takeover_after_sec=APPROVAL_TAKEOVER_SEC,
                    proof=True,
                    requested_room=(_requested_room(ctrl)
                                or await _invited_room(s, self.satellite_id)),
                    source=source,
                )
                if outcome == "full":
                    await self._approvals_full()
                    return False
                if outcome == "conflict":
                    join_problems.name_taken(self.satellite_id)
                    log.warning(
                        "pairing: room=%s REFUSED — a different device is already "
                        "waiting for approval under that room name", self._named(),
                    )
                    await self._safe_send_text({
                        "type": "error", "reason": "approval_conflict",
                        "message": (
                            "another device is already waiting for approval for "
                            "this room — reject that request on the dashboard, or "
                            f"wait {int(APPROVAL_TAKEOVER_SEC // 60)} minutes and "
                            "this one takes its place"
                        ),
                    })
                    return False
                entered = await approvals.take_entered(self.satellite_id, token_hash)
        except Exception as e:  # noqa: BLE001 — fail CLOSED, whatever the posture
            return await self._proof_unavailable(e)
        if entered is None:
            log.info(
                "pairing: room=%s awaiting approval (the device proves the code)",
                self.satellite_id,
            )
            await self._safe_send_text({
                "type": "error",
                "reason": "awaiting_approval",
                "message": "waiting for approval on the dashboard",
                "proof": True,
            })
            return False
        return await self._prove_approval(token_hash, entered[0], pake, entered_at=entered[1],
                                          proof_version=proof_version,
                                          support_key=ctrl.get("support_key"))

    async def _proof_unavailable(self, e: BaseException) -> bool:
        log.warning("pairing: room=%s proof request failed: %s", self._named(), type(e).__name__)
        await self._safe_send_text({
            "type": "error", "reason": "approval_unavailable",
            "message": "the server could not record the approval request",
        })
        return False

    async def _receive_text_frame(self, timeout: float) -> dict[str, Any] | None:
        """The next text frame as a dict, or None on a timeout, a
        disconnect, binary, or anything that is not a JSON object."""
        try:
            msg = await asyncio.wait_for(self.ws.receive(), timeout)
        except (asyncio.TimeoutError, WebSocketDisconnect):
            return None
        if msg.get("type") == "websocket.disconnect" or msg.get("text") is None:
            return None
        try:
            frame = json.loads(msg["text"])
        except json.JSONDecodeError:
            return None
        return frame if isinstance(frame, dict) else None

    async def _put_code_back(self, token_hash: str, code: str, entered_at: Any) -> None:
        """A run in which the device made no guess — it declined, timed
        out, went away: the typed code waits for its next visit, as typed
        (the ten minutes still count from the typing)."""
        try:
            async with session_scope() as s:
                await SatelliteApprovalRepository(s).restore_entered_code(
                    self.satellite_id, token_hash, code, entered_at,
                )
        except Exception as e:  # noqa: BLE001
            log.debug("pairing: could not keep the typed code: %s", e)

    async def _prove_approval(self, token_hash: str, code: str, pake: Any,
                              *, entered_at: Any = None, proof_version: int = 1,
                              support_key: Any = None) -> bool:
        """Run the exchange for a code an operator typed (taken off the row
        for this run).

        Order matters: the core sends its ``Y``, the device answers with its
        confirmation, the core checks that in constant time — and only then
        binds the room and sends ITS half (``approval_proof``). A device
        that does not hold the typed code gets nothing it could test codes
        against.

        Only a confirmation that does not check out is a GUESS: it uses the
        typed code up and is counted on the request for the dashboard. A
        run that ends any other way — the device declines
        (``approval_decline``: it is busy with another house's exchange,
        out of budget, or holding this server back), says nothing for
        :data:`APPROVAL_CONFIRM_TIMEOUT_SEC`, or goes away — tested nothing,
        so the code is put back for the next visit and nothing is counted.

        ``proof_version`` 2 (the hello said ``pairing_proof: 2``) binds the
        token this room is about to be bound to into the transcript: a hello
        whose token was swapped on the way makes the device's confirmation
        fail here, so nothing is bound.

        ``proof_version`` 3 binds the hello's ``support_key`` as well (the
        string exactly as received, ``""`` for none), and an approval pins
        that key for the device (``satellites.support_key``): the key the
        operator approved is the one the device holds. An approval by an
        older exchange pins none (and drops a pin left from before)."""
        from domovoi import server_identity as core_identity
        from satellite import pairing_proof

        key_bound = proof_version >= pairing_proof.KEY_BOUND
        bound_key = (support_key if isinstance(support_key, str) else "") if key_bound else None
        try:
            fingerprint = core_identity.load_or_create().fingerprint
            # Four 2048-bit exponentiations: off the event loop.
            exchange = await asyncio.to_thread(
                pairing_proof.ServerExchange, code, pake,
                room_id=self.satellite_id, fingerprint=fingerprint,
                token_hash=token_hash if proof_version >= pairing_proof.TOKEN_BOUND else None,
                support_key=bound_key,
            )
        except (OSError, ValueError) as e:
            await self._put_code_back(token_hash, code, entered_at)
            log.warning("pairing: room=%s cannot run the approval exchange: %s",
                        self._named(), e)
            await self._safe_send_text({
                "type": "error", "reason": "approval_unavailable",
                "message": "the server could not run the approval exchange",
            })
            return False
        await self._safe_send_text({"type": "approval_challenge", "pake": exchange.message})
        frame = await self._receive_text_frame(APPROVAL_CONFIRM_TIMEOUT_SEC)
        kind = frame.get("type") if frame else None
        if kind != "approval_confirm":
            await self._put_code_back(token_hash, code, entered_at)
            log.info(
                "pairing: room=%s the device %s — the typed code waits for its next visit",
                self.satellite_id,
                "declined the exchange for now" if kind == "approval_decline"
                else "did not answer the exchange",
            )
            if kind == "approval_decline":
                await self._safe_send_text({"type": "error", "reason": "approval_declined"})
            return False
        if not exchange.device_proved(frame.get("tag")):
            try:
                async with session_scope() as s:
                    await SatelliteApprovalRepository(s).note_proof_failure(
                        self.satellite_id, token_hash
                    )
            except Exception as e:  # noqa: BLE001
                log.debug("pairing: could not count the failed exchange: %s", e)
            log.warning(
                "pairing: room=%s the device did not confirm the code typed on "
                "the dashboard — the request stays parked", self._named(),
            )
            await self._safe_send_text({
                "type": "error", "reason": "approval_code_mismatch",
                "message": (
                    "the code typed on the dashboard is not this device's — "
                    "type the code it is saying"
                ),
            })
            return False
        try:
            async with session_scope() as s:
                result = await SatelliteApprovalRepository(s).promote_proven(
                    self.satellite_id, token_hash,
                    support_key=_clean_support_key(bound_key),
                )
        except Exception as e:  # noqa: BLE001 — fail closed
            log.warning("pairing: room=%s could not record the approval: %s", self._named(), e)
            result = "error"
        if result != "approved":
            await self._safe_send_text({
                "type": "error", "reason": "approval_unavailable",
                "message": "the approval could not be recorded — the device asks again",
            })
            return False
        await self._safe_send_text({"type": "approval_proof", "tag": exchange.proof})
        self.token_authenticated = True
        log.info(
            "pairing: room=%s APPROVED — the device confirmed the code an "
            "operator typed, and the server proved it to the device",
            self.satellite_id,
        )
        return True

    async def _validate_pairing(self, ctrl: dict[str, Any]) -> bool:
        """Pairing-token WS auth for the hello frame (V002).

        Returns True to ACCEPT the connection, False to REFUSE (the caller
        closes the socket). Only the sha256 of a token is ever compared or
        stored — reusing ``admin_auth.token_sha256`` — so the raw token never
        leaves the Pi's sidecar. The five cases:

          1. token, no pairing row  -> PARK for approval when the device
                                       brings an approval code, or when
                                       ``settings.satellite_pairing_strict``
                                       is on (every first pairing is then a
                                       decision someone makes); otherwise
                                       PAIR (claim the room), accept
          2. token, row hash match  -> accept, bump last_seen_at
          3. token, row hash MISMATCH -> REFUSE (impostor / wrong token)
          4. no token, row EXISTS    -> REFUSE (a paired room requires its token)
          5. no token, no row        -> accept (older/unpaired satellite),
                                        UNLESS ``settings.satellite_pairing_strict``
                                        is on, then REFUSE. Parking needs a
                                        token to bind to, so a tokenless
                                        hello is refused rather than parked.

        Only cases 1 (paired) and 2 set ``token_authenticated``; a socket
        accepted by case 5, or by the lenient fallback when the check itself
        fails, announces only its own room's timers and reminders.

        On a REFUSE we send a text ``error`` frame ({reason:"pairing_rejected"})
        and provision/relay NOTHING — the caller closes the socket.
        """
        raw = ctrl.get("pairing_token")
        presented = raw.strip() if isinstance(raw, str) and raw.strip() else None

        refused: list[bool] = []

        async def _reject(reason_log: str) -> bool:
            # Remembered: a refusal made inside the database session stands
            # even if closing that session then fails.
            refused.append(True)
            await self._read_names()
            log.warning("pairing: REFUSED room=%s — %s", self._named(), reason_log)
            await self._safe_send_text(
                {"type": "error", "reason": "pairing_rejected",
                 "message": "pairing rejected"}
            )
            return False

        # From outside the home network (domovoi/outside_gate.py) only a
        # device already paired: no first pairing, no approval request, no
        # tokenless hello, and no accepting on a failed check.
        scope = getattr(self.ws, "scope", None) or {}
        if scope.get(outside_gate.SCOPE_KEY):
            try:
                async with session_scope() as s:
                    repo = SatellitePairingRepository(s)
                    row = await repo.get_pairing(self.satellite_id)
                    if (presented is not None and row is not None
                            and secrets.compare_digest(row[0], token_sha256(presented))):
                        await repo.touch_last_seen(self.satellite_id)
                        self.token_authenticated = True
                        return True
            except Exception as e:  # noqa: BLE001 — can't check: refused
                log.warning("pairing: couldn't check a room from outside: %s", type(e).__name__)
            outside_gate.note_refusal()
            return await _reject("not an already paired device, from outside the home network")

        # 1.4.0 — a device that proves approvals (``approval_pake``) or asks
        # to withdraw a request (``approval_withdraw``). Outside the try
        # below on purpose: that handler ACCEPTS on an error when strict
        # pairing is off, and nothing about this path may ever fail open.
        if presented is not None and (
            "approval_pake" in ctrl or ctrl.get("approval_withdraw") is True
        ):
            verdict = await self._proof_pairing(ctrl, token_sha256(presented))
            if verdict is not None:
                return verdict

        try:
            async with session_scope() as s:
                repo = SatellitePairingRepository(s)
                row = await repo.get_pairing(self.satellite_id)
                if presented is not None:
                    token_hash = token_sha256(presented)
                    if row is None:
                        # Case 1 — nobody has claimed this room yet.
                        #
                        # A device that presents an approval_code came through
                        # the Wi-Fi setup portal, where the core was never a
                        # participant and so could not preseed a pairing. It
                        # parks for a human instead of claiming the room on
                        # trust: the customer matches the code they saw as the
                        # setup network closed. Without that, whoever guesses a
                        # room_id and connects first wins it.
                        #
                        # A device with NO code is the manual/legacy path and
                        # keeps the historical trust-on-first-use behaviour —
                        # upgrading the server must not strand satellites that
                        # were provisioned by hand.
                        #
                        # CORE-9 — unless strict pairing is on, and then
                        # EVERY first pairing for an unpaired room is a
                        # decision a person makes: bringing a token proves
                        # only that you have a token, not that you are the
                        # device in that room. The core mints a code for a
                        # device that brought none, and the device says it
                        # out loud. Strict is the default (CORE-11);
                        # lenient is only ever a household's own
                        # SATELLITE_PAIRING_STRICT=false.
                        code = ctrl.get("approval_code")
                        code = code.strip() if isinstance(code, str) else None
                        if code or settings.satellite_pairing_strict:
                            return await self._park_for_approval(
                                s, ctrl, token_hash=token_hash, code=code
                            )
                        # Lenient only: while another socket for this device is
                        # live, a first-use token would take its pairing and join
                        # its room. Refused like any pairing refusal; the real
                        # device retries once its old socket has dropped.
                        state = getattr(getattr(self.ws, "app", None), "state", None)
                        live = (getattr(state, "active_satellites", None) or {}).get(
                            self.satellite_id)
                        if live is not None and live is not self:
                            return await _reject(
                                "first-use token while the device's socket is live")
                        await repo.pair(self.satellite_id, token_hash)
                        log.info(
                            "pairing: room=%s paired (trust-on-first-use)",
                            self.satellite_id,
                        )
                        self.token_authenticated = True
                        return True
                    if secrets.compare_digest(row[0], token_hash):
                        # Case 2 — token matches the paired hash.
                        await repo.touch_last_seen(self.satellite_id)
                        self.token_authenticated = True
                        return True
                    # Case 3 — a token, but the WRONG one.
                    join_problems.paired_elsewhere(self.satellite_id)
                    return await _reject("pairing_token mismatch (possible impostor)")
                # No token presented.
                if row is not None:
                    # Case 4 — a paired room must present its token; a
                    # tokenless impostor must not take over.
                    join_problems.paired_elsewhere(self.satellite_id)
                    return await _reject(
                        "paired room connected without a pairing_token "
                        "(possible impostor)"
                    )
                # Case 5 — no token, no row.
                if settings.satellite_pairing_strict:
                    join_problems.no_key(self.satellite_id)
                    return await _reject(
                        "no pairing_token and strict pairing is enabled"
                    )
                # Accepted, but not token-authenticated: it hears only its
                # own room's timers and reminders.
                log.info(
                    "pairing: room=%s connected without a token "
                    "(older/unpaired; strict pairing off)",
                    self.satellite_id,
                )
                return True
        except Exception as e:
            # A DB hiccup must not silently strip auth from a paired room, but
            # it also must not break a tokenless older fleet. Bias to the
            # configured posture: strict (the default) → fail closed;
            # lenient (the household opted out) → keep a tokenless older
            # fleet working and accept, unauthenticated.
            if _is_missing_pairing_table(e):
                # Almost always a not-yet-applied migration. Warn ONCE with an
                # actionable hint instead of once per hello for every room.
                global _pairing_table_warned
                if not _pairing_table_warned:
                    _pairing_table_warned = True
                    log.warning(
                        "pairing: the satellite_pairings table is missing — "
                        "run DB migrations (docker compose run --rm flyway) to "
                        "enable pairing. Accepting connections meanwhile "
                        "(strict=%s).",
                        settings.satellite_pairing_strict,
                    )
            else:
                log.warning(
                    "pairing: validation error for room=%s: %s",
                    self._named(), type(e).__name__,
                )
                log.debug("pairing: the validation error: %s", shown(e, 300))
            if refused:
                return False
            # A check that couldn't run never puts a newcomer in a connected
            # satellite's place.
            state = getattr(getattr(self.ws, "app", None), "state", None)
            live = (getattr(state, "active_satellites", None) or {}).get(self.satellite_id)
            if live is not None and live is not self:
                return False
            return not settings.satellite_pairing_strict

    async def _bind_room(self) -> bool:
        """Put this device in its room (1.5.0): ``satellites.room_id`` as
        the server assigned it. A device the house has no row for yet (a
        tokenless one, strict pairing off) is in the room of its own id, as
        before rooms held several devices. A tokenless device may be a room
        on its own but never join a room that already has a device
        (owner answer Q13): any LAN host can open a socket under a name.
        False refuses the connection (the error frame is sent here)."""
        reg = room_devices.registry(self.ws.app)
        room: str | None = None
        try:
            async with session_scope() as s:
                room = await SatellitesRepository(s).room_of(self.satellite_id)
                row = await RoomsRepository(s).get(room or self.satellite_id)
            # Read here, before `ready` waits on it: `ready.room` costs the
            # handshake no further round trip.
            self._room_row = row
        except Exception as e:  # noqa: BLE001 — fall back to the device's own room
            log.warning("rooms: could not read %s's room: %s", self.satellite_id, e)
            room = reg.room_of(self.satellite_id)
        self.room_id = room or self.satellite_id
        if not self.token_authenticated:
            others = [d for d in reg.devices_in(self.room_id) if d != self.satellite_id]
            if not others:
                try:
                    async with session_scope() as s:
                        others = [
                            d["satellite_id"]
                            for d in await SatellitesRepository(s).in_room(self.room_id)
                            if d["satellite_id"] != self.satellite_id
                        ]
                except Exception as e:  # noqa: BLE001
                    log.debug("rooms: room check for %s failed: %s", self.satellite_id, e)
            if others:
                log.warning(
                    "rooms: REFUSED tokenless %s — room %s already has a device",
                    self.satellite_id, self.room_id,
                )
                await self._safe_send_text({
                    "type": "error", "reason": "tokenless_shared_room",
                    "message": "a device without a pairing key can't join a room "
                               "that already has one",
                })
                return False
        reg.note(self.satellite_id, self.room_id)
        return True

    async def _room_info(self, *, reread: bool = False) -> dict[str, Any]:
        """``ready.room`` and the ``room`` frame: the room this device is
        in, its name, and whether other devices share it. ``reread``: look
        again (after a move) rather than use what `_bind_room` read."""
        row = self._room_row
        if reread or row is None or row.get("room_id") != self.room_id:
            row = None
            try:
                async with session_scope() as s:
                    row = await RoomsRepository(s).get(self.room_id)
            except Exception as e:  # noqa: BLE001
                log.debug("rooms: name of %s unreadable: %s", self.room_id, e)
            self._room_row = row
        shared = room_devices.registry(self.ws.app).is_shared(self.room_id)
        if row is not None:
            shared = shared or int(row["satellites"]) > 1
        # No row read (the database blinked): no name, never the id in its
        # place. A device shows an id as the room's name otherwise ("kitchen_2"
        # on a phone that says "This phone is in the Kitchen"); it keeps the
        # name it last had for this room id instead.
        name = row["name"] if row is not None else None
        claims = wake_claims.arbiter(self.ws.app)
        try:
            await claims.refresh_links()
        except Exception as e:  # noqa: BLE001 — the links read again next time
            log.debug("rooms: hear-links unreadable: %s", e)
        claim = shared or claims.claim_flag(self.room_id)
        self._claim_flag_sent = claim
        return {"room_id": self.room_id, "name": name, "shared": shared, "claim": claim}

    async def push_claim_flags(self) -> None:
        """``room.claim`` may have changed for other live devices (this one
        joined or moved): each 1.5.0 device whose flag differs from what it
        was told hears its ``room`` frame again (same room, new flag)."""
        claims = wake_claims.arbiter(self.ws.app)
        reg = room_devices.registry(self.ws.app)
        for sess in list(reg.satellites.values()):
            if sess is self or not getattr(sess, "knows_rooms", False):
                continue
            told = getattr(sess, "_claim_flag_sent", None)
            if told is None or told == claims.claim_flag(sess.room_id):
                continue
            await sess._safe_send_text({"type": "room", "room": await sess._room_info()})

    def swallow_stream_tail(self) -> None:
        """A quiet stream of this device was let go while it was still
        sending (wake_claims): what follows, up to its `quiet_end`, goes
        nowhere. Bounded, for a device that never sends one."""
        self._call_swallow_until = max(
            self._call_swallow_until, time.monotonic() + CALL_DROPPED_STREAM_SEC)

    def room_speech_playing(self) -> bool:
        """This device's latest answer or announcement is still playing on
        the room's synced playout (wake_claims: a wake now is a barge-in)."""
        if self._room_play_end_us <= 0:
            return False
        from domovoi.room_playout.clock import now_us
        return now_us() < self._room_play_end_us

    def mic_moved(self) -> None:
        """Another device's stream of this turn was picked (wake_claims):
        the copy transcribed from this capture early, and an early commit
        judged on it, are of the wrong audio."""
        self._discard_speculation()
        self._commit_on = False

    def _reply_via_room(self) -> bool:
        """Whether this device's answer plays on the room's synced playout:
        the room holds another live device, and a device of the room plays
        room audio. A device that can't (an older one) then stays silent:
        it plays the room's sound only when it is the room's only device.
        A room with one device keeps the direct path (no playout delay)."""
        # Nor while another satellite of the room is on a call: the playout
        # would put the answer on its speaker too.
        if self.conversational_mode or self._room_has_call():
            return False
        if not room_sound.synced_speakers(self.ws.app, self.room_id):
            return False
        return len(room_devices.registry(self.ws.app).speakers(self.room_id)) > 1

    async def _send_pcm(self, chunk: bytes) -> None:
        """One chunk of the answer: to the room's playout while the
        response says `room_audio`, else down this socket."""
        # Before the send: `_neighbour_speaking`.
        self._sending_audio_at = self._reply_audio_at = time.monotonic()
        if self._room_reply:
            pl = self.ws.app.state.room_playout
            start, end = pl.say(self.room_id, chunk, self._room_reply_rate or 16_000)
            self._room_play_end_us = end
            # Music held for the turn comes back under the first word.
            room_sound.speech_starts(self.ws.app, self.room_id, start)
            return
        await self.ws.send_bytes(chunk)

    def _wake_ack_key(self) -> tuple[str, Any]:
        """The budget is the room's, for each call: every satellite of the
        room spends from it, so a room of several can't add budgets up."""
        holder = dropin_common.call_holder(self.ws.app, self.room_id)
        return (self.room_id, getattr(holder, "_dropin_token", None))

    def _wake_ack_holds(self) -> "deque[list[Any]]":
        """The room's recent wake holds in this call, as ``[from, until,
        session]``. Kept on the app, so a reconnect doesn't start a new
        budget."""
        state = self.ws.app.state
        holds = getattr(state, "wake_ack_holds", None)
        if holds is None:
            holds = state.wake_ack_holds = {}
        return holds.setdefault(self._wake_ack_key(), deque())

    def _hold_for_wake_ack(self) -> None:
        """A wake claim was granted: its greeting or chime plays now."""
        now = time.monotonic()
        key = self._wake_ack_key()
        spans = self._wake_ack_holds()
        holds = self.ws.app.state.wake_ack_holds
        # Calls that are over and done with.
        for old in [k for k, v in holds.items()
                    if k != key and (not v or v[-1][1] < now - WAKE_ACK_WINDOW_SEC)]:
            del holds[old]
        while spans and spans[0][1] < now - WAKE_ACK_WINDOW_SEC:
            spans.popleft()
        if spans and spans[-1][1] > now:
            spans[-1][1] = now  # the new hold takes its place
        left = WAKE_ACK_BUDGET_SEC - sum(span[1] - span[0] for span in spans)
        if left <= 0:
            self._wake_ack_until = 0.0
            state = self.ws.app.state
            warned = getattr(state, "wake_ack_warned", None)
            if warned is None:
                warned = state.wake_ack_warned = {}
            last = warned.get(self.room_id)
            if last is None or now - last >= WAKE_ACK_WINDOW_SEC:
                warned[self.room_id] = now
                log.warning("room %s: too many wake words; the call here is no longer muted for them",
                            self.room_id)
            return
        self._wake_ack_until = now + min(WAKE_ACK_HOLD_SEC, left)
        spans.append([now, self._wake_ack_until, self])
        self._wake_ack_spans = spans

    def _wake_ack_over(self) -> None:
        """Its capture opened: what is left of its hold isn't spent, though
        another satellite's sound still playing is."""
        now = time.monotonic()
        spans = getattr(self, "_wake_ack_spans", None)
        if self._wake_ack_until > now and spans and spans[-1][2] is self:
            others = [getattr(s, "_wake_ack_until", 0.0)
                      for _a, _b, s in spans if s is not self]
            spans[-1][1] = max(now, min(spans[-1][1], max(others, default=now)))
        self._wake_ack_until = 0.0

    def _neighbour_speaking(self, now: float) -> bool:
        """Another satellite of this room is saying something (a wake
        greeting or chime, a reply, a question, an announcement): this
        microphone, on a call, would carry it to the far end, so it isn't
        relayed until that is over. What a person then says to that satellite
        is said in the room, and the call hears it."""
        state = self.ws.app.state
        live = getattr(state, "active_satellites", None) or {}
        speaker = (getattr(state, "active_sessions", None) or {}).get(self.room_id)
        for sess in (speaker, *live.values()):
            if sess is None or sess is self or getattr(sess, "room_id", None) != self.room_id:
                continue
            if now < getattr(sess, "_wake_ack_until", 0.0):
                return True
            heard_until = max(getattr(sess, "_playout_until", 0.0),
                              getattr(sess, "_sending_audio_at", 0.0))
            if now < heard_until + CALL_ALARM_TAIL_SEC:
                return True
            playing = getattr(sess, "room_speech_playing", None)
            if playing is not None and playing() is True:
                return True
        return False

    def _cut_room_speech(self) -> None:
        """A barge-in from this device: the room's synced answer stops on
        every speaker (single rooms have none playing)."""
        if self.room_speech_playing() or self._room_reply:
            self._room_play_end_us = 0.0
            pl = getattr(self.ws.app.state, "room_playout", None)
            if pl is not None and self.room_id in pl.streamers:
                pl.cut_speech(self.room_id)

    async def moved_to(self, room_id: str) -> None:
        """The admin moved this device (the registry already rebound it).
        A 1.5.0 client hears a ``room`` frame and carries on; an older one
        is closed 1001 and comes back into its new room on reconnect."""
        if self.knows_rooms:
            if getattr(self, "_wake_room", None) not in (None, self.room_id):
                # Its wake facts move with it (TURN-23): the old room's hold
                # is let go (cleared if it was the last), and the new room
                # gets the words this device runs. It says no second hello.
                self._write_wake_facts()
            if not settings.use_stubs:
                try:
                    from domovoi.mpd_provisioner import ensure_room
                    await ensure_room(self.room_id)
                except Exception as e:  # noqa: BLE001 — music only
                    log.warning("MPD provisioning failed for room=%s: %s", self.room_id, e)
            await self._safe_send_text({"type": "room", "room": await self._room_info(reread=True)})
            await self.push_claim_flags()
            return
        await self._close_quietly(1001)

    async def _persist_sat_type(self, sat_type: str) -> None:
        """Best-effort upsert of an EXPLICIT hello ``sat_type`` into the
        `satellites` inventory table (V003) so the dashboard renders the
        right type for offline satellites. Never raises — a DB hiccup or a
        not-yet-applied migration must not break the connect."""
        try:
            async with session_scope() as s:
                await SatellitesRepository(s).upsert_type(self.satellite_id, sat_type)
        except Exception as e:
            if _is_missing_satellites_table(e):
                global _satellites_table_warned
                if not _satellites_table_warned:
                    _satellites_table_warned = True
                    log.warning(
                        "satellites: the satellites table is missing — run DB "
                        "migrations (docker compose run --rm flyway) to persist "
                        "satellite types. Continuing without persistence."
                    )
            else:
                log.warning(
                    "satellites: sat_type persist failed for room=%s: %s",
                    self.satellite_id, e,
                )

    async def _persist_board(self, board: str) -> None:
        """Best-effort upsert of the hello's ``board`` into the `satellites`
        inventory row (V003), like :meth:`_persist_sat_type`: approval
        keeps it too (``SatelliteApprovalRepository.approve``), so the
        dashboard names the device kind while it is offline. Never raises."""
        try:
            async with session_scope() as s:
                await SatellitesRepository(s).upsert_board(self.satellite_id, board)
        except Exception as e:
            if _is_missing_satellites_table(e):
                global _satellites_table_warned
                if not _satellites_table_warned:
                    _satellites_table_warned = True
                    log.warning(
                        "satellites: the satellites table is missing — run DB "
                        "migrations (docker compose run --rm flyway) to persist "
                        "satellite boards. Continuing without persistence."
                    )
            else:
                log.warning(
                    "satellites: board persist failed for room=%s: %s",
                    self.satellite_id, e,
                )

    async def _restore_room_voice(self) -> str | None:
        """For a device that keeps no voice of its own: the voice the server
        keeps for this room (V031, domovoi/room_voice.py), put where every
        synthesis of this room's speech reads it. None (the server's own
        voice) when none is kept or it can't be read. Never raises."""
        voice: str | None = None
        try:
            async with session_scope() as s:
                voice = await SatellitesRepository(s).room_voice(self.room_id)
        except Exception as e:  # noqa: BLE001 - speak in the server's voice
            log.warning("room voice: could not read %s's voice: %s", self.room_id, e)
        voice = await self._registered_voice(voice)
        voices = self.ws.app.state.satellite_voice
        if voice:
            voices[self.room_id] = voice
            from domovoi.speech_warmup import schedule_room_voice_warm_up

            schedule_room_voice_warm_up(voice)
        else:
            voices.pop(self.room_id, None)
        return voice

    async def _registered_voice(self, name: str | None) -> str | None:
        """``name`` while the voices registry still has it, else None: a
        renamed or removed voice has no clips to mirror, and the room speaks
        in the server's voice anyway (``resolve_voice``). The name as given
        when the registry can't be read."""
        if not name:
            return None
        from domovoi.db.repositories import VoicesRepository

        try:
            async with session_scope() as s:
                row = await VoicesRepository(s).get_by_name(name)
        except Exception as e:  # noqa: BLE001
            log.debug("room voice: registry unreadable for %r: %s", name, e)
            return name
        return row["name"] if row else None

    def _pi_action_fields(self, pi_action: str | None, pi_action_arg: str | None) -> dict[str, Any]:
        """The `pi_action` fields of a `response_end`, as declared."""
        action, arg = self._declared_pi_action(pi_action, pi_action_arg)
        if action is None:
            return {}
        return {"pi_action": action, **({"pi_action_arg": arg} if arg is not None else {})}

    def _declared_pi_action(
        self, pi_action: str | None, pi_action_arg: str | None
    ) -> tuple[str | None, str | None]:
        """The `pi_action` a `response_end` may carry to this device: as
        given, or ``(None, None)`` when the ability behind it
        (:data:`satellite_abilities.PI_ACTION_ABILITY`) was not declared.
        The handlers refuse these for such a room up front; this is the
        backstop for one that didn't. A Pi keeps every action."""
        needed = satellite_abilities.PI_ACTION_ABILITY.get(pi_action or "")
        if needed is not None and not self.abilities.allows(needed):
            log.warning(
                "room %s did not declare %r: dropping pi_action %r",
                self.room_id, needed, pi_action,
            )
            return None, None
        return pi_action, pi_action_arg

    def _require(self, ability: str, frame: str) -> None:
        """Raise :class:`NotDeclared` (nothing is sent) when this device's
        hello didn't declare ``ability``. Always passes for a hello without
        `supports`: a Pi gets every frame it always got."""
        if not self.abilities.allows(ability):
            raise NotDeclared(self.room_id, ability, frame)

    async def _on_control(self, ctrl: dict[str, Any]) -> None:
        t = ctrl.get("type")
        if t == "hello" and getattr(self, "_ready_sent", False):
            # One hello per connection (round 7 R7-SAT-2). A second one on a
            # live socket would re-run the setup below and put the support
            # frames' replay floor (support_rx_seq) back to 0, so frames the
            # satellite already sent would verify again. Nothing of this
            # session changes: the socket is closed, and a real satellite
            # reconnects with its own fresh hello.
            log.warning("ws %s sent a second hello on a live connection; closing", self._named())
            await self._safe_send_text({
                "type": "error", "reason": "hello_repeated",
                "message": "a connection sends one hello; reconnect to start again",
            })
            self._pairing_refused = True  # the receive loop stops reading
            await self._close_quietly(1008)
            return
        if t == "hello":
            # ── Pairing-token validation (V002) ──────────────────────────
            # Trust-on-first-use WS auth: verify (or claim) this room's
            # pairing before we cache anything or treat the socket as this
            # room's satellite. A refusal closes the connection and skips all
            # provisioning/caching below — an impostor gets nothing.
            named = ctrl.get("satellite_id")
            if named is not None and named != self.satellite_id:
                # 1.5.0: the hello may name the device; it is the path's id
                # or nothing. A device never speaks for another one.
                log.warning("hello: path %s named another satellite_id; refused", self._named())
                await self._safe_send_text({
                    "type": "error", "reason": "satellite_id_mismatch",
                    "message": "the hello's satellite_id is not the one in the path",
                })
                self._pairing_refused = True
                await self._close_quietly(1008)
                return
            self.knows_rooms = named is not None
            if not await self._validate_pairing(ctrl) or not await self._bind_room():
                self._pairing_refused = True
                await self._close_quietly(1008)
                return
            self.mic_enabled = bool(ctrl.get("mic_enabled", True))
            # What this device can do (S0, 2026-10-12): `supports`, unioned
            # with the boolean keys below. Without `supports` (every Pi) the
            # result allows exactly what the core has always sent, and the
            # three negotiated behaviours (full duplex, speech pause,
            # capture control) come from their booleans as before.
            self.abilities = satellite_abilities.from_hello(ctrl, room_id=self.room_id)
            # The nonce a support-session satellite sends with every hello:
            # the core signs it into each support frame for this connection
            # (domovoi/support_sessions.py), so none replays onto another.
            nonce = ctrl.get("support_nonce")
            self.support_nonce = (
                nonce if isinstance(nonce, str) and re.fullmatch(r"[0-9a-f]{32}", nonce) else None)
            # And the public half of its support key: the frames it sends
            # about a session are checked against it, once an admin has
            # pinned it (domovoi/support_sessions.py).
            from domovoi import support_sessions

            self.support_key = support_sessions.clean_key(ctrl.get("support_key"))
            self.support_rx_seq = 0
            raw_board = ctrl.get("board")
            self.board = satellite_abilities.clean_board(raw_board)
            # A phone in room mode says whether it is a phone or a tablet
            # (1.5.0); an older app says nothing and is a phone. Only a
            # room-mode board has one: the rooms API's `kind` follows it.
            # Kept by satellite id after a disconnect (like the wake word),
            # so an offline tablet keeps its icon until the core restarts.
            self.form_factor = (
                satellite_abilities.clean_form_factor(ctrl.get("form_factor"))
                if self.board in ROOM_PHONE_BOARDS else None)
            factors = getattr(self.ws.app.state, "satellite_form_factor", None)
            if factors is None:
                factors = self.ws.app.state.satellite_form_factor = {}
            if self.form_factor is None:
                factors.pop(self.satellite_id, None)
            else:
                factors[self.satellite_id] = self.form_factor
            # Stored settings the satellite could not use (it runs on its
            # profile's default for them): shown on the dashboard's row.
            from domovoi.satellite_health import clean_notes
            self.settings_ignored = clean_notes(ctrl.get("settings_ignored"))
            if self.settings_ignored:
                # The device's own words: a warning only once it proved its key.
                say = log.warning if self.token_authenticated else log.info
                say("hello: room=%s ignored settings: %s", self.room_id,
                    "; ".join(self.settings_ignored))
            if raw_board is not None and self.board is None:
                log.warning(
                    "hello: room=%s sent a board that is not a short slug — ignored",
                    self.room_id,
                )
            if self.abilities.declared:
                log.info(
                    "hello: room=%s board=%s supports=%s", self.room_id,
                    self.board, ",".join(self.abilities.declared_list() or []) or "-",
                )
            # Cache whether this room's board has on-chip AEC (full duplex),
            # so drop-in / open-mic gating can refuse a no-AEC board rather
            # than let it howl. Cleared on disconnect.
            # Its Mute first: from the next line on a call may pick it.
            await mic_state.recall(self)
            # From here the facts cached under this id are this session's.
            self._hold_device_facts()
            self.ws.app.state.satellite_full_duplex[self.satellite_id] = (
                self.abilities.allows("full_duplex")
            )
            # Cache the code version the Pi recorded after its last
            # satellite-code sync (None if never synced), so the dashboard can
            # flag satellites behind the core's SHA. Cleared on
            # disconnect.
            synced_sha = _clean_synced_sha(ctrl.get("synced_sha"))
            self.ws.app.state.satellite_synced_sha[self.satellite_id] = synced_sha
            self._said_version = synced_sha  # this connection's own (link_history)
            # The wake word this room answers to (its effective slug: a word
            # pushed from the dashboard, else its configured one), for the
            # user manual's "say ..." (GET /api/satellites wake_word). Kept
            # after a disconnect, unlike the live caches around it: it is
            # the room's last known word, and an offline room still has one.
            wake = _clean_wake_slug(ctrl.get("wake_word"))
            self.wake_word_reported = wake
            if wake is not None:
                words = getattr(self.ws.app.state, "satellite_wake_word", None)
                if words is None:
                    words = self.ws.app.state.satellite_wake_word = {}
                words[self.room_id] = wake
            # The household's default wake word, for a room seen for the
            # first time (or one still waiting for it): pushed like a
            # trained word. Rooms that already existed are never touched
            # (domovoi/wake_default.py). In its own task: a download never
            # holds up the hello.
            # Several words per room (1.4.0, domovoi/wake_default.py): the
            # words the device listens for and how many it can run. A
            # device that doesn't say runs one, and is sent one.
            self.wake_words_reported = wake_default.reported_words(ctrl.get("wake_words"))
            self.wake_max = wake_default.device_max(ctrl.get("wake_words_max"))
            self._write_wake_facts()
            self._apply_wake_default(wake)
            # An upgrade the core asked this room for is over: the code
            # version it came back on says how it went
            # (domovoi/satellite_upgrades.py).
            upgrades = getattr(self.ws.app.state, "satellite_upgrades", None)
            if upgrades:
                satellite_upgrades.on_hello(
                    upgrades, self.satellite_id, synced_sha, time.time()
                )
            # Cache the satellite type and whether voice input is running.
            # Both are OPTIONAL hello fields (absent on older clients) and
            # default to the historical behavior: a voice satellite with a
            # live mic. Cleared on disconnect.
            raw_sat_type = ctrl.get("sat_type")
            if raw_sat_type is not None and raw_sat_type not in ("voice", "video"):
                say = log.warning if self.token_authenticated else log.info
                say(
                    "hello: room=%s reported unknown sat_type %r — treating as "
                    "'voice'", self.room_id, raw_sat_type,
                )
                raw_sat_type = None
            self.ws.app.state.satellite_sat_type[self.satellite_id] = (
                raw_sat_type or "voice"
            )
            self.ws.app.state.satellite_mic_enabled[self.satellite_id] = bool(
                ctrl.get("mic_enabled", True)
            )
            # Optional, absent on older clients: this satellite reports its
            # own pauses and last voiced frame, and honours `end_capture`
            # (see the module docstring).
            # A `supports` list naming them counts the same as the booleans.
            self._speech_hints = self.abilities.allows("speech_pause")
            self._capture_control = self.abilities.allows("capture_control")
            # A satellite from before 06f486b drops the audio of every
            # announcement after a reconnect (its stop_playback latch stays
            # set) while the core records it as spoken — and a reconnect is
            # exactly when a timer's grace delivery lands. Its hello lacks
            # this flag; say so once per connection, next to the release
            # note's "Upgrade each satellite". A device that declares
            # `supports` without it is simply never sent an announcement.
            if not self.abilities.declared and not ctrl.get("announce_after_session_end"):
                log.warning(
                    "room %s runs satellite code without the announcement fix: "
                    "timer and reminder announcements after a reconnect will be "
                    "silent until %s is upgraded", self.room_id, self.room_id,
                )
            # The record the previous life of this satellite's process left
            # behind (its last health sample, the failed connects it saw
            # while disconnected, why it exited), carried by a satellite from
            # 2026-10-09 on until a ready acknowledges it. Absent on older
            # clients. Best-effort and never a refusal.
            prev_health = ctrl.get("prev_health")
            if prev_health is not None and self.token_authenticated:
                try:
                    await self._accept_outage_report(prev_health)
                except Exception as e:  # noqa: BLE001
                    log.warning("prev_health from %s not recorded: %s", self.room_id, e)
            # Persist the type for offline dashboard display — but ONLY when
            # the frame carried it explicitly, so an old client that omits
            # the field never resets an adoption-preseeded row to 'voice'.
            if raw_sat_type is not None:
                await self._persist_sat_type(raw_sat_type)
            # Same rule for the board: persisted when the hello names one,
            # never cleared by a hello that doesn't (no Pi sends it today,
            # and USB adoption's board must survive their hellos).
            if self.board is not None:
                await self._persist_board(self.board)
            return
        if t == "ping":
            await self._safe_send_text({"type": "pong"})
            return
        if t == "wake_claim":
            self._mute_heard = False
            await mic_state.woke(self)
            # A device claims only once its earlier stream is over: what
            # comes now is new (frames arrive in order).
            self._call_swallow_until = 0.0
            # One turn per wake word (1.5.0): answered at once. A device
            # that never declared the ability is ignored quietly (an
            # `error` would end its turn).
            if self.abilities.allows(wake_claims.ABILITY) and self.mic_enabled:
                grant = await wake_claims.arbiter(self.ws.app).on_claim(self, ctrl)
                if grant.get("role") == "owner":
                    # The greeting or chime plays before the capture opens.
                    self._hold_for_wake_ack()
                    # The room's synced music falls silent for the turn.
                    room_sound.turn_started(self.ws.app, self.room_id)
                    # The models start loading now, if they aren't, beside
                    # the listening (Memory use, domovoi/smart_memory.py):
                    # once per house; a quiet claim never preloads.
                    smart_memory.preload("wake word")
            return
        if t == "mic_state":
            if self.abilities.allows(mic_state.ABILITY) and isinstance(ctrl.get("muted"), bool):
                await mic_state.heard(self, ctrl["muted"])
                mic_state.reported(self)
            return
        if t == "quiet_end":
            self._call_swallow_until = 0.0
            if ctrl.get("reason") == "muted":
                await self._on_device_muted()
            if ctrl.get("reason") in ("muted", "call"):
                self._cancelled_tail_bytes = CANCELLED_TAIL_BYTES
            wake_claims.arbiter(self.ws.app).on_quiet_end(self, ctrl)
            return
        if t == "capture_cancel":
            # Every form, whatever it turns out to end: audio behind it is
            # from before the cancel.
            self._cancelled_tail_bytes = CANCELLED_TAIL_BYTES
            # Read before the mute ends the call.
            in_call = self.dropin_peer is not None
            if ctrl.get("reason") == "muted":
                await self._on_device_muted()
            if self.abilities.allows(wake_claims.ABILITY):
                await self._on_capture_cancel(ctrl, in_call=in_call)
            return
        if t == "utterance_start":
            self._wake_ack_over()  # its wake sound is over
            # Frames arrive in order: nothing older can follow this.
            self._cancelled_tail_bytes = 0
            self._tail_until = 0.0
            self._call_swallow_until = 0.0
            self._hang_up_only = False
            self._dup_capture = False
            self._dropped_followup_utt = None
            # Speaking again: nothing to say about a command a timer took.
            self._timer_took_capture = False
            self._timer_owes_reply = self._timer_owes_line = False
            self._timer_mic_muted_until = 0.0
            if ctrl.get("trigger") in ("wake_word", "barge_in", "push_to_talk"):
                self._mute_heard = False
                await mic_state.woke(self)
            elif self._mute_heard and ctrl.get("trigger") in ("followup", "chat"):
                # A satellite not yet upgraded may go on listening after its
                # Mute: none of it is used until a wake word.
                await self._drop_followup_capture(ctrl.get("utt"), why="the microphone was muted")
                return
            if self.dropin_peer is not None and ctrl.get("trigger") == "followup":
                # A follow-up listen during a call (a question's flag left
                # armed on the satellite from before the call): the call
                # owns this room's microphone, so nothing of it becomes a
                # turn and its audio stays in the relay.
                await self._drop_followup_capture(ctrl.get("utt"), why="the room is in a drop-in")
                return
            if self.dropin_peer is not None and ctrl.get("trigger") != "wake_clip":
                claim = wake_claims.clean_claim_id(ctrl.get("claim"))
                opening = (self._call_opening
                           or getattr(self, "_dropin_awaiting_ready", False) is True)
                if claim is not None and claim == self._call_dropped_claim:
                    # Woken before the call, not a command said in it.
                    self.utterance_active = True
                    self._utt_id = ctrl.get("utt")
                    self.audio_buf.clear()
                    self._last_audio_at = time.monotonic()
                    self._dup_capture = True
                    self._dup_until = time.monotonic() + CALL_DROPPED_CAPTURE_SEC
                    if self._capture_control and ctrl.get("utt") is not None:
                        await self._safe_send_text({"type": "end_capture", "utt": ctrl.get("utt")})
                    return
                # A wake while the call opens (over "Dropping in on …", or
                # just before): heard, but only "hang up" is acted on.
                self._hang_up_only = opening
            if not await wake_claims.arbiter(self.ws.app).on_capture_start(self, ctrl):
                # Another device's turn is capturing in this room's group:
                # this capture is its duplicate. Nothing of it is kept.
                self._dup_capture = True
                self._dup_until = math.inf
                self.utterance_active = True
                self._utt_id = ctrl.get("utt")
                self.audio_buf.clear()
                self._last_audio_at = time.monotonic()
                if self._capture_control and ctrl.get("utt") is not None:
                    await self._safe_send_text({"type": "end_capture", "utt": ctrl.get("utt")})
                return
            if self._response_task and not self._response_task.done():
                self._cut_room_speech()
            # The room's synced music falls silent for the turn (a device
            # that claimed nothing, or a lone room's).
            room_sound.turn_started(self.ws.app, self.room_id)
            self._clock = _CaptureClock(
                start_rx=time.perf_counter(),
                sat_start=_sat_clock(ctrl, "backlog_ms", "wake_ms"),
            )
            if ctrl.get("trigger") == "barge_in":
                # Talked over once the turn had sent its music_start (its
                # last steps may still be running): music it started
                # moments ago doesn't start after all (TURN-18). A cancel
                # before that point undoes it inside the turn.
                self._undo_late_music_start()
                self._barged_task = self._response_task
            self._turn_music_start = None
            if self._response_task and not self._response_task.done():
                self._response_task.cancel()
            self._cut_announcement()
            # The question a reply asked is being answered (or talked over).
            self._followup_hold_until = 0.0
            self._last_audio_at = time.monotonic()
            self.utterance_active = True
            # From the wake word on, a background job (a video being
            # watched in chat) holds off: this capture counts as voice
            # activity while it is live (domovoi/voice_activity.py).
            voice_activity.watch_capture(self)
            # A device that doesn't claim: the models start loading here,
            # if they aren't (domovoi/smart_memory.py; joins a preload a
            # claim already started). Never for a duplicate capture.
            if ctrl.get("trigger") in ("wake_word", "push_to_talk", "barge_in"):
                smart_memory.preload("capture start")
            self.dropped_overflow = False
            self.audio_buf.clear()
            # Latch the trigger now; utterance_end reads it to decide
            # clip-vs-command (immune to wake_recording flipping mid-utterance).
            self._utterance_trigger = ctrl.get("trigger")
            # The wake word's peak score (satellite/wake_gate.py), kept with
            # the turn's history row (V044). An older satellite sends none.
            self._wake_score = overheard.wake_score(ctrl.get("wake_score"))
            # Which of the room's words fired (V063), likewise; logged so
            # the core's journal says what woke the room.
            self._wake_fired = (wake_default.clean_slug(ctrl.get("wake_word"))
                                if ctrl.get("trigger") == "wake_word" else None)
            if self._wake_fired:
                log.info("stream %s: woken by %r%s", self.room_id, self._wake_fired,
                         f" (score {self._wake_score:.2f})" if self._wake_score is not None else "")
            self._utterance_in_call = self.dropin_peer is not None
            self._utt_id = ctrl.get("utt")
            self._utt_room_id = self.room_id
            self._reset_utterance_tracking(self._utterance_trigger)
            self._fastlane = fast_lane.open_capture(
                self.room_id, self._utterance_trigger,
                previous=self._fastlane, chat=self.conversational_mode,
            )
            return
        if t in ("speech_pause", "speech_resume"):
            # Pause hints from a satellite that declared them in its hello
            # (and only ever sent because `ready.features` listed them).
            # Anything stale or from an undeclared sender is dropped quietly
            # — never the unknown-type error, which ends the turn on a Pi.
            self._on_speech_hint(t, ctrl)
            return
        if t in ("utterance_end", "noisy_capture"):
            # The capture a timer dropped is over on the satellite.
            self._timer_mic_muted_until = 0.0
        if t == "utterance_end":
            self._tail_until = 0.0
            if self._dup_capture:
                self._dup_capture = False
                self.utterance_active = False
                self.audio_buf.clear()
                await self._safe_send_text({
                    "type": "response_end", "interrupted": True,
                    "expect_followup": False, "ignored": True, "duplicate": True,
                })
                return
            if not self.utterance_active:
                dropped = self._dropped_followup_utt
                if dropped is not None and (dropped == "?" or ctrl.get("utt") == dropped):
                    # The end of a follow-up capture a drop-in took the mic
                    # from: no turn, just let the satellite stop waiting —
                    # the Python satellite with the silent response, any
                    # other device with the bare end that answers a blank
                    # capture.
                    self._dropped_followup_utt = None
                    if self._timer_owes_reply and self._announce_lock.locked():
                        return  # the timer being said is the answer
                    if self._timer_took_capture and self.dropin_peer is None:
                        # Outside a call the alarm itself was the answer:
                        # anything more would cut into it.
                        await self._end_turn_taken_by_timer()
                        return
                    self._timer_owes_reply = False
                    if self._needs_reply_release():
                        await self._release_reply_wait_in_call()
                    else:
                        await self._safe_send_text({
                            "type": "response_end", "interrupted": False,
                            "expect_followup": False,
                        })
                    return
                # Late for a capture this server ended early (or a stray).
                self._note_late_utterance_end(ctrl)
                return
            # The turn's clock starts here: everything the person waits
            # for after the satellite stops listening (turn_timings.total_ms).
            received_at = time.perf_counter()
            self.utterance_active = False
            clock = self._take_clock(
                end_rx=received_at, end_sat=_sat_clock(ctrl, "sat_ms", "backlog_ms"),
            )
            if self._fastlane is not None:
                self._fastlane.finish(ended_at=received_at)
            pcm = bytes(self.audio_buf)
            self.audio_buf.clear()
            trigger = self._utterance_trigger
            self._utterance_trigger = None
            in_call = self._utterance_in_call or self.dropin_peer is not None
            self._utterance_in_call = False
            # Wake-word recording mode (Feature 5): a turn the Pi flagged with
            # trigger="wake_clip" is one positive training clip, NOT a command.
            # Branch on the LATCHED trigger (not the live `wake_recording`) so a
            # stop_wake_recording that races this final clip can never let a
            # training clip fall through to STT/route(). Save it when a session
            # is still armed; if it was just stopped, drop it silently — but
            # never route it.
            if trigger == "wake_clip":
                rec = self.wake_recording
                if rec is not None:
                    spoiled = self._alarm_spoiled_clip(rec)
                    if not spoiled:
                        await self._save_wake_clip(pcm)
                    if isinstance(rec, WakeRecordingState):
                        self._count_clip(rec, spoiled)
                return
            # Exactly which frame was the last word, when that can be known,
            # and whether this utterance's early transcript covers it.
            last_voiced = self._last_voiced_frame(ctrl)
            endpoint_silence_ms = (
                (self._utt_frames - 1 - last_voiced) * FRAME_MS
                if last_voiced is not None
                else None
            )
            reuse = self._reusable_speculation(last_voiced)
            speculations = self._spec_history
            # 1.5.0: another device of the room heard this command best
            # (wake_claims): the turn is transcribed from its stream, once,
            # and this capture's early copies are of the wrong audio.
            self.ended_mark = None
            handover = await wake_claims.arbiter(self.ws.app).on_owner_end(
                self, answered=ctrl.get("exit_reason") != "no_speech_after_wake")
            arbiter_turn = self.ended_mark
            if handover is not None:
                reuse, speculations = None, []
            self._spec = None
            self._spec_history = []
            self._spec_on = False
            self._pause_detector = None
            if handover is None and ctrl.get("exit_reason") == "no_speech_after_wake":
                # SAT-23: the satellite heard no speech at all after the
                # wake word (`[listen] wake_pre_speech_timeout`): a false
                # wake. No turn, no transcription of the silence (speech
                # recognition can make words up from it): end it quietly
                # and bring back the music the wake word stopped.
                await self._end_false_wake(trigger, audio_bytes=len(pcm))
                return
            # The Pi flags turns where it played a wake greeting; if so we
            # strip a bled-in greeting (past the AEC) from the transcript
            # before routing, or drop a turn that is nothing but the
            # greeting. A satellite that knows which clip it played names it
            # (`greeting_clip`), so only that line is matched. One that
            # played it BEFORE the capture opened says so
            # (`ack_before_capture`): the strip still runs, the drop doesn't.
            greeting_played = bool(ctrl.get("greeting_played"))
            greeting_clip = ctrl.get("greeting_clip")
            ack_before_capture = ctrl.get("ack_before_capture") is True
            # Why the capture ended, its frame counts and whether the room
            # was in a call at any point of it — for an opted-in room's
            # command recording (domovoi/command_captures.py). Old
            # satellites send none of the capture fields.
            capture_meta = command_captures.capture_meta(ctrl, in_call=in_call)
            # 1.5.0, noisy rooms: a capture cut off at its cap is
            # transcribed from where its speech began, a few seconds of it
            # (domovoi/loud_room.py). Not for another device's stream.
            stt_window = (
                None if handover is not None or self.dropped_overflow
                else loud_room.stt_window(ctrl, frames=self._utt_frames, trigger=trigger)
            )
            if stt_window is not None:
                reuse, speculations = None, []
            self._response_task = asyncio.create_task(
                self._process_utterance(
                    pcm, greeting_played=greeting_played, trigger=trigger,
                    received_at=received_at,
                    greeting_clip=greeting_clip if isinstance(greeting_clip, str) else None,
                    ack_before_capture=ack_before_capture,
                    reuse=reuse,
                    speculations=speculations,
                    endpoint_silence_ms=endpoint_silence_ms,
                    capture_meta=capture_meta,
                    capture_clock=clock,
                    wake_score=self._wake_score, wake_word=self._wake_fired,
                    handover=handover,
                    stt_window=stt_window,
                    audio_room_id=self._utt_room_id,
                    arbiter_turn=arbiter_turn,
                    # Should the picked stream turn out unusable (muted,
                    # cut off), what this capture's own end said.
                    owner_fallback=None if handover is None else {
                        "silent": ctrl.get("exit_reason") == "no_speech_after_wake",
                        "stt_window": (
                            None if self.dropped_overflow else loud_room.stt_window(
                                ctrl, frames=self._utt_frames, trigger=trigger)),
                    },
                )
            )
            if handover is not None:
                # Cancelled before it could wait: the stream is still let go.
                self._response_task.add_done_callback(lambda _t, h=handover: h.close())
            return
        if t == "barge_in":
            self._barged_task = self._response_task
            if self._response_task and not self._response_task.done():
                self._response_task.cancel()
            self._cut_announcement()
            # 1.5.0: the answer playing on every speaker of the room stops
            # too, whichever device it was this one's or another's.
            self._cut_room_speech()
            await wake_claims.arbiter(self.ws.app).on_barge_in(self)
            # The satellite stops playback and drains its queue on a barge.
            self._playout_until = time.monotonic()
            return
        if t == "music_ready":
            # Pi's mpg123 has primed against MPD's silence stream and
            # is ready for song frames. Cancel the fallback timer and
            # resume MPD now.
            await consume_music_ready(self.ws.app, self.room_id)
            return
        if t == "music_failed":
            # The Pi's stream player was refused (or dropped) and it has
            # stopped retrying. Sent only because `ready.features` lists it.
            await consume_music_failed(
                self.ws.app, self.room_id, ctrl, proved=self.token_authenticated)
            return
        if t == "health":
            # One sample a minute from the satellite's health monitor, sent
            # only because `ready.features` lists it. Kept per room in
            # memory — and NOT dropped on disconnect, since the last sample
            # before an outage is the whole point — and in satellite_health
            # (V022), 24 h per room. See domovoi/satellite_health.py.
            await self._on_health(ctrl)
            return
        if t == "log_push":
            # Log lines for the retained per-room file: the spool the
            # satellite kept while disconnected (`offline`), or the last
            # 30 s of its ring. Only because `ready.features` lists it.
            await self._on_log_push(ctrl)
            return
        if t == "problem_report":
            # The satellite's own problems since it last could say (only
            # because `ready.features` lists it). Never answered.
            if self._health_frame_allowed(t) and getattr(self, "_ready_sent", False):
                link_history.start_report(
                    self.ws.app, self.satellite_id, ctrl.get("events"),
                    family=link_history.address_family(self.ws),
                    acknowledge=self._ack_problems)
            return
        if t == "wifi_status":
            # Periodic self-report from the Pi's WiFiWatcher (~every
            # poll, default 60 s). Cached by room_id so WifiHandler's
            # "how's your wifi" diagnostic can answer without another
            # round-trip. Best-effort field extraction — a malformed
            # frame from a buggy Pi shouldn't kill the session.
            try:
                rx = ctrl.get("rx_mbits")
                tx = ctrl.get("tx_mbits")
                ssid = ctrl.get("ssid")
                self.ws.app.state.wifi_status[self.satellite_id] = {
                    "rx_mbits": float(rx) if rx is not None else None,
                    "tx_mbits": float(tx) if tx is not None else None,
                    "ssid": str(ssid) if ssid else None,
                    # 2026-10-12: the received signal (dBm), which is what
                    # says whether the link is good (the rates are of the
                    # last frame: an idle link reads the 1 Mbit/s beacon
                    # rate), and "ap" when the radio is hosting the setup
                    # hotspot. Absent from an older satellite: None.
                    "signal_dbm": _signal_dbm(ctrl.get("signal_dbm")),
                    "mode": _wifi_mode(ctrl.get("mode")),
                }
            except (TypeError, ValueError) as e:
                log.debug("ignoring malformed wifi_status from %s: %s", self.room_id, e)
            return
        if t == "volume_status":
            # Satellite reporting its current hardware output volume
            # (0-100), on connect and after each set_volume. Cached by
            # room so MusicHandler's relative "turn it up" bumps against
            # the real level. Best-effort — a malformed frame is ignored.
            try:
                level = int(ctrl.get("level"))
                self.ws.app.state.satellite_volume[self.satellite_id] = max(0, min(100, level))
            except (TypeError, ValueError) as e:
                log.debug("ignoring malformed volume_status from %s: %s", self.room_id, e)
            return
        if t == "voice_status":
            # Satellite reporting which registered voice it speaks in, on
            # connect and after a set_voice action lands. Cached by room so
            # the synth path renders this room's responses + greetings in
            # that voice. A blank/missing name clears the cache (→ default).
            if not self.abilities.allows("voice"):
                # A device that keeps no voice of its own: the server keeps
                # the room's choice (domovoi/room_voice.py), and it stands.
                log.info("room %s keeps no voice: ignoring its voice_status", self.room_id)
                return
            voice = ctrl.get("voice")
            if voice:
                self.ws.app.state.satellite_voice[self.room_id] = str(voice)
            else:
                self.ws.app.state.satellite_voice.pop(self.room_id, None)
            # Load that voice now, off the event loop, so the room's first
            # reply doesn't pay the model load (domovoi/speech_warmup.py).
            from domovoi.speech_warmup import schedule_room_voice_warm_up

            schedule_room_voice_warm_up(str(voice) if voice else None)
            return
        if isinstance(t, str) and t.startswith("support_"):
            # A support session's frames (domovoi/support_sessions.py):
            # accepted only for the session open on THIS connection; the
            # rest are dropped and counted there, never run.
            from domovoi import support_sessions

            await support_sessions.get_manager(self.ws.app).satellite_frame(self, ctrl)
            return
        if t == "diag_result":
            # The answer to a probe we asked for; anything else is dropped.
            probe = ctrl.get("probe")
            fut = self._diag_requests.get(probe) if isinstance(probe, str) else None
            if fut is not None and not fut.done():
                # Only cut to size here: the cleaning runs on a worker
                # thread in request_diagnostic, never on this loop.
                fut.set_result(satellite_diagnostics.raw_result(ctrl))
            return
        if t == "logs_chunk":
            # One slice of a log pull we asked for. Reassembly is sync and
            # cheap; the request's future resolves on the `final` chunk.
            self._on_logs_chunk(ctrl)
            return
        if t == "config_status":
            # Satellite reporting its current editable config (on connect),
            # so the dashboard's per-satellite Settings tab renders real
            # values. Cached by room; cleared on disconnect.
            cfg = ctrl.get("config")
            if isinstance(cfg, dict):
                self.ws.app.state.satellite_config[self.satellite_id] = cfg
            return
        if t == "mic_dsp_state":
            # An XVF3800's DSP preset and its read-back (domovoi/mic_dsp.py).
            # Only from a device that declared mic_dsp; bounded before it
            # is kept or shown.
            if self.abilities.allows("mic_dsp"):
                from domovoi import mic_dsp

                state = mic_dsp.clean_state(ctrl)
                cache = getattr(self.ws.app.state, "satellite_mic_dsp", None)
                if cache is None:
                    cache = {}
                    self.ws.app.state.satellite_mic_dsp = cache
                cache[self.satellite_id] = state
                log.info(
                    "mic_dsp room=%s preset=%s ok=%s readback=%s",
                    self.room_id, state["preset"], state["ok"], state["readback"],
                )
                # The household's boot default (owner answer Q8), when one
                # is set; unset today, so nothing is sent.
                default = mic_dsp.default_to_apply(state)
                if default is not None:
                    log.info("mic_dsp room=%s: applying the household default %s",
                             self.room_id, default)
                    await self.send_mic_dsp(default)
            return
        if t == "display_status":
            # Video satellite reporting its screen/kiosk state (on connect,
            # after each applied set_display, and on kiosk-alive changes).
            # Cached by room for the dashboard's Display controls; cleared
            # on disconnect. Best-effort — a malformed frame is ignored.
            try:
                brightness = ctrl.get("brightness")
                self.ws.app.state.satellite_display[self.satellite_id] = {
                    "on": bool(ctrl.get("on", True)),
                    "kiosk_alive": bool(ctrl.get("kiosk_alive", False)),
                    "brightness": (
                        max(0, min(100, int(brightness)))
                        if brightness is not None
                        else None
                    ),
                    "idle_mode": str(ctrl.get("idle_mode") or "clock"),
                }
            except (TypeError, ValueError) as e:
                log.debug(
                    "ignoring malformed display_status from %s: %s",
                    self.room_id, e,
                )
            return
        if t == "noisy_capture":
            self._cancelled_tail_bytes = CANCELLED_TAIL_BYTES
            if self._dup_capture:
                # Another device's turn: dropped, with no apology over it.
                self._dup_capture = False
                self.utterance_active = False
                self.audio_buf.clear()
                await self._safe_send_text({
                    "type": "response_end", "interrupted": True,
                    "expect_followup": False, "ignored": True, "duplicate": True,
                })
                return
            if (getattr(self, "_ready_sent", False)
                    and time.monotonic() - getattr(self, "_too_loud_noted", -60.0) >= 60.0):
                # Its light is red until the apology starts. Once a minute:
                # a loud room must not push the other problems out.
                self._too_loud_noted = time.monotonic()
                link_history.record(
                    self.ws.app, self.satellite_id, kind="error", reason="too_loud",
                    after_ready=self.token_authenticated,
                    connected_since=self._connected_at, version=None,
                    family=link_history.address_family(self.ws))
            if self._timer_took_capture and not self.utterance_active:
                # The capture a timer dropped, ending as too noisy (the
                # timer itself, into its mic): no apology over the timer.
                if not self._announce_lock.locked():
                    await self._end_turn_taken_by_timer()
                return
            # Pi-side noise-gate auto-tune detected an unusually loud
            # capture and bailed before sending utterance_end. We don't
            # have audio worth transcribing — instead, kick a static
            # apology TTS so the user hears feedback (rather than dead
            # air) and the satellite has already recalibrated against
            # the new ambient on its end.
            committed = self._committed
            if committed is not None and committed.serial == self._utt_serial:
                # This server already ended the capture and is answering
                # it; a satellite that honours end_capture skips its noise
                # check on that exit, so this is a stray — the answer stands.
                log.info(
                    "stream %s: ignoring noisy_capture for a capture the server "
                    "already ended", self.room_id,
                )
                return
            if self._response_task and not self._response_task.done():
                self._response_task.cancel()
            self._throw_capture_away()
            self._response_task = asyncio.create_task(
                self._respond_noisy_capture(), name="noisy-apology"
            )
            return
        if t == "dropin_ready":
            # The satellite has finished the reply it was playing when its
            # dropin_start came, and is in the call now: its start chime
            # and the peer's audio may go out. A stray one is a no-op.
            await self._dropin_leg_ready(why="satellite")
            return
        if t == "dropin_end":
            # Pi-side end of an active drop-in (hardware button or a
            # client-detected hang-up). The spoken "hang up" path doesn't
            # come through here — it's a normal routed utterance that
            # DropInHandler ends server-side. No-op when not in a call,
            # except that a call still being opened here sees it.
            from domovoi import dropin_common

            dropin_common.note_hang_up(self.ws.app, self.room_id)
            dropin_common.cancel_asks(
                self.ws.app, self.room_id,
                float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
                + DROPIN_ASK_PROMPT_ALLOWANCE_SEC)
            if self.dropin_peer is not None:
                await self._end_dropin(ended_by=self.room_id, status="ended")
            return
        if t == "chat_end":
            # Pi-side exit of conversational chat mode — a HAT room's AEC refusal
            # of chat_start, or any client-detected end. Tear the mode down
            # SERVER-side so the next turn routes through the command router
            # again. Without this, a refused/abandoned chat would leave
            # conversational_mode set in the session context and silently hijack
            # every subsequent command turn into Letta (no recovery short of an
            # exit phrase). No-op when not in chat mode.
            await self._clear_chat_mode()
            return
        if t == "room_control":
            # The room display's buttons (domovoi/room_display.py): only from
            # a session that was told `room_display`. Never answered, never
            # an `error` (that would end the device's turn).
            if self.room_display is not None:
                await self.room_display.on_control(ctrl)
            else:
                log.debug("ignoring room_control from %s: no room display here", self.room_id)
            return
        await self._safe_send_text({"type": "error", "message": f"unknown control type: {t!r}"})

    # ── Satellite health, outage reports and retained logs ──────────────
    # The core's side of satellite/health.py. All three handlers are
    # best-effort: a malformed frame is dropped with a debug line (never an
    # `error`, which ends the Pi's turn), and a database without V022 costs
    # one warning per process, not a session.

    _health_samples: int = 0
    _v022_warned: bool = False
    # When this session last wrote a health row (monotonic): a satellite
    # sends one a minute; anything faster is kept in memory, not persisted.
    _health_persisted_at: float | None = None
    _unauth_health_said: bool = False

    def _ready_features(self) -> list[str]:
        """What `ready` lists for THIS session: everything, or everything
        but :data:`AUTHENTICATED_FEATURES` for a tokenless one."""
        if self.token_authenticated:
            features = list(CORE_FEATURES)
        else:
            features = [f for f in CORE_FEATURES if f not in AUTHENTICATED_FEATURES]
        # What the core does here that an app can't tell by asking
        # (domovoi/feature_flags.py, where=ROOM).
        features.extend(feature_flags.room_features())
        # The room display (1.4.0): a paired device that declared it.
        if room_display.wanted(self):
            features.append(room_display.ABILITY)
        # Mic DSP presets (1.4.1): a device that declared them may report
        # `mic_dsp_state` (an older core would answer it with `error`).
        if self.abilities.allows("mic_dsp"):
            features.append("mic_dsp")
        # A device with a software Mute says when it changes.
        if self.abilities.allows(mic_state.ABILITY):
            features.append(mic_state.ABILITY)
        # One turn per wake word (1.5.0): a device that declared it claims.
        if self.abilities.allows(wake_claims.ABILITY):
            features.append(wake_claims.ABILITY)
            features.append(wake_claims.CANCEL_FEATURE)
        return features

    def _health_frame_allowed(self, kind: str) -> bool:
        """`health` / `log_push` only from the room's own authenticated
        session. A tokenless session was never told about them; one that
        sends them anyway is ignored (said once, at debug)."""
        if self.token_authenticated:
            return True
        if not self._unauth_health_said:
            self._unauth_health_said = True
            log.debug("ignoring %s from %s: the session is not token-authenticated",
                      kind, self.room_id)
        return False

    def _v022_hint(self, exc: Exception) -> None:
        text_ = str(exc).lower()
        missing = "does not exist" in text_ and ("satellite_health" in text_ or "satellite_outages" in text_)
        if missing and not StreamSession._v022_warned:
            StreamSession._v022_warned = True
            log.warning(
                "satellite health is kept in memory only: the satellite_health / "
                "satellite_outages tables are missing — run the V022 migration "
                "(Flyway) to keep 24 h of samples and the outage reports"
            )
        elif not missing:
            log.debug("satellite health persistence for %s failed: %s", self.satellite_id, exc)

    async def _on_health(self, ctrl: dict[str, Any]) -> None:
        if not self._health_frame_allowed("health"):
            return
        sample = satellite_health.validate_sample(ctrl)
        if sample is None:
            log.debug("ignoring malformed health frame from %s", self.satellite_id)
            return
        now = datetime.now(timezone.utc).isoformat()
        satellite_health.state_dict(self.ws.app.state, "satellite_health")[self.satellite_id] = {
            "received_at": now, "sample": sample,
        }
        self._health_samples += 1
        # The only word an older device sends of its Mute. One built without a
        # microphone never expects one: that is not Mute.
        await mic_state.from_health(self, sample)
        if self._health_samples % satellite_health.LOG_EVERY_SAMPLES == 1:
            log.info("%s", satellite_health.format_health_line(self.satellite_id, sample))
        # A phone room's battery (domovoi/room_battery.py): its last report
        # and the 20 % / 10 % warnings. Every report counts, the extra ones
        # a phone sends when its level moves included; never raises.
        if sample.get("battery") is not None:
            app = self.ws.app
            watch = satellite_health.state_obj(
                app.state, "room_battery",
                lambda: room_battery.BatteryWatch(speaker=room_battery.session_speaker(app)),
            )
            await watch.observe(self.satellite_id, self.board, sample.get("battery"))
        # One row per HEALTH_MIN_PERSIST_SEC per session at most: a device
        # that floods the frame costs memory updates, not database writes.
        mono = time.monotonic()
        last = self._health_persisted_at
        if last is not None and mono - last < satellite_health.HEALTH_MIN_PERSIST_SEC:
            return
        self._health_persisted_at = mono
        try:
            async with session_scope() as s:
                repo = SatelliteHealthRepository(s)
                await repo.insert(self.satellite_id, sample)
                # Pruned on a session's first sample and every PRUNE_EVERY
                # after, across ALL rooms: a satellite that reconnects more
                # often than hourly (or a room that is gone) used to never
                # reach its 60th sample, so its rows were never pruned.
                if self._health_samples % satellite_health.PRUNE_EVERY_SAMPLES == 1:
                    await repo.prune(None, satellite_health.HEALTH_KEEP_HOURS)
        except Exception as e:  # noqa: BLE001
            self._v022_hint(e)

    async def _accept_outage_report(self, raw: Any) -> None:
        report = satellite_health.validate_outage(raw)
        if report is None:
            log.debug("ignoring malformed prev_health from %s", self.satellite_id)
            return
        prev_boot = report.get("prev_boot_id")
        prev_boot = prev_boot if isinstance(prev_boot, str) else None
        outages = satellite_health.state_dict(self.ws.app.state, "satellite_last_outage")
        # The satellite carries the same record in every hello until a
        # `ready` listing `health` reaches it; a session that dropped
        # between the two (a flapping link) must not store it twice.
        held = outages.get(self.satellite_id)
        if isinstance(held, dict) and satellite_health.same_outage(held.get("report"), report):
            log.debug("prev_health from %s already recorded", self.satellite_id)
            return
        entry = {
            "reported_at": datetime.now(timezone.utc).isoformat(),
            "prev_boot_id": prev_boot,
            "report": report,
        }
        outages[self.satellite_id] = entry
        summary = satellite_health.outage_summary(report)
        if satellite_health.is_quiet_exit(report.get("last_exit_reason")):
            log.info("satellite %s reports its previous life ended on request: %s",
                     self.satellite_id, summary)
        else:
            log.warning("satellite %s reports an outage from its previous life: %s",
                        self.satellite_id, summary)
        try:
            async with session_scope() as s:
                await SatelliteOutageRepository(s).insert(
                    self.satellite_id, prev_boot, report,
                    keep=satellite_health.OUTAGES_KEPT_PER_ROOM,
                )
        except Exception as e:  # noqa: BLE001
            self._v022_hint(e)

    async def _on_log_push(self, ctrl: dict[str, Any]) -> None:
        if not self._health_frame_allowed("log_push"):
            return
        lines = ctrl.get("lines")
        if not isinstance(lines, str):
            return
        nbytes = len(lines.encode("utf-8", errors="replace"))
        if nbytes > satellite_health.LOG_PUSH_MAX_BYTES:
            log.debug("log_push from %s over the frame cap (%d bytes); dropped",
                      self.satellite_id, nbytes)
            return
        state = self.ws.app.state
        limiter = satellite_health.state_obj(state, "log_push_limiter", satellite_health.LogPushLimiter)
        if not limiter.allow(self.satellite_id, nbytes):
            log.debug("log_push from %s over its budget; dropped %d bytes", self.satellite_id, nbytes)
            return
        retained = satellite_health.state_obj(
            state, "satellite_retained_log", satellite_health.default_retained_log,
        )
        offline = bool(ctrl.get("offline"))
        dropped = ctrl.get("dropped")
        try:
            await asyncio.to_thread(retained.append, self.satellite_id, lines, offline=offline)
            if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
                await asyncio.to_thread(
                    retained.append, self.satellite_id,
                    f"[core] the satellite dropped {dropped} line(s) over its push budget",
                    offline=False,
                )
        except Exception as e:  # noqa: BLE001
            log.warning("retained log for %s could not be written: %s", self.satellite_id, e)

    async def _respond_noisy_capture(self) -> None:
        """Stock-apology TTS path for the Pi-side noisy-capture trigger.

        The Pi has already auto-recalibrated its noise gate by the time
        we get here; our job is just to give the user audible feedback
        so they know to retry. Doesn't hit the router and doesn't write
        to ``intents_log`` — this is a system message about audio
        conditions, not an intent. We deliberately keep ``expect_followup``
        false: the user needs a beat to mute the TV / move closer, and
        forcing them through wake-word again gives them that beat.
        """
        text = (
            "I'm having trouble hearing you over the background noise — "
            "give it another try."
        )
        async with self._reply_scope():
            await self._speak_system_line(text, matched_handler="noisy_capture")
        # The wake word stopped the music for the capture that was too noisy.
        await self._resume_music_after_failed_turn("noisy_capture")

    async def _respond_stt_unavailable(
        self, error: SttUnavailableError, *, trigger: str | None = None
    ) -> None:
        """Speech recognition failed to load at boot (see
        domovoi/clients/whisper.py), so there is no transcript to route.

        Say so out loud rather than ending the turn in silence — a room
        that just goes quiet after its wake word reads as a broken
        satellite, when the fix is a setting on the Domovoi server. Like
        the noisy-capture apology this is a system message: no router, no
        ``intents_log`` row, no follow-up armed. The turn always ends with
        ``response_end`` — including when TTS fails too — so the Pi's mic
        is never left parked.

        A barge-in turn ends quietly instead. Its capture opened while the
        speaker was playing — most likely this very notice — and with no
        transcript the self-echo guard can't tell the satellite hearing
        itself from a person, so speaking again would let the echo re-trip
        barge-in and replay the notice in a loop."""
        log.warning(
            "stream %s: speech recognition is unavailable — dropping the "
            "utterance (fix the Whisper settings and restart the core): %s",
            self.room_id, str(error).splitlines()[0] if str(error) else "",
        )
        if trigger == "barge_in":
            await self._safe_send_text({
                "type": "response_end",
                "interrupted": True,
                "expect_followup": False,
            })
        else:
            text = (
                "Sorry, I can't understand speech right now. Speech recognition "
                "didn't start on the Domovoi server. The Models page in the "
                "dashboard says why."
            )
            if not await self._speak_system_line(text, matched_handler="stt_unavailable"):
                await self._safe_send_text({
                    "type": "response_end",
                    "interrupted": True,
                    "expect_followup": False,
                })
        await self._resume_music_after_failed_turn(trigger)

    def _greeting_candidates(self, clip: str | None) -> tuple[list[str], bool]:
        """The greeting lines a greeting-played transcript is checked
        against, and whether that is the one line known to have played.
        A satellite that names its clip (``greeting_clip``, the rendered
        file ``greet_<hash>.mp3``) gets exactly that clip's text; an older
        satellite, or a clip this server's bank doesn't know, gets the
        whole enabled bank as before."""
        state = self.ws.app.state
        text = (getattr(state, "greeting_clips", None) or {}).get(clip) if clip else None
        if text:
            return [text], True
        return list(getattr(state, "greeting_phrases", None) or []), False

    def _screen_greeting(
        self, transcript: str, clip: str | None, *, before_capture: bool = False,
    ) -> tuple[str, bool]:
        """A greeting-played transcript with a bled-in wake greeting
        stripped off its front, and whether it is nothing BUT that greeting
        (``greeting_filter.is_greeting_only``) — Domovoi's own words, never
        a command. Matched against ``_greeting_candidates(clip)``. Pure:
        the turn (``_clean_transcript``) and the early-commit check
        (``_commit_decision``) both screen with it, so a transcript the
        turn would drop is never one a capture is ended early for.

        Only a transcript nothing was stripped from can be the greeting
        alone. The greeting plays once: when it has been found at the front
        and stripped, what follows it was said after it — by the person —
        even if those words are also a greeting line ("Yes? Yes." is the
        greeting "Yes?" and then a "yes" answering a parked question).

        ``before_capture`` (the satellite's ``ack_before_capture``): the
        greeting finished before the capture opened, and the satellite
        dropped what its mic heard under it. Such a capture cannot hold the
        whole greeting, so it is never "only the greeting" — "Yes." after
        the greeting "Yes?" is the person answering. The strip still runs:
        it is the safety net for an echo tail that outlasted the satellite's
        drain, and its clause-boundary rule keeps it off a sentence that
        merely begins like a greeting."""
        from domovoi.greeting_filter import is_greeting_only, strip_leading_greeting

        phrases, played = self._greeting_candidates(clip)
        if not phrases:
            return transcript, False
        cleaned = strip_leading_greeting(transcript, phrases)
        if cleaned != transcript:
            return cleaned, False
        if before_capture:
            return transcript, False
        return transcript, is_greeting_only(transcript, phrases, played=played)

    async def _speak_system_line(self, text: str, *, matched_handler: str) -> bool:
        """Speak a fixed line that isn't an intent's answer (the
        noisy-capture apology, the STT-unavailable notice): response_start,
        the audio, response_end. Returns False when TTS failed — an
        ``error`` frame has been sent and the caller decides how to end
        the turn; True otherwise (including a Pi that went away
        mid-broadcast, where there is nobody left to tell)."""
        try:
            tts = get_tts_client()
            n_engine, n_voice = await resolve_voice(
                self.ws.app.state.satellite_voice.get(self.room_id)
            )
            pcm, sr = _wav_to_pcm(
                await tts.synthesize(text, engine=n_engine, voice=n_voice)
            )
        except Exception as e:
            log.warning(
                "stream %s: %s TTS failed: %s",
                self.room_id, matched_handler.replace("_", "-"), e,
            )
            self._error_why = "speech_failed"
            await self._safe_send_text({"type": "error", "message": str(e)})
            return False

        await self._safe_send_text({
            "type": "response_start",
            "text": text,
            "matched_handler": matched_handler,
            "matched_path": "system",
            "session_id": str(self.session_id) if self.session_id else None,
            "online": True,
            "audio_sample_rate": sr,
        })
        for chunk in _iter_chunks(pcm):
            try:
                await self._send_pcm(chunk)
            except Exception:
                return True  # Pi went away mid-broadcast
            self._note_audio_sent(len(chunk), sr)
        await self._safe_send_text({
            "type": "response_end",
            "interrupted": False,
            "expect_followup": False,
        })
        return True

    async def _transcribe_turn(
        self,
        pcm_bytes: bytes,
        *,
        timings: TurnTimings,
        trigger: str | None,
        reuse: _Speculation | None,
        speculations: list[_Speculation],
        stt_deadline: float | None = None,
    ) -> _Heard | None:
        """The transcribe half of a turn: the speculative transcript when
        it covers the whole capture (``reuse``, already checked frame by
        frame), else Whisper on the whole buffer. Records the STT stages.
        None when speech recognition is unavailable — the turn has been
        answered already.

        ``stt_deadline`` (loop time): the speech-recognition budget
        (turn_watchdog.stt_cap). Past it — a speculative copy, the room's
        decode slot or the decode itself that never came back — raises
        :class:`TurnStalled` (``STAGE_STT``)."""
        wait_t0 = time.perf_counter()
        heard: _Heard | None = None
        whisper: Any = None
        if reuse is None or reuse.task is None:
            try:
                whisper = self._turn_whisper()
            except SttUnavailableError as e:
                # Whisper didn't load at boot. Explain out loud and end the
                # turn; the helper sends its own response_end.
                await self._respond_stt_unavailable(e, trigger=trigger)
                return None
        marks: dict[str, Any] = {}
        budget = asyncio.timeout_at(stt_deadline)
        try:
            async with budget:
                if reuse is not None and reuse.task is not None:
                    # Shielded: a barge-in cancelling this turn must not take
                    # the room's decode bookkeeping down with it.
                    heard = await asyncio.shield(reuse.task)
                if heard is None and whisper is None:
                    try:
                        whisper = self._turn_whisper()
                    except SttUnavailableError as e:
                        await self._respond_stt_unavailable(e, trigger=trigger)
                        return None
                if heard is None:
                    text, stt_ms, window = await self._whisper_call(
                        whisper, pcm_bytes, marks=marks,
                    )
        except TimeoutError:
            if budget.expired():
                raise TurnStalled(STAGE_STT, _elapsed_ms(wait_t0) / 1000) from None
            raise
        reused = heard is not None
        if heard is None:
            if "wait_ms" in marks:
                # Behind a copy of this capture still decoding or being
                # embedded (or a cancelled turn's call): part of
                # stt_wait_ms, not stt_ms.
                timings.flags["stt_decode_wait_ms"] = marks["wait_ms"]
            heard = _Heard(
                text=text, stt_ms=stt_ms, whisper=whisper_block(whisper_runtime()),
                window_s=window,
            )
        timings.stages["stt_ms"] = heard.stt_ms
        timings.stages["stt_wait_ms"] = _elapsed_ms(wait_t0)
        timings.whisper = heard.whisper
        if heard.window_s is not None:
            timings.flags["stt_window_s"] = heard.window_s
        if speculations:
            timings.flags["stt_reused"] = reused
            timings.flags["speculative_decodes"] = len(speculations)
            timings.flags["speculative_ms"] = sum(s.stt_ms or 0 for s in speculations)
        return heard

    async def _clean_transcript(
        self,
        transcript: str,
        *,
        greeting_played: bool,
        trigger: str | None,
        audio_bytes: int,
        greeting_clip: str | None = None,
        ack_before_capture: bool = False,
        heard_speech: bool = False,
    ) -> str | None:
        """The clean half of transcription: strip a bled-in greeting and a
        barge-in's own echo, and end a turn with nothing in it — or with
        nothing but the wake greeting. None when the turn has been ended
        here (the satellite got its response_end).

        ``heard_speech``: the satellite ended the capture on the pause after
        speech (``exit_reason`` "vad_silence_after_speech"). A blank
        transcript of such a capture is someone the room couldn't make out,
        not an empty room: it says so ("Sorry, I didn't catch that.")
        instead of ending in silence, so they know to try again."""
        cleaned, drop = self._screen_transcript(
            transcript, greeting_played=greeting_played, trigger=trigger,
            greeting_clip=greeting_clip, ack_before_capture=ack_before_capture,
        )
        if drop is None:
            return cleaned
        if drop == "greeting":
            # Nothing BUT the greeting: the capture closed on the pause
            # after it, before the user said anything (office row #187:
            # "Back so soon?" came back as "Back so soon." and was answered
            # as a command). Domovoi's own words are never a command — end
            # the turn the way the blank guard does: no speech, no DB row,
            # mic released. The same whether the transcript is a
            # speculative copy's or the whole capture's: an early commit
            # never takes such a copy (_commit_decision), and a copy that
            # is reused here says nothing the whole capture wouldn't.
            log.warning(
                "greeting echo: dropping %s turn in room=%s — the "
                "transcript %r is only the wake greeting%s coming "
                "back through the mic. This satellite plays its "
                "greeting over the capture: upgrade it (a current "
                "satellite plays the greeting before it listens), or "
                "check [music] alsa_device.",
                trigger, self.room_id, said(cleaned),
                f" ({greeting_clip})" if greeting_clip else "",
            )
        elif drop == "echo":
            log.warning(
                "self-echo: dropping barge-triggered turn in room=%s — "
                "transcript %r is the satellite's own reply %r coming "
                "back through the mic. Barge-in is firing on speaker "
                "echo; raise [barge_in] min_speech_ms or set "
                "require_wake_word=true for this room.",
                self.room_id, said(cleaned), said(self._last_spoken_text),
            )
        else:
            log.warning(
                "blank capture in room=%s (trigger=%s, %.1fs of audio): "
                "nothing transcribed, not routing. If this repeats after "
                "every wake word the satellite's capture is silent - "
                "check its log for the 'capture ended' stats line.",
                self.room_id, trigger, audio_bytes / (16_000 * 2),
            )
            if heard_speech and trigger in ("wake_word", "followup", "push_to_talk"):
                # Someone spoke and nothing came of it: never a silent end.
                # (Not a barge-in: those blanks are the room's own echo.)
                if await self._speak_system_line(asking.DIDNT_CATCH, matched_handler="didnt_catch"):
                    self._said_didnt_catch = True  # that was an answer
                    await self._resume_music_after_failed_turn(trigger)
                    return None
        # End the turn with no speech and no DB row. interrupted=True (not
        # False) because without a response_start this turn the Pi's
        # `_response_audio_received` may still be set from the PREVIOUS
        # response — and the deferred-drain branch would then park the mic
        # thread waiting on a drain that never comes. interrupted=True
        # takes the immediate-release path.
        await self._safe_send_text({
            "type": "response_end",
            "interrupted": True,
            "expect_followup": False,
        })
        # The wake word (or the barge-in) stopped the music for this capture.
        await self._resume_music_after_failed_turn(trigger)
        return None

    def _screen_transcript(
        self,
        transcript: str,
        *,
        greeting_played: bool,
        trigger: str | None,
        greeting_clip: str | None = None,
        ack_before_capture: bool = False,
    ) -> tuple[str, str | None]:
        """What ``_clean_transcript`` decides, without acting on it: the
        transcript with a bled-in greeting and a barge-in's own echo
        stripped, and why the turn must end instead — "greeting" (nothing
        but the wake greeting), "echo" (the satellite quoting its own
        reply), "blank" (nothing to route) — or None. The second hearing
        screens its transcript with it too."""
        # If the Pi played a wake greeting this turn, the array's AEC may
        # have let it bleed into the capture ("Hi there. Say something
        # mean." → greeting + command). Strip a known leading greeting so
        # only the real command routes. A greeting played before the capture
        # opened (`ack_before_capture`) can't be all there is: see
        # `_screen_greeting`.
        if greeting_played:
            cleaned, greeting_only = self._screen_greeting(
                transcript, greeting_clip, before_capture=ack_before_capture,
            )
            if cleaned != transcript:
                log.info("stripped bled-in greeting: %r → %r", said(transcript), said(cleaned))
                transcript = cleaned
            if greeting_only:
                return transcript, "greeting"

        # Self-echo guard. A barge-triggered capture opens WHILE the
        # speaker is still playing and carries the frames that tripped
        # the barge (`_barge_prefix`) into the utterance — so when the
        # thing that tripped it was residual echo rather than a person,
        # what arrives here is the satellite quoting itself. Only barge
        # turns are checked: a wake-word or follow-up capture starts
        # after playback has drained, and gating on the trigger keeps
        # this away from the case where a user genuinely repeats a word
        # the bot just said.
        if trigger == "barge_in" and self._last_spoken_text:
            from domovoi.self_echo_filter import (
                is_self_echo,
                strip_leading_echo,
            )
            if is_self_echo(transcript, self._last_spoken_text):
                return transcript, "echo"
            cleaned = strip_leading_echo(transcript, self._last_spoken_text)
            if cleaned != transcript:
                log.info(
                    "self-echo: stripped leading echo in room=%s: %r → %r",
                    self.room_id, said(transcript), said(cleaned),
                )
                transcript = cleaned
        # Nothing to route. A capture that Whisper hears as silence -
        # the user said the wake word and nothing else, the VAD
        # endpointed on a noise burst, or the mic delivered nothing
        # usable - must end HERE. Routed, an empty transcript reaches
        # the LLM fallback, which answers "I didn't quite catch that";
        # the double-check heuristic appends "Want me to check that
        # online?" and arms a follow-up capture, the Pi reopens the mic
        # without a wake word, hears nothing again, and the room loops
        # apology after apology at one LLM call and one TTS per lap.
        # Seen on hardware: every conversation_log row for the room
        # had user_text "" and the same reply. The turn ends with no
        # speech and no DB row. A transcript of punctuation alone (office
        # row #114 was ".") is just as empty.
        if not any(ch.isalnum() for ch in transcript):
            return transcript, "blank"
        return transcript, None

    def _wants_second_hearing(
        self, heard: _Heard, transcript: str, *, early_commit: bool,
    ) -> bool:
        """Whether a turn's transcript is heard again on the 30 s path before
        it is routed: it came from the 10 s window, the capture wasn't ended
        early (an early commit is a closed command by construction), and
        route() would hand it to the tool model (``goes_to_the_tool_model``)
        — likely a command the short decode misheard, or a turn about to
        spend seconds in the tool router anyway. A fast-path command, a
        yes/no answer or a plain question keeps the short window's speed,
        and so does a question about the world
        (``is_question_about_the_world``: "What is the capital of
        France?"), which the streamed router gives up on in ~0.7 s — a
        second decode would add more than that for nothing — and a request
        for a joke or a story however its article was heard
        (``is_request_for_a_story``: "Tell me it a joke."). Not in chat
        mode either: those turns go to the chat agent, not the router.

        Why (2026-09-30 review, small.en on the 333-clip corpus made far-
        field, 252 tier A/B/B1 commands, router-level outcome right):
        30 s / 10 s / 10 s with the review's rule — 202 / 191 / 205,
        206 / 201 / 212 and 165 / 170 / 181 over three noise conditions,
        224 / 222 / 227 on the clean clips; at or above both windows every
        time, for a second decode on 20-34% of captures. This rule scores
        the same as the review's on every condition of that corpus (the
        two skips lost nothing there), hearing 15-34% twice."""
        return (
            not early_commit
            and not self.conversational_mode
            and heard.window_s == SHORT_WINDOW_SEC
            and settings.whisper_short_window_recheck
            and goes_to_the_tool_model(transcript)
            and not is_question_about_the_world(transcript)
            and not is_request_for_a_story(transcript)
        )

    async def _hear_again(
        self,
        pcm_bytes: bytes,
        heard: _Heard,
        transcript: str,
        *,
        timings: TurnTimings,
        trigger: str | None,
        greeting_played: bool,
        greeting_clip: str | None,
        ack_before_capture: bool,
        stt_deadline: float | None = None,
    ) -> tuple[_Heard, str]:
        """The second hearing (``_wants_second_hearing``): the whole capture
        on faster-whisper's 30 s path, in the room's decode slot, screened
        like the first. Returns the hearing the turn goes on with — the new
        one, or the first when the second can't be had, fails, or hears
        nothing usable (the first did hear speech). Records it on the turn:
        ``stt_rechecked``, ``stt_recheck_ms``, the window the text came
        from, and the extra wait in ``stt_ms`` / ``stt_wait_ms``.

        It gets what is left of the turn's speech-recognition budget
        (``stt_deadline``): past it, the first hearing is routed — the
        turn watchdog notes the stall, the room still gets its answer."""
        try:
            whisper = self._turn_whisper()
        except SttUnavailableError:
            return heard, transcript
        if not can_decode_full_window(whisper):
            return heard, transcript
        if stt_deadline is not None and stt_deadline - asyncio.get_running_loop().time() < 1.0:
            log.info(
                "stream %s: no time left for the second hearing; routing the first",
                self.room_id,
            )
            return heard, transcript
        t0 = time.perf_counter()
        budget = asyncio.timeout_at(stt_deadline)
        try:
            async with budget:
                text, recheck_ms, _window = await self._whisper_call(
                    whisper, pcm_bytes, full_window=True,
                )
        except TimeoutError as e:
            if not budget.expired():
                log.warning(
                    "stream %s: the second hearing failed; routing the first: %s",
                    self.room_id, e,
                )
                return heard, transcript
            turn_watchdog.note_stall(STAGE_SECOND_HEARING, self.room_id)
            log.warning(
                "stream %s: voice turn timed out after %.0f s while %s; "
                "routing the first hearing",
                self.room_id, _elapsed_ms(t0) / 1000, STAGE_SECOND_HEARING,
            )
            return heard, transcript
        except TurnStalled as e:
            turn_watchdog.note_stall(e.stage, self.room_id)
            log.warning(
                "stream %s: the second hearing %s; routing the first",
                self.room_id, e,
            )
            return heard, transcript
        except Exception as e:  # noqa: BLE001 — the first hearing stands
            log.warning(
                "stream %s: the second hearing failed; routing the first: %s",
                self.room_id, e,
            )
            return heard, transcript
        timings.flags["stt_rechecked"] = True
        timings.flags["stt_recheck_ms"] = recheck_ms
        timings.stages["stt_ms"] = heard.stt_ms + recheck_ms
        timings.stages["stt_wait_ms"] = timings.stages.get("stt_wait_ms", 0) + _elapsed_ms(t0)
        cleaned, drop = self._screen_transcript(
            text, greeting_played=greeting_played, trigger=trigger,
            greeting_clip=greeting_clip, ack_before_capture=ack_before_capture,
        )
        if drop is not None:
            log.info(
                "stream %s: the second hearing heard nothing usable (%s); "
                "routing the first", self.room_id, drop,
            )
            return heard, transcript
        timings.flags["stt_window_s"] = FULL_WINDOW_SEC
        if cleaned != transcript:
            log.info(
                "stream %s: second hearing on the 30 s window: %r -> %r",
                self.room_id, said(transcript), said(cleaned),
            )
        return (
            dataclasses.replace(
                heard, text=text, stt_ms=heard.stt_ms + recheck_ms, window_s=FULL_WINDOW_SEC,
            ),
            cleaned,
        )

    # ── The turn watchdog and the turn's history entry ──────────────────

    def _reply_started(self) -> None:
        """The running turn's first reply frame went out (a response_start
        or its audio, sent by the turn's own task): its reply guard
        (``voice_reply_timeout_sec``) is done. An announcement sent to the
        room meanwhile, from another task, doesn't count."""
        guard = getattr(self, "_reply_guard", None)
        if guard is None:
            return
        try:
            current = asyncio.current_task()
        except RuntimeError:  # no running loop
            return
        task, timeout = guard
        if task is not current:
            return
        self._reply_guard = None
        self._stop_working_beat()
        try:
            timeout.reschedule(None)
        except RuntimeError:
            pass  # already expired, or the turn has left it

    def _reply_guard_expired(self) -> bool:
        """Whether the running turn's reply limit has fired (it is being
        cancelled for it), from inside the turn's own task."""
        guard = getattr(self, "_reply_guard", None)
        if guard is None:
            return False
        try:
            return guard[0] is asyncio.current_task() and guard[1].expired()
        except RuntimeError:
            return False

    def _start_working_beat(self, stage_of: Callable[[], str]) -> None:
        """Send ``{"type": "working", "stage"}`` every WORKING_EVERY_SEC
        until the turn's first reply frame or its end — only to a device
        that takes it (``turn_progress``: every Pi; a laptop that lists
        it). An older satellite ignores a frame type it doesn't know."""
        self._stop_working_beat()
        if not self.abilities.allows("turn_progress"):
            return

        async def _beat() -> None:
            while True:
                await asyncio.sleep(WORKING_EVERY_SEC)
                await self._safe_send_text({"type": "working", "stage": stage_of()})

        self._working_task = asyncio.create_task(_beat(), name=f"working:{self.room_id}")

    def _stop_working_beat(self) -> None:
        task = getattr(self, "_working_task", None)
        if task is not None:
            self._working_task = None
            task.cancel()

    @staticmethod
    def _release_reply_guard(guard: Any) -> None:
        try:
            guard.reschedule(None)
        except RuntimeError:
            pass  # expired already

    @staticmethod
    def _extend_reply_guard(guard: Any) -> None:
        """Routing starts: the reply limit becomes
        turn_watchdog.routing_cap() from now (unless the first reply frame
        already disarmed it)."""
        try:
            if guard.when() is not None:
                guard.reschedule(
                    asyncio.get_running_loop().time() + turn_watchdog.routing_cap()
                )
        except RuntimeError:
            pass

    def _apply_wake_default(self, reported: str | None) -> None:
        """Hand this hello to :func:`domovoi.wake_default.on_hello` in a
        task of its own, held until done."""
        async def push(slug: str, threshold: float | None) -> None:
            await self.request_set_wake_word(slug=slug, threshold=threshold)

        from domovoi import wake_tuning

        can_push = self.abilities.allows("wake_models")

        async def both() -> None:
            await wake_default.on_hello(self.room_id, reported, can_push, push,
                                        wake_max=getattr(self, "wake_max", None),
                                        record_max=True)
            # "Tune Domovoi": a room with the word the household moved away
            # from (offline when it moved) is given the other one now, in
            # that word's place in its list (V063).
            await wake_tuning.on_hello(
                self.room_id, reported, can_push, wake_tuning.session_push(self),
                reported_list=getattr(self, "wake_words_reported", None))

        task = asyncio.create_task(both(), name=f"wake-default:{self.room_id}")
        self._hold_write(task)

    def _hold_write(self, task: asyncio.Task[Any]) -> None:
        """Hold a task of this session's until it is done: in
        _TIMING_WRITES (the loop keeps only weak references; the core's stop
        drains them) and in the session's own set, which its close waits
        for."""
        _TIMING_WRITES.add(task)
        task.add_done_callback(_TIMING_WRITES.discard)
        own = self.__dict__.setdefault("_held_writes", set())
        own.add(task)
        task.add_done_callback(own.discard)

    async def _wait_for_own_writes(self) -> None:
        """At the socket's close: let the turn the close cancelled unwind
        (it starts its INTERRUPTED history write as it does), then wait for
        the writes this session started, all within
        SESSION_CLOSE_WRITES_SEC. Nothing is cancelled: the loop goes on,
        and a write still running finishes on its own. What the wait
        prevents is the loop ending with the session (a stopping core, a
        test) while a write sits between its UPDATE and its COMMIT."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + SESSION_CLOSE_WRITES_SEC
        turn = getattr(self, "_response_task", None)
        if turn is not None and not turn.done() and turn is not asyncio.current_task():
            await asyncio.wait({turn}, timeout=SESSION_CLOSE_WRITES_SEC)
        own = getattr(self, "_held_writes", None)
        if own:
            await drain_writes(set(own), timeout=deadline - loop.time(), cancel=False)

    def _track_history_write(self, coro: Any) -> None:
        """Run a history write in a task of its own (a barge-in cancelling
        the turn must not cancel it), held until done."""
        self._hold_write(asyncio.create_task(coro, name=f"history:{self.room_id}"))

    def _close_history_later(
        self,
        entry: turn_history.HistoryEntry | None,
        reason: str,
    ) -> None:
        """The turn ended with no reply: its still-pending row says why."""
        if entry is None:
            return
        self._track_history_write(turn_history.close_entry(entry, reason, room_id=self.room_id))

    #: Set once the receive loop has ended: every turn cancelled after
    #: that lost its room's connection (TURN-28).
    _socket_closed: bool = False

    def _record_cut_off_turn(
        self,
        history: turn_history.HistoryEntry | None,
        *,
        transcript: str,
        trigger: str | None,
        audio_ms: int,
        turn_at: datetime,
        wake_score: float | None = None,
        wake_word: str | None = None,
        mic_satellite_id: str | None = None,
    ) -> None:
        """A turn cancelled before its answer was recorded: why, in its
        history row. Before TURN-28 (1.6.0) a turn cancelled before its
        transcript's row was written left no row at all, so a turn lost to
        a server paused mid-turn (the satellite gave up, reconnected or
        spoke again) vanished from the history. Now it leaves one: "no
        answer" with what was said when it is known, else "unheard"; the
        reason ``disconnected`` when the room's connection had closed,
        ``interrupted`` otherwise. A barge-in capture cut off before its
        transcript leaves none, as a stalled one doesn't (the turn it
        talked over has its row)."""
        reason = turn_history.DISCONNECTED if self._socket_closed else turn_history.INTERRUPTED
        if history is not None:
            self._close_history_later(history, reason)
            return
        if trigger == "barge_in":
            return
        if transcript:
            entry = turn_history.start_entry(
                room_id=self.room_id, session_id=self.session_id,
                user_text=transcript, trigger=trigger,
                audio_ms=audio_ms, at=turn_at, wake_score=wake_score, wake_word=wake_word,
                satellite_id=self.satellite_id,
                mic_satellite_id=mic_satellite_id or self.satellite_id,
            )
            self._close_history_later(entry, reason)
            return
        self._track_history_write(turn_history.record_unheard(
            room_id=self.room_id, session_id=self.session_id, trigger=trigger,
            audio_ms=audio_ms, reason=reason, at=turn_at,
            wake_score=wake_score, wake_word=wake_word,
        ))

    def _settle_history_later(
        self,
        entry: turn_history.HistoryEntry | None,
        response: Any,
    ) -> None:
        """A turn that ended normally whose record never took the pending
        row (the record failed): the row gets what was said, or "no answer"
        when there is nothing to show. Nothing to do in the usual case."""
        if entry is None or entry.taken:
            return
        text_said = getattr(response, "text", None) if response is not None else None
        self._track_history_write(
            turn_history.settle_entry(entry, text_said, room_id=self.room_id)
        )

    async def _end_stalled_turn(
        self,
        stage: str,
        waited: float,
        *,
        trigger: str | None,
        timings: TurnTimings,
        response: Any,
        history: turn_history.HistoryEntry | None,
        audio_ms: int,
        turn_at: datetime,
        wake_score: float | None = None,
        wake_word: str | None = None,
    ) -> None:
        """A stage of this turn ran past its limit (domovoi/turn_watchdog.py):
        one line naming the room and the stage, the stall noted for
        /v1/health, the history entry closed ("no answer — timed out", or
        "couldn't make out what was said" when speech recognition never
        produced a transcript), and the room told — a short spoken apology,
        or ``error`` + ``response_end`` when it can't be said — so the
        satellite leaves its "thinking" ring and listens again."""
        turn_watchdog.note_stall(stage, self.room_id)
        log.warning(
            "stream %s: voice turn timed out after %.1f s while %s: no reply; "
            "ending the turn (if this keeps happening, restart Domovoi — the "
            "Health page says when speech recognition is stuck)",
            self.room_id, waited, stage,
        )
        if history is None:
            if trigger != "barge_in":
                self._track_history_write(turn_history.record_unheard(
                    room_id=self.room_id, session_id=self.session_id, trigger=trigger,
                    audio_ms=audio_ms, reason=turn_history.TIMED_OUT, at=turn_at,
                    wake_score=wake_score, wake_word=wake_word,
                ))
        else:
            self._close_history_later(history, turn_history.TIMED_OUT)
        await self._tell_turn_failed(
            f"no reply: timed out while {stage}", trigger=trigger, stage=stage)
        await self._resume_music_after_failed_turn(trigger)
        timing_write = self._finish_turn_timings(timings, trigger=trigger, response=response)
        if timing_write is not None:
            await asyncio.shield(timing_write)

    async def _screen_overheard(
        self,
        transcript: str,
        *,
        trigger: str | None,
        capture_meta: dict[str, Any] | None,
        audio_seconds: float,
    ) -> "overheard.Verdict":
        """What this turn is (domovoi/overheard.py). Reads the session's
        parked question only for a long capture that may be ignored (a "yes"
        or a choice's reply at its start is a command too); a session in
        chat mode is left to the chat (it has an open mic by design)."""
        exit_reason = (capture_meta or {}).get("end_reason")
        if not isinstance(exit_reason, str):
            exit_reason = None
        if (
            trigger not in overheard.GUARDED_TRIGGERS
            or not overheard.is_long(transcript, exit_reason=exit_reason, audio_seconds=audio_seconds)
        ):
            return overheard.screen(
                transcript, trigger=trigger, exit_reason=exit_reason,
                audio_seconds=audio_seconds, bot_name=settings.bot_name,
            )
        pending = None
        if self.session_id is not None:
            try:
                async with session_scope() as s:
                    ctx_data = await SessionRepository(s).get_context(self.session_id) or {}
            except Exception as e:  # noqa: BLE001 — screened as if nothing were parked
                log.warning("stream %s: session context unreadable for the long-capture "
                            "check: %s", self.room_id, e)
                ctx_data = {}
            if ctx_data.get("conversational_mode") and not self._chat_muted_out:
                return overheard.Verdict(overheard.ROUTE, transcript)
            pending = ctx_data.get("pending_confirmation")
        return overheard.screen(
            transcript, trigger=trigger, exit_reason=exit_reason,
            audio_seconds=audio_seconds, pending=pending, bot_name=settings.bot_name,
        )

    async def _ignore_overheard(
        self,
        transcript: str,
        *,
        verdict: "overheard.Verdict",
        trigger: str | None,
        audio_ms: int,
        turn_at: datetime,
        wake_score: float | None,
        wake_word: str | None = None,
    ) -> None:
        """A long capture that is background talk: no answer, no routing (so
        no action and no intents_log row, like a blank capture), the history
        row saying "ignored", and the satellite back to idle at once —
        ``response_end`` with no ``response_start``, which it takes as the
        end of the turn (no error ring, no "no answer" clip, the reply
        deadline satisfied). The music the wake word stopped comes back."""
        log.info(
            "stream %s: ignoring a %s capture as background talk (%s; %.1f s%s): %r",
            self.room_id, trigger, verdict.why, audio_ms / 1000,
            f", wake score {wake_score:.2f}" if wake_score is not None else "",
            said(transcript),
        )
        entry = turn_history.start_entry(
            room_id=self.room_id, session_id=self.session_id,
            user_text=transcript, trigger=trigger,
            audio_ms=audio_ms, at=turn_at, wake_score=wake_score, wake_word=wake_word,
        )
        self._close_history_later(entry, turn_history.OVERHEARD)
        await self._safe_send_text({
            "type": "response_end",
            "interrupted": True,
            "expect_followup": False,
            # The satellite pauses its wake word for [wake] cooldown_sec
            # after this turn (satellite/wake_gate.py); an older one
            # ignores the field.
            "ignored": True,
        })
        await self._resume_music_after_failed_turn(trigger)

    async def _end_false_wake(self, trigger: str | None, *, audio_bytes: int) -> None:
        """A capture that ended with no speech after its wake word (SAT-23):
        released like a blank capture (`_clean_transcript`) — no turn, no DB
        row — and its music restored."""
        log.info(
            "false wake in room=%s (trigger=%s): no speech in %.1f s after the "
            "wake word; ending quietly", self.room_id, trigger, audio_bytes / (16_000 * 2),
        )
        if self._wake_fired:
            log.info("stream %s: the false wake was %r", self.room_id, self._wake_fired)
        await self._safe_send_text({
            "type": "response_end",
            # As for a blank capture: the immediate-release path.
            "interrupted": True,
            "expect_followup": False,
        })
        await self._resume_music_after_failed_turn(trigger)
        if self.room_id not in (getattr(self.ws.app.state, "resumable_music", None) or {}):
            # Music held silent on the room's synced playout for the
            # capture (no resume entry): it comes back now, as at a turn's
            # end.
            room_sound.unduck(self.ws.app, self.room_id)

    async def _resume_music_after_failed_turn(self, trigger: str | None) -> None:
        """A turn that ends with no routed reply — dropped (a blank capture,
        the wake greeting or the reply's own echo coming back, background
        talk), apologised for (a noisy capture, speech recognition down),
        timed out or failed — brings back the music its wake word (or its
        barge-in) stopped, as the auto-resume does after any turn that
        wasn't about music (`_process_utterance_turn`). Nothing else would:
        the satellite stopped its player for this capture, and only a
        routed turn's end decides the music again.

        A barge-in too (2026-11-22): the interrupted reply's turn makes no
        music decision because the barge-in turn's end makes it — so a
        barge-in whose capture is then dropped (most often the speaker's own
        echo) must, or the music stays off with MPD playing to nobody.

        Through `start_music`: sent now when the room is free, else held for
        when it is (a question's follow-up window, chat mode). Sending it
        also supersedes a start already held here — the one a question held
        for its answer, when that answer is this dropped turn. Not during a
        call (its end restores the music). Best-effort."""
        if self.dropin_peer is not None:
            return
        try:
            resumable = getattr(self.ws.app.state, "resumable_music", None) or {}
            url = resumable.get(self.room_id)
            if url:
                log.info(
                    "stream %s: the %s turn ended with no reply; bringing its music back",
                    self.room_id, trigger or "?",
                )
                await self.start_music(url)
            else:
                # Music held silent on the room's synced playout for the
                # capture (no resume entry) comes back now, as at a routed
                # turn's end. Until now only a routed turn and a false wake
                # did this: a blank, dropped or failed turn left the room
                # marked ducked for good.
                room_sound.unduck(self.ws.app, self.room_id)
        except Exception as e:  # noqa: BLE001
            log.warning("stream %s: resuming music after a turn with no reply failed: %s",
                        self.room_id, e)

    async def _tell_turn_failed(
        self, message: str, *, trigger: str | None, stage: str | None = None,
    ) -> None:
        """End a turn that has no reply so the satellite recovers: the
        apology, spoken (response_start … response_end), within
        turn_watchdog.APOLOGY_TTS_SEC; else ``error`` + ``response_end``
        (the satellite's error frame shows red briefly and listens again;
        it says nothing). A barge-in turn gets no apology: its capture may
        be the speaker's own echo (see `_respond_stt_unavailable`)."""
        if trigger != "barge_in":
            try:
                async with asyncio.timeout(turn_watchdog.APOLOGY_TTS_SEC):
                    if await self._speak_system_line(
                        turn_watchdog.APOLOGY_TEXT, matched_handler="turn_timeout",
                    ):
                        return
            except TimeoutError:
                log.warning("stream %s: the apology could not be said in time", self.room_id)
        self._error_why = f"turn_timeout_{_stage_code(stage)}"
        await self._safe_send_text({"type": "error", "message": message})
        await self._safe_send_text({
            "type": "response_end",
            "interrupted": True,
            "expect_followup": False,
        })

    async def _fail_turn(
        self,
        e: BaseException,
        *,
        timings: TurnTimings,
        trigger: str | None,
        response: Any,
        history: turn_history.HistoryEntry | None,
        stage: str,
        audio_ms: int,
        turn_at: datetime,
        wake_score: float | None = None,
        wake_word: str | None = None,
        reply_begun: bool = False,
    ) -> None:
        """The turn raised: the failure said out loud, the history entry
        closed ("no answer — something went wrong"; a request that never
        got a transcript is recorded as not made out), what got done timed.

        Said out loud (capability N5: never silence): when no reply had
        begun, :data:`TURN_FAILED_TEXT` is spoken (response_start … audio …
        response_end) within turn_watchdog.APOLOGY_TTS_SEC. A handler's or a
        plugin's failure doesn't get here — route() answers it with the same
        line, recorded — this is the rest (the database gone, the commit).
        A barge-in turn says nothing (its capture may be the speaker's own
        echo), and a reply already under way isn't talked over: those, and
        a line that can't be said (TTS down too), end as before with
        ``error`` + ``response_end``."""
        log.error("stream %s: response task failed", self.room_id, exc_info=e)
        if not reply_begun and trigger != "barge_in":
            try:
                async with asyncio.timeout(turn_watchdog.APOLOGY_TTS_SEC):
                    spoken = await self._speak_system_line(
                        TURN_FAILED_TEXT, matched_handler="turn_failed",
                    )
            except TimeoutError:
                log.warning("stream %s: the failure could not be said in time", self.room_id)
                spoken = False
        else:
            spoken = False
        if not spoken:
            self._error_why = f"turn_failed_{_stage_code(stage)}"
            await self._safe_send_text({"type": "error", "message": str(e)})
            # Pair the error with a terminal response_end so the
            # satellite's mic thread unblocks `_await_response_with_barge`
            # and returns to wake-word listen. Without this pairing the
            # Pi can hang on a single backend hiccup (DB unreachable
            # mid-turn, handler exception, etc.); see the 2026-05-08
            # 19:09 incident — DB went down, sat got `error` only, mic
            # stayed parked until the WS dropped. `interrupted=True`
            # because the user didn't get a real response.
            await self._safe_send_text({
                "type": "response_end",
                "interrupted": True,
                "expect_followup": False,
            })
        if history is None:
            if stage == STAGE_STT and trigger != "barge_in":
                self._track_history_write(turn_history.record_unheard(
                    room_id=self.room_id, session_id=self.session_id, trigger=trigger,
                    audio_ms=audio_ms, reason=turn_history.ERROR, at=turn_at,
                    wake_score=wake_score, wake_word=wake_word,
                ))
        else:
            self._close_history_later(history, turn_history.ERROR)
        # The music comes back, unless what failed was asked to stop it.
        if getattr(response, "music_action", None) != "stop":
            await self._resume_music_after_failed_turn(trigger)
        # A turn can fail after its row committed (TTS down): record
        # how far it got.
        timing_write = self._finish_turn_timings(
            timings, trigger=trigger, response=response,
        )
        if timing_write is not None:
            await asyncio.shield(timing_write)

    def _turn_discarded(self, arbiter_turn: str | None) -> None:
        """The turn ends with nothing said back. Told before anything more is
        sent, so a late start behind it isn't taken for a duplicate."""
        if arbiter_turn is not None:
            wake_claims.arbiter(self.ws.app).unanswered(arbiter_turn)

    async def _process_utterance(self, pcm_bytes: bytes, **kw: Any) -> None:
        """One utterance's turn, marked in progress for its whole length
        (domovoi/voice_activity.py): a document job on the home server
        waits between its parts while a voice turn is being answered.
        ``handover`` (1.5.0): another device's stream was picked for this
        turn (domovoi/wake_claims.py); the turn waits for its end and
        transcribes it instead of this capture."""
        handover = kw.pop("handover", None)
        if handover is not None and handover.handed:
            kw["passed_on"] = True
        fallback = kw.pop("owner_fallback", None) or {}
        if handover is not None:
            # A turn passed on from a muted owner may still be in mid-command.
            heard = await handover.pcm(
                wake_claims.STALE_CAPTURE_SEC if handover.handed
                else wake_claims.HANDOVER_WAIT_SEC
            )
            if handover.handed:
                self._passed_task = None
            if handover.handed and not handover.usable:
                # Nothing of the muted owner's to fall back on.
                log.info("stream %s: the passed-on turn heard no whole command; "
                         "ending quietly", self.room_id)
                self._turn_discarded(kw.get("arbiter_turn"))
                if self.dropin_peer is None:
                    await self._music_after_given_up_turn()
                return
            if not handover.usable:
                # The owner's own capture instead; one that heard nothing
                # is a false wake, not silence to make words from.
                if fallback.get("silent"):
                    self._turn_discarded(kw.get("arbiter_turn"))
                    await self._end_false_wake(kw.get("trigger"), audio_bytes=len(pcm_bytes))
                    return
                kw["stt_window"] = fallback.get("stt_window")
            else:
                pcm_bytes = heard
                kw["mic_satellite_id"] = handover.satellite_id
                kw["audio_room_id"] = handover.room_id
                if handover.handed:
                    # How this audio ended, not the muted capture (a lone
                    # "Stop" over silence is dropped).
                    kw["capture_meta"] = {
                        **(kw.get("capture_meta") or {}),
                        "end_reason": handover.stream.reason,
                    }
        async with voice_activity.turn("satellite"), self._reply_scope():
            await self._process_utterance_turn(pcm_bytes, **kw)

    async def _process_utterance_turn(
        self,
        pcm_bytes: bytes,
        *,
        greeting_played: bool = False,
        trigger: str | None = None,
        received_at: float | None = None,
        greeting_clip: str | None = None,
        ack_before_capture: bool = False,
        reuse: _Speculation | None = None,
        speculations: list[_Speculation] | None = None,
        endpoint_silence_ms: int | None = None,
        early_commit: _Committed | None = None,
        hold_ms: int | None = None,
        capture_meta: dict[str, Any] | None = None,
        capture_clock: _CaptureClock | None = None,
        wake_score: float | None = None,
        wake_word: str | None = None,
        mic_satellite_id: str | None = None,
        stt_window: tuple[int, int] | None = None,
        audio_room_id: str | None = None,
        arbiter_turn: str | None = None,
        passed_on: bool = False,
    ) -> None:
        interrupted = False
        response = None
        hang_up_only = self._hang_up_only
        # The reply has started going out (`_fail_turn` then doesn't talk
        # over it with the failure line).
        reply_begun = False
        # The reply's length is the audio sent from here on; the room's
        # music_ready handshake as routing left it, for undoing a music
        # start the reply announced if a barge-in cuts it (TURN-18).
        audio_mark = getattr(self, "_audio_sent_sec", 0.0)
        music_handshake: Any = None
        # Whether the room had music to resume before this turn routed
        # (`_music_start_undoable`).
        had_resume = False
        transcript = ""
        # What speech recognition hears: the whole capture, or for one cut
        # off at its cap in a loud room, from where its speech began
        # (loud_room.stt_window). Everything else keeps the whole capture.
        stt_pcm = pcm_bytes if stt_window is None else pcm_bytes[stt_window[0]:stt_window[1]]
        if stt_window is not None:
            log.info(
                "stream %s: capped capture: transcribing %.1f-%.1f s of %.1f s "
                "(from its first voiced frame)", self.room_id,
                stt_window[0] / 32_000, stt_window[1] / 32_000, len(pcm_bytes) / 32_000,
            )
        # A long capture (domovoi/overheard.py) opens no follow-up mic; a
        # capped one doesn't reach the tool model.
        long_capture = False
        capped_capture = False
        loud_command = False
        # The turn watchdog (domovoi/turn_watchdog.py; incident 2026-11-09,
        # every room "thinking" for good behind a wedged speech recognition).
        # Speech recognition gets turn_watchdog.stt_cap() of the recording's
        # length; the whole turn up to its first reply frame (the reply, or
        # the interim line before a cold model load) gets
        # voice_reply_timeout_sec — disarmed by that frame
        # (`_reply_started`). `stage` is where the turn is, for the line
        # that names a stage that never returned.
        audio_seconds = len(pcm_bytes) / (16_000 * 2)
        audio_ms = int(round(audio_seconds * 1000))
        turn_at = datetime.now(timezone.utc)
        turn_t0 = time.perf_counter()
        stage = STAGE_STT
        stt_deadline = asyncio.get_running_loop().time() + turn_watchdog.stt_cap(audio_seconds)
        reply_guard = asyncio.timeout(max(0.1, float(settings.voice_reply_timeout_sec)))
        self._reply_guard = (asyncio.current_task(), reply_guard)
        # Until the first reply frame: `working` every WORKING_EVERY_SEC,
        # so the satellite's long reply backstop knows a slow turn (a cold
        # model load, a slow tool call) is still alive.
        self._start_working_beat(lambda: stage)
        # This turn's row in the room's history (domovoi/turn_history.py),
        # written pending as soon as the transcript exists.
        history: turn_history.HistoryEntry | None = None
        # Per-stage stopwatch (domovoi/turn_timings.py). `received_at` is the
        # utterance_end arrival (or the early commit); a direct call starts
        # the clock now.
        timings = TurnTimings(started=received_at, audio_bytes=len(pcm_bytes))
        if endpoint_silence_ms is not None:
            timings.stages["endpoint_silence_ms"] = endpoint_silence_ms
        if early_commit is not None:
            # This server ended the capture: tell the satellite first, so
            # it stops listening before the reply starts playing.
            early_commit.timings = timings
            timings.flags["early_commit"] = early_commit.tier
            if hold_ms is not None:
                timings.stages["early_commit_hold_ms"] = hold_ms
            await self._safe_send_text({"type": "end_capture", "utt": early_commit.utt})
        try:
            async with reply_guard:
                # ── Transcribe and clean ─────────────────────────────────────
                heard = await self._transcribe_turn(
                    stt_pcm, timings=timings, trigger=trigger,
                    reuse=reuse, speculations=speculations or [],
                    stt_deadline=stt_deadline,
                )
                if capture_clock is not None:
                    # When the capture's frames, its pause and its decode
                    # happened against the pace it was spoken at — the copy the
                    # turn used, else the latest one (turn_timings).
                    timings.flags.update(capture_clock.flags(
                        reuse or (speculations[-1] if speculations else None)
                    ))
                if heard is None:
                    # Speech recognition is off (it didn't load at boot): the
                    # room heard why; the history says it too.
                    if trigger != "barge_in":
                        self._track_history_write(turn_history.record_unheard(
                            room_id=self.room_id, session_id=self.session_id,
                            trigger=trigger, audio_ms=audio_ms,
                            reason=turn_history.SPEECH_OFF, at=turn_at,
                            wake_score=wake_score, wake_word=wake_word,
                        ))
                    return
                self._said_didnt_catch = False
                transcript = await self._clean_transcript(
                    heard.text, greeting_played=greeting_played, trigger=trigger,
                    audio_bytes=len(stt_pcm), greeting_clip=greeting_clip,
                    ack_before_capture=ack_before_capture,
                    heard_speech=(capture_meta or {}).get("end_reason") == "vad_silence_after_speech",
                )
                if transcript is None:
                    if not self._said_didnt_catch:
                        self._turn_discarded(arbiter_turn)
                    return
                if hang_up_only and not dropin_handler.is_hang_up(transcript):
                    # Still counted: a second satellite of the room, not in
                    # the call, would run the very words held back here.
                    await self._safe_send_text({
                        "type": "response_end", "interrupted": True,
                        "expect_followup": False, "ignored": True,
                    })
                    return
                if self._wants_second_hearing(
                    heard, transcript, early_commit=early_commit is not None,
                ):
                    stage = STAGE_SECOND_HEARING
                    heard, transcript = await self._hear_again(
                        stt_pcm, heard, transcript, timings=timings, trigger=trigger,
                        greeting_played=greeting_played, greeting_clip=greeting_clip,
                        ack_before_capture=ack_before_capture, stt_deadline=stt_deadline,
                    )

                # ── Background talk? ─────────────────────────────────────────
                # A long capture (20 s / 60 words and more) opens no
                # follow-up. One the satellite cut off at its recording cap
                # after 20 s is the command at its start, a question put to
                # the assistant, or background talk that gets no answer at
                # all (domovoi/overheard.py). One that ended on a pause is
                # a person's, and is routed as always.
                verdict = await self._screen_overheard(
                    transcript, trigger=trigger, capture_meta=capture_meta,
                    audio_seconds=audio_seconds,
                )
                long_capture = verdict.long
                capped_capture = verdict.capped
                # The command at its start: said back, and asked about
                # first when it would change the house (loud_room).
                loud_command = verdict.capped and verdict.action == overheard.COMMAND
                if verdict.action == overheard.IGNORE:
                    self._turn_discarded(arbiter_turn)
                    await self._ignore_overheard(
                        transcript, verdict=verdict, trigger=trigger,
                        audio_ms=audio_ms, turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                    )
                    return
                if verdict.text != transcript:
                    log.info(
                        "stream %s: long capture (%s): routing %r of %r",
                        self.room_id, verdict.why, said(verdict.text), said(transcript),
                    )
                    transcript = verdict.text
                elif verdict.long:
                    log.info("stream %s: long capture (%s): no follow-up",
                             self.room_id, verdict.why)

                # ── Respond ──────────────────────────────────────────────────
                # The history shows what was said from now on, the reply
                # pending. Written in a task of its own: nothing waits for
                # it but the turn's record (router._persist_turn).
                history = turn_history.start_entry(
                    room_id=self.room_id, session_id=self.session_id,
                    user_text=transcript, trigger=trigger,
                    audio_ms=audio_ms, at=turn_at, wake_score=wake_score, wake_word=wake_word,
                    # 1.5.0: the device that owned the turn, and the mic
                    # it was transcribed from (another device's, when
                    # that one heard it best).
                    satellite_id=self.satellite_id,
                    mic_satellite_id=mic_satellite_id or self.satellite_id,
                )
                await self._safe_send_text({"type": "transcript", "text": transcript})

                probe: ConnectivityProbe = self.ws.app.state.probe

                # Pre-router voice identification: embed the utterance, look
                # up a matching `people` row, compute the presence tier so
                # downstream handlers and audit queries know who's talking
                # and how aggressively to prompt for identity. Best-effort —
                # any failure leaves person_id=None / presence_tier="high"
                # rather than blocking the response cycle. A speculative
                # transcript brings the embedding of its copy, computed right
                # after its decode; the matching (and its last_seen and
                # per-room learning) runs here, once per turn, either way.
                from domovoi import voice_identifier
                from domovoi.voice_identifier import identify
                stage = STAGE_IDENTIFY
                stage_t0 = time.perf_counter()
                id_limit = max(0.1, float(settings.voice_identify_timeout_sec))
                id_budget = asyncio.timeout(id_limit)
                # Why there is no result, when there is none (V049).
                id_outcome: str | None = None
                # Captured during a live drop-in (or opened in one): the
                # other room's voice may be in it, from this room's
                # speaker. Scored as usual, but never learned from.
                in_call = self.dropin_peer is not None or bool(
                    (capture_meta or {}).get("in_call")
                )
                # Heard on a microphone in another room than this turn's
                # (another device heard best, or took over from a muted
                # one): far-field audio, scored but never learned from.
                far_mic = audio_room_id is not None and audio_room_id != self.room_id
                no_learning: dict[str, Any] = (
                    {"learn": False} if in_call or far_mic else {}
                )
                mic_id = mic_satellite_id or self.satellite_id
                try:
                    async with id_budget:
                        await self._copy_embedding(heard)
                        if heard.embedded:
                            ident = await identify(
                                pcm_bytes, embedding=heard.embedding, room_id=self.room_id,
                                satellite_id=mic_id, **no_learning,
                            )
                        else:
                            ident = await identify(
                                pcm_bytes, room_id=self.room_id,
                                satellite_id=mic_id, **no_learning,
                            )
                except TimeoutError as e:
                    if not id_budget.expired():
                        log.warning("voice identification failed: %s", e)
                        id_outcome = voice_identifier.OUTCOME_ERROR
                    else:
                        id_outcome = voice_identifier.OUTCOME_TIMEOUT
                        # Best-effort, like a failure: the turn goes on
                        # unidentified. Noted for the Health page — the
                        # embedder shares the speech workers.
                        turn_watchdog.note_stall(STAGE_IDENTIFY, self.room_id)
                        log.warning(
                            "stream %s: voice turn timed out after %.0f s while %s; "
                            "going on unidentified", self.room_id, id_limit, STAGE_IDENTIFY,
                        )
                    ident = None
                except Exception as e:
                    log.warning("voice identification failed: %s", e)
                    ident = None
                    id_outcome = voice_identifier.OUTCOME_ERROR
                timings.stage("identify_ms", stage_t0)
                stage = STAGE_REPLY
                # How identification scored this turn, whatever happened
                # (too short, nobody enrolled, timed out, opted out): logged
                # for every satellite turn and kept on its history row
                # (V049). On the entry at once, so the router's record has
                # it even before the row's own write has run.
                voice_match = voice_identifier.VoiceMatch.of(
                    ident, outcome=id_outcome, speech_seconds=audio_seconds,
                )
                if history is not None:
                    history.voice_match = voice_match
                self._track_history_write(turn_history.record_voice_match(
                    history, voice_match, room_id=self.room_id, session_id=self.session_id,
                ))

                person_id = ident.person_id if ident else None
                if person_id is not None and history is not None:
                    # The pending row names its speaker now, so "forget what
                    # this person said" finds it even if no answer comes.
                    history.person_id = person_id
                    self._track_history_write(
                        turn_history.set_person(history, room_id=self.room_id)
                    )
                presence_tier = ident.presence_tier if ident else None
                embedding_bytes: bytes | None = None
                if ident is not None and ident.embedding is not None:
                    embedding_bytes = ident.embedding.astype("float32").tobytes()

                # Stamp the most-recent WiFi self-report from this room's Pi
                # into the Context so WifiHandler's diagnostic path can
                # answer "how's your wifi" without another round-trip. Empty
                # dict when the Pi hasn't pushed yet (first 60 s after connect).
                wifi_status = self.ws.app.state.wifi_status.get(self.satellite_id, {})
                # Same for the satellite's current output volume, so a relative
                # "turn it up" bumps against the real level (None until the Pi
                # reports via volume_status on connect).
                satellite_volume = self.ws.app.state.satellite_volume.get(self.satellite_id)
                # The voice this room reports speaking in (None until the Pi
                # pushes voice_status, or if it never sets one → registry
                # default). VoiceHandler reads it via Context.voice to answer
                # "what voice are you using".
                satellite_voice = self.ws.app.state.satellite_voice.get(self.room_id)
                # Lets the turn say a line during a slow stage (a model slow
                # to answer) instead of leaving the room silent through it.
                interim = _InterimSpeech(self, satellite_voice)
                ctx = Context(
                    room_id=self.room_id,
                    satellite_id=self.satellite_id,
                    session_id=self.session_id,
                    online=probe.online,
                    bot_name=settings.bot_name,
                    person_id=person_id,
                    presence_tier=presence_tier,
                    embedding_bytes=embedding_bytes,
                    voice_candidates=list(getattr(ident, "candidates", ()) or ()),
                    voice_outcome=voice_match.outcome,
                    voice_speech_sec=getattr(ident, "speech_seconds", None),
                    trigger=trigger,
                    wifi_status=wifi_status,
                    satellite_volume=satellite_volume,
                    voice=satellite_voice,
                    app=self.ws.app,
                    timings=timings,
                    history_entry=history,
                    speak_interim=interim.say,
                    turn_started=time.monotonic(),
                    stream_qa=True,
                    # A long capture: no follow-up question, and no handler
                    # parks one ("did you mean X?"); a capped one: no tool
                    # model either.
                    long_capture=long_capture,
                    capped_capture=capped_capture,
                    loud_command=loud_command,
                    answerable=not long_capture,
                    in_call=in_call or self.dropin_peer is not None,
                    far_mic=far_mic,
                    mic_muted=passed_on,
                )
                intent = Intent(
                    transcript=transcript,
                    room_id=self.room_id,
                    session_id=self.session_id,
                )

                # ── Conversational chat-mode bypass (Feature 8) ──────────────
                # BEFORE running the command-mode router, check whether this
                # session is in conversational chat mode (set by ChatModeHandler
                # into sessions.context). If so, this turn does NOT route through
                # the handler registry at all — it either ends the chat (exit
                # phrase) or goes to the Letta agent. Command mode is completely
                # untouched: when not in chat mode, `conversational_mode` is
                # falsey and we fall straight through to the normal route() path,
                # so the only added cost on a command turn is one cheap
                # session-context read.
                # From here a command may be carried out, answered or not.
                self._turn_acted = True
                # Taken on every turn, with a session or not: a new
                # connection has none yet, and a mark kept until later would
                # end a chat opened after the mute.
                muted_out, self._chat_muted_out = self._chat_muted_out, False
                if self.session_id is not None:
                    try:
                        async with session_scope() as s:
                            chat_ctx = await SessionRepository(s).get_context(
                                self.session_id
                            )
                        if muted_out and chat_ctx.get("conversational_mode"):
                            # A talked-over "let's chat" left it stored: the
                            # mute ended that chat, on the device too.
                            chat_ctx = {**chat_ctx, "conversational_mode": None}
                            if await self._clear_chat_mode() is False:
                                self._chat_muted_out = True     # again next turn
                            await self.send_chat_end(reason="muted")
                    except BaseException as e:
                        # Whatever fails, the chat ends: the mark is kept.
                        if muted_out:
                            self._chat_muted_out = True
                            self.conversational_mode = False
                            if isinstance(e, Exception):
                                await self.send_chat_end(reason="muted")
                        raise
                    # Refresh the in-memory mirror from the authoritative DB flag
                    # (covers a reconnect that re-bound this session mid-chat).
                    # Not put back by a turn that read it before a mute.
                    self.conversational_mode = (
                        bool(chat_ctx.get("conversational_mode")) and not self._mute_heard
                    )
                    if chat_ctx.get("conversational_mode"):
                        # Chat mode is outside the reply limit: Letta has
                        # its own timeout, and the chat turn swallows a
                        # cancel to record what was said.
                        self._release_reply_guard(reply_guard)
                        await self._run_chat_turn(
                            transcript=transcript,
                            ctx=ctx,
                            session_id=self.session_id,
                            # AI features turned off mid-chat: the chat ends
                            # (its goodbye), as if asked to — nothing may ask
                            # the model now (domovoi/ai_features.py).
                            # Nor may a command finished by another device
                            # keep this muted one chatting.
                            exiting=(
                                passed_on or _is_chat_exit(transcript)
                                or ai_features.turned_off()
                            ),
                        )
                        # The chat row carries the pre-route stages (see
                        # _persist_chat_turn); nothing to merge afterwards.
                        self._log_turn_timings(timings, trigger=trigger, matched_path="chat")
                        # Its record writes the history row; if that failed,
                        # the row says no answer was recorded.
                        self._settle_history_later(history, None)
                        return

                # Shadow only (domovoi/fast_lane.py): what the streaming fast lane
                # would have done, against what Whisper heard, logged and noted
                # on the timings. The routing below is untouched.
                self._fastlane = fast_lane.settle(self._fastlane, transcript, timings)

                stage_t0 = time.perf_counter()
                # Routing has started: from here the models' own limits
                # govern (a tool-model call, a cold load, the first
                # sentence of an answer), so the reply limit moves out to
                # outlast all of them; it stays only as the backstop for a
                # stage that never returns.
                self._extend_reply_guard(reply_guard)
                had_resume = self.room_id in (
                    getattr(self.ws.app.state, "resumable_music", None) or {}
                )
                async with session_scope() as s:
                    response = await route(intent, ctx, s)
                    streamed = getattr(response, "qa_stream", None) is not None
                    if not streamed:
                        # A streamed answer is recorded once it has been said
                        # (_speak_streamed_answer); these hooks run with it.
                        await self._voice_profile_hooks(
                            s, response=response, ctx=ctx, ident=ident,
                            person_id=person_id, transcript=transcript,
                            audio_seconds=audio_seconds,
                        )
                self.session_id = response.session_id
                music_handshake = getattr(
                    self.ws.app.state, "pending_music_start", {}
                ).get(self.room_id)

                reply_begun = True
                if streamed:
                    # A Q&A answer: its first sentence is spoken while the model
                    # is still writing the rest. route_ms ends at that sentence.
                    response = await self._speak_streamed_answer(
                        response, ctx=ctx, ident=ident, person_id=person_id,
                        transcript=transcript, audio_seconds=audio_seconds,
                        timings=timings, stage_t0=stage_t0, interim=interim,
                        satellite_voice=satellite_voice,
                    )
                else:
                    # The whole routing transaction, commit included.
                    timings.stage("route_ms", stage_t0)
                    await self._speak_response(
                        response, timings=timings, interim=interim,
                        satellite_voice=satellite_voice,
                    )
            # Outside the reply limit: the reply has been sent, and this is
            # only the wait for it to be heard before its changes happen.
            await self._hold_reply_effects(
                response, getattr(self, "_audio_sent_sec", 0.0) - audio_mark,
            )
        except asyncio.CancelledError:
            interrupted = True
            # Talked over, or the room's connection closed, before an
            # answer was recorded: the history says so (an answer recorded
            # meanwhile wins — a streamed one is recorded even when cut
            # short). A turn cut off before its row existed still leaves
            # one (TURN-28).
            self._record_cut_off_turn(
                history, transcript=transcript, trigger=trigger, audio_ms=audio_ms,
                turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                mic_satellite_id=mic_satellite_id,
            )
            barged = (
                getattr(self, "_barged_task", None) is not None
                and self._barged_task is asyncio.current_task()
            )
            if barged:
                # Read once: the session holds no finished turn's task.
                self._barged_task = None
            if self.dropin_peer is not None:
                pass
            elif barged and _music_start_undoable(response, had_resume):
                # The music the reply announced never starts: its handler
                # only prepared the player, paused (TURN-18).
                self._undo_music_start(
                    response.music_stream_url, music_handshake, sent=False,
                )
            elif (
                not barged
                and getattr(response, "music_action", None) == "start"
                and getattr(response, "music_stream_url", None)
                and not getattr(response, "dropin_action", None)
            ):
                # A plain wake word (this device's, or a linked room's
                # device through the wake claims) part-way through the
                # reply or once it was out: the next command, not a "no".
                # The handler has already put the new music on the player,
                # paused, and stamped it as now playing; the room is left
                # resumable on it, as when the wake lands in the start's
                # own stream wait — the next turn's end brings it back,
                # and now-playing stays true to it. (Left alone, the
                # player sat paused on a song nothing would resume.)
                self.ws.app.state.resumable_music[self.room_id] = response.music_stream_url
                note_paused_by_person(self.ws.app, self.room_id, False)
        except (TurnStalled, TimeoutError) as e:
            if isinstance(e, TurnStalled):
                await self._end_stalled_turn(
                    e.stage, e.limit_s, trigger=trigger, timings=timings,
                    response=response, history=history,
                    audio_ms=audio_ms, turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                )
            elif reply_guard.expired():
                await self._end_stalled_turn(
                    stage, time.perf_counter() - turn_t0, trigger=trigger,
                    timings=timings, response=response,
                    history=history, audio_ms=audio_ms, turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                )
            else:
                # A TimeoutError of somebody else's (a client's own limit):
                # an ordinary failure.
                await self._fail_turn(
                    e, timings=timings, trigger=trigger, response=response,
                    history=history,
                    stage=stage, audio_ms=audio_ms, turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                    reply_begun=reply_begun,
                )
            return
        except Exception as e:
            await self._fail_turn(
                e, timings=timings, trigger=trigger, response=response,
                history=history,
                stage=stage, audio_ms=audio_ms, turn_at=turn_at, wake_score=wake_score, wake_word=wake_word,
                reply_begun=reply_begun,
            )
            return
        finally:
            guard = getattr(self, "_reply_guard", None)
            if guard is not None and guard[1] is reply_guard:
                self._reply_guard = None
            self._stop_working_beat()

        # A long capture opens no follow-up mic, whatever its reply asked
        # (domovoi/overheard.py): the TV that kept the capture open would
        # answer it, and the room would talk to the TV in a loop. Cleared on
        # the response itself, so the music hold below agrees.
        if (
            long_capture and response is not None and getattr(response, "expect_followup", False)
            # Except "It's loud in here. Should I ...?" (loud_room): its
            # answer is screened like any capture, so only a yes or a no
            # said first counts.
            and not (getattr(response, "data", None) or {}).get("loud_confirm")
        ):
            log.info("stream %s: long capture: not listening for a follow-up", self.room_id)
            response.expect_followup = False
        # Passed on from a muted microphone: there is none here to listen on.
        # Nor once the device has said it was muted.
        if (
            (passed_on or self._mute_heard) and response is not None
            and getattr(response, "expect_followup", False)
        ):
            response.expect_followup = False
        # No follow-up listen in a call, or after a turn that opens one (or
        # an announcement): the satellite's follow-up capture and the call
        # would share one microphone and one speaker. The capture held the
        # room's mic out of the call (its frames went to the turn, not the
        # relay), took the other room's voice from the speaker for a reply,
        # and a reply's own end then waited on a speaker the call never
        # lets go of, leaving the room deaf until the call was ended from
        # the dashboard. Cleared on the response, so the music hold agrees.
        if (
            response is not None and getattr(response, "expect_followup", False)
            and (self.dropin_peer is not None or starts_live_audio(response))
        ):
            log.info("stream %s: drop-in or announcement: not listening for a follow-up",
                     self.room_id)
            response.expect_followup = False

        # A reply that was spoken but whose record failed: the pending row
        # takes what was said rather than staying "waiting for an answer".
        if not interrupted:
            self._settle_history_later(history, response)

        # The turn's timings, before anything below can be cancelled: the
        # log line now, and the post-route write in a task of its own that
        # runs alongside the end frame and the fan-outs and is awaited
        # last. Its own task because a barge-in cancels this one and the
        # satellite's utterance_start, right behind it, cancels it again —
        # which would land on the write and lose the stages of exactly the
        # turns somebody talked over.
        timing_write = self._finish_turn_timings(timings, trigger=trigger, response=response)
        # An opted-in room's command recording, scheduled here for the same
        # reason: its own task, so the cancels below can't lose it.
        capture_write = self._keep_capture(
            pcm_bytes, trigger=trigger, meta=capture_meta, transcript=transcript,
            response=response, timings=timings, interrupted=interrupted,
            audio_room_id=audio_room_id,
        )

        # `expect_followup` lets handlers ask the Pi to capture the
        # user's reply without requiring a fresh wake word. Skipped on
        # `interrupted=True` because the bot's question got cut off —
        # we never asked, so we shouldn't expect.
        expect_followup = bool(
            not interrupted
            and response is not None
            and getattr(response, "expect_followup", False)
        )
        # `pi_action` carries a Pi-local side-effect for after playback
        # drains (currently only WifiHandler's reassociate_wifi). Same
        # interrupted-skip as expect_followup: if the user cut us off,
        # we never finished saying "OK, reconnecting now" so don't
        # silently kick the WS.
        pi_action: str | None = (
            getattr(response, "pi_action", None)
            if response is not None and not interrupted
            else None
        )
        pi_action_arg = (
            getattr(response, "pi_action_arg", None)
            if response is not None and not interrupted
            else None
        )
        end_frame: dict[str, Any] = {
            "type": "response_end",
            "interrupted": interrupted,
            "expect_followup": expect_followup,
        }
        pi_action, pi_action_arg = self._declared_pi_action(pi_action, pi_action_arg)
        if pi_action is not None:
            end_frame["pi_action"] = pi_action
            if pi_action_arg is not None:
                end_frame["pi_action_arg"] = pi_action_arg
        await self._safe_send_text(end_frame)

        # Chat-mode open-mic kickoff (Feature 8). ChatModeHandler flips the
        # session into conversational_mode and parks a one-shot
        # `chat_start_pending` marker in sessions.context (it has no socket to
        # send the frame itself). Now that the ENTER ack has fully streamed,
        # send the `chat_start` frame so the Pi opens its open mic, and clear
        # the marker. Skipped on `interrupted` — if the user barged over the
        # "let's chat" ack, they never heard it, so don't silently open the
        # mic; the marker stays parked and a later non-interrupted turn (or a
        # re-entry) opens it. Mirrors the dropin fan-out's "act after the turn"
        # pattern but is driven by a context flag rather than a Response field.
        # Only after a chat-ENTER turn (ChatModeHandler) is the marker possibly
        # set — gate the context read on that so an ordinary command turn never
        # pays it (command-mode latency invariant).
        # Never on a passed-on turn: this device is muted, and a chat opened
        # on it would stream at the unmute with no wake word.
        if (
            not interrupted
            and not passed_on
            and self.session_id is not None
            and response is not None
            and response.matched_handler == "chat_mode"
        ):
            await self._maybe_send_chat_start()

        # Music coordination — only fire when the response completed
        # cleanly. Skipped on barge-in / cancel because the user just
        # interrupted, and skipped on exception because `response` is None.
        # The resume branch covers the most common surprise: music
        # playing, user says "what time is it", wake-word capture kills
        # mpg123 on the Pi, the response has no music_action, and
        # without resume the music would stay dead.
        #
        # `expect_followup` HOLDS every music_start emission (both the
        # explicit start and the auto-resume) for this turn. The bot just
        # asked the user a question and the satellite is about to capture
        # the wake-word-free reply; respawning mpg123 in that window
        # saturates the Pi's mic, trips noisy_capture, and traps the user
        # in a "having trouble hearing you" loop. The 2026-05-08 12:35
        # incident: "Add that to my library" → "should I add it too?" →
        # music auto-resumed → mic saturated → 4 noisy retries before the
        # user gave up. Music_stop still fires under expect_followup
        # because that's the safe direction. The URL stays in `resumable`,
        # so a followup turn (which will NOT carry expect_followup itself)
        # auto-resumes normally; and the start is held for the room
        # (`hold_music_start`) until the follow-up window has closed, so a
        # question nobody answers — the satellite's follow-up capture times
        # out with no utterance_end, and no turn follows — still gets the
        # music back (it used to stay off until the next wake word).
        # Drop-in turns are excluded entirely: while a call is live
        # (`dropin_peer` set) the Pi's output belongs to the relay, and a
        # turn that starts/ends a call (`dropin_action` set) has its music
        # suppress/restore handled by _begin_dropin / _end_dropin. Letting
        # the auto-resume branch fire here would respawn mpg123 and collide
        # with the call audio on the single ALSA card.
        # A stop is a stop even when talked over ("Stopped." cut off by a
        # barge-in): left resumable, the barge-in turn's end restarted it.
        stop_cut_off = (
            interrupted and response is not None and response.music_action == "stop"
        )
        if (
            (not interrupted or stop_cut_off)
            and response is not None
            and self.dropin_peer is None
            and not getattr(response, "dropin_action", None)
        ):
            resumable: dict[str, str] = self.ws.app.state.resumable_music
            # Or another satellite of this room is on a call: a player
            # started here would be heard on it, so the start is held.
            suppress_music_start = (bool(getattr(response, "expect_followup", False))
                                    or self._room_has_call())
            if response.music_action == "start" and response.music_stream_url:
                # Recorded FIRST, as `_admin_dispatch_music` does: the send
                # below can wait up to MUSIC_STREAM_READY_TIMEOUT_SEC for the
                # stream, and a wake word or a barge-in in that wait cancels
                # this turn. Recorded after, a room's first-ever play would
                # then be left paused on the new song with nothing for the
                # next turn to auto-resume.
                resumable[self.room_id] = response.music_stream_url
                # Something new was asked for: a pause from before no
                # longer holds (domovoi/music_pause.py).
                note_paused_by_person(self.ws.app, self.room_id, False)
                if not suppress_music_start:
                    # Handlers prepared MPD paused; the helper makes sure the
                    # stream is serving, sends music_start and arms the
                    # music_ready handshake so MPD resumes once the Pi's
                    # mpg123 has primed against the always-on silence stream.
                    pending_starts = self.ws.app.state.pending_music_start
                    # For a barge-in landing while the start is on its way
                    # or just after (`_undo_late_music_start`). Not a plain
                    # wake word: that is the next command, and the room
                    # stays resumable for it.
                    undoable = _music_start_undoable(response, had_resume)
                    self._turn_music_start = _TurnMusicStart(
                        url=response.music_stream_url,
                        handshake=pending_starts.get(self.room_id),
                        sending=True, at=time.monotonic(),
                        audio_mark=getattr(self, "_audio_sent_sec", 0.0),
                    ) if undoable else None
                    await send_music_start(
                        self.ws.app, self, self.room_id, response.music_stream_url,
                    )
                    # Nothing awaited since the start armed its handshake.
                    self._turn_music_start = _TurnMusicStart(
                        url=response.music_stream_url,
                        handshake=pending_starts.get(self.room_id),
                        sending=False, at=time.monotonic(),
                        audio_mark=getattr(self, "_audio_sent_sec", 0.0),
                    ) if undoable else None
                else:
                    # No music_start to the satellite now means no
                    # music_ready either. Resume MPD immediately so the next
                    # non-followup turn auto-resumes mpg123 against a stream
                    # that's actually emitting song frames instead of an
                    # indefinitely-paused queue.
                    await _resume_mpd_for_room(self.room_id)
                    # And bring the player back once the question's
                    # follow-up window has closed with no turn to do it.
                    self.hold_music_start(response.music_stream_url, "followup")
                # See _admin_dispatch_music for the symmetric comment:
                # now-playing stamps aren't cleared
                # on start because matched_handler isn't a reliable
                # source signal at this layer. The freshness check
                # plus the playback-state sweeper handle invalidation.
            elif response.music_action == "stop":
                # The resume intent goes BEFORE the frame, as the sweeper
                # and `_admin_dispatch_music` do it: a music restart still
                # waiting on this room's stream (an announcement's, see
                # `announce`) checks it last thing before its music_start,
                # and must not find it while this music_stop is on its way.
                resumable.pop(self.room_id, None)
                note_paused_by_person(self.ws.app, self.room_id, False)
                # Phones listening along to this room's player stop with
                # it (domovoi/music_listeners.py).
                from domovoi import music_listeners

                await music_listeners.note_stopped(self.room_id, response)
                # Generic now-playing stamp pop (design §4.7) — no
                # provider-specific state dicts to clear.
                NOW_PLAYING.clear(self.room_id)
                # Any pending handshake is moot once the user has asked
                # to stop. The receiver-side fallback also clears its
                # own entry on cancel.
                pending = self.ws.app.state.pending_music_start
                stale = pending.pop(self.room_id, None)
                if stale is not None:
                    stale_task = stale.get("task")
                    if stale_task is not None and not stale_task.done():
                        stale_task.cancel()
                await self._safe_send_text({"type": "music_stop"})
            elif self.room_id in resumable and not suppress_music_start:
                # Auto-resume after a non-music turn (e.g. "what time is
                # it" between songs). MPD may be paused (carried over
                # from a prior expect_followup turn that left it queued)
                # or playing — `mpd.resume()` is a no-op in the latter
                # case, so re-running the handshake is safe. A room whose
                # music a person paused gets its player back and stays
                # paused (the handshake checks domovoi/music_pause.py).
                await send_music_start(
                    self.ws.app, self, self.room_id, resumable[self.room_id],
                )
            elif self.room_id in resumable:
                # The turn asked a question: the same resume, held until
                # its follow-up window has closed (see above).
                self.hold_music_start(resumable[self.room_id], "followup")
            if self.room_id not in resumable and not suppress_music_start:
                # Nothing to resume: music the turn held silent on the
                # playout (one with no resume entry) comes back now.
                room_sound.unduck(self.ws.app, self.room_id)

        # Intercom fan-out — synthesize the announcement once and inject
        # it into every target room's WebSocket. The originating Pi
        # already heard the response ("Announcing in the kitchen"); the
        # listed rooms get the actual announcement payload audio. Skips
        # rooms that aren't currently connected (Pi offline) and skips
        # the originating room when it's in the target list to avoid
        # double-playing the announcement.
        if (
            not interrupted
            and response is not None
            and response.announce_to_rooms
            and response.announce_text
            and self._may_reach_other_rooms("intercom")
        ):
            sessions: dict[str, "StreamSession"] = self.ws.app.state.active_sessions
            for target_room in response.announce_to_rooms:
                target = sessions.get(target_room)
                if target is None or target is self:
                    continue
                try:
                    # announce() leaves wake phrases out itself. Nothing is
                    # awaited before it here: the speaker may hang up right
                    # after its reply, and the message must still go.
                    await target.announce(
                        response.announce_text, kind="user",
                        origin=held_announcements.Origin("voice", ask_room=self.room_id))
                except Exception as e:
                    log.warning(
                        "intercom: failed to announce to room=%s: %s",
                        target_room, e,
                    )

        # Drop-in fan-out — a handler set `dropin_action` on the Response
        # (DropInHandler.execute for "drop in on X", or handle_confirmation
        # for the target's "yeah"/"no"). The streaming layer owns the live
        # pairing + relay, so it acts on the field here, mirroring the
        # intercom block above. The handler already did feasibility gating
        # (it has ctx.app) and produced the spoken text the user just heard.
        if (
            not interrupted
            and response is not None
            and getattr(response, "dropin_action", None)
        ):
            await self._handle_dropin_action(response)

        # Last, so waiting on the write never delays anything the satellite
        # is waiting for (the end frame, music, a fan-out). Shielded: a
        # cancel here leaves the write to finish on its own.
        if timing_write is not None:
            await asyncio.shield(timing_write)
        if capture_write is not None:
            await asyncio.shield(capture_write)

    async def _voice_profile_hooks(
        self,
        s: Any,
        *,
        response: Any,
        ctx: Context,
        ident: Any,
        person_id: int | None,
        transcript: str,
        audio_seconds: float,
    ) -> None:
        """:func:`run_voice_profile_hooks`, for this room's turn."""
        await run_voice_profile_hooks(
            s, response=response, ctx=ctx, ident=ident, person_id=person_id,
            transcript=transcript, audio_seconds=audio_seconds,
        )

    async def _speak_response(
        self,
        response: Any,
        *,
        timings: TurnTimings,
        interim: "_InterimSpeech",
        satellite_voice: str | None,
    ) -> None:
        """Speak a routed response whose text is complete: synthesize the
        first sentence, open the response, stream it, and synthesize each
        next sentence while the one before it is sent."""
        tts_t0 = time.perf_counter()
        tts = get_tts_client()
        sentences, paragraph_ends = _spoken_parts(response.text)
        if not sentences:
            sentences, paragraph_ends = [response.text or ""], set()

        # Resolve which voice to synthesize this turn in. A per-response
        # override (VoiceHandler sampling / switching) wins; otherwise
        # the room's reported voice; otherwise the registry default.
        # (None, None) → the TTS client's construct-time globals.
        override = getattr(response, "voice_override", None)
        synth_engine, synth_voice = await resolve_voice(override or satellite_voice)

        # Synthesize the first sentence so we know the sample rate before
        # emitting response_start. Subsequent sentences inherit it.
        first_pcm, sr = _wav_to_pcm(
            await tts.synthesize(sentences[0], engine=synth_engine, voice=synth_voice)
        )

        # Master output-volume change (MusicHandler), applied BEFORE the
        # response audio so the spoken confirmation ("Volume up to 80
        # percent.") is itself heard at the new level. The satellite
        # drives its hardware mixer, which scales both TTS and music.
        if response.satellite_volume is not None:
            # The room's volume: every device of the room, together.
            await room_sound.set_room_volume(
                self.ws.app, self, max(0, min(100, int(response.satellite_volume))),
            )

        if interim.started:
            # An interim line ("One moment.") already opened
            # this turn's response: the reply carries on in it, at the
            # rate the Pi is already playing, with no second
            # response_start. The self-echo guard hears both.
            if sr != interim.sample_rate:
                first_pcm = _resample_pcm(first_pcm, sr, interim.sample_rate)
                sr = interim.sample_rate
            self._last_spoken_text = f"{interim.text} {response.text}"
        else:
            await self._safe_send_text({
                "type": "response_start",
                "text": response.text,
                "matched_handler": response.matched_handler,
                "matched_path": response.matched_path,
                "session_id": str(response.session_id) if response.session_id else None,
                "online": response.online,
                "audio_sample_rate": sr,
            })

        async def _synth(s: str) -> tuple[bytes, int]:
            # Keep each sentence's OWN sample rate — the engine fallback
            # chain can render a later sentence with a different engine
            # (and rate) than the first, so the caller must reconcile it
            # against the response's announced rate rather than assume
            # uniformity.
            pcm, s_sr = _wav_to_pcm(
                await tts.synthesize(s, engine=synth_engine, voice=synth_voice)
            )
            return pcm, s_sr

        # Pipeline sentence synthesis so the Pi never sees a gap in
        # the WS audio stream. The naive serial pattern
        # (`for s: synth → stream`) blocks for 100-500 ms per
        # sentence between sends, which drains the Pi's playback
        # queue and produces an audible click between sentences.
        # Instead, kick off the next synthesis as a background task
        # before we start streaming the current one — by the time
        # the current chunks are sent, the next one's PCM is
        # usually already done.
        next_task: asyncio.Task[tuple[bytes, int]] | None = (
            asyncio.create_task(_synth(sentences[1]))
            if len(sentences) > 1
            else None
        )
        try:
            for chunk in _iter_chunks(first_pcm):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), sr)
                # First call only: tts_first_ms + total_ms.
                timings.first_audio(tts_t0)
            if 0 in paragraph_ends:
                for chunk in _iter_chunks(_paragraph_silence(sr)):
                    await self._send_pcm(chunk)
                    self._note_audio_sent(len(chunk), sr)

            for i, _ in enumerate(sentences[1:], start=1):
                assert next_task is not None
                pcm, pcm_sr = await next_task
                next_task = (
                    asyncio.create_task(_synth(sentences[i + 1]))
                    if i + 1 < len(sentences)
                    else None
                )
                # Reconcile against the rate the Pi is playing at (the
                # first sentence's). A mismatch means this sentence hit a
                # different engine via the fallback chain; resample so its
                # audio doesn't play too fast/slow (garbled response tail).
                if pcm_sr != sr:
                    log.warning(
                        "TTS sentence %d rate %d != response rate %d; "
                        "resampling (engine fallback mid-response?)",
                        i, pcm_sr, sr,
                    )
                    pcm = _resample_pcm(pcm, pcm_sr, sr)
                if i in paragraph_ends:
                    pcm += _paragraph_silence(sr)
                for chunk in _iter_chunks(pcm):
                    await self._send_pcm(chunk)
                    self._note_audio_sent(len(chunk), sr)
                    # A first sentence that rendered to no audio at all.
                    timings.first_audio(tts_t0)
        finally:
            # Cancel any in-flight synth on early exit (barge-in,
            # WS drop, exception) so we don't leak a background
            # task waiting on a synthesis whose audio nobody will
            # ever play.
            if next_task is not None and not next_task.done():
                next_task.cancel()

    async def _speak_streamed_answer(
        self,
        routed: Any,
        *,
        ctx: Context,
        ident: Any,
        person_id: int | None,
        transcript: str,
        audio_seconds: float,
        timings: TurnTimings,
        stage_t0: float,
        interim: "_InterimSpeech",
        satellite_voice: str | None,
    ) -> Any:
        """Speak a Q&A answer while the model is still writing it
        (``routed.qa_stream``, domovoi/spoken_answer.py): each sentence is
        synthesized and sent as soon as it is complete, so the first one
        plays while the rest is generated. On a CPU host that is the
        difference between ~0.5 s and the whole reply (0.7-6 s on
        llama3.2:3b) before the first word.

        When the answer has been said, the turn is recorded — the full
        text, the online-check or memory offer appended and parked, the
        voice-profile hooks — and whatever that added is spoken last. A
        barge-in (or a failure) mid-answer stops the model and still
        records what was said. Returns the turn's final response.

        ``route_ms`` runs to the first sentence (the routing plus the time
        the model took to write it); ``tts_first_ms`` from there to its
        audio on the socket."""
        streamed = routed.qa_stream
        tts: Any = None
        engine: str | None = None
        voice: str | None = None
        # An interim line (domovoi/interim.py) already opened the
        # response: carry on in it, at its rate.
        rate: int | None = interim.sample_rate if interim.started else None
        said: list[str] = [interim.text] if interim.started else []
        tts_t0: float | None = None
        recording: asyncio.Task[tuple[Any, str]] | None = None

        def first_sentence_ready() -> None:
            nonlocal tts_t0
            if tts_t0 is None:
                timings.stage("route_ms", stage_t0)
                tts_t0 = time.perf_counter()

        heard = SpokenGuard()

        async def speak(sentence: str) -> None:
            nonlocal rate
            sentence = await heard.say(sentence) or "."  # no wake phrase aloud
            pcm, s_sr = _wav_to_pcm(
                await tts.synthesize(sentence, engine=engine, voice=voice)
            )
            if rate is None:
                rate = s_sr
                await self._safe_send_text({
                    "type": "response_start",
                    "text": sentence,
                    "matched_handler": routed.matched_handler,
                    "matched_path": routed.matched_path,
                    "session_id": str(routed.session_id) if routed.session_id else None,
                    "online": routed.online,
                    "audio_sample_rate": s_sr,
                })
            elif s_sr != rate:
                pcm = _resample_pcm(pcm, s_sr, rate)
            said.append(sentence)
            # What a barge-triggered capture may hear back
            # (self_echo_filter): everything said so far, not just the
            # sentence that opened the response.
            self._last_spoken_text = " ".join(said)
            for chunk in _iter_chunks(pcm):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), rate)
                timings.first_audio(tts_t0)

        async def record() -> tuple[Any, str]:
            # The turn's records, in a task of its own awaited through
            # asyncio.shield: a barge-in's cancel — or the next
            # utterance_start's, right behind it — must not abort the
            # transaction and lose the turn. Started once, whichever way
            # the answer ends.
            nonlocal recording
            if recording is None:
                recording = asyncio.create_task(
                    self._finish_streamed_answer(
                        streamed, ctx=ctx, ident=ident, person_id=person_id,
                        transcript=transcript, audio_seconds=audio_seconds,
                    ),
                    name=f"qa-answer-record:{self.room_id}",
                )
                self._hold_write(recording)
            return await asyncio.shield(recording)

        sentences = streamed.answer.sentences()
        try:
            tts = get_tts_client()
            engine, voice = await resolve_voice(satellite_voice)
            # The first sentence, with the turn's interim line said first
            # if the room has waited too long for the model's first word
            # (domovoi/interim.py: once per turn, never early).
            # Read when due: a model server that has just refused a
            # connection gets no "One moment." before the outage line
            # (TURN-25).
            wait_line = getattr(streamed, "wait_line", "") or ""
            from domovoi.clients.ollama import known_unreachable

            first = await _interim_while_waiting(
                ctx, _first_or_end(sentences),
                lambda: "" if known_unreachable() else wait_line,
                started=lambda: getattr(streamed.answer, "first_token_at", None) is not None,
            )
            if interim.started and not said:
                # The line just opened the response: carry on in it.
                rate = interim.sample_rate
                said.append(interim.text)
            if first is not _NO_SENTENCE:
                first_sentence_ready()
                await speak(first)
                async for sentence in sentences:
                    first_sentence_ready()
                    await speak(sentence)
            final, rest = await record()
            # Nothing was said (no answer at all): the router's fixed line
            # is the whole reply. Else: the offer, the third-party ask.
            first_sentence_ready()
            for sentence in _split_sentences(rest):
                await speak(sentence)
            return final
        except BaseException:
            # A barge-in cancelled the turn, or TTS / the socket failed:
            # stop the model, make sure what was said is recorded, then let
            # the turn end the way it would have.
            if not said and self._reply_guard_expired():
                # The reply limit ran out before a word was said: there is
                # no answer to record (finish() would record its fixed
                # line, which the room never heard). The turn's handler
                # closes the history entry as timed out.
                try:
                    await sentences.aclose()
                except BaseException:  # noqa: BLE001 — never mask the original
                    pass
                raise
            try:
                await sentences.aclose()
                final, _rest = await record()
                routed.text = final.text
                routed.matched_path = final.matched_path
            except BaseException as e:  # noqa: BLE001 — never mask the original
                log.warning(
                    "stream %s: recording an interrupted answer failed: %r", self.room_id, e,
                )
            raise

    async def _finish_streamed_answer(
        self,
        streamed: Any,
        *,
        ctx: Context,
        ident: Any,
        person_id: int | None,
        transcript: str,
        audio_seconds: float,
    ) -> tuple[Any, str]:
        """The router's end of a streamed answer (offers, persistence) and
        the voice-profile hooks, in one transaction. Returns the final
        response and the text still to be said after the answer."""
        async with session_scope() as s:
            response, rest = await streamed.finish(s)
            before = response.text
            await self._voice_profile_hooks(
                s, response=response, ctx=ctx, ident=ident, person_id=person_id,
                transcript=transcript, audio_seconds=audio_seconds,
            )
            if response.text != before and response.text.startswith(before):
                rest = f"{rest} {response.text[len(before):].strip()}".strip()
        return response, rest

    def _keep_capture(
        self,
        pcm: bytes,
        *,
        trigger: str | None,
        meta: dict[str, Any] | None,
        transcript: str,
        response: Any,
        timings: TurnTimings,
        interrupted: bool,
        audio_room_id: str | None = None,
    ) -> asyncio.Task[str | None] | None:
        """Start keeping this turn's audio when its room may be recording
        (domovoi/command_captures.py decides, after asking the database).
        Only a command turn that reached the router is a candidate: a
        wake_word or followup trigger, a transcript, a response, and no
        live drop-in call. Returns the write's task (None when the turn is
        not a candidate) for the caller to await through ``asyncio.shield``;
        like the timing write, it belongs to no turn task."""
        if response is None or not transcript.strip():
            return None
        # A room's audio is only kept under that room's own opt-in. Audio
        # from a linked room's microphone (another device heard best), or
        # from before this device was moved, is not this room's to keep.
        if audio_room_id is not None and audio_room_id != self.room_id:
            return None
        in_call = bool(meta.get("in_call")) if meta else self.dropin_peer is not None
        if not command_captures.eligible(trigger, in_call=in_call):
            return None
        meta = meta or command_captures.capture_meta({}, in_call=in_call)
        config = getattr(self.ws.app.state, "satellite_config", {}).get(self.satellite_id)
        sidecar = command_captures.build_sidecar(
            room_id=self.room_id,
            pcm_len=len(pcm),
            trigger=trigger,
            meta=meta,
            listen=command_captures.listen_settings(config),
            transcript=transcript,
            matched_handler=getattr(response, "matched_handler", None),
            matched_path=getattr(response, "matched_path", None),
            interrupted=interrupted,
            timings=timings.row_document(),
        )
        write = asyncio.create_task(
            command_captures.keep(self.room_id, pcm, sidecar),
            name=f"command-capture:{self.room_id}",
        )
        _CAPTURE_WRITES.add(write)
        write.add_done_callback(_CAPTURE_WRITES.discard)
        return write

    def _log_turn_timings(
        self, timings: TurnTimings, *, trigger: str | None, matched_path: str | None
    ) -> None:
        """One INFO line per voice turn with its stage timings — numbers,
        the trigger and the route taken; never the transcript. This is the
        line to grep on the Domovoi server (``journalctl -u domovoi-core |
        grep 'turn timings'``)."""
        log.info(
            "turn timings room=%s trigger=%s path=%s %s",
            self.room_id, trigger, matched_path, timings.describe(),
        )

    def _finish_turn_timings(
        self, timings: TurnTimings, *, trigger: str | None, response: Any
    ) -> asyncio.Task[None] | None:
        """Log the turn's timings and start merging the stages that only
        exist after routing (route_ms, tts_first_ms, total_ms) into its
        intents_log row. Returns the write's task (None when there is
        nothing to merge) for the caller to await through
        ``asyncio.shield``: the write belongs to no turn task, so no cancel
        of the turn can abort it. Best-effort: the row already holds the
        pre-route stages, and a failure here must never touch the turn."""
        self._log_turn_timings(
            timings, trigger=trigger,
            matched_path=getattr(response, "matched_path", None),
        )
        patch = timings.post_route_patch()
        if timings.intents_log_id is None or not patch:
            return None
        write = asyncio.create_task(
            self._write_post_route_timings(timings.intents_log_id, patch),
            name=f"turn-timings:{self.room_id}",
        )
        # The loop keeps only weak references to tasks; hold this one until
        # it is done, whether or not anyone is still awaiting it.
        self._hold_write(write)
        return write

    async def _write_post_route_timings(self, row_id: int, patch: dict[str, int]) -> None:
        try:
            async with session_scope() as s:
                await merge_post_route(s, row_id, patch)
        except Exception as e:
            log.warning(
                "turn timings: could not record the post-route stages for "
                "room=%s: %s", self.room_id, e,
            )

    def _may_reach_other_rooms(self, what: str) -> bool:
        """False for a socket accepted WITHOUT a pairing token (lenient
        pairing's case 5, or its fallback when the check could not run):
        whatever LAN device named itself this room may use its own room and
        nothing else, so it never opens another room's microphone or
        speaks in it (CORE-11). Logs the refusal."""
        if self.token_authenticated:
            return True
        log.warning(
            "%s: refused for room=%s — it connected without a pairing token, "
            "so it cannot reach another room",
            what, self.room_id,
        )
        return False

    async def _handle_dropin_action(self, response: Any) -> None:
        """Act on `response.dropin_action` after the originating turn.

        'request' — this session is the initiator. In auto mode, open the
        call immediately; in confirm mode, prompt the target (no-wake-word
        followup) and park a pending_confirmation it can answer "yeah" to.
        'accept'  — this session is the TARGET answering yes; pair with the
        initiator named in `dropin_room`.
        'end'     — tear down whatever call this session is in.
        """
        action = response.dropin_action
        sessions: dict[str, "StreamSession"] = self.ws.app.state.active_sessions

        if action == "end":
            # "Hang up" is about the room's call, whichever of its
            # satellites holds it.
            from domovoi.dropin_common import call_holder

            holder = self if self.dropin_peer is not None else call_holder(self.ws.app, self.room_id)
            if holder is not None:
                await holder._end_dropin(ended_by=self.room_id, status="ended")
            return

        if action == "call_person":
            # "Call Mom" (1.6.0, domovoi/calls.py): ring her phones. The
            # same backstop as a drop-in: a token-less socket reaches no one.
            if not self._may_reach_other_rooms("call"):
                return
            plan = getattr(response, "call_person", None)
            if isinstance(plan, dict):
                from domovoi import calls

                if calls.start_person_call(self.ws.app, self, plan) is None:
                    log.warning("calls: %s got busy before it could ring; not ringing", self.room_id)
            return

        if action == "request":
            # The initiator's own socket must be a paired one (CORE-11).
            # DropInHandler already refuses aloud; this is the backstop for
            # anything else that ever hands this layer a request.
            if not self._may_reach_other_rooms("drop-in"):
                return
            target_room = response.dropin_room
            target = mic_state.target_for(self.ws.app, target_room) if target_room else None
            if target is None or target.dropin_peer is not None:
                # Raced — the target dropped or entered another call in the
                # ms between routing (where feasibility was gated) and here.
                # The initiator already heard "Dropping in on the <room>";
                # we can't announce a correction from inside our own
                # response task (announce() refuses mid-response), so log it.
                # The initiator simply never enters open-mic and stays in
                # the wake loop — a stale confirmation, not a wedged call.
                log.warning(
                    "drop-in: target %s unavailable at begin (raced); aborting",
                    target_room,
                )
                await self._restore_music_if_free()
                return
            # The room that is checked here is the one that is opened.
            checked = ((target, target_room),)
            mode = getattr(settings, "dropin_accept_mode", "auto")
            # A room whose "Ask first for calls from away and in quiet
            # hours" is on, in its quiet hours, rings first whatever the
            # mode (1.6.0, off by default: domovoi/calls_store.py).
            from domovoi import calls_store, dropin_common

            app = self.ws.app
            mark = response.dropin_hang_ups
            if mark is None:
                mark = dropin_common.hang_up_counts(app, self.room_id, target_room)
            ring = mode in ("confirm", "ring") or await calls_store.asks_first_now(target_room)
            if target.room_id != target_room:
                log.warning("drop-in: target left %s before the call; aborting", target_room)
                await self._restore_music_if_free()
                return
            voice_from = self.room_id if response.dropin_from_kids_room else None

            def still_wanted() -> bool:
                return not dropin_common.hung_up_since(app, mark)

            if ring:
                # Its own task: a new wake word cancels this turn, and the
                # ask must still be put and watched to its end.
                await _uncancellable(
                    self._ring_first(target, voice_from, still_wanted, asyncio.current_task()),
                    name=f"dropin-ring-{self.room_id}")
                return
            refusal = await self._begin_dropin(
                target, rooms=checked, still_wanted=still_wanted, voice_from=voice_from)
            if self.dropin_peer is None:
                # "Dropping in on …" was said: the music the wake word
                # stopped comes back (this turn's own resume skips calls).
                if self.room_id not in self.ws.app.state.active_dropins:
                    await self._restore_music_for(self)
                if refusal == mic_state.CODE:
                    self._say_after_this_turn(
                        mic_state.refusal(self.ws.app, target_room) or mic_state.ONE)
                elif refusal == "kids_room":
                    self._say_after_this_turn(
                        "The call didn't connect, because one of those rooms is a kids' room now.")
                elif refusal == dropin_common.LOG_UNAVAILABLE:
                    self._say_after_this_turn(dropin_common.LOG_UNAVAILABLE_WORDS)
            return

        if action == "accept":
            from domovoi import dropin_common

            answered_in = self.room_id

            # A yes connects only the caller named by the ask it answered:
            # never whoever a newer ask names, never a room's speaker.
            initiator_room = response.dropin_room
            ask = dropin_common.ask_for(self.ws.app, self.room_id)
            if (ask is None or not response.dropin_ask_id or ask.get("id") != response.dropin_ask_id
                    or ask.get("initiator") != initiator_room
                    or ask.get("outcome") != dropin_common.ASK_ACCEPTED):
                log.warning(
                    "drop-in: %s's yes is not for the ask now open from %s; aborting",
                    self.room_id, initiator_room,
                )
                await self._dropin_yes_came_to_nothing()
                return
            initiator = ask.get("caller")
            asker_id = getattr(initiator, "satellite_id", None)
            if asker_id is not None:
                # A satellite asked: that one, while still in its room.
                live = (room_devices.registry(self.ws.app).satellites.get(asker_id)
                        or sessions.get(initiator_room))
                still_there = live is initiator and initiator.room_id == initiator_room
            else:
                # A phone, parked in pending_dropins (never in
                # active_sessions): the very object the ask named, and only
                # into the room that was asked (R8-CALLS-1).
                still_there = (
                    initiator is not None
                    and self.ws.app.state.pending_dropins.get(initiator_room) is initiator
                    and getattr(initiator, "target_room", None) == self.room_id
                )
            if not still_there or initiator.dropin_peer is not None:
                # They hung up (or moved, or got into another call) before
                # the target answered. Same mid-response constraint as
                # above: the target stays idle.
                log.warning(
                    "drop-in: initiator %s gone before %s accepted; aborting",
                    initiator_room, self.room_id,
                )
                ask["done"] = True
                await self._dropin_yes_came_to_nothing()
                return
            # `self` is the target; the initiator made the request.
            voice_from = ask.get("voice_from")
            # From the "yes" itself, where the handler took it.
            mark = response.dropin_hang_ups
            if mark is None:
                mark = dropin_common.hang_up_counts(self.ws.app, answered_in, initiator_room)
            if voice_from is not None and voice_from == initiator_room:
                # A child asked and this room said yes, maybe after the
                # child left: the child's room is asked again, and only its
                # own "yes" opens the two microphones.
                ask["done"] = True
                if dropin_common.hung_up_since(self.ws.app, mark):
                    await self._dropin_yes_came_to_nothing()
                elif self.dropin_peer is None:
                    # Its own task: a wake word here (or a new one) must not
                    # leave the question half asked with nobody told.
                    await _uncancellable(
                        self._ask_the_child_again(
                            initiator, answered_in, asyncio.current_task(), mark),
                        name=f"dropin-ask-again-{self.room_id}")
                return
            # A child's room saying yes to that second question: the child's
            # room is still the caller (the call log, the initiator).
            called_back = voice_from is not None and voice_from == answered_in

            def still_asked() -> bool:
                # The kids'-room check takes a moment: the asker may have
                # hung up or given up in it.
                if dropin_common.hung_up_since(self.ws.app, mark):
                    return False
                if dropin_common.ask_for(self.ws.app, answered_in) is not ask:
                    return False
                if ask.get("outcome") != dropin_common.ASK_ACCEPTED:
                    return False
                if asker_id is not None:
                    return True
                return (self.ws.app.state.pending_dropins.get(initiator_room) is initiator
                        and getattr(initiator, "ring_over", False) is not True)

            try:
                if called_back:
                    refusal = await self._begin_dropin(
                        initiator, rooms=((self, answered_in), (initiator, initiator_room)),
                        still_wanted=still_asked, voice_from=voice_from)
                else:
                    refusal = await initiator._begin_dropin(
                        self, rooms=((self, answered_in),), still_wanted=still_asked,
                        voice_from=voice_from)
            except asyncio.CancelledError:
                # A wake word before the two were paired: no call opens, and
                # the one who asked is told so.
                ask["done"] = True
                if self.dropin_peer is None:
                    if asker_id is None and ask.get("outcome") == dropin_common.ASK_ACCEPTED:
                        ask["outcome"] = dropin_common.ASK_DECLINED
                    _detached(self._dropin_yes_came_to_nothing(initiator),
                              name=f"dropin-nothing-{self.room_id}")
                raise
            if refusal == "kids_room" and ask.get("outcome") == dropin_common.ASK_ACCEPTED:
                # Marked a kids' room while it was being asked: only a
                # listen-in reaches it now. A calling phone hears "declined".
                ask["outcome"] = dropin_common.ASK_DECLINED
            ask["done"] = True
            if self.dropin_peer is None:
                if refusal == mic_state.CODE:
                    # This room just spoke, so the asker's was muted: both
                    # ends hear why.
                    words = (mic_state.refusal(self.ws.app, initiator_room)
                             or mic_state.refusal(self.ws.app, answered_in) or mic_state.ONE)
                    if ask.get("outcome") == dropin_common.ASK_ACCEPTED and asker_id is None:
                        ask["outcome"] = dropin_common.ASK_DECLINED
                    self._say_after_this_turn(words)
                    await self._dropin_yes_came_to_nothing(initiator, line=words)
                elif refusal == dropin_common.LOG_UNAVAILABLE:
                    # Both ends hear why; a calling phone is told by its
                    # own ring loop (phone_dropin).
                    if ask.get("outcome") == dropin_common.ASK_ACCEPTED and asker_id is None:
                        ask["outcome"] = dropin_common.ASK_UNLOGGED
                    self._say_after_this_turn(dropin_common.LOG_UNAVAILABLE_WORDS)
                    await self._dropin_yes_came_to_nothing(
                        initiator, line=dropin_common.LOG_UNAVAILABLE_WORDS)
                else:
                    await self._dropin_yes_came_to_nothing(initiator)
            return

    async def _restore_music_if_free(self) -> None:
        """This room's music back, unless it is in a call."""
        if self.room_id not in self.ws.app.state.active_dropins:
            await self._restore_music_for(self)

    async def _ring_first(
        self, target: "StreamSession", voice_from: str | None,
        still_wanted: Callable[[], bool], turn: "asyncio.Task[Any] | None",
    ) -> None:
        """A voice drop-in that asks the other room first. Run in its own
        task (``_uncancellable``)."""
        # Nothing is awaited between this and the ask being noted, where a
        # later hang-up finds it.
        if not still_wanted() or getattr(self, "_socket_closed", False) is True:
            await self._restore_music_if_free()
            return
        try:
            rang = await self._prompt_target_for_dropin(
                target, voice_from=voice_from, restore_asker=turn)
        except Exception as e:  # noqa: BLE001 — the room is told, below
            log.warning("drop-in: asking %s failed (%s)", target.room_id, type(e).__name__)
            self._drop_own_ask(target)
            await target._restore_music_for(target)
            rang = False
        if rang is False:
            await self._restore_music_if_free()
            self._say_after_this_turn("The call didn't connect.", turn)

    def _drop_own_ask(self, target: "StreamSession") -> None:
        """An ask this room made that nobody will watch: a later "yes"
        opens nothing."""
        from domovoi import dropin_common

        ask = dropin_common.ask_for(self.ws.app, target.room_id)
        if ask is not None and ask.get("initiator") == self.room_id:
            dropin_common.settle_ask(self.ws.app, target.room_id, ask["id"], dropin_common.ASK_EXPIRED)

    async def _ask_the_child_again(
        self, child: Any, answered_in: str, turn: "asyncio.Task[Any] | None" = None,
        mark: dict[str, int] | None = None,
    ) -> None:
        """This room said yes to a call a child asked for: ask the child's
        room, by the satellite that asked, whether it still wants it. No
        answer opens nothing, and this room is told. Run in its own task
        (``_uncancellable``): a wake word here doesn't cut it off.
        ``mark``: the hang-up counts from the "yes"."""
        from domovoi import dropin_common

        # Nothing is awaited between this and the ask being noted.
        if mark is not None and dropin_common.hung_up_since(self.ws.app, mark):
            await self._dropin_yes_came_to_nothing()
            return
        try:
            rang = await self._prompt_target_for_dropin(
                child, voice_from=child.room_id,
                prompt=(f"The {pretty_room_name(answered_in)} said yes. "
                        f"Do you still want to talk? {asking.YES_NO}"))
        except Exception as e:  # noqa: BLE001 — both rooms are put right below
            log.warning("drop-in: asking %s again failed (%s)", child.room_id, type(e).__name__)
            self._drop_own_ask(child)
            rang = False
        await self._restore_music_if_free()
        if not rang:
            # The child's room too: its wake word stopped its music.
            if child.room_id not in self.ws.app.state.active_dropins:
                await self._restore_music_for(child)
            self._say_after_this_turn("The call didn't connect.", turn)

    def _say_after_this_turn(self, line: str, turn: "asyncio.Task[Any] | None" = None) -> None:
        _detached(self._say_after_turn(line, turn or asyncio.current_task()),
                  name=f"dropin-refused-{self.room_id}")

    async def _say_after_turn(
        self, line: str, turn: "asyncio.Task[Any] | None",
        still: Callable[[], bool] | None = None,
    ) -> None:
        """``line``, once the reply being spoken now has finished; a room
        that is listening or answering (a new wake word) hears it after.
        ``still``: asked before every try; False and it is never said."""
        try:
            if turn is not None:
                await asyncio.wait({turn}, timeout=10.0)
            loop = asyncio.get_running_loop()
            give_up = loop.time() + CALL_LINE_WAIT_SEC
            while still is None or still():
                if await self.say_call_line(line) is not False:
                    return
                if self.dropin_peer is not None or loop.time() >= give_up:
                    return
                await asyncio.sleep(0.5)
        except Exception as e:  # noqa: BLE001 — a line the room didn't hear
            log.debug("drop-in: line not said in %s (%s)", self.room_id, type(e).__name__)

    async def _dropin_yes_came_to_nothing(
        self, initiator: Any = None, *, line: str = "The call didn't connect.",
    ) -> None:
        """A yes that opened no call: the music stopped for the ring comes
        back (unless another ask is ringing here, or the room is in a call),
        and a room that asked and was refused is told."""
        from domovoi import dropin_common

        ask = dropin_common.ask_for(self.ws.app, self.room_id)
        ringing = ask is not None and ask.get("outcome") is None
        if not ringing:
            await self._restore_music_if_free()
        # The room that asked: its wake word stopped its music too.
        restore = getattr(initiator, "_restore_music_if_free", None)
        if restore is not None and initiator is not self:
            await restore()
        say = getattr(initiator, "say_call_line", None)
        if say is not None:
            try:
                said = await say(line)
                later = getattr(initiator, "_say_after_turn", None)
                if said is False and later is not None:
                    _detached(later(line, None), name=f"dropin-nothing-said-{self.room_id}")
            except Exception as e:  # noqa: BLE001 - a line the room didn't hear
                log.debug("drop-in: 'didn't connect' not said (%s)", type(e).__name__)

    # ── Conversational chat mode (Feature 8) ─────────────────────────────

    async def _clear_chat_mode(self) -> bool:
        """Tear down conversational chat mode for this session: cancel the
        silence watchdog, drop the in-memory mirror, and clear the
        ``sessions.context`` flags so the next turn routes as a normal command.
        Idempotent + best-effort (a context-write hiccup never crashes a turn).
        False when the stored flags could not be cleared.
        The single teardown path used by the exit phrase, the inbound
        ``chat_end`` frame, the silence watchdog, and an ensure_agent failure."""
        self.conversational_mode = False
        sil = self._chat_silence_task
        self._chat_silence_task = None
        # The silence watchdog calls this from INSIDE its own task, so cancel
        # it only when we're not it: cancelling the running task raises
        # CancelledError at the very next await (the context write below, or
        # the watchdog's own ``send_chat_end`` after we return), which swallows
        # the ``chat_end`` frame and leaves the Pi's mic open forever — exactly
        # the stuck-open-mic case chat_silence_timeout_sec exists to prevent.
        # Same guard as ``_end_dropin``.
        if sil is not None and not sil.done() and sil is not asyncio.current_task():
            sil.cancel()
        if self.session_id is None:
            return True
        try:
            async with session_scope() as s:
                repo = SessionRepository(s)
                await repo.set_context_key(self.session_id, "conversational_mode", None)
                await repo.set_context_key(self.session_id, "letta_agent_id", None)
                await repo.set_context_key(self.session_id, "chat_start_pending", None)
        except Exception as e:
            log.warning("chat: clearing chat mode failed: %s", e)
            return False
        return True

    async def _chat_silence_watchdog(self, timeout: float) -> None:
        """Auto-exit an abandoned chat open-mic after ``timeout`` seconds with no
        conversational turn — so a forgotten chat can't leave a wake-word-less hot
        mic streaming room tone to Letta forever. ``_chat_last_activity`` is
        bumped on chat entry and on every conversational turn, so any utterance
        resets the clock. On timeout: clear chat mode + send ``chat_end`` so the
        Pi drops back to its wake loop. Mirrors ``_dropin_silence_watchdog``."""
        try:
            interval = max(1.0, min(timeout, 5.0))
            while True:
                await asyncio.sleep(interval)
                if not self.conversational_mode:
                    return
                now = asyncio.get_running_loop().time()
                if now - self._chat_last_activity >= timeout:
                    log.info(
                        "chat: room=%s idle %.0fs; auto-ending", self.room_id, timeout
                    )
                    await self._clear_chat_mode()
                    await self.send_chat_end(reason="silence_timeout")
                    return
        except asyncio.CancelledError:
            return

    async def _maybe_send_chat_start(self) -> None:
        """If ChatModeHandler parked a one-shot ``chat_start_pending`` marker
        in this session's context, send the ``chat_start`` frame (open the Pi's
        chat open-mic) and clear the marker.

        Driven by a context flag rather than a ``Response`` field because the
        handler has no socket and ``models.py`` (the matched_path Literal +
        Response fields) is owned by another agent for this feature. Best-effort
        on the DB read — a transient failure just leaves the marker parked for
        the next turn rather than wedging the response cycle."""
        try:
            async with session_scope() as s:
                repo = SessionRepository(s)
                ctx_data = await repo.get_context(self.session_id)  # type: ignore[arg-type]
                if not ctx_data.get("chat_start_pending"):
                    return
                await repo.set_context_key(
                    self.session_id, "chat_start_pending", None  # type: ignore[arg-type]
                )
        except Exception as e:
            log.warning("chat: reading chat_start_pending failed: %s", e)
            return
        if self._mute_heard:
            log.info("chat: room=%s was muted; not opening chat mode", self.room_id)
            await self._clear_chat_mode()
            return
        if not self.abilities.allows_chat():
            # ChatModeHandler refuses such a room up front; this is the
            # backstop. No chat_start for a device that never said it
            # handles one, and no chat mode left parked for its next turn.
            log.warning(
                "chat: room=%s did not declare chat_mode + full_duplex; "
                "not opening chat mode", self.room_id,
            )
            try:
                async with session_scope() as s:
                    await SessionRepository(s).set_context_key(
                        self.session_id, "conversational_mode", None  # type: ignore[arg-type]
                    )
            except Exception as e:  # noqa: BLE001
                log.warning("chat: clearing conversational_mode failed: %s", e)
            return
        log.info("chat: opening chat mode on room=%s", self.room_id)
        await self.send_chat_start()
        # Arm the abandoned-chat watchdog: if no conversational turn lands within
        # chat_silence_timeout_sec, auto-exit so the open mic can't run forever.
        self.conversational_mode = True
        self._chat_last_activity = asyncio.get_running_loop().time()
        if self._chat_silence_task is None or self._chat_silence_task.done():
            self._chat_silence_task = asyncio.create_task(
                self._chat_silence_watchdog(settings.chat_silence_timeout_sec),
                name="chat-silence",
            )

    async def _run_chat_turn(
        self,
        *,
        transcript: str,
        ctx: Context,
        session_id: UUID,
        exiting: bool,
    ) -> None:
        """Handle ONE turn while the session is in conversational chat mode.

        This entirely REPLACES the command-mode router + response pipeline for
        a conversational turn. Two shapes:

          * ``exiting=True`` — the transcript was an exit phrase
            ("that's all", "stop", "never mind"). Clear ``conversational_mode``
            (+ the bound ``letta_agent_id`` + any stale ``chat_start_pending``)
            from the session context, send a ``chat_end`` frame so the Pi drops
            back to its wake loop, and speak a short goodbye.
          * otherwise — dispatch the utterance to the Letta agent: resolve (or
            lazily create + bind) the household agent, stream its ASSISTANT
            text deltas, and pipe them through the SAME per-sentence TTS path a
            normal response uses (response_start → PCM → response_end). Letta's
            reasoning/tool-call chunks are filtered out by the client so Domovoi
            never speaks its chain of thought.

        Either shape writes exactly ONE ``intents_log`` + ONE
        ``conversation_log`` row with ``matched_path="chat"`` (the audit
        invariant — every routed turn logs one of each), bypassing the router's
        ``_persist_turn`` since the router was bypassed.

        When chat mode is disabled or stubs are forced, ``get_letta_client``
        returns the deterministic stub, so this path still produces speakable
        replies in tests and on a deployment that hasn't brought Letta up.
        """
        t0 = time.monotonic()
        # Any conversational turn (including the exit) resets the abandoned-chat
        # clock so the silence watchdog only fires on a genuinely idle open mic.
        # A mute during this turn ended the chat: it stays ended.
        self.conversational_mode = not self._mute_heard
        self._chat_last_activity = asyncio.get_running_loop().time()
        if exiting:
            spoken = "Okay, talk to you later."
            await self._clear_chat_mode()
            await self.send_chat_end(reason="user_exit")
            try:
                await self._speak_chat_text(spoken, session_id, expect_followup=False)
            except asyncio.CancelledError:
                # User barged over the goodbye — fine, the chat is already
                # cleared; we still log the turn below.
                pass
            except Exception as e:
                log.warning("chat: goodbye TTS failed: %s", e)
            await self._persist_chat_turn(
                transcript=transcript,
                assistant_text=spoken,
                ctx=ctx,
                session_id=session_id,
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
            return

        # ── Letta dispatch ──────────────────────────────────────────────
        client = get_letta_client()
        # One agent per household (the deployment is single-household), bound
        # to this session so subsequent turns reuse it. agent_key is stable so
        # ensure_agent resolves the same agent across sessions/restarts.
        agent_key = settings.bot_name.lower() or "domovoi"
        try:
            agent_id = await client.ensure_agent(agent_key=agent_key)
            # Bind the resolved agent onto the session context for visibility /
            # future reuse (the key is the same per household today, but a
            # per-session binding keeps the door open for per-room agents).
            async with session_scope() as s:
                await SessionRepository(s).set_context_key(
                    session_id, "letta_agent_id", agent_id
                )
        except Exception as e:
            log.warning("chat: ensure_agent failed: %s", e)
            # A Letta that can't even resolve an agent won't stream a reply, so
            # don't trap the user in a dead open mic — drop them back to command
            # mode (clear the flag + send chat_end) after the apology.
            spoken = "Sorry, I'm having trouble with chat mode right now."
            try:
                await self._speak_chat_text(spoken, session_id, expect_followup=False)
            except asyncio.CancelledError:
                pass
            await self._clear_chat_mode()
            await self.send_chat_end(reason="letta_unavailable")
            await self._persist_chat_turn(
                transcript=transcript,
                assistant_text=spoken,
                ctx=ctx,
                session_id=session_id,
                latency_ms=int((time.monotonic() - t0) * 1000),
            )
            return

        # Stream Letta's assistant deltas → per-sentence TTS. We buffer deltas
        # into whole sentences before synth (TTS wants sentences, not tokens)
        # while keeping first-speech latency low: flush as soon as a sentence
        # terminator lands. The whole reply is also accumulated for the
        # conversation_log audit row.
        # `_stream_chat_reply` owns the entire response lifecycle
        # (response_start → PCM → response_end, with the correct interrupted
        # flag) AND the error frame, so we don't re-send a terminal frame here.
        # We swallow both barge-in (CancelledError) and any stream failure AND
        # STILL record the (possibly cut-short) turn below, so the audit row
        # always lands — matching the command path's "log even on interrupt".
        full_text = ""
        no_reply_reason: str | None = None
        self.chat_turn_words = transcript
        try:
            full_text = await self._stream_chat_reply(
                client, agent_id=agent_id, user_text=transcript,
                session_id=session_id,
            )
        except asyncio.CancelledError:
            log.debug("chat: turn barged-in on room=%s", self.room_id)
            no_reply_reason = turn_history.INTERRUPTED
        except Exception:
            log.exception("chat: Letta stream failed for room=%s", self.room_id)
            no_reply_reason = turn_history.ERROR
        finally:
            # A newer turn may have taken over (barge-in): leave its words.
            if self.chat_turn_words is transcript:
                self.chat_turn_words = ""

        # Audit: exactly one intents_log + conversation_log row, matched_path
        # "chat", regardless of interruption (we still consumed a turn).
        await self._persist_chat_turn(
            transcript=transcript,
            assistant_text=full_text,
            ctx=ctx,
            session_id=session_id,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
        if not (full_text or "").strip():
            # Nothing was said back: the history says no answer (and why),
            # not an empty answer.
            await turn_history.mark_unanswered(
                ctx.history_entry, no_reply_reason or turn_history.ERROR,
                room_id=self.room_id,
            )

    async def _stream_chat_reply(
        self,
        client: Any,
        *,
        agent_id: str,
        user_text: str,
        session_id: UUID,
    ) -> str:
        """Stream a Letta reply through the per-sentence TTS pipeline and
        return the full assistant text.

        Sends ONE response_start (with the first sentence's sample rate), then
        a PCM stream per sentence, then ONE response_end. Mirrors the normal
        response path's framing so the Pi handles a chat reply exactly like any
        other turn. ``expect_followup=True`` on the response_end keeps the Pi's
        chat open mic live for the next turn (it's already open from chat_start,
        but the flag is harmless and keeps non-relay clients consistent)."""
        tts = get_tts_client()
        synth_engine, synth_voice = await resolve_voice(
            self.ws.app.state.satellite_voice.get(self.room_id)
        )

        heard = SpokenGuard()

        async def _synth(sentence: str) -> tuple[bytes, int]:
            sentence = await heard.say(sentence) or "."  # no wake phrase aloud
            return _wav_to_pcm(
                await tts.synthesize(sentence, engine=synth_engine, voice=synth_voice)
            )

        full_parts: list[str] = []
        pending = ""           # delta buffer not yet a full sentence
        started = False        # have we emitted response_start yet?
        interrupted = False     # barge-in mid-stream → response_end interrupted
        async def _replies() -> Any:
            # Asked on every turn: the agent keeps the model it was made
            # with. Inside the stream, so a barge-in while it is asked ends
            # the turn like any other.
            refusal = await model_place.chat_voice_refusal()
            if refusal is not None:
                yield refusal
                return
            async for piece in client.chat_stream(agent_id=agent_id, user_text=user_text):
                yield piece

        try:
            async for delta in _replies():
                if not delta:
                    continue
                full_parts.append(delta)
                pending += delta
                # Flush every COMPLETE sentence as it forms so first-speech is
                # quick and the Pi never starves mid-reply. _split_sentences
                # only breaks AFTER a terminator + whitespace, so the last
                # element is the still-incomplete tail (no terminator seen yet,
                # or no trailing space) — keep it buffered, synth the rest.
                sentences = _split_sentences(pending)
                if len(sentences) > 1:
                    complete, pending = sentences[:-1], sentences[-1]
                    for sentence in complete:
                        sentence = sentence.strip()
                        if not sentence:
                            continue
                        pcm, sr = await _synth(sentence)
                        if not started:
                            await self._send_chat_response_start(sentence, sr, session_id)
                            started = True
                        for chunk in _iter_chunks(pcm):
                            await self._send_pcm(chunk)
                            self._note_audio_sent(len(chunk), sr)
            # Flush whatever's left in the buffer (the final, unterminated
            # sentence — Letta often ends without trailing punctuation).
            tail = pending.strip()
            if tail:
                pcm, sr = await _synth(tail)
                if not started:
                    await self._send_chat_response_start(tail, sr, session_id)
                    started = True
                for chunk in _iter_chunks(pcm):
                    await self._send_pcm(chunk)
                    self._note_audio_sent(len(chunk), sr)
        except asyncio.CancelledError:
            # Barge-in: the user cut us off. Mark interrupted so the
            # response_end below is truthful, then re-raise so the response
            # task unwinds and `_run_chat_turn` records the turn as cut short.
            interrupted = True
            raise
        except Exception:
            # Letta / TTS / WS failure mid-stream. Own the terminal frame here
            # (the finally below sends it) so `_run_chat_turn` doesn't
            # double-send a second response_end. Send an error frame for
            # diagnostics, then re-raise so the caller logs + persists.
            interrupted = True
            await self._safe_send_text({
                "type": "error",
                "message": "chat reply failed",
            })
            raise
        finally:
            # Always terminate the response so the Pi unblocks its playback /
            # capture loop, even if Letta yielded nothing or we errored
            # mid-stream. If we never emitted response_start (empty reply),
            # emit a minimal one so the Pi sees a well-formed lifecycle. Keep
            # the chat mic open on a clean turn (expect_followup=True); a
            # barge-in / error sets interrupted so the Pi knows the reply was
            # cut short (it stays in chat mode either way — the server clears
            # chat mode only on an explicit exit phrase).
            if not started:
                await self._send_chat_response_start("", PCM_INPUT_SAMPLE_RATE, session_id)
            await self._safe_send_text({
                "type": "response_end",
                "interrupted": interrupted,
                "expect_followup": not interrupted and not self._mute_heard,
            })
        return "".join(full_parts).strip()

    async def _send_chat_response_start(
        self, text: str, sr: int, session_id: UUID
    ) -> None:
        await self._send_reply_frame({
            "type": "response_start",
            "text": text,
            "matched_handler": "chat_mode",
            "matched_path": "chat",
            "session_id": str(session_id) if session_id else None,
            "online": True,
            "audio_sample_rate": sr,
        })

    async def _speak_chat_text(
        self, text: str, session_id: UUID, *, expect_followup: bool
    ) -> None:
        """Synthesize a single non-streamed chat utterance (the exit goodbye or
        an error apology) through the normal response framing."""
        tts = get_tts_client()
        synth_engine, synth_voice = await resolve_voice(
            self.ws.app.state.satellite_voice.get(self.room_id)
        )
        sentences = _split_sentences(text) or [text]
        first_pcm, sr = _wav_to_pcm(
            await tts.synthesize(sentences[0], engine=synth_engine, voice=synth_voice)
        )
        await self._send_chat_response_start(text, sr, session_id)
        try:
            for chunk in _iter_chunks(first_pcm):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), sr)
            for sentence in sentences[1:]:
                pcm, _sr = _wav_to_pcm(
                    await tts.synthesize(sentence, engine=synth_engine, voice=synth_voice)
                )
                for chunk in _iter_chunks(pcm):
                    await self._send_pcm(chunk)
                    self._note_audio_sent(len(chunk), _sr)
        finally:
            await self._safe_send_text({
                "type": "response_end",
                "interrupted": False,
                "expect_followup": expect_followup,
            })

    async def _persist_chat_turn(
        self,
        *,
        transcript: str,
        assistant_text: str,
        ctx: Context,
        session_id: UUID,
        latency_ms: int,
    ) -> None:
        """Write the one intents_log + conversation_log row a conversational
        turn owes the audit trail (matched_path="chat"), plus thread the turn
        into recent_turns. The router's ``_persist_turn`` would normally do
        this, but the router is bypassed for chat turns — so we mirror it here
        (both matched_path CHECKs allow "chat").
        Wrapped broadly so an audit-write hiccup never crashes the turn."""
        from domovoi.db.repositories import (
            ConversationLogRepository,
            IntentLogRepository,
        )

        try:
            async with session_scope() as s:
                # The voice turn's pre-route stages (speech-to-text, voice
                # identification), same as a routed turn's row. Nothing is
                # merged in later: Letta streams the reply, so there is no
                # route or first-sentence stage.
                await IntentLogRepository(s).log(
                    room_id=ctx.room_id,
                    transcript=transcript,
                    matched_handler="chat_mode",
                    matched_path="chat",
                    online=ctx.online,
                    latency_ms=latency_ms,
                    person_id=ctx.person_id,
                    presence_tier=ctx.presence_tier,
                    timings=await timings_for_row(s, ctx.timings),
                )
                await ConversationLogRepository(s).record_turn(
                    session_id=session_id,
                    room_id=ctx.room_id,
                    person_id=ctx.person_id,
                    user_text=transcript,
                    assistant_text=assistant_text,
                    matched_handler="chat_mode",
                    matched_path="chat",
                    presence_tier=ctx.presence_tier,
                    online=ctx.online,
                    latency_ms=latency_ms,
                    history_entry=ctx.history_entry,
                )
                await SessionRepository(s).record_exchange(
                    session_id,
                    transcript,
                    assistant_text,
                    settings.session_recent_turns_cap,
                )
        except Exception as e:
            log.warning("chat: persisting chat turn failed: %s", e)

    async def send_chat_start(self) -> None:
        """Tell this satellite to enter conversational chat open-mic mode
        (Feature 8). Mirrors ``request_restart``'s raw send — raises on a dead
        socket so the caller can react (here ``_maybe_send_chat_start`` lets it
        propagate into the response task's logging). The Pi opens its mic and
        loops STT→reply turns without re-waking until a ``chat_end`` arrives.
        :class:`NotDeclared` for a device that didn't declare both
        "chat_mode" and "full_duplex"."""
        if not self.abilities.allows_chat():
            raise NotDeclared(self.room_id, "chat_mode", "chat_start")
        await self.ws.send_text(json.dumps({"type": "chat_start"}))

    async def send_chat_end(self, *, reason: str = "ended") -> None:
        """Tell this satellite to leave chat mode and restore its wake loop.
        Safe-send (mirrors ``notify_sounds_changed``): an end frame that fails
        to deliver is recoverable — the Pi also drops chat mode on any
        wake-loop resync, and a dead socket is about to be cleaned up anyway."""
        await self._safe_send_text({"type": "chat_end", "reason": reason})

    # ── Out-of-turn announcements ─────────────────────────────────────────

    def _note_audio_sent(
        self, nbytes: int, sample_rate: int, *, now: float | None = None,
    ) -> None:
        """Push the playout estimate out by the audio just sent to this
        room's speaker (16-bit mono PCM: 2 bytes a sample). Not called for
        the drop-in relay, which is a live call on another session."""
        if nbytes <= 0 or sample_rate <= 0:
            return
        self._reply_started()
        if now is None:
            now = time.monotonic()
        self._playout_until = max(now, self._playout_until) + nbytes / (2 * sample_rate)
        self._audio_sent_sec = getattr(self, "_audio_sent_sec", 0.0) + nbytes / (2 * sample_rate)

    def _write_wake_facts(self) -> None:
        """Keep the words this device runs (`wake_words_reported`) and how
        many it can (`wake_max`) as its room's, and hold them (TURN-23):
        they are cleared when the last session holding them closes — a
        reconnect's new socket holds them from its hello on, before it is
        registered. At the hello, and again when the device is moved to
        another room (`moved_to`: a 1.5.0 device says no second hello)."""
        state = self.ws.app.state
        if not isinstance(getattr(state, "satellite_wake_words", None), dict):
            state.satellite_wake_words = {}
        if not isinstance(getattr(state, "satellite_wake_max", None), dict):
            state.satellite_wake_max = {}
        if self.wake_words_reported is not None:
            state.satellite_wake_words[self.room_id] = self.wake_words_reported
        else:
            state.satellite_wake_words.pop(self.room_id, None)
        state.satellite_wake_max[self.room_id] = self.wake_max
        self._hold_wake_facts(state)

    def _hold_wake_facts(self, state: Any) -> None:
        """Count this session among those holding its room's wake facts
        (`_release_wake_facts`). Once per session; a session moved to
        another room since its hello releases the room it said hello for."""
        holders = getattr(state, "satellite_wake_holders", None)
        if not isinstance(holders, dict):
            holders = state.satellite_wake_holders = {}
        held = getattr(self, "_wake_room", None)
        if held is not None and held != self.room_id:
            self._release_wake_facts()
        holders.setdefault(self.room_id, set()).add(self._wake_token)
        self._wake_room = self.room_id

    def _hold_device_facts(self) -> None:
        """This session's hello is the newest for its device: what an older
        connection's teardown finds cached under the id is no longer its
        own to drop."""
        state = self.ws.app.state
        owners = getattr(state, "satellite_fact_owners", None)
        if owners is None:
            owners = state.satellite_fact_owners = {}
        owners[self.satellite_id] = self

    def _release_device_facts(self) -> bool:
        """Whether the facts cached under this device's id are still this
        session's to drop; lets them go if so."""
        owners = getattr(self.ws.app.state, "satellite_fact_owners", None) or {}
        if owners.get(self.satellite_id, self) is not self:
            return False
        owners.pop(self.satellite_id, None)
        return True

    def _note_link(self, what: str) -> None:
        """For the log of a running "upgrade all satellites"."""
        manager = getattr(self.ws.app.state, "satellite_update_all", None)
        if manager is not None:
            manager.note_link(self.satellite_id, what)

    def _release_wake_facts(self) -> None:
        """This session no longer holds its room's wake facts; the last
        one out clears them (TURN-23)."""
        room = getattr(self, "_wake_room", None)
        if room is None:
            return
        self._wake_room = None
        holders = getattr(self.ws.app.state, "satellite_wake_holders", None) or {}
        tokens = holders.get(room)
        if tokens is None:
            return
        tokens.discard(getattr(self, "_wake_token", None))
        if not tokens:
            holders.pop(room, None)
            forget_room_wake_state(self.ws.app, room, keep_word=True)

    def _playout_left(self) -> float:
        """Seconds until the audio already sent to this room has played, by
        the estimate: this socket's `_playout_until`, or the room's synced
        playout for an answer said on every speaker."""
        left = self._playout_until - time.monotonic()
        end_us = getattr(self, "_room_play_end_us", 0.0) or 0.0
        if end_us > 0:
            from domovoi.room_playout.clock import now_us
            left = max(left, (end_us - now_us()) / 1_000_000)
        return left

    async def _hold_reply_effects(self, response: Any, reply_sec: float) -> None:
        """TURN-18 (F-V019): a reply whose turn changes something once it
        has been said (`_reply_effects`) waits here, inside the turn, until
        its audio has played (`REPLY_EFFECT_GRACE_SEC`). A barge-in — or a
        wake word — in the wait cancels the turn as one mid-reply does:
        `interrupted` is True, and none of the changes happen. Nothing to
        hold for a reply with no such change, or one too short to start
        playing before its response_end (`REPLY_EFFECT_MIN_AUDIO_SEC`)."""
        kinds = _reply_effects(response)
        if not kinds or reply_sec < REPLY_EFFECT_MIN_AUDIO_SEC:
            return
        wait = min(self._playout_left() + REPLY_EFFECT_GRACE_SEC, REPLY_EFFECT_HOLD_MAX_SEC)
        if wait <= 0:
            return
        log.debug(
            "stream %s: holding %s %.1f s for the reply to be heard",
            self.room_id, "+".join(kinds), wait,
        )
        await asyncio.sleep(wait)

    def _undo_music_start(self, url: str | None, handshake: Any, *, sent: bool) -> bool:
        """A barge-in talked over the reply of a turn that started music
        (TURN-18): that start is undone, so nothing plays. The handler only
        prepared the room's player paused; the start itself is the
        music_start, the resume entry and the music_ready handshake.

        Only when nothing has started music in this room since: the room's
        handshake entry is still the one the turn left (`handshake`, None
        when it had sent no music_start yet). The resume entry goes (the
        player's queue is this turn's song now — resuming it is what must
        not happen), the handshake and its fallback resume are cancelled,
        now-playing is cleared, and a satellite that was sent the
        music_start is told to stop. Returns whether it undid anything."""
        app = self.ws.app
        pending: dict[str, dict[str, Any]] = app.state.pending_music_start
        if pending.get(self.room_id) is not handshake:
            log.info(
                "stream %s: barge-in over a music start, but other music has "
                "started since: leaving it", self.room_id,
            )
            return False
        if handshake is not None:
            pending.pop(self.room_id, None)
            task = handshake.get("task")
            if task is not None and not task.done():
                task.cancel()
        resumable: dict[str, str] = app.state.resumable_music
        if url is None or resumable.get(self.room_id, url) == url:
            resumable.pop(self.room_id, None)
        NOW_PLAYING.clear(self.room_id)
        log.info("stream %s: barge-in over a music start: not starting it", self.room_id)
        if sent:
            self._spawn_send({"type": "music_stop"})
        return True

    def _spawn_send(self, frame: dict[str, Any]) -> None:
        """Send a frame from a synchronous path, in a task of its own."""
        task = asyncio.create_task(self._safe_send_text(frame), name=f"send:{self.room_id}")
        self._hold_write(task)

    def _undo_late_music_start(self) -> None:
        """A barge-in once the turn had already ended: one that started
        music moments ago (`LATE_BARGE_MUSIC_SEC`, the reply's audio
        outlived the estimate) has that start undone too, while its
        handshake is still waiting for the satellite (whose own barge
        cancelled the start it was holding for the speaker)."""
        last = getattr(self, "_turn_music_start", None)
        self._turn_music_start = None
        if last is None:
            return
        if getattr(self, "_audio_sent_sec", 0.0) != last.audio_mark:
            # A newer reply or announcement has started since: the
            # barge-in is over that, not over this turn's reply.
            return
        if last.sending:
            # Still on its way (the stream wait): the turn is cancelled
            # right after this; the frame may or may not have gone. Undone
            # only while the room's handshake is still the one from before
            # this start (`_undo_music_start` compares): a dashboard play
            # or an announcement's restart armed since is left alone.
            self._undo_music_start(last.url, last.handshake, sent=True)
            return
        if time.monotonic() - last.at > LATE_BARGE_MUSIC_SEC or last.handshake is None:
            return
        self._undo_music_start(last.url, last.handshake, sent=True)

    def _note_response_end(self, frame: dict[str, Any]) -> None:
        """A response_end just went out. Interrupted: the satellite has
        dropped what it was playing. Asking a follow-up: hold announcements
        until the answer can start."""
        now = time.monotonic()
        if frame.get("interrupted"):
            self._playout_until = now
        if frame.get("expect_followup"):
            self._followup_hold_until = (
                max(self._playout_until, now) + ANNOUNCE_FOLLOWUP_HOLD_SEC
            )

    def _cut_announcement(self) -> None:
        """A new capture (utterance_start) or a barge-in ends the
        announcement being sent, exactly as it ends a reply."""
        if self._announce_lock.locked():
            # Also while the first sentence is still synthesizing: announce()
            # then gives up before sending anything.
            self._announce_cut = True
        task = self._announce_task
        if task is not None and not task.done():
            self._announce_cut = True
            task.cancel()

    def _capturing(self, now: float) -> bool:
        """A capture is live: its utterance_start came, and its audio is
        still arriving. A follow-up capture nobody answered ends on the
        satellite with no utterance_end at all, so `utterance_active` alone
        stays True until the next wake word."""
        return self.utterance_active and now - self._last_audio_at < ANNOUNCE_CAPTURE_FRESH_SEC

    def awaiting_reply(self, now: float | None = None) -> bool:
        """Whether this room may still say something to the last reply: a
        reply is being made or played, a capture is live, or the reply asked
        a question and its follow-up window is still open. False once the
        room has gone quiet (a "take a letter" dictation ends then,
        domovoi/handlers/documents.py)."""
        if now is None:
            now = time.monotonic()
        task = self._response_task
        if task is not None and not task.done():
            return True
        return (self._capturing(now) or now < self._playout_until
                or now < self._followup_hold_until)

    def _announcement_coming(self) -> bool:
        """Another announcement is on its way to this room: an `announce`
        call queued on the room's lock or still synthesizing its first
        sentence (`_announce_callers`), a drop-in prompt holding the lock, or
        a timer or reminder the delivery is still to announce here
        (`TimerDelivery.announcing_to`). Its own end restarts the music."""
        if self._announce_callers or self._announce_lock.locked():
            return True
        delivery = getattr(self.ws.app.state, "timer_delivery", None)
        coming = getattr(delivery, "announcing_to", None)
        return bool(coming is not None and coming(self.room_id))

    def music_block(self, now: float | None = None) -> str | None:
        """Why a music_start must not go to this room right now, or None
        when it may.

        The satellite starts its player as soon as its speaker is free, and
        a satellite older than the music hold (satellite/client.py
        `_music_hold_reason`) does so whatever else it is doing — into an
        open capture, which then hears the music as one long sentence. So
        the room is busy while: it is in a call (the call's end restores
        the music), recording wake-word clips, or in chat mode; a capture
        is live (a follow-up nobody answered sends no utterance_end — its
        audio stopping ends it); a turn is being answered (its end makes
        its own music decision); another announcement is on its way (its
        end restarts the music); or a reply asked a question and its answer
        may still start (`_followup_hold_until`, which the answer's
        utterance_start clears). Called from a task: the turn that asks is
        not "busy" to itself."""
        if now is None:
            now = time.monotonic()
        if self._room_has_call():
            return "in_call"
        if self.wake_recording is not None:
            return "recording"
        if self.conversational_mode:
            return "chat"
        if self._capturing(now):
            return "capturing"
        turn = self._response_task
        if turn is not None and not turn.done() and turn is not asyncio.current_task():
            return "responding"
        if self._announcement_coming():
            return "announcing"
        if now < self._followup_hold_until:
            return "followup"
        return None

    async def start_music(self, url: str) -> bool:
        """A music_start decided outside this room's turns — a dashboard or
        app cast (`main._admin_dispatch_music`), a drop-in's restore: sent
        now when the room is free (`music_block`), held for when it is
        otherwise (`hold_music_start`). The room's `resumable_music` entry
        must already be ``url``. Returns whether it went now."""
        reason = self.music_block()
        if reason is None:
            if await send_music_start(
                self.ws.app, self, self.room_id, url,
                still_wanted=lambda: self.music_block() is None,
            ):
                return True
            # Busy again by the time its stream was ready.
            reason = self.music_block() or "busy"
        self.hold_music_start(url, reason)
        return False

    def hold_music_start(
        self, url: str, reason: str = "busy", *, until: float | None = None,
    ) -> None:
        """Send ``url``'s music_start once this room is free (`music_block`)
        instead of now; replaces any start already held here.

        Held, never dropped: a question's follow-up that nobody answers ends
        on the satellite with no utterance_end and no turn, so nothing else
        would ever bring the music back. Superseded by anything that decides
        the room's music in the meantime — a turn's own music_start or
        music_stop, a cast, a call (`_safe_send_text` drops the hold for
        every music frame) — and dropped when the room's resume intent is
        gone or changed (a stop), the socket is replaced or closed, or after
        `MUSIC_HOLD_MAX_SEC`."""
        self._drop_music_hold()
        if until is None:
            until = time.monotonic() + MUSIC_HOLD_MAX_SEC
        task = asyncio.create_task(
            self._send_held_music(url, reason, until), name=f"music-hold-{self.room_id}",
        )
        self._music_hold_task = task
        self._music_hold_url = url
        self._music_hold_until = until
        _MUSIC_HOLDS.add(task)
        task.add_done_callback(_MUSIC_HOLDS.discard)

    def _drop_music_hold(self) -> None:
        """Forget the start held for this room, if any (see
        `hold_music_start`). Safe from the held task itself: it is then
        let finish, not cancelled."""
        task, self._music_hold_task = self._music_hold_task, None
        self._music_hold_url = None
        if task is None or task.done():
            return
        try:
            me = asyncio.current_task()
        except RuntimeError:
            me = None
        if task is not me:
            task.cancel()

    def _carry_held_music(self) -> None:
        """This socket is closing with a music_start held (`hold_music_start`):
        hand it to the room's newer session when a reconnect has already
        replaced this one, else keep it for the next one (`_take_carried_music`),
        for as long as a hold may last. Dropped with the socket, as it used
        to be, a reconnect between a question and its answer left the room
        silent with MPD playing (2026-11-22)."""
        url, until = self._music_hold_url, self._music_hold_until
        # On the url, not the task: in the usual order the reconnect has
        # already replaced this session, and the hold's task stepped aside.
        if not url or time.monotonic() >= until:
            return
        app = self.ws.app
        if getattr(app.state, "resumable_music", {}).get(self.room_id) != url:
            return
        carried = getattr(app.state, "music_held_for_reconnect", None)
        if carried is None:
            carried = {}
            app.state.music_held_for_reconnect = carried
        carried[self.room_id] = (url, until)
        newer = app.state.active_sessions.get(self.room_id)
        if newer is not None and newer is not self and getattr(newer, "_ready_sent", False):
            # The reconnect got here first and is already up.
            newer._take_carried_music()
        else:
            log.info("music: room=%s disconnected with its music_start held; it is "
                     "sent once the room reconnects", self.room_id)

    def _take_carried_music(self) -> None:
        """The held start `_carry_held_music` kept for this room, held here
        if the room still wants that stream and the hold hasn't expired."""
        carried = getattr(self.ws.app.state, "music_held_for_reconnect", None)
        if not carried:
            return
        item = carried.pop(self.room_id, None)
        if item is None:
            return
        url, until = item
        if time.monotonic() >= until:
            return
        if self.ws.app.state.resumable_music.get(self.room_id) != url:
            return
        log.info("music: room=%s reconnected; sending the music_start it was "
                 "waiting for", self.room_id)
        self.hold_music_start(url, "reconnect", until=until)

    async def _send_held_music(self, url: str, reason: str, give_up: float) -> None:
        """The held start's task: wait until the room is free, then send it
        through `send_music_start`, which asks again last thing before the
        frame; busy again by then, it holds on."""
        app = self.ws.app
        me = asyncio.current_task()

        def mine() -> bool:
            return (
                self._music_hold_task is me
                and app.state.resumable_music.get(self.room_id) == url
                # The room's speaker, or another of its satellites (a
                # turn's start, or a restore after a call, plays there).
                and (app.state.active_sessions.get(self.room_id) is self
                     or (getattr(app.state, "active_satellites", None) or {}).get(
                         getattr(self, "satellite_id", None)) is self)
            )

        log.info(
            "music: room=%s is busy (%s); its music_start waits until it is free",
            self.room_id, reason,
        )
        bound = settings.music_stream_ready_timeout_sec + _ANNOUNCE_MUSIC_RESTART_MARGIN_SEC
        try:
            while True:
                while mine() and self.music_block() is not None:
                    if time.monotonic() >= give_up:
                        log.warning(
                            "music: room=%s stayed busy for %.0f s; its held "
                            "music_start is dropped", self.room_id, MUSIC_HOLD_MAX_SEC,
                        )
                        return
                    await asyncio.sleep(MUSIC_HOLD_POLL_SEC)
                if not mine():
                    return
                try:
                    # Bounded in THIS task (`asyncio.timeout`), never in one
                    # of its own: the send drops this hold
                    # (`_safe_send_text` → `_drop_music_hold`), which lets
                    # the hold's own task finish and cancels any other.
                    # `asyncio.wait_for` runs its awaitable in a new task
                    # before Python 3.12 (requires-python is 3.11), so
                    # wrapped in it the hold cancelled itself mid-send and
                    # the start was lost.
                    async with asyncio.timeout(bound):
                        sent = await send_music_start(
                            app, self, self.room_id, url,
                            still_wanted=lambda: mine() and self.music_block() is None,
                        )
                except TimeoutError:
                    log.warning(
                        "music: held music_start for room=%s gave up after %.1f s",
                        self.room_id, bound,
                    )
                    return
                if sent or not mine():
                    return
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — nobody awaits this task
            log.warning("music: held music_start for room=%s failed: %s", self.room_id, e)
        finally:
            if self._music_hold_task is me:
                self._music_hold_task = None

    def _room_has_call(self) -> bool:
        """This session is in a call, or another satellite of its room is:
        what this speaker says would be heard on that call."""
        if self.dropin_peer is not None:
            return True
        return self.room_id in (getattr(self.ws.app.state, "active_dropins", None) or {})

    def announce_block(
        self, now: float | None = None, *, over_call: bool = False,
    ) -> tuple[str, bool] | None:
        """Why an out-of-turn announcement should wait right now, as
        ``(reason, hard)``, or None when the room can take one. Hard
        reasons are always waited out; soft ones only for a while
        (domovoi/timer_delivery.py). First hit wins, in this order.
        ``over_call``: the caller will say it over a live call, so the
        call itself is no reason to wait (one still opening is)."""
        if now is None:
            now = time.monotonic()
        if self._room_has_call() and (
            not over_call or (self.dropin_peer is not None and self._dropin_awaiting_ready)
        ):
            return ("in_call", True)
        if self.wake_recording is not None:
            return ("recording", True)
        if self._response_task is not None and not self._response_task.done():
            return ("responding", True)
        if self._announce_lock.locked():
            return ("announcing", True)
        if now < self._playout_until:
            return ("playing", True)
        if self._capturing(now):
            return ("capturing", True)
        if now < self._connected_at + ANNOUNCE_CONNECTING_SEC:
            return ("connecting", False)
        if now < self._followup_hold_until:
            return ("followup", False)
        if now < self._playout_until + ANNOUNCE_SETTLE_SEC:
            return ("settling", False)
        return None

    def _capture_block(self, now: float | None = None, *, over_call: bool = False) -> str | None:
        """The part of ``announce_block`` an announcement already under way
        re-checks: the room is listening (a live capture), in a call, or
        recording wake-word clips. None when it is none of those."""
        if now is None:
            now = time.monotonic()
        if self._room_has_call() and not over_call:
            return "in_call"
        if (self.wake_recording is not None
                and now >= self._alarm_over_recording_at + ALARM_OVER_RECORDING_SEC):
            return "recording"
        if self._capturing(now):
            return "capturing"
        return None

    async def make_way_for_alarm(self, *, over_call: bool = False) -> bool:
        """A timer or reminder has waited long enough
        (domovoi/timer_delivery.py): stop what is in its way, so the
        `announce` that follows goes out. A call is not ended here
        (``over_call``). False when the reply being made will not stop.
        ``AnnounceNotStarted``, with nothing touched, when `announce` would
        refuse this device anyway (a call, or it takes no announcements).

        A live command capture is ended on the satellite and thrown away
        unheard, so the alarm's own words are never taken for a command;
        the person is told after the alarm. A wake-word recording carries
        on; a clip the line lands in is asked for again. Audio already
        queued on the satellite can't be recalled: the line plays after
        it."""
        if not self.abilities.allows("announce_after_session_end"):
            raise AnnounceNotStarted(
                f"room {self.room_id} did not declare announcements",
                reason="unsupported",
            )
        if self._room_has_call() and (
            not over_call or (self.dropin_peer is not None and self._dropin_awaiting_ready)
        ):
            raise AnnounceNotStarted(f"room {self.room_id} is in a call", reason="in_call")
        now = time.monotonic()
        if self.wake_recording is not None:
            self._alarm_over_recording_at = now
        if self.utterance_active and self._utterance_trigger != "wake_clip":
            # A capture that went quiet with no utterance_end is over
            # already, and another device's duplicate was never a command:
            # neither is anything the person needs telling about.
            # In a call a Wi-Fi gap is not the end of a command.
            fresh = (self._quiet_capture_over_sec() if self.dropin_peer is not None
                     else ANNOUNCE_CAPTURE_FRESH_SEC)
            live = now - self._last_audio_at < fresh and not self._dup_capture
            utt = self._utt_id
            log.info("room %s: command capture dropped for a timer", self.room_id)
            self.utterance_active = False
            self.audio_buf.clear()
            self.dropped_overflow = False
            self._utterance_trigger = None
            self._utterance_in_call = False
            self._commit_on = False
            self._spec_on = False
            self._pause_detector = None
            self._discard_speculation()
            self._clock = None
            self._fastlane = fast_lane.close(self._fastlane)
            wake_claims.arbiter(self.ws.app).capture_over(self)
            if live:
                self._timer_took_capture = True
                self._timer_owes_reply = self._timer_owes_line = True
                self._dropped_followup_utt = utt if utt is not None else "?"
                if self.dropin_peer is not None:
                    # The rest of the sentence is not for the far end.
                    self._timer_mic_muted_until = now + ALARM_DROPPED_MUTE_SEC
                self._timer_took_at = now
                if self._capture_control and utt is not None:
                    try:
                        await asyncio.wait_for(
                            self._safe_send_text({"type": "end_capture", "utt": utt}),
                            ALARM_CANCEL_WAIT_SEC,
                        )
                    except TimeoutError:
                        return False  # its socket takes nothing: stuck
        self._followup_hold_until = 0.0
        if self._announce_task is not None and not self._announce_task.done():
            self._announce_cut_by_alarm = True
        self._cut_announcement()
        task = self._response_task
        if task is None or task.done():
            return True
        log.warning("room %s: stopping the reply in progress for a timer", self.room_id)
        task.cancel()
        self._cut_room_speech()
        await asyncio.wait({task}, timeout=ALARM_CANCEL_WAIT_SEC)
        return task.done()

    async def _end_turn_taken_by_timer(self) -> None:
        """The satellite whose command a timer dropped is still waiting for
        that turn, and no announcement is going to end it: end it here."""
        if not self._timer_owes_reply:
            return
        self._timer_owes_reply = False
        if self.dropin_peer is not None and self._needs_reply_release():
            await self._release_reply_wait_in_call()
            return
        await self._safe_send_text({
            "type": "response_end", "interrupted": False, "expect_followup": False,
        })

    def _count_clip(self, rec: WakeRecordingState, spoiled: bool) -> None:
        """The satellite counts every clip it sends as recorded, so once it
        has sent all it was asked for, ask again for the ones a timer
        spoiled: the take ends with as many as were wanted."""
        rec.clips_in += 1
        rec.clips_spoiled += spoiled
        if rec.clips_in < (rec.batch or rec.target_count) or not rec.clips_spoiled:
            return
        rec.batch, rec.clips_in, rec.clips_spoiled = rec.clips_spoiled, 0, 0
        _detached(self._ask_for_clips(rec, rec.batch), name=f"wake-reask-{self.room_id}")

    async def _ask_for_clips(self, rec: WakeRecordingState, count: int) -> None:
        await asyncio.sleep(WAKE_REASK_DELAY_SEC)
        if self.wake_recording is not rec:
            return  # stopped meanwhile
        log.info("wake recording: asking %s for %d more clip(s) in place of ones "
                 "a timer spoiled", self.room_id, count)
        await self._safe_send_text({
            "type": "start_wake_recording",
            "wake_word_id": rec.wake_word_id,
            "slug": rec.slug,
            "clip_seconds": rec.clip_seconds,
            "target_count": count,
        })

    def _alarm_spoiled_clip(self, rec: WakeRecordingState) -> bool:
        """Whether the wake-word clip arriving now was being recorded while
        an interrupting timer played: a clip is sent when it is over, so it
        covers ``rec.clip_seconds`` before now."""
        at = self._alarm_over_recording_at
        if not at:
            return False
        ended = max(at, self._playout_until, self._call_alarm_until)
        return time.monotonic() - rec.clip_seconds < ended

    def _refuse_during_capture(self, *, over_call: bool = False) -> None:
        """announce(defer_to_capture=True): nothing has been sent yet, and
        the room is listening, in a call or recording — step aside."""
        reason = self._capture_block(over_call=over_call)
        if reason is not None:
            log.info("intercom: room=%s %s, deferring announce", self.room_id, reason)
            raise AnnounceNotStarted(
                f"room {self.room_id} {reason}, announce deferred", reason=reason,
            )

    async def announce(
        self,
        text: str,
        *,
        defer_to_capture: bool = False,
        voice: str | None = None,
        pi_action: str | None = None,
        pi_action_arg: str | None = None,
        kind: str = "notice",
        question: bool = False,
        over_call: bool = False,
        during_call: bool = False,
        hold: bool = True,
        origin: "held_announcements.Origin | None" = None,
        own_words: bool = False,
    ) -> bool | None:
        """Inject a TTS-synthesized announcement into this Pi's stream.

        A wake phrase in use in the house is left out of ``text``, so a new
        caller is safe without thinking about it. ``own_words=True``: a
        fixed line of the house's own that has to say such a word, with
        nothing outside, stored or model-written left unfiltered in it
        (every such call is listed in tests/test_wake_own_words.py).

        A satellite that is itself on a call doesn't say it then: it is held
        and said once the room's call is over (``_hold_announcement``), and
        this returns True. ``during_call`` says it at once all the same, for
        a line the room must hear before something happens (a support
        session opening. Timers (``over_call``, ``defer_to_capture``) and
        questions keep their own rules. ``hold=False`` (``sdk.speech``):
        never held; where it would be, ``AnnounceNotStarted(reason='in_call')``
        is raised instead, so the caller knows it wasn't said. ``origin``:
        who sent it, told if a held line is never said
        (domovoi/held_announcements.py).

        ``over_call`` (timers and reminders only, after a short wait:
        domovoi/timer_delivery.py): say it although the room is on a call.
        On the satellite in the call it goes down the call's own audio path
        (``_announce_into_call``); either way the call's microphone in this
        room is not relayed while it plays.

        ``question``: ``text`` asks something; its ``response_end`` carries
        ``expect_followup`` so the answer needs no wake word (the caller has
        parked the pending confirmation in this session).

        ``kind`` (domovoi/quiet_hours.py, 2026-10-25): ``notice`` (the
        default: a low battery, a printer problem, a voice that finished
        downloading, a plugin's news) is held back during the room's quiet hours
        with ``AnnounceNotStarted(reason='quiet_hours')`` (nothing is
        spoken, then or later); ``alarm`` (timers, alarms, reminders) and
        ``user`` (somebody asked for it now: intercom, Broadcast, a voice
        they picked) are never held back. This is the one gate: every
        unprompted announcement, the SDK's included, passes here.

        Reuses the normal response wire format (response_start →
        PCM chunks → response_end) so the satellite handles it as if it
        were a regular reply — no protocol changes needed Pi-side. Bypasses
        the request/response state machine so it can fire while no
        utterance is in flight.

        One announcement at a time per room: the whole call holds
        ``_announce_lock``, so two callers (a timer from the garage and an
        intercom broadcast, say) play one after the other instead of
        interleaving their PCM.

        Raises ``AnnounceNotStarted`` — nothing reached the satellite, safe
        to try again — when the Pi is mid-response (``reason='responding'``,
        message "room X mid-response, announce skipped": queueing audio on
        top of an in-flight TTS would clip it) or the first sentence would
        not synthesize (``reason='tts_failed'``). Both are RuntimeErrors,
        so callers that catch those keep working.

        The frames go out from an inner task (``_announce_task``) that a new
        capture or a barge-in cancels, exactly as it cancels a reply; the
        satellite then gets an interrupted ``response_end`` and this raises
        ``AnnounceInterrupted`` (it had started playing: counts as heard).

        ``defer_to_capture`` (the timer delivery passes it): also refuse,
        with ``AnnounceNotStarted(reason='capturing'|'in_call'|'recording')``,
        when the room is listening, in a call or recording wake-word clips —
        checked on entry and again once the first sentence is synthesized,
        right before the first frame. The caller checked ``announce_block``
        first, but a capture can begin in the gap (a database round trip),
        and an announcement's ``response_end`` then releases the
        satellite's wait for the real reply. Intercom, the admin announce
        and ``sdk.speech`` keep today's behaviour.

        ``voice`` speaks it in that voice instead of the room's (a reply's
        ``voice_override``), and ``pi_action`` / ``pi_action_arg`` ride on
        its ``response_end`` as on a reply's (only one the device declared:
        ``_declared_pi_action``): what the dashboard's voice picker sends a
        Pi, the same change "switch to Norman's voice" makes
        (domovoi/room_voice.py).

        A first sentence that synthesizes to no audio at all (every TTS
        engine down: the client returns an empty WAV) raises
        ``AnnounceNotStarted(reason='tts_failed')`` instead of sending a
        silent response and reporting it delivered.

        After the announcement plays, if the room had music recorded for
        auto-resume, we emit a music_start so the Pi respawns mpg123 —
        otherwise the announcement permanently kills the music in that
        room (same failure mode as the wake-word music-resume case, just triggered by
        intercom instead of wake-word capture). That music_start is sent
        from its own task (`_restart_music_after_announce`) and is not
        awaited here: this returns once the announcement is delivered, so
        a broadcast that announces room by room never waits on one room's
        stream. When another announcement is already on its way to this
        room (queued on the lock, still synthesizing, or a timer delivery
        waiting for its turn here), the music waits for it: the last one's
        end brings it back.

        **Failure-visibility contract**: raises on any send failure
        rather than silently returning. The 2026-05-10 bug was that
        `_safe_send_text` + try/except-return on `send_bytes` made a
        dead WS (which happens when the Pi's wifi flaps) look
        indistinguishable from a successful announce — the admin API
        reported success, but no audio reached the speaker. Callers
        catch the exception and exclude this room from their
        ``announced_to`` list. The dead session is also removed from
        ``active_sessions`` so the next broadcast doesn't try again.
        """
        if text and not own_words:
            from domovoi.friend_houses import messages as wake_words

            # The last read, no await: nothing here may wait on a database.
            text = wake_words.unheard(text, wake_words.known_wake_phrases()) or "."
        # A device whose hello declared `supports` without
        # "announce_after_session_end" never said it plays out-of-turn
        # speech: nothing is sent, and `reason='unsupported'` tells the
        # timer delivery not to wait for it (a Pi always passes).
        if not self.abilities.allows("announce_after_session_end"):
            raise AnnounceNotStarted(
                f"room {self.room_id} did not declare announcements",
                reason="unsupported",
            )
        # Counted from the call, not from the lock: a music restart that
        # follows the announcement before this one waits while any are
        # still to come (`_restart_music_after_announce`).
        self._announce_callers += 1
        try:
            held = await self._announce(
                text, defer_to_capture, voice, pi_action, pi_action_arg, kind, question,
                over_call, during_call, hold, origin,
            )
        except AnnounceInterrupted:
            if kind == "alarm":
                self._timer_owes_reply = self._timer_owes_line = False
            raise
        except BaseException:
            # Nothing was said: don't leave the satellite waiting. The line
            # about its command stays owed for the next try.
            if kind == "alarm":
                await self._end_turn_taken_by_timer()
            raise
        else:
            if kind == "alarm":
                self._timer_owes_line = False
                if self.dropin_peer is not None:
                    # A line on the call path has no response frames.
                    await self._end_turn_taken_by_timer()
                self._timer_owes_reply = False
            return held
        finally:
            self._announce_callers -= 1

    async def _synth_for_announce(
        self, tts: Any, text: str, engine: Any, voice: Any,
    ) -> bytes:
        """``tts.synthesize`` with a time limit, counted while it runs: the
        timer delivery does not take that time for a stuck satellite."""
        self._announce_synths += 1
        try:
            return await asyncio.wait_for(
                tts.synthesize(text, engine=engine, voice=voice),
                ANNOUNCE_SYNTH_TIMEOUT_SEC,
            )
        finally:
            self._announce_synths -= 1

    @property
    def announce_synthesizing(self) -> bool:
        return self._announce_synths > 0

    async def _announce(
        self,
        text: str,
        defer_to_capture: bool,
        voice: str | None = None,
        pi_action: str | None = None,
        pi_action_arg: str | None = None,
        kind: str = "notice",
        question: bool = False,
        over_call: bool = False,
        during_call: bool = False,
        hold: bool = True,
        origin: Any = None,
    ) -> bool | None:
        """`announce`'s body, run while it is counted in
        `_announce_callers`; see there."""
        holdable = not (during_call or over_call or defer_to_capture or question)
        extra = {"voice": voice, "pi_action": pi_action,
                 "pi_action_arg": pi_action_arg, "kind": kind}
        async with self._announce_lock:
            self._announce_cut = False
            self._announce_cut_by_alarm = False
            # Quiet hours (domovoi/quiet_hours.py), checked under the lock so
            # announcements still take their turns in the order they came.
            if await quiet_hours.holds_back(self.room_id, kind):
                log.info("room %s: quiet hours, announcement not spoken (%s)", self.room_id, kind)
                raise AnnounceNotStarted(
                    f"room {self.room_id} is in quiet hours",
                    reason="quiet_hours",
                )
            # Behind what is already held, too, so the order is kept.
            waiting = getattr(self.ws.app.state, "held_announcements", None) or {}
            if holdable and (self.dropin_peer is not None or self.room_id in waiting):
                self._hold_announcement(text, extra, hold, origin)
                return True
            if self._response_task is not None and not self._response_task.done():
                log.warning(
                    "intercom: room=%s mid-response, skipping announce", self.room_id
                )
                raise AnnounceNotStarted(
                    f"room {self.room_id} mid-response, announce skipped",
                    reason="responding",
                )
            if defer_to_capture:
                self._refuse_during_capture(over_call=over_call)

            tts = get_tts_client()
            sentences = _split_sentences(text) or [text]
            if (kind == "alarm" and self._timer_owes_line
                    and time.monotonic() - self._timer_took_at < ALARM_LOST_LINE_KEEP_SEC):
                sentences = [*sentences, ALARM_LOST_COMMAND_LINE]
            # Announce in this room's own voice, like its normal responses.
            a_engine, a_voice = await resolve_voice(
                voice or self.ws.app.state.satellite_voice.get(self.room_id)
            )
            if over_call and self.dropin_peer is not None:
                await self._announce_into_call(sentences, a_engine, a_voice)
                return None
            try:
                first_pcm, sr = _wav_to_pcm(
                    await self._synth_for_announce(tts, sentences[0], a_engine, a_voice)
                )
            except Exception as e:
                log.warning("intercom: TTS synth failed for room=%s: %s", self.room_id, e)
                raise AnnounceNotStarted(
                    f"room {self.room_id}: announcement TTS failed: {e}",
                    reason="tts_failed",
                ) from e
            if not first_pcm:
                # RealTTSClient answers an empty WAV when every engine
                # failed. Sending it would be a silent "announcement" the
                # caller counts as heard.
                log.warning("intercom: TTS produced no audio for room=%s", self.room_id)
                raise AnnounceNotStarted(
                    f"room {self.room_id}: announcement TTS produced no audio",
                    reason="tts_failed",
                )
            if defer_to_capture:
                self._refuse_during_capture(over_call=over_call)
            # A capture that began while the first sentence synthesized would
            # have cut the announcement off anyway, and nothing has been sent
            # yet: step aside rather than talk over it.
            if self._announce_cut:
                log.info(
                    "intercom: room=%s started listening, skipping announce", self.room_id
                )
                raise AnnounceNotStarted(
                    f"room {self.room_id} started listening, announce skipped",
                    reason="capturing",
                )
            # A turn that began while the first sentence synthesized owns
            # the speaker now.
            if self._response_task is not None and not self._response_task.done():
                log.warning(
                    "intercom: room=%s mid-response, skipping announce", self.room_id
                )
                raise AnnounceNotStarted(
                    f"room {self.room_id} mid-response, announce skipped",
                    reason="responding",
                )

            # A call opened on this satellite while the sentence synthesized.
            if holdable and self.dropin_peer is not None:
                self._hold_announcement(text, extra, hold, origin)
                return True

            spoken_pcm_len = len(first_pcm)
            first_pcm = self._with_chime(first_pcm, sr)
            self._announce_chime_sec = (len(first_pcm) - spoken_pcm_len) / (2 * sr)

            # Another satellite of this room holds the call: its microphone
            # would carry this announcement to the far end.
            muted = None
            if over_call:
                from domovoi.dropin_common import call_holder

                muted = call_holder(self.ws.app, self.room_id)
            if muted is not None:
                muted._call_mic_muted_until = float("inf")

            self._announce_audio_at = 0.0
            self._announce_audio_sec = 0.0
            self._announce_all_sent = False
            task = asyncio.create_task(
                self._in_reply_scope(self._send_announcement(
                    text, sentences, first_pcm, sr, a_engine, a_voice,
                    end_extra=self._pi_action_fields(pi_action, pi_action_arg),
                    question=question,
                )),
                name=f"announce-{self.room_id}",
            )
            self._announce_task = task
            try:
                await task
            except asyncio.CancelledError:
                me = asyncio.current_task()
                cut = self._announce_cut and task.cancelled()
                # The sending task has already told the satellite this
                # response is over (`_reply_scope`), if it had started one:
                # forget its queued audio.
                self._playout_until = time.monotonic()
                if cut and (me is None or not me.cancelling()):
                    log.info("intercom: room=%s announcement cut off by a capture",
                             self.room_id)
                    interrupted = AnnounceInterrupted(
                        f"room {self.room_id}: announcement interrupted"
                    )
                    interrupted.barely_heard = self._cut_barely_heard()
                    raise interrupted from None
                raise
            except Exception as e:
                log.warning(
                    "intercom: WS send failed for room=%s (likely dead "
                    "connection); evicting from active_sessions and "
                    "re-raising for caller. cause=%s",
                    self.room_id, e,
                )
                # Evict the dead session so subsequent broadcasts don't
                # try to send to a corpse. The receiver loop's finally
                # block also evicts, but if the loop is stuck (e.g.,
                # awaiting on an already-dead recv()), we may beat it.
                room_devices.registry(self.ws.app).evict(self)
                raise
            finally:
                if self._announce_task is task:
                    self._announce_task = None
                self._announce_cut = False
                if muted is not None:
                    muted._call_mic_muted_until = (
                        max(time.monotonic(), self._playout_until) + CALL_ALARM_TAIL_SEC
                    )

            # Resume music if this room had something playing — on its own
            # task (see `_restart_music_after_announce`).
            url = self.ws.app.state.resumable_music.get(self.room_id)
            if url:
                self._restart_music_after_announce(url)
        return None

    def _cut_barely_heard(self) -> bool:
        """A timer cut this line with so little of it played that the room
        hasn't heard it. Never true of one that had played nearly whole."""
        if not self._announce_cut_by_alarm:
            return False
        if not self._announce_audio_at:
            return True
        heard = max(0.0, time.monotonic() - self._announce_audio_at - self._announce_chime_sec)
        sent = max(0.0, self._announce_audio_sec - self._announce_chime_sec)
        return heard < HELD_BARELY_HEARD_SEC and (not self._announce_all_sent or heard < sent / 2)

    def _hold_announcement(
        self, text: str, extra: dict[str, Any], hold: bool, origin: Any = None,
    ) -> None:
        """Keep an announcement for this room until its call is over. Held
        by room, so a satellite that reconnects meanwhile still says it.
        Not ``hold``: nothing is kept, and the caller is told it wasn't said."""
        if not hold:
            raise AnnounceNotStarted(
                f"room {self.room_id} is on a call, announcement not said", reason="in_call")
        state = self.ws.app.state
        held = getattr(state, "held_announcements", None)
        if held is None:
            held = state.held_announcements = {}
        queue = held.get(self.room_id)
        if queue is None:
            queue = held[self.room_id] = deque()
            tasks = getattr(state, "held_announcement_tasks", None)
            if tasks is None:
                tasks = state.held_announcement_tasks = {}
            tasks[self.room_id] = _detached(
                _say_held_announcements(self.ws.app, self.room_id),
                name=f"announce-held-{self.room_id}")
        person = extra["kind"] == "user"
        # Never the one being said right now.
        alike = [i for i in queue
                 if (i["extra"]["kind"] == "user") is person and not i.get("saying")]
        if alike and len(alike) >= (HELD_ANNOUNCE_MAX if person else HELD_NOTICE_MAX):
            queue.remove(alike[0])
            _held_dropped(self.ws.app, self.room_id, alike[0], "too many waiting", "too_many")
        item = {"text": text, "extra": extra, "at": time.monotonic()}
        if origin is not None:
            item["record"] = held_announcements.open_record(
                origin, self.room_id, HELD_ANNOUNCE_MAX_SEC)
        queue.append(item)
        log.info("intercom: room=%s is on a call; announcement held until it ends", self.room_id)

    @staticmethod
    def _with_chime(pcm: bytes, rate: int) -> bytes:
        """An announcement's audio with the chime ahead of it, when that is
        on. Announcements only: a reply never has it."""
        if getattr(settings, "announce_chime_enabled", True):
            return announce_chime.chime_pcm(rate) + pcm
        return pcm

    async def _announce_into_call(
        self, sentences: list[str], a_engine: Any, a_voice: Any,
    ) -> None:
        """A timer or reminder on the satellite that is on the call: the
        line goes down the call's own audio path (16 kHz, no response
        frames, as the call chimes do), at the pace it plays, with the other
        room's audio held off this speaker and this microphone not relayed.

        ``AnnounceNotStarted`` when the call ended or changed, or a command
        capture began, before it was all said: the delivery says it again,
        whole. ``AnnounceInterrupted`` when the room cut it off."""
        peer, token = self.dropin_peer, getattr(self, "_dropin_token", None)

        def _gone() -> bool:
            return (peer is None or self.dropin_peer is not peer
                    or getattr(self, "_dropin_token", None) is not token)

        def _stepped_aside(reason: str) -> AnnounceNotStarted:
            return AnnounceNotStarted(
                f"room {self.room_id} {reason}, announce deferred", reason=reason,
            )

        tts = get_tts_client()
        rate = PCM_INPUT_SAMPLE_RATE
        pcm = bytearray()
        for i, sentence in enumerate(sentences):
            try:
                part, sr = _wav_to_pcm(
                    await self._synth_for_announce(tts, sentence, a_engine, a_voice)
                )
            except Exception as e:  # noqa: BLE001
                log.warning("intercom: TTS synth failed for room=%s: %s", self.room_id, e)
                part, sr = b"", rate
            if not part:
                if i == 0:
                    raise _stepped_aside("tts_failed")
                break
            pcm += _resample_pcm(part, sr, rate)
        pcm = self._with_chime(bytes(pcm), rate)

        self._refuse_during_capture(over_call=True)
        if _gone() or self._dropin_awaiting_ready:
            raise _stepped_aside("in_call")
        if self._announce_cut:
            raise _stepped_aside("capturing")

        chunk_bytes = rate * 2 * CALL_ALARM_CHUNK_MS // 1000
        duration = len(pcm) / (2 * rate)
        started = time.monotonic()
        until = started + duration + CALL_ALARM_TAIL_SEC
        self._call_mic_muted_until = self._call_alarm_until = until
        sent = 0
        try:
            while sent < len(pcm):
                if _gone():
                    raise _stepped_aside("in_call")
                if self._announce_cut or self._capturing(time.monotonic()):
                    if not sent:
                        raise _stepped_aside("capturing")
                    raise AnnounceInterrupted(f"room {self.room_id}: announcement interrupted")
                chunk = bytes(pcm[sent:sent + chunk_bytes])
                try:
                    await self.ws.send_bytes(chunk)
                except Exception as e:  # noqa: BLE001 — a dead socket
                    raise _stepped_aside("send_failed") from e
                sent += len(chunk)
                self._note_audio_sent(len(chunk), rate)
                # A little ahead of real time: the satellite drops the
                # oldest audio of a call that backs up.
                ahead = sent / (2 * rate) - (time.monotonic() - started)
                if ahead > CALL_ALARM_LEAD_SEC:
                    await asyncio.sleep(ahead - CALL_ALARM_LEAD_SEC)
            await asyncio.sleep(max(0.0, started + duration - time.monotonic()))
            if _gone():
                raise _stepped_aside("in_call")
        finally:
            done = time.monotonic()
            if done < until - CALL_ALARM_TAIL_SEC:  # cut short
                self._call_mic_muted_until = self._call_alarm_until = done
            self._announce_cut = False

    async def _send_announcement(
        self,
        text: str,
        sentences: list[str],
        first_pcm: bytes,
        sr: int,
        a_engine: Any,
        a_voice: Any,
        end_extra: dict[str, Any] | None = None,
        question: bool = False,
    ) -> None:
        """announce()'s frames: response_start, the audio, response_end.
        Raw `self.ws.send_*` (not `_safe_send_text`) so any
        ConnectionClosed / send error propagates to the caller. The
        `_safe_send_text` helper exists for the normal response path
        where swallowing makes sense (the response task is already
        cleaning up); broadcasts don't have that luxury.

        A socket that is already gone when the FIRST frame goes out means
        not one frame reached the satellite: that raises
        ``AnnounceNotStarted(reason='send_failed')``, which a timer delivery
        puts back to pending for the room's reconnect (or the next boot's
        resume) instead of recording a failure nobody heard. A core
        shutdown lands here: uvicorn closes every satellite socket before
        the teardown, often while a first sentence is synthesizing."""
        tts = get_tts_client()
        # 1.5.0: a timer, an alarm or an announcement in a room with several
        # devices plays from every speaker, on the synced playout. Never
        # while the room is on a call: the satellite in it would get it too.
        self._room_reply = not self._room_has_call() and self._reply_via_room()
        self._room_reply_rate = sr
        try:
            await self._send_reply_frame({
                "type": "response_start",
                "text": text,
                "matched_handler": "intercom",
                "matched_path": "intercom_broadcast",
                "session_id": str(self.session_id) if question and self.session_id else None,
                "online": True,
                "audio_sample_rate": sr,
                **({"room_audio": True} if self._room_reply else {}),
            })
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — any send failure on a dead socket
            raise AnnounceNotStarted(
                f"room {self.room_id}: socket closed before the announcement started: {e}",
                reason="send_failed",
            ) from e
        self._announce_audio_at = time.monotonic()
        for chunk in _iter_chunks(first_pcm):
            await self._send_pcm(chunk)
            self._note_audio_sent(len(chunk), sr)
            self._announce_audio_sec += len(chunk) / (2 * sr)
        for sentence in sentences[1:]:
            try:
                pcm, _sr = _wav_to_pcm(
                    await self._synth_for_announce(tts, sentence, a_engine, a_voice)
                )
            except Exception as e:
                log.warning(
                    "intercom: TTS synth failed mid-stream for room=%s "
                    "sentence=%r: %s",
                    self.room_id, said(sentence[:60]), e,
                )
                # First sentence already streamed — let the
                # already-delivered audio land and stop here.
                break
            for chunk in _iter_chunks(pcm):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), _sr)
                self._announce_audio_sec += len(chunk) / (2 * _sr)
        self._announce_all_sent = True
        room_end = ({"play_end_us": int(self._room_play_end_us)} if self._room_reply else {})
        self._room_reply = False
        end_frame = {
            "type": "response_end",
            "interrupted": False,
            "expect_followup": question,
            **(end_extra or {}),
            **room_end,
        }
        await self._send_reply_frame(end_frame)
        if question:
            # Holds the room's music while the answer may still start.
            self._note_response_end(end_frame)

    def _restart_music_after_announce(self, url: str) -> None:
        """Send the music_start that follows an announcement, without making
        the announcement wait for it.

        Every broadcast — the intercom fan-out, POST /v1/admin/announce,
        sdk.speech.announce, a house-wide timer or reminder — calls
        `announce` room by room, and `send_music_start` can spend up to
        MUSIC_STREAM_READY_TIMEOUT_SEC opening a room's stream first.
        Awaited in `announce`, one room whose stream would not open held up
        the announcement in every room after it by that long. So it runs on
        a task of its own, held in `_ANNOUNCE_MUSIC_RESTARTS`, bounded, and
        anything that goes wrong in it is logged, never raised into a
        caller that has long since returned.

        First it waits while another announcement is on its way to this
        room: an `announce` call queued on the room's lock or still
        synthesizing its first sentence (`_announce_callers`), a drop-in
        prompt holding the lock, or a timer or reminder the delivery is
        still to announce here (`TimerDelivery.announcing_to` — two timers
        due together: the second waits out the first one's playback and a
        settle before it starts). A music_start in between would respawn
        mpg123 for the moment before the next response_start kills it
        again. The one that plays starts a restart of its own, which
        replaces this one; one that gives up without a sound lets this one
        go on. The wait ends at the delivery's own cap on waiting for a
        busy room plus a margin.

        Running after `announce` has returned, it can find the room moved
        on by the time the stream is ready, so it asks last thing before
        the frame (`send_music_start`'s ``still_wanted``). It sends nothing
        when the room was stopped (its resume intent is gone or changed),
        this socket was replaced or closed, or a later announcement here
        started a restart of its own. Another announcement that began while
        the stream was readied is waited for again, as above. And when the
        room is otherwise busy (`music_block`) — a live capture, a turn
        being answered, a question's follow-up window, a call, chat mode — a
        music_start now would spawn mpg123 over the capture (a capture whose
        audio stopped arriving is over: a follow-up nobody answered sends no
        utterance_end), so the start is held for the room instead
        (`hold_music_start`): a turn's own music decision or the call's
        restore supersedes it, and a capture that ends with no turn — the
        follow-up nobody answered — gets the music back.
        """
        app = self.ws.app
        self._announce_music_seq += 1
        seq = self._announce_music_seq

        def current() -> bool:
            return (
                seq == self._announce_music_seq
                and app.state.resumable_music.get(self.room_id) == url
                and app.state.active_sessions.get(self.room_id) is self
            )

        another_announcement_coming = self._announcement_coming

        def still_wanted() -> bool:
            return current() and self.music_block() is None

        bound = settings.music_stream_ready_timeout_sec + _ANNOUNCE_MUSIC_RESTART_MARGIN_SEC

        async def restart() -> None:
            wait_until = time.monotonic() + (
                float(settings.timer_announce_max_wait_sec) + _ANNOUNCE_MUSIC_QUEUE_MARGIN_SEC
            )
            while True:
                while current() and another_announcement_coming():
                    if time.monotonic() >= wait_until:
                        log.warning(
                            "intercom: music restart for room=%s gave up waiting "
                            "for the announcements queued there", self.room_id,
                        )
                        return
                    await asyncio.sleep(_ANNOUNCE_MUSIC_QUEUE_POLL_SEC)
                if not current():
                    return
                busy = self.music_block()
                if busy is not None:
                    # A capture, a turn, a question, a call or a chat has
                    # the room: its start waits for it (see above).
                    self.hold_music_start(url, busy)
                    return
                try:
                    sent = await asyncio.wait_for(
                        send_music_start(
                            app, self, self.room_id, url, still_wanted=still_wanted,
                        ),
                        timeout=bound,
                    )
                except asyncio.TimeoutError:
                    log.warning(
                        "intercom: music restart for room=%s gave up after %.1f s",
                        self.room_id, bound,
                    )
                    return
                except Exception as e:  # noqa: BLE001 — nobody awaits this task
                    log.warning(
                        "intercom: music restart for room=%s failed: %s", self.room_id, e,
                    )
                    return
                if sent or not current():
                    return
                # The room got busy while its stream was readied: another
                # announcement began (waited for as above), or something
                # else that the start is held for (the check above).

        task = asyncio.create_task(restart(), name=f"announce-music-{self.room_id}")
        _ANNOUNCE_MUSIC_RESTARTS.add(task)
        task.add_done_callback(_ANNOUNCE_MUSIC_RESTARTS.discard)

    # ── The reply guarantee ──────────────────────────────────────────
    # A response_start opens a response on this socket; exactly one
    # response_end closes it, on every way out (an exception, a cancel, a
    # voice that fails part-way, a stall). Without it a device's speaker
    # stays "speaking" and, on a phone or a satellite without barge-in,
    # its wake word is ignored.

    def _reply_opened(self) -> None:
        self._reply_closed()
        self._reply_open = True
        try:
            self._reply_owner = asyncio.current_task()
        except RuntimeError:  # no running loop
            self._reply_owner = None
            return
        self._reply_audio_at = time.monotonic()
        self._reply_beat_task = asyncio.create_task(
            self._reply_beat(), name=f"reply-beat:{getattr(self, 'room_id', '?')}")

    def _reply_closed(self) -> None:
        self._reply_open = False
        self._reply_owner = None
        task = getattr(self, "_reply_beat_task", None)
        self._reply_beat_task = None
        if task is not None and task is not asyncio.current_task() and task not in getattr(self, "_giving_up", ()):
            task.cancel()

    async def _send_reply_frame(self, payload: dict[str, Any]) -> None:
        """A response_start or response_end sent straight down the socket
        (the out-of-turn paths, which want a send failure raised)."""
        starting = payload.get("type") == "response_start"
        if starting:
            self._reply_opened()
        else:
            # Closed before the send: a cancel inside it must not send a
            # second end.
            self._reply_closed()
        try:
            await self.ws.send_text(json.dumps(payload))
        except Exception:
            if starting:
                self._reply_closed()
            raise

    async def _end_open_reply(self, why: str) -> None:
        """The response_end of a reply that did not get its own."""
        if not getattr(self, "_reply_open", False):
            return
        log.warning("stream %s: ending a response that was left open (%s)", self.room_id, why)
        self._reply_closed()
        await self._safe_send_text({
            "type": "response_end", "interrupted": True, "expect_followup": False,
        })

    @asynccontextmanager
    async def _reply_scope(self):
        """Around anything that may send a response_start: if this task
        leaves it with the response still open, the response is ended."""
        try:
            yield
        finally:
            if getattr(self, "_reply_open", False) and self._reply_owner is asyncio.current_task():
                # Shielded: a second cancel must not lose the frame.
                await asyncio.shield(self._end_open_reply("the reply stopped part-way"))

    async def _in_reply_scope(self, sending: Any) -> Any:
        async with self._reply_scope():
            return await sending

    async def _give_up_reply(self, owner: asyncio.Task[Any] | None) -> None:
        """An open response whose audio stopped for good (a voice that
        never came back): stop what was making it, which ends it on its way
        out; if that doesn't, end it here."""
        log.warning("stream %s: a response had no audio for %.0f s; giving it up",
                    self.room_id, reply_stall_sec())
        turn = owner is not None and owner is self._response_task
        if owner is not None and (turn or owner is getattr(self, "_announce_task", None)):
            if not turn:
                # An announcement cut short, not a cancel of its caller.
                self._announce_cut = True
            owner.cancel()
            await asyncio.wait({owner}, timeout=ALARM_CANCEL_WAIT_SEC)
        if self._reply_owner is owner:
            await self._end_open_reply("no audio for too long")
        if turn:
            await self._resume_music_after_failed_turn(None)

    async def _reply_beat(self) -> None:
        """While a response is open: tell the device it is still coming,
        and end it here if its audio has stopped for good."""
        owner = self._reply_owner
        while getattr(self, "_reply_open", False) and self._reply_owner is owner:
            await asyncio.sleep(REPLY_BEAT_SEC)
            if not self._reply_open or self._reply_owner is not owner:
                return
            # A line said from a task of its own (a plugin's interim) is
            # still the running turn's reply.
            turn = self._response_task
            if owner is not None and owner.done() and (turn is None or turn.done()):
                await self._end_open_reply("its task is over")
                return
            if time.monotonic() - self._reply_audio_at >= reply_stall_sec():
                self._giving_up.add(asyncio.current_task())
                try:
                    await self._give_up_reply(owner)
                finally:
                    self._giving_up.discard(asyncio.current_task())
                return
            try:
                await self.ws.send_text(json.dumps({"type": "reply_beat"}))
            except Exception:  # noqa: BLE001 — a dead socket ends the session
                return

    def _note_close(self, close_code: int | None) -> None:
        """Keep when and why this socket closed (link_history). Never
        raises: the teardown after it (the turn's cancel) must run."""
        try:
            link_history.note_close(
                self.ws.app, self.satellite_id, close_code,
                replaced=room_devices.registry(self.ws.app).satellites.get(
                    self.satellite_id) not in (self, None),
                connected_since=self._connected_at,
                version=getattr(self, "_said_version", None),
                family=link_history.address_family(self.ws),
                verified=self.token_authenticated)
        except Exception as e:  # noqa: BLE001
            log.warning("ws %s: the close was not recorded: %s",
                        self.satellite_id, type(e).__name__)

    async def _ack_problems(self, ids: list[int]) -> None:
        """The satellite's own problems the house now has: it may delete
        them."""
        await self._safe_send_text({"type": "problem_ack", "ids": ids})

    def _note_error(self, payload: dict[str, Any]) -> None:
        """Keep an `error` this device is being sent (link_history), so a
        red ring can be explained later. Its code only, never its text."""
        hint, self._error_why = getattr(self, "_error_why", None), None
        ready = bool(getattr(self, "_ready_sent", False))
        try:
            link_history.record(
                self.ws.app, self.satellite_id, kind="error",
                reason=link_history.error_code(payload, hint),
                after_ready=ready and bool(getattr(self, "token_authenticated", False)),
                connected_since=self._connected_at if ready else None,
                version=getattr(self, "_said_version", None) if ready else None,
                family=link_history.address_family(self.ws))
        except Exception as e:  # noqa: BLE001 — never stops the frame
            log.debug("link history: error not noted: %s", type(e).__name__)

    async def _safe_send_text(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "error":
            if not (getattr(self, "_ready_sent", False)
                    and getattr(self, "token_authenticated", False)):
                # Judged against the names the house has now.
                await link_history.refresh_for(
                    getattr(self.ws, "app", None), getattr(self, "satellite_id", ""))
            self._note_error(payload)
        # Remember the reply we're about to speak, so a barge-triggered
        # capture can be tested against it (see `self_echo_filter`). Hooked
        # here rather than at each call site because every response_start on
        # the command path goes through this helper, and a missed site would
        # silently disarm the guard for that path.
        if payload.get("type") == "response_start":
            # 1.5.0: in a room with several devices the answer plays on
            # the synced playout, and this socket carries no PCM for it.
            self._room_reply = self._reply_via_room()
            if self._room_reply:
                payload = {**payload, "room_audio": True}
                self._room_reply_rate = int(payload.get("audio_sample_rate") or 16_000)
        if payload.get("type") == "response_end" and self._room_reply:
            payload = {**payload, "play_end_us": int(self._room_play_end_us)}
            self._room_reply = False
        if payload.get("type") == "response_start":
            self._last_spoken_text = str(payload.get("text") or "")
            # The turn's first reply frame: its reply guard is done.
            self._reply_started()
        if payload.get("type") in ("music_start", "music_stop"):
            # Whatever music this room gets now supersedes a start held for
            # it (`hold_music_start`) — dropped BEFORE the send, so the held
            # one cannot go out behind this frame.
            self._drop_music_hold()
            if payload.get("type") == "music_stop":
                # No music is meant to play here now: a silence reported
                # before is moot (`satellite_music_silent`).
                note_satellite_music_silent(self.ws.app, self.room_id, False)
                self.plain_music_url = None
                # The room's music on the synced playout stops on every
                # speaker at one time (domovoi/room_sound.py).
                room_sound.stop_music(self.ws.app, self.room_id)
            # The music changed: every room display looks again (a group's
            # other rooms show it too).
            room_display.poke_all(self.ws.app)
        if payload.get("type") == "response_start":
            self._reply_opened()
        elif payload.get("type") == "response_end":
            self._reply_closed()
        try:
            await self.ws.send_text(json.dumps(payload))
        except Exception:
            # Connection may be gone; nothing useful to do.
            pass
        if payload.get("type") == "response_end":
            self._note_response_end(payload)
            if (
                self.dropin_peer is not None
                # Talked over: the satellite released its wait itself (an
                # interrupted end is never deferred). A capture open now:
                # an extra response_start would count as one from before it
                # and end that capture's own wait early (its `_turn_mark`).
                and not payload.get("interrupted")
                and not self.utterance_active
            ):
                await self._release_reply_wait_in_call()

    def _needs_reply_release(self) -> bool:
        """Whether this device is the Python satellite (a Pi, a spare Linux
        or Windows PC), whose wait for a reply's end a call never releases
        (`_release_reply_wait_in_call`). A Pi's hello names no board; a
        spare PC's says ``linux_pc`` / ``windows_pc``. A phone in room mode
        (``android_room``, ``ios_room``) must NOT get the silent response:
        its response_start resets the speaker and flushes the reply still
        queued there, and it needs none (its wait ends on the response_end
        while in a call). Any other board is not known to need it, so it
        isn't sent."""
        return self.board in PY_SATELLITE_BOARDS

    def _quiet_capture_over_sec(self) -> float:
        """How long a capture's audio must have stopped, in a call, before
        audio arriving again is taken as the call's and the capture as
        over (`_on_audio`). A phone in room mode cancels a command with no
        utterance_end (muted mid-capture), so for it the freshness gap
        itself (ANNOUNCE_CAPTURE_FRESH_SEC) is enough. The Python satellite
        always ends a capture with utterance_end (or noisy_capture), so a
        gap there is the link, not the end — a Wi-Fi hiccup in the middle
        of "hang up" — and only a much longer one
        (QUIET_CAPTURE_OVER_SEC) is taken as the capture being gone."""
        if self.board in ROOM_PHONE_BOARDS:
            return ANNOUNCE_CAPTURE_FRESH_SEC
        return QUIET_CAPTURE_OVER_SEC

    def holds_call_audio(self, now: float | None = None) -> bool:
        """Whether the other room's call audio must not go to this room's
        speaker right now: a command capture is live (the other room's
        voice would land in its transcript and voice ID), or a turn of this
        room's is being answered — its reply, and the silent response after
        it (`_release_reply_wait_in_call`), go out with nothing of the call
        between them: a relay frame between the silent start and end makes
        a Pi's end wait for a drain the call never allows. Uses the capture
        freshness check (`_capturing`), so a capture that ended with no
        utterance_end (a phone muted mid-command) holds nothing."""
        if now is None:
            now = time.monotonic()
        # A capture a call dropped holds nothing back: only this room's own
        # side of it is thrown away.
        capturing = self._capturing(now) and not (
            self._dup_capture and self._dup_until != math.inf)
        if self._releasing_reply or capturing or now < self._call_alarm_until:
            return True
        task = self._response_task
        return task is not None and not task.done()

    async def _release_reply_wait_in_call(self) -> None:
        """A reply just ended in a room that is in a drop-in: let its
        satellite stop waiting for it.

        A satellite holds its mic thread until a reply has drained out of
        the speaker (`response_end` with audio defers `response_done` to the
        moment its output stream closes), and during a call the output
        stream never closes: the call keeps it open for the other room's
        audio. So after a command said in a call ("stop", "what time is
        it") the mic thread waited for the whole rest of the call — it sent
        the room nothing and heard no wake word, so a spoken "hang up" could
        not end the call either. A second, silent response — a start with
        no audio, at the call's own 16 kHz, then its end — is released at
        once by the satellite (an end with no audio since its start is never
        deferred), and leaves the speaker at the call's rate for the relay
        that follows. The reply's own audio still plays out: it is already
        queued. No call audio may come between the two frames
        (`holds_call_audio`): a frame there counts as the silent response's
        audio and defers its end too. Sent straight down the socket, not
        through ``_safe_send_text``, so it is never taken for a spoken reply
        (the echo filter, the reply guard, the response bookkeeping). Only
        to the Python satellite (`_needs_reply_release`)."""
        if not self._needs_reply_release():
            return
        self._releasing_reply = True
        try:
            for frame in (
                {
                    "type": "response_start",
                    "text": "",
                    "matched_handler": "dropin",
                    "matched_path": "system",
                    "online": True,
                    "audio_sample_rate": PCM_INPUT_SAMPLE_RATE,
                },
                {"type": "response_end", "interrupted": False, "expect_followup": False},
            ):
                try:
                    await self._send_reply_frame(frame)
                except Exception:
                    return
        finally:
            self._releasing_reply = False

    async def notify_sounds_changed(self) -> None:
        """Tell this satellite its sound clips changed (greetings edited +
        re-rendered) so it re-syncs them from the core without
        waiting for a reconnect. Not to a device whose hello declared
        `supports` without "sounds": it keeps no clip cache to re-sync."""
        if not self.abilities.allows("sounds"):
            return
        frame: dict[str, Any] = {"type": "sounds_changed"}
        if not self.abilities.allows("voice"):
            # Whose clips to mirror, for a device whose voice the server
            # keeps (domovoi/room_voice.py; None: the server's own voice).
            frame["room_voice"] = await self._registered_voice(
                self.ws.app.state.satellite_voice.get(self.room_id)
            )
        await self._safe_send_text(frame)

    # ── Wake-word clip recording / model push (Feature 5) ─────────────────

    async def _save_wake_clip(self, pcm: bytes) -> None:
        """Persist one captured positive clip for the in-progress wake-word
        recording and bump its ``clip_count``.

        Writes ``<wake_clips_dir>/<slug>/clip_NNN.wav`` (16 kHz mono int16,
        the trainer's expected positive-set format) and notifies the
        dashboard's realtime channel so the live clip-count ticks up. Never
        runs STT / route — the caller (the utterance_end branch) already
        decided this audio is training data, not a command. Best-effort: a
        write or DB error is logged and swallowed so a single bad clip
        doesn't kill the recording session."""
        state = self.wake_recording
        if state is None:
            return
        if len(pcm) < _MIN_WAKE_CLIP_BYTES:
            # A fluke empty/near-empty utterance — don't write a junk positive
            # or bump the count; the Pi has its own per-clip guard too.
            log.info(
                "wake recording: dropped a near-empty clip (%d bytes) for slug=%s",
                len(pcm), state.slug,
            )
            return
        from domovoi import wake_clip_quality as _wq

        slug_dir = Path(settings.wake_clips_dir) / state.slug
        # A take APPENDS to the clips already there (any room, any earlier
        # take): numbered after the highest one, never over an existing file.
        if state.next_index <= 0:
            state.next_index = await asyncio.to_thread(_wq.next_clip_number, slug_dir)
        n = state.next_index
        while (slug_dir / f"clip_{n:03d}.wav").exists():
            n += 1
        clip_path = slug_dir / f"clip_{n:03d}.wav"
        try:
            await asyncio.to_thread(_write_wav_clip, clip_path, pcm)
        except OSError as e:
            log.warning(
                "wake recording: writing clip for slug=%s failed: %s",
                state.slug, e,
            )
            return
        state.next_index = n + 1
        state.clips_written += 1
        origin = {
            "room": self.room_id,
            "take_started_at": state.take_started_at,
            "recorded_at": _utc_iso(),
        }
        # Score quality + write an auto-trimmed (end-aligned) audit copy for the
        # just-recorded clip, so the dashboard shows its acoustics the moment it
        # lands. Best-effort — an analysis hiccup must never drop a good clip or
        # break the count; the web list backfills any clip missing a sidecar.
        try:
            await asyncio.to_thread(_wq.ensure_analysis, clip_path, origin=origin)
        except Exception as e:
            log.warning(
                "wake recording: analysis failed for %s: %s", clip_path.name, e
            )
        try:
            from domovoi.db.repositories import WakeWordsRepository

            async with session_scope() as s:
                await WakeWordsRepository(s).bump_clip_count(state.wake_word_id)
                # Tell the dashboard's LISTEN task the clip count moved (the
                # Wake Words tab shows a live clip count vs the minimum). Same
                # session as the bump so the post-COMMIT delivery is consistent.
                await s.execute(
                    text("SELECT pg_notify('wake_words_changed', :p)"),
                    {"p": str(state.wake_word_id)},
                )
        except Exception as e:
            log.warning(
                "wake recording: bump_clip_count for id=%s failed: %s",
                state.wake_word_id, e,
            )
        log.info(
            "wake recording: saved %s (%d/%d this take) for slug=%s room=%s",
            clip_path.name, state.clips_written, state.target_count, state.slug, self.room_id,
        )

    async def start_wake_recording(
        self, *, wake_word_id: int, slug: str, clip_seconds: float, target_count: int,
        take_started_at: str | None = None,
    ) -> None:
        """Begin collecting positive training clips from this satellite
        (dashboard "Record on <room>"). Arms the server-side recording state
        and tells the Pi to enter its clip-capture loop. Raw send so a dead
        socket propagates to the admin caller. :class:`NotDeclared`, with
        nothing armed or sent, for a device that didn't declare "wake_clips"."""
        self._require("wake_clips", "start_wake_recording")
        self._alarm_over_recording_at = 0.0
        self.wake_recording = WakeRecordingState(
            wake_word_id=wake_word_id,
            slug=slug,
            clip_seconds=clip_seconds,
            target_count=target_count,
            take_started_at=take_started_at or _utc_iso(),
        )
        await self.ws.send_text(
            json.dumps(
                {
                    "type": "start_wake_recording",
                    "wake_word_id": wake_word_id,
                    "slug": slug,
                    "clip_seconds": clip_seconds,
                    "target_count": target_count,
                }
            )
        )

    async def stop_wake_recording(self) -> None:
        """Stop an in-progress wake-word recording and tell the Pi to leave
        its clip-capture loop (and resume the normal wake loop). Idempotent —
        clears the state whether or not one was active. Raw send so a dead
        socket propagates to the admin caller. A device that didn't declare
        "wake_clips" was never recording: the state clears, nothing is sent."""
        self.wake_recording = None
        if not self.abilities.allows("wake_clips"):
            return
        await self.ws.send_text(json.dumps({"type": "stop_wake_recording"}))

    async def request_set_wake_word(self, *, slug: str, threshold: float | None = None,
                                    words: list[dict[str, Any]] | None = None) -> None:
        """Push a trained wake model to this satellite: the Pi writes ``slug``
        to its wake sidecar, syncs the model from /v1/wake-models, and
        self-restarts to load it. ``slug`` is the load-bearing identifier —
        the served ``<slug>.onnx`` stem, the Pi's effective wake word, and the
        openWakeWord prediction-dict key all equal it. ``threshold`` carries the
        registry's per-word detection threshold, which the satellite writes into
        its ``[wake] threshold`` (the room's Wake sensitivity setting; None →
        the setting stays as it is).
        ``words`` (1.4.0): the room's whole list, ``[{"slug", "threshold"}]``
        with ``slug`` first. Sent as ``words`` only to a device whose hello
        said how many it can run (``wake_words_max``), and never more than
        that; any other device gets ``slug`` alone, as before.
        Raw send so a dead socket propagates to the admin caller.
        :class:`NotDeclared` for a device that didn't declare "wake_models"."""
        self._require("wake_models", "set_wake_word")
        frame: dict[str, Any] = {"type": "set_wake_word", "slug": slug}
        if threshold is not None:
            frame["threshold"] = threshold
        declared = getattr(self, "wake_max", None)
        if words and declared is not None and words[0].get("slug") == slug:
            frame["words"] = [
                {"slug": w["slug"], **({"threshold": w["threshold"]}
                                       if w.get("threshold") is not None else {})}
                for w in wake_default.words_for_device(words, declared)
            ]
        await self.ws.send_text(json.dumps(frame))

    async def notify_wake_models_changed(self) -> None:
        """Tell this satellite the served wake models changed so it re-syncs
        its ~/.domovoi/wake_models cache from /v1/wake-models without waiting
        for a reconnect. Safe-send — a transient miss is recoverable on the
        next sync. Skipped for a device that didn't declare "wake_models"."""
        if not self.abilities.allows("wake_models"):
            return
        await self._safe_send_text({"type": "wake_models_changed"})

    async def request_restart(self) -> None:
        """Ask this satellite to restart its own service to apply a config
        change that needs a fresh process. The Pi drains TTS playback then
        runs a sudo'ed `systemctl --no-block restart` (see the self-restart
        sudoers entry in satellite/PROVISIONING.md). Raises on a dead
        socket so the caller can report the failure, and
        :class:`NotDeclared` for a device that didn't declare "restart"."""
        self._require("restart", "restart")
        await self.ws.send_text(json.dumps({"type": "restart"}))

    async def set_output_volume(self, level: int) -> None:
        """Set this satellite's master output volume (0-100). Sends the same
        ``set_volume`` frame MusicHandler's voice path uses; the Pi drives its
        hardware mixer (scaling BOTH TTS and music) and re-reports via
        ``volume_status``. We also optimistically update the cached level so
        the dashboard reflects the change immediately, before the Pi's echo
        arrives. Raises on a dead socket so the admin endpoint can report it."""
        clamped = max(0, min(100, int(level)))
        await self.ws.send_text(json.dumps({"type": "set_volume", "level": clamped}))
        self.ws.app.state.satellite_volume[self.satellite_id] = clamped

    async def set_display(self, action: str) -> None:
        """Drive a video satellite's screen: "on" / "off" switch the panel's
        power, "restart_kiosk" bounces the kiosk browser service. The Pi
        applies and re-reports via ``display_status``; for on/off we also
        optimistically update the cached state so the dashboard toggle
        reflects immediately. Raises on a dead socket so the admin endpoint
        can report it. The admin endpoint refuses non-video rooms before
        this is ever reached, and a device that didn't declare "display"
        (:class:`NotDeclared`)."""
        self._require("display", "set_display")
        await self.ws.send_text(
            json.dumps({"type": "set_display", "action": action})
        )
        if action in ("on", "off"):
            cached = dict(
                self.ws.app.state.satellite_display.get(self.satellite_id) or {}
            )
            cached["on"] = action == "on"
            self.ws.app.state.satellite_display[self.satellite_id] = cached

    async def request_upgrade(
        self, *, expected_sha: str, reconnect_timeout: int
    ) -> None:
        """Ask this satellite to sync its code from the core and
        self-restart. Carries only PATHS (not absolute URLs) — the Pi derives
        the HTTP base from its own live WS URL, exactly as the sound sync does.
        `expected_sha` is a version label the Pi records on success;
        integrity is the per-file manifest sha256, not this SHA. Raises on a
        dead socket so the admin endpoint reports the failure, and
        :class:`NotDeclared` for a device that didn't declare "code_sync".

        A device that declared "code_sync" but not "plugin_payloads" is told
        ``"plugin_payloads": false``: sync the code, apply no plugin
        payload (they run as root on a Pi). A Pi's frame is unchanged."""
        self._require("code_sync", "upgrade")
        frame: dict[str, Any] = {
            "type": "upgrade",
            "expected_sha": expected_sha,
            "manifest_path": "/v1/satellite-code/manifest",
            "files_base": "/v1/satellite-code",
            "reconnect_timeout_sec": reconnect_timeout,
        }
        if not self.abilities.allows("plugin_payloads"):
            frame["plugin_payloads"] = False
        await self.ws.send_text(json.dumps(frame))

    def _on_logs_chunk(self, ctrl: dict[str, Any]) -> None:
        """Reassemble one `logs_chunk` frame into its pending request.

        A gap or a repeat in the sequence FAILS the request rather than
        stitching the pieces anyway: a log whose ordering you can't trust
        is worse than an error, because it reads as evidence.
        """
        rid = str(ctrl.get("request_id") or "")
        pending = self._log_requests.get(rid)
        if pending is None or pending.future.done():
            # A late chunk from a pull that already timed out, or one
            # addressed to a session we replaced. Nothing to do with it.
            return
        seq = ctrl.get("seq")
        if seq != pending.next_seq:
            pending.future.set_exception(RuntimeError(
                f"satellite sent log chunk {seq!r}, expected {pending.next_seq}"
            ))
            return
        pending.next_seq += 1
        if not pending.accept(str(ctrl.get("data") or "")):
            log.warning(
                "log pull from room=%s abandoned: over the %d-character cap",
                self.room_id, pending.max_chars,
            )
            return
        if ctrl.get("final"):
            stats = ctrl.get("stats")
            pending.future.set_result({
                "text": "".join(pending.chunks),
                "stats": stats if isinstance(stats, dict) else {},
                "chunks": pending.next_seq,
            })

    async def request_logs(
        self, *, max_bytes: int, timeout: float = 60.0
    ) -> dict[str, Any]:
        """Pull this satellite's recent log output over the live WS.

        The Pi keeps its own log in a RAM ring (`satellite/log_buffer.py`)
        and answers with a numbered series of `logs_chunk` frames, which
        this reassembles. Raises on a dead socket, `TimeoutError` if the
        satellite goes quiet mid-transfer, so the admin endpoint can tell
        the difference between "offline" and "stopped answering" — and
        (ADD-2) if the answer comes to more than ``max_bytes`` allows for,
        rather than letting the reassembly buffer follow whatever the
        session decides to send. :class:`NotDeclared` for a device that
        didn't declare "logs".
        """
        self._require("logs", "get_logs")
        request_id = secrets.token_hex(8)
        cap = max(
            LOG_REASSEMBLY_FLOOR, int(int(max_bytes) * LOG_REASSEMBLY_SLACK)
        )
        pending = _LogRequest(
            future=asyncio.get_running_loop().create_future(), max_chars=cap
        )
        self._log_requests[request_id] = pending
        try:
            await self.ws.send_text(json.dumps({
                "type": "get_logs",
                "request_id": request_id,
                "max_bytes": int(max_bytes),
            }))
            return await asyncio.wait_for(pending.future, timeout)
        finally:
            self._log_requests.pop(request_id, None)

    async def send_support(self, frame: dict[str, Any]) -> None:
        """Send one ``support_*`` frame (domovoi/support_sessions.py).
        :class:`NotDeclared` (nothing sent) for a device whose hello didn't
        declare ``support_shell``: never assumed, not even for a Pi."""
        self._require("support_shell", str(frame.get("type")))
        await self.ws.send_text(json.dumps(frame))

    async def request_diagnostic(
        self, probe: str, *, timeout: float = satellite_diagnostics.PROBE_TIMEOUT_S
    ) -> dict[str, Any]:
        """Run one read-only probe on this satellite: send ``diag_request``
        with the probe NAME and wait for its cleaned ``diag_result``.
        ``ValueError`` (nothing sent) for a name not in the allowlist,
        :class:`NotDeclared` for a device that didn't declare
        "diagnostics", ``TimeoutError`` when it doesn't answer."""
        if probe not in satellite_diagnostics.PROBES:
            raise ValueError(f"unknown probe {probe!r}")
        self._require("diagnostics", "diag_request")
        if probe in satellite_diagnostics.PROBE_ABILITY:
            self._require(satellite_diagnostics.PROBE_ABILITY[probe], f"diag_request {probe}")
        fut = self._diag_requests.get(probe)
        if fut is None or fut.done():
            fut = asyncio.get_running_loop().create_future()
            self._diag_requests[probe] = fut
            try:
                await self.ws.send_text(json.dumps({"type": "diag_request", "probe": probe}))
            except Exception:
                self._diag_requests.pop(probe, None)
                raise
        try:
            raw = await asyncio.wait_for(asyncio.shield(fut), timeout)
            return await satellite_diagnostics.clean_result_off_loop(probe, raw)
        except (TimeoutError, asyncio.TimeoutError):
            # Give up on it for everyone waiting, so the next ask sends a
            # fresh request instead of waiting on this one forever.
            if not fut.done():
                fut.set_exception(TimeoutError(f"no answer to probe {probe!r}"))
                fut.exception()  # retrieved: no "never retrieved" warning
            raise
        finally:
            if fut.done() and self._diag_requests.get(probe) is fut:
                self._diag_requests.pop(probe, None)

    async def send_config(self, changes: dict[str, Any]) -> None:
        """Push web-edited config ({"section.key": value}) to this
        satellite. The Pi merges it into config.toml (preserving comments),
        validates it parses + backs up the old file, then self-restarts to
        apply. Raises on a dead socket so the caller can report it, and
        :class:`NotDeclared` (nothing sent) when any key needs an ability
        the device didn't declare ("config", or its section's own)."""
        self._require("config", "set_config")
        for key in changes:
            if not self.abilities.allows_config_key(key):
                section = key.split(".", 1)[0]
                raise NotDeclared(
                    self.room_id,
                    satellite_abilities.CONFIG_SECTION_ABILITY.get(section, "config"),
                    f"set_config {key}",
                )
        await self.ws.send_text(
            json.dumps({"type": "set_config", "changes": changes})
        )

    async def send_mic_dsp(self, preset: str) -> None:
        """Ask this XVF3800 to apply DSP preset ``preset`` (a name the
        caller checked against domovoi/mic_dsp.PRESETS; the satellite
        checks it again against its own table). :class:`NotDeclared`
        (nothing sent) for a device that didn't declare "mic_dsp"."""
        self._require("mic_dsp", "set_mic_dsp")
        await self.ws.send_text(json.dumps({"type": "set_mic_dsp", "preset": preset}))

    async def send_mic_dsp_mark(self, text: str) -> None:
        """Stamp a test marker into this satellite's log (already cleaned
        by domovoi/mic_dsp.clean_mark). :class:`NotDeclared` as above."""
        self._require("mic_dsp", "mic_dsp_mark")
        await self.ws.send_text(json.dumps({"type": "mic_dsp_mark", "text": text}))

    # ── Two-way drop-in (Feature 4) ──────────────────────────────────────

    def _throw_capture_away(self) -> None:
        """The live capture ends here and is never answered or kept (early
        speech recognition may have decoded its start in memory); a turn it
        owned stops capturing (wake_claims)."""
        self.utterance_active = False
        self.audio_buf.clear()
        self.dropped_overflow = False
        self._utterance_trigger = None
        self._utterance_in_call = False
        self._discard_speculation()
        self._commit_on = False
        self._spec_on = False
        self._pause_detector = None
        self._clock = None
        self._fastlane = fast_lane.close(self._fastlane)
        wake_claims.arbiter(self.ws.app).capture_over(self)

    async def _bring_music_back(self) -> None:
        await self._resume_music_after_failed_turn(None)
        if self.room_id not in (getattr(self.ws.app.state, "resumable_music", None) or {}):
            room_sound.unduck(self.ws.app, self.room_id)

    async def _bring_music_back_later(self) -> None:
        """Another device is busy: wait for its turn to be over, however it
        ends (a linked room's, a disconnect, never), then bring back what the
        given-up wake paused. A reply made in this room decides the music
        itself."""
        deadline = time.monotonic() + MUSIC_WAIT_MAX_SEC
        while time.monotonic() < deadline and (
            self._room_turn_active() or self._capturing(time.monotonic())
        ):
            # A reply made in this room, by any device, decides the music.
            task = self._response_task
            if self._room_reply_running() or (task is not None and not task.done()):
                return
            await asyncio.sleep(MUSIC_WAIT_POLL_SEC)
        # This device's own next command is never played over.
        if self.dropin_peer is None and not self._capturing(time.monotonic()):
            await self._bring_music_back()

    def _room_others(self) -> list[Any]:
        state = self.ws.app.state
        live = getattr(state, "active_satellites", None) or {}
        speaker = (getattr(state, "active_sessions", None) or {}).get(self.room_id)
        return [s for s in (speaker, *live.values())
                if s is not None and s is not self and getattr(s, "room_id", None) == self.room_id]

    def _room_reply_running(self) -> bool:
        return any(
            (task := getattr(s, "_response_task", None)) is not None and not task.done()
            for s in self._room_others())

    def _room_turn_active(self) -> bool:
        """Another device of this room is capturing or being answered."""
        now = time.monotonic()
        if self._room_reply_running():
            return True
        for sess in self._room_others():
            capturing = getattr(sess, "_capturing", None)
            if capturing is not None and not getattr(sess, "_dup_capture", False) and capturing(now):
                return True
        turn = wake_claims.arbiter(self.ws.app).turn_of(self.room_id)
        return turn is not None and turn.capturing

    async def _on_device_muted(self) -> None:
        """The device says it was muted: chat mode, a follow-up window and a
        wake-word recording end here too, so a satellite not yet upgraded
        is told to stop, and nothing it streams without a new wake word is
        used. A parked question stays (answering it takes a wake word)."""
        self._mute_heard = True
        # A device that sends mic_state says it itself: this frame may be a
        # late one, sent after it was already unmuted again.
        if not mic_state.declares(self):
            await mic_state.heard(self, True)
        self._chat_muted_out = True
        self._followup_hold_until = 0.0
        if self.wake_recording is not None:
            try:
                await self.stop_wake_recording()
            except Exception as e:  # noqa: BLE001 — the socket may be gone
                log.warning("wake recording: stopping at a mute failed: %s", e)
        if self.conversational_mode:
            await self._clear_chat_mode()
            await self.send_chat_end(reason="muted")

    async def _on_capture_cancel(self, ctrl: dict[str, Any], *, in_call: bool = False) -> None:
        """`capture_cancel`: the device stopped a capture it owns (muted, or
        something else took its microphone) and sends no `utterance_end`.
        `utt` names the capture it had started, `claim` the turn it owns;
        either may be alone. Only this device's own is touched, and nothing
        is answered: it has already gone back to listening."""
        utt = ctrl.get("utt")
        claim = wake_claims.clean_claim_id(ctrl.get("claim"))
        self._tail_until = 0.0
        ended = False
        # Muted mid-command: the turn passes to another device that heard
        # the same wake. Before the capture is thrown away, which lets the
        # other streams go.
        live = utt is not None and self.utterance_active and utt == self._utt_id
        if (
            ctrl.get("reason") == "muted" and self.dropin_peer is None and not in_call
            and not self._dup_capture
            and (live and self._utterance_trigger in ("wake_word", "barge_in")
                 or utt is None and claim is not None)
        ):
            trigger = self._utterance_trigger or "wake_word"
            handover = wake_claims.arbiter(self.ws.app).hand_off(
                self, claim=None if live else claim)
            if handover is not None:
                if live:
                    self._throw_capture_away()
                self._wake_ack_over()
                self._pass_turn(handover, trigger)
                return
        if utt is None and claim is None:
            # A wake given up before its capture, in a room with no claim:
            # only what it paused comes back.
            task = self._response_task
            ended = not self.utterance_active and (task is None or task.done())
        elif utt is not None and self.utterance_active and utt == self._utt_id:
            if self._dup_capture:
                self._dup_capture = False
                self.utterance_active = False
                self.audio_buf.clear()
                return
            self._throw_capture_away()
            ended = True
        elif utt is None:
            arb = wake_claims.arbiter(self.ws.app)
            ended = arb.capture_over(self, claim=claim)
            if not ended and ctrl.get("reason") == "muted":
                # Muted after it streamed quietly for this claim.
                arb.mute_stream(self, claim)
        if not ended:
            return  # stale, or already over
        log.info("stream %s: capture cancelled by the device", self.room_id)
        self._wake_ack_over()
        if self.dropin_peer is None:
            await self._music_after_given_up_turn()

    async def _music_after_given_up_turn(self) -> None:
        """A turn nobody will answer: what its wake paused comes back, once
        no other device is busy."""
        if self._room_turn_active():
            task = asyncio.create_task(self._bring_music_back_later(),
                                       name=f"music-wait:{self.room_id}")
            _MUSIC_WAITS.add(task)
            task.add_done_callback(_MUSIC_WAITS.discard)
        else:
            await self._bring_music_back()

    def _pass_turn(self, handover: "wake_claims.Handover", trigger: str) -> None:
        """This device was muted mid-command and another one is hearing it
        (wake_claims.hand_off): the turn is answered from that stream alone,
        by this session, so it stays this device's turn in this room."""
        if self._response_task and not self._response_task.done():
            self._response_task.cancel()
        self._response_task = asyncio.create_task(
            self._process_utterance(
                b"", handover=handover, trigger=trigger,
                received_at=time.perf_counter(),
                # The other mic may have heard this device's greeting.
                greeting_played=True,
                capture_meta=command_captures.capture_meta({}, in_call=False),
                wake_score=self._wake_score, wake_word=self._wake_fired,
                # Counted as answered when it passed on; taken back like any
                # turn that turns out to need none.
                arbiter_turn=handover.turn.id,
            )
        )
        said_before = self._audio_sent_sec
        self._turn_acted = False

        def over(task: asyncio.Task, h: "wake_claims.Handover" = handover) -> None:
            h.close()
            # Cancelled before it did or said anything (a call took the
            # device, a new wake): never answered, so it no longer counts as
            # answered. Once routed it still counts, or a late start would
            # run the command again. The turn catches its own cancel, hence
            # `cancelling()`.
            if ((task.cancelled() or task.cancelling()) and not self._turn_acted
                    and self._audio_sent_sec == said_before):
                self._turn_discarded(h.turn.id)

        self._response_task.add_done_callback(over)
        # Until its audio has arrived, it is a command still being said.
        self._passed_task = self._response_task

    def _drop_for_call(self) -> list[dict[str, Any]]:
        """A call has just paired this device: what was being said before
        it is never answered into it, nor relayed. Works for every client,
        also one that can't cancel. Returns the frames to send it. A command
        said during the call comes later and is untouched."""
        stop: list[dict[str, Any]] = []
        self._call_opening = True
        passed = self._passed_task
        if passed is not None and not passed.done():
            passed.cancel()  # a command another device is still hearing
        arb = wake_claims.arbiter(self.ws.app)
        trigger = self._utterance_trigger
        now = time.monotonic()
        if self.utterance_active and not self._dup_capture and trigger not in ("followup", "wake_clip"):
            utt = self._utt_id
            # One that went quiet without its end (muted on an older app) is
            # over: swallowing "the rest" would swallow the whole call.
            live = now - self._last_audio_at < self._quiet_capture_over_sec()
            self._throw_capture_away()
            if live:
                # Swallowed until its `utterance_end`, a quiet gap or the
                # longest a capture runs: the rest of the sentence is not for
                # the far end either.
                self.utterance_active = True
                self._dup_capture = True
                self._dup_until = now + CALL_DROPPED_CAPTURE_SEC
            elif utt is not None:
                # A stall, perhaps: the device is told to stop, so its
                # `utterance_end` is answered, and what was still on the way
                # is not the call's.
                self._dropped_followup_utt = utt
                self._tail_until = None
            if self._capture_control and utt is not None:
                stop.append({"type": "end_capture", "utt": utt})
        elif not self.utterance_active:
            # A wake claimed, its capture not yet started (the chime).
            self._call_dropped_claim = arb.owned_claim(self)
            arb.capture_over(self)
        if arb.discard_live_stream(self):
            self._call_swallow_until = time.monotonic() + CALL_DROPPED_STREAM_SEC
        return stop

    async def _drop_followup_capture(self, utt: Any, *, why: str) -> None:
        """Let go of a follow-up capture during a drop-in: nothing of it is
        kept or answered, and the room's audio goes back to the relay.

        A follow-up capture (the satellite listening for the answer to a
        question, no wake word) can't share the room's microphone with a
        call: while it is open `_on_audio` buffers the mic for the turn
        instead of relaying it, and one nobody answers ends on the
        satellite with no utterance_end at all, so it would never close. A
        satellite that honours `end_capture` is told to stop listening;
        its utterance_end then lands as a stray (`utterance_active` is
        already False). An older one keeps capturing until its own
        timeout, and those frames go to the call, which is where the
        room's microphone belongs now."""
        self._throw_capture_away()
        log.info("stream %s: follow-up capture dropped: %s", self.room_id, why)
        # Its utterance_end, if one comes, is answered with an empty reply
        # (`_release_reply_wait_in_call`), so the satellite isn't left
        # waiting for an answer that is never coming.
        self._dropped_followup_utt = utt if utt is not None else "?"
        if self._capture_control and utt is not None:
            await self._safe_send_text({"type": "end_capture", "utt": utt})

    async def _begin_dropin(
        self, peer: "StreamSession", *, rooms: tuple[tuple[Any, str], ...] = (),
        still_wanted: Callable[[], bool] | None = None,
        voice_from: str | None = None,
    ) -> str | None:
        """Pair this session (initiator) with ``peer`` (target) for a live
        call. Sets the bidirectional ``dropin_peer`` link + the
        ``app.state.active_dropins`` map under ``dropin_lock``, records the
        ``dropin_calls`` audit row, suppresses music on both Pis (the single
        ALSA card can't carry music + call audio at once), sends each a
        ``dropin_start`` frame (forcing the 16 kHz inbound rate so relay
        audio isn't chipmunked), and arms the silence-timeout watchdog.

        Refused under the lock if either side is already paired, or either
        ROOM already has a live call (a room may hold several satellites):
        one call per room, so no call is left without its row and hang-up.
        ``rooms`` are (session, room id) pairs the caller checked (kids'
        room, ask first, the room that said yes): a session moved since
        then is refused too.

        The call's log row is written first: with no row there is no call,
        and the answer is ``log_unavailable``. Then the kids'-room rules
        are read again, right before pairing
        (``kids_room.pairing_refusal``); returns that refusal's code, else
        None (``voice_from``: see there). ``still_wanted`` is asked after both, with
        nothing awaited before the pairing: a False (hung up meanwhile)
        opens nothing.

        Every step after the lock re-checks that this is still the same
        call: once it is torn down, this opener touches no session that has
        been paired again.
        """
        app = self.ws.app
        from domovoi import dropin_common, kids_room

        asked_as = (self.room_id, peer.room_id)
        def registered(sess: Any) -> bool:
            live = getattr(app.state, "active_satellites", None) or {}
            return (app.state.active_sessions.get(sess.room_id) is sess
                    or live.get(getattr(sess, "satellite_id", None)) is sess)

        # A satellite that disconnects during the read below has nothing to
        # tear down yet, so it is looked for again afterwards.
        connected = [sess for sess in (self, peer) if registered(sess)]

        def in_the_way() -> str | None:
            """Why these two can't be paired now (no awaits), or None."""
            in_call = app.state.active_dropins
            if (self.dropin_peer is not None or peer.dropin_peer is not None
                    or getattr(self, "_moving", False) is True or getattr(peer, "_moving", False) is True
                    or self.room_id == peer.room_id
                    or (self.room_id, peer.room_id) != asked_as
                    or (still_wanted is not None and not still_wanted())
                    or not all(registered(sess) for sess in connected)
                    or self.room_id in in_call or peer.room_id in in_call
                    or any(sess.room_id != room for sess, room in rooms)):
                return "already in a call"
            # A call's red light would hide a support session's magenta
            # one: no call while either side has a session open.
            from domovoi import support_sessions

            if support_sessions.get_manager(app).open_on(self, peer):
                return "a support session is open"
            # The check of record: whichever way the call was asked for (and
            # whichever satellite of a room said "yes"), no microphone opens
            # beside a speaker that doesn't cancel echo.
            from domovoi.dropin_common import side_cancels_echo

            if not (side_cancels_echo(app.state, self) and side_cancels_echo(app.state, peer)):
                return "one of them can't cancel echo"
            return None

        def muted() -> bool:
            return mic_state.is_muted(self) or mic_state.is_muted(peer)

        # A device just connected may not have said yet.
        await mic_state.settled(self, peer)
        if muted():
            log.info("drop-in: begin refused — %s with %s: a muted microphone",
                     self.room_id, peer.room_id)
            return mic_state.CODE
        why = in_the_way()
        if why is not None:
            log.warning("drop-in: begin refused — %s with %s: %s", self.room_id, peer.room_id, why)
            return
        # The log row, before any microphone: a call the log can't record
        # doesn't open. A room → person call already has its row, from when
        # it started ringing (domovoi/calls.py).
        call_id: int | None = next(
            (getattr(x, "call_log_id", None) for x in (self, peer)
             if isinstance(getattr(x, "call_log_id", None), int)),
            None,
        )
        new_row = call_id is None
        if new_row:
            call_id = await self._write_call_row(peer)
            if call_id is None:
                return dropin_common.LOG_UNAVAILABLE
        paired = False
        try:
            # After the row, so nothing but the lock stands between this read
            # and the pairing.
            refusal = await kids_room.pairing_refusal(self, peer, voice_from=voice_from)
            if refusal is not None:
                log.warning("drop-in: begin refused — %s with %s: %s", *asked_as, refusal)
                return refusal
            async with app.state.dropin_lock:
                why = in_the_way() or ("a muted microphone" if muted() else None)
                if why is not None:
                    log.warning("drop-in: begin refused — %s with %s: %s", self.room_id, peer.room_id, why)
                else:
                    paired = True
                    from domovoi.dropin_common import call_holders

                    self.dropin_peer = peer
                    peer.dropin_peer = self
                    # This call's own mark: the same two can be paired again while
                    # this one is still opening.
                    token = object()
                    self._dropin_token = peer._dropin_token = token
                    # A capture already open on either side now carries call audio:
                    # never an opted-in room's command recording, even if the call
                    # ends before that capture does. (getattr: the peer may be a
                    # phone, which duck-types only the drop-in surface.)
                    stale_followups: list[StreamSession] = []
                    stops: list[tuple[Any, dict[str, Any]]] = []
                    for side in (self, peer):
                        if getattr(side, "utterance_active", False):
                            side._utterance_in_call = True
                            if getattr(side, "_utterance_trigger", None) == "followup":
                                stale_followups.append(side)
                        # Here, with nothing awaited since the pairing.
                        drop = getattr(side, "_drop_for_call", None)
                        if drop is not None:
                            stops.extend((side, frame) for frame in drop())
                    # active_dropins is keyed by room_id (both directions, so a
                    # membership check works for either participant). The value
                    # carries enough for the web snapshot to render one row per
                    # call: peer, who initiated, and when.
                    active = app.state.active_dropins
                    started_at = datetime.now(timezone.utc).isoformat()
                    # A phone that placed the call says so (PhoneDropinSession).
                    by_peer = getattr(peer, "places_call", False) is True
                    active[self.room_id] = {
                        "peer": peer.room_id, "initiator": not by_peer, "started_at": started_at,
                    }
                    active[peer.room_id] = {
                        "peer": self.room_id, "initiator": by_peer, "started_at": started_at,
                    }
                    holders = call_holders(app)
                    holders[self.room_id], holders[peer.room_id] = self, peer
                    # The rows' keys: a side moved to another room must still free
                    # the one it called from.
                    self._dropin_room, peer._dropin_room = self.room_id, peer.room_id
                    now = asyncio.get_running_loop().time()
                    self._dropin_last_audio = now
                    peer._dropin_last_audio = now
        finally:
            # Refused, or cancelled before the pairing (a new wake word):
            # a row this call wrote must not read as a live call.
            if new_row and not paired:
                await _uncancellable(self._finish_unopened_row(call_id),
                                     name=f"dropin-unopened-{self.room_id}")
        if not paired:
            return mic_state.CODE if muted() else None

        # Paired: from here it opens whole (both ends told, the log, the
        # chime, the watchdog) even if the turn that asked is cancelled.
        await _uncancellable(
            self._open_paired_call(peer, token, call_id, stale_followups, stops),
            name=f"dropin-open-{self.room_id}")
        if self.dropin_peer is not peer and muted():
            return mic_state.CODE  # ended while it opened, not "busy"

    async def _open_paired_call(
        self, peer: Any, token: object, call_id: int, stale_followups: list[Any],
        stops: list[tuple[Any, dict[str, Any]]],
    ) -> None:
        """``_begin_dropin`` after the pairing."""
        app = self.ws.app
        # In here, so a cancelled turn can't leave the call half-open.
        for side, frame in stops:
            await side._safe_send_text(frame)

        def ours() -> bool:
            return self.dropin_peer is peer and self._dropin_token is token

        # A follow-up capture open when the call starts (a question asked
        # just before) is dropped: the call owns that mic now. Left open, it
        # kept the room's audio out of the relay (`_on_audio` buffers a live
        # capture), and one nobody answered never sends utterance_end, so
        # the room stayed half in the call for good.
        for side in stale_followups:
            if not ours():
                break
            await side._drop_followup_capture(side._utt_id, why="a drop-in started")

        if ours():
            self.dropin_call_id = call_id
            peer.dropin_call_id = call_id

        # Free the single ALSA card on both Pis for the call audio.
        for side in (self, peer):
            if ours():
                await self._suppress_music_for(side)

        # Enter open-mic on both ends. full_duplex is true for both by
        # construction (checked above); pass it through so the Pi can
        # assert/relax its own half-duplex guard.
        from domovoi.dropin_common import side_cancels_echo

        both_cancel = side_cancels_echo(app.state, self) and side_cancels_echo(app.state, peer)
        started_ok = True
        # A phone's leg names the room by its Settings name ("Kitchen"), as
        # the ring does; a room's leg keeps the id with spaces (1.6.0).
        from domovoi.models import is_phone_room

        phone_sees: dict[str, str] = {}
        for near, far in ((self, peer), (peer, self)):
            if is_phone_room(near.room_id) and not is_phone_room(far.room_id):
                from domovoi.calls_store import room_label_now

                phone_sees[near.room_id] = await room_label_now(far.room_id)
        opened: list[Any] = []
        for near, far in ((self, peer), (peer, self)):
            frame = {
                "type": "dropin_start",
                "peer_room": far.room_id,
                "peer_label": far.room_id.replace("_", " "),
                "audio_sample_rate": PCM_INPUT_SAMPLE_RATE,
                "full_duplex": both_cancel,
            }
            if near.room_id in phone_sees:
                frame["peer_label"] = phone_sees[near.room_id]
            label = getattr(far, "call_peer_label", None)
            if isinstance(label, str) and label.strip():
                # A room calling a person (1.6.0): the room's frame names
                # who answered, not a phone id (CALLS.md 8.1).
                frame["peer_label"] = label.strip()[:80]
            if getattr(far, "kids_listen", False) is True:
                # A kids' room listen-in (1.6.0): the room shows it for the
                # whole session with whatever it has (domovoi/kids_listen.py
                # listen_sign): a satellite keeps its steady call light; a
                # phone or tablet in room mode draws "<listener> is
                # listening" on its screen. `peer_label` names the listener
                # too, so an app that doesn't know `listen_in` still shows
                # "Drop-in with <listener>" rather than a phone id.
                who = getattr(getattr(far, "listener", None), "person_name", None)
                who = who.strip()[:80] if isinstance(who, str) and who.strip() else None
                frame["listen_in"] = True
                frame["listener"] = who
                frame["peer_label"] = who or "a phone"
            if not ours():
                break
            if _awaits_dropin_ready(near):
                # It finishes the reply still playing there ("Dropping in on
                # the kitchen.") before it opens the call, then says
                # `dropin_ready`; until then nothing of the call goes to it.
                # Set before the frame goes out: the peer's relay checks it.
                frame["await_ready"] = True
                near._dropin_awaiting_ready = True
            try:
                opened.append(near)
                await near.ws.send_text(json.dumps(frame))
            except Exception as e:
                log.warning("drop-in: dropin_start to %s failed: %s", near.room_id, e)
                started_ok = False
            near._call_opening = False
        if not ours():
            await self._dropin_ended_while_opening(peer, opened, call_id)
            return
        if not started_ok:
            # A leg never got the open-mic frame — don't leave it half-open.
            # Tearing down also restores the suppressed music on both sides.
            await self._end_dropin(ended_by="system", status="failed", only=token)
            return

        # Soft "connected" chime to both ends. Both Pis are in open-mic now,
        # so this plays straight through the relay/playback path (16 kHz).
        # A leg still finishing its reply gets its chime with its
        # `dropin_ready` instead (`_dropin_leg_ready`), or at the backstop.
        for sess in (self, peer):
            if not ours():
                break
            if getattr(sess, "_dropin_awaiting_ready", False) is True:
                sess._dropin_ready_task = asyncio.create_task(
                    sess._dropin_ready_backstop(DROPIN_READY_WAIT_SEC),
                    name=f"dropin-ready-{sess.room_id}",
                )
                continue
            await _send_dropin_start_chime(sess)
        if not ours():
            await self._dropin_ended_while_opening(peer, opened, call_id)
            return

        log.info(
            "drop-in: %s ↔ %s connected (call_id=%s)",
            self.room_id, peer.room_id, call_id,
        )

        # Silence-timeout watchdog: one per call, owned by the initiator.
        timeout = float(getattr(settings, "dropin_silence_timeout_sec", 0) or 0)
        # A kids' room listen-in has none: a sleeping child is silent, and
        # its own 30-minute limit bounds it (domovoi/kids_listen.py).
        listen_in = any(getattr(side, "kids_listen", False) is True for side in (self, peer))
        if timeout > 0 and not listen_in:
            self._dropin_silence_task = asyncio.create_task(
                self._dropin_silence_watchdog(timeout),
                name=f"dropin-silence-{self.room_id}",
            )

    async def _write_call_row(self, peer: Any) -> int | None:
        """A new call's row in the log, or None when it can't be written.
        A phone's leg says who called (``call_log_fields``: its kind,
        person and device, V114)."""
        fields: dict[str, Any] = {}
        caller, callee = self, peer
        for side, other in ((self, peer), (peer, self)):
            extra = getattr(side, "call_log_fields", None)
            if isinstance(extra, dict):
                # The phone that placed the call is the row's caller,
                # whichever side ran the pairing (testing F-5).
                fields, caller, callee = extra, side, other

        made: list[int] = []

        async def write() -> int:
            from domovoi.db.repositories import DropInCallsRepository

            async with session_scope() as s:
                made.append(await DropInCallsRepository(s).start(
                    caller.room_id, callee.room_id, **fields))
            return made[0]

        # Never cancelled at the timeout: a write given up on can still
        # commit, and its row would read as a live call.
        task = _detached(write(), name=f"dropin-row-{self.room_id}")

        def nobody_waits(done: "asyncio.Task[Any]") -> None:
            if made:
                _detached(self._finish_unopened_row(made[0]),
                          name=f"dropin-unopened-{self.room_id}")

        def give_up() -> None:
            task.add_done_callback(nobody_waits)
            asyncio.get_running_loop().call_later(CALL_ROW_ORPHAN_SEC, task.cancel)

        try:
            from domovoi import kids_room

            return await asyncio.wait_for(
                asyncio.shield(task), kids_room.PAIRING_CHECK_TIMEOUT_SEC)
        except asyncio.CancelledError:
            give_up()
            raise
        except Exception as e:  # noqa: BLE001 — no log row, no call
            give_up()
            log.warning("drop-in: the call log couldn't be written (%s); refused", type(e).__name__)
            return None

    async def _finish_unopened_row(self, call_id: int) -> None:
        """A row whose call never opened."""
        try:
            from domovoi.db.repositories import DropInCallsRepository

            async with session_scope() as s:
                await DropInCallsRepository(s).finish(call_id, status="failed", ended_by="system")
        except Exception as e:  # noqa: BLE001
            log.warning("drop-in: failed to finish call row %s (%s)", call_id, type(e).__name__)

    async def _dropin_ended_while_opening(self, peer: Any, opened: list[Any], call_id: int | None) -> None:
        """The call was torn down while ``_begin_dropin`` was still opening
        it: a leg sent ``dropin_start`` after its ``dropin_end`` would sit
        in call mode with no call to hang up. Say the end again, last. A
        session paired again meanwhile belongs to the newer call: nothing
        is sent to it and its flags are left alone."""
        for sess in opened:
            if sess.dropin_peer is not None:
                continue
            sess._dropin_awaiting_ready = False
            try:
                await sess.ws.send_text(json.dumps({"type": "dropin_end", "reason": "failed"}))
            except Exception as e:  # noqa: BLE001 - gone already
                log.debug("drop-in: late dropin_end to %s failed: %s", sess.room_id, e)
        for sess in (self, peer):
            if sess.dropin_peer is None:
                await self._restore_music_for(sess)
        # The end may have run before this call's id was on the sessions.
        if call_id is not None:
            await self._finish_unopened_row(call_id)

    async def _end_dropin(
        self, *, ended_by: str, status: str = "ended", only: object | None = None,
        reason: str | None = None,
    ) -> None:
        """Tear down the call this session is in (``only``: just the call
        with that mark, see ``_begin_dropin``). Safe to call from either
        side, on disconnect, from the relay-failure path, the admin endpoint,
        or the silence watchdog — and more than once (idempotent under
        ``dropin_lock``: a second call sees ``dropin_peer is None`` and
        returns)."""
        app = self.ws.app
        async with app.state.dropin_lock:
            peer = self.dropin_peer
            if peer is None:
                return  # already ended, or never started
            if only is not None and getattr(self, "_dropin_token", None) is not only:
                return  # that call is over; this is a newer one
            call_id = self.dropin_call_id
            # Capture the watchdog from whichever side owns it before we
            # null state, so it can be cancelled outside the lock.
            sil = self._dropin_silence_task or peer._dropin_silence_task
            # Clear both sides first so any concurrent relay / watchdog /
            # disconnect observes "not in a call" and bails immediately.
            self.dropin_peer = None
            peer.dropin_peer = None
            self.dropin_call_id = None
            peer.dropin_call_id = None
            self._dropin_silence_task = None
            peer._dropin_silence_task = None
            active = app.state.active_dropins
            from domovoi.dropin_common import call_holders

            holders = call_holders(app)
            for sess in (self, peer):
                room = getattr(sess, "_dropin_room", None) or sess.room_id
                active.pop(room, None)
                holders.pop(room, None)
            # A leg that never said `dropin_ready` never heard the start
            # chime either: it gets no end chime (its satellite drops the
            # pending call on the dropin_end below).
            never_opened: set[str] = set()
            ready_tasks: list[Any] = []
            for sess in (self, peer):
                if getattr(sess, "_dropin_awaiting_ready", False) is True:
                    never_opened.add(sess.room_id)
                sess._dropin_awaiting_ready = False
                ready_tasks.append(getattr(sess, "_dropin_ready_task", None))
                sess._dropin_ready_task = None

        async def restore() -> None:
            for sess in (self, peer):
                if sess.dropin_peer is None:
                    await self._restore_music_for(sess)

        # The end frames and the log's end are sent even if the turn that
        # hung up is cancelled here (a new wake word).
        closing = _detached(
            self._tell_call_over(
                peer, call_id, sil, ready_tasks, never_opened, asyncio.current_task(),
                ended_by=ended_by, status=status, reason=reason),
            name=f"dropin-close-{self.room_id}")

        async def restore_after() -> None:
            await asyncio.wait({closing})
            await restore()

        try:
            await asyncio.shield(closing)
            # Restore any music suppressed at call start.
            await restore()
        except asyncio.CancelledError:
            _detached(restore_after(), name=f"dropin-restore-{self.room_id}")
            raise

    async def _tell_call_over(
        self, peer: Any, call_id: int | None, sil: Any, ready_tasks: list[Any],
        never_opened: set[str], ender: "asyncio.Task[Any] | None", *,
        ended_by: str, status: str, reason: str | None = None,
    ) -> None:
        """``_end_dropin`` once the pairing is cleared: stop the call's
        tasks, tell both ends and finish the log row."""
        # Outside the lock: the watchdog may itself be ending the call, so
        # don't cancel ourselves.
        if sil is not None and not sil.done() and sil is not ender:
            sil.cancel()
        for task in ready_tasks:
            if task is not None and not task.done() and task is not ender:
                task.cancel()

        # Soft "disconnected" chime BEFORE the end frame. The Pi doesn't
        # force-drain on dropin_end, so the queued chime plays out as the
        # call closes — no server-side sleep needed.
        from domovoi.dropin_chimes import END_CHIME_PCM
        for sess, other in ((self, peer), (peer, self)):
            # (A session paired again while this one was being torn down
            # belongs to the newer call: nothing more goes to it.)
            if sess.dropin_peer is not None or sess.room_id in never_opened or _room_chime_off(other):
                continue
            try:
                await sess.ws.send_bytes(END_CHIME_PCM)
            except Exception as e:
                log.debug("drop-in: end chime to %s failed: %s", sess.room_id, e)
            else:
                # A phone leg (PhoneDropinSession) has no speaker estimate.
                note = getattr(sess, "_note_audio_sent", None)
                if note is not None:
                    note(len(END_CHIME_PCM), PCM_INPUT_SAMPLE_RATE)

        for sess in (self, peer):
            if sess.dropin_peer is not None:
                continue
            try:
                await sess.ws.send_text(
                    json.dumps({"type": "dropin_end", "reason": reason or status})
                )
            except Exception as e:
                log.debug(
                    "drop-in: dropin_end to %s failed (likely gone): %s",
                    sess.room_id, e,
                )

        if call_id is not None:
            try:
                from domovoi.db.repositories import DropInCallsRepository
                async with session_scope() as s:
                    await DropInCallsRepository(s).finish(
                        call_id, status=status, ended_by=ended_by
                    )
            except Exception as e:
                log.warning("drop-in: failed to finish call row %s: %s", call_id, e)

        log.info(
            "drop-in: %s ↔ %s ended (by=%s, status=%s)",
            self.room_id, peer.room_id, ended_by, status,
        )

    async def _dropin_leg_ready(self, *, why: str) -> None:
        """This leg's satellite is in the call now (its `dropin_ready`, or
        the backstop gave up waiting for one): send its start chime, and
        let the peer's relay through (`_on_audio` checks the flag)."""
        if not self._dropin_awaiting_ready:
            return
        self._dropin_awaiting_ready = False
        task, self._dropin_ready_task = self._dropin_ready_task, None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
        if self.dropin_peer is None:
            return  # the call ended while the reply was still playing
        if why == "timeout":
            log.warning(
                "drop-in: %s never said dropin_ready within %.0fs; opening "
                "the call there anyway", self.room_id, DROPIN_READY_WAIT_SEC,
            )
        else:
            log.info("drop-in: %s finished its reply; call open there", self.room_id)
        # The silence clock starts when the call is open on this side.
        self._dropin_last_audio = asyncio.get_running_loop().time()
        await _send_dropin_start_chime(self)

    async def _dropin_ready_backstop(self, wait: float) -> None:
        """Open the call on this leg after ``wait`` seconds without its
        `dropin_ready` (the satellite caps its own wait at 8 s)."""
        try:
            await asyncio.sleep(wait)
            await self._dropin_leg_ready(why="timeout")
        except asyncio.CancelledError:
            return

    async def _dropin_silence_watchdog(self, timeout: float) -> None:
        """Auto-end a call after ``timeout`` seconds with no relayed audio
        from EITHER side. ``_dropin_last_audio`` is bumped on every relayed
        frame (both directions), so any speech resets the clock."""
        try:
            interval = max(1.0, min(timeout, 3.0))
            while True:
                await asyncio.sleep(interval)
                peer = self.dropin_peer
                if peer is None:
                    return  # call already ended
                now = asyncio.get_running_loop().time()
                last = max(self._dropin_last_audio, peer._dropin_last_audio)
                if now - last >= timeout:
                    log.info(
                        "drop-in: %s ↔ %s silent for %.0fs; auto-ending",
                        self.room_id, peer.room_id, timeout,
                    )
                    await self._end_dropin(ended_by="timeout", status="timed_out")
                    return
        except asyncio.CancelledError:
            return

    def _room_players(self, target: "StreamSession") -> list[Any]:
        """``target`` and every other live satellite of its room: a room may
        hold several, and its music may be playing on any of them (a turn's
        start plays on the one that heard it, a cast on the room's speaker),
        not only on the one that holds the call."""
        app = self.ws.app
        players: list[Any] = [target]
        live = getattr(app.state, "active_satellites", None) or {}
        for sess in (app.state.active_sessions.get(target.room_id), *list(live.values())):
            if (sess is not None and getattr(sess, "room_id", None) == target.room_id
                    and sess not in players):
                players.append(sess)
        return players

    async def _suppress_music_for(self, target: "StreamSession") -> None:
        """Stop the music in ``target``'s room for the duration of a call,
        on every satellite there, WITHOUT clearing ``resumable_music`` — so
        ``_restore_music_for`` can bring it back when the call ends.
        Best-effort."""
        app = self.ws.app
        resumable: dict[str, str] = app.state.resumable_music
        players = self._room_players(target)
        for sess in players:
            # The call (or its ring prompt) owns the room's music from here: a
            # restart still pending from an announcement there steps aside
            # (`_restart_music_after_announce`); the call's end, or a declined
            # ring's turn, brings the music back. (A phone peer has neither.)
            if isinstance(getattr(sess, "_announce_music_seq", None), int):
                sess._announce_music_seq += 1
            # So does a start held for the room (`hold_music_start`).
            drop_hold = getattr(sess, "_drop_music_hold", None)
            if drop_hold is not None:
                drop_hold()
        if target.room_id in resumable:
            for sess in players:
                await sess._safe_send_text({"type": "music_stop"})
            # Cancel any pending music_ready handshake so a late resume
            # doesn't fight the call audio.
            pending = app.state.pending_music_start
            stale = pending.pop(target.room_id, None)
            if stale is not None:
                stale_task = stale.get("task")
                if stale_task is not None and not stale_task.done():
                    stale_task.cancel()

    async def _restore_music_for(self, target: "StreamSession") -> None:
        """Resume the room's music if it had something playing before the
        call (mirrors announce()'s music-resume tail): on the satellite that
        was playing it, else on the room's speaker. Best-effort.
        Through `start_music`: a room that is listening (its "hang up"
        command, a follow-up) or answering gets it once it is free."""
        app = self.ws.app
        resumable: dict[str, str] = app.state.resumable_music
        url = resumable.get(target.room_id)
        if url:
            player = _plain_players(app).get(target.room_id)
            if player is None or player not in self._room_players(target):
                player = app.state.active_sessions.get(target.room_id) or target
            start = getattr(player, "start_music", None)
            if start is not None:
                await start(url)
            else:
                await send_music_start(app, player, player.room_id, url)

    async def prompt_dropin(self, text: str) -> None:
        """Confirm-mode invite to the target. Like ``announce()`` but (a)
        sends ``response_end`` with ``expect_followup=True`` so the target
        can answer "yeah"/"no" without a wake word, and (b) skips the
        music-resume tail (music must stay suppressed while they decide).
        Raises on a dead socket or a mid-response target so the caller can
        treat the target as busy.

        Holds ``_announce_lock`` like ``announce()``: a timer or reminder
        due while this prompt synthesizes waits for it (``announce_block``
        reads the lock as ``announcing``) instead of interleaving its
        frames with the prompt's, and the satellite never takes the
        announcement's ``response_end`` for the prompt's."""
        async with self._announce_lock, self._reply_scope():
            await self._prompt_dropin_locked(text)

    async def say_call_line(self, text: str | None, *, pcm: bytes | None = None) -> bool:
        """A line a call says in this room on its own (1.6.0 calls,
        domovoi/calls.py): "Mom answered.", "Mom didn't answer.", or with
        ``pcm`` the ringback (16 kHz). Out of turn, like an announcement,
        with no chime before it and no question after it. Not said (False)
        while the room is answering, listening or in a call: a ringback is
        skipped then, never queued."""
        if self.dropin_peer is not None:
            return False
        abilities = getattr(self, "abilities", None)
        if abilities is not None and not abilities.allows("announce_after_session_end"):
            return False
        async with self._announce_lock, self._reply_scope():
            if self._response_task is not None and not self._response_task.done():
                return False
            if getattr(self, "utterance_active", False):
                return False
            if pcm is not None:
                audio, sr = pcm, PCM_INPUT_SAMPLE_RATE
            else:
                if not text:
                    return False
                engine, voice = await resolve_voice(self.ws.app.state.satellite_voice.get(self.room_id))
                audio, sr = _wav_to_pcm(await get_tts_client().synthesize(text, engine=engine, voice=voice))
                if not audio:
                    return False
            if self._response_task is not None and not self._response_task.done():
                return False
            await self._send_reply_frame({
                "type": "response_start",
                "text": text or "",
                "matched_handler": "dropin",
                "matched_path": "call_ringback" if pcm is not None else "call_line",
                "session_id": str(self.session_id) if self.session_id else None,
                "online": True,
                "audio_sample_rate": sr,
            })
            for chunk in _iter_chunks(audio):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), sr)
            end_frame = {"type": "response_end", "interrupted": False, "expect_followup": False}
            await self._send_reply_frame(end_frame)
            self._note_response_end(end_frame)
            return True

    async def _prompt_dropin_locked(self, text: str) -> None:
        if self._response_task is not None and not self._response_task.done():
            raise RuntimeError(
                f"room {self.room_id} mid-response, dropin prompt skipped"
            )
        tts = get_tts_client()
        sentences = _split_sentences(text) or [text]
        p_engine, p_voice = await resolve_voice(
            self.ws.app.state.satellite_voice.get(self.room_id)
        )
        first_pcm, sr = _wav_to_pcm(
            await tts.synthesize(sentences[0], engine=p_engine, voice=p_voice)
        )
        # A turn that began while the first sentence synthesized owns the
        # speaker now (as in announce()).
        if self._response_task is not None and not self._response_task.done():
            raise RuntimeError(
                f"room {self.room_id} mid-response, dropin prompt skipped"
            )
        await self._send_reply_frame({
            "type": "response_start",
            "text": text,
            "matched_handler": "dropin",
            "matched_path": "dropin_invite",
            "session_id": str(self.session_id) if self.session_id else None,
            "online": True,
            "audio_sample_rate": sr,
        })
        for chunk in _iter_chunks(first_pcm):
            await self._send_pcm(chunk)
            self._note_audio_sent(len(chunk), sr)
        for sentence in sentences[1:]:
            pcm, _sr = _wav_to_pcm(
                await tts.synthesize(sentence, engine=p_engine, voice=p_voice)
            )
            for chunk in _iter_chunks(pcm):
                await self._send_pcm(chunk)
                self._note_audio_sent(len(chunk), _sr)
        end_frame = {
            "type": "response_end",
            "interrupted": False,
            "expect_followup": True,
        }
        await self._send_reply_frame(end_frame)
        self._note_response_end(end_frame)

    async def _prompt_target_for_dropin(
        self, target: "StreamSession", *, voice_from: str | None = None, prompt: str | None = None,
        restore_asker: "asyncio.Task[Any] | None" = None,
    ) -> bool:
        """Confirm-mode: park a ``pending_confirmation`` in the target's
        session so its next "yeah" routes to ``DropInHandler.handle_confirmation``,
        then prompt it with a no-wake-word followup. The auto path skips all
        this (which is why auto is the default).

        The ask ends (testing F-2): after ``dropin_ring_timeout_sec`` with
        no answer, or at once on a "no", this room hears "The office didn't
        answer." (the same words for both, as a person call), the asked
        room's music comes back, and a "yes" after that is refused there.

        ``restore_asker``: the turn that asked by voice. Its wake word
        stopped this room's music and the turn doesn't bring it back, so
        the watcher does, when the ask opens no call."""
        from domovoi import dropin_common

        mark = dropin_common.hang_up_counts(self.ws.app, self.room_id)
        rang = await ring_target_for_dropin(
            self.room_id, target, caller=self, voice_from=voice_from, prompt=prompt)
        if rang:
            ask = dropin_common.ask_for(self.ws.app, target.room_id)
            if ask is not None and ask.get("initiator") == self.room_id:
                _detached(self._watch_room_ask(target, ask["id"], restore_asker, mark),
                          name=f"dropin-ask-{self.room_id}")
            elif ask is not None:
                # Another caller's ask replaced this one while it was said.
                _detached(self._ask_was_replaced(target, mark, restore_asker),
                          name=f"dropin-replaced-{self.room_id}")
            else:
                await self._restore_asker_music(restore_asker)
        return rang

    async def _ask_was_replaced(
        self, target: "StreamSession", mark: dict[str, int],
        restore_asker: "asyncio.Task[Any] | None",
    ) -> None:
        """Someone else's ask took this one's place, so no answer can reach
        this room: it is told, unless it hung up or is in a call by now."""
        from domovoi import dropin_common

        # The turn first: a hang-up while it was speaking counts too.
        if restore_asker is not None and restore_asker is not asyncio.current_task():
            await asyncio.wait({restore_asker}, timeout=10.0)
        if self.dropin_peer is None:
            await self._say_after_turn(
                f"The {pretty_room_name(target.room_id)} didn't answer.", None,
                still=lambda: not dropin_common.hung_up_since(self.ws.app, mark))
        await self._restore_asker_music(restore_asker)

    async def _restore_asker_music(self, asked_in: "asyncio.Task[Any] | None") -> None:
        """The asking room's music, after an ask that opened nothing. A
        newer turn there since makes its own music decision."""
        if asked_in is None:
            return
        now = self._response_task
        if now is None or now is asked_in:
            await self._restore_music_if_free()

    async def _watch_room_ask(
        self, target: "StreamSession", ask_id: str,
        restore_asker: "asyncio.Task[Any] | None" = None,
        mark: dict[str, int] | None = None,
    ) -> None:
        """Wait out an ask this room made; say how it ended if it didn't
        open a call."""
        from domovoi import dropin_common

        timeout = float(getattr(settings, "dropin_ring_timeout_sec", 30.0) or 30.0)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        if mark is None:
            mark = dropin_common.hang_up_counts(self.ws.app, self.room_id)
        while loop.time() < deadline:
            ask = dropin_common.ask_for(self.ws.app, target.room_id)
            if ask is None or ask.get("id") != ask_id or ask.get("outcome") is not None:
                break
            await asyncio.sleep(0.2)
        ask = dropin_common.ask_for(self.ws.app, target.room_id)
        if ask is None or ask.get("id") != ask_id:
            # A newer ask replaced it (someone else's: this room's own newer
            # one is watched by its own watcher).
            if ask is None:
                await self._restore_asker_music(restore_asker)
            elif ask.get("initiator") != self.room_id:
                await self._ask_was_replaced(target, mark, restore_asker)
            return
        if ask.get("outcome") == dropin_common.ASK_ACCEPTED:
            return
        if ask.get("outcome") == dropin_common.ASK_CANCELLED:
            # This room hung up: the asked room's music comes back.
            if target.dropin_peer is None:
                await target._restore_music_for(target)
            await self._restore_asker_music(restore_asker)
            return
        if ask.get("outcome") is None:
            dropin_common.settle_ask(self.ws.app, target.room_id, ask_id, dropin_common.ASK_EXPIRED)
            # Nobody answered: the asked room's music comes back (a "no"
            # brings it back on that turn).
            if target.dropin_peer is None:
                await target._restore_music_for(target)
        if self.dropin_peer is None:
            await self._say_after_turn(
                f"The {pretty_room_name(target.room_id)} didn't answer.", None,
                still=lambda: not dropin_common.hung_up_since(self.ws.app, mark))
        await self._restore_asker_music(restore_asker)


# ─── Announcements held for a call ───────────────────────────────────────


def _held_dropped(app: Any, room_id: str, item: dict[str, Any], why: str, reason: str) -> None:
    """A held line that will never be said: logged, and its sender told."""
    _held_not_said(room_id, item, why)
    if item.get("record") is not None:
        held_announcements.finish(app, item["record"], reason)


def _held_not_said(room_id: str, item: dict[str, Any], why: str) -> None:
    """The record that a held announcement was never said (the server's
    log: the room, whose it was and why, never its words)."""
    who = "a person's" if item["extra"]["kind"] == "user" else "a server notice"
    log.warning("intercom: room=%s held announcement NOT said (%s, held %d s): %s",
                room_id, who, int(time.monotonic() - item["at"]), why)


async def drop_held_announcements(app: Any) -> None:
    """The server is stopping: what is still held is never said, and each
    line is logged as such."""
    held = getattr(app.state, "held_announcements", None) or {}
    tasks = getattr(app.state, "held_announcement_tasks", None) or {}
    stopping = []
    for room_id, queue in list(held.items()):
        for item in queue:
            _held_not_said(room_id, item, "server stopping")
        task = tasks.get(room_id)
        if task is not None and not task.done():
            task.cancel()
            stopping.append(task)
    held.clear()
    tasks.clear()
    if stopping:
        await asyncio.wait(stopping)


async def _say_held_announcements(app: Any, room_id: str) -> None:
    """Say what was held for ``room_id``, in order, once its speaker can
    take it (``announce_block``: no call in the room, not listening or
    speaking)."""
    held = app.state.held_announcements
    queue = held[room_id]
    try:
        while queue:
            await asyncio.sleep(HELD_ANNOUNCE_POLL_SEC)
            item = queue[0]
            if time.monotonic() - item["at"] > HELD_ANNOUNCE_MAX_SEC:
                queue.popleft()
                holder = dropin_common.call_holder(app, room_id)
                _held_dropped(app, room_id, item, "too old",
                              "call_too_long" if holder is not None else "unavailable")
                continue
            sess = (getattr(app.state, "active_sessions", None) or {}).get(room_id)
            if sess is None or sess.announce_block() is not None:
                continue
            item["saying"] = True
            try:
                await sess.announce(item["text"], defer_to_capture=True, **item["extra"])
            except AnnounceNotStarted as e:
                if e.reason not in ("quiet_hours", "unsupported"):
                    await asyncio.sleep(HELD_ANNOUNCE_RETRY_SEC)
                    continue
                if queue and queue[0] is item:
                    queue.popleft()
                    _held_dropped(app, room_id, item, e.reason.replace("_", " "), e.reason)
                continue
            except AnnounceInterrupted as e:
                if getattr(e, "barely_heard", False) and item.get("repeats", 0) < HELD_REPEAT_MAX:
                    item["repeats"] = item.get("repeats", 0) + 1
                    await asyncio.sleep(HELD_ANNOUNCE_RETRY_SEC)
                    continue
                # Otherwise it had started playing: heard.
            except Exception as e:  # noqa: BLE001 — nobody awaits this task
                # A dropped connection: said again once the room is back,
                # until it goes stale.
                log.warning("intercom: room=%s held announcement failed: %s",
                            room_id, type(e).__name__)
                await asyncio.sleep(HELD_ANNOUNCE_RETRY_SEC)
                continue
            finally:
                item.pop("saying", None)
            # Another may be at the front by now.
            if queue and queue[0] is item:
                queue.popleft()
            if item.get("record") is not None:
                held_announcements.finish(app, item["record"], None)
    finally:
        held.pop(room_id, None)


# ─── Ringing a room before a call opens ──────────────────────────────────

_ASK_WATCHERS: set[asyncio.Task[Any]] = set()


def _task_done(task: "asyncio.Task[Any]") -> None:
    _ASK_WATCHERS.discard(task)
    if not task.cancelled() and task.exception() is not None:
        log.warning("drop-in: %s failed (%s)", task.get_name(), type(task.exception()).__name__)


def _detached(coro: Any, *, name: str) -> "asyncio.Task[Any]":
    """``coro`` in a task of its own, held until it finishes."""
    task = asyncio.create_task(coro, name=name)
    _ASK_WATCHERS.add(task)
    task.add_done_callback(_task_done)
    return task


async def _uncancellable(coro: Any, *, name: str) -> Any:
    """Await ``coro``, but cancelling the caller (a new wake word cancels
    the turn) leaves it running to its end: for work that must not stop
    half way through."""
    return await asyncio.shield(_detached(coro, name=name))


# The prompt allowance a drop-in ask gets beyond the ring timeout lives in
# dropin_common (the handler shares it).
from domovoi.dropin_common import DROPIN_ASK_PROMPT_ALLOWANCE_SEC  # noqa: E402,F401


def pretty_room_name(room_id: str) -> str:
    from domovoi.dropin_common import pretty_room

    return pretty_room(room_id)



async def spoken_call_audio(session: "StreamSession", text: str) -> bytes:
    """``text`` in the room's voice, as call audio (16 kHz PCM)."""
    engine, voice = await resolve_voice(
        session.ws.app.state.satellite_voice.get(session.room_id))
    audio, rate = _wav_to_pcm(
        await get_tts_client().synthesize(text, engine=engine, voice=voice))
    return _resample_pcm(audio, rate, PCM_INPUT_SAMPLE_RATE)


async def ring_target_for_dropin(
    initiator_room: str, target: "StreamSession", *, caller_label: str | None = None,
    caller: Any = None,
    voice_from: str | None = None,
    prompt: str | None = None,
) -> bool:
    """Ask ``target``'s room whether it will take a call from
    ``initiator_room``, and open nothing.

    Parks a ``core.dropin_invite`` pending confirmation in the target's
    session so its next "yeah" routes to
    ``DropInHandler.handle_confirmation``, then prompts it with a
    no-wake-word followup. The bridge is built later, by the target's own
    accept turn (``_handle_dropin_action``) — never here.

    Module-level rather than a ``StreamSession`` method because the
    initiator is not always a session: ``dropin_accept_mode='ring'``
    routes HTTP- and phone-initiated calls through here too, and a phone
    (``phone_dropin.PhoneDropinSession``) has no session of its own. Only
    the TARGET has to be a real satellite, which it always is.

    ``caller_label``: the person a calling phone belongs to (its device
    key's claim), said instead of the phone's id (1.6.0).

    ``voice_from``: see ``dropin_common.note_ask``. ``prompt``: said instead
    of the usual question (the second question to a child's room).

    Returns True when the prompt went out.
    """
    from domovoi.confirmations import request_confirmation
    from domovoi.db.repositories import SessionRepository

    from domovoi import dropin_common
    from domovoi.models import is_phone_room

    peer_label = initiator_room.replace("_", " ")
    who = caller_label.strip()[:80] if isinstance(caller_label, str) and caller_label.strip() else None
    # The ask, so it can end (dropin_common: a timeout, a "no", a late "yes").
    ask_id = dropin_common.note_ask(
        target.ws.app, target.room_id, initiator_room, caller=caller, voice_from=voice_from)
    try:
        async with session_scope() as s:
            repo = SessionRepository(s)
            target_session_id = await repo.get_or_create(
                target.session_id, target.room_id
            )
            await request_confirmation(
                s,
                target_session_id,
                kind="core.dropin_invite",
                handler="dropin",
                data={
                    "initiator_room": initiator_room,
                    "peer_label": peer_label,
                    # A phone is said by its person, never its id (testing F-3).
                    "caller_label": who,
                    "phone": is_phone_room(initiator_room),
                    "ask_id": ask_id,
                    # The ask runs out with the caller's ring (F-2): a "yes"
                    # after this opens nothing (DropInHandler). Stamped
                    # before the prompt waits for the announce lock and is
                    # spoken, while a phone's own ring timer starts after
                    # this returns: DROPIN_ASK_PROMPT_ALLOWANCE_SEC covers
                    # that, so the room is never told "ended" while the
                    # caller still rings.
                    "expires_at": time.time() + float(
                        getattr(settings, "dropin_ring_timeout_sec", 30.0))
                    + DROPIN_ASK_PROMPT_ALLOWANCE_SEC,
                },
            )
        # Keep the target's in-memory session_id aligned so its followup
        # turn reuses the sessions row the pending lives in.
        target.session_id = target_session_id
    except Exception as e:
        log.warning(
            "drop-in: failed to park confirmation for %s: %s",
            target.room_id, e,
        )
        dropin_common.settle_ask(target.ws.app, target.room_id, ask_id, dropin_common.ASK_EXPIRED)
        return False

    # Free the card so the prompt is audible; a decline auto-resumes
    # music on that turn, an accept keeps it suppressed for the call.
    await target._suppress_music_for(target)
    try:
        await target.prompt_dropin(
            # Only ever said in a room: the answer cue always follows
            # (domovoi/asking.py).
            prompt if prompt else
            (f"{who} is calling from a phone. Should I let them in? {asking.YES_NO}" if who
             else f"Someone is calling from a phone. Should I let them in? {asking.YES_NO}"
             if is_phone_room(initiator_room)
             else f"The {peer_label} wants to drop in. Should I let them in? {asking.YES_NO}")
        )
    except Exception as e:
        log.warning(
            "drop-in: prompt to %s failed (busy?): %s", target.room_id, e
        )
        dropin_common.settle_ask(target.ws.app, target.room_id, ask_id, dropin_common.ASK_EXPIRED)
        # Clear the parked confirmation so a later stray "yes" can't open
        # a call nobody is waiting on, and restore the target's music.
        try:
            async with session_scope() as s:
                await SessionRepository(s).set_context_key(
                    target.session_id, "pending_confirmation", None
                )
        except Exception:
            pass
        await target._restore_music_for(target)
        return False
    return True
