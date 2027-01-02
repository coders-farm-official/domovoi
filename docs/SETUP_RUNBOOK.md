# Day-one setup runbook

Bringing up a brand-new Domovoi system, in order, from unboxed hardware to
a house you can talk to.

The [README's First install](../README.md#first-install) is the quickstart —
the commands, nothing else. This is the runbook: the same commands with
the ordering, the verification gates, and the decisions that are painful
to change later. If you're setting up your first system, work through this
page and let it send you into the deeper docs at the right moments.

**Budget roughly an evening for the server and the first satellite, then
20–30 minutes per additional room.** The first satellite is where you'll
learn the quirks of your particular mic board; the rest are repetition.

**Three ways to bring up the server.** On a **Windows 11 PC**, run
`DomovoiSetup.exe` ([the Windows installer](WINDOWS_HOST.md)): it
installs the whole server for you and ends with a setup code. On an
**Ubuntu 26.04 box** (or Debian 13, Linux Mint 22, Pop!_OS 24.04:
[which systems](LINUX_HOST.md#which-distro)), one command does Steps 1 and 2 in one run
([LINUX_HOST.md, One command](LINUX_HOST.md#one-command); it runs
`scripts/linux/provision.sh`, which you can also
[run yourself](LINUX_HOST.md#or-run-the-install-script-yourself)).
Either way, skip to [Step 3](#step-3--claim-admin-and-configure-for-your-hardware):
both already set the CPU values from [CPU_HOST.md](CPU_HOST.md), start the
services at boot, and update from **Settings → System → About & updates**. Steps 1 and
2 below are the by-hand route, for developing Domovoi or for a machine
neither tool covers.

Related: [Satellite hardware](SATELLITE_HARDWARE.md) (parts and tour) ·
[`satellite/PROVISIONING.md`](../satellite/PROVISIONING.md) (the canonical
per-Pi checklist) · [Running without an NVIDIA GPU](CPU_HOST.md) ·
[Running the server on Linux](LINUX_HOST.md) ·
[Troubleshooting](TROUBLESHOOTING.md)

---

## Table of contents

- [Step 0 — Before you touch anything](#step-0--before-you-touch-anything)
- [Step 1 — Server prerequisites](#step-1--server-prerequisites)
- [Step 2 — Bring up the server](#step-2--bring-up-the-server)
- [Step 3 — Claim admin and configure for your hardware](#step-3--claim-admin-and-configure-for-your-hardware)
- [Step 4 — First voice turn](#step-4--first-voice-turn)
- [Step 5 — The first satellite](#step-5--the-first-satellite)
- [Step 6 — Verify the room end to end](#step-6--verify-the-room-end-to-end)
- [Step 7 — The rest of the fleet](#step-7--the-rest-of-the-fleet)
- [Step 8 — Make it yours](#step-8--make-it-yours)
- [Reusing satellite hardware from a previous system](#reusing-satellite-hardware-from-a-previous-system)
- [Before you call it done](#before-you-call-it-done)

---

## Step 0 — Before you touch anything

Four decisions that are annoying to reverse:

**Room names.** A room *is* a satellite, and its `room_id` becomes the
name of its MPD container, its database row, and the word you say out
loud. Pick short, spoken-friendly, permanent ones now: `kitchen`,
`bedroom`, `office` — not `pi-01`. You will say "play music in the
kitchen" several times a day for years.

**Where the server lives.** It needs to be always-on, on wired Ethernet if
at all possible, and physically somewhere fan noise doesn't matter.
Satellites look for the server by name first (`domovoi.local`, or the
name the server tells them), then at the address that worked last time,
and follow it if its address changes — so a **DHCP reservation** for the
server is a convenience, not a requirement. If you make one, make it on
the router, not as a static address on the box.

**How much disk your media will want.** Domovoi itself is ~15–20 GB with
all default models (less if you're following [CPU_HOST.md](CPU_HOST.md) and
running smaller ones). Your music, podcasts, and audiobooks sit on top of
that with no ceiling. Work out where that lives before you fill the boot
drive. See the README's [Disk footprint](../README.md#disk-footprint).

**Will the server have internet after setup?** Setup itself needs it:
packages, Docker images and models all download. After that Domovoi works
with or without it, and your voice never leaves the house either way.
Domovoi asks the question itself in Step 3, right after you claim admin,
and the answer sets the defaults of the online extras:

- *Yes, always:* web answers (the search helper starts by itself), other
  names for artists, podcast downloads, song recognition once it has a key.
- *Sometimes:* the same, minus automatic podcast downloads.
- *No, keep everything in the house:* the server contacts nothing outside
  your network; online features are greyed.

The part that's hard to undo is the downloading: the first time Domovoi
needs something it can only fetch online is usually the day the line is
down. What each answer switches, and what to download first, is in
[INTERNET.md](INTERNET.md).

Then inventory what you actually have, because it changes which path you
take:

| Check | Why it matters |
|---|---|
| Does the server have an **NVIDIA GPU**? | If not, read [CPU_HOST.md](CPU_HOST.md) before Step 3 — you'll change four settings. |
| Windows or **Linux** server? | Windows 11: the installer ([WINDOWS_HOST.md](WINDOWS_HOST.md)), or by hand. Linux: the install script, or by hand ([LINUX_HOST.md](LINUX_HOST.md) has the steps and the systemd units). Either way, rejoin here at Step 3. |
| Which **mic board** is on each satellite? | The 2-Mics HAT and the XVF3800 array are genuinely different builds. The HAT also has a V1/V2.0 codec trap — identify it *before* flashing ([PROVISIONING §0](../satellite/PROVISIONING.md)). |
| **Pi Zero 2 W or a bigger Pi?** | Zero 2 W with an XVF3800 needs a true **OTG adapter**, not a plain cable, and a `cmdline.txt` fix. Pi 3/4/5 need neither. |
| **Stereo powered speakers?** | On the XVF3800, budget a **mono→stereo adapter** per room (see below). |

---

## Step 1 — Server prerequisites

> **On Linux?** [LINUX_HOST.md](LINUX_HOST.md) replaces this step and the
> next one — different packages, Docker Engine instead of Docker Desktop,
> and a virtualenv. Come back at
> [Step 3](#step-3--claim-admin-and-configure-for-your-hardware).
>
> **Used the Windows installer or the Linux script?** They did this step
> and the next for you. Go straight to Step 3.

Install these before cloning anything:

- **Python 3.11+**
- **Docker Desktop** — start it and let it finish initializing. Postgres,
  migrations, SearXNG, and every room's music daemon live here.
- **[Ollama](https://ollama.com)**
- **Git**

Pull the language models now, because it's the slowest step and it can run
while you do everything else:

```bash
ollama pull llama3.2:3b
```

```bash
ollama pull qwen2.5:14b
```

> **On a CPU-only server, pull a smaller tool model instead of the 14B**
> (`qwen2.5:7b` or `qwen3:8b`): about half the size and roughly twice the
> speed. [CPU_HOST.md](CPU_HOST.md) compares them. You can pull the 14B
> later and switch with no restart.

---

## Step 2 — Bring up the server

From wherever you keep code:

```bash
git clone https://github.com/coders-farm-official/domovoi
```

Everything below runs from the **repo root** — the directory holding
`pyproject.toml`. This matters; `pip` and `pytest` both resolve packages
relative to it.

```powershell
pip install -e ".[real-clients]"
```

(On a Linux server, install from the hash-pinned lock instead:
[LINUX_HOST.md, Install](LINUX_HOST.md#install). Add `dev` to the extras
only on a machine that runs the test suite.)

On an **NVIDIA host**, add the CUDA runtime wheels. They live in their own
extra so CPU-only machines don't pull ~2–3 GB they'll never load:

```powershell
pip install -e ".[cuda]"
```

```powershell
pip install --no-deps -r requirements-no-deps.in
```

That last line installs `faster-whisper` without PyAV, which it declares
but Domovoi never uses ([`requirements-no-deps.in`](../requirements-no-deps.in)
says why). Voice identification needs nothing more: since 1.3.0 it runs a
25 MB ONNX model that the core downloads on its first start (pinned, into
`~/.domovoi/piper_voices`), with no torch.

Now the one-shot bootstrap — Postgres, migrations, and the core service:

```powershell
./domovoi/scripts/dev.ps1
```

(`./domovoi/scripts/dev.sh` under bash or git-bash.)

Leave that running and start the dashboard in a **second terminal**:

```powershell
./web/scripts/dev.ps1
```

(`./web/scripts/dev.sh` under bash.)

These are two separate long-lived processes and both need to stay up. The
core (`:6370`) owns everything real-time; the dashboard (`:6369`) serves
the UI and proxies admin actions to the core.

> **Gate — don't move on until:** `http://<server>:6369` loads in a
> browser, and its health indicator isn't reporting a degraded database.
> If the dashboard loads but reports degraded, the core or Postgres isn't
> up; check the first terminal.

<details>
<summary>What <code>dev.ps1</code> actually does, if you'd rather run it by hand</summary>

```powershell
python -m domovoi.env_bootstrap      # first run only: .env with a random Postgres password
cd domovoi
docker compose up -d postgres        # Postgres 16, 127.0.0.1:6432 (loopback only)
docker compose run --rm flyway       # schema migrations
cd ..
python -m domovoi.main               # core on :6370
```

Run `env_bootstrap` *before* the first `docker compose up`: Postgres takes
its password from `domovoi/.env` when it initialises its volume, and the
core connects with the same value. If a `.env` already exists the command
does nothing (prints "left untouched").

One thing `dev.ps1` deliberately leaves out, and one it does only
sometimes:

- `docker compose run --rm flyway-test` — migrates the **test** database.
  You only need it to run `pytest`, so it's not part of a normal boot.
- `docker compose up -d searxng` — the metasearch proxy behind web
  answers: the weather, scores, prices and current events ("Should I
  check that online?"), "double-check that", and news feed discovery.
  Bound to `127.0.0.1:6888`, so the LAN can't reach it. `dev.ps1` starts
  it when the internet question is answered **Yes** or **Sometimes**, and
  saving either answer in the dashboard starts it too; Docker brings it
  back after reboots by itself (`restart: unless-stopped`). Want to answer
  before the first start? `python -m domovoi.env_bootstrap --internet
  always` (or `sometimes`, `never`) instead of the plain bootstrap line.

Also note the core builds the `domovoi-mpd:latest` image lazily on first
startup, so your first boot is slower than every subsequent one.
</details>

---

## Step 3 — Claim admin and configure for your hardware

On first boot the core writes an **8-word setup code** to
`~/.domovoi/setup-code.txt` in the home of the user it runs as. Read it
there (`cat ~/.domovoi/setup-code.txt` as that user). The core also prints
it when you started it in a terminal; run as a service, it never prints
the code, so it stays out of the journal. The journal gets one line
saying where the file is.

**From a phone (1.5.0):** wherever the code is shown, a QR code is shown
with it: under the core's terminal banner, on the Windows installer's last
page (**Set up from a phone**), and from
`python -m domovoi.setup_qr` run as the core's user in a terminal (the
Linux installer's last message gives the exact command). Scan it with a
phone on the same network: it opens the dashboard with the code already
in the setup code field; choose the admin password there. The code rides
in the address's `#` part only, which never reaches the server, and the
page clears it from the address bar
([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#how-the-credential-works)).

Open the dashboard: while nobody has claimed it, every page opens a
welcome that asks for the code (it is also under **Settings → System →
Advanced → Admin → "set up admin"**). (With the Windows installer,
Setup's last page shows the code and its **Open Domovoi** button opens
this dialog for you; there is no shell inside
its distro to read the file from. A lost or expired code: run Setup again,
see [WINDOWS_HOST.md](WINDOWS_HOST.md#when-something-goes-wrong).)
Enter the code, choose a password. The code file is deleted the instant
setup completes. The dialog then asks **Will this Domovoi have internet?**
— answer with your Step 0 decision, or **Decide later** (the Home page
keeps a reminder until someone answers).

Day-to-day use doesn't need a login — the password gates the risky
surface: plugin installs, configuration, credentials. Locked out later?

```powershell
python -m domovoi.main --reset-admin
```

On a claimed house that changes nothing by itself: run in a terminal, it
shows a one-time code (15 minutes, one use, five tries). Open the dashboard
from your home network, choose sign in, then **Forgot password?**, and type
the code and a new password. The old password works until then, and phones
and rooms stay connected. On a Windows install use the tray icon instead
([how](WINDOWS_HOST.md#forgot-the-admin-password)); a Mac install can't reset
it yet.

### Now tune for your server

**If your server has no NVIDIA GPU, do this before anything else.** Open
[CPU_HOST.md](CPU_HOST.md) and apply its settings table — four values in
Settings → System → Advanced and Models. (Skip this if you used the installers: they
set them.) The default `whisper_device = cuda` can't load
on a machine without one: the core then falls back to `small.en` on the
CPU (`whisper_cpu_fallback_model`) and the Models page shows a banner until
you set the CPU values yourself. `whisper_compute_type` defaults to `auto`,
which follows the device, so setting `device = cpu` is enough.

Whisper settings are restart-tier: change them, then restart the core.
Ollama model settings are hot and take effect on the next turn.

### Tell it about the internet

If you chose **Decide later**, answer now: **Settings → Privacy → Internet**. The
page also shows which settings follow the answer and which you set
yourself. Then, before you add music or build satellites:

- **Yes, always, or Sometimes:** do
  [the items that stay yours](INTERNET.md#if-your-domovoi-will-have-internet):
  your town for local news, an AcoustID **application** key for song
  recognition (Settings → System → Advanced → Library → **AcoustID key**, or
  `ACOUSTID_API_KEY` in `domovoi/.env` and a restart), your radio market. Tracks the server looked at before it had a key are tried
  again by themselves, so the order doesn't matter.
- **No:** work through
  [Before you disconnect](INTERNET.md#before-you-disconnect) while the
  line is still there, then answer **No**.

---

## Step 4 — First voice turn

**Before you build a single satellite**, confirm the server's brain works.
This isolates the whole class of "is it the Pi or is it the server?"
problems you'd otherwise hit blind.

Post text straight at the core's **`/v1/intent`** endpoint. That is the
same router the satellites drive — it runs fast paths, handlers, and the
tool model, and writes an `intents_log` row per turn.

(On the Windows installer, run the `curl` lines below from a Windows
PowerShell prompt as `curl.exe` against `http://localhost:6370`, with the
token from Settings. The `docker exec` and `~/.domovoi` commands run inside
the distro, which has no shell for you; skip them.)

Once you have claimed admin, the endpoint wants the household device
token, so the examples below carry it. It lives in
`~/.domovoi/device-token.txt` on the server (mode 0600) and the shell
snippets read it straight from there; on a box where you are not the
domovoi user (the Windows installer's distro, say), read it from the
dashboard's Settings → Household → Phones & browsers → Household token instead, or
pass `-H "Authorization: Bearer <admin token>"`. Before setup, drop the
header — a fresh install answers without one.

> **Not the dashboard's chat box.** That surface streams directly to
> Ollama (`chat_stream`) and never enters the router, so it proves Ollama
> is reachable and nothing else — no handler runs, no timer is created,
> and `intents_log` stays empty.

A fast path, no LLM involved — should return instantly and appear on the
Timers screen:

```bash
TOKEN=$(cat ~/.domovoi/device-token.txt)
curl -s -X POST http://localhost:6370/v1/intent -H 'Content-Type: application/json' -H "X-Device-Token: $TOKEN" -d '{"transcript":"set a timer for 2 minutes","room_id":"kitchen"}'
```

> If the token stops working in `curl` (a `401`), see
> [Questions land on the wrong handler](TROUBLESHOOTING.md#questions-land-on-the-wrong-handler)
> for the two things that break the header.

A routed turn through the tool model and then the Q&A model — slower, and
the one that proves your model settings are actually working:

```bash
curl -s -X POST http://localhost:6370/v1/intent -H 'Content-Type: application/json' -H "X-Device-Token: $TOKEN" -d '{"transcript":"what is the capital of Mongolia","room_id":"kitchen"}'
```

**Test TTS too, while you're here.** Setting `synthesize` returns WAV
bytes, which exercises router → handler → TTS in one call — the best
smoke test available before a satellite exists:

```bash
curl -s -X POST http://localhost:6370/v1/intent -H 'Content-Type: application/json' -H "X-Device-Token: $TOKEN" -d '{"transcript":"what time is it","room_id":"kitchen","synthesize":true}' -o /tmp/tts-test.wav -D -
```

The response headers carry `X-Response-Text` and `X-Matched-Handler`, and
`/tmp/tts-test.wav` should be a non-trivial size. Copy it to a machine
with speakers if you want to hear it.

Watch the core's log while you do it. At startup it prints the model load
(`loading Whisper model=... device=... compute=...` → `Whisper ready`) —
that gap is boot cost, paid once, and the first one also includes
downloading the model.

**Per-turn latency** is written to the database: one row per routed turn
in `intents_log`. Its `latency_ms` is the router's share only — it starts
after speech-to-text and stops before any reply audio — so it is the
right number for comparing a fast path with a language-model turn, and
the wrong one for "how long did I wait". To read it:

```bash
docker exec -i domovoi-postgres psql -U domovoi domovoi -c "SELECT at, room_id, matched_handler, matched_path, latency_ms, transcript FROM intents_log ORDER BY at DESC LIMIT 10;"
```

A turn spoken to a satellite also records every stage — speech-to-text,
voice identification, routing, the first reply audio, and the total from
the end of speech — in a `turn timings` log line and on its row, and
`curl -s http://localhost:6370/v1/stats/latency` summarises them. The
typed turns above have no speech, so they record none. See
[CPU_HOST.md — Measuring turn latency](CPU_HOST.md#measuring-turn-latency).

**Write down what you see** — on a CPU host that's your baseline for
deciding whether to move up or down a Whisper size. Compare a fast-path
turn (a timer) against a routed one (a question): the difference is what
the language models cost you.

> **Gate:** both commands return sensible answers, and the core log shows
> Whisper loaded on the device you expect.

---

## Step 5 — The first satellite

Build **one** satellite completely and get it working before you touch the
others. Everything you learn here — your speaker's gain, your Wi-Fi's
quirks, your board's device name — applies to the rest.

There are two routes.

### The golden path (dashboard-prepared card)

Flash stock **Raspberry Pi OS Lite (64-bit)** with any tool, no
pre-configuration. Put the card back in the server. Dashboard →
**Settings → Household → Rooms → prepare a room's SD card**, with **wi-fi
setup portal** (the default), then **Prepare**. On the Windows installer,
which can't see SD cards, choose **download for the card helper** and
write the card with the tray icon's **Prepare a room's SD card**. It
writes a first-boot overlay and an offline payload (wheels, packages, the
satellite code from this machine, plugin payloads) to the card. The
payload comes from the server's caches, which the server fills while it
has internet (**Refresh caches**, under "details";
[INTERNET.md](INTERNET.md#before-you-disconnect) has the order). If a
cache is incomplete the build warns, and the Pi fetches the rest over its
own connection; its second boot also runs `apt` online to settle package
dependencies, and tries again on later boots if it can't.

Boot the Pi. It raises its own setup Wi-Fi, `Domovoi-Setup-<id>` (**show
setup details** on the card gives its password): join it from a phone,
pick your home Wi-Fi and name the room. The Pi then says a six-digit code;
type it under **waiting for approval** and press **approve**.

> The other choice on the card, **usb adoption** (the Pi plugged into the
> server's USB port), has **not yet been validated on real hardware**:
> [HARDWARE_VALIDATION.md](HARDWARE_VALIDATION.md) is its checklist. Use
> the Wi-Fi setup portal unless you are there to tick that list.

### The manual path (proven)

[`satellite/PROVISIONING.md`](../satellite/PROVISIONING.md) is the
canonical checklist, with every command and known pitfall. Follow it
start to finish. When it and the friendlier
[SATELLITE_HARDWARE.md](SATELLITE_HARDWARE.md) disagree, PROVISIONING.md
wins.

**Reading order depends on your mic board**, and this trips people up:

- **ReSpeaker 2-Mics HAT** → the main body of PROVISIONING.md, in order.
  Start at §0 and identify V1 vs V2.0 before you do anything else.
- **XVF3800 USB array** → **read [Appendix: XVF3800](../satellite/PROVISIONING.md)
  first**, then follow the main body with its skip-list applied. The
  appendix tells you to skip §0, §4, §4a, and §4b entirely — roughly half
  the HAT-specific work doesn't exist for you. Don't read the main body
  top-to-bottom and wonder why you're compiling device-tree overlays.

### XVF3800 landmines, in the order they'll bite you

Pulled forward from the appendix because each one costs an evening:

1. **The speaker plugs into the array's own 3.5 mm jack — never the Pi's.**
   The on-chip echo canceller uses that output as its echo reference. Wire
   it anywhere else and barge-in false-triggers on Domovoi's own voice.
   This is not optional.
2. **Stereo powered pair? Add a mono→stereo adapter.** The array's output
   is genuinely mono — the right DAC channel isn't wired to the jack. A
   daisy-chained second speaker sits silent otherwise.
3. **Pi Zero 2 W: add `dwc_otg.speed=1`** to the single line of
   `/boot/firmware/cmdline.txt`. The Pi's USB controller mis-clocks audio
   transfers at high speed and delivers audio ~8× too fast — the symptom
   is relentless `mic queue overflowing` and a wake word that never fires.
   Verify with `satellite/scripts/mic_probe.py`: you want `frames/sec ≈
   16000`, not ~128000. (Don't add a newline to that file — a malformed
   cmdline can stop the Pi booting.)
4. **The array is line-level and will sound faint** even at 100% volume.
   Set `[playback] gain` around `3.0` to boost Domovoi's voice and local
   clips without touching music.
5. **Install the whole `rpi_64bit/` folder** for `xvf_host`, not just the
   binary — it loads `libcommand_map.so` from its own directory. Then
   point `[leds] xvf_host_path` at it, since it won't be on `PATH`.

And two that apply to any board:

- **Underpowered PSU is the #1 cause of mystery flakiness.** 2.5 A
  minimum. Check `vcgencmd get_throttled` — anything but `0x0` means the
  Pi has browned out.
- **A DHCP reservation per satellite is optional** ([PROVISIONING §7](../satellite/PROVISIONING.md)):
  each one is named `domovoi-<room>` on the network (router list and
  mDNS). Never give a satellite a static address on the Pi itself.

### Point it at the server

In the Pi's `~/.domovoi/config.toml`:

```toml
domovoi_url = "ws://<your-server>:6370"
```

Use whatever name resolves reliably on your LAN. On first connection the
core automatically provisions that room's MPD container and the room
appears in the dashboard's Settings → Household → Rooms.

---

## Step 6 — Verify the room end to end

Don't declare victory at "it connected." Walk this list:

| Test | Expected |
|---|---|
| Say the wake word | LED ring reacts; core log shows the connection and the wake event |
| *"What time is it?"* | Spoken answer from the room's speaker |
| *"Set a timer for one minute"* | Spoken confirmation, timer on the dashboard, and it actually fires in the room |
| *"Play [something in your library] in \<room\>"* | Music from that room's speaker |
| *"Turn it up"* / *"Set the volume to 50"* | Volume changes, and the dashboard reflects the new level |
| Say the wake word while Domovoi is mid-sentence | Nothing, by default: **barge-in** ships off and he finishes the sentence. Turn it on in the satellite's Settings tab and he stops on the wake word; also turn off *Require wake word to interrupt* and just talking over him is enough. **XVF3800 only:** with talk-over on, it shouldn't false-trigger on its own voice. If it does, your speaker is on the wrong jack. |
| `vcgencmd get_throttled` on the Pi | `0x0` |
| Unplug the Pi, plug it back in | Boots, joins Wi-Fi, reconnects unattended — no SSH needed |

That last one is the real test. A satellite that needs a human after a
power cut isn't finished. It depends on the systemd unit from
[PROVISIONING §8](../satellite/PROVISIONING.md):

```bash
sudo -E sh ~/domovoi/satellite/scripts/install-service.sh
```

---

## Step 7 — The rest of the fleet

Now repeat. With one satellite proven, each additional room is mechanical:
prepare a card (or, by hand, flash, seat the board, install, set `room_id`
and `domovoi_url`, install the service), approve it, verify.

A room doesn't have to be a Pi: a spare Linux or Windows laptop or PC, or
an old Android phone or tablet in room mode, joins from **Settings →
Household → Rooms → add a spare device**
([SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md)).

Some fleet-level things worth doing once you have two or more rooms:

- **Test the intercom.** *"Tell the kitchen dinner's ready"* from another
  room. This only becomes testable at two rooms and it's a headline
  feature.
- **Test drop-in** — live two-way audio between rooms.
- **Label the physical hardware** ([PROVISIONING §9](../satellite/PROVISIONING.md)).
  Room name and board type on the case. Future you, holding four identical
  Pis, will be grateful.
- **Watch RAM on Zero 2 Ws.** 512 MB is tight; openWakeWord fits but
  without much room.

---

## Step 8 — Make it yours

Optional, in rough order of payoff:

**If your Domovoi has internet, finish the extras** you skipped in
[Step 3](#tell-it-about-the-internet): local news, song recognition and
your radio market
([If your Domovoi will have internet](INTERNET.md#if-your-domovoi-will-have-internet)).

**Tune the wake word per room.** If a room wakes on the TV or misses you
across the room, its Settings tab has **Wake sensitivity** (0.7 by
default; higher wakes less) and **Wake confirmation** (2 by default; 3
ignores more blips, 1 wakes on the first strong moment).

**Train a custom wake word.** A new install's rooms wake on "Domovoi", a
model the server downloads when a room first needs it (without internet,
rooms keep waking on "Hey Jarvis" and Settings → Voice → Wake words says
why). Record clips through a room's own mic (or use synthetic voices only),
train on the server, and push to the room — all from Settings → Voice →
Wake words, no cloud, no third-party service. Covered in
[`scripts/wake_word/README.md`](../scripts/wake_word/README.md) and
[SATELLITE_HARDWARE.md § Custom wake words](SATELLITE_HARDWARE.md#custom-wake-words).

**Add your media library.** Point the music directory at wherever your
files live (`~/Music` by default).

**Install plugins.** Dashboard → Plugins, admin login required. Upload a
zip or paste a GitHub URL; Domovoi stages, validates, and shows a trust
screen with the permissions requested and the resolved dependency tree
before anything runs. The bundled [radio plugin](../plugins/radio) is the
reference example. Plugins run with real access on your server — install
only what you trust.

**Set up your backup.** See [Before you call it done](#before-you-call-it-done).

---

## Reusing satellite hardware from a previous system

If some of your Pis came from an earlier assistant build, they're just
hardware — there's no import path, and nothing on those cards is worth
keeping. Reflash them.

What *does* carry over is the physical kit: Pis, mic boards, speakers,
PSUs, cases, and the cabling. Check each bundle for:

- **Which mic board is actually on it.** Don't trust your memory of what
  you ordered. If it's a 2-Mics HAT, run [PROVISIONING §0](../satellite/PROVISIONING.md)
  to pin down V1 vs V2.0 — the two look nearly identical and use different
  codecs.
- **Card health.** Old SD cards in always-on devices die quietly. New
  cards are cheap next to an afternoon of debugging phantom failures.
- **PSU adequacy.** Chargers that were fine for an older build may not
  hold up under Wi-Fi plus audio load. 2.5 A minimum.

**Upgrading an existing HAT satellite to an XVF3800?** Don't reflash —
[`satellite/MIGRATION_HAT_TO_XVF3800.md`](../satellite/MIGRATION_HAT_TO_XVF3800.md)
covers the in-place swap: which cords move, what changes in config, what
to test, and how to roll back.

**One gotcha specific to reused hardware:** if a Pi was previously paired
to a Domovoi server, re-flashing invalidates its pairing token. See
[PROVISIONING § Re-pairing after a re-flash or device swap](../satellite/PROVISIONING.md).

---

## Before you call it done

**Know what holds your state.** Three things, and losing any of them hurts:

1. **The Postgres database** — settings, people, voice profiles, timers,
   reminders, library metadata, play history, plugin data, admin
   credentials. Lives in the Docker volume `domovoi-pgdata`.
2. **`~/.domovoi/` on the server** — Piper voices, chime sounds, trained
   wake-word models and their training clips, podcasts and audiobooks.
   (Cover art isn't here: it is read from the music files themselves.)
3. **`domovoi/.env`** — every setting you changed from the dashboard.

Set up a backup of all three *now*, while the system is small and you
remember why each one matters. The README's
[Returning users](../README.md#returning-users-moving-or-reinstalling)
section covers restoring them onto a new machine.

On the Windows installer all three live inside the distro's disk
(`C:\ProgramData\Domovoi\distro\ext4.vhdx`), and its uninstaller keeps
them by default (in `C:\ProgramData\Domovoi-kept-<time>`, for the next
Setup) unless you choose Remove everything
([WINDOWS_HOST.md](WINDOWS_HOST.md#uninstalling)). On a Linux box with the
update unit, each update first dumps the database into
`/var/lib/domovoi-update/backups/` (the newest five are kept); that is the
update's safety net, not your backup.

**Decide how the server starts.** `dev.ps1` is a foreground development
script — it dies with the terminal, and it doesn't come back after a
reboot. For a machine that's meant to run your house, the two processes
(`python -m domovoi.main` and `python -m web.backend.main`) need to start
unattended. The Windows installer does this with its `DomovoiHost` service
(whether everything starts before anyone signs in after a reboot is still
being proven: [WINDOWS_HOST.md, Not in this build](WINDOWS_HOST.md#not-in-this-build));
by hand on Windows it's a scheduled task at boot or a service wrapper. On
Linux it's systemd: `provision.sh` installs the three units, and
[LINUX_HOST.md](LINUX_HOST.md#make-it-an-appliance) has them ready to paste.
Whichever you choose, test it by rebooting the server and confirming the
house comes back without you logging in.

**Test the power cut.** Pull power from the server. Bring it back. Does
everything return — Docker, Postgres, both processes, every satellite —
without a human? That's the difference between a demo and an appliance.

**A server with no internet, or only sometimes?** Check that everything in
[Before you disconnect](INTERNET.md#before-you-disconnect) is done while
the line is still there: the music image, both Whisper models, the Ollama
models, the satellite media cache and the time zone.

*May your stove stay warm and your wake word never misfire.* 🐈
