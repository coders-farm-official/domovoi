# Running the Domovoi server on Linux

Linux and Windows are both supported server hosts, and they run the same
stack. On a Windows 11 PC the one-click installer
([WINDOWS_HOST.md](WINDOWS_HOST.md)) puts everything on this page inside a
private WSL2 distro, so the PC you already have, gaming PC and its NVIDIA
GPU included, makes a fine host. This page is for a Linux machine, and for
what runs inside that distro.

On a dedicated always-on box, especially one without NVIDIA, Linux is the
simplest host: no Windows layer, and systemd from the start. The table
below is what differs from running the server natively on Windows (the
by-hand route in the README). Nothing here is a workaround for a Windows
assumption; the platform-specific paths are guarded and both are maintained.

Read alongside: [Setup runbook](SETUP_RUNBOOK.md) (the ordered bring-up) ·
[Windows installer](WINDOWS_HOST.md) (this stack inside WSL2) ·
[Running without an NVIDIA GPU](CPU_HOST.md) (model and device settings)

---

## What gets better

The Windows-first case rests almost entirely on CUDA. Take CUDA away and
the ledger flips:

| | On Windows, by hand | On Linux |
|---|---|---|
| **CUDA DLL preloading** | `domovoi/bootstrap.py` preloads cuBLAS/cuDNN by hand because the Windows loader ignores `add_dll_directory()` for dependent DLLs. The plugin loader asserts it ran. | The whole module is `if sys.platform != "win32": return ()`. Dead code. It's the single biggest piece of Windows-specific engineering in the repo, and you skip it. |
| **Wake-word training** | openWakeWord's training pipeline (piper-sample-generator) is Linux-only, so it runs in a Linux container under Docker Desktop. | On the server itself, in a container on its own Docker Engine, switched on from the dashboard (Settings → Voice → Wake words); an NVIDIA GPU gets its container runtime from the install and the update unit. See [Wake-word training](#wake-word-training). |
| **External binaries** (`ffmpeg`, `fpcalc`/Chromaprint, `mpg123`) | Download, unzip, put on PATH by hand. | `apt install`. |
| **`faster-whisper` install** | `pip install --no-deps -r requirements-no-deps.in`: without the dependencies it declares (PyAV), which Domovoi doesn't use. | The same, from the hash-pinned `requirements-linux-py314-no-deps.lock`. |
| **Docker** | Docker Desktop — a whole application, its own RAM overhead, its own licensing question. | Native Docker Engine. The core drives containers through the `docker` CLI (`mpd_provisioner.py`), so nothing else changes. |
| **Autostart** | Scheduled task at boot, or a service wrapper. Fiddly. | systemd. Units below. |
| **Ollama on an AMD/Intel iGPU** | ROCm support on Windows is thin. | Better supported, if you ever want to experiment. Still optional — see [CPU_HOST.md](CPU_HOST.md#what-about-the-integrated-gpu). |

The Windows installer takes the Linux column: its WSL distro runs this
page's systemd units, native Docker Engine and wake-word trainer, so
nothing in the left column applies to it.

## What to know going in

Five differences. The first three may need something from you; the last
two are already handled and are listed so you know why you don't have to
think about them.

### 1. The system-voice fallback is optional on Linux

TTS falls back through `piper → system`. The `system` rung is the
OS's own synthesizer — pyttsx3/SAPI on Windows, `say` on macOS, and on
Linux **`espeak-ng` if you install it**. It's robotic, and it is only the
floor beneath the Piper voice for when that voice is missing or broken.

Domovoi doesn't install `espeak-ng`: its voices are spoken by its own
text-to-phoneme converter on ONNX Runtime, and espeak-ng is GPL. Without
a system synthesizer
the chain simply ends at Piper. If you want the floor anyway:

```bash
sudo apt install -y espeak-ng
```

(`espeak` works too if that's what your distro carries.) What matters
more is that the Piper voices are on disk: the provisioning script fetches
all three, and the core fetches a missing one on first use.

### 2. USB satellite adoption needs auto-mounting

The dashboard's adopt-a-satellite-over-USB flow scans for removable
drives. There *is* a real Linux implementation —
`_removable_linux()` in `web/backend/api/files_security.py` parses
`/proc/mounts` and checks `/sys/block/<dev>/removable` — but it only sees
volumes that are **already mounted**. Windows assigns a drive letter
automatically; a headless Ubuntu Server does not mount USB storage at all.

Two smaller degradations in the same flow: the FAT volume-label
pre-filter is skipped (`_volume_label()` returns `None`, and the check is
written so that falls through safely rather than rejecting the drive), and
the Windows raw-volume flush after writing `provision.json` no-ops — but
the write does `fsync` + atomic `os.replace` + a directory `fsync`, so the
rename is durable on POSIX even if the card is yanked immediately.

If you want to try this flow, install `udisks2` and an auto-mount helper,
or point the scanner at a fixed mountpoint:

```bash
export SATELLITE_ADOPTION_SCAN_DIRS=/media/domovoi/setup
```

**You rarely need it.** USB adoption is the bench route. A new
room's default is the Wi-Fi setup portal, which never touches the server's
USB ports ([SATELLITE_HARDWARE.md](SATELLITE_HARDWARE.md)). And if the
server can't mount the card, pick **download overlay zip** when you prepare
it (Settings → Household → Rooms → prepare a room's SD card) and unzip it onto the card
from another computer. USB adoption still has an open checklist of its own
([HARDWARE_VALIDATION.md](HARDWARE_VALIDATION.md)); the manual path in
[`satellite/PROVISIONING.md`](../satellite/PROVISIONING.md) is the proven
fallback.

### 3. Restart-from-the-dashboard needs one sudoers line

The version panel's **Restart to apply changes** button bounces both
services so pulled code actually loads, and **Restart Domovoi** (an admin's,
whenever nothing is waiting to load) bounces them so a hand edit of
`domovoi/.env` or a restart-tier setting takes effect. The service user
can't do that unaided, so grant exactly that one command — the same
single-command pattern the satellite uses for its own self-restart
([`PROVISIONING.md`](../satellite/PROVISIONING.md) §8.1). Without the grant
the panel shows the command to run instead.

> **Prefer the update unit.** A bare bounce loads new code but does not
> install new dependencies, run new migrations or rebuild the MPD image.
> With `domovoi-update.service` installed ([Updates from the
> dashboard](#updates-from-the-dashboard)) the same button does all of
> that, health-checks the result and rolls back if it fails. It needs its
> own one-line grant, shown there. What follows is the plain bounce, which
> is what the button does on a host without the unit.

```bash
sudo visudo -f /etc/sudoers.d/domovoi-restart
```

```
domovoi ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block restart domovoi-core.service domovoi-web.service
```

Replace `domovoi` with the `User=` from your unit files. Verify without
actually restarting anything:

```bash
sudo -n -l /usr/bin/systemctl --no-block restart domovoi-core.service domovoi-web.service
```

That's the same probe the server runs to decide whether to offer the
button; `domovoi/self_restart.py` reports `restart_capable` from it. Skip
this and nothing breaks: the panel shows the manual `systemctl` command
instead of a button.

> Both units are bounced together on purpose: a pull moves the whole
> checkout, and core and web import from the same tree, so restarting one
> would leave the other serving stale code — the confusion the version
> panel exists to end.

### 4. `host.docker.internal` doesn't exist (handled)

Chat mode's Letta container reaches the host's Ollama at
`host.docker.internal`, which Docker Desktop provides and native Docker
Engine does not. Affects `OLLAMA_BASE_URL` in the `letta` service and the
`letta_tool_callback_url` setting. The `letta` service in
`domovoi/docker-compose.yml` maps the name explicitly:

```yaml
    extra_hosts:
      - "host.docker.internal:host-gateway"
```

Docker Desktop provides the name natively and ignores the mapping, so the
one compose file works on both platforms. Nothing to do; noted here because
any *new* container that needs to reach the host wants the same two lines.

### 5. Cosmetic: no GPU readout without NVIDIA (nothing to do)

The dashboard's Models page reads GPU stats from `nvidia-smi`. It's
guarded by `shutil.which()`, so it degrades cleanly to blank rather than
erroring. CPU, RAM, and disk still come through via `psutil`.

---

## Which distro

Domovoi's Linux install (the one command below, and `provision.sh`
behind it) runs on these x86_64 systems:

| System | Installed as | The venv's Python |
|---|---|---|
| **Ubuntu Server 26.04 LTS** | what Domovoi is made for (the Windows installer's distro is the same) | Ubuntu's own `python3`, 3.14 |
| **Debian 13** (trixie) | Debian: Docker from Docker's Debian repository | Domovoi's own CPython 3.14 ([below](#the-python-the-venv-runs-on)) |
| **Linux Mint 22.x**, **Pop!_OS 24.04** | the Ubuntu release they are built on (`UBUNTU_CODENAME` in `/etc/os-release`: 24.04, noble), Docker's noble packages | Domovoi's own CPython 3.14 |

- **Another Ubuntu** goes on with a warning (and, from a terminal, asks
  first): Ubuntu 24.04 gets the noble packages above; a release the pins
  don't cover gets 26.04's, as it always did, which may not install.
- **Another Ubuntu derivative** (one whose `ID_LIKE` names `ubuntu`) on
  24.04 or 26.04 goes on as that Ubuntu, with a warning that Domovoi
  hasn't been tried on it; one built on another Ubuntu release stops.
- **Debian other than 13** stops, and so does everything else: Fedora,
  Arch, openSUSE and the rest are not supported yet. Their packages,
  Docker's repositories and the paths the units rely on differ, and each
  would need its own fresh-install test. To ask for one, open an issue:
  <https://github.com/coders-farm-official/domovoi/issues>.

The check is made twice, before anything is downloaded: `install.sh`'s
gate and `provision.sh`'s first step (`preflight`), from `/etc/os-release`
(`ID`, `VERSION_ID`, `ID_LIKE`, `UBUNTU_CODENAME`).

Every system gets the same system packages: each name `provision.sh`
installs (`python3`, `python3-venv`, `python3-dev`, `build-essential`,
`pkg-config`, `libasound2-dev`, `git`, `ffmpeg`, `mpg123`,
`libchromaprint-tools`, `xorriso`, `tesseract-ocr`, `tesseract-ocr-eng`, `zstd`, `ca-certificates`, `curl`,
`gnupg`, `tzdata`, `sudo`) is a package of that name in Debian 13 and
Ubuntu 24.04 too, so nothing is mapped. What differs is Docker:

| System | Docker's repository | Suite | `docker-ce` pin |
|---|---|---|---|
| Ubuntu 26.04 | `https://download.docker.com/linux/ubuntu` | `resolute` | `5:29.8.1-1~ubuntu.26.04~resolute` |
| Ubuntu 24.04, Mint 22, Pop!_OS 24.04 | `https://download.docker.com/linux/ubuntu` | `noble` | `5:29.8.1-1~ubuntu.24.04~noble` |
| Debian 13 | `https://download.docker.com/linux/debian` | `trixie` | `5:29.8.1-1~debian.13~trixie` |

The same release everywhere, and one signing key (Docker's Debian and
Ubuntu key files are the same file), pinned by fingerprint in
`scripts/linux/provision-manifest.conf` with every package's version.

**Internet "never"** turns the system's own background jobs off on Debian
as on Ubuntu ([Internet or not](#internet-or-not)): the units installed
there are apt's two timers (which are what start Debian's unattended
upgrades) and `unattended-upgrades.service`; Ubuntu's news, Pro, crash
report and snap timers aren't there, so there is nothing else to mask.
Debian's `popularity-contest` is a daily cron job that reports only when
the administrator said yes to it at install (`PARTICIPATE="yes"` in
`/etc/popularity-contest.conf`; the default is no): that is their answer,
so it is left as it is, and the os-jobs step says so when it is on
(`sudo dpkg-reconfigure popularity-contest` turns it off).

A fresh install on Ubuntu 26.04 and on Debian 13, with an update and a
rollback after it, runs every week and on every change to the Linux
scripts: [The fresh-install test](CONTRIBUTING.md#the-fresh-install-test).

### The Python the venv runs on

Every Python package is installed hash-checked from
`requirements-linux-py314.lock`, which is for one Python, CPython 3.14:
Ubuntu 26.04's own (`python3 3.14.3-0ubuntu2`). Debian 13 ships 3.13 and
Ubuntu 24.04 3.12, and a lock for each would be another set of wheels to
check and keep. So on a system whose `python3` is not the lock's Python,
`provision.sh` installs the CPython 3.14 the manifest pins and builds the
venv from that instead (`scripts/linux/python-runtime.sh`):

- **What:** CPython as [python-build-standalone](https://github.com/astral-sh/python-build-standalone)
  builds it (the builds `uv` installs), `python_version` and
  `python_build` in the manifest, installed by
  [uv](https://github.com/astral-sh/uv) at `uv_version`. uv is MIT or
  Apache-2.0, the build scripts MIT, CPython PSF-2.0.
- **Checked:** both downloads by their SHA-256 in the manifest
  (`uv_sha256`, `python_sha256`) before anything in them runs; uv then
  installs CPython from that checked file (a local mirror, so it downloads
  nothing itself) and checks the SHA-256 it carries for it, which is the
  same one.
- **Where:** `/usr/local/lib/domovoi-python/<build>/cpython-<version>-linux-x86_64-gnu/`,
  root's and readable by everyone, which the units' sandbox
  (`ProtectSystem=strict`) lets the services read. uv itself is not kept.
  The venv names the interpreter (`home =` in
  `/opt/domovoi/.venv/pyvenv.cfg`); everything else runs the venv's
  `python` as on Ubuntu, so the units, the update unit and its re-sync
  from the lock need nothing different.
- **A new pin** (a later commit names another build) is installed beside
  the old one, never over it, and the venv is moved onto it in place
  (`python -m venv --upgrade`: the same 3.14, so every installed package
  stays): by the next `provision.sh` run, or by the dashboard's update
  that brings the commit ([step 4b](#updates-from-the-dashboard)), which
  moves it back if the update rolls back. Under internet **No** an update
  doesn't download a build: the venv stays where it is, and the update
  says so. Builds no venv needs any more are removed at the end of a
  successful update, never during one (a `python-cleanup` step): kept are
  the build the venv runs on, the one before it, and any build a venv on
  the box names. Each is about 100 MB.
- **Ubuntu 26.04** never gets any of this: its `python3` is the lock's,
  and the venv is made from it as it always was.

### Checking a new Python release

This only matters if you move the venv to a Python the lock doesn't cover.
The stack leans on compiled packages that ship wheels *per Python
version*, and a brand-new CPython can go months without them. When a wheel
is missing, pip falls back to building from source and you lose an evening
to a compiler error that has nothing to do with Domovoi. So **before moving
to a new Python, check that the compiled dependencies publish wheels for
it.** The long pole is `ctranslate2` (the engine under `faster-whisper`):

```bash
python3 -c "import json,urllib.request as u,re; [print(p, sorted({m.group(1) for f in json.load(u.urlopen(f'https://pypi.org/pypi/{p}/json'))['urls'] for m in [re.search(r'-(cp3\d+)-',f['filename'])] if m and 'manylinux' in f['filename'] and 'x86_64' in f['filename']})) for p in ('ctranslate2','onnxruntime','numpy','scipy','asyncpg')]"
```

If your target Python's tag is in every list, you're clear. Walk the
*transitive* compiled dependencies too, not just the ones `pyproject.toml`
names: a pure-Python wrapper can hide a compiled extension. Two packages
compile from source today:

- **`metaphone`** publishes no wheels on any Python; it is small and
  builds with `python3-dev` and `build-essential`.
- **`shazamio-core`**, under the optional `shazam` extra (the song
  recognizer's second stage; not installed by default), is a Rust
  extension that binds ALSA. Without a prebuilt wheel for your Python, pip
  compiles it, which needs `pkg-config`, `libasound2-dev` and a Rust
  toolchain, and `pyproject.toml` explains why a source build may still
  crash at import.

The NVIDIA CUDA wheels are `py3-none-manylinux`, with no Python tag at all.

### If the wheels aren't there yet

Don't fight the system Python; sidestep it (on Debian 13 and the Ubuntu
24.04 systems `provision.sh` already does,
[above](#the-python-the-venv-runs-on)):

```bash
uv venv --python 3.13 .venv
```

`uv` (or deadsnakes) installs its own interpreter, so the distro's version
stops mattering, and the systemd units below work unchanged: they already
point at the venv's `python`. There is no hash-pinned lock for such a venv
([No lock for your Python?](#by-hand)).

Use **Server, not Desktop**, where you choose. A desktop environment
costs you 1–2 GB of RAM that models want, and the server has no screen.
Linux Mint and Pop!_OS are desktops: that works, and costs that memory.
The one thing a desktop adds is USB auto-mounting for the adoption flow
above, which you rarely need.

---

## Install

### One command

On a fresh x86_64 computer running Ubuntu 26.04, Debian 13, or Linux Mint
22 / Pop!_OS 24.04 ([Which distro](#which-distro); other Ubuntu versions
may work, and it says so), open a terminal and run:

```bash
curl -fsSL https://raw.githubusercontent.com/coders-farm-official/domovoi/stable/scripts/linux/install.sh | sudo bash
```

It asks two questions: **will this server have internet after setup**
(yes always, sometimes, or no: [what each means](#will-your-domovoi-have-internet);
you can change it later in Settings → Privacy → Internet), and its **time
zone** (Enter keeps the one the computer already has). Then it downloads
the latest release, checks it, shows what it is about to install and asks
before it starts. The install itself is the script below, `provision.sh`,
which asks one more question: whether to include AI chat. Expect half an
hour or more, most of it downloads. At the end it prints the address to
open from a phone or computer on your network, `http://<server>:6369`,
and how to read the setup code to claim it with
([SETUP_RUNBOOK.md, Step 3](SETUP_RUNBOOK.md#step-3--claim-admin-and-configure-for-your-hardware)),
including the command that shows it as a QR code a phone can scan
(`python -m domovoi.setup_qr`, as the service user, in a terminal).

**Run at a terminal, it also shows the setup code itself** when it is done:
the address to open, the code and the QR code. They are written to your
terminal only (`/dev/tty`), never to the script's output, the journal or a
log. It does this only when the run was started at a terminal (its input and
error output are terminals and `/dev/tty` opens), so not from cron, with
`--yes` and no terminal to type at, with output redirected (`2>file`),
`ssh server command` without `-t`, or from the Windows and Mac installers. Once the admin is set up
there is no code, and it says so. Anyone with the code can become the admin
until it is used, and it stays in the terminal's scrollback: clear the
window when you are done, and don't run the installer while sharing your
screen.

To see it again later (Ubuntu and Debian, as installed by this script):

```bash
sudo -u domovoi cat /home/domovoi/.domovoi/setup-code.txt
cd /opt/domovoi && sudo -u domovoi -H /opt/domovoi/.venv/bin/python -m domovoi.setup_qr
```

A code is good for a day; `sudo systemctl restart domovoi-core.service`
writes a new one if it has expired.

If it stops, run the same command again: finished steps are skipped.

**How it checks the download, before running any of it.** The commit it
downloaded must be the one GitHub names for the branch, and on `stable`
it must be a signed release's: the release's
`DomovoiSetup.manifest.json`, which names the release and its commit, must
carry a valid signature by Domovoi's release key (the key the Windows
programs pin, `windows/installer/release-signing.pub`, which the script
carries too), and name that same commit. Only then does it run
`provision.sh` from that download, telling it that exact commit, so the
copy it installs into `/opt/domovoi` is the one that was checked. It never
pipes anything else into a shell. `main` (`--channel main`, below) has no
release signature, and it says so.

**Read it before you run it.** Piping a script from the internet into
`sudo bash` means trusting it unseen. To look first, download it, read it,
then run your copy:

```bash
curl -fsSL -o install.sh https://raw.githubusercontent.com/coders-farm-official/domovoi/stable/scripts/linux/install.sh
less install.sh
sudo bash install.sh
```

**Without questions** (a script, or a session with no terminal), give the
answers instead; `--yes` skips the questions and the "Start now?" check:

```bash
curl -fsSL https://raw.githubusercontent.com/coders-farm-official/domovoi/stable/scripts/linux/install.sh | sudo bash -s -- --internet never --timezone Europe/Berlin --yes
```

Every `provision.sh` option below passes through (`--no-ai-models`,
`--media music=/srv/music`, `--dry-run` to see what it would do, ...).
`--channel main` installs the newest code instead of the latest release.
`--ref`, `--track-branch` and `--repo-url` are not accepted: the one
command installs only what it has checked, so for anything else run the
script yourself, next. With no terminal to ask at and no `--internet`, it
stops and says what to add.

### Installing without internet

A house with no internet installs from an **offline kit**: a USB stick an
online Domovoi server made ([OFFLINE_KIT.md](OFFLINE_KIT.md)). It holds
everything the install would otherwise download, and nothing is
downloaded. **Ubuntu 26.04 only** (the kit carries Ubuntu 26.04's
packages); Debian 13, Linux Mint and Pop!_OS install with internet.

1. Install Ubuntu 26.04 on the computer, from Ubuntu's own installer
   stick.
2. Plug in the kit. Ubuntu Desktop opens it by itself (it shows up as
   `DOMOVOIKIT`); on Ubuntu Server, mount it:
   `sudo mkdir -p /mnt/kit && sudo mount /dev/sdX1 /mnt/kit` (`lsblk`
   shows which `sdX` it is).
3. Run the installer on the stick:

   ```bash
   sudo bash /media/alex/DOMOVOIKIT/linux/install.sh --kit
   ```

   (`/mnt/kit/linux/install.sh --kit` on a server.) It asks the same two
   questions; the internet one defaults to **No, keep everything in the
   house**. Leave the stick in until it is done. Without questions:
   `sudo bash .../linux/install.sh --kit --timezone Europe/Berlin --yes`
   (and any `provision.sh` option, as above).

**What it checks before it runs anything from the stick**, each step
before the next:

0. **The tools it needs.** git, `ssh-keygen`, python3 and `sha256sum`
   are what the checks below run on. One that is missing (a stock Ubuntu
   26.04 Desktop lacks git) is installed from the stick's copy of Ubuntu's
   archive, which apt holds to Ubuntu's own signing key. Before that, the
   stick's release manifest must already be signed with Domovoi's release
   key (`ssh-keygen -Y verify`), so packages are taken only from a stick
   that carries a signed Domovoi release. The limits, plainly: on a
   computer without `ssh-keygen` (openssh-client), that one package comes
   from the stick before any Domovoi check, and apt's date checks are off
   for the stick (a kit can be months old), so a changed stick could offer
   an older, still Ubuntu-signed package. Install openssh-client from
   somewhere you trust first to close that.
1. **Checksums.** `kit.json`, the release's signed manifest and Domovoi's
   source (`source/domovoi.bundle`) against the stick's `SHA256SUMS`, so a
   bad copy is caught at once ("This stick has a damaged file: ... Make
   the stick again."). Checksums only catch damage; they are not trust.
2. **The release signature.** `release/DomovoiSetup.manifest.json` must be
   signed with Domovoi's release key (the one the script carries, as for
   the online install) and name the release and commit `kit.json` names.
3. **That commit.** The source is cloned from the bundle (git checks
   every object) and checked out at exactly that commit. The `install.sh`
   you ran must be that release's own.
4. **The whole stick,** with the checker from that commit
   (`domovoi/offline_kit`), never with code that is loose on the stick:
   every file and every part of a split file, and nothing extra.
5. **Every pin.** `provision.sh` from that commit runs with
   `--offline-kit`, and each step checks the file it installs against the
   same pin as online: apt against Ubuntu's and Docker's signed indexes,
   the Python packages against the lock's hashes, Ollama and each AI
   model, Whisper, the voices, the wake word, the phone app (with the
   release key) and the database images (by digest).

A kit that doesn't fit is refused in plain words, before anything is
changed: one made by a newer Domovoi, one for a Mac only, one missing a
part the install needs (Ollama is one, on every kit), `--ai-models` with
a kit made without AI chat ("The kit has no AI models (it was made with
"AI chat and questions" unticked), and --ai-models asks for them…"), an
`install.sh` from another release, or a system other than Ubuntu 26.04.
Without `--ai-models`, a kit made without AI chat installs with AI chat
and questions off, without asking (Ollama is still installed and running).
A computer that already runs Domovoi updates from a newer kit on the
dashboard, not here.

**What is different afterwards.** The search helper is not on a kit (it
needs internet anyway), and neither is Docker's GPU runtime for the
wake-word trainer: training uses the CPU until an update with internet
adds it. The checkout's `origin` is still GitHub, so a house that later
gets internet updates as usual.

**The first hop is trust in the stick.** A changed stick could carry a
changed `install.sh`, and nothing on the stick can prove otherwise: use a
kit from a house you trust, and compare `install.sh`'s SHA-256 with the
release page if you can.

By hand, `provision.sh --offline-kit DIR` does the install from a kit at
`DIR` (below); it checks every file against the pins but not the release
signature, which is `install.sh --kit`'s job.

### Or run the install script yourself

On a fresh Ubuntu 26.04 box (or Debian 13, Mint 22, Pop!_OS 24.04:
[Which distro](#which-distro)), `scripts/linux/provision.sh` runs this
section, [Make it an appliance](#make-it-an-appliance) and the
[update unit](#one-time-upgrade-for-existing-installs) for you,
unattended (run from a terminal, it asks one question first: whether to
include AI chat, below). It is what the one command runs, and the same
script the Windows installer runs inside its WSL distro. Run it by hand to
read the whole of it first, or to install something the one command
doesn't (`--ref`). Ask it what it would do before it changes anything:

```bash
git clone https://github.com/coders-farm-official/domovoi /tmp/domovoi
sudo bash /tmp/domovoi/scripts/linux/provision.sh --dry-run --internet always --timezone America/New_York
sudo bash /tmp/domovoi/scripts/linux/provision.sh --internet always --timezone America/New_York
```

It clones the repository again into `/opt/domovoi` as the `domovoi` user
(an account it creates with no password login; an existing `--user` is
used as it is, and one in `sudo`, `admin` or `wheel` is refused), at the
latest release, and the box then follows the `stable` channel: releases
only ([Release channels](#release-channels)). `--ref` picks something else: a branch (`--ref main`), a release
tag (`--ref v1.0.0`, read as a tag only, never a branch of that name; any
other name is the tag of that name when there is one, `stable` and `main`
always the branches) or a full commit SHA (that commit only); with a tag or a SHA, `--track-branch`
names the channel it follows (default `stable`). After the checkout, HEAD
must be the commit `--ref` named, or nothing is installed. If the
repository has no `stable` branch, a run that asks for `stable` (the
default, and the Windows and Mac Setup's) stops: it never falls back to
`main`. Only `--ref main` (or `--track-branch main`) installs `main`.

**This way checks no release signature.** A hand-made install (`git clone`
and then `provision.sh`) trusts the clone you just made, the same as
running any script from it. Nothing checks that the commit is a signed
release. The one command (`install.sh`) and the Windows and Mac Setup do
check it. To get the same check by hand, use `install.sh`, or give
`--ref` a release tag you checked yourself. Later updates on `stable` are
checked either way. On top
of the manual steps it pre-downloads what the core would otherwise fetch
at its first boot: the Ollama models for the box's memory (`--tier`), the
Whisper model, the Piper voice and the room image; the wake words (Domovoi's
own wake word, `domovoi_v1`, about 0.2 MB, and openWakeWord's 17 base models,
about 19 MB, each held to its pinned SHA-256: rooms and phones in room mode
need them to wake); and the phone app
(the Android app `android/release.json` names, about 100 MB, from the
project's GitHub release), so the server can hand it to phones that have
no internet. Everything here is fetched whatever `--internet` says, `never`
included: that answer is the house's for later, and a box set up with no
internet at all uses the [offline kit](OFFLINE_KIT.md). The wake words never
stop the install: without internet the run finishes and says "The wake words
couldn't be downloaded"; the server then fetches Domovoi's wake word itself
when it can reach the internet, and an admin gets the base models with
**Refresh caches** (Settings → Household → Rooms → prepare a room's SD card),
and a later run tries again. With `--internet never` the server fetches
neither and **Refresh caches** is refused, so the run says to run the
installer again when the box has internet, or to set Internet to Yes or
Sometimes and press **Refresh caches**. The phone app is fetched the same way, and it
never stops the install either: without internet the run finishes,
and its summary says "The phone app couldn't be downloaded: this server
needs the internet once, at some point, to put it here (or upload it in
Settings)"; a later run tries again, and Settings → Phones & browsers →
**Get the Domovoi app** downloads or takes an upload. The models include the
vision model that reads pictures in chat (`qwen3-vl:2b-instruct-q4_K_M` on
both tiers, about 1.9 GB more to download); `--no-vision-model` leaves it
out, and chat then says it isn't installed until an admin installs it from
Settings → Chat & AI → Models. Each model is checked against the digest
`scripts/linux/provision-manifest.conf` pins. A voice model that fails the
check stops the run; the vision model that fails it is removed again, the
install finishes with a warning, and chat says it isn't installed, as
with `--no-vision-model`.

**AI chat and questions are optional.** Run from a terminal, the script
asks first: *Include AI chat and questions? It downloads about 6.4 GB of
AI models (about 9.1 GB on a box with 24 GB of memory or more).* Enter
or `y` includes them, `n` leaves them out. `--ai-models` and
`--no-ai-models` give the answer on the command line instead; with
neither, and no terminal to ask at (the Windows installer, a script), the
answer is yes. Voice commands, music, timers and everything else work
either way: speech recognition (Whisper), the voices and the wake word
are installed as usual, and only the AI models are left out. The answer
goes into `domovoi/.env` as `AI_FEATURES=true` or `false`. Ollama itself
is installed either way, so AI can be turned on later on the dashboard
(Settings → Chat & AI → Models), which downloads the models then. A later run of the
script doesn't ask again: it keeps the answer `domovoi/.env` holds (yours,
if you changed it in Settings since). An answer changed in Settings also
stays over `--ai-models` or `--no-ai-models`, with a warning, and the AI
models are downloaded only when it is on.

**AI needs a computer with at least 16 GB of memory.** On a smaller one the
script still asks, says how much memory the computer has, and installs
without AI: Enter goes on, and `y` is not taken. Without AI, Domovoi can't
answer questions or chat, voice commands work only on their usual phrases
and the news briefing is read without a summary; music, photos, rooms,
calls, timers and the rest still work. With no terminal it installs without
AI and warns; `--ai-models` stops the run (exit 1) before anything changes.
The same applies from an offline kit. After adding memory, turn AI on in
Settings → Chat & AI → Models, or run the script again with `--ai-models`.
Settings refuses, with the reason, while the computer is still too small.

- **The cut-off** is 13,000 MiB of `MemTotal` (`AI_MIN_MEM=16:13000` at the
  top of `provision.sh`, the one place it is written). A 16 GB computer
  reports about 15,700 MiB, or about 13,900 when its graphics chip borrows
  2 GB; a 12 GB computer never reports more than 12,288. One whose graphics
  chip takes 4 GB of 16 is treated as too small: lower the share in the
  BIOS, or use the override.
- **Models on another computer** (`--ollama-url` or `OLLAMA_URL` at another
  machine): the rule does not apply.
- **Override:** `--ai-any-memory` includes AI all the same (kept as
  `AI_ANY_MEMORY=true` in `domovoi/.env`). The models may not fit, and
  answers may be very slow.
- **A home that already has AI on keeps it** on a re-run, with a warning.
- **WSL:** `MemTotal` there is the virtual machine's cap, so the script does
  not judge it; [Windows Setup](WINDOWS_HOST.md) refuses a PC under 16 GB.

What it checks:

- **Against a pin, stopping on a mismatch:** every Python package (the
  lock's hashes), the Ollama release pinned under [By hand](#by-hand)
  below (SHA-256), Docker's apt key (the fingerprint in
  `scripts/linux/provision-manifest.conf`; that key alone is installed,
  and apt checks the docker-ce packages against the index it signs),
  NVIDIA's apt key on a box with an NVIDIA GPU (checked the same way, for
  the NVIDIA Container Toolkit), the compose images and the room image's
  base (digests), each Ollama model (the manifest's digests), Whisper's
  `model.bin` and the Piper voice (SHA-256). The phone app's APKs are held
  to `android/release.json` (size, SHA-256 and the release key's
  signature); one that fails is not kept, with a warning, not a stop.
- **Not hashed:** Ubuntu's own packages (apt checks them against Ubuntu's
  signed archive, at whatever version it serves that day), what
  `domovoi/Dockerfile.mpd` installs with apt inside the room image, and
  Whisper's small files beside `model.bin` (`config.json`,
  `tokenizer.json`, `vocabulary.*`), which come from the pinned Hugging
  Face revision.
- **Later:** docker-ce goes in at the manifest's versions on a box that
  has none yet and is not held, so `apt upgrade` moves it like any other
  package; so does the NVIDIA Container Toolkit. The box's updates install
  from the lock too: the script puts
  `DOMOVOI_USE_LOCK=1` in `/etc/default/domovoi-update` (unless that file
  already sets it), so an update that changes the dependencies re-syncs
  the venv hash-checked, the way it was installed
  ([The hash-pinned lock](#the-hash-pinned-lock)).

What else it settles, beyond the manual steps:

- **GPU.** Ollama runs on every GPU it finds, and on the CPU without one;
  the script pins nothing (no `CUDA_VISIBLE_DEVICES`). Inside the Windows
  installer's WSL distro that includes the PC's NVIDIA cards, which WSL
  hands through. The model tier still follows the box's memory alone, the
  vision model's included: on a box with an NVIDIA GPU, pick `qwen2.5vl:7b`
  for the Vision row in Settings → Chat & AI → Models afterwards.
  The script's last progress line lists what Ollama found (`"gpu"`, empty
  on a CPU-only box), and its log says it in words.
  Where an NVIDIA GPU is visible, the `gpu-runtime` step gives Docker its
  way to it, the NVIDIA Container Toolkit, for the wake-word trainer's
  container ([Wake-word training](#wake-word-training)); a box without one
  skips the step.
- **Time zone.** On bare metal, `--timezone` sets it (`timedatectl`, and
  `/etc/timezone`, which the core reads first). In WSL the distro's zone is
  Windows': WSL rewrites `/etc/localtime` and `/etc/timezone` from it at
  every distro start, so `--timezone` is ignored there with a warning; the
  script only checks that the two files name the same zone, and if they
  don't (someone ran `timedatectl` inside the distro) rewrites
  `/etc/timezone` to match and restarts core and web. Change the zone in
  Windows' settings; it applies at the distro's next start.
- **Ubuntu's own background jobs** follow the internet answer: see
  [Internet or not](#internet-or-not). On WSL, `wsl-pro.service` and snapd
  are turned off whatever the answer (Domovoi uses neither); on bare metal
  they are left as they are.
- **Media folders.** `--media music=...` (and `pictures`, `documents`,
  `audiobooks`, `podcasts`, `videos`) sets the matching `MUSIC_DIR`, ...,
  `VIDEOS_DIR`.

Run it again at any time: finished steps are skipped, a killed run picks
up where it stopped (a clone cut short is made again), and nothing is
restarted that didn't change. A re-run never undoes your own settings: in
`domovoi/.env` it sets a key only if it is missing or still holds what
the script last wrote there, and it warns about each one it leaves alone.
A media folder it mounted before that is missing now (an unplugged drive)
is a warning, not a failure. `--help` lists the options (`--media`,
`--tier`, `--no-ai-models`, `--skip-models`, ...) and the exit codes.

The steps below are the same install by hand, without the pre-downloads.
Follow them instead if you prefer, or to see what a step changed.

### ARM and VMs

`provision.sh` runs on **aarch64** (64-bit ARM: a Raspberry Pi 5, an ARM
mini PC, the Ubuntu VM the planned macOS installer runs) as well as on
x86_64. What that covers, and what it doesn't:

| | aarch64 |
|---|---|
| Python packages | The hash-pinned lock carries aarch64 wheels and hashes for every pin (CPU torch, CTranslate2 included). Checked once on a real arm64 VM, October 2026; not yet a gate on every lock change. |
| Docker Engine | docker-ce from Docker's repository; the apt source names the box's own architecture (`dpkg --print-architecture`), so arm64 packages at the same pinned versions. |
| Containers | The compose images (Postgres, Flyway, the search helper, Letta) are multi-architecture; the room player (`domovoi-mpd`) builds on arm64. Plugin images are each plugin's own: check them before relying on one. |
| Ollama | The same pinned release, its `ollama-linux-arm64.tar.zst` (`OLLAMA_SHA256_ARM64` above). On a CPU this small the models are slow: a Raspberry Pi answers questions, but in tens of seconds. `--no-ai-models` leaves AI chat out, or `--ollama-url` uses an Ollama on a faster machine. |
| GPU for containers | Not set up: the NVIDIA Container Toolkit pins are x86_64 packages, so the `gpu-runtime` step skips itself (wake-word training runs on the CPU). |
| Which system | Ubuntu 26.04 only: its `python3` is the lock's 3.14. On Debian 13 or an Ubuntu 24.04 derivative the venv step stops, since the CPython it installs there (`scripts/linux/python-runtime.sh`) is an x86_64 build. |
| Not tested | 32-bit ARM (`armv7l`, refused), boards with less than 8 GB of memory. |

**An Ollama somewhere else: `--ollama-url URL`.** The script then installs
no Ollama: the `models` step pulls and checks the tier's models through
`URL`, and `domovoi/.env` gets `OLLAMA_URL=URL`. That Ollama must be
**0.12.7 or newer** (what the vision model needs): the script stops before
pulling into an older one, and the dashboard's Models page says so in
words when the configured Ollama is older. Two more keys go in `.env`:

- `OLLAMA_KEEP_ALIVE`: how long that Ollama keeps the models loaded after
  the last question. `30m` on the floor tier, where the models hold the
  other machine's memory (about 5.3 GB on a 16 GB Mac); `24h`, the core's
  own default, on the standard tier. A value set in Settings is kept.
- `LETTA_OLLAMA_BASE_URL`: the same Ollama by IP address, with `/v1`, for
  chat mode's Letta container: containers resolve names through Docker's
  DNS, which doesn't read this box's `/etc/hosts`. Without `--ollama-url`
  it isn't written, and Letta keeps `host.docker.internal:11434`.

**A VM that shares its host's loopback: `--vm-guard CIDR`.** Lima's
user-mode network gives the VM `host.lima.internal` (192.168.5.2), which is
the Mac's own `127.0.0.1`: every service anyone runs on the Mac for
themselves. `--vm-guard 192.168.5.0/24 --vm-guard-dns 192.168.5.3`
writes `/etc/domovoi/vm-guard.nft`, an nftables table of its own
(`inet domovoi_vm_guard`) that `domovoi-vm-guard.service` loads at every
boot, before Docker. The VM and its containers then reach that network
only at the `--ollama-url` address and port, and DNS on port 53; replies
to connections the host opens (`limactl shell`, the port forwards) still
pass. It needs `--ollama-url`, and is for that kind of VM only: on bare
metal or WSL leave it out. Running the script later without the option
leaves an installed guard in place; to remove it,
`sudo systemctl disable --now domovoi-vm-guard && sudo nft delete table inet domovoi_vm_guard && sudo rm /etc/domovoi/vm-guard.nft`.

**The household's way in: `--vm-guard-lan IFACE`.** On a Mac, phones and
room speakers reach the Mac's own LAN address, and the Mac's packet filter
redirects Domovoi's ports to the VM's address on Lima's vzNAT network
(`lima0` in the VM), keeping each device's own address. With
`--vm-guard-lan lima0` the same table gets a `lan_in` chain (prerouting,
after connection tracking and before Docker's port mapping): connections
arriving on that interface reach only TCP 80, 6369, 6370, 7676, 8050-8099,
8096 and 9467 (the short address, the dashboard, the core, the rooms'
streams and the plugin ports, the list the Windows installer's firewall
rules use; the Mac redirects 80 only while nothing on the Mac itself uses
it); replies, ICMP, DHCP
and the host's own SSH pass, and anything else arriving there is dropped.
Other interfaces are not touched. Without the option the file is exactly
what it was.

The guard **fails open**: if `domovoi-vm-guard.service` does not load the
table at boot, Domovoi still starts (a household's music and rooms come
first), and **Settings, System, Health** shows a *VM fence* warning
("the VM fence isn't loaded") for as long as the unit isn't active. The
check asks systemd about the unit; it does not list the nftables rules
(the core has no right to), so a table flushed by hand after a good boot
is not seen. A box provisioned without `--vm-guard` has no such row.

**The guard is IPv4 only.** The table matches `ip daddr` and `--vm-guard`
takes an IPv4 network, so it says nothing about IPv6. Whether the VM can
reach the Mac over IPv6 (and so around the fence) has not been measured on
the Mac yet; that check is pending (macOS installer spikes S3 and S4).
Treat the fence as IPv4 protection until it is done.

**What the host side must set up in the VM.** A host that runs this server
in a VM (the macOS installer's Lima VM) talks to the core through files in
`/var/lib/domovoi-mac/`, which the root helper on the host writes inside
the VM: `side.json` (the host side's version and commit; the Version card's
"Mac side"; `"updates": 1` when that Mac side can update itself from a
signed release, so the card offers its step), `lan.json` (the host's LAN address, which the core hands to
satellites; the host's helper rewrites it at every boot and whenever the
host's address changes) and `lan_name.json` (the network-name report, the
same schema as the Windows side's: the host's LAN addresses that forward
to the core, which the core signs its identity for, and the state of the
name the host announces, `domovoi.local`) and `short_address.json`
(`{"schema": 1, "state": "on" | "taken" | "unchecked", "holder"}`: whether
the Mac redirects its own port 80 into the VM; the Mac leaves 80 out while
another program on the Mac serves it, and the dashboard's short address
then reads `taken`, naming that program). With a Mac `side.json` the
network name runs in host mode, as on Windows. The host's media watcher tells the core about
files changed from the host side, which raise no inotify event in the VM:
`POST /v1/host/media-changed`, answered over loopback only
([API_REFERENCE.md](API_REFERENCE.md)). The core believes a file only while the folder is
`root:root` with mode `0755` (nobody else can write it), and the file is
root's too and not writable by group or others. A file that fails the test
is ignored with a warning in the core's log, and the core falls back
silently: the Version card shows no Mac side, and the satellites are given
the VM's private address (which they cannot reach) instead of the host's.
So if a Mac install's satellites cannot connect, check
`ls -ld /var/lib/domovoi-mac /var/lib/domovoi-mac/*` first. This is a
convention among root-owned processes, not a barrier: anyone in the
`docker` group can mount the folder into a container and rewrite the files
as root, so the container guard (which watches for unexpected containers
and freezes risky operations) is the backstop. A household that adds
people to the `docker` group has given them the VM.

**Dropping `--ollama-url` later.** Running the script again without it
puts back the two settings it wrote (`OLLAMA_KEEP_ALIVE` to the core's own
`24h`, `LETTA_OLLAMA_BASE_URL` to blank), but only where `domovoi/.env`
still holds exactly the value the script wrote; a value changed in
Settings or by hand is left alone, and a box that never had the option is
not touched. It does not remove an installed guard (above) or point the
core at a local Ollama by itself.

### By hand

Prerequisites:

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-dev build-essential pkg-config libasound2-dev git ffmpeg mpg123 libchromaprint-tools xorriso tesseract-ocr tesseract-ocr-eng
```

`xorriso` is what the core runs to make an old computer's room stick
(Settings → Household → Rooms → add a spare device → old computer; a GPL program
run on its own, never bundled with Domovoi). `tesseract-ocr` and its
English data `tesseract-ocr-eng` (both Apache-2.0) read scanned pages for
"What does it say?" (1.4.0); a box installed before then gets them at its
next update or Restart. `libchromaprint-tools`
provides `fpcalc` for library enrichment, and
`python3-dev` + `build-essential` are what let the sdist-only pins
(`metaphone`) compile. (No
`espeak-ng`: see [the system-voice fallback](#1-the-system-voice-fallback-is-optional-on-linux).)

`pkg-config` and `libasound2-dev` are only needed if you add the optional
`shazam` extra: its compiled core, **`shazamio-core`**, binds ALSA, and on
a Python without its prebuilt wheel pip builds it from source, which fails
with *"The pkg-config command could not be found"* without them
([Checking a new Python release](#checking-a-new-python-release)).

Docker Engine — follow Docker's official apt-repository instructions for
your release, then:

```bash
sudo usermod -aG docker $USER
```

**This one matters.** The core shells out to the `docker` CLI to build and
run each room's MPD container. Without group membership it would need
sudo, which it won't do. Log out and back in, then confirm with `docker ps`
that you get output rather than a permission error.

> **The `docker` group is root.** Anyone in it can start a container that
> mounts the host's `/` and change anything on the box as root; Docker's
> own documentation says the same. So the account the services run as is,
> in effect, root: a bug that lets someone run code inside the core is a
> root compromise of the server, whatever the [unit
> sandboxing](#sandboxing-the-units) below holds back. Make that account
> one that does nothing else: the `domovoi` service user under [Make it an
> appliance](#make-it-an-appliance) (`sudo usermod -aG docker domovoi`),
> not a login you also browse or read mail with, and add no one else to
> the group.

Ollama, from a pinned release checked against its SHA-256. (Ollama's
`curl -fsSL https://ollama.com/install.sh | sh` fetches whatever is newest
and checks no hash; the steps below are what that script does on a
CPU-only x86_64 box, with the check added.)

```bash
OLLAMA_VERSION=0.40.26
# ollama-linux-amd64.tar.zst of that release (x86_64)
OLLAMA_SHA256=af4d3fd9162092b20626fcf1c28903d45fffe4b32a58a10343121467122a802d
# ollama-linux-arm64.tar.zst of the same release (aarch64: see "ARM and VMs")
OLLAMA_SHA256_ARM64=9be76f2e6c315b9d60b4a4bdcf6620e91bb742ab238f0daffb71a4c8e110aaaa
ARCH=amd64   # on aarch64: ARCH=arm64; OLLAMA_SHA256=$OLLAMA_SHA256_ARM64
sudo apt install -y zstd
curl -fL -o /tmp/ollama.tar.zst   "https://github.com/ollama/ollama/releases/download/v$OLLAMA_VERSION/ollama-linux-$ARCH.tar.zst"
echo "$OLLAMA_SHA256  /tmp/ollama.tar.zst" | sha256sum -c -   # must say OK; stop if not
sudo rm -rf /usr/local/lib/ollama
sudo tar --zstd -xf /tmp/ollama.tar.zst -C /usr/local       # bin/ollama and lib/ollama
rm /tmp/ollama.tar.zst
sudo useradd -r -s /bin/false -U -m -d /usr/share/ollama ollama
```

**`/etc/systemd/system/ollama.service`** (the unit `install.sh` writes):

```ini
[Unit]
Description=Ollama Service
After=network-online.target

[Service]
ExecStart=/usr/local/bin/ollama serve
User=ollama
Group=ollama
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
```

On a box with 32 GB of memory or more (24 GB with both context windows
set to 4096), or NVIDIA GPUs with room to spare, the installer adds one
line under `ExecStart=` so Ollama answers more than one request at once
(a voice turn needn't wait behind a chat reply):
`Environment=OLLAMA_NUM_PARALLEL=2` (3 from 48 GB, 4 with room on the
GPUs). Each extra request costs about 2.3 GB of memory at the default
8192-token windows; see
[CPU_HOST.md, "Answers at once"](CPU_HOST.md#answers-at-once) for the
tiers and their cost. That is only the first number: the core measures
the headroom while it runs and changes the line itself, through a small
root helper ([How many answers at once](#how-many-answers-at-once)); from
its first change on, the installer and updates keep whatever number the
unit has.

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now ollama
```

**An installed server is updated only when an admin asks.** A Domovoi update
or Restart leaves Ollama as it is (the pin above is the release this Domovoi
has checked). Where `ollama.service` is Domovoi's and `provision.sh` installed
it (its stamp, `/usr/local/lib/ollama/.domovoi-provision`), the update puts in
place, all root's: `scripts/linux/ollama-upgrade.sh` in
`/usr/local/lib/domovoi-ollama-upgrade/` with a `pin` file naming the checked
release, `domovoi-ollama-upgrade.service`, the boot-time
`domovoi-ollama-restore.service`, and one sudoers grant,
`/etc/sudoers.d/domovoi-ollama-upgrade`, that lets the service user start the
upgrade's unit and nothing else (the same way the update button starts its
own). When the running Ollama is older than the `pin`, the Models page's AI
engine card offers **Update**. The press carries no version or address; the
unit reads them from the `pin` file. It downloads the release
(`journalctl -u domovoi-ollama-upgrade`), checks its SHA-256, unpacks it beside
the old one, waits at most 10 minutes while Ollama is pulling a model or
sending a reply, waits for a Domovoi update that is running, then stops
`ollama.service`, swaps the two and starts it; if the new one does not answer
with its version, the old one is put back and the card says why. Pressing
again tries again, without downloading a file it already has. A switch cut
short by a power cut is undone at boot, or by the next update.

An offline kit that brings the checked release leaves its file (verified) for
the button, during the kit update, and installs nothing (a server still on a
release from before this sends no Ollama from a kit). Under
`INTERNET_ACCESS=never` the button shows only when that file is there. The
upgrade never goes back to an older release, and an Ollama installed by hand
(no stamp), by another unit, or elsewhere (`--ollama-url`) gets no button, as
none does with `DOMOVOI_MANAGE_OLLAMA_RELEASE=0` in
`/etc/default/domovoi-update`. It needs about 10 GB of free disk. Running
`provision.sh` again (a repair) installs the pinned release as before. The
Windows part of an update (`DomovoiSetup.exe /update=1`) passes it
`--keep-ollama`: an Ollama Domovoi installed that still runs and is new enough
stays, and the button is set up; a missing or unusable one gets the pin. CI runs
the upgrade for real when it or the pin changes
(`scripts/dev/ollama-upgrade-real.sh`), on a machine with no graphics card.

**The AI engine on a Mac host.** Ollama runs on the Mac, outside the VM, so
the VM has no unit that can upgrade it. `domovoi/ai_engine_host.py` is the
core's half of the exchange below; until a Mac side declares it, its card shows
no button.

The same route and card. The Mac side already talks to the core in the VM
over the loopback forward and writes `side.json` as root
(`domovoi/windows_side.py`, "A Mac install"); this reuses both.

1. **Can it** (a capability, not a platform check). `side.json` gains

   ```json
   "ai_engine": {"updates": 1, "version": "0.40.26"}
   ```

   `updates: 1`: this Mac side can upgrade Domovoi's own Ollama when asked.
   `version`: the release its own installed package pins (`pins.conf`), the
   only thing it will install. Leave the object out when the house uses an
   Ollama the Mac already had. The core's live Internet setting decides the
   button (`needs-internet` under "never"), not the install's old answer. Until a Mac says this, its card shows no
   button.
2. **Asking.** Poll, loopback only, as for updates:
   `GET /v1/mac/ai-engine` → `{"schema": 1, "request": {"id", "at"} | null,
   "busy": bool}`. `busy`: a Domovoi update or restart is under way; wait.
3. **Claiming** (the Mac's root helper, `DomovoiHelper serve`, which polls
   every 30 seconds; it is already a LaunchDaemon, so no password prompt
   and nobody has to be signed in):
   `POST /v1/mac/ai-engine/claim` `{"request_id"}` → `{"claim"}`, or `409`.
4. **Progress**, at each step and at least every 5 minutes:
   `POST /v1/mac/ai-engine/report` `{"request_id", "claim", "phase"}`.
5. **Result**, the same route: `{"request_id", "claim", "outcome": "ok"}` or
   `{"request_id", "claim", "outcome": "failed", "reason": "<one plain
   sentence>"}`.
6. **What the Mac must hold to**, as the Linux script does: check the
   download's SHA-256 before unpacking; keep the old Ollama answering while
   the file downloads, unpacks and the Mac waits for a quiet moment (launchd
   boots the old job out before the new one starts, so the AI engine is
   **down for the start-and-verify window**, up to about 75 s for a switch that works; one that fails costs the 60 s the new
   one is given to answer, then the old one's restart: about 2.5 minutes); wait
   (bounded, 10 minutes, on its own clock apart from the wait for a Domovoi
   update) for a reply or a model download, and stop the update if one is still
   going (never switch in the middle of one); put
   the old one back if the new one does not answer; never run beside a
   Domovoi update (it takes the helper's busy lock, and waits while the core
   says `busy`); and take the Ollama step **out of the Mac part of a Domovoi
   update**. As built: the repair after a Domovoi update is the old helper's
   plain `install --system --repair --no-kit`, so a plain repair keeps
   Domovoi's own Ollama while it answers at or above `OLLAMA_MIN_VERSION`
   (and renders its job for the version actually installed); a fresh install
   and the Setup app's Repair (`--ai-engine pin`) install the pin; a kept
   Ollama that is missing, broken or too old gets the pin from any repair.
   The helper never starts an Ollama as root (the job must name the role
   account, or it refuses), clears setuid, setgid and group/other write bits
   in what it unpacks, and caps what it reads from the core at 64 KB.
   Anything on loopback can pose as the core while the VM is down, so it
   handles a request id once, skips a request when the installed Ollama is
   already at or above the pin, backs off after a failed swap (15 min,
   doubling, 6 h at most; a new pin resets it) and tries at most 6 swaps a
   day; a request that arrives during a back-off or after the cap is claimed and
   answered `failed` at once with the reason and when you can try again (nothing retries by itself; not
   counted toward either). Lima's port forward is dynamic, so a local user
   could bind the core's loopback port while the core is down or restarting.
   The helper therefore reads nothing from the core, claims nothing and sends
   nothing (reports, outcomes, heartbeat) unless every listener on the core's
   port (`lsof`, as root, fixed arguments; every listener is judged except `[::1]`
   and a LAN IPv4 address, which can't take its connection) belongs to the role account that runs Lima's host
   agent. No such listener, another uid, or `lsof` failing means it does not
   act; A role-owned
   listener also means the host agent, so the VM, is running, so there is no
   separate `limactl` call. The check runs before every request to the core.
   It keeps other local users out; a process of the role account itself is
   trusted as Domovoi's own. It checks 2 GB of free space before
   downloading, writes the claim down right after it is made and a journal (`state/ai-engine.json`: step, old and new
   folders, old job file) before each risky step and fails closed if it
   can't, and at start finishes or undoes a swap a restart cut off (finishing
   if the job runs the new folder and it answers; otherwise the old job, from
   the saved file or rendered for the old folder, comes back; if the old
   Ollama is gone the new one stays). A Domovoi update or a repair waits up to
   10 minutes for a swap's lock rather than failing. How a claimed request ended is kept in that file until the core has taken it (retried from each poll, dropped after 40 minutes), so a reboot while the VM boots doesn't lose it; a helper killed before any swap step reports "cut off, nothing changed". A cut-off swap that never reached the switch touches only its new folder, and one whose job now runs another Ollama (a repair's) changes nothing; a repair clears the journal and the helper tells the core a repair cut it off. Leftover `.unpack` and
   `.part-*` files go at start and in an uninstall. The helper refuses (`failed`, with the reason) when the house uses an
   Ollama the Mac already had (side.json then leaves `ai_engine` out); the
   core's live Internet setting is what turns the button off. The lock is
   held only while it unpacks and switches: the download and the wait for a
   quiet Ollama are outside it, and a record that changed meanwhile (a
   repair) stops the swap with a plain reason. It takes the pin,
   URL and SHA-256 from the installed package's root-owned `pins.conf` and
   nothing from the request.

A request nobody picks up shows as `installing` / `waiting-host` for 10
minutes, then `failed` ("The Mac's background helper did not answer: restart the Mac, or choose Repair..."). A claimed one with
no report for 30 minutes shows `failed`.

To move to another release, take its digest from that release's
`sha256sum.txt` (or `gh release view v<version> -R ollama/ollama --json
assets`) and repeat the steps with both values changed. The Windows
installer pins the same release.

Then clone and install. A virtualenv is worth it here — it keeps Domovoi's
dependency tree away from the system Python that apt manages:

```bash
git clone https://github.com/coders-farm-official/domovoi && cd domovoi
```

```bash
python3 -m venv .venv && source .venv/bin/activate
```

**Install from the hash-pinned lock.** `requirements-linux-py314.lock` at
the repo root is the whole production set (the core, the dashboard, the
`real-clients` and `voice-profile` extras; no torch), every
package at an exact version with its SHA-256s, so a substituted or
tampered download fails the install instead of running. Beside it,
`requirements-linux-py314-no-deps.lock` pins and hashes `faster-whisper`,
which goes in without the dependencies it declares
(`requirements-no-deps.in` says why: PyAV carries LGPL libraries Domovoi
doesn't use). They were compiled for
CPython 3.14 on x86_64, which is what Ubuntu 26.04's `python3` is
(`python3 --version`). Four installs, in this order:

```bash
awk '/^(packaging|setuptools|wheel)==/ {p = 1} p {print} p && !/\\$/ {p = 0}' requirements-linux-py314.lock >/tmp/build-tools.txt
pip install --require-hashes -r /tmp/build-tools.txt
pip install --require-hashes --no-build-isolation -r requirements-linux-py314.lock
pip install --require-hashes --no-deps -r requirements-linux-py314-no-deps.lock
pip install --no-deps --no-build-isolation -e .
```

The first installs the build tools, checked against the lock's hashes:
the `awk` line copies the lock's own entries for `setuptools`, `wheel`
and `packaging` (which `wheel` needs), each `name==version` with all its
`--hash` lines, into a requirements file for it. (The shorter
`pip install --require-hashes -c requirements-linux-py314.lock setuptools wheel`
is refused by the pip that Ubuntu 26.04's venv ships, 25.1: it takes no
hashes from a constraints file. `provision.sh` and the update unit's
locked re-sync both install the build tools the `awk` way.) If pip
stops with *Hashes are required* for another package, a build tool
gained a dependency in the lock: add its name to the `awk` pattern.
The second installs everything else; `metaphone` publishes no wheels and
is built here, with those checked tools rather than a fresh, unchecked
`setuptools` that pip would otherwise download for each build (that is
what `--no-build-isolation` is for, and why the `python3-dev` and
`build-essential` prerequisites are there). The third installs
`faster-whisper` alone, hash-checked; everything it uses is already in
from the second. The fourth installs Domovoi itself and
nothing else. No `dev` extra: a server doesn't run the test suite.

Nothing in the lock is a CUDA runtime, and there is no torch at all. The
`cuda` extra below only covers the wheels `ctranslate2` wants.

Check speech recognition loads, and fetch voice ID's speaker model (a
25 MB file the core would otherwise fetch on its first start; pinned by
size and SHA-256, into the voice-models directory beside the Piper voices,
and refused when internet access is turned off):

```bash
python -c "from domovoi.clients.whisper import import_faster_whisper; import_faster_whisper()"
python -c "from domovoi.clients.speaker_encoder import download_model, SpeakerEncoder; SpeakerEncoder(download_model())"
```

Both print nothing when they work. (`provision.sh` fetches the model in
its `piper` step.)

**No lock for your Python?** On anything but CPython 3.14 (the
[`uv venv --python 3.13`](#if-the-wheels-arent-there-yet) route, an arm64
box the lock wasn't checked on), fall back to pip's resolver, which checks
no hashes and installs whatever the index serves that day within the
floors in `pyproject.toml`:

```bash
pip install -e ".[real-clients]"
pip install --no-deps -r requirements-no-deps.in    # faster-whisper
```

The [update unit](#updates-from-the-dashboard) re-syncs this way too
until you opt it into the lock ([The hash-pinned lock](#the-hash-pinned-lock));
once opted in, it falls back to this, with a warning in its step,
whenever the venv's Python isn't the lock's.
Maintainers regenerate the lock with `DOMOVOI_LOCK_SEED=requirements.lock
bash scripts/linux/compile-linux-lock.sh` (pip-compile in a pinned
`python:3.14-slim` container, so it resolves for this platform from any
machine with Docker, starting from the suite's tested versions) after any
change to `pyproject.toml`, and commit both.

> **CUDA wheels are opt-in.** They live in a separate `cuda` extra, so the
> lock pulls nothing NVIDIA. On a machine that *does* have an NVIDIA GPU, add
> `pip install -e ".[cuda]"` (resolved from the index, not hash-checked:
> the lock is the CPU set).

> **The streaming fast lane is opt-in as well.** It is a small second
> recognizer that follows each command while it is spoken; today it only
> runs in *shadow* mode, logging what it would have done next to what
> Whisper heard ([CPU_HOST.md](CPU_HOST.md#the-streaming-fast-lane)).
> Domovoi does not install its recognizer, `sherpa-onnx`: the
> `sherpa-onnx` wheels on PyPI compile in espeak-ng
> (GPL-3.0) for their own text to speech. To try the lane, install a
> sherpa-onnx built with `SHERPA_ONNX_ENABLE_TTS=OFF`, or the PyPI wheel
> knowing it carries that GPL code ([CPU_HOST.md](CPU_HOST.md#the-streaming-fast-lane)):
>
> ```bash
> pip install "sherpa-onnx>=1.13.8,<2"     # the PyPI wheel: includes espeak-ng (GPL-3.0)
> python -m domovoi.fast_lane fetch      # optional: the 103 MB model now, not on first enable
> ```
>
> Then set `FASTLANE_MODE=shadow` in `domovoi/.env`, or pick **shadow**
> under Settings → System → Advanced → Speech-to-text → *Fast lane*, which applies without a
> restart. It is outside the lock and outside pyproject: an update's venv
> re-sync leaves it installed but does not install it.

Bring it up — `dev.sh` is the bash twin of `dev.ps1`:

```bash
./domovoi/scripts/dev.sh
```

The first thing it does on a fresh checkout is write `domovoi/.env` from
`.env.example` with a **random Postgres password** (`python -m
domovoi.env_bootstrap`; both `DATABASE_URL` and the `POSTGRES_PASSWORD`
line that `docker-compose.yml` reads carry it). Run the stack by hand
instead? Run that command first, before the first `docker compose up`, so
the database is initialised with the password your `.env` holds. An
existing `.env` is never touched. Already know whether this box will have
internet? Answer in the same step: `python -m domovoi.env_bootstrap
--internet always` (or `sometimes`, `never`) writes `INTERNET_ACCESS` into
the fresh `.env`; run it before `dev.sh`. After the migrations, `dev.sh`
starts the search helper (SearXNG) when the answer is `always` or
`sometimes`.

and in a second terminal, from the repo root:

```bash
python -m web.backend.main
```

From here, answer [the internet question](#will-your-domovoi-have-internet)
below, then rejoin the [setup runbook at Step 3](SETUP_RUNBOOK.md#step-3--claim-admin-and-configure-for-your-hardware)
to claim admin and apply your [CPU host settings](CPU_HOST.md).

### Will your Domovoi have internet?

Installing needed it. After this point it's your choice. The dashboard
asks right after you claim the admin account — **Yes, always**,
**Sometimes**, or **No, keep everything in the house** — and you can
change it later in **Settings → Privacy → Internet**. [INTERNET.md](INTERNET.md)
says what each answer switches; on Linux it comes down to this:

- **Yes, always** (or **Sometimes**). Saving the answer starts the search
  helper (SearXNG) behind web answers — the weather, scores, "check that
  online", news feed discovery — and the [update unit](#updates-from-the-dashboard)
  keeps it in step after every update; Docker brings it back after a
  reboot. Then do [what stays yours](INTERNET.md#if-your-domovoi-will-have-internet):
  your town for local news, an AcoustID **application** key for song
  recognition (Settings → System → Advanced → Library → **AcoustID key**, or
  `domovoi/.env`), your radio market.
- **No.** While the box is still online, work through
  [Before you disconnect](INTERNET.md#before-you-disconnect): the Whisper
  fallback model, the Ollama models, the satellite media cache, and the
  time zone (`timedatectl` should show yours, not UTC; without internet,
  point `systemd-timesyncd` at a LAN time server if you have one). Then
  answer **No**: the server stops contacting anything outside your
  network, including the internet check, and sets `HF_HUB_OFFLINE=1` for
  itself. No drop-in is needed. With the [update unit](#updates-from-the-dashboard)
  installed, the next **Restart Domovoi** also quiets Ubuntu's own jobs
  that go online (package updates, login news, crash reports): see
  [Internet or not](#internet-or-not).
- Whatever the answer, leave `CONNECTIVITY_PROBE_TARGET` on an internet
  address: pointed at the router, the probe tells Domovoi it is online
  when it isn't.

---

## Make it an appliance

This is where Linux earns its keep. The runbook warns that `dev.ps1` is a
foreground development script that dies with its terminal — on Linux you
replace it properly with three systemd units.

The three units ship with the checkout, in
[`scripts/linux/units/`](../scripts/linux/units/). They assume the repo at
`/opt/domovoi`, a venv at `/opt/domovoi/.venv`, and a service user named
`domovoi` with its home at `/home/domovoi`, in the `docker` group (which
[makes it root](#install), in effect). Install them as they are:

```bash
sudo install -m 0644 /opt/domovoi/scripts/linux/units/domovoi-db.service   /opt/domovoi/scripts/linux/units/domovoi-core.service   /opt/domovoi/scripts/linux/units/domovoi-web.service /etc/systemd/system/
```

A different user, checkout or home? Change `User=`, `WorkingDirectory=`,
`ExecStart=`, `Environment=HOME=` and the `ReadWritePaths=` / `BindPaths=`
lines of the copies in `/etc/systemd/system/` to match; [Sandboxing the
units](#sandboxing-the-units) says what each of those lines must cover.

- **`domovoi-db.service`** brings up Postgres and runs the migrations
  before anything connects, exactly what `dev.sh` does first
  (`docker compose up -d postgres`, then `docker compose run --rm flyway`).
  Flyway waits for Postgres's health check, which gives a new database's
  first start up to 10 minutes (it can take minutes on a slow disk). When
  the start fails, the unit's journal (`journalctl -u domovoi-db`) ends with
  the Postgres container's state and its last 100 log lines
  (`scripts/linux/db-diagnostics.sh`, passwords blanked).
- **`domovoi-core.service`** is the voice service on :6370
  (`/opt/domovoi/.venv/bin/python -m domovoi.main`).
- **`domovoi-web.service`** is the dashboard on :6369
  (`/opt/domovoi/.venv/bin/python -m web.backend.main`).

Note `WorkingDirectory` differs: the two Python services run from the
**repo root** so `python -m` resolves the packages, while the database
unit runs from `domovoi/` where the compose file lives. Same split as the
dev scripts. No venv activation is needed — `ExecStart` names the venv's
interpreter directly, which is equivalent.

Three details worth not skipping:

- **`After=ollama.service`** keeps the core from starting before Ollama is
  listening. The core survives it either way, but the first routed turn
  after a reboot shouldn't have to fail first.
- **`Environment=HOME=...`** — `~/.domovoi/` holds your Piper voices,
  trained wake-word models, the sounds cache, and the first-boot setup
  code, all resolved through `Path.home()`. It would very likely resolve
  correctly without this, but a service quietly writing its state into the
  wrong home directory is a miserable thing to diagnose later. Set it and
  point it at the service user's real home.
- **`TimeoutStopSec=30`** on both Python units, **`KillMode=control-group`**
  on the core. A core stop takes well under a second: SIGTERM starts
  uvicorn's own shutdown (every
  satellite gets a 1012 close and reconnects to the next process), then
  the teardown unloads plugins and stops the workers. The core bounds that
  itself — `SHUTDOWN_GRACE_SEC` (5) for open sockets and requests,
  `SHUTDOWN_TEARDOWN_SEC` (10) for the teardown, and at
  `SHUTDOWN_DEADLINE_SEC` (20) after the signal it logs every thread's stack
  and exits — so `TimeoutStopSec` is only systemd's backstop, and it has to
  stay above that deadline or the journal gets a bare SIGKILL instead of
  the stacks. Without it systemd waits 90 s.

  `control-group` is systemd's default, written out because `mixed` looks
  tempting and is worse here. The core's one long-lived child is Python's
  multiprocessing resource tracker — Python 3.14 starts one the first time
  anything creates a multiprocessing lock, and loading the Whisper model
  does (through its download progress bar). The tracker ignores SIGTERM by
  design and exits by itself the moment the core does, after removing the
  semaphore the core leaves in `/dev/shm`. `mixed` SIGKILLs it right then,
  in the middle of that clean-up, on every stop; `control-group` lets it
  finish in a few milliseconds, and the core's short-lived children
  (ffmpeg, `rtl_fm`, git, docker, pip) take the SIGTERM as they should.

  Already running units written before these lines? Add them without
  touching the unit file; the next stop uses them, no restart needed:

  ```bash
  sudo mkdir -p /etc/systemd/system/domovoi-core.service.d
  printf '[Service]\nTimeoutStopSec=30\nKillMode=control-group\n' \
    | sudo tee /etc/systemd/system/domovoi-core.service.d/stop.conf
  sudo systemctl daemon-reload
  systemctl show domovoi-core -p TimeoutStopUSec -p KillMode
  ```
- **`OOMPolicy=continue`** on the core (1.4.0). The core runs ffmpeg,
  ffprobe and tesseract on files somebody else made (a video sent to chat,
  a scan); each runs under its own memory cap (`RLIMIT_AS`,
  `domovoi/chat_video/media.py`), and should the kernel still end one for
  want of memory, this keeps systemd from stopping the whole core with it
  (a service's default `OOMPolicy` is `stop`). A unit you manage yourself
  can take it from a drop-in the same way as above
  (`printf '[Service]\nOOMPolicy=continue\n'`).

Enable and start:

```bash
sudo systemctl daemon-reload && sudo systemctl enable --now domovoi-db domovoi-core domovoi-web
```

Watch them:

```bash
journalctl -u domovoi-core -f
```

`domovoi-web` uses `Wants=` rather than `Requires=` on the core
deliberately — if the core is wedged, you still want the dashboard up to
tell you so. For the same reason it is ordered after `domovoi-db` only,
not after the core: the core is `Type=notify` and counts as starting
until it says it is ready ([The loop watchdog](#the-loop-watchdog)), and
the dashboard must not wait on that.

**Then test the power cut.** Pull the plug, bring it back, and confirm the
whole house returns — Docker, Postgres, both services, every satellite —
without you logging in. That's the difference between a demo and an
appliance, and it's the thing Linux makes genuinely easy.

### Sandboxing the units

The shipped units carry systemd's sandboxing. None of it changes what
Domovoi does; it bounds what a process gone wrong can reach directly:

- **Read-only system.** `ProtectSystem=strict` mounts everything read-only
  except what `ReadWritePaths=` names: the checkout and its venv
  (`/opt/domovoi`: pulls, plugin installs, `domovoi/.env`), the usual
  mount points for media disks and cards (`/mnt`, `/media`, `/run/media`,
  `/srv`; a missing one is skipped), and the service user's home, the only
  home the core and web can see at all (`ProtectHome=tmpfs` with
  `BindPaths=/home/domovoi`). The home holds `~/.domovoi/`, the model
  caches and the default `~/Music`, `~/Pictures`, `~/Videos` and
  `~/Documents`.
  `domovoi-db` sees homes read-only and writes only its own.
- **Private `/tmp`** per unit, files the services create are not readable
  by other accounts (`UMask=0027`), and the control groups are read-only.
- **`domovoi-web` and `domovoi-db`** also have the kernel's tunables,
  modules, logs and hostname off limits; no set-uid files, no realtime
  scheduling, no new namespaces, native system calls only, and sockets
  limited to local, IPv4, IPv6 and netlink. They run with
  `NoNewPrivileges=yes`. `domovoi-db` holds no capabilities at all, and,
  since it only drives the `docker` CLI, gives up devices, the clock and
  writable-executable memory too. `domovoi-web` holds exactly one,
  `CAP_NET_BIND_SERVICE` (`AmbientCapabilities=` and
  `CapabilityBoundingSet=` both name it and nothing else), so it can
  listen on port 80 for the **short address**: `http://domovoi.local`
  without `:6369`, a redirect to the dashboard and nothing more
  ([SECURITY_PRIVACY.md, "The short address"](SECURITY_PRIVACY.md#the-short-address-port-80-a-redirect-and-nothing-else)).
  The process clears its ambient set at start, so nothing it runs inherits
  the capability. An install from before 1.4.0 gets it from its next
  update, as the drop-in
  `/etc/systemd/system/domovoi-web.service.d/50-domovoi-short-address.conf`.
  A unit you wrote yourself needs those two lines to use port 80; without
  them the dashboard runs on 6369 as before and Settings says the short
  address is off. Something else on port 80 (a Pi-hole, nginx) keeps it:
  Domovoi tries port 80 only when it is free, and an admin can switch the
  short address off in Settings → System → Advanced.

What is deliberately left out, and why:

- **Everything that implies `NoNewPrivileges` on the core.** The version
  panel's Restart runs `sudo -n systemctl ...` from the core
  ([Restart from the dashboard](#3-restart-from-the-dashboard-needs-one-sudoers-line)), and on a
  box with the [update unit](#updates-from-the-dashboard) that is
  `sudo -n systemctl start domovoi-update.service`, the box's only update
  path. sudo works only while its set-uid bit is honoured, and the kernel's
  no-new-privileges flag turns that off ("The no new privileges flag is
  set"). systemd sets that flag for `NoNewPrivileges=yes`, and it also
  implies it, for a unit that runs as a non-root `User=`, for every option
  it enforces with seccomp: `LockPersonality`, `MemoryDenyWriteExecute`,
  `PrivateDevices`, `ProtectClock`, `ProtectHostname`, `ProtectKernelLogs`,
  `ProtectKernelModules`, `ProtectKernelTunables`,
  `RestrictAddressFamilies`, `RestrictNamespaces`, `RestrictRealtime`,
  `RestrictSUIDSGID`, `SystemCallArchitectures`, `SystemCallFilter`,
  `SystemCallLog` and `DynamicUser` (`man systemd.exec`, under
  `NoNewPrivileges=`). So the core unit keeps only the file-system part
  above (read-only system, private `/tmp`, hidden homes, read-only control
  groups, the umask), and its comment lists what it leaves out. Adding any
  of those options to the core, in the unit or a drop-in, silently breaks
  the Restart button: the panel then reports no sudoers grant. The web
  never runs sudo (its Restart button asks the core), so it keeps
  `NoNewPrivileges` and every one of those the hardware allows (all but the
  device, clock and W+X ones below). Its **Restart the core**, for a core
  that doesn't answer, needs no privilege either: it signals the core's
  main process, which runs as the same user, and the core unit's
  `Restart=` starts it again ([The loop watchdog](#the-loop-watchdog)).
- **`PrivateDevices`, `ProtectClock`, `DevicePolicy` on core and web.**
  They hide device nodes: a GPU, an SDR stick for the radio, the block
  devices the dashboard reads a satellite card's label from.
- **`MemoryDenyWriteExecute` on core and web.** The speech and audio stack
  (onnxruntime) compiles code at run time.
- **The Docker socket.** No unit setting can narrow it: the core needs it
  for the room players, and through it the service user can still do
  anything as root ([Install](#install)). The sandbox narrows the direct
  paths only.

**Media somewhere else**, say `/data/music`? Add it with a drop-in for the
core and the web (`sudo systemctl edit domovoi-core`, then the same for
`domovoi-web`):

```ini
[Service]
ReadWritePaths=/data/music
```

**Check it** after `daemon-reload` and a restart: `systemd-analyze security
domovoi-core` scores the exposure (the shipped units score about 3.5 for
the web and 1.8 for `domovoi-db`; the core, which keeps only the
file-system part, scores higher; unsandboxed units score 9.0 "UNSAFE"), Settings → System → About & updates still offers
**Restart Domovoi** (its `sudo -n -l` probe runs inside the sandbox), a
satellite turn answers, and a room's music starts (the core runs
`docker`). The quick check for the sudo path on its own, as root:
`systemd-run -p User=domovoi -p ProtectSystem=strict -p PrivateTmp=yes --wait --pipe sudo -n -l`
lists the grant; add `-p RestrictSUIDSGID=yes` and it fails, which is the
trap described above.

**Already running units from an older copy of this page?** If they match
this page's layout, install the shipped files over them as above, then
`sudo systemctl daemon-reload` and restart the three. If you changed
paths or the user, copy the sandboxing block from the shipped file into a
drop-in instead (`sudo systemctl edit domovoi-core`, and the same for the
other two), with your paths in `ReadWritePaths=` and `BindPaths=`. Copy
each unit's own block: the web's or the database's block in the core's
drop-in stops its sudo.

`domovoi-update.service` is not sandboxed: it runs as root to stop and
start the other units, back up the database, rebuild the room image and
roll everything back ([Updates from the dashboard](#updates-from-the-dashboard)).

### The loop watchdog

A core can freeze in a way that leaves port 6370 taking connections while
nothing answers: every satellite goes offline, and the dashboard's Restart
can't help, because it asks the core to restart itself. Without the pieces
below that lasts until a power cycle, which on a box that keeps its journal
in memory also wipes the record of what happened.

**The core watches itself.** A thread outside the event loop
(`domovoi/loop_watchdog.py`) checks a heartbeat the loop beats every
2 s, and every 15 s sends a real `SELECT 1` through the normal database
path. If the loop has not run for `LOOP_WATCHDOG_STALL_SEC` (30), or
`LOOP_WATCHDOG_PROBE_FAILURES` (3) probes in a row got no answer within
`LOOP_WATCHDOG_PROBE_TIMEOUT_SEC` (10), it writes the reason and every
thread's stack to the journal and to `~/.domovoi/logs/core-watchdog.log`
(1 MB, one older copy, flushed to disk before it goes on), and exits with
status **70**. A database that *refuses* (down, restarting) is logged, not
counted: restarting the core can't fix that. A startup still unfinished
after `LOOP_WATCHDOG_STARTUP_SEC` (900) counts too.

**The first five minutes after startup** are given more room, because the
disk is still busy reading models back and a restart would only start that
over: a frozen loop has 90 s there instead of 30, and database probes without
an answer don't count. While still starting up (before the core says it is
ready) only the 900 s limit above applies, so a slow model load can't end it.

**A stalled disk is waited out.** A restart reads the core back from disk, so
on a disk that has stalled it only freezes again. When a restart is due and
the machine's I/O pressure (`full avg10` in `/proc/pressure/io`) is 80% or
more, the watchdog holds it and keeps looking. If the core recovers, nothing
is restarted. It restarts anyway once the pressure has stayed below 80% for
15 s with the trouble still there, once a frozen loop has not run for 180 s,
or 150 s after the first hold, whichever comes first (a minute without trouble
ends that allowance's spell; unanswered database probes take longer to add
up, so there it can be nearer four minutes in all). The freeze record says how
long it waited. A
startup, memory pressure and a kernel without PSI hold nothing. A freeze that
stops the watchdog's own thread can't be held: faulthandler or systemd ends it
as below. An admin's **Restart the core** still works meanwhile.

For a freeze so deep
the thread can't run either (C code holding the interpreter), Python's
faulthandler dumps every stack and exits (status 1) 30 s after the stall
time; what it writes goes to `~/.domovoi/logs/core-faulthandler.log`, and
the next start moves it into `core-watchdog.log` and repeats it in the
journal. Settings → System → About & updates shows the last such restart (**last freeze**,
when and why). `LOOP_WATCHDOG_ENABLED=false` turns the checks off (the
core then never ends itself; under the shipped unit it still says it is
ready and keeps systemd's watchdog fed).

**systemd restarts it.** Every one of those exits needs the unit to start
the core again. The shipped `domovoi-core.service` has what it takes:

```ini
Type=notify          # READY=1 when startup is done
NotifyAccess=main
Restart=on-failure   # after the watchdog's 70, faulthandler's 1, a kill
RestartSec=5
TimeoutStartSec=15min
WatchdogSec=90       # fed only while the loop beats and the database answers
```

`WatchdogSec` is the last backstop: the core feeds it (`WATCHDOG=1`) only
while healthy, so if even its watchdog thread stops (the whole process
stuck), systemd sends SIGABRT (faulthandler prints the stacks) and then
SIGKILL, and `Restart=` starts it again. The dashboard is ordered after
`domovoi-db`, not after the core, so it stays up while the core starts or
is stuck.

**A unit you wrote yourself** (from an older copy of this page) with no
restart policy at all (`Restart=no`, systemd's default) leaves the core
down after the watchdog ends it. You don't have to fix that: every run of
the [update unit](#updates-from-the-dashboard) checks `systemctl show -p
Restart domovoi-core` and, only when it is `no`, writes
`/etc/systemd/system/domovoi-core.service.d/50-domovoi-restart.conf`
(`Restart=on-failure`, plus `RestartSec=5` unless the unit sets a
`RestartSec=` of its own) and reloads systemd; the Version card's last
update says so. A policy of your own (`on-abnormal`, `on-watchdog`,
`on-success`) is never replaced: the run leaves it and its last update
carries a warning that it won't start a core that exited with 70. Neither
is `always` or `on-failure` touched. `Type=notify` and `WatchdogSec=` are
added only by installing the shipped unit (above, or
`scripts/linux/provision.sh`), never into a unit you wrote: a different
`ExecStart` could leave systemd waiting for a READY that never comes.
To decide `Restart=` yourself, put it in the unit or in a drop-in that
sorts after `50-domovoi-restart.conf`.

**The dashboard's Restart the core.** When the core doesn't answer, an
admin gets **Restart the core** on Settings → System → About & updates, on Settings →
Household → Rooms and on Home's "isn't answering" row. It ends only a core that is
truly stuck, never one that is busy, slow or missing its database:

- **Liveness, not health.** The web asks `GET /v1/alive`, which the
  core's event loop answers by itself, with no database. Any answer at all,
  a `503` included, means the core runs: nothing is ended, and the button
  isn't offered. A core whose database is down says so (the Rooms page
  banner reads *The database isn't answering*): restarting it can't help.
- **Silent for longer than the core's own watchdog waits.** A press ends
  the core only after `/v1/alive` has given no answer, asked every second
  (3 s each), for `LOOP_WATCHDOG_STALL_SEC` + 15 s (45 s by default; never
  under 45; 105 s in the first five minutes after the core started, when
  its own watchdog waits longer): a loop busy for a few seconds answers again within that, and
  a core truly frozen has usually ended itself first. The page reads the
  status every 5 s while the core is silent, and that silence counts, so a
  press after a minute of watching acts at once; otherwise the button says
  *making sure it's stuck, then restarting* while it waits. Only silence somebody watched
  counts: more than 12 s between two silent reads (the page was closed;
  the core may have answered meanwhile) starts the count again.
- **Not while it starts.** A core systemd reports as starting, one that
  restarted meanwhile (a new main PID) and, under a unit changed to
  `Type=simple`, one that hasn't said it is ready
  (`~/.domovoi/run/core-ready.json`) and started less than
  `LOOP_WATCHDOG_STARTUP_SEC` (900 s) ago are left alone. The note counts
  only when it names that PID and was written after that process started
  (the core removes it at each start), so an earlier boot's note can't
  vouch for a core that is starting now.
- **Every guard again, right before the kill.** The unit restarts after a
  kill, the main PID is still that process, it is `python -m domovoi.main`
  and this account's: read fresh after the wait, before SIGUSR1 and again
  before SIGKILL. One press at a time; a second (another admin) is told one
  is under way.

The web checks the admin session itself (the shared `admin_sessions`
table; the core can't), then signals the core's main process: SIGUSR1
(every stack into the faulthandler log), then SIGKILL, and systemd starts
it again. It needs no sudoers line: core and web run as the same user.
Where it can't work (a unit systemd wouldn't restart, a core under another
account, no systemd), the dashboard shows why and the command to run by
hand. When the process can't be signalled but the web may use the core's
[restart grant](#3-restart-from-the-dashboard-needs-one-sudoers-line)
(a web unit you wrote without `NoNewPrivileges`), it runs that instead.

**The journal is kept on disk.** Without that, the record of a freeze is
lost at the power cycle that ends it. `provision.sh` and every update run
install
[`scripts/linux/units/journald-domovoi.conf`](../scripts/linux/units/journald-domovoi.conf)
as `/etc/systemd/journald.conf.d/50-domovoi.conf`, which sets
`Storage=persistent` and nothing else, and restart `systemd-journald`
once. Its size stays journald's to decide (by default at most 10% of the
file system, capped at 4 GB) or yours: a `SystemMaxUse=` in
`/etc/systemd/journald.conf` or a drop-in of your own still applies. To
keep the journal your own way, set `DOMOVOI_MANAGE_JOURNAL=0` in
`/etc/default/domovoi-update` and delete the file, or put your own
`Storage=` in a drop-in after it. What the journal holds, for how long,
and what "forget me" doesn't reach:
[SECURITY_PRIVACY.md, Data at rest](SECURITY_PRIVACY.md#data-at-rest).

**By hand, over SSH** (nothing else answering):

```bash
sudo systemctl restart domovoi-core                 # what the button does, the slow way
journalctl -u domovoi-core -b -1 --no-pager | tail -200   # the boot before, if the box was power-cycled
cat ~domovoi/.domovoi/logs/core-watchdog.log        # every stall report, newest last
sudo kill -USR1 "$(systemctl show -p MainPID --value domovoi-core)"   # every stack into ~/.domovoi/logs/core-faulthandler.log; it carries on
```

### The voice turn watchdog

If speech recognition on the server wedges, a room would sit in its yellow
"thinking" ring for good: a speech thread that never returns can't be
stopped. So every stage between the end of a request and its reply has a
time limit (`domovoi/turn_watchdog.py`):

| Stage | Limit | Setting |
|---|---|---|
| Speech recognition (the wait for the room's previous decode, the decode itself, a speculative copy's result, the second hearing) | 3 × the recording, at least 20 s, at most 40 s | `VOICE_STT_TIMEOUT_MIN_SEC`, `VOICE_STT_TIMEOUT_AUDIO_FACTOR`, `VOICE_STT_TIMEOUT_MAX_SEC` |
| Voice identification | 10 s (the turn then goes on unidentified) | `VOICE_IDENTIFY_TIMEOUT_SEC` |
| The turn up to the start of routing | 150 s | `VOICE_REPLY_TIMEOUT_SEC` |
| Routing, up to the first reply frame (the reply, or the "One moment." line said while it is slow) | `OLLAMA_LOAD_TIMEOUT_SEC` + 2 × `OLLAMA_TIMEOUT_SEC` + 30 s (570 s by default) from the start of routing | derived |

Why these numbers: faster-whisper runs well under real time even on a
CPU, so three times the recording means something is wrong, not slow; the
40 s ceiling (plus a 10 s cap on the apology's speech) stays well under
the satellite's own 75 s reply deadline, so the server always speaks
first. Once routing starts, the limit outlasts a cold model load plus two
model calls (the tool model's routing, then the answer's first sentence),
so a slow but working model always answers, or fails with its own error
and fallback answer, first; only a stage that never returns runs into it.
The first reply frame ends the limit, and chat mode is outside it (its
chat service has its own timeout). Until that first frame the server
sends the satellite a `working` frame every 30 s.

On expiry the room hears *"Sorry, that took too long and I lost track of
it. Please try again."* (or, if that can't be said, gets `error` +
`response_end`, which shows red briefly), the log says which room and
which stage (`stream office: voice turn timed out after 20.0 s while
recognising speech: no reply; …`), and the room's history entry says
"no answer — timed out". A second hearing that runs out of time routes
the first hearing instead, and slow voice identification just goes on
without a name.

**Stuck speech workers.** A speech worker on one call for
`VOICE_SPEECH_STUCK_AFTER_SEC` (120 s) is stuck. Settings → System →
Health then says *speech recognition is stuck · the rooms can't understand
anyone until Domovoi restarts*; a request that merely timed out shows a
warning there for 15 minutes. A request that timed out later, while its
answer was being worked out, gets its own row (*a spoken request got no
answer in time · the AI may be slow or still starting up*), with
no advice to restart. When speech recognition has been stuck for
`VOICE_SPEECH_RESTART_AFTER_SEC` (600 s) — every speech worker stuck; one
stuck with nothing recognised in the last half of that wait and a request
timed out on it (which is also what one wedged room in a quiet house looks
like); or a video's background transcript stuck that long with nothing
recognised in the last half of the wait, no request needed — the
loop watchdog above writes every thread's stack (the stuck one's
included) to `core-watchdog.log`, notes it in `core-watchdog-last.json`,
and asks for the dashboard's graceful restart; only when that can't be
had does it end the core with status 70 for systemd to start again. It
waits while a restart, an update or a plugin install is under way, and
restarts for this at most once an hour (after that the Health row carries
it). That happens only under systemd (the shipped unit, and the Linux
system inside the Windows installer); anywhere else nothing restarts and
the Health row says to. `VOICE_SPEECH_RESTART_AFTER_SEC=0` turns the
automatic restart off.

The satellite has its own limits too, set per room in the dashboard:
`[listen] response_deadline_sec` (75 s), if the server sends nothing at
all (no transcript, no `working`, no reply, no error) that long after a
request; and `[listen] response_backstop_sec` (240 s), if the server has
sent something and then nothing more for that long, not counting time
spent playing a reply or music, or in a call or a chat. Either way the
satellite shows red, plays "Sorry, I didn't get an answer from the
server", and listens for the wake word again. Both work with older cores
too.

### How many answers at once

Ollama reads how many requests it answers at once
(`OLLAMA_NUM_PARALLEL`) only when it starts, from its unit, which is
root's. The core decides the number while it runs, from the headroom it
measures ([CPU_HOST.md, "Answers at once"](CPU_HOST.md#answers-at-once)),
and a small root helper puts it there:

- The core writes one digit, 1 to 4, into
  `/var/lib/domovoi-ollama-parallel/request/parallel` (the `request`
  folder is the service user's; `/var/lib/domovoi-ollama-parallel` is
  root's). It writes only when the number changes, and only while no
  model request is open, so the restart below cuts no answer off.
- `domovoi-ollama-parallel.path` sees the file change and starts
  `domovoi-ollama-parallel.service`, a oneshot that runs, as root,
  `/usr/bin/python3 -I -S
  /usr/local/lib/domovoi-ollama-parallel/ollama-parallel.py`, a root-owned
  copy of [`scripts/linux/ollama-parallel.py`](../scripts/linux/ollama-parallel.py)
  (standard library only).
- The helper takes the digit only if the file is a plain file (never a
  link or a pipe) of at most 16 bytes holding exactly one digit 1-4 and an
  optional newline. It changes `/etc/systemd/system/ollama.service` only
  if that unit is Domovoi's own (`ExecStart=/usr/local/bin/ollama serve`):
  the `Environment=OLLAMA_NUM_PARALLEL=` line out, and for 2 or more one
  line back right under `ExecStart=`, the text `provision.sh` writes.
  **Only when the unit's text changed** does it run `systemctl
  daemon-reload` and `systemctl restart ollama.service`.
- It writes what it did to `/var/lib/domovoi-ollama-parallel/applied.json`
  (root's, readable by all): `requested`, `applied` (the number now in the
  unit), `restarted`, `at` and `error`. The core reads it to know the
  number took; `provision.sh` reads it, and once it names a number keeps
  the unit's number instead of working one out by tier.
- At most 6 runs in 10 minutes (the unit's start limit). Past it the path
  unit fails and stops watching; the core asks systemd (`systemctl
  is-active domovoi-ollama-parallel.path`, no root needed) before every
  request and writes none while it isn't, and the next update or
  provision run clears the failed marks (`systemctl reset-failed`) and
  starts it again. The core asks at most once an hour anyway (at once
  only when memory runs low or the setting is changed by hand).
- A refused or missing request leaves `applied` empty (`null`), so it
  never reads as the core's number.

`provision.sh` (the ollama step) and every update run install the script
and both units, make the two folders and enable and start the path unit,
only where Ollama is Domovoi's own unit (never with `--ollama-url`).
`DOMOVOI_MANAGE_OLLAMA_PARALLEL=0` in `/etc/default/domovoi-update` leaves
the helper's files as they are and turns the path unit off (`systemctl
disable --now domovoi-ollama-parallel.path`) where one is in place, so
the core no longer restarts Ollama; a box that never had it doesn't get
it, and Ollama keeps the number in its unit. What a run did: `journalctl
-u domovoi-ollama-parallel` and the state file.

### Memory limits

A house must not be able to take the whole computer down. The installer and
every update put Domovoi's services into one systemd slice,
`domovoi.slice`, with a memory limit sized from the computer, so running out
of memory ends part of Domovoi (the AI first) and the computer, `sshd` and
the desktop keep running.

The limit is the computer's memory less a reserve of one eighth of it, at
least 2 GB, at most 4 GB, and never more than a quarter. Swap for the house
is capped at half of memory, at most 4 GB (Ubuntu's usual swap file), so a
house that is out of memory can't keep the disk busy for long.

A computer where the kernel reports less than 3,000 MiB (about 3 GB), or
whose memory size can't be read, gets no limit on the slice; the order and the
restart delays below still apply.

| Computer | Memory the kernel reports (about) | The house may use | Swap for the house | Left for the system and desktop |
| --- | --- | --- | --- | --- |
| 8 GB | 7,800 MiB | 5,850 MiB | 3,900 MiB | 1,950 MiB |
| 16 GB | 15,900 MiB | 13,852 MiB | 4,096 MiB | 2,048 MiB |
| 32 GB | 31,900 MiB | 27,913 MiB | 4,096 MiB | 3,987 MiB |
| 64 GB | 64,200 MiB | 60,104 MiB | 4,096 MiB | 4,096 MiB |

What is in the slice, and the order the kernel ends things in when memory
runs out (`OOMScoreAdjust`, higher goes first):

| Unit | Score | Notes |
| --- | --- | --- |
| `ollama.service` (Domovoi's own) | 800 | The model's process is ended alone and Ollama stays up (`OOMPolicy=continue`). If Ollama itself keeps failing, the wait before a restart grows to a minute. |
| `domovoi-docworker@` | 500 | Also capped at 3 GB each, as before. |
| `domovoi-core.service` | 300 | With what it runs (ffmpeg, printing). The wait between restarts grows to 30 seconds. |
| `domovoi-web.service` | 100 | The dashboard goes last, so it can say what happened. |

**Which Ollama.** The address the core uses (`OLLAMA_URL`) decides:

- this computer, port 11434, and `ollama.service` runs
  `/usr/local/bin/ollama serve` (the installer's unit, and the same unit
  ollama.com's script writes): the row above;
- this computer, but run another way (a distro or snap package, another
  port, started by hand): Domovoi doesn't touch it. The core and dashboard
  score 0 instead, so the kernel goes by size and ends the model, not the
  core. That Ollama is outside the slice, so the limit doesn't cover it;
- another computer: no Ollama here is touched.

A name (`house.lan`) is looked up. If the lookup fails, what was applied last
stays; if nothing was recorded yet, Ollama is left as it is, the core and
dashboard score 0, and Health says it couldn't tell the address. The same
goes for a `domovoi/.env` with a line it can't read for certain (a quote
left open or running over lines, say): recorded `unknown`. What
the address was taken for is in `/var/lib/domovoi-memory-limits/ollama`
(`own`, `other`, `remote` or `unknown`); Health goes by that file. Only
`domovoi/.env`'s `OLLAMA_URL` is read, not the process environment.

A change of address takes effect at the next update or restart from the
dashboard.

**What ranks where.** `sshd` is never picked. The desktop's programs are not
all below Domovoi: Ubuntu's desktop gives apps and browser tabs scores of
about 100 to 300, so when the whole computer runs out, one of them can be
ended before the dashboard or about when the core would be. The AI and
document jobs rank above them. The house's own limit ends only what is in
the slice.

The containers are outside the slice and have their own ceilings: the database
2 GB, the search helper 1 GB, chat voice mode's Letta 2 GB, each room's
player 1 GB, Friend Houses' 192 to 256 MB (768 MB for a house that allows more than
16,384 friends); wake-word training already
limits itself to what the computer can spare. A process ended inside a
container is not reported by the message below.

The restart waits grow with each automatic restart, and as far as we know
only a restart by hand (or an update, or a reboot) starts the count again.

**When the limit bites**, the house says so for a week, on Home and in
Settings → System → Health: "AI was stopped because this computer ran out of
memory", with what to do (turn AI off in Settings → Chat & AI → Models, or
use a computer with more memory). A computer that lost power or reset keeps
no record to read.

**In a virtual machine that its host already caps** (the Windows installer's
WSL distro, the Mac's VM) the slice has no limit, so the services get only the
order and the restart delays. The containers' ceilings above do apply there,
the same as anywhere.

**Changing it.** Add a later drop-in, for example
`/etc/systemd/system/domovoi.slice.d/90-local.conf` with `[Slice]` and
`MemoryMax=12G`, then `sudo systemctl daemon-reload` (or
`sudo systemctl set-property domovoi.slice MemoryMax=12G`); updates leave it
alone, and turning Domovoi's limits off leaves yours in force.
`DOMOVOI_MANAGE_MEMORY_LIMITS=0` in `/etc/default/domovoi-update` takes the
limits out at the next update or restart from the dashboard, which restarts
the core, the dashboard and, if it had Domovoi's settings, Ollama; no reboot
is needed. The containers' ceilings stay. On a system that doesn't apply the
limit, Domovoi runs as before and Health says so. On the old cgroup layout
(version 1) systemd applies the limit, but the house can't tell why something
stopped.

`systemctl status domovoi.slice` shows what the house uses now;
`cat /sys/fs/cgroup/domovoi.slice/memory.events` what the kernel has done.

The same drop-ins set `IOAccounting=yes`, so the kernel counts each service's
disk reads and writes (`io.stat`). The Health page's record of a stall reads
them (`domovoi/disk_activity.py`); it limits nothing.

### Container logs

Docker keeps what a container prints in a file under
`/var/lib/docker/containers/`, by default for as long as the container exists
and with no size limit. Domovoi caps it at three files of 10 MB per container:

- the database, the search helper and the chat helper
  (`domovoi/docker-compose.yml`), each room's music player and Friend Houses'
  Tor containers. Its other containers are removed when their job ends, or
  keep no log at all. These use Docker's `json-file` log even where you chose
  another driver for the box (`DOMOVOI_MANAGE_DOCKER_LOGS=0` doesn't change
  that);
- every other container on the box, a plugin's among them, by default: the
  installer and each update add `"log-driver": "json-file"` with
  `"max-size": "10m"`, `"max-file": "3"` to `/etc/docker/daemon.json`
  (`scripts/linux/docker-log-default.py`; the file as it was is kept in
  `/var/lib/domovoi-docker-logs/`). Not when the file already chooses a log
  driver or options, nor when Docker is started with `--log-driver` or
  `--log-opt`. Docker is **not** restarted for it: it takes effect when Docker
  next starts (a reboot), for containers made after that. Your own containers
  on this box that don't say otherwise get it too.
  `DOMOVOI_MANAGE_DOCKER_LOGS=0` in `/etc/default/domovoi-update` leaves
  Docker's settings alone (it does not remove what was added).

A container gets its log settings when it is made. So the first update with
the cap makes these again, and their old log files go with the old
containers (data volumes are kept):

- the database, during the update while Domovoi is stopped, after the backup;
  it is stopped first with up to two minutes to write its checkpoint;
- the search helper, if the internet answer is Yes or Sometimes and
  `DOMOVOI_MANAGE_SEARXNG` isn't 0 (otherwise the next time it is started
  with `docker compose`);
- the chat helper, only if it is running on the image the compose file pins
  and there is no compose override file (otherwise when you next run
  `docker compose --profile chat up -d letta`; on an older image that also
  changes its version, so back up the `domovoi-letta-pgdata` volume first);
- each room's music player, at the core's start or when the room has been
  quiet for a minute (never while it plays);
- Friend Houses' Tor containers, when the core starts them.

A plugin's container that already exists keeps its old, unlimited log until
it is made again (by the plugin, or by removing it and letting the plugin make
it). Uninstalling Domovoi leaves the default in `daemon.json`. To see the
sizes:

```bash
sudo du -sh /var/lib/docker/containers/*/*-json.log
```

The journal has journald's own limit (by default a tenth of the disk, at most
4 GB), and Domovoi's own log files under `~/.domovoi/logs` rotate.

### The file-cache trim

Linux keeps every file it read in memory (the page cache) until a program
needs the room. On a dedicated box that is free speed. Inside the Windows
installer's WSL VM it isn't: the cache holds memory Windows wants back, and
WSL returns it only once the VM is idle, which a house assistant rarely is (a
63 GB VM has been seen holding 51 GB of cache next to 5 GB of programs,
with Windows compressing and paging around it).

So Domovoi trims it. `domovoi-cache-trim.timer` starts
`domovoi-cache-trim.service` every 2 minutes, a oneshot that runs, as
root, `/usr/bin/python3 -I -S
/usr/local/lib/domovoi-cache-trim/cache-trim.py`, a root-owned copy of
[`scripts/linux/cache-trim.py`](../scripts/linux/cache-trim.py)
(standard library only). Each run:

1. reads `/proc/meminfo`: the file cache is `Cached + Buffers - Shmem`
   (Health's figure); what a trim can free is the file LRU
   (`Active(file) + Inactive(file)`) less the file pages programs have
   mapped (`Mapped - Shmem`: an AI model Ollama keeps loaded is in use,
   and the trim leaves it);
2. is **on inside WSL** (the kernel names Microsoft) and **off on a
   dedicated box**, where the cache is harmless;
3. trims when what it can free is over the limit, **max(4 GB, 10% of the
   memory)**, by at least 256 MB: 4 GB on a 32 GB VM, 6.3 GB on a 63 GB
   one. The cache up to the limit stays: a few GB keep what Domovoi reads
   again and again fast (the database, the Python libraries, Whisper's
   model, the song playing);
4. skips while an update or Restart runs (`domovoi-update.service`
   activating), and when it trimmed less than 2 minutes ago;
5. frees **only what is over the limit** where the kernel can: `<bytes>
   swappiness=0` into the root cgroup's `/sys/fs/cgroup/memory.reclaim`
   (cgroup v2), which asks the kernel for file pages rather than pushing
   programs' memory to swap. A kernel that has no such file, or doesn't
   take the `swappiness=` argument (before Linux 6.12: WSL's 6.6 kernel
   refuses it), gets the fallback: `sync` and `1 >
   /proc/sys/vm/drop_caches`, which drops all the clean page cache (never
   dentries and inodes, never what a program holds) and never swaps.
   `swappiness=0` is a preference, not a promise, so swap use is compared
   before and after a reclaim: if it grew by more than 64 MB the status
   file says so and the trim uses the fallback from then on. One log line
   per trim, with the cache before and after and the method
   (`journalctl -u domovoi-cache-trim`); a run with nothing to do logs
   nothing (`LogLevelMax=notice`);
6. writes what it found to `/var/lib/domovoi-cache-trim/status.json`
   (root's, readable by all), which Health's memory row shows: *file cache
   is trimmed automatically above 6.3 GB · last trimmed 3m ago (freed 22
   GB)*, or that it isn't trimmed here.

**Right after a big job** (1.6.0, Memory use): when a library scan, photo
and video understanding, a house backup or restore, an import from a
removable drive or a wake-word training ends, the core touches
`/var/lib/domovoi-cache-trim/request/now` (a folder the service user owns;
the content is ignored) and `domovoi-cache-trim-now.path` starts the same
trim at once instead of within 2 minutes. Same limit, same skips; at most
once a minute from the core.

`provision.sh` (the units step) and every update run install the script
and the three units (the service, the timer and the path unit) and the
request folder, and enable the timer and the path unit whenever they aren't,
so an older install gets them with its next update. There is no
dashboard setting: the defaults are meant to need none.

**For an operator**, `/etc/domovoi/cache-trim.conf` (root's, not writable
by anyone else, or it is ignored):

```ini
# auto (the default): on inside WSL only. on: trim on this box too. off: never.
enabled=auto
# The limit, a whole number of GiB, 1-1024. Default: max(4, 10% of the memory).
limit_gb=8
```

Anything else in the file (another key, a number out of range, a key
twice) makes the trim ignore the whole file and use its defaults; the
status file and the journal say why. To take the trim out entirely, set
`DOMOVOI_MANAGE_CACHE_TRIM=0` in `/etc/default/domovoi-update` and run
`sudo systemctl disable --now domovoi-cache-trim.timer`.

```bash
sudo python3 -I -S /usr/local/lib/domovoi-cache-trim/cache-trim.py --dry-run   # what it would do now
cat /var/lib/domovoi-cache-trim/status.json
journalctl -u domovoi-cache-trim --since today
```

**The size of the box itself** (how much of the PC Domovoi may use) is a
Windows-install setting, through DomovoiHost
([WINDOWS_HOST.md](WINDOWS_HOST.md#how-much-of-this-pc-domovoi-may-use)). A
Linux server has no such ceiling in Domovoi.

### Friend Houses' firewall

Friend Houses (messages and shared lists with friends’ houses, house
to house, with no company server in between) is off until an admin turns it on. When it runs, the core
starts C tor in a container of its own, `domovoi-tor`, on a Docker network
of its own: `domovoi-fh`, subnet `172.31.254.0/24`, bridge interface
`domovoi-fh0`. Tor needs the internet, so that container can't go without
a network. A container on an ordinary Docker bridge, though, can open
connections to the host's own services (the dashboard, the core, Postgres,
Ollama) and to the rest of the home network. A Tor daemon that someone
broke into would then be inside the house. (Friend Houses' other
container, `domovoi-fh-listener`, which reads what other houses send, has
no network at all and needs no firewall.)

**Two houses on one machine share it (1.6.0).** Every other Docker object
a house makes carries its own name and label, but this network is ONE,
shared by every Domovoi house on the machine and unlabelled on purpose: the
firewall below is keyed to its subnet and bridge, so a network per house
would run outside it. Each house's Tor runs in a container of its own
(`domovoi-tor-<suffix>`) with its own keys, so the houses stay isolated
from each other. A house uses the network as it finds it (another house
may have made it; one with another subnet or bridge under the name is
refused), and no house ever removes it: not its container guard, not a
plugin's purge, not `uninstall.sh`. An empty network costs nothing.

So the installer fences that one network off. `domovoi-fh-firewall.service`
runs, as root, `/usr/local/lib/domovoi-fh-firewall/fh-firewall.sh`, a
root-owned copy of [`scripts/linux/fh-firewall.sh`](../scripts/linux/fh-firewall.sh):
`apply` before Docker starts, then `watch`. It adds these and nothing
else:

1. **`INPUT`:** nothing from `domovoi-fh0` reaches the host itself. That
   traffic is the host's own, so Docker's `DOCKER-USER` chain never sees
   it.
2. **`DOCKER-USER` and `FORWARD`:** traffic from `172.31.254.0/24` goes
   to a chain of its own, `DOMOVOI-FH`. That chain drops anything
   addressed to private, shared, link-local, loopback or multicast ranges:
   the home network, other containers, and the Windows or Mac host behind
   a WSL or VM gateway. The jump is in `FORWARD` as well as `DOCKER-USER`,
   so it holds where Docker hooks no `DOCKER-USER` (its nftables backend).
3. **IPv6:** the network has no IPv6, so everything it sends over IPv6
   is dropped, global addresses included. Without `ip6tables` there are
   no IPv6 rules, and the state file says `ipv6=absent`.

Tor relays have public addresses, so the internet still works. `apply`
refills `DOMOVOI-FH` from scratch and inserts each jump only once, so
running it again changes nothing. The unit is `Before=docker.service`,
`PartOf=docker.service` and `WantedBy=docker.service`: the rules go in
before Docker starts (so after a reboot no container Docker brings back is
up without them), and again whenever Docker restarts. Its main process,
`watch`, then checks every minute, puts back anything another tool
flushed, and rewrites `/run/domovoi-fh-firewall/applied` with the time it
last saw every rule in place.

The core reads that file. If it is missing, or more than five minutes
old, Settings → Household → Friend Houses says so plainly and the core
does not start the Tor container (it stops one that is running).

The installer puts the files in place, enables the unit and starts it,
whether or not Friend Houses is ever turned on, so the fence is up before
the network exists. The update unit does the same on an install made
before the fence existed (`reconcile_fh_firewall`, step `fh-firewall`; not
fatal if it fails). This covers every host kind:

- **Native Linux:** as described above.
- **Windows:** the WSL distro runs the same scripts.
- **Mac:** the Lima VM runs the same scripts.

To check it by hand:

```bash
sudo /usr/local/lib/domovoi-fh-firewall/fh-firewall.sh check && echo in place
sudo iptables -S DOMOVOI-FH
```

`DOMOVOI_MANAGE_FH_FIREWALL=0` in `/etc/default/domovoi-update` leaves the
script and unit to you, in the installer and in updates alike. If you use
it, fence the network yourself before turning Friend Houses on, and set
`DOMOVOI_MANAGE_FH_FIREWALL=0` in the core's environment too: without the
state file the core otherwise refuses to start Tor.

### The document worker

Documents people attach, and pages drawn for printing and scans, are files
from anywhere. They are read by short-lived worker processes, and
`domovoi-docworker.socket` runs each one in its own
`domovoi-docworker@` instance, locked down:

* a user systemd makes for the run (`DynamicUser=`), not the service user
  and not in the `docker` group;
* no network at all;
* of the program folder only the code, the venv and one icon, with
  `domovoi/.env` hidden; no home folders, media folders, data, logs, and an
  empty `/run` (so no Docker or other sockets).

The core and the dashboard send the document's bytes over the socket and get
the results back. `provision.sh` installs the two units, and so does the
first update on an older install: there is nothing to do by hand.

Once the units have worked, a document they can't take fails rather than
being read without the lock: it says documents can't be opened right now.
Restart Domovoi from Settings. The restart runs a real job of each kind
again, and if they no longer work it goes back to reading documents as
before and says so on the update card. If only some documents fail and the
restart's check still passes, an update is how a fix arrives. The last
resort, for someone with a terminal, is `DOMOVOI_MANAGE_DOC_SANDBOX=0`
(below) followed by a restart. The marker is
`/etc/domovoi/doc-sandbox.required`.

Where the units can't work (a system whose systemd can't apply the lock),
documents and printing carry on as before, read by the service user with a
minimal environment, and the update card in Settings says so. To see why:

```bash
journalctl -u 'domovoi-docworker*' -n 50
```

A folder of your own media outside `/srv`, `/mnt`, `/media` and the home
folders that everyone on the box can read is not hidden from the worker. It
still has no network to send anything with.

`DOMOVOI_MANAGE_DOC_SANDBOX=0` in `/etc/default/domovoi-update` removes the
units at the next update and keeps them off.

### Internet or not

The internet answer needs nothing from the units. Saving it in Settings →
Privacy → Internet starts or stops the search helper at once, the
[update unit](#updates-from-the-dashboard) keeps it in step after every
update, and under **No** the core sets `HF_HUB_OFFLINE=1` for itself (the
`HF_HUB_OFFLINE` drop-in older versions of this guide suggested is no
longer needed; leaving one in place does no harm). Whisper loads its model
from the local cache first on every answer.

**Ubuntu's own background jobs follow the answer too.** A stock Ubuntu
box goes online by itself on timers that have nothing to do with Domovoi.
Under **No**, [`scripts/linux/os-jobs.sh`](../scripts/linux/os-jobs.sh)
masks them (`systemctl mask`, and stops the timers):

| Unit | What it fetches |
|---|---|
| `apt-daily.timer`, `apt-daily-upgrade.timer`, `unattended-upgrades.service` | package lists and security updates |
| `motd-news.timer` | the login banner's news |
| `ua-timer.timer` | Ubuntu Pro status |
| `apport-autoreport.path`, `apport-autoreport.timer` | crash reports |
| `snapd.snap-repair.timer` | snap repair assertions |

Only units that are installed and not masked already are touched, and
each one it masks is written down in `/var/lib/domovoi-os-jobs/masked`.
The timers are stopped before systemd reloads and every unit it changes
has its failed mark cleared, so `systemctl --failed` stays empty and the
box doesn't report "degraded" over it. `unattended-upgrades.service` is
only the helper that keeps a shutdown from cutting an upgrade short:
masked, it keeps running until the next boot, because stopping it would
stop an upgrade already under way.
Under **Yes, always** or **Sometimes** it unmasks exactly those (a mask you
made yourself stays) and starts the enabled ones again, so they run as
Ubuntu ships them. Not answered yet: left as they are. A unit file of your
own in `/etc/systemd/system` under one of those names is never replaced
(the helper says it left it alone).

When it takes effect: at once when `provision.sh` runs, and otherwise at
the **next healthy restart or update the update unit runs**
([Updates from the dashboard](#updates-from-the-dashboard), step 12):
**Restart Domovoi** after you change the answer in Settings → Privacy → Internet.
Saving the answer alone doesn't change them: the core runs as the service
user, which can't change systemd units. Without the update unit, run it
yourself, from the verified copy (`COPY` as in
[Uninstalling](#uninstalling-and-reinstalling-without-losing-your-rooms)):
`sudo bash "$COPY/scripts/linux/os-jobs.sh" --internet never` (or
`always`, `sometimes`); `--check` and `--dry-run` change
nothing. To manage those timers yourself, put
`DOMOVOI_MANAGE_OS_JOBS=0` in `/etc/default/domovoi-update`: the update
unit and `provision.sh` both leave them alone then.

The helper writes a unit down before it masks it, and crosses it off when
the mask fails, so a run killed half-way never leaves a mask it has not
written down (one written down but not masked is masked by the next
**No** run, or crossed off by the next Yes/Sometimes run).

Taking an update that downloads on a box answered **No** is one restart
longer: switch to **Sometimes**, restart, switch back to **No** and
**restart once more**; the Sometimes restart unmasked the timers, the
last one masks them again.

In the Windows installer's WSL distro the same helper also disables and
masks `wsl-pro.service` and snapd (`snapd.service`, `snapd.socket` and the
other `snapd.*` services and timers) whatever the answer: Domovoi uses
neither. On bare metal it leaves them alone, since your server may use
snaps.

**Pinning the answer in the unit**, so the dashboard can't change it (it
then shows "set in the server's environment"): a drop-in for
`domovoi-core.service` **and** `domovoi-web.service`, with the same value
in both, then `daemon-reload` and restart them:

```bash
for u in domovoi-core domovoi-web; do
  sudo mkdir -p /etc/systemd/system/$u.service.d
  printf '[Service]\nEnvironment=INTERNET_ACCESS=never\n' \
    | sudo tee /etc/systemd/system/$u.service.d/internet.conf
done
```

For the update unit's search-helper step to read the same answer, put
`INTERNET_ACCESS=never` in `/etc/default/domovoi-update` too, or keep the
answer in `domovoi/.env`, which all three read.

**An alternative for the search helper, for Yes and Sometimes only:** if
you'd rather the database unit (re)create the `searxng` container as well,
add it in a drop-in, with the leading `-`:

```bash
sudo mkdir -p /etc/systemd/system/domovoi-db.service.d
printf '[Service]\nExecStart=-/usr/bin/docker compose up -d searxng\n' \
  | sudo tee /etc/systemd/system/domovoi-db.service.d/searxng.conf
```

The `-` lets `domovoi-db` succeed when that line fails, for instance when
the image can't be pulled because the line is down. Without it the failure
fails `domovoi-db`, and the core, which `Requires=` it, doesn't start.

Either way, `sudo systemctl daemon-reload` and a restart of that unit pick
it up.

**Remove that drop-in before you answer No.** It starts the container on
every boot whatever the answer says, and SearXNG fetches its own rule
lists and server lists from the internet each time it starts, before
anyone searches ([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#what-leaves-your-network--and-how-to-turn-each-thing-off)).

---

## Wake-word training

Training a wake word of your own runs on the server, in a container on its
Docker Engine, once an admin turns it on: **Settings → Voice → Wake words → Turn on
wake-word training**. That builds the trainer image (12.4 GB), downloads its
training data (18.1 GB, into the Docker volume `domovoi_oww_cache`) and
switches training on, with no shell and no restart: about 23 GB downloaded,
once, and about 13 minutes on a fast line. Plan for about 32 GB of
disk the first time, then about 0.5 GB per wake word, where Docker keeps its
data (`/var/lib/docker`). The card refuses, saying why, on a box with less
than 24 GB of memory (the standard model tier's line), less free disk than
that plus 5 GB, no running Docker, or the internet answer **No**. How to
train a word, the settings and the licence of what it makes:
[`scripts/wake_word/README.md`](../scripts/wake_word/README.md).

**On a box with an NVIDIA GPU,** Docker needs the NVIDIA Container Toolkit to
hand the GPU to a container. [`scripts/linux/gpu-runtime.sh`](../scripts/linux/gpu-runtime.sh)
sets it up, only where an NVIDIA GPU is visible: in WSL, `/dev/dxg` and
`/usr/lib/wsl/lib/libcuda.so.1` (Windows' driver); on bare metal, the NVIDIA
driver's `nvidia-smi -L` listing a GPU. Installing the driver stays yours:
the script never installs one, and stops before installing anything if apt
would bring a driver, kernel or compute package along. It:

- adds NVIDIA's apt repository,
  `https://nvidia.github.io/libnvidia-container/stable/deb/amd64`
  (`/etc/apt/sources.list.d/nvidia-container-toolkit.sources`), with its key
  checked the way Docker's is: the downloaded key file must hold exactly one
  primary key, with the fingerprint `provision-manifest.conf` pins
  (`C95B321B61E88C1809C4F759DDCAE044F796ECB0`), and only that key is
  exported to `/etc/apt/keyrings/nvidia-container-toolkit.asc`;
- installs `nvidia-container-toolkit`, `nvidia-container-toolkit-base`,
  `libnvidia-container-tools` and `libnvidia-container1`, those not
  installed yet, at the manifest's versions (1.20.1-1), not held: like
  docker-ce, `apt upgrade` moves them later;
- runs `nvidia-ctk runtime configure --runtime=docker` (the
  `/etc/docker/daemon.json` it found is kept in
  `/var/lib/domovoi-gpu-runtime/daemon.json.before`) and restarts Docker
  when that changed the file. If Docker doesn't answer within 60 s, the file
  goes back as it was and Docker is restarted again.

A box already set up is left alone. `provision.sh` runs it as its
`gpu-runtime` step, right after Docker; a helper that fails or refuses
there (a key that isn't the pinned one, apt that would bring a driver,
Docker that won't start with the runtime) is a warning, not the end of the
install: training then runs on the CPU, and the next run or update tries
again. The update unit runs it on every
update and every Restart, while core and web are stopped, so a box installed
before it existed gets it at its next one ([Updates from the
dashboard](#updates-from-the-dashboard), step 7); there it never fails the
run, and under **No** it downloads nothing. A try that failed or refused is
recorded (`/var/lib/domovoi-gpu-runtime/last-failure`: the pins, when, why)
and the update unit doesn't repeat it for a day, so a box where it can't be
set up doesn't run `apt-get update` and restart Docker at every Restart. It
tries at once when the pins change, when `provision.sh` runs (it passes
`--force`), and at the next update or Restart after an admin presses **Turn
on wake-word training** or **Check the GPU and trainer again** on a box
whose card Docker can't use (the core leaves
`~/.domovoi/wake_trainer/gpu-runtime-retry`). A Docker restart stops every
container for a moment: Postgres and the rooms' players come back by
themselves (`restart: unless-stopped`), and the update unit restarts
`domovoi-db` after it. To keep the toolkit in your own hands, put
`DOMOVOI_MANAGE_GPU_RUNTIME=0` in `/etc/default/domovoi-update`; both
scripts leave it alone then. By hand: `sudo bash
/opt/domovoi/scripts/linux/gpu-runtime.sh` (`--check` and `--dry-run`
change nothing, `--detect` only says whether a GPU is visible). A word then
trains in about 20 minutes (26 the first time), on the least busy card, so
generating the synthetic speech stays off the card holding the chat model.
Once training is set up for the GPU, a training whose GPU Docker can't reach
(the toolkit removed, the card gone) fails saying so (the wrapper's exit 75)
instead of running for over an hour on the CPU under a limit sized for the
GPU: Restart, then **Check the GPU and trainer again**, or turn training on
again with the CPU.

**On a CPU-only box** (no NVIDIA GPU) training works, slower: about 75
minutes a word on 8 cores at the defaults (measured; the card scales that
to the box's cores), and the voice pipeline answers more slowly while a word
trains. The dashboard says so, and asks before turning training on and again
before each **Train**. The container is capped so voice keeps working: all
but a quarter of the CPUs (at least two left), a low CPU weight
(`--cpu-shares 128`), 12 GB of memory with no swap, and a lowered priority
inside; the time limit sizes itself to the box (twice the estimate, at
least two hours).

**After an update** that changes `scripts/wake_word/docker`, the update unit
rebuilds the trainer image (step 13), only on a box that built it. Answering
**No** in Settings → Privacy → Internet while that rebuild, or a "Turn on" job's build
or download, is running stops it (the core stops the rebuild unit's `docker
build`, and the job's container), and the core checks again when it starts.

**Stopping and turning off.** A word that is training has a **Stop
training** button: its container is stopped (it removes its copies of the
recordings first) and the word goes back to *recording* with its clips. **Turn
off and free the space** shows what the trainer image and the cache volume
take, then switches training off and removes both, with Docker's build cache;
trained models and recordings stay. By hand, the same:
`docker image rm domovoi-wake-trainer:latest`, `docker volume rm
domovoi_oww_cache`, `docker builder prune`.

---

## Updates from the dashboard

The version panel's **Update Domovoi** fetches, verifies the fetched
tip's signature (see [Signed updates](#signed-updates)), and fast-forwards
to it. Where the update unit below can restart unattended (`restart_mode`
`update` and the sudoers grant), that is one press: the pull, then the
restart through the unit, asked once. Elsewhere it pulls, and **Restart to
apply changes** follows. A press while an update is under way says
**already updating** and follows it. On a Windows install the press also
updates the Windows side:
[WINDOWS_HOST.md](WINDOWS_HOST.md#update-domovoi-both-halves).

A pull can bring new Python dependencies, a new Flyway migration or a
new MPD image, and a bare restart of core and web applies none of them:
`domovoi-db` runs Flyway only when *it* starts, and a migration that never
ran looks like a broken release.

A fourth unit closes that gap. `domovoi-update.service` is a root oneshot
that runs [`scripts/linux/apply-update.sh`](../scripts/linux/apply-update.sh),
never from the checkout itself: its root-owned verifier first copies the
commit HEAD names out of a mirror only root can write, and the update runs
from that copy ([The update verifier](#the-update-verifier)).
On a box that already runs the three units, one command installs it: see
[One-time upgrade for existing installs](#one-time-upgrade-for-existing-installs).
Once it's installed, the panel's **Restart to apply changes** and
**Restart Domovoi** both start it instead of bouncing core and web. One run
at a time: while it runs, however it was started (the dashboard, another
tab, `sudo systemctl start domovoi-update` over ssh), the core refuses
another restart and a pull, and the panel, reloaded or not, shows only a
greyed **Updating…** until the run ends, then what it did. The core asks
systemd whether the unit is running (`systemctl show`, no sudo). Each run
does this:

1. Work out what changed since the last SHA it applied and saw healthy.
   If nothing did, it's a plain restart, which is what **Restart Domovoi**
   is when nothing is waiting: stop web and core, start them, and
   health-check them, usually in a few seconds. No backup, no dependency
   sync, no MPD rebuild, and `domovoi-db` is left alone, unless Postgres
   doesn't answer or its Flyway history is missing a migration the checkout
   ships: then `domovoi-db` is restarted first (compose up plus Flyway).
   While core and web are
   stopped, Docker's GPU runtime is checked as in step 7 (and when that
   restarted Docker, `domovoi-db` is restarted too); a healthy plain
   restart ends with steps 11-13.
   If something did, it's the full update below, whichever button started
   it: code pulled since the panel last read the version, or code loaded
   outside the unit (pulled, then `domovoi-core` restarted by hand, so the
   checkout isn't the SHA the unit last applied). **Restart Domovoi** says
   so before anything happens: its confirm asks for the full update (a
   second confirm, when only the read taken at the press shows it), and
   the card says **Updating…** and waits up to 15 minutes, not seconds.
2. Refuse, touching nothing, if the checkout's `origin` or tracking branch
   is not the pinned upstream (with a branch pin, HEAD must also be on one
   of the pinned branches as last fetched), or if signed updates are enforced and HEAD
   does not verify against the root-owned allowed-signers file (both in
   [Signed updates](#signed-updates); the first check runs before step 1,
   on the plain restart too). Refuse, touching nothing, if tracked files
   have uncommitted changes, or are hidden from `git status` by a
   `skip-worktree` or `assume-unchanged` flag (`git update-index`), whose
   changes it can't see. A rollback could not restore that tree.
   Untracked files are fine. Stop, touching nothing, if the dependencies
   changed but the service user can't write the venv (step 5 would fail,
   and so would its rollback).
3. `pg_dump -Fc` the database through the `domovoi-postgres` container into
   `/var/lib/domovoi-update/backups/`, and `domovoi_test` next to it
   (`pre-<sha>-<time>.test.dump`) when that database exists: plugin
   migrations are applied to both. The newest 5 of each are kept. If either
   backup fails, the update stops there and nothing has been stopped.
4. Stop `domovoi-web` and `domovoi-core`, waiting at most 40 s
   (`DOMOVOI_UPDATE_STOP_TIMEOUT`). A unit still stopping then is
   SIGKILLed; one still up 10 s after that fails the step. The step's
   detail says how long each unit took and how it ended, so a stop that
   needed a kill — systemd's after `TimeoutStopSec`, or this one — shows
   in the version panel instead of hiding in a slow step.
4b. Where the venv runs on Domovoi's own CPython
   ([The Python the venv runs on](#the-python-the-venv-runs-on): Debian 13,
   Ubuntu 24.04 and its derivatives) and the commit's pin manifest names
   another build of it: install that build beside the old one
   (`scripts/linux/python-runtime.sh`, both downloads checked against their
   SHA-256) and move the venv onto it in place (`python -m venv
   --upgrade`), a `python` step. A failure there rolls the update back,
   and a rollback for any reason moves the venv back onto the interpreter
   it ran on (`rollback-python`). Under **No**, a build that is not
   installed yet is not downloaded: the venv stays where it is (the same
   Python version), a `python` `warn` says so, and the update goes on. A
   venv on the system's `python3` (Ubuntu 26.04, the Windows installer's
   distro) is never touched. At the end of a successful update (never
   during one, never after a rollback) the builds no venv needs any more
   are removed, a `python-cleanup` step: kept are the build the venv runs
   on, the one before it (the one this update moved it from, else the
   newest older one) and every build a venv on the box names.
5. If `pyproject.toml`, a `requirements*.lock` or a bundled plugin's lock
   changed: re-sync the venv. A change to `pyproject.toml` that only moves
   `[project]`'s `version` line (every release's bump) is not a dependency
   change: no re-sync, and a box answered **No** still takes the release.
   By default the re-sync is pip's resolver,
   `pip install -e ".[real-clients]"` from the index; when
   the checkout has `requirements-linux-py314.lock`, the step's detail
   says it is there to opt into. With `DOMOVOI_USE_LOCK=1`
   ([The hash-pinned lock](#the-hash-pinned-lock)), and when the venv runs
   the Python the lock was compiled for, it is the three hash-checked
   installs from the lock that [Install](#install) gives, and a package
   whose download doesn't match its hash fails the step, so the update
   rolls back; extras beyond the lock's own (`cuda`, `fastlane`) then go
   through the resolver, and the step's detail says so. Opted in without
   a usable lock, it uses the resolver and the step is a `warn`: the
   version panel shows **lock not applied: <reason>** under the last
   update.
6. If `domovoi/Dockerfile.mpd` or `domovoi/mpd.conf` changed: rebuild
   `domovoi-mpd:latest` exactly as the core does, record the image it
   built in `/var/lib/domovoi-update/mpd-image.json` (root's, 0644: the
   container guard takes exactly that image as Domovoi's own,
   [CONTAINER_GUARD.md](CONTAINER_GUARD.md#the-music-players)), and remove
   the room containers. The core recreates each one at startup from its
   `mpd_rooms` row, with the same data volume, so playlists and queues
   survive.
7. Docker's GPU runtime, where an NVIDIA GPU is visible
   (`scripts/linux/gpu-runtime.sh`, [Wake-word training](#wake-word-training)):
   the NVIDIA Container Toolkit installed when it is missing, and the
   `nvidia` runtime put in `/etc/docker/daemon.json`, restarting Docker
   when that changed. It runs here, with core and web stopped, because a
   Docker restart bounces Postgres and the rooms' players; step 8 restarts
   `domovoi-db` after it. It can't fail the update and is never rolled
   back: a `gpu-runtime` step is recorded only when it changed something
   (`ok`) or failed (`warn`, with the helper's reason). No GPU, or nothing
   to do: nothing is recorded. Under `never` nothing is downloaded. A failed
   try is not repeated for a day ("not retried", nothing recorded), unless
   the pins changed or the dashboard left its retry flag
   (`~/.domovoi/wake_trainer/gpu-runtime-retry`, removed once read).
   `DOMOVOI_MANAGE_GPU_RUNTIME=0` skips it.
8. `systemctl restart domovoi-db`: compose up plus Flyway.
9. Start core and web. Both must answer `/v1/health` (core, :6370) and
   `/api/health` (web, :6369) within 120 s.
   On a healthy plain restart (step 1), the search-helper step below runs
   too; a plain restart that fails its health check is recorded as
   `failed` and changes nothing else (there is nothing to roll back).
10. Every plugin that loaded before the update must still load: none that
   was enabled and not at `load_error` may be at `load_error` now. The core
   never lets a failing plugin take it down, so its health check stays
   green through one, and without this step a plugin the new code breaks
   would drop out of the house under an `ok` update. The script reads each
   plugin's status from the `plugins` table through the `domovoi-postgres`
   container, as it does the migration counts; the core has recorded every
   plugin's load before it first answers `/v1/health`. A plugin that was
   already failing, or that you switched off, doesn't count, and neither
   does one that is new in the update.
11. Keep the search helper (SearXNG) in step with the internet answer,
   read the way the core reads it (`python -m domovoi.egress
   --print-policy`, as the service user): `always` or `sometimes` →
   `docker compose up -d --no-deps searxng` (the first time, that downloads
   the pinned image); `never` → `docker stop domovoi-searxng` if it runs;
   not answered → left as it is. The update is recorded as applied
   (`applied_sha`) before this step, and the start is handed to a
   transient unit of its own (`domovoi-searxng-start`, see
   `journalctl -u domovoi-searxng-start`), so a first download on a slow
   line never holds the update open or turns it into a failure. Without
   systemd (`DOMOVOI_UPDATE_SEARXNG_DETACH=0`) it runs in the foreground,
   bounded by `DOMOVOI_UPDATE_SEARXNG_TIMEOUT` (300 s). This step can't
   fail the update: a failure is recorded as a `warn` step with its
   output, and the result stays `ok`. `DOMOVOI_MANAGE_SEARXNG=0` in
   `/etc/default/domovoi-update` skips it.
12. Keep Ubuntu's own background jobs in step with the same answer
   (`scripts/linux/os-jobs.sh`, [Internet or not](#internet-or-not)):
   `never` masks the updaters, news and crash-report timers, `always` or
   `sometimes` unmasks what an earlier `never` masked, and in the Windows
   installer's WSL distro `wsl-pro` and snapd stay off. This runs after a
   healthy plain restart too, so a changed answer takes effect at the next
   **Restart Domovoi**. It can't fail the update either: an `os-jobs` step
   is recorded only when it changed something (`ok`; what it changed is
   in the journal and in `last-result.json`) or failed (`warn`; Settings →
   System → About & updates shows the reason under the last update, such as "could not
   mask apt-daily.timer"). `DOMOVOI_MANAGE_OS_JOBS=0` skips it.
13. Rebuild the wake-word trainer image when it is out of date. Only where
   it exists (a household turned training on; the name is
   `DOMOVOI_WAKE_TRAINER_IMAGE`, else `WAKE_TRAINER_IMAGE` in
   `domovoi/.env`, else `domovoi-wake-trainer:latest`) and when its
   `org.domovoi.wake-trainer.src` label isn't the git tree id of the
   checkout's `scripts/wake_word/docker` (the core labels it the same way
   when it builds it). `docker build` of that folder, as the service user:
   under systemd in a transient unit (`domovoi-wake-trainer-build`, see
   `journalctl -u domovoi-wake-trainer-build`) the update doesn't wait for,
   since a build takes 3 to 8 minutes; without systemd in the foreground,
   bounded by `DOMOVOI_UPDATE_TRAINER_TIMEOUT` (1800 s). Under `never`
   nothing is built and a `warn` step says the image is out of date. An
   image from a registry (a name whose first part is a host, such as
   `ghcr.io/...`) is left alone. It can't fail the update; a `wake-trainer`
   step is recorded only when it built, started a build or could not. A
   healthy plain restart ends with it too. `DOMOVOI_MANAGE_WAKE_TRAINER=0`
   skips it.

Under `INTERNET_ACCESS=never` (read once, before anything is touched) an
update that would download is refused with status `aborted`, nothing
stopped or changed: one whose Python dependencies changed (pip), whose
`Dockerfile.mpd` changed (docker build pulls the base image and runs apt),
or whose `domovoi/docker-compose.yml` moves an `image:` pin (every image
there is pinned by digest, so `domovoi-db` would pull the new one).
An `mpd.conf`-only change keeps the image and just recreates the rooms.
To take such an update, follow
[INTERNET.md → Updating a box answered No](INTERNET.md#updating-a-box-answered-no).
Steps 7 and 13 never refuse an update: under `never` they download nothing
and say so.

If any of 4-10 fails (step 7 never does), it rolls back:
`git reset --keep` to the previous SHA (never `--hard`), the venv
re-synced and every package put back at its exact pre-update version,
the old MPD image rebuilt, and, if
`flyway_schema_history` or any plugin's migration ledger
(`plugin_<slug>.schema_history`) grew, the pre-update dump restored.
Plugin migrations count because Flyway never sees them: the core applies a
plugin's pending migrations when it starts, so a pull that adds one to a
bundled plugin changes the database in step 9, not step 8. Rolling the code
back without them would leave that plugin's schema ahead of its code, and a
corrected release of the same migration would then be refused as an edited
file. `domovoi_test` gets the same treatment on its own evidence: its dump
is restored if a plugin ledger in it grew. The restore goes into a fresh
database that is then renamed to `domovoi` (or `domovoi_test`); the
replaced one is kept as `domovoi_failed_<timestamp>` (or
`domovoi_test_failed_<timestamp>`) for inspection. It is a full copy of
the database, so only the newest one of each is kept: the next restore
drops older ones (`DOMOVOI_UPDATE_KEEP_FAILED_DBS`, default 1). Drop the
last one by hand (`docker exec domovoi-postgres dropdb -U domovoi
domovoi_failed_<timestamp>`) once it's no longer interesting. The loader switches off a plugin whose import,
`register()` or contract check fails, and a boot skips switched-off
plugins, so every plugin that loaded before the update and that the new
code's load errors switched off is switched back on before the previous SHA
starts (a plugin you switched off yourself stays off). Then it restarts,
health-checks and checks the plugins again, and records the commit it
rolled back as `bad_sha`. If a plugin still won't load on the previous SHA,
the result is `rollback_failed` and names it. The panel stops offering a
pull while upstream still points at that commit, and offers the next one.

Every run writes `/var/lib/domovoi-update/last-result.json` (status,
from/to SHA, each step with its timing, the signature verdict, the error).
It carries the tail of each failed command's output, so it is mode 0640,
group the service user's: the core reads it, other local accounts don't. The dumps in
`backups/` hold everything the database holds, the household token
included; that directory is 0700 and each dump 0600, root only
([SECURITY_PRIVACY.md → Data at rest](SECURITY_PRIVACY.md#data-at-rest)). The version panel shows
it as **last update**, and `GET /v1/admin/version` serves it as
`last_update`. When the core can't use the file, `last_update` is `null`
and `last_update_problem` says why (`unreadable`, `invalid`, ...); the
core's journal has the detail. Everything the script prints goes to the
journal:

```bash
journalctl -u domovoi-update -n 200
```

**`/etc/systemd/system/domovoi-update.service`**:

```ini
[Unit]
Description=Domovoi update (back up, sync, migrate, restart, roll back on failure)
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=DOMOVOI_REPO_DIR=/opt/domovoi
EnvironmentFile=-/etc/default/domovoi-update
RuntimeDirectory=domovoi-update
ExecStartPre=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh prepare
ExecStart=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh run
TimeoutStartSec=30min
```

No `User=`: it runs as root, because it has to stop and start the other
units and read the database dump. It has no `[Install]` section either:
nothing starts it at boot, only the button or you. Nothing in it names a
file of the checkout: `ExecStartPre` makes the verified copy of HEAD in
`/run/domovoi-update/<sha>` (`RuntimeDirectory=`, gone when the run ends)
and `ExecStart` runs that copy's `apply-update.sh` ([The update
verifier](#the-update-verifier)). The script keeps root away from the tree
too: git, pip and the room image's `docker build` run as the service user
through `runuser`, and root's own files live in `/var/lib/domovoi-update`,
which the service user can read but not write.

What that does not bound is upstream. The copy root runs is whatever
commit the pull brought, so a compromise of the repository's `main` (a
stolen token, a merged pull request) would be root on this box at its next
**Restart to apply changes**, with no LAN access or credential needed.
The bound is a signature: see [Signed updates](#signed-updates). Until
you set it up, every pull and every update says so.

### An interrupted update

A git that is killed outright never removes its lock: by a timeout, a
power cut, or `wsl --terminate` when Windows shuts down with Domovoi's
distro running. After that, every git that needs the lock refuses with
"Unable to create '.../.git/index.lock': File exists". A fast-forward cut
off partway also leaves some files already at the new version (a torn
tree), and git won't fast-forward over them. Domovoi cleans up after both
(`domovoi/git_lock.py`, and the same code in `apply-update.sh` and
`provision.sh`):

- **A stale lock goes.** A lock counts as stale when no git process works
  in the checkout (read from `/proc`; a git whose working directory can't
  be read counts as working there) and the lock is more than 60 s old. A
  lock a running git holds is never touched, and neither is a younger
  one. The pull, the update check, every update run and every
  `provision.sh` run look, and the journal names each lock removed. A git
  the core stops for running too long has its own lock removed at once.
- **A torn tree is put back.** Before it fast-forwards, the pull checks
  out from the index again every file that holds, byte for byte, a
  version of itself from the commits being pulled, or the start of one
  (the file git was writing). It also removes a new file of those commits
  that is there untracked with such content. Nothing is lost, because git
  holds every such content. Anything else is a change of your own: git's
  refusal names it, and the pull leaves it alone. `provision.sh` does the
  same against the checkout's upstream. Only after it has found an update
  interrupted, it also copies any other blocking change to
  `/var/lib/domovoi-provision/checkout-kept-<time>/` (root's, 0700:
  numbered files, and a `MANIFEST` naming each one's path) and puts it
  back too. HEAD never moves there: the next pull does that, with the
  update unit's backup and rollback. The path names come from git, which
  the service user can write, so a name with an empty, `.` or `..` part,
  a control character, one in `.git`, or one behind a link is never used.
  Every look at a file and every change runs as the service user. Root
  writes only its own kept directory, under names it makes up. Anything
  that is not a regular file (a directory, an ignored one with your files
  in it included, a link, a FIFO) stays where it is. So does a file that
  can't be copied aside within 60 s or within 64 MB, or once that run's
  copies reach 256 MB. The pull then names what is in its way.
- **One git on the checkout at a time.** The update unit holds
  `/var/lib/domovoi-update/checkout.lock` for its whole run. A pull or a
  channel switch takes the same lock before it moves the checkout, waits
  10 s for it, and otherwise says a restart or update is under way. The
  core's git takes no optional locks (`GIT_OPTIONAL_LOCKS=0`), so the
  Version card's `git status` never holds `index.lock`.

The Version card then says "an earlier update was interrupted; Domovoi
cleaned up and is trying again" rather than git's own text. A lock that
a running git still holds reads "another git command is working in
Domovoi's checkout right now". A box on a build from before this has no
cleanup to pull, so run `provision.sh` again (on Windows: a newer Setup
over the install), or as the service user remove the lock once no git
runs: `sudo -u domovoi rm /opt/domovoi/.git/index.lock`.

### The search helper's folder

**Troubleshooting: Pull says "pull failed: error: unable to unlink old
'domovoi/searxng/settings.yml': Permission denied"** (often after "an
earlier update was interrupted; Domovoi cleaned up and is trying
again").

Older builds' `docker-compose.yml` mounted the checkout's
`domovoi/searxng/` at `/etc/searxng` in the search helper's container,
read-write. The SearXNG image's entrypoint runs as root and, unless
`FORCE_OWNERSHIP` is off, chowns `/etc/searxng` to its own user (uid
977) at every start. The folder then belonged to that uid, so the
service user's fast-forward could not replace `settings.yml` once an
update changed it. git stops on that file after it has already written
the rest of the update into the tree, while HEAD and the index stay where
they were.

The fix, on Linux: **Restart Domovoi** on the dashboard, or
`sudo systemctl start domovoi-update.service`, then **Pull** and
**Restart** again. On a build from before the fix, re-run `provision.sh`
instead (on Windows: a newer Setup over the install, see
[WINDOWS_HOST.md](WINDOWS_HOST.md#when-something-goes-wrong)). On such a
build, don't Restart or reboot before that: the services would start
from the half-written tree, and Flyway would apply its migrations without
the update's backup.

Since the fix:

- The entry is `./searxng:/etc/searxng:ro` with `FORCE_OWNERSHIP:
  "false"`. Nothing in the container can change the folder, and the
  entrypoint only warns that the folder isn't `searxng:searxng`.
  SearXNG only reads `settings.yml`. `DOMOVOI_SEARXNG_SETTINGS_REV` is 3,
  so the next update recreates the container with the new mount.
- The update unit, as root, gives the folder back before any git it runs,
  and again before a rollback's reset. `provision.sh` does the same at
  every run, before it puts a torn tree back, and again after the search
  helper's step. Both use `restore_checkout_owner`. It gives back only
  paths git tracks, and the folders above them, that are owned by neither
  root nor the service user and that the service user can't write. It
  never follows a link or crosses into another file system, and it
  changes each inode through a descriptor it opened, never by name.
  Against an older checkout whose entry still mounts the folder
  read-write, `provision.sh` starts the helper with the read-only entry on
  top. The next update brings the entry itself.
- A pull whose fast-forward fails or is stopped partway puts back what it
  wrote at once, by the torn-tree rule above, so the tree stays HEAD's.
  One that stops on this folder says "the search helper's settings
  folder isn't writable; Restart Domovoi (or run Setup again on Windows)
  fixes it". The core never asks for root.

### The update verifier

[`scripts/linux/update-verifier.sh`](../scripts/linux/update-verifier.sh),
installed root-owned as `/usr/local/lib/domovoi-update/verify-update.sh`,
is the only way root takes code from the checkout. The checkout belongs to
the service user, and so does everything running as that user: the core,
the dashboard, every plugin. Code running there could edit the checkout,
commit or not (an edit hidden from `git status` by `git update-index
--skip-worktree` included), swap a file for a symbolic link, or plant a
`refs/replace`. So root never runs `apply-update.sh`, `os-jobs.sh`,
`gpu-runtime.sh` or the journald drop-in from that tree. Before every run
(`ExecStartPre`):

1. HEAD is fetched into a bare mirror only root can write,
   `/var/lib/domovoi-update/mirror.git`, with `transfer.fsckObjects`: every
   object is checked as it comes in. The other end of the fetch, `git
   upload-pack`, runs as the service user; root reads nothing of the
   checkout itself, not its files, its object store or its config, and its
   git never follows a replacement object or a graft. The first run copies
   the whole history (about 30 MB, ten seconds or so); later ones only
   what's new.
2. While signed updates are enforced, the commit must verify there
   ([Signed updates](#signed-updates)), or the run is `refused` before any
   of it runs, and **last update** says why.
3. `scripts/linux` (the verifier itself, `apply-update.sh`, `os-jobs.sh`,
   `gpu-runtime.sh`, `install-update-unit.sh`, the units and drop-ins, the
   pin manifest; not its tests) and `docs/LINUX_HOST.md` are written out of
   the mirror with `git archive` into `/run/domovoi-update/<sha>`: plain
   files only (a symbolic link or a submodule there refuses the run),
   root's, `0755` directories.

`ExecStart` then runs that copy's `apply-update.sh`, which refuses if HEAD
moved since the copy was made (restart again to apply what is checked out
now) and runs its signature and branch checks in the mirror. Everything
root runs or installs after that (the helpers, the journald drop-in, the
verifier and the unit themselves) is the copy's.

What it bounds and what it doesn't: with signed updates enforced, root
runs only commits you signed, whatever happens to the working tree. Without
them, the copy is simply the commit HEAD names: an uncommitted or hidden
edit changes nothing root runs, but code running as the service user can
still make a commit and move HEAD to it, and that runs as root at the next
Restart. That is what signing is for. And code running as the service user
still runs the core, the dashboard and the plugins it can edit: the
verifier keeps it from root through the update, not from them. (The
service user is also in the `docker` group, which is root-equivalent on
its own; see [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#signed-updates-what-they-bound).)

**Signed releases only, unless the checkout follows `main`.** Unless the
checkout follows exactly `origin/main` (the development channel), `prepare`
also requires that the commit is the one in `applied_sha` (already running:
a restart of a box at unreleased code still works), or one that comes after
it, never before, and that a signed Domovoi release names
([Release channels](#release-channels)): it fetches
`refs/domovoi/release/*` from the checkout into the mirror (by upload-pack
as the service user, bounded like the HEAD fetch), checks the manifest's
signature with `ssh-keygen -Y verify` against the release key written into
the verifier itself, and that the manifest names this very commit. A
channel it can't tell (no upstream at all) counts as not `main`. Without
that the run is refused at a `release` step, before any copy is made:
"This update isn't signed, so Domovoi won't install it." The only move
backwards is `apply-update.sh`'s own rollback inside one run. The verifier
and the unit are replaced only after a healthy run, so an update that
aborts or rolls back keeps the verifier the running code goes with.
`provision.sh` runs the same gate (it is in the shared verified-copy block)
on every re-run of an installed house: a repair, a Mac package upgrade or
`install.sh` run again. A new install stands on its installer's check:
`install.sh` refuses a `stable` tip no signed release names before it runs
`provision.sh`, and the Windows and Mac Setup, themselves signed, pin the
commit they install. The channel is the checkout's upstream as the service
user reads it, the same word the branch pin's check takes: the service
account can choose the `main` channel, which is no new power, since it is
root-equivalent through the `docker` group today. What this bounds is the
repository on GitHub moving `stable` to a commit no release signed.

**Existing installs** need nothing done by hand: the first **Restart to
apply changes** after pulling this runs the old unit's `apply-update.sh`
from the checkout one last time, and that script hands over to the
verifier beside it, which makes the copy and goes on from it; the copy's
`apply-update.sh` then puts the verifier in place and replaces the unit
with the one above (a `update-unit` step in **last update** says so). A
unit someone changed by hand is replaced the same way, after a copy of it
is kept beside it as `domovoi-update.service.bak-<time>` (a name systemd
ignores; the `warn` step says where): put any change of yours back as a
drop-in in `/etc/systemd/system/domovoi-update.service.d/`.

The search helper is started from the copy's `domovoi/docker-compose.yml`
(kept for it as `/var/lib/domovoi-update/searxng-compose.yml`), by `docker
compose` running as the service user, in the foreground or in its
transient unit; the project directory (`domovoi/.env`, `domovoi/searxng`)
is the checkout's, read by that user.

The fetch into the mirror is bounded: `DOMOVOI_VERIFY_FETCH_TIMEOUT`
seconds (default 900) and `DOMOVOI_VERIFY_FETCH_MAX_KB` per file it
writes (default 2097152, 2 GB), in `/etc/default/domovoi-update`; past
either, the run fails at `verify` with nothing changed.

`provision.sh` does the same on every run, re-runs included: right after
its checkout step it makes the verified copy (the same code, carried in
`provision.sh` itself) in `/run/domovoi-provision/<sha>` and reads the pin
manifest, the Ollama pin, the units, the drop-ins and its helpers only from
there; the files it only hashes or reads a line of (the locks, the compose
file) it reads as the service user.

**Root's git never runs in the checkout** (security review round 7,
R7-OPS-1). The checkout's `.git/config` and objects are the service
user's, and a config there (an fsmonitor, a hooks folder, a promisor
remote's upload-pack, a filter) could make a root git run a command. So
`provision.sh` checks HEAD's signature only in root's mirror (the verified
copy's `vx_verify`), and `install-update-unit.sh` runs its signature and
branch pre-flight checks in the verifier's mirror (`/var/lib/domovoi-update/mirror.git`)
with no config from the system or a home folder, hooks and fsmonitor off;
when the mirror doesn't hold HEAD yet, those pre-flight checks run as the
service user instead (they only say whether the unit would refuse; the
verifier checks again, as root, in its mirror, before every run).

**By hand, run root's scripts from a verified copy, never from the
checkout.** The installed verifier makes one (`export`); before the first
install there is none yet, and the checkout's own `update-verifier.sh`
makes it, as trusted as the checkout itself at that moment. Every command
on this page that runs `install-update-unit.sh` or `provision.sh` by hand
takes this form:

```bash
V=/usr/local/lib/domovoi-update/verify-update.sh
sudo test -f "$V" || V=/opt/domovoi/scripts/linux/update-verifier.sh   # before the first install only
COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash "$V" export /run/domovoi-update-install)
sudo bash "$COPY/scripts/linux/install-update-unit.sh" --dry-run
```

Run from inside the checkout on a box that has the verifier,
`install-update-unit.sh` does this itself: it says so, makes the copy with
the installed verifier and runs that copy's installer with the same
options. Only the very first install runs it from the checkout as it is.

**`/etc/default/domovoi-update`** is optional. Every setting defaults to the
layout on this page, so you only need the file to change one:

```bash
# Service user. Default: User= of domovoi-core.service, else the owner of the checkout.
# DOMOVOI_USER=domovoi
# The checkout. The unit sets it (Environment=); if set here too, it must name the same one.
# DOMOVOI_REPO_DIR=/opt/domovoi
# Default: the venv domovoi-core.service's ExecStart runs from, else <checkout>/.venv.
# DOMOVOI_VENV=/opt/domovoi/.venv
# Extras for the venv re-sync. The lock covers real-clients and voice-profile; any other
# (an NVIDIA host's cuda, fastlane) is resolved from the index after it, without hash checks.
# DOMOVOI_PIP_EXTRAS=real-clients,voice-profile
# 1: the re-sync installs from the hash-pinned lock. Default: off, pip's resolver.
# Re-seed the lock from this box's pip freeze first (The hash-pinned lock, below).
# provision.sh sets it to 1 on the boxes it installs (they were installed from the lock).
# DOMOVOI_USE_LOCK=1
# The hash-pinned lock the re-sync installs from, relative to the checkout. Empty: never use one.
# DOMOVOI_DEPS_LOCK=requirements-linux-py314.lock
# PyTorch's CPU index: nothing 1.3.0 installs uses it; a rollback to an older release
# restores that release's CPU torch from it. Empty: never ask it.
# DOMOVOI_TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
# DOMOVOI_UPDATE_DIR=/var/lib/domovoi-update
# DOMOVOI_UPDATE_KEEP_BACKUPS=5
# Replaced databases (<db>_failed_<time>) a rollback keeps for inspection, newest first.
# DOMOVOI_UPDATE_KEEP_FAILED_DBS=1
# 0 lets an update go ahead when the pre-update backup fails (then no restore is possible).
# DOMOVOI_UPDATE_REQUIRE_BACKUP=1
# DOMOVOI_UPDATE_HEALTH_TIMEOUT=120
# How long the stop step waits for web and core before SIGKILLing what is still stopping.
# DOMOVOI_UPDATE_STOP_TIMEOUT=40
# DOMOVOI_CORE_HEALTH_URL=http://127.0.0.1:6370/v1/health
# DOMOVOI_WEB_HEALTH_URL=http://127.0.0.1:6369/api/health
# DOMOVOI_PG_CONTAINER=domovoi-postgres
# DOMOVOI_PG_USER=domovoi
# Its <db>_test twin is backed up and restored with it whenever that exists.
# DOMOVOI_PG_DB=domovoi
# Where the core records the pre-pull SHA (its UPDATE_STATE_DIR). Default: ~<service user>/.domovoi/update
# DOMOVOI_CORE_STATE_DIR=/home/domovoi/.domovoi/update
# Default: MPD_IMAGE_TAG / MPD_CONTAINER_PREFIX from domovoi/.env, else these.
# DOMOVOI_MPD_IMAGE_TAG=domovoi-mpd:latest
# DOMOVOI_MPD_CONTAINER_PREFIX=domovoi-mpd-
# Signed updates (below). Enforcement is this file's presence; the core reads the path from here too.
# DOMOVOI_ALLOWED_SIGNERS=/etc/domovoi/allowed_signers
# A retired key's revocation file (ssh-keygen -Y verify -r). Default: none.
# DOMOVOI_REVOKED_SIGNERS=/etc/domovoi/revoked_signers
# The upstream the checkout must follow; a checkout on another remote or branch is refused. Default: not pinned.
# DOMOVOI_UPSTREAM_URL=https://github.com/coders-farm-official/domovoi
# One branch, or several separated by spaces or commas. provision.sh writes the two release channels:
# DOMOVOI_UPSTREAM_BRANCH="stable main"
# The core reads this file as the service user (the pin, the signers path): keep it readable (0644).
# 0: leave Ubuntu's background jobs alone (step 12, Internet or not). Default: they follow the answer.
# DOMOVOI_MANAGE_OS_JOBS=1
# 0: leave Docker's GPU runtime (the NVIDIA Container Toolkit) alone (step 7, Wake-word training).
# provision.sh reads it too. Default: set up where an NVIDIA GPU is visible.
# DOMOVOI_MANAGE_GPU_RUNTIME=1
# 0: never rebuild the wake-word trainer image (step 13). Default: rebuilt when scripts/wake_word/docker changed.
# DOMOVOI_MANAGE_WAKE_TRAINER=1
# The trainer image's name. Default: WAKE_TRAINER_IMAGE from domovoi/.env, else this.
# DOMOVOI_WAKE_TRAINER_IMAGE=domovoi-wake-trainer:latest
# Its rebuild in a transient unit: auto (when systemd runs the box), 1, or 0 (in the foreground, bounded below).
# DOMOVOI_UPDATE_TRAINER_DETACH=auto
# DOMOVOI_UPDATE_TRAINER_TIMEOUT=1800
# 0: leave the journal where it is (The loop watchdog). Default: kept on disk (journald's own size limits).
# DOMOVOI_MANAGE_JOURNAL=1
# 0: leave Docker's daemon.json alone (Container logs). Default: containers get a capped log by default.
# DOMOVOI_MANAGE_DOCKER_LOGS=1
# 0: leave the file-cache trim's script and units alone (The file-cache trim). Default: installed, the timer enabled.
# DOMOVOI_MANAGE_CACHE_TRIM=1
# The update verifier's fetch into root's mirror (The update verifier): seconds, and KB a file.
# DOMOVOI_VERIFY_FETCH_TIMEOUT=900
# DOMOVOI_VERIFY_FETCH_MAX_KB=2097152
```

**The sudoers grant.** The button needs one more single-command rule,
alongside (not instead of) the restart rule in [Restart from the dashboard](#3-restart-from-the-dashboard-needs-one-sudoers-line):

```bash
sudo visudo -f /etc/sudoers.d/domovoi-update
```

```
domovoi ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start domovoi-update.service
```

Check it as the service user, without starting anything:

```bash
sudo -u domovoi sudo -n -l /usr/bin/systemctl --no-block start domovoi-update.service
```

How the core decides which restart to run: it looks for
`domovoi-update.service` in the systemd unit directories (a plain file
check, no sudo). Found, the button starts the unit, and only if the rule
above exists. Without that rule the panel says so and shows the manual
command; it does not fall back to a plain bounce, which would skip the
migrations. Not found, the button bounces core and web.
`systemctl mask domovoi-update.service` switches back to the plain bounce.

### Release channels

One tag per release, `v` + Domovoi's own version (`v1.0.0`, `v1.0.1`,
`v1.1.0-rc1`; the server and the Windows Setup share it, the Android app
keeps its own: [android/README.md, "Publishing a release"](../android/README.md#publishing-a-release-the-app-every-domovoi-server-hands-out)),
and two branches a box can follow for updates:

| Channel | What it holds | Who follows it |
|---|---|---|
| `stable` | The latest release's commit, nothing else. It only ever fast-forwards, once a release is complete (`git push origin "v1.0.1^{commit}:refs/heads/stable"`), and never gets a release candidate. **Signed releases only**: an update installs a commit only when a signed release names it (below). | New installs: `provision.sh`'s default, and a release build of the Windows installer. |
| `main` | Every change, as it lands, **unsigned**. Release candidates are tags on it. In Settings this is the **Development channel (unsigned)** switch, off by default. | Whoever tests Domovoi for Coders Farm. Boxes installed before the channels follow it until someone switches them. |

**Stable = signed releases only** (from 1.5.0, owner decision 2026-11-30).
On `stable`, **Check for updates** and **Update Domovoi** take only a commit
that a signed release names: the release's `DomovoiSetup.manifest.json`,
signed with Domovoi's release key (the key `install.sh`, the update
notice, the offline kit and the Windows and Mac updaters pin), must name
the very commit `stable` points at. The core checks it before the tree
moves (`git_version.pull`), and root checks it again before anything of the
commit runs ([The update verifier](#the-update-verifier)): the pull leaves
the manifest and its signature in the checkout as two refs
(`refs/domovoi/release/manifest`, `refs/domovoi/release/manifest-sig`), the
verifier fetches them into its own mirror with HEAD and checks the
signature itself, with the key in its own root-owned copy. No signed
manifest, a bad signature, or a manifest that names another commit: the
update is refused, nothing changes, and the card says **This update isn't
signed, so Domovoi won't install it.** (The kit update leaves the kit's
signed manifest the same way.) A box on `stable` at code no signed release
holds yet (switched from `main`, or past the latest release) stays as it
is: it restarts as before (root lets the commit it last applied run again),
and the card offers to wait for the next signed release or to turn on
development updates. It is never moved back without an explicit choice.
The rule fails closed: only a checkout that follows exactly `origin/main`
updates unsigned; any other branch, and one whose channel can't be told,
takes signed releases only. Turning development updates off while a pulled
update waits for its restart is refused ("restart first"), so a house is
never left between the two. "Waits for its restart" means the update
service has not applied it yet (its `applied_sha`), even if the core
already runs it after a reboot. Root checks the signature with `ssh-keygen`
(`openssh-client`, which `provision.sh` installs). Without it, every
update on `stable` is refused with "ssh-keygen is missing on this server",
not as unsigned.

**What protects a house on `main`:** only TLS to GitHub. Nothing checks a
release signature there. Whoever can change `main` on GitHub can run code
as root on that house at its next update.

**The development channel** (`main`): turned on in Settings → Updates with
**Development channel (unsigned)**, beside the warning "Development updates
aren't signed. Use them only if you test Domovoi for Coders Farm." On it,
the tip of `main` updates as it always has, with no release signature (the
SSH commit signatures of [Signed updates](#signed-updates) still apply
where they are set up). A house that already followed `main` when 1.5.0
arrived keeps following it, so the switch reads as on, and the Version card
shows once: "Your house follows development updates, which aren't signed.
You can switch to signed releases in Settings → Updates." (until an admin
presses **Got it**; `git config domovoi.devChannelNotice`). Nothing about
such a house's updates changes.

The channel is the branch the checkout tracks, so the check, **Update
Domovoi**, the rolled-back `bad_sha` and the update unit's pin all follow
it. Settings → System → About & updates shows:

- the release label of the code that runs: `1.0.0` on a release, `1.0.0 +
  14 (abc1234)` past one (`git describe --tags --match "v[0-9]*"`);
- **updates**: the channel, and for an admin the **Development channel
  (unsigned)** switch with its warning;
- **Check for updates by itself** (ticked by default, an admin's): with the
  internet answer **Yes**, the server checks once a day and at start, and a
  newer **signed** release shows on Home and here with its three
  highlights. Never under Sometimes or No. On `main`, new commits never
  make a notice; the card says how many changes the box is past the latest
  release instead;
- after **Check for updates**, on `stable`: "Domovoi 1.0.1 is available",
  "the latest release", "This update isn't signed, so Domovoi won't
  install it." (nothing to press), or, on a box that runs code newer than
  the latest release (switched from `main`), that it stays as it is until
  the next signed release that includes it, with **Turn on development
  updates**; on `main`: how many commits behind, and how far past the
  latest release it is. Highlights come from the signed release's own
  commit; only on the development channel, when that file has none, from
  `main`'s copy, and then they are labelled as from the development
  channel, unsigned.

**Switching** (an admin, security tier: `POST /api/config/version/channel`)
makes the local branch of that name at the commit the box already runs and
tracks `origin/<channel>`. It never moves HEAD or a file, so it needs no
restart and leaves the update unit's `applied_sha` and `bad_sha` as they
were; the next check says what is new there, and pulling stays its own
step. `main` → `stable` never takes a box backwards: past the latest
release, it waits for the next one. `stable` → `main` is a fast-forward
away. A switch is refused, changing nothing, while an update runs, under
**No** (it fetches), for a channel the update unit's pin doesn't allow, for
a box whose code is on neither branch's line, and when the repository has
no `stable` branch. Nothing switches by itself. An install that asks for
`stable` when there is no `stable` branch is refused; it never follows
`main` instead. (Installs from before 1.5.0 that took `main` this way
remember what was asked for, `git config domovoi.intendedChannel stable`,
and the Version card says so.)

The branches are fetched first, then the tags on their own (never
forced). A published tag never moves; if one upstream ever did, git keeps
this box's copy ("would clobber existing tag"), and the card shows a
warning that a version label may be off. The check, the pull and the
switch go on: one moved tag never stops a box from updating.

To follow a channel by hand, on a box without the dashboard:

```bash
sudo -u domovoi git -C /opt/domovoi fetch --tags origin
sudo -u domovoi git -C /opt/domovoi checkout -B stable          # at HEAD: nothing moves
sudo -u domovoi git -C /opt/domovoi branch --set-upstream-to origin/stable stable
```

### The hash-pinned lock

The update unit can re-sync the venv from `requirements-linux-py314.lock`
instead of pip's resolver, so that a substituted or tampered download
fails the update and it rolls back. That is opt-in: until
`/etc/default/domovoi-update` sets `DOMOVOI_USE_LOCK=1`, the re-sync
resolves from the index, and its step says the lock is there. The reason is the first locked re-sync:
it moves every package to the lock's version, and the lock in the
repository is seeded from the test suite's set, not from what your box
runs (faster-whisper and the rest of the speech stack are the
newest that resolved).

**A box `provision.sh` installed is opted in already.** It was installed
from the lock (the installs under [By hand](#by-hand)), so its venv
holds the lock's versions and there is nothing to re-seed: the script
writes `DOMOVOI_USE_LOCK=1` into `/etc/default/domovoi-update` (a file
that already sets `DOMOVOI_USE_LOCK`, to anything, is left as it is, with
a warning when that is not `1`), and its updates install the way it was
installed. Set it to `0` to go back to the resolver. A box set up by hand
from the resolver keeps the default, off, until you opt it in.

The locked re-sync installs the build tools the way the manual install
does: the lock's own entries for `setuptools`, `wheel` and what they need
in the lock (found through its `# via` lines; today `packaging`), with
their hashes, as a requirements file (`pip install --require-hashes -r`).
Not `pip install --require-hashes -c <lock> setuptools wheel`: the pip in
Ubuntu 26.04's venv (25.1) takes no hashes from a constraints file and
refuses that.

To opt in a box you installed by hand from the resolver, re-seed the lock
from it first:

1. On the box, write down what its venv runs:

   ```bash
   sudo -u domovoi /opt/domovoi/.venv/bin/python -m pip freeze --exclude-editable >domovoi-freeze.txt
   ```

2. On a machine with Docker, in a checkout of the same commit, compile
   the lock from that freeze, check it, and commit it. Every version that
   still satisfies `pyproject.toml` is kept, so the first locked re-sync
   moves only what the floors require:

   ```bash
   DOMOVOI_LOCK_SEED=domovoi-freeze.txt bash scripts/linux/compile-linux-lock.sh
   USE_STUBS=true PYTHONPATH=. python -m pytest domovoi/tests/test_ops_linux_lock.py
   ```

   Where the freeze and `requirements.lock` disagree on a package both
   carry, decide which wins (the suite's tested version is the safer
   default); the seed is one file, so merge the two first if you want
   some of each.

3. Pull that commit to the box, opt in, and let the installer's
   pre-flight say what an update will do:

   ```bash
   echo 'DOMOVOI_USE_LOCK=1' | sudo tee -a /etc/default/domovoi-update
   V=/usr/local/lib/domovoi-update/verify-update.sh
   sudo test -f "$V" || V=/opt/domovoi/scripts/linux/update-verifier.sh   # before the first install only
   COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash "$V" export /run/domovoi-update-install)
   sudo bash "$COPY/scripts/linux/install-update-unit.sh" --dry-run
   ```

   It reports `dependency lock: on` when an update would install from
   the lock, and warns when it could not (no lock in the checkout, or a
   lock for another Python than the venv's). Without the setting it
   reports `dependency lock: off`.

From then on an update that changes `pyproject.toml` or a lock installs
from the lock, every package hash-checked ([step 5](#updates-from-the-dashboard)).
A package that does not match its hash fails the update, and it rolls
back. If a later update can't use the lock at all (the venv moved to a
newer Python, the lock was renamed, `DOMOVOI_DEPS_LOCK` was emptied), it
does not stop: it resolves from the index, but its `sync-deps`
step is a `warn`, the journal says WARNING, and Settings → System → About & updates shows
**lock not applied: <reason>** under the last update until the next run.
Re-seed and commit a lock for the new Python to go back to hash-checked
installs. A lock change is a dependency change, so under the **No**
internet answer that update is refused like any other. Remove the line
(or set it to `0`) to go back to the resolver.

Turning `dev` out of the default extras stops a re-sync adding the test
runner; it does not remove what an older install already has. Of the
`dev` extra (`pyproject.toml`, `[project.optional-dependencies]`) only
pytest and pytest-asyncio are not also production dependencies. On a box
that does not run the test suite, take them out once while you re-seed
(after step 1's freeze, so the freeze still names what the box ran):

```bash
sudo -u domovoi /opt/domovoi/.venv/bin/python -m pip uninstall -y pytest pytest-asyncio
```

### Signed updates

What bounds an update is a signature. Without one, a compromise of the
repository's `main` on GitHub (a stolen token, a compromised laptop, a
merged pull request that edits `scripts/linux/apply-update.sh`,
`domovoi/Dockerfile.mpd` or `pyproject.toml`) is root on every Linux
install at its next **Restart to apply changes**: the update unit runs the
pulled commit's own scripts as root, and the attacker needs no LAN access
and no credential to get there. Signing closes that. Every commit on
`main` carries an SSH signature by one of your keys, the box holds the
list of those keys in a file only root can write, and nothing of a commit
that does not verify runs as root ([The update verifier](#the-update-verifier)
makes sure root never runs the working tree instead).

**Enforcement is the file.** While `/etc/domovoi/allowed_signers` exists,
both halves of the pipeline check against it and refuse otherwise. While it
doesn't, both go on and say so, loudly: the core's log on every pull, the
update's journal and a `warn` step in **last update** on every run, and an
**unsigned** badge beside the version in Settings. So an install that
hasn't set signing up keeps updating, and removing the file turns
enforcement off again. Two checks, in this order:

- **Before the pull** (`POST /v1/admin/version/pull`; the core, as the
  service user): `git fetch`, then `git verify-commit` on the fetched tip,
  then `git merge --ff-only` to that exact SHA. A tip that does not verify
  is refused with `pulled: false` and the tree never moves. This is the
  gate for the dashboard path: the code doing the checking is the code
  already loaded, which the pull cannot change.
- **Before anything runs as root** (the update verifier, every run, the
  plain restart as much as the full update): root fetches HEAD into its own
  mirror and runs `git verify-commit` there itself, not through `runuser`
  and not taking the core's word for it, with the signers file and every
  program git could be told to run pinned on the command line, and no
  replacement object or graft followed. A HEAD that does not verify is
  `refused`: root runs nothing of it and stops nothing, and the result
  says what to do. Root doesn't touch the checkout either, so a refusal
  leaves its files wherever the pull put them (next paragraph). The signers file must be a plain file owned by root that
  no one else can write, or it is refused as well. The copy's
  `apply-update.sh` checks again, in the same mirror, and records the
  verdict as the `signature` step.

So a tree moved to an unverified commit by a pull that skipped the core
(`git pull` by hand as the service user) is refused at the next Restart
too, before root runs anything of it. That does not stop the core and the
dashboard: they run from the checkout as the service user, so their next
start, a reboot or a crash as much as a Restart, runs whatever its files
are. When the refused HEAD is not the commit root last installed (its
`applied_sha`), the refusal says so in **last update** and gives the
command that moves the files back, `sudo -u domovoi git -C /opt/domovoi
reset --keep <the commit last installed>`; run it before anything
restarts. When HEAD is that commit, the refusal says nothing was changed.
When root has no record of the commit last installed, it says only that
(`git reflog` as `domovoi` shows the checkout's recent moves) and gives no
command. A server whose update verifier predates this keeps the old
wording ("nothing was changed") for the refusals that verifier makes until
an update with it has been installed. Never pull by hand with a bare `git
pull`: pull through the dashboard (**Update Domovoi**), which with signed
updates enforced checks the fetched commit's signature, and on `stable`
also that a signed release names it, before it moves anything (on `main`
without an allowed-signers file it checks nothing a plain pull doesn't).
By hand, use the same signature check git offers, so the pull itself is
refused instead (it does not check the signed release: on `stable`, prefer
the dashboard):

```bash
sudo -u domovoi git -C /opt/domovoi -c gpg.ssh.allowedSignersFile=/etc/domovoi/allowed_signers pull --ff-only --verify-signatures
```

(After a pull by hand, run `env_bootstrap --repair` before you restart
anything yourself; see [Helper-container secrets](#more-linux-notes).)

**Putting the files back after a refusal (1.6.0).** A refused update runs
nothing from the checkout, but it leaves the checkout where it found it:
at the commit that was refused, which was never installed. The core runs
its Python from the checkout, so a restart that doesn't go through the
update unit (a reboot, systemd starting a core that ended) would run that
code. So while the update unit's last result is `refused` and the
checkout's HEAD is not the commit it last applied (`applied_sha` in
`/var/lib/domovoi-update`), Settings → About & updates says so ("The
program files on this computer are at a version that wasn't installed
…") and Settings → System → Health's **last update** row says "not
applied". An admin can press **Put the files back**; after a confirmation
the core moves the checkout back to the installed commit with
`git reset --keep`, as the service user (`POST
/v1/admin/version/put-back`). Nothing else moves: a refused run changed no
dependency, database or image, so the checkout is all there is to put
back. Nothing restarts; when the core was already running the files that
weren't installed, the card then offers the restart, which is the update
unit's plain restart (HEAD is the commit it last applied). The put-back is
refused, changing nothing, while tracked files have local changes (Domovoi
never throws them away; keep or undo them first), while a restart or
update is under way, when the files moved since the card read them, and
when the checkout doesn't hold the installed commit. It never happens by
itself: Domovoi never moves the code back without your say. The same card
does it on a Windows or Mac install, whose Linux side is the same
checkout and update unit.

With signing enforced and the verifier in the unit, that bound holds
against code running as the service user too, as far as the update goes:
whatever it does to the working tree, root runs only signed commits. It
still runs the core, the dashboard and the plugins it can edit, and the
service user is in the `docker` group, which is root-equivalent on its own
([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#signed-updates-what-they-bound)).

**Set it up.** On the machine you commit from (once per machine):

```bash
ssh-keygen -t ed25519 -C "domovoi commit signing" -f ~/.ssh/domovoi_signing
git config --global gpg.format ssh
git config --global user.signingkey ~/.ssh/domovoi_signing.pub
git config --global commit.gpgsign true
git config --global tag.gpgsign true
```

Every commit you make from then on is signed, merges included. **Merges
made by tools must be signed too.** A merge an agent, a script or GitHub's
merge button makes with an identity that doesn't sign is unsigned, and the
box refuses it (the signature is on the tip; a signed tip vouches for
everything under it, so signed merge commits of unsigned work are fine).
Merge locally with the configuration above in force, or sign a merge after
the fact with `git commit --amend -S --no-edit`, and turn on GitHub's
**Require signed commits** branch protection on `main` so an unsigned
commit can't land there in the first place. `git log --show-signature -1`
checks any commit. Only SSH signatures are checked on the box: an
OpenPGP-signed commit reads as unverified there (no keyring).

On the box, install the allowed-signers file: one line per key, a
principal (any name; it's what the version panel shows as the signer),
the `git` namespace, then the public key as its `.pub` file has it. The
first command, on the machine you commit from, prints the line; the rest,
as your admin user on the box, put it in place owned by root:

```bash
printf 'alex namespaces="git" %s\n' "$(cut -d' ' -f1,2 ~/.ssh/domovoi_signing.pub)"

sudo install -d -m 0755 -o root -g root /etc/domovoi
echo 'alex namespaces="git" ssh-ed25519 AAAA...' | sudo tee /etc/domovoi/allowed_signers >/dev/null
sudo chmod 0644 /etc/domovoi/allowed_signers
```

Then check that HEAD verifies the way the unit will, before the next
update has to: the verifier itself, which makes a copy and changes nothing
else, then the installer's pre-flight from that copy:

```bash
V=/usr/local/lib/domovoi-update/verify-update.sh
sudo test -f "$V" || V=/opt/domovoi/scripts/linux/update-verifier.sh   # before the first install only
COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash "$V" export /run/domovoi-update-install)
sudo bash "$COPY/scripts/linux/install-update-unit.sh" --dry-run
```

The `export` says `HEAD is signed by alex (SHA256:...), listed in /etc/domovoi/allowed_signers`
(or `refused:` and why) and prints the copy's directory.
The installer's pre-flight reports `signed updates enforced: HEAD ... is signed by alex`,
or stops, changing nothing, if HEAD would be refused. If the checkout is
still on a commit from before you started signing, pull a signed one first
(**Update Domovoi** verifies it), then restart. Several people can sign:
one line each. A key is retired by removing its line; to retire it while
its old commits stay verifiable, list it in a revocation file instead
(`ssh-keygen -Y verify -r`) and set `DOMOVOI_REVOKED_SIGNERS`.

**Pin the upstream** as well, so a checkout pointed at another remote or
branch is refused before it is even verified. In
`/etc/default/domovoi-update`:

```bash
DOMOVOI_UPSTREAM_URL=https://github.com/coders-farm-official/domovoi
DOMOVOI_UPSTREAM_BRANCH=main
```

`origin` must have that URL (a trailing `.git` or `/` doesn't matter) and
HEAD must track `origin/main`, or the run is `refused` with an `upstream`
step saying which. `DOMOVOI_UPSTREAM_BRANCH` may name several branches,
separated by spaces or commas: `provision.sh` writes `"stable main"`, the
two [release channels](#release-channels), so the dashboard's channel
switch works and any other branch is refused. With a branch pin, root also
checks that HEAD itself is on one of the pinned branches as this box last
fetched them (the tracking branch is the service user's config), on the
plain restart too, and the core's check and pull compare with, and merge,
`refs/remotes/origin/<branch>` by name rather than the checkout's `@{u}`.
If a pinned branch was rewritten upstream past this box's HEAD, the commit
the box last applied still restarts (with an `upstream` warning on the
Version card); an update to anything else is refused until the branch
holds it again. The pin catches mistakes, not an adversary: those refs
live in the service user's own `.git`, which that account can rewrite, so
only [signed updates](#signed-updates) bound what root runs. Root's git
calls (here, in `provision.sh` and in the installer) ignore `refs/replace`
and grafts (`GIT_NO_REPLACE_OBJECTS=1`, `GIT_GRAFT_FILE=/dev/null`), so a
signature check always sees the commit HEAD names.
Until signed updates are switched on, the pin catches a mistake (a
checkout pointed at the wrong branch), not code on the box: the branches
it checks HEAD against are the ones the checkout last fetched, copied into
root's mirror from the checkout, and the service user can rewrite those.
With signing enforced it is the signature that bounds what runs. What
signing doesn't block yet: moving HEAD back to an older commit that was
signed too.
Keep the file readable by the service user (`0644`; it holds no secrets):
the core reads the pin and the signers path from it, and while it can't,
the dashboard offers no channel switch and says why. All four settings are optional and read from that
root-owned file: `DOMOVOI_ALLOWED_SIGNERS` (default
`/etc/domovoi/allowed_signers`; the core reads the path from the same file,
so the two halves always look at one file), `DOMOVOI_REVOKED_SIGNERS`,
`DOMOVOI_UPSTREAM_URL`, `DOMOVOI_UPSTREAM_BRANCH`.

**What you see.** `GET /v1/admin/version` carries `signature: {status,
signer, key, enforced, allowed_signers, detail}`: `status` is `verified`,
`unsigned`, `unverified` (signed, but not by a listed key, or no file to
check against) or `unknown`; `signer` and `key` name a verified
signature's principal and fingerprint. The Settings → System → About & updates card shows
it as a badge beside the version: **signed**, **unsigned** or **signature
not verified**, red when enforcement would refuse an update and amber when
signing just isn't set up. `POST /v1/admin/version/pull` answers with the
same `signature` object, and a refusal as `pulled: false` with the reason
in `error`. Every update result carries it as `signature` too, plus a
`signature` step (`ok`, `warn` while not enforced, `refused`) and, when
pinned, an `upstream` step; a refused run has status `refused`, like a
dirty tree.

### One-time upgrade for existing installs

For a box already running the three units above, such as one set up by hand
before the install script existed. One command sets it up. Over SSH, as
your admin user:

1. Pull, but don't press Restart yet. Use **Update Domovoi** in the
   dashboard: with signed updates enforced it checks the fetched
   commit's signature (on `stable`, also the signed release) before it
   moves anything. By hand, only with the checking pull from
   [Signed updates](#signed-updates) (it needs the allowed-signers file,
   and checks the signature, not the signed release; without the file,
   use the dashboard), never a bare `git pull`:

   ```bash
   sudo -u domovoi git -C /opt/domovoi -c gpg.ssh.allowedSignersFile=/etc/domovoi/allowed_signers pull --ff-only --verify-signatures
   ```

   The pull brings the installer. The core keeps running the old code until
   something restarts it, and that old SHA is the one the installer records
   as the rollback baseline.

2. Run the installer, from a verified copy of the checkout
   ([The update verifier](#the-update-verifier)). `--dry-run` says what it
   would do and changes nothing (the copy and the mirror it comes from are
   root's own cache); `--apply` goes on to run the update once, the way the
   button will:

   ```bash
   V=/usr/local/lib/domovoi-update/verify-update.sh
   sudo test -f "$V" || V=/opt/domovoi/scripts/linux/update-verifier.sh   # before the first install only
   COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash "$V" export /run/domovoi-update-install)
   sudo bash "$COPY/scripts/linux/install-update-unit.sh" --dry-run
   sudo bash "$COPY/scripts/linux/install-update-unit.sh" --apply
   ```

It does what the manual steps below do, after checking that the box can
take them:

- **Checks first, and changes nothing while it does.** systemd is running;
  `domovoi-db`, `domovoi-core` and `domovoi-web` are installed; git works
  in the checkout as the service user; `docker compose` works for that
  user; only root can write `/var/lib/domovoi-update` (or whatever
  `DOMOVOI_UPDATE_DIR` names), the directories above it and
  `/etc/default/domovoi-update`. With the allowed-signers file in place,
  HEAD verifies against it as root the way every update run will, and the
  pinned upstream (if any) is the checkout's; otherwise it stops rather
  than leave a unit that refuses every run ([Signed updates](#signed-updates)).
  If one of these fails it stops and says why. Three things only warn: a
  venv the service user doesn't wholly own (it prints the `chown` that
  fixes it, and `--fix-ownership` runs it, last, and only on a directory
  with a `pyvenv.cfg`), the voice's runtime (`onnxruntime` missing or older
  than 1.28, or `piper-tts` still in the venv), and signed updates not set
  up yet. It also says whether an update re-syncs the venv
  from the hash-pinned lock (`dependency lock: on`) or through pip's
  resolver (`off`, the default; [The hash-pinned lock](#the-hash-pinned-lock)),
  and warns when the lock is opted into but an update could not use it.
- **Records the rollback baseline** in `/var/lib/domovoi-update/applied_sha`
  when that file doesn't exist yet: the `running_sha` the core reports on
  `/v1/admin/version`, `-dirty` stripped, checked as a commit of the
  checkout by the service user. That read takes the household token, which
  the installer reads as the service user from its
  `~/.domovoi/device-token.txt` and hands curl on stdin. If the core isn't
  answering or refuses the read, or the SHA
  isn't in the checkout, it stops instead of guessing. HEAD is no stand-in,
  because a pull moves it past the running code.
- **Installs the grant** in `/etc/sudoers.d/domovoi-update` (mode 0440),
  only after `visudo -cf` has accepted it on its own. Then `visudo -c`
  checks the whole configuration, and if that fails the previous state is
  put back. Then it asks sudo, as the service user, exactly what the core
  asks before it offers the button.
- **Installs the update verifier**, `scripts/linux/update-verifier.sh`
  from beside the installer, as `/usr/local/lib/domovoi-update/verify-update.sh`
  (0755, root's; it stops if anyone but root can write that directory or
  one above it), then **the unit** exactly as shown above, and runs
  `systemctl daemon-reload`. The unit goes in after the grant is verified,
  because the core offers the full update as soon as it sees the unit file,
  and without the grant the button would stop working instead of falling
  back to the plain bounce.
- With `--apply`, **starts the update** (`systemctl start` waits for it)
  and prints the status from `last-result.json`. Step 4 below says what
  each status means.

If it stops after it has put the grant, the verifier or the unit in place
(a failed check, a failed write, Ctrl-C), it takes them back, so the Restart button
keeps doing what it did before. The recorded baseline stays: it is still
the SHA the core runs, and a later run couldn't learn it once something
restarts the core.

A second run changes nothing and says so. A file it replaces is kept
beside it as `<name>.bak-<timestamp>`, a name sudo and systemd both ignore.
Its defaults are this page's layout: the checkout is `domovoi-core.service`'s
`WorkingDirectory` (else `/opt/domovoi`), the service user is the
checkout's owner and must be the core unit's `User=`, and the core answers
on `http://127.0.0.1:6370`. `--repo`, `--user` and `--core-url` change
them; `--core-url` has to be this box (`127.0.0.1`, `localhost` or
`[::1]`), because the SHA it reports must be the one this checkout runs.
It reads `/etc/default/domovoi-update` the way the unit will. `--help`
lists the options.

If something restarted the core onto the pulled code before the installer
ran, that code is what it records. Flyway still runs on every update, but
new dependencies or a new MPD image from that pull won't be installed:
re-sync the venv as in [Install](#install) if `pyproject.toml` changed.

From then on, **Update Domovoi** followed by **Restart to apply changes**
runs the whole pipeline, and **last update** in the version panel shows how
it went. The old restart rule in `/etc/sudoers.d/domovoi-restart` can stay.
It's used only if the unit is ever removed or masked.

A box whose update unit predates the verifier needs none of this again: its next **Restart to apply changes**
moves it over by itself ([The update verifier](#the-update-verifier),
"Existing installs").

#### By hand

The same, without the installer. Run these over SSH, as your admin user,
in this order.

1. Record the SHA the box is **running** now as the last known-good one.
   Do this first, before you pull. The `/v1/admin/version` endpoint takes
   the household token, which the core keeps in the service user's
   `~/.domovoi/device-token.txt`, so no admin login is needed. The token
   goes to curl on stdin (`-H @-`) rather than on its command line:

   ```bash
   sudo install -d -m 0755 /var/lib/domovoi-update
   RUNNING=$(sudo -u domovoi sed 's/^/X-Device-Token: /' ~domovoi/.domovoi/device-token.txt \
     | curl -s -H @- http://127.0.0.1:6370/v1/admin/version \
     | python3 -c 'import json,sys; print(json.load(sys.stdin)["running_sha"].removesuffix("-dirty"))')
   sudo -u domovoi git -C /opt/domovoi rev-parse --verify "$RUNNING^{commit}" | sudo tee /var/lib/domovoi-update/applied_sha
   ```

   `tee` must print a 40-character SHA. If it prints an error, stop there.

2. Pull, but don't press Restart yet. Use **Update Domovoi** in the
   dashboard: with signed updates enforced it checks the fetched
   commit's signature (on `stable`, also the signed release) before it
   moves anything. By hand, only with the checking pull from
   [Signed updates](#signed-updates) (it needs the allowed-signers file,
   and checks the signature, not the signed release; without the file,
   use the dashboard), never a bare `git pull`:

   ```bash
   sudo -u domovoi git -C /opt/domovoi -c gpg.ssh.allowedSignersFile=/etc/domovoi/allowed_signers pull --ff-only --verify-signatures
   ```

3. Install the verifier, the unit and the grant. The verifier comes from
   the checkout this once (look at it first if anything but you could have
   written there); from then on every update replaces it with the verified
   copy's:

   ```bash
   sudo install -d -m 0755 -o root -g root /usr/local/lib/domovoi-update
   sudo install -m 0755 -o root -g root /opt/domovoi/scripts/linux/update-verifier.sh /usr/local/lib/domovoi-update/verify-update.sh
   sudo tee /etc/systemd/system/domovoi-update.service >/dev/null <<'EOF'
   [Unit]
   Description=Domovoi update (back up, sync, migrate, restart, roll back on failure)
   After=docker.service network-online.target
   Wants=network-online.target

   [Service]
   Type=oneshot
   Environment=DOMOVOI_REPO_DIR=/opt/domovoi
   EnvironmentFile=-/etc/default/domovoi-update
   RuntimeDirectory=domovoi-update
   ExecStartPre=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh prepare
   ExecStart=/bin/bash /usr/local/lib/domovoi-update/verify-update.sh run
   TimeoutStartSec=30min
   EOF
   echo 'domovoi ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block start domovoi-update.service' >/tmp/domovoi-update.sudoers
   sudo visudo -cf /tmp/domovoi-update.sudoers && sudo install -m 0440 -o root -g root /tmp/domovoi-update.sudoers /etc/sudoers.d/domovoi-update
   sudo visudo -c
   sudo systemctl daemon-reload
   ```

   The rule is checked before it goes into place, because a broken file
   under `/etc/sudoers.d` can lock you out of `sudo`. `visudo -c` must then
   report every file `parsed OK`.

4. Apply the pull with the new pipeline. Without `--no-block`,
   `systemctl start` waits until the run finishes:

   ```bash
   sudo systemctl start domovoi-update.service
   cat /var/lib/domovoi-update/last-result.json
   ```

   Expect `"status": "ok"` and `"mode": "update"`. If it says `rolled_back`,
   the box is back on the old SHA and the `error` field says why.
   `journalctl -u domovoi-update -n 200` has the detail. That old SHA
   predates the script, so its Restart button is still the plain bounce:
   once the cause is fixed, pull again (step 2) and repeat this step by
   hand. `refused` means the unit changed nothing because the tree is not
   one it will apply. The pull in step 2 has still moved the files: when
   HEAD does not verify or is not the pinned upstream, the `error` starts
   with `Not installed.`, says the services will start from those files at
   their next restart, and gives the `git reset --keep` that moves them
   back to the commit root last installed; run it before anything
   restarts. (Without root's record of that commit it gives no command.
   An update unit installed before this change keeps its verifier's old
   wording, "nothing was changed", for that verifier's refusals until an
   update with the new one is installed.) The causes: tracked files in `/opt/domovoi` have local changes
   (commit or stash them as `domovoi`), or some are hidden from `git
   status` (`git update-index --no-skip-worktree --no-assume-unchanged
   FILE` as `domovoi` shows them again), or HEAD does not verify against
   the allowed-signers file, or the checkout is not the pinned upstream
   ([Signed updates](#signed-updates)); the `error` says which, and you
   repeat this step once it's fixed.
   `aborted` means nothing was changed: the backup failed, or the
   dependencies changed and `domovoi` can't write the venv (`sudo chown -R
   domovoi: /opt/domovoi/.venv` fixes that one). This first run also
   recreates the `domovoi-postgres` container once, to pick up its new
   `restart: unless-stopped` policy. The data volume is untouched.

5. Check the grant the button will use:

   ```bash
   sudo -u domovoi sudo -n -l /usr/bin/systemctl --no-block start domovoi-update.service
   ```

---

<a id="two-more-linux-notes"></a>

## Uninstalling, and reinstalling without losing your rooms

Every room is set up to trust this server's **identity**, a key in the
service user's `~/.domovoi/server-identity.json` (mode 0600), made on the
first start. A fresh install makes a new one, and the rooms then refuse
it: they show a teal light and say "my server has changed" instead of
connecting ([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#keeping-the-house-identity-across-a-reinstall)).
Keep the identity and they reconnect by themselves.

**Uninstall** (1.5.0):

```bash
V=/usr/local/lib/domovoi-update/verify-update.sh
sudo test -f "$V" || V=/opt/domovoi/scripts/linux/update-verifier.sh   # a box with no update unit
COPY=$(sudo DOMOVOI_REPO_DIR=/opt/domovoi bash "$V" export /run/domovoi-update-install)
sudo bash "$COPY/scripts/linux/uninstall.sh"                     # asks; keep data is the default
sudo bash "$COPY/scripts/linux/uninstall.sh" --keep-data --yes   # unattended
sudo bash "$COPY/scripts/linux/uninstall.sh" --remove-everything # asks you to type "remove everything"
sudo bash "$COPY/scripts/linux/uninstall.sh" --dry-run           # says what it would do
```

Root runs the verified copy of the script, not the file in
`/opt/domovoi` (the service user owns that folder, and so does everything
running as it: [Updates from the dashboard](#updates-from-the-dashboard),
"What it bounds"). On a box that never had the update unit, the `V=` line
falls back to the checkout's own verifier, as every other command on this
page does; there the plain `sudo bash /opt/domovoi/scripts/linux/uninstall.sh`
is the same trust as the install.

- **Keep my data** (the default): Domovoi's services and timers are stopped
  and disabled, their unit files, sudo grants (`domovoi-restart`,
  `domovoi-update`) and helpers under `/usr/local/lib/domovoi-*` removed, and
  its containers stopped. Kept where they are, and listed by the script with
  their paths: the identity (its fingerprint is printed), the database (the
  `domovoi_*` Docker volumes), the settings and secrets (`/opt/domovoi/domovoi/.env`,
  `~/.domovoi`), the program folder, Domovoi's records in `/var/lib` and `/etc`,
  and the service user. Running the install command again picks all of it
  up: the database, the settings and the identity, so every room reconnects.
- **Remove everything** also deletes the database volumes and containers,
  `~/.domovoi` with the identity, the program folder and the records. Every
  room must then be set up again after a new install. It asks you to type
  `remove everything` (or `--yes`); with no terminal and no `--yes` it
  changes nothing.

Either way your media folders, Docker, Ollama and its models, other
packages and the service account itself stay; the script's last lines say
how to remove those by hand.

**Two houses on one machine (1.6.0).** Since 1.6.0 each house's containers
and volumes carry its own label (`org.domovoi.house`), and the script
removes only its own house's, never another house's labelled ones. Two
houses from before 1.6.0 on one machine carry no labels, so it can't tell
them apart: it removes both houses' unlabelled `domovoi-*` containers and
volumes, as it always did. Upgrade both to 1.6.0 first, or uninstall
carefully (`--dry-run` lists what it would remove). Friend Houses' network,
`domovoi-fh`, is never removed: every house on the machine shares it.
`--remove-everything` also removes the database's own compose network
(`domovoi_default`), but only when no other house is labelled on this
Docker; Docker itself refuses a network anything still uses.

**A copy of a house on the same machine.** A house restored from another's
backup next to it would start with the same identity. Each container a
house makes also carries a home stamp (`org.domovoi.home`, a hash of its
data folder `~/.domovoi` and a random value kept in
`~/.domovoi/docker-names.txt`, and `org.domovoi.home-dir`, the folder): at
boot, before it makes anything, a house that finds a container with its
own name but made, before this house existed, by the house whose folder
holds its identity knows it is the copy, takes an identity of its own and
says so on Settings → System → Health. Anything less clear is only a line
there, and the house then stops, removes, makes again or starts only a
room player that is provably its own: one with its own home stamp, or one
made for its own data folder. An older core's unstamped player (recorded
in the house's database), and one stamped for the folder the house moved
away from, are its own too, but only while nothing is unclear (a Friend
Houses mount Docker can't name on its own, as Docker Desktop's always are,
is not a doubt); one stamped for another data folder, or labelled for
another house, never is. So a music-folder change, an `mpd.conf` change,
the image rebuild and every self-heal start leave such a player exactly as
it is, and retiring its room is refused with nothing changed (also, with
"try again", when Docker isn't answering), and
Health names it to an admin: "Domovoi left the music player NAME exactly as
it is instead of ...", with the reason and what to do (give the copy an
identity of its own, below, or remove the player with `docker rm -f NAME`
if it is this house's). Everyone else, and the voice, hear only that a
container needs an admin's attention. When Docker can't say whose a player
is, nothing is done and it is asked again later. While the copy question
is open the house also MAKES no room player (not even one a music command
asks for after the other copy retired its room: its name may be that
copy's), Friend Houses is stopped and so is its Tor container, even if
that container is the other copy's (privacy first; Health and the Friend
Houses page say so, and it starts again by itself once the question is
settled), Friend Houses makes or starts nothing, and plugins get no Docker
names (docs/PLUGIN_DEVELOPMENT.md); Health names each player it didn't make
("Domovoi didn't make the music player NAME: ..."). The doubt's line says
what to do: remove the containers it names (every one that holds the
doubt) if they are this house's own (left from a folder this house moved
away from; the house looks again every minute and goes on by itself:
the players it didn't make are made then, and one it didn't make again is
made again at the next start), or give a copy an identity of its own.
The same holds while the house doesn't know its identity yet. Two things
tell a copy apart, and neither needs a Friend Houses container. First, at
every start, before any container is looked at: if the identity file the
house found names another data folder that still exists and holds the same
identity, the house in that other folder is the original, and this house
takes an identity of its own (its rooms' music players are made anew; their
settings, in the database, stay). The original, in the folder its file
names, never does. Second, a container of this house's suffix stamped for
another folder (above). The limit: a copy can't be told apart when its
original's data folder can't be read at that moment (a disk that isn't
mounted looks like a move; a folder that is slow to answer is not taken as
proof), or when the copy's identity file was lost and made again. The copy
then keeps the original's identity, and only a stamped container of the
original (the doubt above) shows it; without one, give the copy an identity
of its own (below).
**Moving a house by copying its data folder: remove or rename the old
folder before the new one's first start.** A move that leaves the old
folder in place looks exactly like a copy. The new house then decides it is
a copy, takes a Docker identity of its own, and its plugins (Jellyfin,
Kiwix, RomM) start new, empty servers instead of using the ones they
already had. If that happened, take the old folder away, then open
Settings → System → Health → **This is the house now** (an admin; it shows
only while the house is marked as a copy) and press it: Domovoi checks the
other house is gone (it refuses, and says where the other one is, while it
isn't), and the plugins may take their existing servers back the next time
Domovoi starts. If the other copy is still running somewhere, both would
use the same plugin servers.
Moving a house's data folder is not a copy: the old folder is gone, and
`docker-names.txt` travels with the house and keeps its salt (the stamp
already hashes the folder's real path, so no copy in another folder can
match it either way). Its containers are made again for the new folder
(room players at the start, Friend Houses' Tor when Friend Houses starts),
said as information in the log, plus a soft line on Settings → System →
Health while any container of the old folder is left ("This house's data
folder moved from A to B ..."); it clears by itself once they are made
again. A move and a copy whose original was renamed (or sits on a disk that
isn't mounted) look the same from the copy, so the line also says what to
do if two copies of one house run: on ONE of them, stop its core and run

```bash
sudo systemctl stop domovoi-core
sudo -u domovoi /opt/domovoi/.venv/bin/python -m domovoi.docker_names new-identity
sudo systemctl start domovoi-core
```

It says what it will do (the old and new suffix, and for each room what
happens to its player) and asks you to type `yes` (`--yes` skips the
question; with no terminal, or no answer to read, it refuses with exit code
2). It refuses while that house's core answers on its port, since a running
core would keep the old name and strand its players; `--core-is-stopped`
skips that check when another program holds the port. That house gets a
Docker identity of its own. For each room:

- a player stamped for THIS house's data folder is this house's: it is
  stopped, its volume (queue, playlists, database) is COPIED into a new
  volume for the new name, and then it is removed (freeing the room's
  ports). The old volume is left, untouched, to the other copy of the house,
  which still uses it: the two never share one. At the next start the new
  player is made on the new volume. If the copy fails, nothing is switched:
  the room stays off (its data where it was, no new, empty player), Health
  says so, and the next start (and a retry every minute after it) tries
  again, from the old volume, even if the older player is gone meanwhile.
  If the old volume is gone too, the room waits for an admin: with the core
  stopped, `python -m domovoi.docker_names release-room <room>` starts it on
  an empty volume (or on whatever was copied into it by hand). (Not a `docker rename`: a container's labels can't change, and one
  labelled with the old suffix would read as another house's.)
- a player stamped for another folder belongs to the other copy: left
  alone; this house's new player gets a new, empty volume.
- one Domovoi can't place (no stamp) is left alone, and Health says which
  container it is and how to remove it if it is this house's. The next
  start looks again, and does the same for a player the command couldn't
  look at (Docker not answering).

A room player that can't take its ports (another container holds them) is
never left running without them: it is removed or stopped again, and
Health says which port is taken.

**A new machine, or a fresh install: restore the identity from a backup.**
Download it first, from the old install: Settings → System → About &
updates → **Download house identity backup** (an admin, with the password
again). The file is the server's private key: keep it like one. Then:

```bash
curl -fsSL https://raw.githubusercontent.com/coders-farm-official/domovoi/stable/scripts/linux/install.sh \
  | sudo bash -s -- --restore-identity /home/alex/domovoi-house-identity.json
```

The backup is checked (its format, and that its keys belong together)
before Domovoi first starts, and the install stops, changing nothing of
the identity, if it isn't a usable one or if this computer already has a
different identity (by hand: `cd /opt/domovoi && sudo -u domovoi .venv/bin/python
-m domovoi.server_identity --restore-identity FILE --replace-existing`,
which keeps the old key beside the new one). The rooms reconnect; the
database starts fresh. Delete the backup from wherever you copied it once
the install is done, or keep it somewhere only you can open.

## More Linux notes

**Firewall.** If `ufw` is on, satellites need `6370` and browsers need
`6369` from the LAN:

```bash
sudo ufw allow from 192.168.0.0/16 to any port 6369,6370 proto tcp
```

Postgres (`6432`), Letta (`6283`), SearXNG (`6888`) and every room's MPD
*control* port (`6650`, `6651`, …) are published on `127.0.0.1` only, so
no firewall rule is needed to keep them off the LAN — Docker never binds
them to a LAN interface in the first place. The per-room MPD *stream*
ports (`8050`, `8051`, …) are the exception: satellites pull the audio
from them, so they are published on every IPv4 address of the server (not
IPv6), with no sign-in. Docker publishes them past `ufw`, so a `ufw` rule
neither opens nor closes them: your router is what keeps them in.

The network name (below) and the printers' multicast look both need
mDNS, UDP `5353`, from the LAN:

```bash
sudo ufw allow from 192.168.0.0/16 to any port 5353 proto udp
```

**The network name.** The server answers to `domovoi.local` on your home
network, so a browser on the same network opens
`http://domovoi.local:6369` instead of an address. The core announces it
itself (`domovoi/lan_name/`, our own standard-library mDNS responder; no
package to install). It shares UDP `5353` with Avahi when Avahi is there.
On a box whose own host name is `domovoi`, Avahi already publishes
`domovoi.local` with this box's LAN address: Domovoi leaves the name to
Avahi, Settings says `answered by this computer`, and Domovoi looks again
every minute.

- If another device already answers to `domovoi.local` (a second Domovoi,
  say), the server takes `domovoi2.local`, then `domovoi3.local`, and
  keeps it after restarts (`~/.domovoi/lan_name/state.json`), so bookmarks
  and satellites don't move about.
- Settings → System → Advanced (under Admin) shows the name and its state, and
  an admin can change it there (or turn it off). A name you type that
  another device already holds isn't changed: the row says `taken` and the
  previous name stays. In `.env`: `LAN_NAME` and `LAN_NAME_ENABLED`.
- The name goes on the default-route network adapter, with its private
  (RFC 1918) address; a box with no such address has no name (`no network
  address`). Nor does one whose default route goes through a tunnel, VPN or
  virtual interface (`tun`, `wg`, `ppp`, a bridge or anything else under
  `/sys/devices/virtual`). Only packets that arrive on that adapter, from its
  subnet, are read.
- A name is a convenience, not proof: satellites resolve it and still
  check the server's key at the address they reach. Phones keep the
  address they paired with.
- Nothing to undo on removal: the core sends a goodbye when it stops, and
  other devices forget the name at once.
- A test of it on a real (Docker) network: `scripts/dev/run-lan-name-test.sh`.

**Printers and scanners.** Domovoi prints to and scans from network
printers only (Settings → Household → Printers & scanners). It finds them with a
three-second multicast (mDNS) look, and the answers come back to UDP 5353.
A host firewall that drops incoming multicast hides the printers from that
look; **Look again** (which also sweeps your home network) and **Add by
address** still work. Printers and scanners need nothing from the internet.

**Rotating the Postgres password.** Postgres reads `POSTGRES_PASSWORD`
only when it initialises the `domovoi-pgdata` volume; after that the
credential lives in the database, so rotating is three steps:

```bash
# 1. change it in Postgres (the container is running)
docker exec -it domovoi-postgres psql -U domovoi -d domovoi \
  -c "ALTER USER domovoi WITH PASSWORD 'new-secret-here';"
# 2. put the same value in domovoi/.env, in BOTH lines:
#      DATABASE_URL=postgresql+asyncpg://domovoi:new-secret-here@localhost:6432/domovoi
#      POSTGRES_PASSWORD=new-secret-here
# 3. restart the core and the web backend (systemctl restart domovoi-core domovoi-web)
```

Flyway picks the new value up from `.env` on its next run (the compose
file interpolates it). Rotate right away if your install predates the
random-password bootstrap — its `.env` carries the template default, and
`python -m domovoi.env_bootstrap` deliberately leaves an existing `.env`
alone.

**Helper-container secrets.** `docker-compose.yml` takes the Letta server
password from `LETTA_TOKEN` and SearXNG's signing key from `SEARXNG_SECRET`
in `domovoi/.env`. `LETTA_TOKEN` is also what the core signs in to Letta
with, so the two always match. There is no fallback (older versions gave
an `.env` without them values that were the same on every install), so
compose refuses every command (`domovoi-db`'s `compose up postgres`
included) while either is missing, and says how to add them. A fresh
`.env` gets random values from `python -m domovoi.env_bootstrap`. An older
one gets them from

```bash
cd /opt/domovoi
sudo -u domovoi .venv/bin/python -m domovoi.env_bootstrap --repair
```

which appends a generated value for each one the file lacks (or leaves
empty, or sets to the old shared value) and changes nothing else; run
again, it writes nothing. You rarely type it: the
[update unit](#updates-from-the-dashboard) runs it as the service user
before anything uses compose, on every update and every Restart (a value
it adds is an `env-secrets` step in **last update**), and `dev.sh` /
`dev.ps1` run it too. **Updating by hand** (the checking pull from
[Signed updates](#signed-updates), never a bare `git pull`, then restarting
the units yourself)? Run it once after the pull and before the restart, or
`domovoi-db` refuses to start and takes the core with it.

The search helper takes its new value the next time it is started (the
update unit starts it under Yes or Sometimes). Letta, if chat mode runs it,
keeps its old password until it is recreated, while the core signs in
with the new one after its restart: recreate it (the update unit records
this as a `warn` with the same line):

```bash
cd /opt/domovoi/domovoi
docker compose --profile chat up -d letta         # if chat mode is on
sudo systemctl restart domovoi-core domovoi-web   # the core reads LETTA_TOKEN at start
```

Letta reads its password from the environment when it starts, so that is
the whole rotation. To rotate later, delete the line from `.env`, run the
repair, and do the same two steps.

**Don't suspend.** Desktop-oriented installs sometimes ship with sleep
targets enabled, which is fatal for a machine satellites reconnect to:

```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```
