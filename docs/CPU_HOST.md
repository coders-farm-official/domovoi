# Running Domovoi without an NVIDIA GPU

A server set up by the installers (the Linux script and the Windows
installer) already runs this way: Whisper `small.en` on the CPU at `int8`,
Qwen3 8B for routing (Qwen3 4B under 24 GB of memory), Llama 3.2 3B for
answers and Qwen3-VL 2B for pictures, with Ollama using a GPU by itself
when there is one (on a Windows PC, the installer's distro hands Ollama the
PC's NVIDIA card; Whisper stays on the processor either way). This page is
for a server set up by hand, whose default
configuration assumes a machine with an NVIDIA GPU: Whisper runs on CUDA
at `float16`, and Ollama keeps a 14B tool-routing model in VRAM. Plenty of
good server hardware isn't shaped like that — AMD mini PCs, Intel NUCs,
older desktops, anything with an integrated GPU.

Domovoi runs on those. It just needs different settings, and you should
know in advance which parts get slower and which don't change at all.

Related: [FAQ — Can it run without a GPU?](FAQ.md#can-it-run-without-a-gpu) ·
[Setup runbook](SETUP_RUNBOOK.md) ·
[Running the server on Linux](LINUX_HOST.md) ·
[Troubleshooting](TROUBLESHOOTING.md)

---

## The short version

| Setting | Default by hand (NVIDIA) | CPU host |
|---|---|---|
| `whisper_device` | `cuda` | **`cpu`** |
| `whisper_compute_type` | `auto` (runs `float16`) | `auto` (runs **`int8`**) — or `int8` explicitly |
| `whisper_model` | `large-v3` | **`small.en`**, or `medium` if you need the accuracy |
| `whisper_cpu_threads` | `0` (one per physical core; ignored on `cuda`) | `0` — unchanged |
| `ollama_tool_model` | `qwen2.5:14b` | **`qwen3:8b`** with thinking off (the installers' pick; [below](#qwen257b-instead-of-qwen2514b)), or `qwen2.5:7b` |
| `ollama_model` | `llama3.2:3b` | `llama3.2:3b` — unchanged, already small |
| `ollama_vision_model` (pictures in chat) | `qwen3-vl:2b-instruct-q4_K_M`; with a GPU, `qwen2.5vl:7b` is worth picking in **Models** | `qwen3-vl:2b-instruct-q4_K_M` — unchanged |
| `tts_engine` | `piper` | `piper` — unchanged, but read the note below |
| Chat mode (Letta) | opt-in | **leave off** |

All of these are dashboard settings: **Settings → System → Advanced** (its
*Speech-to-text* group) for the Whisper ones, **Settings → Chat & AI → Models** and
Advanced's *Models* group for the Ollama ones. The vision model answers chat
messages with pictures; its default is already the CPU pick, because
`qwen2.5vl:7b` takes minutes per picture without a GPU. The
Whisper settings are restart-tier (the model loads once at boot). The
Ollama model settings are hot — they take effect on the next turn with no
restart, which makes them cheap to experiment with. Try a model, say
something, try another. (The vision model reaches the dashboard's chat when
the dashboard restarts.)

**Forgot to change them?** The core still starts. When the configured
Whisper can't load — `cuda` on a machine with no NVIDIA GPU is the usual
reason — it retries with `whisper_cpu_fallback_model` (default `small.en`)
on `cpu` at `int8`, which is this page's recommended setup anyway, and the
dashboard's **Models** page shows a banner saying so. When no CUDA device
is visible at all it goes straight to the fallback, without first
downloading the configured `cuda` model. If even that fails,
the core runs without speech recognition (satellites answer "I can't
understand speech right now") and the banner shows the load error. Either
way the first-run setup code is written first, so you can always sign in
and fix the settings.

---

## Why these values

### `whisper_compute_type = int8`, not `float16`

`float16` is a GPU compute type. CTranslate2 (the engine under
faster-whisper) refuses it on a CPU. `int8` is the CPU quantization, and on
any recent AMD or Intel core with AVX2 — AVX-512 better still — it's
genuinely fast.

The default, `auto`, follows the device: `int8` on `cpu`, `float16` on
`cuda`. So setting `whisper_device = cpu` is enough. The dashboard also
refuses `cpu` together with a GPU type, and saving `cpu` over a saved
`float16` resets the compute type to `auto` (the save says so). Only a
hand-edited `.env` can still pair them, and then startup falls back as
described above.

### A smaller Whisper model

STT sits in the path of *every single turn*. It is the latency you feel
most, so buy it down first.

- **`small.en`** (~0.5 GB) — start here on an English-only household. On
  8 modern cores it transcribes a typical 2–4 second command in well under
  a second.
- **`medium`** (~0.8 GB) — noticeably better on accented speech, mumbling,
  and mic-at-the-other-end-of-the-room audio. Costs roughly 2–3× the time.
- **`large-v3`** — not viable on CPU. Multiple seconds per utterance.

Drop the `.en` suffix if anyone in the house talks to Domovoi in another
language; the English-only models are meaningfully faster but will
mistranscribe rather than switch.

### Short commands decode on a 10-second window

faster-whisper pads every call to a 30-second window, so its encoder —
most of a CPU decode — does as much work for "stop" as for half a minute
of speech. With an English-only model (`small.en`, `base.en`, ...), a
capture of up to 9 seconds, which is every spoken command, is decoded on
a 10-second window instead (`whisper_short_window_enabled`, on by
default, applies without a restart): the same model, called directly
through CTranslate2, with a third of the encoder work. With `small.en` on
8 CPU threads that takes a command from about 0.9 s to about 0.23 s. A
multilingual model keeps the 30-second window for everything: it works
out the language from the window, and on a short one it too often gets
that wrong.

How well it hears. On a 333-clip corpus of clean TTS recordings the two
windows got the same number of commands right (221 of 252 tier A/B). On
the same clips made far-field — simulated room echo (RT60 0.5-0.7 s) and
pink noise (6-12 dB SNR), three conditions — the 10-second window changed
about 1 command outcome in 10, net -11 to +5 of 252 depending on the
noise, almost all between a fast path and the LLM route. How it does on
real rooms isn't measured yet: that is what the opt-in [command
recordings](SECURITY_PRIVACY.md#command-recordings-for-tuning-opt-in-per-room)
are for.

That is why a short-window transcript that would go to the tool router —
no fast path matches it, it isn't a yes/no, and it isn't a plain question
the Q&A model takes straight — is **heard a second time** on the
30-second path before it is routed, and that text is used
(`whisper_short_window_recheck`, on by default, applies without a
restart). Such a transcript is most often a command the short decode
misheard, or a command about to spend 4-7 s in the tool router anyway. A
fast-path command, a yes/no or a plain question keeps the short window's
speed, and so does every early commit — and so does a question about the
world ("What is the capital of France?": ends in a question mark, four
words or more, nothing about the house, the speaker or the assistant in
it), which the streamed router gives up on in ~0.7 s: a second decode
there costs more than the router does, for a question no command was
misheard as. So does a request for a joke or a story however its article
was heard ("Tell me it a joke."). A one-word transcript is always heard
again: that is where it pays most ("Lighter" → "Louder.", "soft" →
"Stop."). Measured on the same far-field clips (router-level outcome
right, of 252): 30 s alone / 10 s alone / 10 s with the second hearing —
202 / 191 / 205, 206 / 201 / 212 and 165 / 170 / 181 over the three
conditions, 224 / 222 / 227 on the clean clips. It costs a second decode
(~0.9 s with `small.en` on the 8-core AMD mini PC these CPU figures come from, ~1.2 s on a desktop i9;
more when the 30 s path falls back to higher temperatures on a word it
can't make out) on 16-34% of those command captures, and it can add a
wrong fast action: 1-2 in 252 on degraded audio.

A longer capture still takes the 30-second path, and so does a short one
whose result the 10-second decode isn't sure of — no speech in it, or a
result faster-whisper itself would have re-decoded at a higher
temperature — so those cost the short decode plus the full one. The
boot log says which is in use:

```bash
journalctl -u domovoi-core | grep 'short-window'
# Whisper: short-window decoding ready — captures up to 9 s decode on a 10 s window (warm-up 212 ms)
```

A CTranslate2 too old to take a window shorter than 30 seconds logs
`short-window decoding is unavailable` instead and runs everything on the
30-second path. `GET /v1/stats/latency` reports `whisper.short_window`
(in effect now) and `stt_window` (`{short, full, rechecked}`: how many
recent turns were decoded on each window, and how many were heard a
second time). A turn heard twice records `stt_rechecked` and
`stt_recheck_ms`, its `stt_ms` counts both decodes, and its log line says
`window=30s/recheck`.

> These are ballparks, not promises — core count, memory bandwidth, and
> what else the box is doing all move them. Measure yours rather than
> trusting these figures: see [Measuring turn latency](#measuring-turn-latency)
> below.

### `whisper_cpu_threads = 0`: every core

faster-whisper on its own runs 4 CPU threads, whatever the machine has.
On an 8-core server that leaves half the cores idle while you wait for
every transcript, and the encoder — most of a transcription's time — is
exactly the work that spreads across cores. `whisper_cpu_threads` (Settings
→ System → Advanced → Speech-to-text, restart tier) defaults to `0`, which means
one thread per **physical** core; hyperthreads add little to dense matrix
work. Set a number to pin it, for example to leave cores free for Ollama
while it answers. A non-zero value also overrides `OMP_NUM_THREADS`. The
setting is ignored on `cuda`. The boot log says what was used:

```bash
journalctl -u domovoi-core | grep "loading Whisper"
# loading Whisper model=small.en device=cpu compute=int8 cpu_threads=8
```

Why physical cores and not every hardware thread: measured with
`small.en` on the 10-second window, eight cores with two threads each
(an 8-core/16-thread box, like the AMD mini PC above) went from about
286 ms at 8 threads to 273 ms at 12 and 275 ms at 16 — the second thread
on a core shares that core's vector units, so it buys a few percent at
most. More *cores* do help: on a machine with cores to spare, 12 threads
beat 10 and 8 (338, 353 and 378 ms). So `0` gives 8 threads on an 8-core
server and 12 on a 12-core one, and there is nothing to gain from pinning
more.

One exception: a CPU that mixes fast and slow cores (Intel's P- and
E-cores). Every thread gets an equal share of each step, so the slowest
core sets the pace — on a hybrid test box, 12 threads spread over 8 fast
and 4 slow cores took ~500 ms where 8 threads kept on the fast cores took
~290. On such a CPU, set `whisper_cpu_threads` to the number of fast
cores.

### `qwen2.5:7b` instead of `qwen2.5:14b`

The 14B tool-router is chosen for schema adherence — it reliably emits the
structured tool calls the router wants. On CPU it's roughly 9 GB resident
and slow enough to be felt on every routed turn.

`qwen2.5:7b` is about 4.7 GB and roughly twice the throughput. Its schema
adherence is weaker but generally acceptable. Because the setting is hot,
run both for a day and see whether routing actually degrades for the
things your household says.

If you notice the router picking wrong handlers, measure before you
guess: `scripts/eval_routing.py` replays a fixed corpus of commands and
questions and reports which handler each one landed on —

```bash
python scripts/eval_routing.py --core http://localhost:6370 --room bench
```

or, to A/B tool models without touching the running core,
`--ollama http://localhost:11434 --model qwen3:8b`. The classic CPU-host
failure is a small router treating a plain question as a tool call ("who
painted the mona lisa" → double_check, → calculator, → news, depending
on the model family); the corpus's `qa` cases catch exactly that. On the
all-CPU AMD mini PC above, `qwen3:8b` (with thinking off, below) has been
the better router of the two small models — run the corpus on yours
rather than taking that on faith. Your remaining options are the same
as always: go back to 14B and accept the latency, or add a fast path
(see below).

### Thinking models: keep thinking off

Most current models have a **thinking mode** — they emit reasoning tokens
before answering. That's usually an upgrade, and on a CPU host it is
exactly the wrong trade for *this* call: routing sits in the latency path
of every non-fast-path turn, so a router that reasons first adds that cost
to every single command.

`ollama_tool_think` (dashboard → **Models**) controls it, and it defaults
to **off**. Leave it off here. It's a hot setting, so you can A/B it in
seconds if you're curious whether a given model routes better with it.

This is what makes newer tool models usable on a CPU box at all — without
it, swapping in a thinking-capable router makes every command feel slow
and the model gets blamed for it.

The flag degrades safely in both directions: Domovoi omits it entirely
when the installed `ollama` client predates the kwarg, and if a server
rejects it for a model with no thinking mode, the turn is retried once
without it and the flag latches off for the process. Neither case costs
you a failed route. The routing call's length cap follows it: 256 tokens
only when `think=false` really went out on a streamed call (Ollama 0.9.0
or later), 1024 otherwise — with thinking on, the flag latched off, or an
older server, a hybrid model may reason before its call, and at 256 it
was cut off mid-thought (4 of 6 LLM-routed commands lost on qwen3:8b).

The Q&A model has its own switch, `ollama_qa_think` (dashboard →
**Models** → *Q&A model thinks first*). Its default, `default`, sends no
flag at all, which is how Q&A calls have always gone out, so a hybrid
model such as `qwen3` reasons before every answer. If your Q&A model has a
thinking mode, set it to `false` here. It degrades the same way as the
router's flag. It covers the voice pipeline's Q&A calls; the dashboard's
text chat still sends no `think` flag.

### Context window

Domovoi sends `num_ctx` 8192 on every call unless you set another
window (since 1.5.1). Left to the server, a newer Ollama picks the window
from the machine's total graphics memory, 32768 tokens on a 24-48 GB
house, so each voice model holds a huge cache, the two can't stay loaded
together, and nearly every turn waits for one to load ("Just a moment,
I'm getting ready."). On a CPU host the server's own default is usually
4096, which is too small for the router with plugins (below). The routing prompt is
about 3,340 tokens with the stock tools (core plus the bundled radio
plugin) and grows with every plugin that brings a tool: with the five
sibling plugins that do (jellyfin, kiwix, romm, sleep and the
media-acquisition plugin) it is about
3,900. The routing call's reply cap (256 tokens, or 1024 where the router
may reason first — see above) has to fit on top, so with those plugins a
4096 window is already too small: Ollama cuts the prompt (tools drop out
of the router's sight) or, on a long reply, shifts it out of its cache
(the next routed turn re-reads all of it, ~45 s on a CPU). The default
8192 leaves room for that. The boot warm-up checks: `The tool router's
prompt is N tokens ... Set ollama_tool_num_ctx to N or more` in the
core's log means it doesn't fit. `ollama_tool_num_ctx` (the router) and
`ollama_num_ctx` (Q&A and the dashboard's text chat) set it per role,
under dashboard → **Models**. Voice picks a change up at once; the text
chat runs in the dashboard's process and picks it up when the dashboard
restarts. 0 sends nothing and lets Ollama choose (see above). A value you
saved is kept; an install that never set one gets 8192. A bigger window
costs memory for as long as the model stays loaded, and Ollama reloads a
model whenever its window changes, so if one model serves both roles,
give both the same value.

### Leave chat mode off

Open-mic conversational mode routes every turn through Letta and a 14B
model. It's opt-in behind a Docker Compose profile precisely so a
deployment that doesn't want it never runs it. On a CPU host, don't.

Command mode never touches Letta.

---

## The thing that saves you

Most of what a household actually says never reaches a language model at
all.

Handlers declare regex **fast paths** (`domovoi/handlers/base.py`). When
an utterance matches one, it dispatches directly — no LLM, no routing
model, no network. Timers, clock, calculator, music transport, volume,
reminders, intercom, and drop-in all work this way, and all declare
`requires_network = "no"`.

So on a CPU host:

- *"Set a timer for ten minutes"* → STT + regex. Fast. Feels the same as
  it would on a 4090.
- *"Play the Beatles in the kitchen"* → STT + regex. Fast.
- *"What's the capital of Mongolia?"* → STT + tool router + Q&A model.
  This is where you wait. The router only decides "no tool" (its call is
  dropped at the first word of plain text it writes, well under a second
  warm), and a plain who/why/where question, a joke or a story skips it
  entirely.

The system doesn't feel uniformly slower. It feels instant for the
hundred things you say daily and thoughtful for the ones you say
occasionally. That is a much better trade than the raw numbers suggest,
and it's worth setting expectations with the household on exactly this
split.

A slow turn is never an endless one: speech recognition gets three times
the recording's length (20-40 s), and a turn that routes to a model gets
a cold load plus two calls, then the room apologises and listens again
([LINUX_HOST.md, "The voice turn watchdog"](LINUX_HOST.md#the-voice-turn-watchdog)).

### TTS: the one place local-first costs you something

`tts_engine` is `piper`, which renders every spoken response locally —
on this box, that means on the same CPU already doing Whisper and the
language models. Domovoi has no online voice to hand it to.

**It is rarely the bottleneck.** Piper is fast — a `medium` voice renders a
typical one- or two-sentence reply in well under a second on eight modern
cores — and it runs after the answer is already decided, so it lands at
the tail of the turn rather than in the middle of it.

If you measure otherwise, the `system` engine is cheaper still, at the
cost of a robotic voice. (On Linux it exists only if you installed
`espeak-ng` yourself; the installers don't, so on a server they set up it
isn't an option. See [LINUX_HOST.md](LINUX_HOST.md#1-the-system-voice-fallback-is-optional-on-linux).)

Piper's voice model downloads from Hugging Face once, on first render.
After that it is fully offline — which also makes it the rung that keeps
working when your internet doesn't.

### Measuring turn latency

Two different numbers, often confused:

**Model load** is logged, and is boot cost only:

```bash
journalctl -u domovoi-core | grep -iE "loading Whisper|Whisper ready"
```

The gap between those lines is how long Whisper took to load. The *first*
one also downloads the model from Hugging Face, so restart once and time
the second for a true figure.

The voice-identification encoder and the Piper voices load in the
background right after boot (the default voice at once, each room's own
voice when its satellite connects), so the first command after a restart
doesn't pay for them:

```bash
journalctl -u domovoi-core | grep "speech warm-up"
# speech warm-up: voice encoder ready in 0.7 s
# speech warm-up: Piper voice en_US-kristin-medium ready in 0.5 s
```

Ollama's model loads are the exception: they are boot cost only if the
models *stay* loaded, which is what [Memory budget](#memory-budget) is
about. A first question that takes most of a minute after a quiet
afternoon is that, not STT.

**Per-turn latency, stage by stage.** Every spoken turn logs one line,
with no transcript in it:

```bash
journalctl -u domovoi-core | grep 'turn timings'
# turn timings room=kitchen trigger=wake_word path=fast capture_audio_ms=2130
#   endpoint_silence_ms=1200 stt_ms=640 stt_wait_ms=0 identify_ms=41 route_ms=22
#   tts_first_ms=95 total_ms=190 speech_to_reply_ms=1390 stt=reused/1spec
#   window=10s whisper=small.en/cpu/int8/8t
```

`window=10s` means the transcript came from the
[10-second window](#short-commands-decode-on-a-10-second-window);
`window=30s`, from faster-whisper's own 30-second one (a long capture, or
a second hearing).

| Stage | What it measures |
|---|---|
| `capture_audio_ms` | how much audio the satellite sent (the length of the capture) |
| `endpoint_silence_ms` | the silence the satellite waited out after your last word before it stopped listening — `listen.silence_timeout`, give or take a frame |
| `stt_ms` | the Whisper call whose transcript the turn used — the number this page is mostly about |
| `stt_wait_ms` | how long the turn actually waited for that transcript after the satellite stopped listening (see below) |
| `identify_ms` | voice identification (which household member spoke); with a reused speculative transcript (one at least `voice_profile_min_utterance_sec` long) the voice embedding already ran right after that decode, so this is only the lookup |
| `route_ms` | the routing transaction: fast path or language model, the handler, the audit writes (a spoken Q&A answer: up to its first sentence, which starts playing while the rest is written) |
| `tts_first_ms` | the first sentence of the reply, synthesized and on its way to the satellite |
| `total_ms` | end of speech (the satellite's `utterance_end`) to the first reply audio |
| `speech_to_reply_ms` | your last word to the first reply audio: `endpoint_silence_ms + total_ms`. The number you feel. |

`total_ms` starts when the satellite decides you have stopped talking,
which is `listen.silence_timeout` (1.2 s by default) after your last word.
`endpoint_silence_ms` is that wait, when the core can know it: a satellite
reports its last voiced frame, and for one too old to do that it is worked
out from the timeout the satellite reported on connect; otherwise the two
stages that need it are missing from the line.

**Speculative transcription** (`speculative_stt_enabled`, on by default)
is why `stt_wait_ms` is usually far below `stt_ms`. The satellite streams
its audio as you speak, so at the first quarter-second pause the core
starts Whisper on what it has, while the satellite is still counting its
silence; at the end it uses that transcript only when nothing was said
after it (it counts frames — it never guesses). `stt=reused/1spec` on the
log line means it was used; `stt=full/…` means speech came after the copy
and the whole capture was transcribed after all. On this hardware that
takes the Whisper time out of every turn's wait up to the silence timeout:
with a 0.6-1.0 s decode and the 1.2 s default, the transcript is usually
ready when the satellite stops listening. Each pause somebody talks past
costs one extra decode of CPU (at most three per utterance); the summary's
`speculative` block counts how often the early transcript was used.

**Early commit** (`early_commit_enabled`, on by default) goes one step further for simple commands: when the
early transcript is a whole closed command, the core stops the satellite
listening without waiting out its silence timeout and answers. The core
logs each one:

```bash
journalctl -u domovoi-core | grep 'early commit'
# early commit room=kitchen trigger=wake_word tier=A hold_ms=350 silence_ms=840 frames=71
```

`silence_ms` is how long after your last word it stopped listening, which
becomes the turn's `endpoint_silence_ms`; the turn's log line carries
`early_commit=A/350ms`. Tier A (closed phrases like "pause the music",
"volume up", "what's playing") needs 350 ms of silence, tier B (a timer or
reminder with a duration, "volume 40", the clock, one-word commands) 650
ms (`early_commit_hold_a_ms`, `early_commit_hold_b_ms`). On a CPU-only
server a 30-second-window decode takes longer than either hold (small.en:
~0.9 s), so the transcript isn't ready until the satellite has stopped
listening anyway and early commit can't fire. The
[10-second window](#short-commands-decode-on-a-10-second-window) brings
that decode to ~0.25 s: the transcript is ready about 0.5 s after your
last word, the capture ends at the tier's hold, and the reply starts
roughly 0.15 s after that (`speech_to_reply_ms`). Expected: about
0.6-0.7 s for a tier-A phrase and 0.8 s for tier B on the 8-core AMD
mini PC — measured on a desktop through a simulated satellite, not
yet on the server — and only if the satellite's pause report arrives on
time. The decode must finish inside the satellite's own silence timeout
(0.78 s with `silence_timeout` 0.8): 240 ms for the pause plus ~280 ms of
decode leaves about 260 ms for the pause to be late. A satellite older
than 1.0.0 is later than that on a short command after the wake
greeting (300-420 ms measured), so short commands from it mostly won't
commit early until it is upgraded: see
[When the early transcript starts late](#when-the-early-transcript-starts-late).

Whatever is said after the capture ends is lost ("set a timer for ten
minutes … for the pasta" gets no label). A tier-A command can end at
about 0.5-0.6 s of silence and a tier-B one at 0.66 s, where the satellite
alone would have waited 0.78 s — a pause between those is the new risk.
When the person was still talking, the core logs `early commit … cut in on
speech` and records it on the turn: `post_commit_voiced_ms` (speech in
the frames already on their way when the satellite stopped — only the
first 30-90 ms) and `post_commit_resume_ms` — the satellite keeps listening, silently,
until its own silence timeout would have ended the capture
(`post_commit_listened_ms` says how far past the stop it heard) and
reports whether speech came back. The summary's `early_commit` block
counts them (`cut_in`), and `watched` says how many of the commits had a
satellite listening on: for the rest `cut_in` is a lower bound — a pause
longer than ~90 ms that was cut off is invisible. If a room sees cut-ins,
turn the room's **Stop listening early on a whole command** off
(satellite Listening settings), or `early_commit_tier_b` off for the
whole house.

The same stages are stored on each turn's `intents_log` row
(`timings`, a JSON column), and the dashboard's **Models**
page shows the recent medians under speech-to-text. For the whole
breakdown, per stage p50 / p95 / max:

```bash
curl -s http://localhost:6370/v1/stats/latency | python3 -m json.tool
curl -s "http://localhost:6370/v1/stats/latency?since=2026-09-28T18:00:00Z&room=kitchen"
```

Pass `since` as the time of your last restart when you are comparing
Whisper settings, so the numbers are all from the settings now running
(`whisper_seen` in the answer lists the settings the window covers).
`speculative` in the answer is `{turns, reused, decodes}`: turns that had
an early transcript, how many used it, and how many speculative decodes
were started; `early_commit` is `{turns, A, B, cut_in, watched}` for the
captures the core ended early (see above: `cut_in` is exact only for the
`watched` ones); `stt_window` is `{short, full, rechecked}`, the turns
decoded on each window and how many were heard a second time.

`intents_log.latency_ms` is **not** the whole turn. It is the router's
share only: its clock starts after speech-to-text has finished and stops
before any reply audio exists (for a spoken Q&A answer, at its first
sentence: the rest is written while that one plays). It is still the useful number next to
`matched_path`, which tells you whether a turn took a regex fast path or
went through the language models:

```bash
docker exec -i domovoi-postgres psql -U domovoi domovoi -c "SELECT at, room_id, matched_path, latency_ms, timings FROM intents_log ORDER BY at DESC LIMIT 10;"
```

Compare the two paths and you can see exactly what the LLM costs on your
hardware — which is the number that should drive your model choices, not
the table above.

#### When the early transcript starts late

The early transcript should start at the satellite's pause, about 240 ms
after your last word. `capture_timing.decode_start_ms` in the answer says
when it did (per turn it is on the row, and the turn's log line carries
`decode_start_ms=… pause_rx_lag_ms=… sat_start_backlog_ms=…`). When it is
well past 240, the other keys say who held it up:

* `sat_start_backlog_ms` / `sat_pause_backlog_ms` past a frame or two
  (30-60 ms): the satellite itself was behind — the person was talking
  while it was still busy, and the capture went out in a burst. A
  satellite older than 1.0.0 does this after every wake greeting (its
  wake model's reset is slow); upgrade it, and `sat_start_backlog_ms`
  should then read 0-60.
* `frame_lag_max_ms` / `pause_net_ms` high with no satellite backlog: the
  network held the frames up (Wi-Fi power save, a weak link) — or the
  core itself: frames and pauses are stamped when the core's receive loop
  reads them, so a stall of the core's event loop shows up here too. If
  every room lags at the same moments, it is the core, not the network.
* `decode_wait_ms` / `pause_to_decode_ms` high: the core — the room's
  decoder was busy with an earlier copy (its decode, or the voice
  embedding that follows it). `stt_decode_wait_ms` is the same
  wait for the turn's own decode, which `stt_ms` leaves out.

### The streaming fast lane

Every command still waits for the satellite's `listen.silence_timeout`
(1.2 s) and then for one Whisper decode, however simple it was. The fast
lane is a second, much smaller recognizer that follows each capture while
you are still talking (sherpa-onnx running a streaming NeMo FastConformer,
`domovoi/fast_lane.py`). When what it has heard so far is a complete
simple command, such as "pause the music", "volume up" or "set a timer
for ten minutes", and the room has then been quiet for a moment, it knows
the command well before the satellite stops listening.

For now it only runs in **shadow mode**: it writes down what it would
have done and whether Whisper agreed, and every reply is exactly what it
would have been without it. Those records decide whether it may ever act.

Turn it on. Domovoi does not install the recognizer, sherpa-onnx: its wheels on PyPI (and `sherpa-onnx-core` under them) compile in
espeak-ng, GPL-3.0, for their own text to speech, and Domovoi's own
dependencies are permissive only. Build sherpa-onnx with
`SHERPA_ONNX_ENABLE_TTS=OFF` (the Android app's copy is built that way:
`android/native/sherpa-onnx/README.md`), or install the PyPI wheel
knowing what it carries:

```bash
pip install "sherpa-onnx>=1.13.8,<2"      # the PyPI wheel: includes espeak-ng (GPL-3.0)
python -m domovoi.fast_lane fetch         # optional: the 103 MB model now
```

then `FASTLANE_MODE=shadow` in `domovoi/.env` and a restart, or
Settings → System → Advanced → Speech-to-text → *Fast lane* → **shadow**, which
applies at once. The model downloads on first enable into
`~/.domovoi/models/fastlane/` from the sherpa-onnx project's GitHub
releases, checked against a pinned SHA-256 (and its files again on every
load). It is NVIDIA NeMo's
`stt_en_fastconformer_hybrid_large_streaming_80ms` (CC-BY-4.0) in
sherpa-onnx's int8 export. Without sherpa-onnx, shadow mode logs once that
the lane is unavailable and nothing else changes.

What it commits on, and after how much quiet:

| Hold | Commands |
|---|---|
| 350 ms | Closed phrases: pause / resume / stop the music, next / previous song, volume up / down, what's playing, how long is left on the timer, hang up, next / previous chapter, the wifi, server and voice questions, play / shuffle my favorites |
| 650 ms | A number, a duration or a label: set a timer, cancel or stop the timer ("... for the pasta"), set the volume to N, skip N seconds, a calculation; the clock ("what time is it" can become "... in Tokyo"); phrases that can start a question ("what was that ... song", "what are my reminders ... for tomorrow", "how many albums ... does Adele have", "what's this book ... about"); a bare word ("stop", "pause", "next") and "go back", which often start a longer command |
| never | Open slots (`play ...`, `remember ...`, `announce ...`), a reminder's message, a reminder with no task yet ("set a reminder for 10 minutes", which "... to call mom" can follow), plugin commands, anything for the language model |

What you see: one line per turn it would have acted on,

```bash
journalctl -u domovoi-core | grep fastlane
# fastlane would commit music._pause_from_match at +391ms (806 ms before
#   utterance_end, hold 350 ms) in room=kitchen; lane heard 'pause the
#   music'; whisper later said 'Pause the music.'; agree=True
```

plus a "fastlane missed ..." line when Whisper heard a command the lane
could have taken but didn't (or "fastlane had not decided ..." when the
core's own early commit stopped listening first: `fastlane_preempted`, not
a miss). The turn's `intents_log.timings` carries
`fastlane_seen`, `fastlane_ms` (your last voiced frame to the lane's
decision), `fastlane_lead_ms` (how long before the satellite's
`utterance_end` it came), `fastlane_agree`, `fastlane_after_ms` (speech
that came after the decision: a real commit would have cut you off),
`fastlane_cpu_ms`, and the lane's own text and path. The latency summary
counts them without the text:

```bash
curl -s http://localhost:6370/v1/stats/latency | python3 -m json.tool   # the "fastlane" block
docker exec -i domovoi-postgres psql -U domovoi domovoi -c "SELECT at, room_id, transcript, timings->>'fastlane_text' AS lane FROM intents_log WHERE timings->>'fastlane_agree' = 'false' ORDER BY at DESC LIMIT 20;"
```

**Measured on a desktop development PC** (i9-14900KF, 333 Piper-TTS command clips in
nine voices shaped like a satellite capture; not yet on a CPU-only
server, and TTS voices are not a household):

| | |
|---|---|
| Last word to the lane's decision, 350 ms hold | p50 0.39 s, p95 0.63 s (real-time, one room); 0.41 / 0.67 s with three rooms talking at once |
| Last word to the lane's decision, 650 ms hold | p50 0.66 s, p95 0.69 s |
| CPU, one worker thread | real-time factor 0.16 (0.13 with 2 threads): about a sixth of one core per room while someone talks, nothing when nobody does; ~0.4 s of CPU per command |
| The rest of the core | sherpa-onnx lets go of Python's lock while it decodes, so the core's event loop keeps running: its longest gap stayed under 1.5 ms with the lane following one or three rooms, apart from a single 10-34 ms gap per run. The lane also stops decoding a room at its `utterance_end`, the moment Whisper starts on that room's audio |
| Memory | +200 MB for the model, +7 MB per room talking; loads in about 1 s |
| Commits right | 181 of 182 on the single commands (the one miss: "what's *by* plus three") |
| Commands caught | 181 of 252 single commands (72%; the 252 include 9 reminders it never takes). The rest were misheard and would simply have waited for Whisper. For scale: Whisper tiny got 211 of the 252 right, large-v3 77 of 84 on three of the voices |
| Mid-command pauses | "set a timer for ten minutes ... for the pasta" with a 700 ms pause committed early in 7 of 9 clips, which is what a 650 ms hold does; "stop ... the timer", "next ... chapter" and "what time is it ... in Tokyo" waited correctly |

So if it were allowed to act, a command it catches would start answering
about 0.6-0.8 s after the last word on the 350 ms hold and 0.9-1.1 s on
the 650 ms one (its decision plus roughly 0.25-0.45 s for voice
identification, routing, the first sentence of speech and the satellite
starting to play), against 1.2 s plus a Whisper decode plus the same
0.25-0.45 s today.
The lane uses one worker thread for every room; `fastlane_cpu_threads`
(default 1) is what it may use.

---

## Memory budget

Ollama only holds a model resident for as long as the request's
`keep_alive` says, and Ollama's own default is **5 minutes**. On a CPU host
that is the difference between a quick answer and a painful one: after a
quiet spell the next question pays a full cold start — reloading the
model and re-prefilling the tool schema for every registered handler
(~3k tokens with a couple of dozen handlers). Measured on an all-CPU AMD
mini PC, same question both times:

| "what is the capital of mongolia" | |
|---|---:|
| Cold — models unloaded | 53.6 s |
| Warm — models resident | 3.7 s |
| Any fast-path turn (regex, no LLM) | 0.02 s either way |

Domovoi therefore sends its own `keep_alive` on every Ollama call.
`ollama_keep_alive` (dashboard → **Models** → *Keep models loaded for*)
controls it and defaults to `24h`. Use `-1` to keep the models loaded
until Ollama itself restarts, or `0` to unload after every reply. It's a
hot setting: the next turn uses the new value. On a box with a GPU that
also does other work, a shorter value hands the VRAM back sooner.
*Keep tool-routing model loaded for* (`ollama_tool_keep_alive`) gives the
router its own value; blank uses the one above. The dashboard's text chat
sends the same value when it talks to one of the two voice models, so a
chat can't hand them back to Ollama's 5-minute default; any other model
(the vision one) unloads on Ollama's schedule.

`keep_alive` keeps a model loaded once it is loaded. Loading it is the
other half: Domovoi loads both voice models itself, in the background, when
the core starts and again after a model, keep-alive or context-window
change (`ollama_warmup`, dashboard → **Models** → *Load models ahead of
time*), router prompt included, so the first question after a restart is a
warm one. The router prompt is read again at every boot and after a plugin
is installed, enabled, disabled or removed even when the models are
already loaded: a deploy that changed a tool's schema would otherwise leave
the whole ~3.4k-token prompt (~45 s here) to the next routed question. When a question does find a model unloaded anyway (Ollama
restarted, or another model pushed it out of memory; Ollama's `/api/ps`
doesn't list it), that call gets `ollama_load_timeout_sec` (300 s) instead of the ordinary
`ollama_timeout_sec`, so a slow load never ends in "my language model isn't
answering". A model that isn't installed at all (Ollama's `/api/tags` doesn't
list it: never downloaded, or deleted) is never "woken": the router model is
skipped, and a question hears "The AI for answering questions isn't installed
yet — an admin can add it in Settings, Models."

A spoken question that has waited about 3 seconds from the start of
routing with no word of the answer yet hears one short line, once per
question (`ollama_cold_start_notice`, on by default; `domovoi/interim.py`):
"Just a moment, I'm getting ready." when `/api/ps` showed the model wasn't
loaded, "One moment." when it was (a long prefill, a busy CPU) or when
Ollama couldn't be asked. An answer that starts sooner hears nothing first.
Commands answered on a fast path (timers, music, announcements) never wait
on a model and never hear it; typed and away chat show nothing for it.

The lightest box of all runs no language model: **AI chat and questions**
off (Settings → Chat & AI → Models, `AI_FEATURES=false`, or No at the installers'
question) leaves only the fast paths, Whisper and Piper, and saves the
6.4-9.1 GB of models and the memory they take while loaded
([FAQ](FAQ.md#is-ai-optional)).

If you'd rather manage this on the Ollama side, blank out
`ollama_keep_alive` so Domovoi sends nothing (a per-request value
overrides the server's default, so the two would otherwise fight) and
set the default in Ollama's systemd unit instead:

```bash
sudo systemctl edit ollama
```

```ini
[Service]
Environment="OLLAMA_KEEP_ALIVE=-1"
```

Either way, the budget below assumes the models stay resident — that is
the point. On a 24 GB machine, a rough accounting:

| | Approx. |
|---|---:|
| The OS — Windows 4–6 GB, headless Linux 1–2 GB | 1–6 GB |
| Containers — Postgres, SearXNG, one MPD per room (add ~1 GB for Docker Desktop itself if you run the server natively on Windows; the installer's distro uses Docker Engine, counted in the memory it is given) | 1–3 GB |
| Whisper `small.en` int8 | ~1 GB |
| `llama3.2:3b` | ~2.5 GB |
| `qwen2.5:7b` | ~5 GB |
| or `qwen3:8b` (4–8k context) | ~6 GB |

That leaves real headroom, and a headless Linux host hands you several GB
more of it than Windows does. Swap in `qwen2.5:14b` (~9 GB) and it gets tight
once you have several rooms, each with its own MPD container — another
argument for the 7B.

The context window is part of each model's footprint while it is loaded:
at 32k tokens `llama3.2:3b` alone is ~6 GB and `qwen3:8b` ~10 GB, so leave
`ollama_num_ctx` / `ollama_tool_num_ctx` at their 8192 default (and the
server's `OLLAMA_CONTEXT_LENGTH` at 4-8k) on a 24 GB box. And a third model — the
dashboard's vision model, or Letta's — needs its own room: loading it is
what makes Ollama unload a voice model whatever `keep_alive` says. The
default vision model, `qwen3-vl:2b-instruct-q4_K_M`, took ~3.2 GB while
loaded in a test at a 4096-token window; the 8192 that chat gives a
message with pictures (`ollama_vision_num_ctx`) adds a few hundred MB.

If the box has less than 16 GB, run one Ollama model: point
`ollama_model` and `ollama_tool_model` at the *same* small model and
accept weaker routing.


### Answers at once

Ollama answers one request per model at a time unless told otherwise, so
a question asked out loud would wait behind a chat reply or a bedtime
story being written. Three things keep voice first:

- **One queue, voice first.** Every request that makes Ollama generate
  takes a slot in the core's queue first (`domovoi/model_slots.py`): a
  spoken turn's calls (a room, the phone's mic) before typed chat (the
  dashboard, the phone, the away chat), typed chat before background work
  (stories, photo and video descriptions, scans, letters, chat titles,
  long documents, the memory pass, the news briefing, a plugin's request
  through `sdk.http`). No new background request starts while a voice or
  typed one waits. The dashboard is a separate process: it asks the core
  for its slot over a held-open request with a secret only it can read
  (the household's device token isn't accepted there), and goes ahead
  without one if the core can't be asked. A voice turn never waits
  behind the dashboard's holds in the queue. A request already running is
  never stopped by the queue. With one slot, typed and background
  requests also wait while a spoken turn is under way (at most 30 and
  60 s), so the turn's answer doesn't queue behind them after its routing
  call; a phone's typed turn is never held up by its own turn. With two
  or more, one slot is always kept for voice (typed and background hold
  the rest together, so Ollama is never sent more than it answers at
  once); with three or more, background leaves one of those to typed
  chat too, and with two, a typed message waiting behind background work
  goes ahead after 10 s.
- **The core makes room.** A background model call is also stopped
  before its first word when a voice turn starts, and sent again after the
  turn; a chat reply already on screen is never stopped.
- **Ollama answers several requests at once where the house has room.**
  The installer sets a first `OLLAMA_NUM_PARALLEL` by hardware (the table
  below); after that the core decides it while it runs.

**How the core decides (Automatic, the default).** Every 5 minutes, and
within seconds after the setting or a voice model changes, the core
measures where Ollama runs (the box itself on a Linux server; the Linux
VM inside the Windows installer's WSL distro, whose memory is the share
Settings → System → Health → **This PC** sets):

- total memory: under 22 GiB stays at 1 (the floor tier, as before), 2
  from there, 3 from 44 GiB;
- free memory (`MemAvailable`) against what more slots would take: one
  more context window for each voice model per extra slot (the figures
  below), plus the weights of a voice model that isn't loaded yet. It
  keeps 2 GB free after that (4 GB to go up a number, so it doesn't flip
  back and forth), and under 1 GB free it drops to 1;
- processor cores: one slot per 4 physical cores while the models run on
  the processor (threads don't count: an 8-core, 16-thread mini PC gets
  2; inside WSL, never more than the VM's processors);
- on a GPU box whose voice models sit on the card (`/api/ps`), the card's
  free memory instead (`nvidia-smi`); 4 there is kept where the installer
  gave it. A voice model that isn't loaded there must still fit beside the
  loaded one (its weights and its windows), or the number comes down:
  otherwise the two swap in and out on every turn (a 12 GB card can't keep
  both at 4). A check that finds the voice models unloaded can't tell card
  from processor and never lowers the number.

**A card that can't hold both voice models.** The core watches what
`/api/ps` lists beside the model it used last (`domovoi/model_fit.py`):
when a voice model used moments ago is gone and the other one sits on the
card instead, three times over, the two don't fit together. Where
Automatic restarts Ollama it then goes to 1 at once, and stays there until
a voice model or a window changes, for a day, or until Domovoi restarts. If that isn't enough (or can't be
done), the house check and the Models page offer the smaller routing
model; nothing switches or downloads it by itself. A new install on a card
too small for the standard router starts with the smaller one, and one
whose card can't take the windows of several slots starts with fewer.

A new number must come out the same on two checks in a row. Going down,
the core's own limit drops at once; either way the core then asks a small
root helper to write the number into Ollama's unit and restart Ollama
([LINUX_HOST.md, "How many answers at once"](LINUX_HOST.md#how-many-answers-at-once)),
only while nothing holds a slot and only when systemd says the helper is
watching, and loads the voice models again after. Ollama is restarted at
most once an hour; memory running low, or the setting changed by hand,
restarts it at once, and a core restart doesn't reset that hour. Typed and
background requests wait out the restart; a spoken question asked during
it waits up to 45 s for the models to come back instead of failing. The core never lets more through than the number Ollama
runs with.

**Settings → Models → Answers at once** shows the line ("Running 2
requests at once", "1 at a time: not enough memory", "1 at a time: not
enough processor cores") and sets it: **Automatic**, or a fixed **1**,
**2** or **3** (`ollama_parallel` in `.env`). Where Domovoi doesn't run
Ollama (`--ollama-url`, an Ollama the household set up, the Mac
installer's Ollama on the Mac) nothing is restarted: Automatic leaves the
number to that Ollama, and 1, 2 or 3 sets only how many the core lets
through at once.

Each extra slot costs one more context window of working memory for
every loaded model: about 144 KB a token, so with the Q&A and routing
models loaded at Domovoi's default 8192-token windows a slot is roughly
**2.3 GB** (about **1.1-1.2 GB** with both set to 4096). So a 24 GB box
gets one answer at a time with the defaults and two with both windows at
4096; 32 GB gets two either way. On a CPU, two answers at once also share the
processor, so each comes a little slower while both run; a voice turn
still starts at once instead of waiting.

| Box | `OLLAMA_NUM_PARALLEL` | Why |
|---|---:|---|
| Under 24 GB | 1 | The floor tier's models and the voice models already fill it. |
| 24 GB or more (the standard tier) | 2 | One slot for voice beside one chat or story: about 1.2 GB more. |
| 48 GB or more | 3 | Room for two background answers and voice: about 2.3 GB more. |
| NVIDIA GPUs whose memory, less 1.5 GB per card, holds the models (about 9.4 GB) plus four windows | 4 | The windows live on the cards, so the box's memory isn't spent. |

The installer's first number: a box steps down a number while its memory
is under the standard tier's line (22 GiB) plus the extra slots' cost, so the larger windows never
squeeze the voice models: a 24 GB box with an 8192 routing window stays at
1. The GPUs are judged by each card's total memory as Ollama reports it
at its start, less 1.5 GB kept back per card for the desktop, the speech
model or an image generator, never by what happened to be free at that
moment, so the number doesn't change from one update to the next. A unit
that already has 4 keeps it until the cards could no longer hold the
models plus two windows. A GPU box gets its 4 at the update after Ollama
has first started there. The setting is written by the installer and by
every update's re-provision, which restarts Ollama only when the unit's
text changed; once the core has set a number itself, the installer and
updates keep it. On a Mac server, Ollama's setting comes from the Mac
installer, by the Mac's memory: the same 1, 2 and 3, and 4 on a Mac of
64 GB or more (the models and their windows share the Mac's unified
memory with the VM, so 4 waits for the room a GPU box gets from its
cards). Setup, a repair and a Mac update each write it into Ollama's job.

---

## What about the integrated GPU?

Tempting, and mostly not worth it yet.

If a Linux server has AMD or Intel graphics and no NVIDIA card, the Models
page and the wake-word training card say so: speech recognition and
wake-word training can't use it. (On Windows and macOS, Domovoi's Linux
system can't see which card the computer has, so nothing is said there.)

- **Whisper / faster-whisper** goes through CTranslate2, which supports
  CUDA and CPU. Not ROCm, not Vulkan, not Intel Arc. Your iGPU cannot run
  Whisper here regardless of how capable it is.
- **Ollama** can use some AMD and Intel integrated graphics via ROCm or
  Vulkan backends, with real caveats: many iGPUs aren't on the supported
  list and need environment-variable overrides, support varies sharply by
  driver and OS, and an iGPU shares the same system RAM anyway — so you
  gain compute, not capacity. Support is meaningfully better on Linux than
  on Windows, if that's your host — see [LINUX_HOST.md](LINUX_HOST.md).

If you want to try it, `ollama_url` is a dashboard setting
(Settings → System → Advanced → *Connections*), so nothing stops you pointing Domovoi at any Ollama
that works, on this box or another. Just don't make it a prerequisite for
your install going live. Get the system running on CPU first, then
experiment.

---

## Splitting the load across two machines

If there's another machine on the network with a real GPU — a gaming PC,
say — you don't have to move Domovoi onto it. Point the CPU-host install
at its Ollama:

1. On the GPU machine, make Ollama listen beyond localhost
   (`OLLAMA_HOST=0.0.0.0:11434`) and pull the models there.
2. On the Domovoi server: Settings → System → Advanced → *Connections* → `ollama_url` →
   `http://<gpu-machine>:11434`.

Now LLM work runs on the GPU while STT, TTS, satellite WebSockets, and
everything real-time stay on the always-on box. Whisper stays on the
Domovoi server's CPU either way — there's no setting to send STT
elsewhere.

The obvious cost: Domovoi's language answers now depend on a second
machine being awake. Fast-path commands don't, so the house degrades
gracefully rather than going dark.

---

## Another kind of model server (OpenAI-compatible)

Domovoi can use a server that speaks the OpenAI API instead of Ollama:
vLLM, llama.cpp's server, LM Studio, LocalAI, or a hosted service. It can
be on the same computer, on your home network, or on the internet.

**Settings → Chat & AI → Models → Where the AI runs** (admin): choose
*OpenAI-compatible server*, type the address (with or without `/v1`) and
the API key if it has one, **test connection**, choose the models, save.
It takes effect at once; **Ollama (the usual)** switches back, and your
Ollama model choices are as you left them.

* **Models:** one for questions and chat, one that works out commands (the
  same one if you leave it), and one that reads pictures (none if you leave
  it: pictures aren't read).
* **Commands** said in your own words need a server and model with *tool
  calls* (vLLM: `--enable-auto-tool-choice`; llama.cpp: `--jinja`). Without
  them Domovoi still answers questions and follows its usual phrases, and it
  never guesses an action.
* **Not there:** installing and removing models, which models are loaded,
  keeping them loaded, context size and the thinking switches
  (`ollama_keep_alive`, `ollama_num_ctx`, `ollama_think`): set those on the
  server.
* **What its model can start:** timers and reminders (not cancelling them),
  adding to and reading lists, the time, sums, the calendar, news headlines,
  finding and counting music, and music in the room you're in. Not calls,
  drop-ins, announcements, chat mode, printing, documents, saving or
  forgetting memories, settings, or any add-on's tools: say the usual phrases
  for those. The same holds for an Ollama on another computer
  (`ollama_url`) and for Ollama cloud models. It can't add to a list shared
  with a friend's house, and the room doesn't listen for an answer to a
  question it leads to. No model, this computer's included, starts a drop-in or
  chat mode: only your words matching the direct phrases, or a tap.
* **Still on Ollama:** add-ons (plugins) that use a model, and chat voice
  mode.
* **Privacy:** what you say and type goes to that server, with chats,
  documents you ask about, what Domovoi remembers about who is asking and,
  if you choose a picture model, pictures. The photo library, home videos (their
  pictures, the words said and the file names) and scanned pages are only
  sent to a server on your home network. Speech recognition and the voices
  stay on the Domovoi server. See [INTERNET.md](INTERNET.md).
* **The key** is kept in `domovoi/.env`, is never shown again, and is sent
  only to the address it was saved for. A new address needs it typed again,
  and switching back to Ollama removes it.

---

A model that runs on the internet, an Ollama cloud model included, is sent
nothing until an admin agrees to it, even one chosen before an update, and is
not used at all with the internet answer **No**.

---

## When to reconsider

Go find a GPU if, after tuning:

- Transcription of normal room-distance speech takes more than ~1.5 s and
  you've already tried `small.en`.
- Routing accuracy on 7B is bad enough that Domovoi does the wrong thing
  often, and 14B is too slow to be the fix.
- You want chat mode, which is not a CPU feature.

Otherwise the CPU host is a legitimate deployment, not a compromise you're
tolerating.
