# Pi Satellite Provisioning Checklist

> **A spare laptop or PC, not a Pi?** Don't use this checklist:
> its sudoers lines and root helpers (`domovoi-apply-payload`,
> `domovoi-sync-time`, `domovoi-reboot`, `wpa_cli`) are for a dedicated Pi
> and would hand the server root on someone's computer. Use the dashboard's
> **Settings → Household → Rooms → add a spare device** instead. A
> Linux laptop or mini PC gets a one-line install command for
> `satellite/scripts/install-pc.sh` (the `generic_pc` profile, no root
> helpers). A Windows laptop or PC gets a Setup to double-click
> (`DomovoiSatelliteSetup.exe`, the `windows_pc` profile); it is not
> code-signed yet, so Windows SmartScreen stops it once: press **More
> info**, then **Run anyway**. Both are described in
> [docs/SPARE_DEVICE_SATELLITES.md](../docs/SPARE_DEVICE_SATELLITES.md).

> **Most rooms don't need this checklist.** A card prepared from the
> dashboard (**Settings → Household → Rooms → prepare a room's SD card**)
> sets itself up in one of two ways:
>
> - **The Wi-Fi setup portal** (`setup_transport = "portal"`, the way
>   shipped units are set up): power the device on, join its
>   `Domovoi-Setup-<id>` network from a phone, and the setup page opens
>   itself. Type the device's six-digit code into the dashboard's approval
>   card to finish. With the server address left blank, the device asks
>   every Domovoi server it finds (since 1.4.0) and joins only the one you
>   typed the code into. See
>   [docs/SATELLITE_HARDWARE.md](../docs/SATELLITE_HARDWARE.md). On the
>   Windows install the tray icon's **Prepare a room's SD card** writes the
>   card, and the dashboard's **show setup details** shows the setup
>   network's key for your phone (how the tray gets the key without anyone
>   typing it: `POST /api/satellites/media/claim` in
>   [docs/API_REFERENCE.md](../docs/API_REFERENCE.md)).
> - **USB adoption**, the bench and manufacturing route: boot the device
>   and plug it into the Domovoi server's USB port; it presents as a
>   `DOMOVOI-SET` flash drive (`satellite/provisioning_mode.py`; it needs
>   `mtools`/`dosfstools` on the image and the USB-gadget boot config media
>   prep writes) and an
>   "adopt" card appears in Settings → Household → Rooms. Name it, enter
>   Wi-Fi, and the device configures itself, pre-paired, and reboots onto
>   your network. A wrong Wi-Fi password re-presents the drive with the
>   error on the dashboard. A server on the Windows install can't see USB
>   devices, so it offers the portal only.
>
> Everything below is the manual path, still fully supported.

One-time setup per Pi Zero 2 W + ReSpeaker 2-Mics Pi HAT. Goal: a Pi that can capture audio from the HAT mics, play audio out the HAT's 3.5mm jack to powered speakers, and is ready to run the satellite client.

Do this once for **Pi #1** and confirm everything works end-to-end before provisioning the rest.

> **Two supported mic boards.** This main checklist is for the **ReSpeaker 2-Mics Pi HAT** (`[device] profile = "respeaker_2mic_hat"`, the default). For the **ReSpeaker XVF3800 USB 4-Mic Array** (`profile = "xvf3800_usb"`), follow **[Appendix: XVF3800 USB array](#appendix-xvf3800-usb-4-mic-array)** for the hardware/driver/LED/audio deltas, then come back for the shared steps (§1 flash, §6 Python env, §7 networking, §8 systemd) — those are board-agnostic. The XVF3800 is USB plug-and-play: no GPIO header, no dtoverlay, no SPI.

---

## 0. Identify your HAT version BEFORE you start

**This is the single biggest landmine.** Seeed sells two products with nearly identical names but different hardware:

- **V1 ("Pro")** — uses **WM8960** codec at I2C 0x1a
- **V2.0** — uses **TLV320AIC3104** codec at I2C 0x18

They are **not interchangeable**. Different driver, different overlay, different I2C address. Seeed's main wiki page lists "WM8960" globally and doesn't clarify, so the version you have is the source of truth.

- [ ] Find the version on the **box** ("V2.0" printed prominently) or the **silkscreen on the board**
- [ ] Note it here for later: V____

Hardware you should have on the desk:

- [ ] Pi Zero 2 W
- [ ] ReSpeaker 2-Mics Pi HAT (V1 or V2.0 — note above)
- [ ] **40-pin GPIO header soldered to the Pi** — Pi Zero 2 W ships without one. The HAT will not seat without it. If yours doesn't have headers, solder before you start (or buy a pre-soldered "Pi Zero 2 WH" variant).
- [ ] microSD card, 16 GB+, Class 10 / A1
- [ ] microSD reader for your laptop
- [ ] Micro-USB power supply, **2.5 A minimum** (Pi Zero 2 W brownouts on weak supplies — 5V / 3A is ideal)
- [ ] 3.5mm aux cable + powered speaker (for first 2 Pis)
- [ ] Laptop on the same WiFi network for SSH

---

## 1. Flash the SD card

Use **Raspberry Pi Imager** (download from raspberrypi.com/software).

- [ ] OS: **Raspberry Pi OS Lite (64-bit)**. As of 2026 the default is **Trixie** (Debian 13); Bookworm also works. No desktop — this is a headless appliance.
- [ ] Imager UI gotcha: "Lite" is hidden under **"Choose OS" → "Raspberry Pi OS (other)"**, not the top-level entry.
- [ ] Click the gear icon to pre-configure (saves a lot of pain):
  - [ ] Hostname: `domovoi-<room>` — e.g. `domovoi-livingroom`, `domovoi-kitchen`. This becomes the mDNS name (`.local`).
  - [ ] Username: pick something memorable, **not** `pi` (the default-pi username is gone in modern Pi OS anyway)
  - [ ] Password: set one
  - [ ] WiFi: SSID + password + country
  - [ ] Locale: your timezone + keyboard
  - [ ] **Enable SSH**, password auth is fine on LAN-trust
- [ ] Write to the SD card.
- [ ] Eject.

## 2. First boot + SSH in

- [ ] Seat the ReSpeaker HAT on the GPIO header. Press evenly on all four corners — a partially-seated HAT silently fails at the I2C-probe step.
- [ ] Insert SD card, plug in power.
- [ ] Wait ~2–3 min for first boot (it expands the filesystem and connects to WiFi).
- [ ] From laptop: `ssh <username>@domovoi-<room>.local`
- [ ] If `.local` doesn't resolve from Windows: install Bonjour (Apple's mDNS), or check your router's client list for the IP and SSH to that.

## 3. System update + base packages

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y \
  git \
  python3-pip \
  python3-venv \
  portaudio19-dev \
  libasound2-dev \
  alsa-utils \
  device-tree-compiler \
  mpg123
sudo reboot
```

- [ ] After reboot, SSH back in.

No DKMS / kernel headers needed — the audio driver is now a device-tree overlay only. The kernel already includes the WM8960 and TLV320AIC3x codec modules.

**Why each non-obvious package:**

- `portaudio19-dev` + `libasound2-dev` — headers for `sounddevice`/PortAudio (mic capture, TTS playback).
- `alsa-utils` — `arecord`/`aplay`/`alsamixer` for the smoke test in step 5.
- `device-tree-compiler` — needed to build the ReSpeaker dtoverlay in step 4.
- **`mpg123`** — MP3 stream consumer. The satellite client spawns `mpg123` as a subprocess to decode and play MPD's HTTP audio stream from the Domovoi server. Without it, a "play ..." request succeeds end-to-end on the server side but produces no sound on the Pi.

## 4. ReSpeaker driver — device-tree overlay

The kernel ships with both codec drivers built in. We just need to compile and install the right overlay to wire one of them up to the right pins on the Pi.

**Do NOT use the old `respeaker/seeed-voicecard` repo or HinTak's fork** — those are DKMS kernel modules for the V1, broken on modern kernels, and superseded by the dtoverlay approach below. Even for a V1 HAT, the dtoverlay path is preferred.

Clone Seeed's overlay repo:

```bash
cd ~
git clone https://github.com/Seeed-Studio/seeed-linux-dtoverlays.git
cd seeed-linux-dtoverlays
```

**Pick the overlay that matches your HAT version (from step 0):**

For **V1 ("Pro")**:

```bash
make overlays/rpi/respeaker-2mic-v1_0-overlay.dtbo
sudo cp overlays/rpi/respeaker-2mic-v1_0-overlay.dtbo /boot/firmware/overlays/respeaker-2mic-v1_0.dtbo
echo "dtoverlay=respeaker-2mic-v1_0" | sudo tee -a /boot/firmware/config.txt
```

For **V2.0**:

```bash
make overlays/rpi/respeaker-2mic-v2_0-overlay.dtbo
sudo cp overlays/rpi/respeaker-2mic-v2_0-overlay.dtbo /boot/firmware/overlays/respeaker-2mic-v2_0.dtbo
echo "dtoverlay=respeaker-2mic-v2_0" | sudo tee -a /boot/firmware/config.txt
```

Reboot:

```bash
sudo reboot
```

After reboot:

- [ ] `arecord -l` should show `seeed2micvoicec`. The codec line will mention `wm8960` (V1) or `tlv320aic3x` (V2.0) — confirms you picked the right overlay.
- [ ] `aplay -l` should show the same device on the playback side (alongside the HDMI card).

### 4a. Pin the HAT to card 0

`arecord -l` may show the HAT at card **0** or card **1** — Linux numbers cards in probe order, and the HDMI codec races the I²S overlay at boot. Whichever wins gets card 0. The number can shuffle between reboots, especially after a physical move (different USB power-up timing).

The easiest permanent fix is to remove HDMI audio from the picture entirely — a Pi Zero 2 W satellite has no use for it, and once it's gone the HAT is the only sound card and lands at card 0 by definition.

Edit the same file you added the dtoverlay to:

```bash
sudo nano /boot/firmware/config.txt
```

- Find the line `dtoverlay=vc4-kms-v3d` and change it to `dtoverlay=vc4-kms-v3d,noaudio` (this kills the HDMI audio side of the KMS driver).
- If there's a `dtparam=audio=on` line, comment it out with a `#` (this disables the BCM283x onboard audio bus, which the Pi Zero 2 W has no jack for anyway).

Reboot:

```bash
sudo reboot
```

> **Don't bother with `options snd_soc_simple_card index=0`** in `/etc/modprobe.d/alsa-base.conf` — it only expresses a *preference*. Two cards both targeting index 0 still race; whichever the kernel binds first wins, and the option doesn't renumber the loser. The HDMI codec usually wins on Pi Zero 2 W. If you tried this earlier, delete the file: `sudo rm /etc/modprobe.d/alsa-base.conf`.

After reboot, verify:

- [ ] `cat /proc/asound/cards` shows **only** `0 [seeed2micvoicec]: simple-card - seeed2micvoicec` — the HDMI card is gone.

If you skip this step and the HAT happens to land at card 1 today, every `plughw:0,0` command in this doc fails with `audio open error: No such file or directory`. The HAT is fine — just at a different number.

You may also see this in `dmesg` after the overlay loads:

```
tlv320aic3x 1-0018: supply IOVDD not found, using dummy regulator
tlv320aic3x 1-0018: Invalid supply voltage(s) AVDD: -22, DVDD: -22
```

This is harmless cosmetic noise from the V2.0 dtoverlay — the codec's actual regulators power up via I²C, not via the Linux regulator framework. The codec works fine despite the warning.

### 4b. Enable SPI for the onboard LEDs

Both HAT versions ship with **3x APA102 RGB LEDs** wired to SPI0. The satellite client uses them to surface state across the room (idle / listening / thinking / speaking / error). SPI is **disabled by default** on Pi OS — turn it on with the non-interactive raspi-config command:

```bash
sudo raspi-config nonint do_spi 0
sudo reboot
```

After reboot, verify:

- [ ] `ls /dev/spidev0.0` returns the device file (no "No such file or directory")
- [ ] `groups | grep -q spi && echo ok` prints `ok`. If it doesn't, add yourself: `sudo usermod -aG spi $USER`, then **log out and back in** (group membership doesn't apply to existing sessions).

If SPI is unavailable or the `spidev` Python package is missing, the satellite still runs — the LEDs just stay dark and a warning lands in the log. To skip the LED subsystem entirely on a satellite without the HAT, set `[leds] enabled = false` in `~/.domovoi/config.toml`.

## 5. Mic + speaker smoke test

Plug a powered speaker into the HAT's **3.5mm jack** (not the Pi's — Pi Zero 2 W has no headphone jack).

Record 5 seconds from the HAT mics:

```bash
arecord -D plughw:0,0 -f S16_LE -r 16000 -c 2 -d 5 /tmp/test.wav
```

- [ ] Speak during the recording.
- [ ] Play it back through the HAT:

```bash
aplay -D plughw:0,0 /tmp/test.wav
```

**Volume will likely be very quiet on first run** — the codec ships with conservative gain on every stage. Crank it:

```bash
alsamixer -c 0
```

- Press **F5** to show all controls (capture + playback)
- Push `Headphone`, `PCM`, `Speaker`, `Master` to ~80% on the playback side
- Push `Capture`, `Mic`, `ADC` to ~80% on the capture side (some are red-highlighted)
- **M** toggles mute; un-mute anything that's `MM`

Or one-shot via `amixer` (skips controls that don't exist on the codec):

```bash
for ctl in 'Headphone' 'Speaker' 'PCM' 'Master' 'Capture' 'Mic'; do
  amixer -c 0 sset "$ctl" 80% unmute 2>/dev/null
done
```

Persist the settings so they survive reboot:

```bash
sudo alsactl store
```

Re-record + replay. Should be loud and clear now.

**This step gating the rest is intentional** — if mic + speaker don't work standalone, the satellite client can't fix it.

## 6. Python environment for the satellite client

### 6.1 Create the venv

Don't pollute system Python — modern Pi OS's externally-managed-environment makes this annoying anyway.

```bash
python3 -m venv ~/satellite-venv
source ~/satellite-venv/bin/activate
pip install --upgrade pip wheel
```

- [ ] Add to `~/.bashrc` so it auto-activates on SSH:
  ```bash
  echo 'source ~/satellite-venv/bin/activate' >> ~/.bashrc
  ```

### 6.2 Get the satellite code on the Pi

Two options depending on whether you keep the repo on the Pi:

**Option A — clone the repo** (best if you'll iterate on satellite code from the Pi):

```bash
cd ~
git clone https://github.com/coders-farm-official/domovoi.git domovoi
cd domovoi
```

**Option B — rsync just the bits the Pi needs** (lighter, no git history):

From the Domovoi server (in the repo root):

```bash
rsync -av --exclude __pycache__ \
    satellite/ pyproject.toml \
    domovoi-<room>.local:~/domovoi/
```

The Pi only needs the `satellite/` package + `pyproject.toml` to install the right Python entry points. The Domovoi core (`domovoi/`) does NOT run on the Pi.

### 6.3 Install satellite dependencies

```bash
cd ~/domovoi
pip install -r satellite/requirements.txt
pip install --no-deps "openwakeword>=0.6.0"
python -c "import openwakeword.utils; openwakeword.utils.download_models()"
```

The `--no-deps` second line skips openwakeword's `tflite-runtime` pin, which has no Python 3.13 wheel (Trixie's default). The satellite client uses ONNX inference and never imports tflite-runtime; the runtime deps openwakeword actually needs (onnxruntime, scipy, etc.) are listed explicitly in `requirements.txt`. The third line fetches the pre-trained wake-word ONNX models — openwakeword ships the wheel without the model files (~50 MB) and the satellite client crashes at startup with `NO_SUCHFILE: Load model ... hey_jarvis_v0.1.onnx failed` until you run the downloader once.

Note that `requirements.txt` hard-pins `onnxruntime==1.20.0` on ARM boards (a spare x86 computer takes a current release). cp313 wheels start at 1.20, and 1.21+ abort on the Pi Zero 2 W's Cortex-A53 with a `vector::operator[]` assertion from the manylinux gcc-toolset-14 build. 1.20.0 is the only known-good cp313+aarch64 combo for this hardware. If you upgrade onnxruntime later and the satellite starts crashing at `import openwakeword`, this is why — pin it back.

### 6.4 Generate and edit the config

```bash
python -m satellite.client
# → Wrote example config to ~/.domovoi/config.toml. Edit it ... then re-run.
```

Edit `~/.domovoi/config.toml`:

```toml
[satellite]
room_id = "<room>"                                   # match the hostname suffix
domovoi_url = "ws://<server-ip-or-hostname>:6370"    # or "auto": find it (below)
# server_fingerprint = "SHA256:..."                  # see below — optional here
```

**How the satellite finds the server** (every start, and again after it has been unable to reach the server for a while): first the server's **name** — `domovoi.local`, plus any name the server told it about on an earlier connect — then the **last address that worked** (what `domovoi_url` holds), then, only as a last resort, a sweep of its own `/24` for `GET /v1/health`. A name is resolved on the satellite and each address it resolves to must sign a fresh challenge for that exact address with the pinned server key before it is used, so a name can never hand a paired satellite to another machine. What worked is written back: into `domovoi_url` once the device is approved (or was told an address), into `~/.domovoi/pending-server.json` before that. This is what keeps a satellite with its server when the server's DHCP lease moves it. A unit with no `server_fingerprint` pinned anywhere and an address you typed keeps that address as typed: there is no identity to check a name against.

**Before it is approved, with `auto` and no server key (1.4.0): every server.** Such a unit does not pick one server. It looks the same way (names, the last address, the sweep) but collects every Domovoi server that answers — asking up to eight at a time (a server found by name or at the last address always, the rest in turns; one that cannot prove its identity takes no place), looking again every two minutes — parks a request with each, asks each again every ten seconds, and joins only the one that proves it knows the six digits the unit says (`satellite/house_pairing.py`; the check is `satellite/pairing_proof.py`, and the unit never sends its code). That server's address and key then go into `domovoi_url` and `server_fingerprint`, its own pairing token replaces `~/.domovoi/pairing_token`, and the unit withdraws from the others. Servers older than 1.4.0 are found but not asked — the journal says so, with their addresses: update that server, or type its address in the setup portal (a typed address, or a card prepared with the server's key, means that server only, and an older one is then asked the old way). The unit answers at most five challenges in thirty minutes and twenty a day of running time across all servers, holds back for a while a server whose run proved nothing, and declines (keeping its requests alive, the typed code waiting on the server) while it may not answer (`~/.domovoi/approval-proof-budget.json`), so a server that does not know the code cannot guess it. Setup writes no root record of a server for such a unit and takes no clock from one: the boot step after the approval records the server that proved the code (`/etc/domovoi/server.url` and `server-identity.json`), once that address has signed for that key to root itself. Why, in the threat-model terms: [docs/SECURITY_PRIVACY.md](../docs/SECURITY_PRIVACY.md#asking-every-house-an-approval-the-device-can-check-140).

```toml
[wake]
wake_word = "hey_jarvis"                             # boot word; the server then gives the room the household's
threshold = 0.7
```

The example file ships with sensible defaults for everything else (barge-in, noise gate, music ALSA device, etc.).

**`server_fingerprint`** is your server's identity, shown on the dashboard
under **Settings → System → About & updates**. Set it and this satellite makes the server sign
a fresh nonce before every connect, refuses anything that cannot, and only
installs code and plugin payloads from a manifest that server signed.
Leave it out and the satellite records the first server it meets and holds
itself to that one from then on — fine for a hand-built unit on a network
you trust, but a card prepared from the dashboard gets the fingerprint
baked in and is better. A unit that holds no fingerprint at all (no
server has proved its identity to it yet) refuses the server's "upgrade"
request: with nothing pinned, the new code would come from whoever answers
at the server's address. It upgrades again once it has recorded the server
(at the next connect to a server that proves itself) or once you write
`server_fingerprint` here. See
[SECURITY_PRIVACY.md](../docs/SECURITY_PRIVACY.md) § Server identity.

A prepared card carries the public half at
`domovoi/server-identity.json` on the boot partition; first boot installs
it root-owned at `/etc/domovoi/server-identity.json` and adoption copies
the fingerprint into `config.toml`. Nothing secret rides the card. On such
a card the root-owned copy is the one the device trusts: a
`server_fingerprint` in `config.toml` that disagrees with it is logged at
ERROR and ignored, because `config.toml` is the satellite account's file
and the pin must not be. The `config.toml` value counts only on a unit
with no `/etc/domovoi/server-identity.json` — this hand-built one.

The proof the server gives is bound to the address the satellite dialed:
the satellite asks `/v1/health?challenge=<nonce>&addr=<host:port>` and the
server signs for that address only when it is one of its own. If your
satellites reach the server by a **name** rather than its IP (or through a
NAT or port-forward), list that name or address in `TRUSTED_HOSTS` in the
server's `.env`; otherwise the server refuses to sign for it (its log says
so, naming the address) and a pinned satellite will not connect. List the
**exact** name: a wildcard entry such as `*.local` still lets browsers reach
the dashboard by any name under it, but the server never signs the proof
for a name it matches, because anyone on the LAN can answer for
`something.local` and a relay registered under such a name is exactly what
the proof exists to stop (its log says so once per entry).

Checking the signatures needs the `cryptography` package, which
`requirements.txt` lists. 64-bit Pi OS (the supported build) gets an
`aarch64` wheel with no compiler; on a 32-bit `armv7l` image there is no
wheel and the install may fail — let it, because `satellite/_ed25519.py` is
a pure-Python implementation of the same thing and the client falls back to
it automatically.

### 6.5 Verify audio devices

```bash
python -m satellite.client --list-devices
```

You want the ReSpeaker (`seeed2micvoicec`) on **card 0** for both input and output (you pinned it there in step 4a). If it's not the system default, set explicit ids in the `[audio]` block of your config:

```toml
[audio]
input_device = 0
output_device = 0
```

### 6.6 First run

```bash
python -m satellite.client
```

Expected log lines:

```
connecting to ws://<server>:6370/v1/stream/<room>
server ready: protocol=0.1 bot=Domovoi features=[...]
listening for wake word 'hey_jarvis' in room '<room>'
```

If you see all three, the Pi is provisioned. Say the wake word once: the LED turns to listening, the satellite acknowledges it (a spoken greeting by default — `[wake] ack_mode` picks greeting, chime or none), and only once that has finished does it listen, logging for example `wake ack: greet_121aac55.mp3 played 1106 ms; … listening 1331 ms after the wake word`. Wait for the greeting before you speak; anything said over it is not heard, by design. Hit Ctrl+C — the autostart wiring (systemd unit) is set up in step 8 below.

If you see the WebSocket connect immediately drop, or never see `server ready`, the Domovoi server isn't reachable from the Pi — check the server's firewall (port 6370 inbound from LAN) and `ping <server-ip-or-hostname>` from the Pi.

If the server takes the connection but never gets to `server ready`, the satellite gives that connection up after `[health] ready_deadline_sec` (120 s), shows the no-server light and tries again. After three in a row it restarts itself, at most once an hour. The server's log says what it was doing.

### 6.7 Sudoers entry for the WiFi self-heal

The satellite's WiFi watcher recovers the link when the satellite has lost the server AND nothing on the network answers: not the server's machine (a connection **refused** by it counts as an answer — that is the server restarting, and since 2026-10-12 it never makes a satellite rejoin the Wi-Fi), and not the router. It never touches a link carrying a live session. The recovery needs root, so we add a single sudoers entry — no password prompt, exactly that one command, no other arguments.

> **What the sudoers lines are, and are not.** A card from media prep renders all of these lines into `/etc/sudoers.d/domovoi-satellite` (see `domovoi/satellite_media/templates/sudoers.tmpl`), keeps the service account **out of the `sudo` group**, and masks Pi OS's `010_pi-nopasswd`, so that file is the whole of the account's root access — `sudo -n true` fails. Each line names one root-owned helper the account cannot edit; what the helper does with root is bounded by the helper (the plugin-payload helper, for instance, runs whatever post-install script the server declared for an enabled plugin — see [SECURITY_PRIVACY.md](../docs/SECURITY_PRIVACY.md), "The satellite service account"). On a hand-built satellite the user you created in the imager is normally in `sudo`; these entries then only remove the password prompt for the client's own calls. Remove the account from `sudo` (`sudo gpasswd -d <username> sudo`) and delete `/etc/sudoers.d/010_pi-nopasswd` if you want the prepared-card posture.
>
> **Support sessions (1.5.0) add no line here.** An admin's support session is a shell as this same account, inside this same unit; it adds no sudoers line and no helper. The client offers it (`support_shell` in its hello) only on a prepared card with the root-owned server pin, a watchdog socket (`NotifyAccess=main` in `domovoi-satellite.service`), no `domovoi*.service` running as root from a path the account can write, `sudo -n true` failing, and no sudoers rule that runs `ALL` or `xvf_host` with free arguments. A hand-built Pi whose user is still in `sudo` never offers one (the shell would be root there). A card prepared before 1.5.0 offers one only after its update has switched it to the layout below; until then its provisioning unit runs `~/domovoi` code as root and its sudoers names `xvf_host` with any arguments, and the check refuses both. See [SECURITY_PRIVACY.md](../docs/SECURITY_PRIVACY.md), "Support sessions".

> **Root's own copy of the code (1.5.0).** On a card with this layout, root does not run the account's `~/domovoi` tree or venv. `domovoi-provisioning.service` runs `/usr/bin/python3 -E -s -m satellite.root_entry` from `/usr/local/lib/domovoi/root-code`, a link to one release under `/usr/local/lib/domovoi/root-code.d/` (root:root, writable by nobody else; `satellite/root_code.py`), and names the account (`DOMOVOI_SATELLITE_USER=<username>`) rather than a path in its home. The XVF3800 tool is reached only through `/usr/local/sbin/domovoi-xvf` (`satellite/xvf_guard.py`, root's), which runs `/opt/xvf3800/xvf_host` for the satellite's exact operations and nothing else: `led_effect 0`–`4`, `led_brightness` and `led_speed` 0–255, `led_color 0xRRGGBB`, `led_doa_color 0xRRGGBB 0xRRGGBB`, and the five DSP parameters `PP_AGCONOFF`, `PP_AGCMAXGAIN`, `PP_AGCGAIN`, `PP_MIN_NS`, `PP_MIN_NN` alone (a read) or with up to eight plain non-negative numbers; sudoers names the wrapper, never the tool, and no rule runs `ALL`. **Updates:** the client syncs the account's tree as before and keeps the signed manifest it accepted (`~/.domovoi/code-manifest.sig.json`); at every boot root checks that signature itself against the root-owned pin (and the serial against its own record, `/var/lib/domovoi/root-code-serial.json`), copies only files whose SHA-256 is the signed one into a new release, checks the release imports with the system Python, then points the link at it. A card with no root-owned pin keeps the copy it was given. **Cards prepared before 1.5.0** switch once, at the first reboot after the satellite update: the provisioning run (still the old unit, so still the account's tree) writes root's copy, the wrapper, the new unit and the new sudoers (checked with `visudo -cf` first), then reloads systemd; any failure puts every file back as it was and the next boot tries again. Reboot the satellite once after updating it. `/var/lib/domovoi/root-code.json` records which release root runs. On a hand-built satellite, `sudo /usr/bin/python3 -E -s -m satellite.root_code switch <username>` from `~/domovoi` does the same switch (`install-service.sh --with-provisioning` runs it). With this, a switched card has no known way from the account to root, and the support-session check above enforces it on every connect.

**NetworkManager units (every Pi OS Bookworm/Trixie image, every prepared card).** The recovery brings the house network's profile back **by name**: `nmcli connection up id domovoi-home`. A card set up since 2026-10-12 names its house profile `domovoi-home` and has this line; on a hand-built unit, rename the profile you connected with and add the line:

```bash
nmcli -t -f NAME,TYPE connection show            # the wifi profile you are on
sudo nmcli connection modify "<that name>" connection.id domovoi-home
sudo visudo -f /etc/sudoers.d/satellite-nm
```

```
<username> ALL=(root) NOPASSWD: /usr/bin/nmcli connection up id domovoi-home
```

Never `nmcli device connect wlan0` on its own: that lets NetworkManager pick any saved profile, and the setup hotspot's (`domovoi-setup`, on a portal-onboarded unit) is always "available" — a satellite that lost its router for a minute recovered onto its own setup network and stayed there for 18 days. Cards prepared before 2026-10-12 carry that line. Their client first tries the house profile by its uuid (sudo refuses it unless you allowed it), then that line, but only where it cannot raise an access point: the hotspot profile is gone (deleted at the first boot after the upgrade, §8.4), or the house network is in the last scan and its profile was used more recently than every access-point profile (NetworkManager picks the most recently used available one, and an access point is always available). Never while the link is up and the house network is not even visible; and a profile whose mode cannot be read counts as an access point. See `satellite/wifi_profiles.py`.

The watcher never recovers the Wi-Fi for a server that **refuses** (restarting) or while the router answers — with one exception: when the server has been **silent** (timeouts, not refusals) for 10 minutes while the router answers, which is how a lossy link looks, it recovers once, and at most once an hour.

**wpa_supplicant units** (no NetworkManager) use `wpa_cli reassociate`:

```bash
sudo visudo -f /etc/sudoers.d/satellite-wifi
```

Paste this single line (replacing `<username>` with the user the satellite service runs as — same `User=` from step 8's systemd unit, typically the one you set in the Imager UI in step 1):

```
<username> ALL=(root) NOPASSWD: /usr/sbin/wpa_cli -i wlan0 reassociate
```

Save (`:wq` in vim, `Ctrl-X → Y → Enter` in nano). `visudo` refuses to save on a syntax error, so you can't break sudo with this — if it complains, fix and try again rather than editing `/etc/sudoers` directly.

Verify the entry is wired correctly — this should print `OK` with **no** password prompt:

```bash
sudo -n /usr/sbin/wpa_cli -i wlan0 reassociate
```

- [ ] If it prints `OK`, you're set — the watcher will autonomously recover from rate-stuck WiFi without intervention.
- [ ] If it prompts for a password or says `sudo: a password is required`, the username, path, or syntax is off. Re-check the line you pasted; `which wpa_cli` confirms the path (it's almost always `/usr/sbin/wpa_cli`).

If you skip this step, the satellite still runs — the watcher will simply log a warning every time it decides the path to the server is broken, and you'll be back to running `sudo wpa_cli -i wlan0 reassociate` by hand when the audio starts breaking up.

## 7. Networking — names and addresses

Nothing here needs a fixed address. The satellite finds the server by name first and follows it to a new address (§6.4), and the satellite itself is `domovoi-<room>` on the network: that is its host name (§8.4), what the router's client list shows, and — with avahi running, as it is on Pi OS — `domovoi-<room>.local` over mDNS. NetworkManager asks for the address it had last time (its lease is kept in `/var/lib/NetworkManager/`, which survives a reboot), so most routers hand the same one back anyway.

- **Do not give the Pi a static address on the Pi itself.** It collides with whatever the router hands out next and breaks the day the router or the subnet changes.
- **Optional:** a **DHCP reservation** for the Pi's MAC address in the router's admin, if you want its address fixed in your notes or your router's client list. The satellite does not need one, and neither does the server (it is found by name first).
- [ ] Verify the Domovoi server is reachable from the Pi:
  ```bash
  ping -c 3 <server-ip-or-hostname>
  curl http://<server-ip>:6370/v1/health
  ```
  Should return the server's health JSON. If not, a firewall on the server machine is likely blocking port 6370 from the LAN. Allow it inbound for the LAN subnet only. (The Windows install adds that rule itself, for the subnet the PC was on when Setup ran; see [WINDOWS_HOST.md](../docs/WINDOWS_HOST.md).)

## 8. Auto-start the satellite at boot (systemd)

The unit file lives IN the repo now (`satellite/domovoi-satellite.service`,
with `@USER@`/`@HOME@` placeholders) so it rides the satellite-code sync
channel like everything else. Install it with the helper:

```bash
sudo -E sh ~/domovoi/satellite/scripts/install-service.sh
# add --with-provisioning for the USB-adoption unit,
# and --with-kiosk on a video satellite (see VIDEO_SATELLITE.md)
sudo systemctl start domovoi-satellite
journalctl -u domovoi-satellite -f   # tail logs
```

(Equivalent by hand: `sed` the two placeholders and `tee` the result into
`/etc/systemd/system/domovoi-satellite.service`, then `daemon-reload` +
`enable --now`.)

`Restart=on-failure` lets the Pi recover from a transient WiFi drop without intervention (the client also reconnects internally with exponential backoff, so you'll usually see the systemd restart only on hard failures).

The unit runs under `ProtectSystem=strict`: the file system is read-only to the client except `~/.domovoi`, `~/domovoi` and `/tmp`. If you add something the client must write elsewhere, extend `ReadWritePaths=` in the unit rather than dropping the directive — and do not add `NoNewPrivileges=` or any directive that implies it (`ProtectKernelTunables=`, `PrivateDevices=`, `RestrictRealtime=`, …): the sudoers helpers are how the client restarts itself, and they need to gain privileges to do it.

After this, **`unplug → plug back in`** brings the Pi up, joins WiFi, and reconnects to the Domovoi server automatically.

> **Note on the `journalctl` line above** — the helper only enables the unit; the `systemctl start` line above is what starts it (the by-hand route with `enable --now` starts it too). The `journalctl -u domovoi-satellite -f` tail is just for watching the startup log. Ctrl+C to exit the tail; the service keeps running.

### 8.1 Sudoers entry for self-restart

The satellite can restart **its own** service when you change a config that only takes effect on a fresh process — an audio-device or LED change pushed from the web dashboard's per-satellite Settings, or the **Restart satellite** button in Settings → Household → Rooms. `systemctl` needs root, so — exactly as with the WiFi entry in §6.7 — we add one no-password, single-command sudoers line: this one lets the account restart its own unit, and the posture note in §6.7 applies.

> **Who can ask for it:** both buttons are admin actions on the server — the config push and the restart require an admin sign-in on the dashboard (`401` without one), as does pushing a wake model. Everyday room control — volume, playback, announcements — needs the household device token instead, which every satellite and app already carries. See [SECURITY_PRIVACY.md](../docs/SECURITY_PRIVACY.md#the-tiers).

> **Upgrading an existing satellite?** This entry is part of the rollout, not just fresh provisioning — add it to every Pi you push the new client to, or self-restart silently won't work there.

```bash
sudo visudo -f /etc/sudoers.d/satellite-restart
```

Paste this single line (same `<username>` as §6.7 — the user the service runs as):

```
<username> ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block restart domovoi-satellite.service
```

> Match it **exactly** — sudo compares the whole argument list. The client runs precisely `sudo -n /usr/bin/systemctl --no-block restart domovoi-satellite.service`. The `--no-block` flag is load-bearing: a synchronous restart issued from *inside* the unit shares its cgroup and can be SIGTERM'd mid-job, leaving the service stopped; `--no-block` hands the job to systemd (PID 1), which finishes it after the asking process dies.

Verify — this should bounce the service (watch the journal reconnect) with **no** password prompt:

```bash
sudo -n /usr/bin/systemctl --no-block restart domovoi-satellite.service
journalctl -u domovoi-satellite -f   # a fresh startup should appear within a couple seconds
```

- [ ] If the service restarts with no prompt, you're set — config pushes that need a restart apply themselves.
- [ ] If it prompts for a password, the username, path, flag order, or unit name is off. `which systemctl` confirms the path (almost always `/usr/bin/systemctl`).

If you skip this step the satellite still runs — it just can't restart itself, so a restart-requiring config change needs a manual `sudo systemctl restart domovoi-satellite`, and the web **Restart** button reports a failure.

### 8.2 Clock and time zone from the server

A Pi has no battery-backed clock. It boots with the date its image was built and, on Pi OS, in **Europe/London** — and nothing on your LAN corrects the zone. NTP corrects the clock only if the house has internet. A prepared card takes both from the Domovoi server automatically (stage 1 sets the zone offline, stage 2 and the client's every connect call the server's `GET /v1/time`); a hand-built unit gets the same behaviour with one helper and one sudoers line.

Copy the helper into place (root-owned — it runs as root on the client's request, so it must not live anywhere the satellite user can edit):

```bash
sudo install -m 0755 ~/domovoi/satellite/scripts/domovoi-sync-time /usr/local/sbin/domovoi-sync-time
sudo /usr/local/sbin/domovoi-sync-time ws://<server-ip>:6370
```

The second command prints one line saying what it did, e.g. `tz America/New_York (was Europe/London); clock stepped +7620331.4s (...)`. Then the sudoers line, same pattern as §6.7 and §8.1:

```bash
sudo visudo -f /etc/sudoers.d/satellite-time
```

```
<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-sync-time
```

Verify with no password prompt:

```bash
sudo -n /usr/local/sbin/domovoi-sync-time ws://<server-ip>:6370
```

- [ ] The line printed says `tz ... (unchanged)` and `clock within ...s` — the device now matches the server, and the client will keep it that way (look for `time sync:` in its log after each connect).

**Pinning the time source (optional here, automatic on a prepared card).**
The sudoers line above lets the satellite user run this helper as root with
an address of its choosing. On a card prepared from the dashboard, root
writes the answer down at adoption and the helper uses that instead:

```bash
sudo mkdir -p /etc/domovoi
echo "ws://<server-ip>:6370" | sudo tee /etc/domovoi/server.url
```

With that file present the helper refuses an argument naming a different
host, exits 2, and leaves the clock and the zone alone. Add
`/etc/domovoi/server-identity.json` (the `{fingerprint, public_key}` your
dashboard shows under Settings → System → About & updates) and the root-owned verifier, and
the helper also makes the server sign a fresh nonce — and the address the
helper dialed, so a host merely relaying the server's answers cannot pass
— before copying its clock (see §6.4 for the `TRUSTED_HOSTS` note if your
server is reached by a name). The same two files make
`domovoi-apply-payload` verify the signed plugin-payload list against the
pin before it runs any plugin's `post_install` as root, and refuse one it
cannot verify:

```bash
sudo mkdir -p /usr/local/lib/domovoi
sudo install -m 0644 ~/domovoi/satellite/_ed25519.py   /usr/local/lib/domovoi/domovoi_ed25519.py
```

Neither file is required: without them the helper behaves exactly as it
did before, which is what keeps units flashed before this working.

If you skip this step the satellite still runs — with the wrong clock and zone until you `sudo timedatectl set-timezone <zone>` by hand.

### 8.3 Reboot helper and hardware watchdog (self-healing while nobody is home)

Two units died while idle for days (October 2026) and only a power cycle brought them back. The client now watches itself (`[health]` in the config: memory, the microphone, the wake loop, the link) and restarts its own service when a check fails — each check acts only when it has seen its condition twice in a row, and at most three self-restarts an hour (one of them a reboot) before it only logs. What it cannot fix from user space is a wedged radio or network stack, and for that it has one more root helper. A card from media prep dated 2026-10-09 or later has both of the following. Pushing the satellite code from the dashboard does **not** install either (both need root); a unit without them keeps working and logs *a reboot would be needed* instead of rebooting.

**The reboot helper.** After `[health] reboot_after_min` (15) minutes with no server AND a gateway that does not answer (no TCP answer on 53, 80 or 443 and no ping, or no default route at all), the client runs `sudo -n /usr/local/sbin/domovoi-reboot`, which does exactly `systemctl reboot` and refuses any argument. It never reboots while the gateway answers, nor while the core's own machine answers — a core that is down is the core's problem.

**The link-down ladder (2026-10-17).** When the link itself is down — NetworkManager not connected and no default route — the first recovery (`nmcli connection up id domovoi-home`, allowed up to 45 s) comes after `[health] link_down_escalate_min` (2) minutes instead of 5, a failed one is retried after `link_down_retry_min` (2.5), and after two failed recoveries the reboot comes at `link_down_reboot_min` (10) minutes instead of 15. Each self-check reboot in the last six hours doubles the next reboot's wait, up to `reboot_backoff_cap_min` (60), on top of the one-reboot-an-hour budget, so a link that keeps dropping cannot reboot the unit in a loop. None of it runs while the gateway or the core's own machine answers.

**The Wi-Fi reset helper.** When that `connection up` times out or fails on a link that is down, the client runs `sudo -n /usr/local/sbin/domovoi-wifi-reset`: the Wi-Fi radio off, three seconds, on, then the house profile `domovoi-home` again by name. It refuses any argument, and it does nothing while the setup hotspot's profile (`domovoi-setup`) is still saved, because turning the radio on lets NetworkManager connect to whatever it likes. Cards prepared from 2026-10-17 on have it; a unit without it skips that rung (one log line says so) and goes on to the reboot.

**The Wi-Fi security check (2026-10-22).** Before the radio reset, the client runs `sudo -n /usr/local/sbin/domovoi-wifi-adapt`: it rescans, and if the router's security changed since setup it changes the house profile's key-mgmt and PMF to match, then brings it up (the table in §8.5; it edits only `domovoi-home`, only those two settings, never a link that is up, and refuses any argument). When the router changed to something this radio cannot use (WPA3-only on a Pi Zero 2 W, 802.1X, WEP) it says so instead: the ring turns red, the reason goes in the log the server keeps and the health record, and the self-check **does not reboot** over it. It rescans every 5 minutes, so the unit comes back by itself once the router is changed back. Root's boot step (§8.4) runs the same check at every boot, before the first join can give up, so a card without this helper still adapts after a power cycle. Cards prepared from 2026-10-22 on have the helper.

**Missing base packages (2026-10-17).** The boot step that applies the network settings (`domovoi-provisioning.service`, root, every boot) also checks the base apt set of §3 once setup has finished. If one is missing — a card whose setup ran with the Wi-Fi down could lose mpg123 — it waits up to 5 minutes for a route, finishes any interrupted dpkg run (`dpkg --configure -a`), then runs `apt-get install --no-install-recommends --no-remove` for exactly those packages (20 minutes for the whole run) and records the result in `/var/lib/domovoi/base-packages.json`. On a card prepared while the server's internet access was turned off it does not go online: it installs from the card's own deb cache (`dpkg -i`) or apt's (`--no-download`) only. Until then the Health card says *reboot needed: system packages missing (…)*. It needs nothing installed beyond the satellite code push; reboot once with the network up. On a hand-built unit, `sudo ~/satellite-venv/bin/python -m satellite.base_packages` does one run by hand.

**The hardware watchdog.** The Pi's SoC has a watchdog timer; once systemd is told to pet it, a kernel or firmware wedge that stops PID 1 reboots the unit on its own instead of leaving it dead until someone pulls the plug. It is two files: a line in the boot partition's `config.txt` and a systemd drop-in.

How to add them depends on how the unit was built.

**A card from media prep before 2026-10-09 (every portal-onboarded unit so far).** The service account has no root on purpose (§6.7: it is out of the `sudo` group and `sudo -n true` fails), so none of this can be done from a shell on the unit, console included. Either prepare a new card from the dashboard (it carries both), or shut the unit down, put its card in a **Linux** machine and run, with the card's two partitions mounted (Windows can read only the boot partition, which is half of the watchdog and none of the helper):

```bash
# Where the card's partitions are mounted (names vary by distro):
BOOT=/media/$USER/bootfs
ROOT=/media/$USER/rootfs
# The service account's name, from the sudoers file media prep wrote:
sudo awk '/NOPASSWD/ {print $1; exit}' "$ROOT/etc/sudoers.d/domovoi-satellite"

# 1. The reboot and Wi-Fi reset helpers (from a checkout of this repository, run from the
#    folder that holds them), root-owned, and their argv-less sudoers lines.
#    Check the file with visudo before the card goes back: a sudoers file
#    with a mistake in it disables EVERY sudo line on the unit, including
#    the Wi-Fi recovery and the self-restart.
sudo install -o root -g root -m 0755 domovoi/satellite/scripts/domovoi-reboot "$ROOT/usr/local/sbin/domovoi-reboot"
sudo install -o root -g root -m 0755 domovoi/satellite/scripts/domovoi-wifi-reset "$ROOT/usr/local/sbin/domovoi-wifi-reset"
sudo install -o root -g root -m 0755 domovoi/satellite/scripts/domovoi-wifi-adapt "$ROOT/usr/local/sbin/domovoi-wifi-adapt"
printf '%s\n' '<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-reboot ""' \
  '<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-wifi-reset ""' \
  '<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-wifi-adapt ""' \
  | sudo tee "$ROOT/etc/sudoers.d/satellite-reboot" >/dev/null
sudo chmod 0440 "$ROOT/etc/sudoers.d/satellite-reboot"
sudo visudo -cf "$ROOT/etc/sudoers.d/satellite-reboot"

# 2. The watchdog: on in config.txt (under [all], whatever section the
#    file ends in), and petted by systemd every few seconds.
printf '\n[all]\ndtparam=watchdog=on\n' | sudo tee -a "$BOOT/config.txt" >/dev/null
sudo mkdir -p "$ROOT/etc/systemd/system.conf.d"
printf '[Manager]\nRuntimeWatchdogSec=15\n' | sudo tee "$ROOT/etc/systemd/system.conf.d/domovoi-watchdog.conf" >/dev/null
```

**A hand-built unit** (the account you created in the imager, normally in `sudo`), from a shell on it:

```bash
sudo install -m 0755 ~/domovoi/satellite/scripts/domovoi-reboot /usr/local/sbin/domovoi-reboot
sudo install -m 0755 ~/domovoi/satellite/scripts/domovoi-wifi-reset /usr/local/sbin/domovoi-wifi-reset
sudo install -m 0755 ~/domovoi/satellite/scripts/domovoi-wifi-adapt /usr/local/sbin/domovoi-wifi-adapt
sudo visudo -f /etc/sudoers.d/satellite-reboot
```

Paste these three lines (same `<username>` as §6.7; the posture note there applies). The `""` allows each helper with no arguments only:

```
<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-reboot ""
<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-wifi-reset ""
<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-wifi-adapt ""
```

Then the watchdog (`/boot/config.txt` on images older than Bookworm):

```bash
printf '\n[all]\ndtparam=watchdog=on\n' | sudo tee -a /boot/firmware/config.txt
sudo mkdir -p /etc/systemd/system.conf.d
printf '[Manager]\nRuntimeWatchdogSec=15\n' | sudo tee /etc/systemd/system.conf.d/domovoi-watchdog.conf
sudo reboot
```

After the next boot `journalctl -b | grep -i watchdog` shows systemd arming it (`Using hardware watchdog`). The **Health** card on the room's drawer (Settings → Household → Rooms → room → Settings tab, Health first; not the System → Health page) shows what the client sees of itself, and its **Last outage** block shows what the previous life left behind — see `docs/TROUBLESHOOTING.md`.

### 8.4 Network settings (applied as root at every boot)

Three settings every satellite carries since 2026-10-12, because the router kept counting the satellites as new devices and they kept dropping off the server (`satellite/net_settings.py`):

| Setting | Why |
|---|---|
| The setup hotspot profile `domovoi-setup` is **deleted** once setup is over | A saved access-point profile is one NetworkManager may pick whenever the house network is out of sight; a satellite then broadcasts `Domovoi-Setup-XXXX` instead of being on the house Wi-Fi. Deleted by that name only. |
| **Wi-Fi power saving off** (`802-11-wireless.powersave 2` on the house profile only — `domovoi-home`, or the one in use on an older card — and `iw dev wlan0 set power_save off` on the radio) | The Pi's Wi-Fi chip dozes between beacons with it on: late pongs, late wake-word turns. |
| Host name **`domovoi-<room>`** (`/etc/hostname`, `/etc/hosts`' `127.0.1.1` line; avahi restarted when running) | Every prepared card was `raspberrypi`. The router's list, DHCP and mDNS now name the room. Renamed only from `raspberrypi` or a blank, or from a name this step itself set (recorded in `/var/lib/domovoi/hostname-set`; the room was renamed). Any other name — `domovoi-pi` included — was a person's choice and is left alone. A room id with no ASCII letter or digit becomes `domovoi-<six hex digits of the Wi-Fi MAC>`, so two of them never share an mDNS name. |

**Who applies them.** `domovoi-provisioning.service` (root, before the client) runs on every boot: on an unprovisioned unit it is the setup portal; on a provisioned one it checks these three, applies whichever is missing, and exits. A **new card** gets them at the end of setup, before its first reboot as a satellite — nothing to do. An **existing card** gets them from the satellite upgrade: the upgrade replaces the code this service runs and restarts only the client, so **reboot the satellite once after upgrading it** (unplug it for a few seconds). Until it has — or while the last boot-time run reported an error — its Health card (and the Android app's satellite overview) says **reboot needed**, with the reason.

**The name reaches the router at the first boot.** A router learns a device's name from its DHCP request, which NetworkManager sends as soon as the Wi-Fi joins, with whatever host name the unit has at that moment. Renamed later in the boot, a satellite kept `raspberrypi` on the router until it next reconnected, so every satellite needed a second reboot (2026-10-12). Three things now prevent that:

- **`domovoi-hostname.service`** (root, oneshot, ordered before `NetworkManager.service` and `network-pre.target`, installed in `/usr/local/lib/systemd/system`) runs `/usr/bin/python3 -I /usr/local/lib/domovoi/set-hostname` on every boot. That is a self-contained, root-owned helper that sets the host name and nothing else, before any DHCP request. It reads only `/var/lib/domovoi/hostname-target` (the name the boot step last confirmed for the room) and `hostname-set`, never anything in the satellite account's home. It changes only a stock name or the name root set before. It never waits for the network, restarts nothing and always exits 0; NetworkManager waits at most its 30 s start timeout. Stage 1 installs and enables it on a new card. On an older card the boot step writes the helper and the unit from text it carries (atomically, without following a link) and enables the unit **once** with `systemctl --no-reload enable`. To turn it off, run `sudo systemctl disable domovoi-hostname` or `sudo systemctl mask domovoi-hostname`; the boot step leaves either alone, and the Health card says so.
- **When the boot step does the rename itself** (the first boot after the upgrade, before that unit exists, and the first boot after a room rename, which the helper cannot know of), it asks DHCP once more under the new name: `nmcli device modify wlan0 ipv4.dhcp-hostname domovoi-<room>`. This changes only the active connection; nothing is saved in the profile. NetworkManager restarts its DHCP client without leaving the network. It does this only right after an actual rename, only on the house profile, and only once the link is up (it waits up to 45 s). The router then shows the new name after a **single** reboot.
- **A new card** is named before setup joins the house Wi-Fi, so even its first DHCP request carries `domovoi-<room>`.

**What it did is on the Health card.** Each satellite's health sample carries `net_step` (what the step did on this boot) and `hostname` (the unit's name now). The Health card (Settings → Household → Rooms → room → Settings tab) and the Android app's satellite overview show them as **boot network step**, with the reason:

| State | Meaning |
|---|---|
| `applied` | Something changed this boot; the detail says what. |
| `nothing to change` | Everything was already in place. |
| `skipped` | Something was left alone on purpose, e.g. `host name 'alexs-pi' looks chosen by a person`, or `no room_id in config.toml`. |
| `failed` | Something could not be applied; the detail has the first error. It also shows **reboot needed**, because a reboot retries. |
| `not run` | Either the step has not run since the code that needs it arrived (it shows **reboot needed**), or it did not run this boot at all: the unit is enabled, but no record for this boot appeared within 3 minutes. |
| `running` | Less than 3 minutes since boot, and the step has not written this boot's record yet. |
| `not installed` | Nothing runs the step at boot: there is no `domovoi-provisioning.service`, or it is not enabled. A reboot would not help, so **reboot needed** is never shown. |

Below the state, a line says how the early unit stands when there is something to say. It may have been installed this boot (it runs from the next). It may be disabled or masked by the operator. It may not be installed because this is a hand-built card. Or it may have failed this boot: no record, with systemd's `Result` and exit status, for example `status 203` when the helper is missing. In that last case the boot step still checked the name after the network started, and re-asked DHCP if it renamed.

A satellite older than this shows neither field, and its card reads as before.

**It also keeps root's record of the server's address** (`/etc/domovoi/server.url`, which the clock helper trusts over its caller) with the server when it moves: the client finds the server again by name and saves the new address in `config.toml`; at the next boot root makes that address sign a fresh challenge for itself with the root-owned identity pin before it updates its record. A server that does not answer that boot is tried again at the next. (On a card prepared since this change the clock helper does the same check itself on every connect, so the clock follows at once.) A video satellite's kiosk is restarted when the address changes, and the kiosk launcher clears Chromium's profile lock, which names the old host after a rename.

**What changed is logged.** Each run writes `/var/lib/domovoi/net-settings.json` (root's directory, readable by the satellite user; what it changed, left alone, or could not do); the client reads it and logs every line, so it lands in the log the server keeps for the room (Settings → Household → Rooms → room → Logs, *retained*) as `network settings (applied as root at boot): changed: …`. The service's own journal has the same lines: `journalctl -u domovoi-provisioning -b`.

**A hand-built unit without that service** (installed without `--with-provisioning`) applies the same step by hand, after each satellite upgrade that changes it:

```bash
sudo ~/satellite-venv/bin/python -m satellite.net_settings   # run from ~/domovoi
```

It prints what it changed; a second run changes nothing. It installs no boot unit unless you add `--install-early-unit`. With that flag it installs `domovoi-hostname.service` and its root-owned helper; without it, the Health card says *early rename unit not installed: hand-built card*. (Under `sudo`, `$HOME` is root's. The step finds the satellite account from the code tree it runs from, `~/domovoi/satellite`.) Its client never shows *reboot needed*, because there is no boot-time step to wait for. Its Health card says **not installed**, with this command.

### 8.5 Which home Wi-Fi networks a satellite can join

The setup page (`http://192.168.4.1` on the `Domovoi-Setup-<id>` network) reads the network's security from a scan and builds the NetworkManager profile itself (`satellite/provisioning_mode.py`, `_join_plan`). It tries these settings in order, each from a fresh profile named `domovoi-home`:

| The router says | Tried, in order | Notes |
|---|---|---|
| WPA2-Personal (AES), WPA (TKIP), WPA/WPA2 | `wpa-psk` with PMF off, then `wpa-psk` with PMF optional | The second attempt covers a WPA2 router that *requires* PMF (802.11w) |
| WPA2/WPA3 mixed ("transition", "WPA3-Personal+WPA2-PSK") | `wpa-psk` with PMF off, then `wpa-psk` with PMF optional, then `sae` with PMF required | NetworkManager hands the supplicant SAE and FT (802.11r) with every `wpa-psk` profile; the Wi-Fi guard takes them out on a radio that can't finish them (below). PMF optional is for a router that requires PMF even in transition mode (802.11 status 31) |
| WPA3-only (SAE) | `sae` with PMF required, once | A 64-character hex key cannot be used with WPA3; the page asks for the password |
| Open (no password) | No security | Leave the password blank. A password typed for an open network is ignored |
| Enhanced Open (OWE) | `owe` | |
| Not in the scan (hidden, out of range, or 5 GHz only on a 2.4 GHz radio) | `wpa-psk` PMF off, then `sae`, probing for the name (`hidden yes`) | Type the name under **Not in the list?** |
| WPA/WPA2/WPA3-Enterprise (802.1X), WEP | Not tried | The page says why: a username is needed, or WEP is too old |

The network name and password go to `nmcli` as separate arguments, never through a shell, so spaces, quotes, `$`, backslashes and non-ASCII letters arrive as typed. Names are 1–32 bytes, without control characters, `"`, `{` or `}` (refused, with a message). Passwords are 8–63 printable ASCII characters, or the 64-hex-digit key itself, or blank for an open network.

**Per board:**

| Board | Bands | WPA2 | WPA2/WPA3 mixed | WPA3-only |
|---|---|---|---|---|
| Raspberry Pi Zero 2 W (CYW43436) | 2.4 GHz only | Yes | Yes (joins the WPA2 side) | **No.** Its Wi-Fi chip cannot complete SAE ([raspberrypi/linux#4976](https://github.com/raspberrypi/linux/issues/4976)); the page says to switch the router to mixed mode |
| Raspberry Pi 3 B (BCM43438) | 2.4 GHz only | Yes | Yes (WPA2 side) | No |
| Raspberry Pi 3 B+, 4, 5 (CYW43455) | 2.4 + 5 GHz | Yes | Yes (WPA2 side first) | Expected on current Raspberry Pi OS firmware (7.45.234 or newer, [firmware-nonfree#41](https://github.com/RPi-Distro/firmware-nonfree/issues/41)); not yet verified on hardware |
| Linux laptop (`install-pc.sh`) | The laptop's | Its own network settings: Domovoi does not join Wi-Fi for it | | |
| Windows PC (Windows satellite Setup) | The PC's | Windows' own Wi-Fi | | |
| Phone in room mode | The phone's | The phone's own Wi-Fi | | |

**The Wi-Fi guard (2026-10-23).** NetworkManager (1.52 on Raspberry Pi OS Trixie) hands wpa_supplicant `WPA-PSK WPA-PSK-SHA256 FT-PSK SAE FT-SAE` for every `wpa-psk` profile, PMF off included, and no profile setting changes that. wpa_supplicant prefers FT-SAE, SAE and FT-PSK (802.11r fast roaming) over plain WPA-PSK, and the Pi Zero 2 W's radio finishes none of them: against a WPA2/WPA3 mixed or mesh router (TP-Link EasyMesh turns 802.11r on) every connect request goes unanswered — `Authentication with … timed out`, then *association took too long*, which nmcli reports as "Secrets were required". `domovoi-wifi-guard.service` (root; `satellite/wifi_guard.py` installed root-owned as `/usr/local/lib/domovoi/wifi-guard`, run by `/usr/bin/python3 -I`) watches the supplicant and rewrites `key_mgmt` on each network NetworkManager adds, before it associates: no FT on any Raspberry Pi, and no SAE on a Pi Zero 2 W, Zero W or 3 B unless the network is WPA3-only. Roaming between access points still works, by plain re-association. Diagnostic overrides in `domovoi/ap.json`: `"join_no_ft": false` keeps FT, `"join_key_mgmt": "WPA-PSK"` forces a list, `"join_key_mgmt": "auto"` turns the guard off. Its lines are in `journalctl -u domovoi-wifi-guard`, and on the card in each `join_attempts` entry (`supplicant_key_mgmt`, `guard_key_mgmt`). `join_scan` also lists each access point's RSN suites (`akm`), PMF (`pmf`: no/capable/required), 802.11r (`ft`) and Wi-Fi generation (`wifi`). An attempt the access point never answered reads `no-answer`, not *wrong password*.

**When the router's security changes later**, the satellite follows it, decided from a scan, never blindly (`satellite/wifi_adapt.py`; at every boot, and when the link will not come back — §8.3):

| You changed the router to | The satellite |
|---|---|
| WPA2/WPA3 mixed (from WPA2) | Turns PMF off on `domovoi-home` and rejoins on the WPA2 side |
| WPA3-only | Pi 4 / Pi 5: switches to WPA3 (SAE, PMF required). **Pi Zero 2 W, Zero W, Pi 3 B: can't** — red ring, and *"the router switched to WPA3-only; this speaker needs WPA2/WPA3 mixed mode"* in the room's log and health; no reboots, a rescan every 5 minutes |
| WPA2 again (from WPA3-only or mixed) | Back to `wpa-psk`, PMF off; PMF optional if the router requires it. A failed recovery on a mixed router tries the other of the two |
| Enterprise (802.1X), WEP, no password | Says so (same places), doesn't reboot |
| A new name or password | Not something it can follow: set the speaker up again |

**When a join fails** the page says why, in one of these: the password wasn't accepted; the network couldn't be found (with the 2.4 GHz note on a 2.4 GHz-only radio); the router took too long; the router gave no address; WPA3-only; enterprise; WEP; the radio wasn't ready. Only the first is called a password problem. NetworkManager's own reason follows in brackets. The same words, without the network's name, go on the card: put it in any PC and open `domovoi/device-info.json`. `error` is the reason; `join_log` holds the last lines NetworkManager and wpa_supplicant wrote about the join (for example `reason=WRONG_KEY`), with the network name, the password and hardware addresses removed. Since 2026-10-22 it also has `join_scan`, every access point broadcasting the chosen name (labelled `AP-1`, `AP-2` … strongest first, with the last two bytes of its address, its security flags, channel, frequency and signal), and `join_attempts`, one entry per try: the key-mgmt and PMF used, which access point and frequency it tried, the outcome, the 802.11 reason and status codes in words, and the wpa_supplicant / NetworkManager lines for that try. Two access points on one name with different settings, or a different password on one of them, show up there. After a failed join the setup page comes back with the same network, room and server address chosen (never the password); until a network is chosen the list reads *Choose your network*.

**Pinning one access point (diagnostic only).** To find out which of two access points broadcasting one name a satellite can join, add `"join_bssid": "aa:bb:cc:dd:ee:ff"` (that access point's 2.4 GHz address, from its admin page) and/or `"join_band": "bg"` to `domovoi/ap.json` on the card's boot partition, then set up again. The setup join then uses only that access point; once it has joined, the pin is taken off the house profile so the satellite roams as usual. Remove the keys afterwards. It is not a fix: a satellite should join whichever access point is strongest.

### 8.6 The boot partition is FAT (writes that survive a pulled plug)

The card's boot partition (`/boot/firmware`, `/boot` on older releases) is FAT: no journal, and a satellite is usually switched off by pulling its plug. On 2026-10-23 a card pulled after a failed Wi-Fi join held a `domovoi/device-info.json` Windows called "corrupted and unreadable". Stage 1 had rewritten it in place, unsynced, about fifteen times a first boot.

What the satellite writes there, and how often:

| File | Written by | How often |
|---|---|---|
| `domovoi/device-info.json` | stage 1 (`info`) | once per step on first boot, about 15 writes, again after a power cut mid-setup |
| | provisioning mode (`satellite/setup_report.py`) | when setup changes state: hotspot starting, up, failed, a phone joined (checked every 30 s, written only when the count rises), the page opened, the hotspot closed, the join's result (with `join_log`, `join_scan` and `join_attempts`) |
| | stage 2 | once, `status: active` |
| `config.txt` | stage 1 (HAT overlay, appended) | once; provisioning mode removes the gadget overlay once, after adoption |
| `cmdline.txt` | stage 1 (removes its first-boot hook) | once; provisioning mode removes the gadget module once, after adoption |
| `overlays/*.dtbo` | stage 1 (HAT boards) | once |

Nothing else: `ap.json`, `payload.*`, `build-info.json` and `server-identity.json` are written by media prep on the PC and only read on the device, and every log, status and health file is on the ext4 root (`/var/log`, `/var/lib/domovoi`, `~/.domovoi`).

Every one of those writes goes through one helper: `satellite/boot_write.py` in Python, `boot_put` / `boot_copy` / `boot_info` (`domovoi/satellite_media/templates/boot-write.sh.tmpl`, rendered into both stages) in shell. Each writes a temporary file beside the target, syncs it, renames it over the target and syncs the filesystem again (`os.sync()` / `sync -f`; on vfat a directory fsync alone does not put the rename on the card). A power cut leaves the old file or the new one, never half of either. Nothing is written when the content is already there, an empty write is refused, and when only the report's clock and retry counter moved, provisioning mode rewrites it at most every 30 minutes. A retry loop no longer marks the card "starting" on every turn. Guard tests (`satellite/tests/test_boot_write.py`, `domovoi/tests/test_satellite_boot_writes.py`) fail on any other write to the boot partition. A report that no longer parses is replaced, not left unreadable; the server's adoption scan and the adopt call already treat an unreadable `device-info.json` as no device.

**The mount options stay as Pi OS ships them** (`vfat defaults`, fsck pass 2, so the FAT is checked and repaired at every boot). Neither the card image nor first boot changes `/etc/fstab`, and this doesn't either:

- `sync` makes every write to the partition synchronous, including the tens of megabytes of kernel, firmware and initramfs files a Pi OS update writes there. Those updates get much slower and the card wears faster, and a rename is still not atomic.
- `flush` only starts writeback sooner. It narrows the window without closing it.
- `/etc/fstab` belongs to Pi OS, and one bad line there sends the unit to emergency mode with no network.

Syncing after each of our writes gives the guarantee that matters, and those writes are rare.

## 9. Label the hardware

- [ ] Stick a label on the Pi case with: hostname, room, IP, **HAT version (V1/V2.0)**. Future you will be grateful.
- [ ] Note the same in a `satellites.txt` somewhere you'll find it.

---

## When this checklist is done

You should have:

1. A Pi at `domovoi-<room>.local` (or the reserved IP) with SSH access from your laptop
2. Working mic capture + speaker playback through the ReSpeaker HAT, at audible volume
3. A Python venv with all satellite deps installed and the wake-word ONNX models downloaded
4. `~/.domovoi/config.toml` populated with the right `room_id` and `domovoi_url` (and, on a prepared card, `server_fingerprint`)
5. The satellite client running under systemd as `domovoi-satellite.service` and auto-starting on boot
6. Network reachability confirmed both directions between the Pi and the Domovoi server
7. The sudoers entries in place: Wi-Fi self-heal (§6.7), self-restart (§8.1), the clock helper (§8.2) and the reboot and Wi-Fi helpers (§8.3)

---

## Operating the satellite

Once the systemd unit is in place, use these commands for everyday operation. None of them require an SSH session that stays open — fire and forget.

```bash
sudo systemctl status domovoi-satellite      # is it running, is it healthy
sudo systemctl restart domovoi-satellite     # apply code changes after rsync
sudo systemctl stop domovoi-satellite        # take it down (won't auto-start until next boot or `start`)
sudo systemctl start domovoi-satellite       # start it again
sudo systemctl disable domovoi-satellite     # stop auto-starting on boot (doesn't stop the running instance)
sudo systemctl enable domovoi-satellite      # re-enable auto-start
journalctl -u domovoi-satellite -f           # tail logs (Ctrl+C exits the tail; doesn't affect service)
journalctl -u domovoi-satellite --since "10 min ago"   # historical logs without tailing
```

**Iterating on satellite code by hand** (developers; otherwise use **Upgrade satellite** under Settings → Household → Rooms → the room → Overview, which pushes the server's current satellite code and restarts the satellite) — from the server's checkout, rsync + restart in one go:

```bash
rsync -av --exclude __pycache__ \
    satellite/ domovoi-<room>.local:~/domovoi/satellite/
ssh domovoi-<room>.local "sudo systemctl restart domovoi-satellite"
```

**Status output to expect** when healthy: `Active: active (running)` plus a recent log line like `listening for wake word 'domovoi_v1' in room '<room>'` (`listening for wake words [...]` on a room with more than one). If `Active:` shows `failed`, `journalctl --since "10 min ago"` gets you the death log. After fixing the underlying issue, `start` brings it back.

**Hard reset path** (rare — only if the satellite is wedged in a way `restart` doesn't fix): `sudo reboot` on the Pi. The systemd unit auto-starts on boot, so the satellite comes back without manual intervention.

---

## Pairing token (WS auth)

Each satellite authenticates its WebSocket to the Domovoi server with a **pairing token** — a per-device secret that stops another machine on the LAN from opening the voice socket as one of your rooms (e.g. `kitchen`) and, via drop-in, listening in.

**It is automatic.** On its first boot the client generates a random token (`secrets.token_hex(32)`) and writes it to the sidecar:

```
~/.domovoi/pairing_token       # 64 hex chars, mode 0600, one per device
```

It's sent in every `hello` frame's `pairing_token` field. The server stores only the token's **sha256** (never the raw token) in the `satellite_pairings` table and binds the room to it: the first token a room presents is parked for an admin to approve (strict pairing, the default) or claims the room on the spot (only where strict pairing is turned off), and from then on that room's connection must present the matching token or the server refuses it (logs a warning, sends `{"type":"error","reason":"pairing_rejected"}`, and closes the socket).

The server requires a token for **every** room by default (`SATELLITE_PAIRING_STRICT=true`), and a room's first pairing waits for an admin to approve it by the code the satellite says. Only a server that turned strict pairing off still accepts a tokenless connection for a room that has never paired (backward-compatible with older satellites), and such a room can never drop in on, or announce into, another room.

**Nothing to do during provisioning.** Don't copy a token between Pis — each device generates its own, and a room can only be held by one token at a time.

### Re-pairing after a re-flash or device swap

If you **re-flash the SD card**, **replace the Pi**, or **move a room to a new device**, the new device generates a *fresh* token that won't match the one the server has on file for that room — so its `hello` is refused (case: token mismatch) and it can't connect. Clear the old pairing so the new device can re-pair:

- **From the dashboard:** Settings → Household → Rooms → open the room → **Overview** → **Reset pairing**. The pairing status line shows "paired since …" / "unpaired". (Admin login required — resetting pairing is a security action.)
- **Effect:** the server deletes the room's `satellite_pairings` row; the next `hello` from that room is a first pairing again: it waits on the dashboard for you to approve it by the six-digit code the new device says (or, where strict pairing is turned off, claims the room with the new device's token).

You do **not** need to reset pairing for a normal `restart`, `upgrade`, or `reboot` — the token sidecar survives those (it lives in `~/.domovoi/`, outside the code tree). Only a wiped config dir / new device needs a reset.

If a device's token sidecar is ever lost (e.g. `~/.domovoi/pairing_token` deleted) while the room is still paired to the old token, reset the pairing from the dashboard and let the device generate + claim a new one on its next connect.

---

## Appendix: XVF3800 USB 4-Mic Array

The **ReSpeaker XVF3800 USB 4-Mic Array** is an alternative to the 2-Mics HAT. It's a USB Audio Class device with an on-chip XMOS DSP (AEC, 60 dB AGC, beamforming, noise suppression, VAD, DoA), a 12× WS2812 LED ring, and its own 3.5mm/JST speaker output. The satellite handles all the board-specific differences when you set `[device] profile = "xvf3800_usb"` — this appendix covers only what differs from the HAT checklist above.

> **Swapping an existing HAT satellite over to the XVF3800?** Don't re-flash — see [`MIGRATION_HAT_TO_XVF3800.md`](MIGRATION_HAT_TO_XVF3800.md) for the in-place swap (which cords to move, config changes, and what to test). This appendix is for provisioning a *fresh* Pi.

### A. Hardware

- [ ] Pi Zero 2 W (or any Pi). **No GPIO header needed** — the array is USB, not a HAT.
- [ ] ReSpeaker XVF3800 USB 4-Mic Array + its USB cable.
- [ ] **Powered speaker plugged into the ARRAY's own 3.5mm jack (or JST connector)** — NOT the Pi. This is mandatory: the XVF3800's acoustic echo canceller uses the playback signal it drives out that jack as its echo reference. If the speaker is on a different output, AEC has nothing to cancel and barge-in will false-trigger on the bot's own voice.
- [ ] **If that speaker is a STEREO powered-pair, add a 3.5mm mono→stereo adapter.** The array's output is **mono** (single channel — `speaker-test -c2` plays only *Front Left*; the right DAC channel isn't wired to the jack, and no `xvf_host AUDIO_MGR_OP_R` reroute lights it). A full AV receiver fills all its speakers from the one input, but a stereo powered-pair (active speaker + a passive one daisy-chained off it) leaves the **second speaker dead**. A cheap **mono→stereo adapter** (mono *male* → stereo *female*) at the speaker input copies the live channel to both — verified in-field, and it evens out loudness/balance. **Standing rule: this setup gets the adapter by default.** (The output is also line-level → see the `[playback] gain` make-up-gain note in `MIGRATION_HAT_TO_XVF3800.md`.)
- [ ] microSD, power supply, etc. — same as the HAT (§1 below).

### B. Skip the HAT-only steps

You do **not** do any of these for the XVF3800:
- §0 (HAT version / WM8960-vs-TLV320) — N/A.
- §4 (dtoverlay) and §4a (card-0 pinning / HDMI removal) — the array enumerates as a USB sound card on its own; no overlay.
- §4b (SPI for APA102) — the XVF3800 LEDs are WS2812 on the array, driven over USB (see §E), not SPI.

### C. Flash + base packages

Do §1–§3 as written (the array works on Trixie or Bookworm). `mpg123`, `alsa-utils`, `portaudio19-dev`, `libasound2-dev` are all still needed.

### D. Plug in + verify the USB audio device

- [ ] Plug the array into the Pi's USB port and the speaker into the array's jack.
- [ ] `aplay -l` and `arecord -l` should list the array (a `USB Audio` / XMOS device). Note its **card number** — it is usually **not** card 0.
- [ ] Smoke test capture (the 2-channel firmware presents ch0 = Conference, ch1 = ASR beam; the client uses ch1):

```bash
arecord -D plughw:CARD=<arrayname>,DEV=0 -f S16_LE -r 16000 -c 2 -d 5 /tmp/test.wav
aplay  -D plughw:CARD=<arrayname>,DEV=0 /tmp/test.wav
```

Get the exact `CARD=` name from `arecord -L` (it's usually `Array`). The shipping firmware enumerates **S16_LE, 2 channels, 16 kHz** — confirm with `arecord -D hw:CARD=<arrayname>,DEV=0 --dump-hw-params -d 1 /dev/null` (look at `FORMAT` / `CHANNELS` / `RATE`). If yours reports something else, note it — the `xvf3800_usb` profile's `capture_dtype`/`capture_channels` would need to match. The XVF3800 does its own *input* gain (60 dB AGC) — you should **not** need `alsamixer` for capture. **Output** volume is voice-controlled at runtime ("set the volume to 50", "turn it up") — the satellite drives the array's `PCM` control via the `[audio] output_mixer_control` setting (default `PCM` on the xvf profile) and reports the level back to the server, so there's no manual mixer/`alsactl store` step. The array's 3.5mm jack is line-level and TTS is normalized below full scale, so Domovoi's voice (and the wake-word greeting clips) can sound faint even at `PCM` 100% — set a software make-up gain with `[playback] gain` (start ~`3.0`, range `2.0`–`4.0`; it boosts the voice and the local clips together, music untouched). For a bigger lift, the array's amplified JST speaker output is louder than the line-level jack.

- [ ] **Pi Zero 2 W / older Pis — force full-speed USB.** The XVF3800 enumerates at USB high speed if allowed, and at high speed on the Pi's controller its capture stream is **not audio**: `mic_probe.py` reads `frames/sec ≈ 128000` (~8× the 16 kHz asked for), and the samples are junk — measured at 13 distinct values per 480-sample block, held in runs of eight. No resampling recovers it. The symptom is relentless `mic queue overflowing` and a wake word that never fires. Fix: add `dwc_otg.speed=1` to the **single line** of `/boot/firmware/cmdline.txt` (do not add a newline — a malformed cmdline can stop the Pi booting), then `sudo reboot`. Cards from media prep get this token at prepare time; USB-adopted units get it when adoption reverts gadget mode. Host mode itself comes from the OTG adapter's ID pin under the Pi's default `dwc_otg` driver. **Do NOT add `dtoverlay=dwc2,dr_mode=host`.** It was documented here for a while as a way to run a plain data cable without an OTG adapter, and as "clocking the audio correctly". It does neither reliably: it replaces `dwc_otg`, which makes `dwc_otg.speed=1` inert, and it enumerates the array at high speed — the broken mode. It worked exactly once, on one lucky full-speed enumeration, and both boards we own fail with it. Verify: `mic_probe.py` should read `frames/sec ≈ 16000`, the client log should show `usb device … speed=12 Mbit/s`, and there should be no `mic delivers … the negotiated rate` error at startup.

### E. Install the `xvf_host` LED/control tool

The 12-LED ring is driven through Seeed's `xvf_host` CLI (it also configures the chip). Without it the satellite still runs — the ring just stays dark, which on a finished unit reads as a dead device rather than a plain one.

> **A card from media prep has already done all of this.** The tool is fetched into the `xvf_host` cache bucket at one pinned upstream commit (`XVF_HOST_COMMIT` in `domovoi/satellite_media/fetchers.py`, with the sha256 of `xvf_host` and `libcommand_map.so` checked before anything reaches the cache — a branch tip never ships), travels in the payload, and stage 1 installs it to `/opt/xvf3800` with the root-owned wrapper `domovoi-xvf`, its sudoers entry and `libusb-1.0-0` alongside. The steps below are for a satellite you are building by hand; check out that same commit rather than the branch.

`xvf_host` is **not** a single file — it loads `libcommand_map.so` (and other companion files) from its *own* directory, so it must stay alongside them. Install the whole `rpi_64bit/` folder, don't copy just the binary (a lone binary fails with `libcommand_map.so: cannot open shared object file`).

```bash
sudo apt install -y libusb-1.0-0     # xvf_host links against libusb
git clone https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY.git ~/xvf3800-src
sudo cp -r ~/xvf3800-src/host_control/rpi_64bit /opt/xvf3800
sudo chmod +x /opt/xvf3800/xvf_host
```

- [ ] Quick LED test (runs with no missing-lib error): `sudo /opt/xvf3800/xvf_host led_effect 3 && sudo /opt/xvf3800/xvf_host led_color 0x00ff50` turns the ring solid green; `sudo /opt/xvf3800/xvf_host led_effect 0` turns it off.

`xvf_host` typically needs root for USB access. The satellite probes a plain call first, then `sudo -n` through the root-owned wrapper `/usr/local/sbin/domovoi-xvf` (`satellite/xvf_guard.py`: only the LED verbs and the five DSP parameters with plain numbers, see §6.7), then the tool itself. Install the wrapper and give it, not the tool, a passwordless sudoers entry: the tool has options that load a library and write the chip's saved settings, so a free-argument line for it is a way to root.

```bash
sudo install -m 0755 -o root -g root ~/domovoi/satellite/xvf_guard.py /usr/local/sbin/domovoi-xvf
sudo visudo -f /etc/sudoers.d/satellite-xvf
# add (replace <username> with the service user):
<username> ALL=(root) NOPASSWD: /usr/local/sbin/domovoi-xvf
```

- [ ] Verify no prompt: `sudo -n /usr/local/sbin/domovoi-xvf led_brightness 64` returns without asking for a password, and `sudo -n /usr/local/sbin/domovoi-xvf SAVE_CONFIGURATION` is refused.
- [ ] Point the client at it — since it's not on `PATH`, set the path in `~/.domovoi/config.toml`:
  ```toml
  [leds]
  xvf_host_path = "/opt/xvf3800/xvf_host"
  ```

### F. Python env + config

Do §6.1–§6.3 (venv, code, deps) unchanged. Then in `~/.domovoi/config.toml`:

```toml
[device]
profile = "xvf3800_usb"

[audio]
# A device-NAME substring is reboot-proof — card/index numbers can shuffle
# (especially while a HAT overlay is still loaded), but the name always
# resolves to the array. Get it from `python -m satellite.client --list-devices`.
input_device = "reSpeaker XVF3800"     # or the numeric index
output_device = "reSpeaker XVF3800"    # MUST be the array (AEC reference)

[music]
alsa_device = "plughw:CARD=Array,DEV=0"   # name-based; `Array` from `arecord -L`
```

**Portal-onboarded units write all three of these automatically** — `apply_provision` pins `[audio] input_device`, `[audio] output_device` AND `[music] alsa_device` from the device profile. You only set them by hand on a card you built manually. Until 2026-09-10 it wrote only the two `[audio]` keys, so prepared cards shipped with TTS going through the array while music, the wake greeting and the canned clips went out the ALSA default — audio the chip never plays is audio its AEC cannot cancel (the greeting then overlapped command capture on exactly that assumption; music still needs it, since the wake word is listened for over the music). If you have a satellite provisioned before then, check `[music] alsa_device`: `default` means it never got pinned.

Selecting the profile auto-disables the ALSA mic-gain tune and the software noise-gate auto-calibration (the chip does both on-chip) and keeps barge-in on normal VAD (on-chip AEC cancels the echo) — you don't set those by hand.

- [ ] First run (§6.6) — you should additionally see `device profile: xvf3800_usb (...)` and `mic capture: int16 2ch, selecting channel 1 (ASR beam) → mono int16` in the log, and the LED ring should track idle→listening→thinking→speaking. If you see the `output_device is unset` warning, pin it (§F above).

### G. Shared remaining steps

§6.7 (wifi sudoers), §7 (networking), §8 (systemd autostart), §9 (label — note "XVF3800 USB" instead of HAT version) all apply unchanged.

---

## Known landmines

- **V1 vs V2.0 confusion** — see step 0. Different codecs, different overlays. The seeed wiki's main page lists "WM8960" but V2.0 actually has a **TLV320AIC3104**. Symptom of using the wrong overlay: `wm8960 1-001a: Failed to issue reset` in dmesg, no audio device in `arecord -l`. Fix: rebuild and install the matching `respeaker-2mic-v<N>_0-overlay.dtbo`.
- **Header not soldered** — easy to overlook, kills everything. Solder first.
- **Underpowered USB supply** — Pi Zero 2 W browns out under WiFi + audio load with weak chargers. 2.5 A minimum. Check `vcgencmd get_throttled` — anything other than `0x0` means brownout history.
- **HAT not fully seated** — partial seating presents the same symptoms as a missing/wrong driver: no I2C device on the bus, codec probe fails. Reseat with even pressure on all four corners before chasing software.
- **Old `seeed-voicecard` DKMS approach is dead** — the `respeaker/seeed-voicecard` repo (and its forks like HinTak's) is the *old* way and breaks on every kernel bump. Use `Seeed-Studio/seeed-linux-dtoverlays` instead — it's a pure dtoverlay, no kernel module to maintain.
- **Default codec gain is near-silent** — first playback after install will sound barely audible. Run `alsamixer -c 0` and push playback channels to 80%, then `sudo alsactl store` to persist.
- **`pulseaudio` vs `pipewire`** — Pi OS Lite ships neither by default; ALSA direct is fine and simpler. Don't install pulseaudio unless something else demands it.
- **Changed your router's security?** The satellite adapts (§8.5): mixed mode and WPA2 just work, at the next boot or within minutes. **WPA3-only needs mixed mode on a Pi Zero 2 W**: its radio can't do WPA3, so the ring goes red and the room's log says so, and it rejoins on its own once the router is back on WPA2/WPA3 mixed.
- **Pi Zero 2 W memory** — 512 MB RAM. openWakeWord runs, with little headroom; it is one reason a Zero runs at most three wake words at once (a bigger Pi runs five).
