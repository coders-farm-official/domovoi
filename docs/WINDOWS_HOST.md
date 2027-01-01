# Running the Domovoi server on Windows with the installer

`DomovoiSetup.exe` puts the Domovoi server on a Windows 11 PC. It runs the
same server as a Linux box ([LINUX_HOST.md](LINUX_HOST.md): the same systemd
units, Postgres, Docker Engine, Ollama and git checkout) inside a private
little Linux system that Windows runs for it. Windows calls that feature
WSL2, and one such Linux system a *distro*; Domovoi's belongs to a hidden
Windows account, so you never see it. On the Windows side there is only the
installer, one service that keeps that Linux running, firewall rules, and
Domovoi's icon in the notification area. After setup the dashboard at
`http://127.0.0.1:6369` is the interface; the icon opens it, says whether
Domovoi is running, and prepares satellite cards
([The tray icon](#the-tray-icon)).

**Its programs are not code-signed yet, so Windows
asks before it runs them ([Unsigned](#unsigned)), and a few things the
finished installer will do are not in it yet
([Not in this build](#not-in-this-build)). It
installs a release and then follows a release channel
([Updates and the release channel](#updates-and-the-release-channel)).
Installing the server by hand on Windows, as in the
[README](../README.md) and [SETUP_RUNBOOK.md](SETUP_RUNBOOK.md), is a
separate way to run it.

Read alongside: [Running the server on Linux](LINUX_HOST.md) (what runs
inside the distro) · [Internet or not](INTERNET.md) (the question Setup
asks) · [Security & privacy](SECURITY_PRIVACY.md)

**A Windows laptop as a room** (a satellite, not the server) is a different
thing: [Satellites on spare devices → Windows](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs).
Its installer refuses to run on the PC where this server is installed:
the server PC can't be a room yet. This Setup carries that room installer
(`DomovoiSatelliteSetup.exe`) and hands it to the server at every start,
so **Settings > Household > Rooms > add a spare device** offers it to the
house's other PCs with no internet needed.

---

## Which PCs

| | Supported | Notes |
|---|---|---|
| Windows | 11 22H2 or later (build 22621+), Home or Pro, x64 | Not Windows 10, not Arm64. Domovoi's Linux shares the PC's network (WSL calls that *mirrored networking*) behind Windows' firewall for it (the *Hyper-V firewall*), and both need 22H2. A Windows 10 PC (version 1809 or later) can still be a [room](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs). |
| Memory | 16 GB or more | Below 24 GB Domovoi gets 10 GB and the smaller AI models. From about 32 GB it gets the standard models and can train wake words ([Training wake words](#training-wake-words)). How much it gets, and how to change it: [How much of this PC Domovoi may use](#how-much-of-this-pc-domovoi-may-use). Settings → System → Health → **memory** shows what uses it ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#the-servers-memory-looks-full)). |
| Processor | Firmware virtualization on (Intel VT-x / AMD-V) | [How to check and turn it on](#turning-virtualization-on). AVX2 is checked and only warned about. |
| Disk | 40 GB free on the system drive | An SSD is strongly recommended; Setup warns on a spinning disk. Wake-word training, if you turn it on, takes about 32 GB more. |
| GPU | Optional | Ollama uses an NVIDIA GPU that WSL passes through; without one it runs on the CPU. Wake-word training uses it too, through the NVIDIA Container Toolkit Setup adds to the distro. Whisper always runs on the CPU. |
| Internet | Needed during setup (about 10.5-13.5 GB, most of it the AI models; about 4.5 GB if you leave out AI chat and questions), or an offline kit instead ([Installing without internet](#installing-without-internet)) | Afterwards Domovoi works with or without it, as you answer in Setup. |
| Docker Desktop, Ollama for Windows, your own WSL distros | Fine alongside | Setup checks the ports Domovoi needs, not which programs you run. A program holding one of them gets a pop-up naming it, with Retry and Cancel. |
| Smart App Control | Must be off | It blocks unsigned programs, and this build is unsigned. See [Unsigned](#unsigned). |

On Windows 10, or Windows 11 before 22H2, Setup stops as soon as it opens,
says it needs Windows 11 version 22H2 or later (and that a Windows 10 PC can
still be a room), and changes nothing.

### Turning virtualization on

Domovoi's Linux system needs your processor's virtualization feature, which
is switched on or off in the PC's firmware (the BIOS or UEFI settings).

**To check:** open Task Manager (Ctrl+Shift+Esc), choose **Performance**, then
**CPU**, and look for **Virtualization: Enabled** under the graph.

**If it says Disabled:**

1. Open the firmware settings: in Windows, **Settings > System > Recovery >
   Advanced startup > Restart now**, then **Troubleshoot > Advanced options >
   UEFI Firmware Settings > Restart**. If that choice isn't there, restart and
   press the key your PC maker uses for setup as it starts (often Delete, F2 or
   F10).
2. Find the setting and turn it on. It is usually called **Intel
   Virtualization Technology** or **Intel VT-x** on Intel PCs, and **SVM** or
   **AMD-V** on AMD PCs, often under *Advanced*, *CPU configuration* or
   *Security*. Names and menus differ between makers; your PC maker's help
   pages show yours.
3. Save, exit, check Task Manager again, and run Setup.

## Unsigned

Code signing is on hold, so `DomovoiSetup.exe`, `DomovoiSetupHelper.exe`
and `DomovoiHost.exe` carry no signature. Two Windows features react to
that:

- **SmartScreen** warns when you start Setup with a blue window,
  "Windows protected your PC". Click **More info**, check the publisher line says
  "Unknown publisher" and the file is the `DomovoiSetup.exe` you meant to
  run, then **Run anyway**. Run it only if you got it from someone you
  trust, or built it yourself (see [Building it](#building-it)).
- **Smart App Control** blocks unsigned programs outright, with no "run
  anyway". With it on, Windows won't start Setup at all; if it is in
  evaluation mode, Setup runs, but Windows may turn it on later and then
  block the Domovoi service at every start, so Domovoi stops starting. Setup
  reads its state (`HKLM\SYSTEM\CurrentControlSet\Control\CI\Policy`,
  `VerifiedAndReputablePolicyState`: 0 off, 1 on, 2 evaluation) before
  anything else: **on**, it stops and says why; **evaluation**, it warns on
  its first page. To use this build, turn it off in **Windows Security >
  App & browser control > Smart App Control settings**. Turning it off
  means Windows no longer blocks untrusted and unsigned apps by itself
  (Microsoft Defender Antivirus and SmartScreen still run), and on many
  Windows 11 builds it can only be turned back on by resetting or
  reinstalling Windows: read what Windows Security says before you switch
  it off.

The Windows update (below) doesn't rely on Windows' code signing: it
checks a downloaded Setup against Domovoi's own release key, an Ed25519
signature, before it runs it.

## What Setup does

1. **Checks the PC** and changes nothing: Smart App Control, Windows build,
   memory, virtualization, disk, WSL, the network, the internet, and every port
   Domovoi needs (6369, 6370, 6432, 6650-6699, 8050-8099, 8096, 7676, 9467,
   11434). A taken port gets one pop-up per program holding ports (Docker
   Desktop, Ollama, or the program's name), with **Retry** and **Cancel**.
   Port 80 (the short address, see [The network name](#the-network-name))
   is checked too, for Setup's log only: IIS or another program on it is
   no clash, Setup goes on and the short address stays off. Setup also
   reads `netsh http show urlacl` for reservations on port 80 (it never
   adds or deletes one).
   If an earlier Domovoi left its account's profile folder behind
   (`C:\Users\domovoi-svc` with no account), Setup stops and gives the
   one line that removes it (after a restart, from an administrator
   PowerShell: `Get-CimInstance Win32_UserProfile -Filter "SID='<its SID>'" |
   Remove-CimInstance`); **Check again** carries on.
   If an earlier uninstall left work for Windows to finish at the next
   restart (files still in use in `C:\ProgramData\Domovoi` or
   `C:\Program Files\Domovoi`, or a `DomovoiRemoveProfile` task still waiting
   for its restart), Setup
   asks you to restart first: Windows deletes those by path, and would take
   a new install's files of the same name with them.
2. **Asks how much memory Domovoi may use.** The page says it as "Domovoi
   may use up to X GB of your Y GB of memory", with a slider from 8 GB to
   the PC's memory minus 4 GB, starting at the automatic share (below) or,
   when Setup runs again, at the household's own choice. Under the slider
   it says what that size means: how many requests the AI models answer at
   once, the smaller AI models under 23 GB, the dashboard's warning under
   16 GB, and that training wake words needs 24 GB. Further down: what a
   lower limit costs, that Task Manager shows Domovoi's virtual machine as
   **VmmemWSL**, and what the limit covers. Left where it starts, nothing
   is chosen and the automatic share applies; moved, the size goes to
   DomovoiHost as the household's choice, and the AI download on the next
   page follows it. See [How much of this PC Domovoi may use](#how-much-of-this-pc-domovoi-may-use).
3. **Asks "Include AI chat and questions?"** Yes is picked to begin with:
   Domovoi then answers questions and chats, and Setup downloads about
   6.4 GB of AI models (about 9.1 GB on a PC with about 32 GB of memory or
   more, which gets the standard models; the page shows the one for this
   PC). No leaves the AI models out (`provision.sh`, the install script that
   runs in Domovoi's Linux, gets `--no-ai-models`, which
   writes `AI_FEATURES=false`), and the whole download is about 4.5 GB.
   Voice commands, music, timers and everything else work either way;
   speech recognition, Domovoi's voices, the wake word and Ollama itself
   are installed either way, so you can turn AI on later in the dashboard,
   **Settings > Chat & AI > Models**, which downloads the models then. AI needs
   a PC with at least 16 GB of memory, which every PC Setup installs on has
   (it refuses a smaller one at the check before this). The download
   sizes on the pages after this one follow the answer.
   **Run again on an install** (a repair or an upgrade), the page starts at
   the answer the home has now, never at a Yes that would download the
   models into a home that turned AI off. The last page says what was
   actually installed. `DomovoiSetup.exe /ai=no` (or `/ai=yes`) starts the
   page at that answer, over the saved one (how Setup reads the home's
   answer: [Building it](#building-it)).
4. **Lists every change it will make** (the table below) before it makes
   any.
5. **Asks whether this PC will have internet after setup** (Yes, always /
   Sometimes / No; nothing is preselected). The answer goes to
   `provision.sh --internet`; see [INTERNET.md](INTERNET.md). You can
   change it later in **Settings > Privacy > Internet**.
6. **Asks for the media folder** (default `C:\Users\Public\Domovoi`), the
   Windows folder you open in Explorer and copy music, pictures, videos,
   documents and audiobooks into, and where downloaded podcast episodes go
   (Settings → Household → Media folders
   shows it later, and can move it: [Media folders](#media-folders)). It must be a folder of your own on a
   drive of this PC: Windows, Program Files, ProgramData, the Users folder,
   a profile folder itself (a folder inside it, like your Music, is fine;
   its AppData isn't), anything holding one of those, and links (junctions,
   folders that point somewhere else)
   are refused, because Domovoi's account and its Linux system can write
   there.
7. **Downloads** Ubuntu 26.04.1's official WSL image, and Domovoi's
   install script, `provision.sh`, from the release's commit, each checked
   against a pinned SHA-256 (`windows/installer/pins.iss`; see
   [Building it](#building-it)).
8. **Turns on Virtual Machine Platform** and installs WSL 2.7.14 only if
   they are missing. If Windows needs a restart, Setup asks, and starts
   again by itself after you sign in, from a copy of itself in
   `C:\Program Files\Domovoi\resume` (administrators only). If Windows
   refuses that copy (an antivirus, or a copy from an earlier try still
   open), Setup says why with Windows' error and its log's path, and
   offers **Try again** ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#on-the-windows-installer)).
9. **Makes the hidden account and the service**, sets the folders' access,
   adds the firewall rules, and hands the rest to the service:
   `DomovoiHost`, running as the hidden account, writes that account's
   `.wslconfig`, imports the distro, switches the distro's interop with
   Windows off (and restarts it) before anything else runs in it, and runs
   `provision.sh` inside it as root. Setup's progress bar follows
   `provision.sh`'s progress lines (about 20-40 minutes, most of it the AI
   models, less without them); **Stop Setup** stops waiting, and after four hours Setup asks
   whether to keep waiting. When `provision.sh` asks for a restart of the
   distro, the service does it and runs the script once more to confirm.
   If a first install stops or fails, Setup asks whether to remove what it
   changed so far; **No**, keep it, is the default. Kept, the service is
   set to Manual and left stopped, so it doesn't carry on at every boot;
   running Setup again picks up where it stopped. (Data brought back from
   the last install is never offered for removal.)

   **Run again over an existing Domovoi** (a repair or an upgrade by hand,
   such as after a Windows update that didn't finish), a failure never
   offers to remove anything and never parks the service: your Domovoi
   and its data (the database, settings and the house's identity) are
   kept as they were, and Setup puts DomovoiHost back as it found it: if
   it was running, back to Automatic and started again; if it was
   stopped, left stopped with its start type (stopped and Manual, as a
   half-finished install that was kept, stays Manual, so it doesn't carry
   on at every boot). Not when Windows is about to restart: nothing
   changed it yet, and it starts by itself after the restart, as the
   Preparing page says. The last page says what failed
   and has **Copy logs**; run Setup again to carry on. Setup decides
   this before it changes anything, from the helper's `existing-house`:
   the distro's disk in `C:\ProgramData\Domovoi\distro`, or DomovoiHost's
   record of an import or a finished setup (`host-state.json`). A first
   install that carries on after a restart is still a first install.

   **The ports are checked again** where it matters: the downloads take
   most of the install, and a program can take a port meanwhile (a Docker
   container that restarts, say). Right before `provision.sh` starts
   Domovoi, the service stops it there (`provision.sh --stop-before
   start`) and waits while a port Domovoi needs is taken, and Setup shows
   the same pop-up per program as its first check; once the port is free
   Domovoi starts by itself.
   Domovoi's own Linux services never show up in Windows' port table, so
   only Windows programs are ever named.

   **Every error offers Copy logs.** The logs are in
   `C:\ProgramData\Domovoi\logs`, which only administrators can open, so
   **Copy logs** (on Setup's error pop-ups, its last page after a failure,
   and the uninstaller's messages) copies them to a new folder in
   `Documents\Domovoi logs` (`install-<date>-<time>`, or `uninstall-...`).
   Setup opens that new folder for you; the uninstaller, which runs as
   administrator, only names it (opening it from there would run as
   administrator too). Every line is filtered on the
   way: passwords, tokens and setup codes are blanked as far as Setup can
   recognise them.
10. **Shows your setup code** once, with a **Copy** button, **Open
   Domovoi**, **Set up from a phone** (1.5.0: a QR code of the dashboard's
   address on your network with the code in its `#` part, which a phone's
   camera opens with the code filled in; shown when Setup knows this PC's
   network address), and the steps to the admin account in the dashboard's own
   words. The code works for 24 hours; after that, run Setup again for a
   fresh one. **Open Domovoi** copies the code too and opens the
   dashboard, which greets you with **Welcome to Domovoi!**, its
   first-run admin setup (if it doesn't, **set up admin** in Settings →
   System → Advanced → Admin opens it): paste the code into **setup
   code**, choose an admin password of at least 10 characters, type it
   again in **confirm password**, and click **set password**. **You're all set!** then shows the household token (not
   the admin password): copy it, and click **Keep this one** or **Want an
   easier one?**. (The address it opens,
   `http://127.0.0.1:6369/?installed=<commit>-<build time>#settings/configuration/setup`,
   gets past an older dashboard a browser on this PC may have cached.)

   The page also says where the AI models run: the chat and voice-command
   models on the NVIDIA cards Setup found (or on the processor when there
   is none), speech recognition always on the processor; with AI chat and
   questions left out, it says so and where to turn them on. Setup also
   puts the Android app (about 100 MB) on the server for phones that have
   no internet; if it couldn't download it (no internet then), the install
   still finishes and the page says the server needs the internet once to
   fetch it, or that you can upload it in Settings. Domovoi's icon appears
   beside the clock for the account that ran Setup, and starts at every
   account's sign-in from then on ([The tray icon](#the-tray-icon)).

**A silent install** (`/VERYSILENT` or `/SILENT`, usually with
`/SUPPRESSMSGBOXES`) needs the internet answer on its command line:
`/internet=always`, `/internet=sometimes` or `/internet=never` (without
it, Setup stops at that question and its log says so). `/ai=`,
`/mediaroot=` and `/kit=` work the same way. `/DIR=` is refused:
Domovoi always installs in `C:\Program Files\Domovoi`, which only
administrators can change (a folder elsewhere, such as one at a drive's
root, may belong to someone else), and Setup stops before changing
anything; so does a Setup run over a Domovoi installed elsewhere. When Windows has to restart
partway, Setup comes back the way it was started: the switches above,
`/SUPPRESSMSGBOXES`, `/NORESTART`, `/NOCANCEL` and `/LOG` carry over (a
`/LOG=file` log goes on in `file-resume.log` beside it, written by the
elevated Setup after the restart, so point `/LOG=` only at a folder that
only administrators can change, such as one under `C:\Program Files` or an
administrator's own profile, never `C:\Users\Public` or a folder at a
drive's root; Windows runs the
entry only up to 260 characters, so a long one logs to
`C:\Program Files\Domovoi\setup-logs\resume.log` (administrators
only; it goes with the program, also when Setup removes what it did)
instead, or not at all;
a command that still doesn't fit stops Setup before the restart, saying
so. The tray's update comes back as the update it was, without running
its Linux part a second time). With message
boxes suppressed, every question takes its safe answer: a step that
failed stops Setup (as **Stop Setup** would), a check that failed
cancels, and a failed first install keeps what it did.

## Installing without internet

A PC with no internet installs from an **offline kit**: a USB stick an
online Domovoi server made ([OFFLINE_KIT.md](OFFLINE_KIT.md)). Nothing is
downloaded.

1. Plug in the stick and open it in Explorer.
2. Double-click `release\DomovoiSetup.exe`. Its first page says
   **Installing from the offline kit. No internet needed.**
3. Answer the pages as above. The internet question starts at **No. Keep
   everything in the house.**; the AI question can only be **No** when
   the kit has no AI models.
4. Leave the stick in until the last page. If Windows restarts to turn on
   Virtual Machine Platform or WSL, Setup starts again after you sign in
   and uses the same stick.

Setup on a PC with no internet that wasn't started from a stick stops at
its first check with **Use an offline kit...**: choose the stick's top
folder, the one with `kit.json` in it. `DomovoiSetup.exe /kit=E:` does the
same from a prompt. A kit copied to a folder on this PC works too, if
every account on the PC can read that folder (the service's own account
opens it); a network folder doesn't.

**What Setup checks before it changes anything** (the helper's
`kit-check`, `windows/common/OfflineKit.cs`), each step before the next:

1. **Checksums.** `kit.json` and the release's signed manifest against the
   stick's `SHA256SUMS`. They only catch a bad copy or a dying stick.
2. **The kit.** A kit format this Setup reads, made for "A Windows or
   Linux PC". Then what is on the stick: no link of any kind (a symlink,
   a junction or any other reparse point; none is walked into), nothing
   `kit.json` doesn't account for, and no package folder under `apt\`
   with a name apt doesn't use, in the kit checker's words
   ([OFFLINE_KIT.md, What the checks prove](OFFLINE_KIT.md#what-the-checks-prove)).
   The system's own files (`.DS_Store`, `Thumbs.db`, `desktop.ini`, `._*`
   and the like) are let be in any folder as plain files, and its own
   folders (`System Volume Information`, `$RECYCLE.BIN` and the few others
   listed there) only at the top of the drive, when the kit is the drive
   itself.
3. **The release signature.** `release\DomovoiSetup.manifest.json` must be
   signed with Domovoi's release key, the one this Setup already pins for
   the Windows update ([The release key](#the-release-key)), name the
   release and commit `kit.json` names, and that commit must be the one
   this Setup installs: the kit and the Setup are the same release.
4. **The parts.** Ubuntu's WSL image and `linux\provision.sh` (and WSL's
   installer, when this PC needs it), each with the SHA-256 this Setup's
   own pins name, and every part `provision.sh` needs from a kit (the
   source, Ubuntu's and Docker's packages, the Python packages, the images,
   Ollama, the speech models and voices).
5. **The disk.** About twice what the kit holds for Domovoi's Linux system,
   plus 10 GB, and never less than the 40 GB any install needs.
6. **Every file on the stick**, against `SHA256SUMS` (a few minutes).

Then the install goes as online, with the files off the stick instead of
downloads: the helper copies Ubuntu's image and `provision.sh` into
`C:\ProgramData\Domovoi\host\in` only when they match their pins, and
Setup checks WSL's installer the same way before `msiexec` runs it.
Before each `provision.sh` run DomovoiHost mounts the stick read-only in
the distro at `/mnt/domovoi-kit` (`mount -t drvfs E: ... -o ro`; WSL's
own mounting of Windows drives stays off), runs `provision.sh
--offline-kit /mnt/domovoi-kit`, and unmounts it when provisioning ends.
`provision.sh` checks every file it installs against the pins in the
release's code, as on Linux ([LINUX_HOST.md, Installing without
internet](LINUX_HOST.md#installing-without-internet)).

**No internet, enforced.** In kit mode the helper skips its internet
check and is run with `--offline`, DomovoiHost provisions with the same
guard, and both refuse any connection that isn't to this PC; Setup's
downloads refuse too. Reaching one is a fault in Setup: it stops and says
so. Inside the distro `provision.sh --offline-kit` has its own guards.

**Plain refusals.** Each says what to do, before anything changes:

| Setup says | Why |
|---|---|
| This kit holds Domovoi 1.5.0, and this Setup installs Domovoi 1.5.1: they don't go together. | Another release's Setup. Run the `DomovoiSetup.exe` on the stick. |
| This kit was made by a newer Domovoi (kit format 2...) | The same: the Setup on the stick reads it. |
| This kit was made for a Mac only. | Make the kit again with "A Windows or Linux PC" ticked. |
| This kit is missing what Setup needs: ... | A part isn't on it. Make the kit again. |
| This stick has a damaged file: ... Make the stick again. | A checksum doesn't match. |
| This stick holds what a kit never does, so Setup used nothing from it. ... is a link, which a kit never holds. / ... is not part of the kit (kit.json doesn't list it). ... Make the stick again. | The stick was changed (or a computer added files to it). Up to five entries are named. |
| This kit is not a Domovoi release signed with Domovoi's release key ... | Nothing on it is used. Use a kit from a house you trust. |
| Installing from this kit needs about N GB free on C:\ ... | Free some space, or make a kit without AI chat. |
| Domovoi couldn't open the offline kit at E:\ (is the stick still plugged in ...) | During the install: plug it back in and **Retry**. |

The kit is never needed again once Setup has finished: later updates come
from the internet, if the house allows it, or from a newer kit.

## Every change on the PC, and how uninstall undoes it

| Change | Uninstall |
|---|---|
| Setup's install record: value `Install` under **`HKLM\SOFTWARE\Domovoi`** (what Setup changed, the account's SID; no secrets). Written before each change it records. | Deleted last, when an uninstall run finishes (see [Uninstalling](#uninstalling)); until then a second run still knows what to undo. |
| Local account **`domovoi-svc`**: standard user (member of Users only), a random 40-character password generated in memory and never shown, logged or stored outside Windows' own account and service databases, password never expires, user can't change it. Its comment marks it as Setup's. | Deleted (only if it carries Setup's mark or Setup recorded making it). |
| Its sign-in screen entry: DWORD `domovoi-svc = 0` in `HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList` (Setup makes the `SpecialAccounts` and `UserList` keys if they are missing). | The value is deleted; the keys too if Setup made them and they are empty. |
| Account rights through LSA: `SeServiceLogonRight`, and `SeDenyInteractiveLogonRight`, `SeDenyRemoteInteractiveLogonRight`, `SeDenyNetworkLogonRight`. Run `DomovoiSetup.exe /nodenylogon=1` to leave the three deny rights out, on a first install or over an existing one (it takes back ones granted before). | Every right of the account's SID is removed, with its entry in the policy. |
| Its profile, made by Windows when the service first signs in: `C:\Users\domovoi-svc`, or `C:\Users\domovoi-svc.<PC name>` if a folder of that name is already there (the service writes its `.wslconfig` into whichever it is, and the uninstaller finds it by the account's SID); it holds the account's `.wslconfig` (mirrored networking, `instanceIdleTimeout=-1`, memory cap, swap in `C:\ProgramData\Domovoi\wsl`) and its WSL registration. | Deleted. Right after unregistering the distro the service ends that account's own WSL session (`wsl --shutdown` run as `domovoi-svc`, see below), then the uninstaller waits up to two minutes for Windows to let go of the profile. This comes after the account is deleted; if Windows still holds the profile then, a one-time startup task, **`DomovoiRemoveProfile`** (runs as SYSTEM), deletes it at the next restart and then deletes itself. It touches only that profile, only once its account is gone, and if it can't tell (or the profile is in use) it waits for the next boot. If it can't delete the profile after three tries (a damaged Windows management service, or files still held), the task removes itself and leaves the folder for the next Setup to name. |
| Service **`DomovoiHost`** (Automatic, runs as `.\domovoi-svc`, depends on no other service: it waits for WSL itself, see *Windows updated WSL* under [When something goes wrong](#when-something-goes-wrong); restarted by Windows after any failure, after 10 s, 30 s, then every 60 s), binary `C:\Program Files\Domovoi\DomovoiHost.exe`. | Stopped (it stops Domovoi's units in the distro first), then deleted. |
| WSL distro **`domovoi`** of `domovoi-svc` (Ubuntu 26.04.1 plus everything `provision.sh` installs), disk in `C:\ProgramData\Domovoi\distro`. Once imported, the service never deletes or re-imports over that disk, even if WSL stops listing it. Your own distros and `.wslconfig` are not touched. | **Keep my data** (the default): stopped by the service, not unregistered, and its disk moved to an administrators-only `C:\ProgramData\Domovoi-kept-<time>` for the next Setup ([Uninstalling](#uninstalling)). **Remove everything**: unregistered by the service, as its owner, first. Either way, until that has worked (or the disk is gone), nothing else that could strand it is touched: not the service, the account, its profile or rights, nor ProgramData. If it fails, the uninstaller stops, says why, and stays installed for another try. A disk WSL no longer lists is deleted or kept aside, see [Uninstalling](#uninstalling). |
| Hyper-V firewall rules for WSL's VM creator (`{40E0AC32-46A5-438A-A0B2-2B479E8F2E90}`), inbound TCP from your subnet only: `Domovoi-ShortAddress-80` (the short address, below), `Domovoi-Dashboard-6369`, `Domovoi-Core-6370`, `Domovoi-MPD-8050-8099`, `Domovoi-Jellyfin-8096`, `Domovoi-RomM-7676`, `Domovoi-Kiwix-9467` (the last three are for the optional Jellyfin media server, RomM game library and Kiwix offline-Wikipedia add-ons). They apply to **every WSL VM on the PC**, your own WSL distros and Docker Desktop's included: anything of yours that listens on those ports in a mirrored-mode distro becomes reachable from your home network too. None if the PC has no private (RFC 1918) address. | Every `Domovoi-` rule for WSL's VM creator is removed (and listing them again must work, or the uninstaller says so, lists them for removal by hand, and leaves a one-time startup task, `DomovoiRemoveFirewallRules`, that tries again at the next restart). |
| Windows Defender Firewall rule **`Domovoi-mDNS-5353`**: inbound UDP 5353 for `C:\Program Files\Domovoi\DomovoiHost.exe` only, from the local subnet, on **Private and Domain** networks (not Public), so other devices on your home network find this PC as `domovoi.local` ([The network name](#the-network-name)). Not added when the PC has no private address. | Removed with the Hyper-V rules (`Remove-NetFirewallRule -Name 'Domovoi-mDNS-5353'`); DomovoiHost's goodbye went out when the service stopped. |
| Added by Setup or an update while an admin has fast transfer on (faster direct connections between friend houses, 1.6.0): one more Hyper-V firewall rule for WSL's VM creator, **`Domovoi-FastTransfer-<port>`** ("Domovoi: fast transfer (UDP 6372)" with the default port): inbound **UDP**, that one port only, from **any address** (a friend house is on the internet, not your home network), on **Private and Domain** networks. It applies to every WSL VM on the PC, like the rules above. See [Fast transfer's firewall rule](#fast-transfers-firewall-rule). | Removed with the other `Domovoi-` rules; turning fast transfer off does not remove it at once (DomovoiHost is not an administrator): it goes at the next update or Setup run. |
| `C:\ProgramData\Domovoi` (`distro`, `wsl`, `backups`, `logs`, `state`, `host`): SYSTEM and Administrators only, with `domovoi-svc` allowed where it needs it. Household accounts can't open it. Setup only uses this folder if it made it. | Made administrators-only again, then deleted, only if Setup made it (files still in use are deleted at the next restart). |
| The media folder and its `Music`, `Pictures`, `Videos`, `Documents`, `Audiobooks`, `Podcasts`: made if missing; `domovoi-svc` may read and write them (an inherited rule); a root folder Setup makes also lets every user of the PC (Users) read and write everything in it, and has its own rules (nothing inherited from `C:\Users\Public`): only SYSTEM and Administrators may rename or delete the root folder itself. On the root, `domovoi-svc` may add to it but not rename or delete it. An existing folder keeps all its own other rules. | Setup's rule for `domovoi-svc` comes off. A folder Setup made is removed **only if it is empty**. No file in a media folder is ever deleted. |
| `C:\Program Files\Domovoi` (`DomovoiHost.exe`, `DomovoiSetupHelper.exe`, `DomovoiTray.exe`, `DomovoiSatelliteSetup.exe`, `domovoi.ico`, the uninstaller) and its Apps entry. | Deleted, after everything above is gone. |
| The tray icon's start at every account's sign-in: value `DomovoiTray` under `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\Run` (`"C:\Program Files\Domovoi\DomovoiTray.exe" --autostart`), and **Domovoi** in the Start menu (opens the dashboard, and brings a hidden icon back). Setup starts the icon for the account that ran it once the install has worked. | The uninstall removes the value first (only when it starts this install's `DomovoiTray.exe`; no other `Run` value is touched, and the uninstalling account's own `HKCU\...\Run` `DomovoiTray` goes the same way), so Windows' delayed sign-in start can't bring the icon back halfway through; then every account's running icon is ended (before the uninstall's other steps, and before Setup replaces the file on a repair), ended again right before the program's files go (waiting a few seconds while one still exits), and `DomovoiTray.exe` is tried a few more times if it was still in use. An uninstall that stops short puts the value back. If the uninstall is killed or the power goes off while it runs, the value can stay removed: Domovoi stays installed, but the icon no longer starts at sign-in. Run Setup again (its repair puts the value back) or uninstall again. Setup's icon started at sign-in once the value is gone just quits, without registering itself. Then the Start menu entry is removed. |
| Written by the icon itself, per account (not by Setup): `HKCU\Software\Domovoi\Tray` (`KeepAwake`, `StartWithWindows`) and its log, `%LOCALAPPDATA%\Domovoi\tray.log`. | The uninstalling account's settings are removed; other accounts' two values and the logs stay (they hold nothing of Domovoi's data). |
| Only when missing (not on a PC that already runs WSL 2.7.14 or later): the Windows feature **Virtual Machine Platform**, and **WSL 2.7.14**. Only when they need a restart: a copy of Setup in `C:\Program Files\Domovoi\resume` and a `DomovoiSetupResume` value under `HKLM\...\CurrentVersion\RunOnce` that runs it (Windows deletes the value when it runs). | Virtual Machine Platform and WSL are left in place: they are shared with anything else that uses WSL. The copy and a leftover `DomovoiSetupResume` value are deleted. |

Not changed: power and sleep settings (the icon's **Keep this PC awake**
only asks Windows not to sleep while it runs), Windows Update, `AutoUpgradeViaMsix`,
Smart App Control, your accounts and files. Setup never touches the
household's own WSL distros or Docker Desktop, and never runs
`wsl --shutdown` as you or any other account. The uninstaller has
DomovoiHost run it once, as `domovoi-svc`, after the distro is gone: WSL
keeps one session, with its own VM, per Windows user and ends only the
caller's (WSL's source, `LxssUserSessionFactory.cpp` and
`LxssUserSession.cpp`), so it stops that account's VM alone and your own
WSL and Docker Desktop keep running.

**Folders other accounts can change.** Setup's helper runs as an
administrator over folders other accounts can rename or make: the media
folder (every account may, under `C:\Users\Public`) and `C:\ProgramData`
(every account may make folders in it). It never checks such a folder by
its path and then opens it again by name to change it, because the folder
could be swapped for a junction in between and the change would land on
the junction's target (security review round 7). Each folder it changes,
makes or removes (`windows/helper/HeldFolder.cs`) is opened once, the link
itself if it is one, without letting anyone rename or delete it while it
is open; it must be a real folder whose final path is the path asked for
(no link anywhere on the way); its access rules are read and written
through that handle; folders inside it, and missing folders on the way,
are made relative to their parent's handle; and an empty folder is
deleted through its own handle (Windows refuses that for a folder with
anything in it). That covers the media step, the uninstall's removal of
Setup's rules and of empty media folders, `C:\ProgramData\Domovoi` and its
folders, the uninstall's `Domovoi-kept-<time>` folder (made with its
administrators-only rules in the same step, refused if the name is taken)
and taking a kept disk back from it, and the destination of **Save logs
for support...** (only its last folder is made, relative to a checked
parent that must exist; never inside ProgramData or a folder named like
the kept data). Under `C:\ProgramData` the check starts at ProgramData's
own real location, so a ProgramData an administrator moved behind a
junction still works; a link at or below `C:\ProgramData\Domovoi` is
refused. A kept disk is taken back only from a folder owned by
Administrators whose rules are its own and let in nobody but SYSTEM and
Administrators, and the disk itself (one name, not a link) is moved
relative to the held folders.

These handle checks are the defence. On top of them, a media folder Setup
made keeps other accounts from renaming or deleting the folder itself;
they still add, change and delete what is in it. Because every account may
write to the root and the six folders, another account can still turn an
EMPTY one into a junction in place; Setup then finds the junction on its
handle and stops with "is a link" instead of following it. The first repair with
this Setup changes a root an older Setup made: it drops the rules the
root inherited from `C:\Users\Public` (every signed-in account could
rename or delete it) and gives it its own, as above; what is inside keeps
working the same for everyone. After an uninstall, a root that still has
files in it stays with those rules: only an administrator can rename or
delete the folder itself.

## Uninstalling

**Settings > Apps > Installed apps > Domovoi > Uninstall.** It removes
everything in the table above, in order: stop the service, unregister the
distro as `domovoi-svc`, delete the service, end anything still running as
`domovoi-svc`, the firewall rules, Setup's media-folder rules and empty
folders, the profile, the account rights, the sign-in entry, the account,
`C:\ProgramData\Domovoi`, the install record, and the program. The window
shows each step as it happens (the status line, the bar, and a list of
what was done). Its record goes to `%TEMP%\domovoi-uninstall-<time>.log`
(that one file stays, on purpose); **Copy logs** on its messages copies it,
with Domovoi's own logs while they are still there, to a new
`uninstall-<date>-<time>` folder in `Documents\Domovoi logs`, and names
that folder.

It works after a half-finished setup, and running it again is safe: it
looks at what is on the PC as well as Setup's install record, and skips
what is already gone.

- **If stopping the service or unregistering the distro fails**, it stops
  before touching the account, the service or any data, says why, and
  Domovoi stays in Installed apps for another try.
- **What Windows still has open** goes at the next restart by itself,
  with nothing for you to do: files in `C:\ProgramData\Domovoi` (Windows'
  delete-at-restart list) and the account's profile (the one-time
  `DomovoiRemoveProfile` task). The uninstall finishes, says so in plain
  words ("A leftover folder from Domovoi's hidden account will be removed
  automatically the next time Windows restarts. There's nothing for you
  to do."), and removes the program. The paths, error codes and the
  task's name are in the window's list of steps and the uninstall's log,
  not in its messages.
- **If something else is left**, it depends on what:
  - Left over but harmless (nothing of Domovoi's data in it, no access
    granted once the account is gone): the service marked for deletion,
    an access rule for the deleted account's SID on a media folder, the
    sign-in screen entry, the resume entry, or the profile or files above
    when even their removal at restart could not be set up. The uninstall
    finishes, names each one in plain words, says they hold none of your
    data, and removes the program; the command or setting that removes
    each by hand is in its log (and in the list of steps). The service
    goes at the next restart by itself.
  - Domovoi's firewall rules, when they can't be removed or listed again
    (1.5.1): the uninstall finishes and removes the program, and says in
    plain words that the rules hold none of your data but still let
    devices on your home network reach those ports, so remove them by hand
    (the command is in its log). Another run of the uninstaller would do no
    better, but it sets up one more try at the next restart: a one-time
    startup task, **`DomovoiRemoveFirewallRules`** (runs as SYSTEM),
    removes Domovoi's rules two minutes after Windows starts (trying up to five times, 30 seconds apart, while the firewall service comes up), unless Domovoi has been installed again
    by then (its own Setup looks after its rules), and deletes itself
    whatever happened. A Windows without the Hyper-V firewall cmdlets, or a rule that
    is already gone, counts as removed, not as a failure.
  - Left over and still active (the account itself, its rights, a
    program running as it): the uninstall keeps Domovoi
    in Installed apps and asks you to restart Windows and uninstall again.
    The **third** run finishes whatever is left and lists it the same way,
    so Domovoi never stays in Installed apps for good.
- **A silent uninstall:** every message also goes to the uninstaller's
  log. `/VERYSILENT` or `/SUPPRESSMSGBOXES` hides the ones that need
  nothing from you (data kept, removed at the next restart); plain
  `/SILENT`, as Setup's own undo runs it, shows them. An uninstall that
  stopped or isn't finished, or that left Domovoi's firewall rules, says
  so under `/SILENT` and `/VERYSILENT` too. Under `/SUPPRESSMSGBOXES`
  (an unattended uninstall) nothing is shown: an uninstall that stopped
  or isn't finished keeps Domovoi in Installed apps, and one that
  finished leaves its exit code at 0 even with firewall rules left (the
  `DomovoiRemoveFirewallRules` task above tries again at the next
  restart), so check the helper's record,
  `%TEMP%\domovoi-uninstall-<time>.log`, for `leftover:` lines (it lists
  each with the command that removes it).
- **The distro's disk, when WSL no longer lists the distro**
  (`C:\ProgramData\Domovoi\distro\ext4.vhdx` is there, but the service says
  there is nothing to unregister), or when the data is kept: the disk may
  hold your database and the server's identity, so it is neither deleted
  nor left in the way: it is moved to
  `C:\ProgramData\Domovoi-kept-<date>-<time>\ext4.vhdx` (administrators
  only), the uninstall carries on, and its last message names that
  folder. Delete it when you no longer need it. That holds even when
  DomovoiHost never recorded the import as finished, and with **Remove
  everything** too (1.5.1). Only Setup's own undo of a first install that
  failed may let such a disk go with `C:\ProgramData\Domovoi`, and only
  when that install brought nothing back and **Keep my data** wasn't
  asked. A Setup that brought back data kept from the last install
  records it in the install record (`adopted_kept`) before it moves the
  disk; from then on, while WSL no longer lists the distro (its import
  failed, say), every uninstall keeps that disk. Once DomovoiHost has
  recorded the disk imported, the next Setup step that looks (when
  Domovoi is ready, or Setup run again) clears `adopted_kept`: the disk is
  then an imported house like any other. On a working install,
  **Remove everything** still removes it with the distro, as you asked.
  Setup's undo of such an install runs as **Keep my data** (and so does an
  undo that finds no readable install record).
- **A disk DomovoiHost set aside** (`ext4.vhdx.unregistered-<time>` in
  `C:\ProgramData\Domovoi\distro`: a disk no import finished, moved out of
  the way before a fresh import) is moved to a `Domovoi-kept-*` folder of
  its own by every uninstall, before `C:\ProgramData\Domovoi` is deleted:
  it may hold a house. Its folder's `kept.json` says whether it is known
  to (brought back from kept data, and set aside after that) or may be a
  half-finished import (a disk set aside before the data came back is
  only a maybe); Setup
  offers kept folders that hold a known house first (a set-aside house
  before one imported after it), newest first (by when the folder's disk
  was last written, not by the time in the folder's name), then the rest. When the
  best one is only a maybe, Setup offers it as "a Domovoi disk that may be
  a half-finished install", not picked: **Start fresh** stays the choice,
  a silent Setup's too. One case it
  can't tell: a house brought back by the 1.5.0 Setup, whose import
  failed and which the 1.5.0 or 1.5.1 Setup, run again, then set aside
  (later Setups carry on with it instead, below). 1.5.0 didn't record that
  it brought the data back, so that disk's folder is marked as a possible
  half-finished import and offered **after** the folder of the
  empty house imported in its place, and Setup offers only that one.
  (Under **Remove everything** the empty house goes with its distro, so
  the set-aside folder is the only one, and Setup offers it.) On
  such a PC, find the house's folder by its `kept.json` (`why` says "set
  aside by DomovoiHost") and run Setup with
  `/usekept="C:\ProgramData\Domovoi-kept-<time>"` to bring it back.
- **A brought-back disk whose import failed** (1.5.1): run Setup again and
  it imports that same disk in place again (the install record says it
  was brought back, so Setup doesn't need the kept folder, which is gone
  by then). A disk the 1.5.0 Setup brought back has no such record; Setup
  knows it by its last job (an import in place, the disk still there and
  never imported), records it as brought back and carries on the same
  way. While such a disk waits, **Your house's identity** offers no kept
  folder over it, only carrying on with it, and a silent Setup carries on
  by itself, even with `/usekept=` naming another folder (that folder is
  left as it is; Setup's log names each kept folder it leaves as it is
  while it carries on) or `/identity=` naming a house identity backup (not used:
  the brought-back disk keeps its own identity, the one its rooms trust). DomovoiHost never sets such a disk aside for a new, empty
  Domovoi: if it can't be loaded, Setup stops saying the data is kept,
  untouched, in `C:\ProgramData\Domovoi\distro\ext4.vhdx`. **If it keeps
  failing** (a damaged disk, or a WSL that can't take it): uninstall
  Domovoi choosing **Keep my data** (the data moves to a kept folder),
  then run Setup and don't bring the kept data back (on **Your house's
  identity**, pick **Start fresh**; a silent Setup picks the kept data by
  itself, so run this one by hand). The kept folder stays for a later
  try. **Remove everything** keeps this disk too, on purpose: while it
  has never loaded, Domovoi can't tell it from your house.
- **Setup's own undo can leave a kept folder:** a disk DomovoiHost set
  aside during that install (its own fresh import, killed midway) is kept
  like any set-aside disk, in a `Domovoi-kept-*` folder whose `kept.json`
  says it may be a half-finished import, a few GB. Delete the folder if
  you don't need it; Setup offers it only after any folder that holds a
  known house.
- **Remove everything and a disk WSL no longer lists:** if WSL no longer
  lists the distro but its disk is still there, a disk that was never
  imported, or that came back from kept data, is moved to a
  `Domovoi-kept-*` folder even under **Remove everything**, and the
  uninstall says where.

**Keep my data, or remove everything** (1.5.0). The uninstaller asks first:

- **Keep my data (recommended)**, the default. DomovoiHost stops Domovoi's
  Linux system without unregistering it (start parameter `release-keep`)
  and ends its account's WSL session; the uninstaller then moves the
  distro's disk, with the database, settings and the house's identity, to
  `C:\ProgramData\Domovoi-kept-<date>-<time>\ext4.vhdx` (administrators
  only), and its last message names that folder. Everything else in the
  table goes as before; the distro's registration goes with the hidden
  account's profile. Installing Domovoi again offers to use it
  ([Reinstalling without losing your rooms](#reinstalling-without-losing-your-rooms)).
  Delete the folder if you won't install Domovoi again.
- **Remove everything** deletes the database, history, voice profiles and
  the house's identity with the distro (`wsl --unregister`), after a second
  confirmation; every room must then be set up again after a new install.
  Setup's own undo of a failed first install, when you answer Yes,
  removes everything (`/KEEPDATA=0 /SETUPUNDO=1`; Setup never offers it
  over an existing Domovoi). Any other silent uninstall keeps the data,
  `/KEEPDATA=0` included.

To see what uninstall would do: add `--keep-data` to the dry run below for
the default.

To see what uninstall would do without doing it, from an administrator
prompt: `"C:\Program Files\Domovoi\DomovoiSetupHelper.exe" uninstall --dry-run`.

### Reinstalling without losing your rooms

Every room is set up to trust this house's **identity**, a key the server
makes on its first start and keeps inside Domovoi's Linux system. A plain
new install makes a new one, and the rooms then refuse it: they show a
teal light and say "my server has changed" instead of connecting. Setup's
page **Your house's identity** (after the media folder; not shown when
Setup repairs or updates an install) brings the old one back:

- **Use the data kept from the last install (recommended)**, picked when
  Setup finds a `C:\ProgramData\Domovoi-kept-<time>` a keep-data uninstall
  left (administrators only, owned by Administrators, not a link; the best
  one: known houses first, newest first by when its disk was last
  written; the page shows that time and the disk's size, in MB below
  1 GB). Setup moves its disk into
  `C:\ProgramData\Domovoi\distro` (its access rules reset to that folder's,
  for the new hidden account), removes the emptied kept folder (its
  `kept.json` is all that is left; anything else in it and the folder
  stays), and DomovoiHost imports it in place (`wsl --import-in-place`) instead of the
  Ubuntu image; `provision.sh` then repairs and updates it like any
  existing install. The database, settings and identity come back, and the
  rooms reconnect by themselves. Its checkout is the earlier install's, so
  it updates from there (Settings > System > About & updates).
- **Restore the house identity from a backup file**: the file from Settings
  > System > About & updates > **Download house identity backup** on the old
  install. Setup checks its shape and shows its fingerprint; DomovoiHost
  copies it into the distro, root-only, and `provision.sh --restore-identity`
  checks the key pair and installs it before Domovoi first starts (a file
  that isn't a working key stops the install). The rooms reconnect; the
  database starts fresh. Setup keeps a copy in `C:\ProgramData\Domovoi\host\in`
  (administrators and the hidden account only) until the install is
  uninstalled; keep or delete your own copy as you would a private key.
- **Start fresh**, the default when nothing was kept, or when the only kept
  folder may be a half-finished install (then offered in those words, not
  picked).

After a restart in the middle of Setup the choice carries on (`/usekept=`,
`/identity=`).

## The tray icon

`DomovoiTray.exe`: Domovoi's cat beside the clock (it may be under the
**^** arrow; drag it out to keep it in sight). It runs as whoever is signed
in, never as an administrator, and starts at every account's sign-in. The
dot on the cat says how Domovoi is: green running, amber starting or
updating, grey stopped, red a problem; hovering says it in words, and
Windows shows a notification when Domovoi stops or comes back (not while it
restarts for an update). It reads only what needs no password: the
`DomovoiHost` service's state, the dashboard's `/api/health` and the
core's `/v1/alive`; nothing new is opened on the server for it.

Right-click it for the menu; double-click opens Domovoi. While an update
asked for from another device waits, a single click finishes it.

| Item | What it does |
|---|---|
| **Open Domovoi** | `http://127.0.0.1:6369` (not `localhost`: a browser tries `[::1]` first, where Domovoi doesn't listen and another program could). |
| **Open on this network** | The dashboard at this PC's address on your home network (the address of the adapter that leads to the router; with several, one entry each). |
| **Open as domovoi.local** | The dashboard by this PC's [network name](#the-network-name), when DomovoiHost holds one. |
| **Copy address** | That address, to paste into a message. |
| **Show a code for your phone** | That address as a QR code: point the phone's camera at it. |
| **User manual** | The dashboard's manual (`#manual`). |
| **Prepare a room's SD card...** | The card helper, below. |
| **Memory: using A of B GB · change...** | A is what Domovoi's virtual machine holds now (programs, AI models and file cache, about what Task Manager shows as **VmmemWSL**), B its limit; "Memory: up to B GB" while Domovoi isn't running. Opens the same slider as Setup's memory page, with **Save** and **Save and restart Domovoi...**; see [How much of this PC Domovoi may use](#how-much-of-this-pc-domovoi-may-use). A second line, "Restart Domovoi to use B GB", shows while Domovoi still runs on another size. Not shown until DomovoiHost reports it (1.6.0 and later). |
| **Keep this PC awake** | On by default: Windows doesn't put the PC to sleep while the icon runs (the screen may still turn off). The line under it says, from the power plan (never changed), whether Windows would still sleep it when nobody is signed in. |
| **Start with Windows** | This account's sign-in start, on by default. |
| **Update Domovoi...** | The whole update, both halves, behind one administrator's permission prompt ([Updates and the release channel](#updates-and-the-release-channel)). It reads **Finish updating Domovoi...** while the dashboard has asked for the Windows part; the icon then wears a blue **!** and a click on it does the same ([A request from another device](#a-request-from-another-device)). |
| **Save logs for support...** | Domovoi's logs are administrators-only: Windows asks for permission, then Setup's helper copies them to a new folder in `Documents\Domovoi logs` (`install-<date>-<time>`), blanked as **Copy logs** does, the icon's own log goes in with them, and Explorer opens that new folder. Without Setup's helper on the PC (or when Windows' permission is refused or the copy fails) only the icon's log is copied, straight into `Documents\Domovoi logs`, and that folder opens. |
| **Reset the admin password...** | Windows asks for an administrator, then a window shows a one-time code for the dashboard on this PC; see [Forgot the admin password](#forgot-the-admin-password). |
| **Restart Domovoi...** | Asks first, then Windows asks for an administrator, then `Restart-Service DomovoiHost`: for when the dashboard itself can't be reached. |
| **Hide this icon** | Hides it until the next sign-in; Domovoi keeps running, and so does **Keep this PC awake**. **Domovoi** in the Start menu brings it back. |

### Another program on Domovoi's ports

While Domovoi is stopped or restarting, another program on the PC could
answer on port 6369 or 6370 in its place. Before the icon (or Setup's
helper) sends anything on a connection, it looks in Windows' own table of
connections for what holds the other end: Domovoi runs inside Linux and
isn't listed there, a Windows program is. If one is, nothing is sent and
nothing it says is used: the icon reads **Another program is using Domovoi's
port**, the card helper says so, and **Open Domovoi** doesn't open the
page. Restart the PC; if it stays, some program there is set to use that
port. If the connection closes before the icon can tell, that is only
"nothing answered", and it tries again.

Domovoi needs WSL's **mirrored** networking. If WSL runs it in another mode,
rooms and phones can't reach it: a first install stops and says so, and on
an install already there the icon reads **Domovoi's Linux side isn't using
the network mode it needs**. Update Windows and WSL (`wsl --update`), then
restart the PC.

(A program inside another Linux system on the PC, a second WSL
distribution that you or anyone else with an account on it installed, is not
told apart from Domovoi. Nor is a browser you point at the address
yourself.)

### Prepare a room's SD card

Domovoi's Linux system can't see SD cards here, so the dashboard builds the
card's files as a zip and the icon's card helper puts them on the card:

1. Flash a microSD card with **Raspberry Pi OS Lite (64-bit)** in
   Raspberry Pi Imager. When Imager offers to apply OS customisation
   settings, choose **No**.
2. In the dashboard, **Settings > Household > Rooms > prepare a room's SD card**:
   pick the board and the microphone, **Prepare**, then **download for the
   card helper**. Keep the setup network password it shows on screen.
3. **Prepare a room's SD card...** in the icon's menu. It picks the newest
   `domovoi-satellite-overlay*.zip` in Downloads (or **Browse**), checks it
   (its size and shape, then that the Domovoi on this PC signed it: every
   file in the zip is listed in a manifest signed with the house's identity
   key, checked against the key the dashboard reports; then every file
   against that list, which takes a moment and can be stopped with **Stop
   checking**), and **refuses** anything else: a zip from elsewhere, one that
   was changed, one built before this signing (build it again), one over
   1 GB, or any zip
   while Domovoi isn't answering (**Check again**). Then it lists only removable
   drives that look like a freshly flashed Raspberry Pi card (never a hard
   disk or the Windows drive), asks for the setup network password, writes
   the card, reads everything back to check it, and offers **Eject**.
4. Put the card in the Pi and switch it on. Join its setup Wi-Fi from your
   phone, then approve it in **Settings > Household > Rooms**.

It writes exactly what a server that can see the card writes
(`domovoi/satellite_media/overlay.py`, checked byte for byte by the tests):
the zip's `domovoi` folder and `userconf.txt`, `domovoi/ap.json` with the
password, Domovoi's block at the end of `config.txt` and its words at the
end of `cmdline.txt`'s one line, each added once (a card prepared before
keeps its bytes). `config.txt` and `cmdline.txt` are written last, so a
card pulled out halfway doesn't start Domovoi's setup without its files.
Nothing is formatted or deleted. A card that already runs another
first-boot script (Imager's customisation adds one) is refused: Domovoi's
setup would never start on it.

By hand instead, the zip's `README.txt` has the steps.

### On an install from before the icon

An install made by a 1.0.0-rc1 or rc2 Setup has no icon. Either:

- **Run the newer Setup over the install** (a repair: the database,
  settings and Domovoi's code stay as they are), or
- **Run `DomovoiTray.exe` on its own**, from the release page (its line
  is in `SHA256SUMS`). It copies itself to
  `%LOCALAPPDATA%\Programs\Domovoi`, a folder only your account can
  change, and starts from there at each of your sign-ins (value
  `DomovoiTray` under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`;
  **Start with Windows** turns it off). Each account that wants the icon
  runs it once. A later Setup with the icon takes over and removes these
  copies.

Uninstalling (keeping the data) and installing again also works: Setup
offers the kept data, so nothing is lost.

### For developers

`DomovoiTray.exe --web-url URL --core-url URL --service NAME` (and
`--profile`, `--downloads`, `--fake-card DIR`, `--grace SECONDS`,
`--snapshot DIR`; `windows/tray/Options.cs` lists them) points the icon at
a throwaway Domovoi. Any of them makes it a developer run: its own
settings key (`HKCU\Software\Domovoi\TrayDev\<profile>`), its own
single-instance name, no sign-in registration, and no real drive listed by
the card helper (only `--fake-card` folders). Never point one at a
household's install, and never use **Restart Domovoi** with a real
service name in a test.

## Printers and scanners

Domovoi prints to and scans from printers on your home network (AirPrint,
IPP Everywhere and Mopria printers, eSCL scanners): **Settings > Household > Printers &
scanners**. A printer on a USB cable, or one that needs its maker's driver,
isn't supported on any host. Nothing here needs the internet.

Domovoi finds them from inside the distro: a three-second multicast (mDNS)
look when the page opens or you press **Look again**, which then also
sweeps your home network for printers. WSL's own firewall rule already lets
the answers in, so Setup adds no rule for it. The line under the list says
how the last look found printers ("by multicast", "by unicast", "by
sweep"); if it never says any "by multicast", multicast doesn't reach the
server on your network, and **Look again** and **Add by address** (which
needs no multicast) still work.

## The network name

DomovoiHost answers to **`domovoi.local`** on your home network, so a
browser on another computer opens `http://domovoi.local` (the short
address) or `http://domovoi.local:6369` instead of an address. The short
address works because the dashboard inside the distro also listens on
port 80, which mirrored networking makes this PC's port 80, and sends
every browser on to 6369; Setup's firewall rule `Domovoi-ShortAddress-80`
lets your home subnet reach it. Setup and each update add that rule only
while the short address is switched on and no Windows program uses port
80, and take it away otherwise; switching it off in Settings removes the
rule at the next update (or now, as an administrator:
`Remove-NetFirewallHyperVRule -Name Domovoi-ShortAddress-80`). When IIS or another Windows program
already uses port 80, the dashboard leaves it to that program and Settings
says "Short address off: something else on this computer uses port 80.";
`domovoi.local:6369` keeps working. Domovoi's Linux system can't do it itself (its distro isn't the
one on the network), so DomovoiHost does, from the moment the service
starts, also while Domovoi restarts or updates: our own small mDNS
responder (`windows/common/MdnsResponder.cs`, the same rules and packets as
the Linux core's `domovoi/lan_name/`) on UDP 5353, beside Windows' own
responder, on the adapter that leads to your router only: an Ethernet or
Wi-Fi adapter by its type, never a vEthernet, Hyper-V, WSL, VPN or Docker
one, and only packets that arrive on it from its subnet are read. Setup's
firewall rule `Domovoi-mDNS-5353` lets the questions in, on Private and
Domain networks only, and while Windows calls that network **Public**
DomovoiHost announces nothing (Settings: `not announced: this network is
marked Public in Windows`; the address still works).

- If something else already answers to `domovoi.local` (another Domovoi,
  a PC called DOMOVOI elsewhere), DomovoiHost takes `domovoi2.local`, then
  `domovoi3.local`, and keeps it after restarts (`host\out\host-state.json`,
  `lan_name`), so bookmarks and rooms don't move about. A PC that is itself
  named DOMOVOI already answers to the name with its own address: Domovoi
  leaves it to Windows (Settings: `answered by this computer`) and looks
  again every minute.
- **Settings > System > Advanced** (under Admin) shows the name and its state; an
  admin changes it or turns it off there. The core writes the request
  `~/.domovoi/lan_name/request.json`; DomovoiHost reads it as the service
  user every 5 s, checks it again, probes the new name, and reports to
  `/var/lib/domovoi-windows/lan_name.json` (written as root; the core
  believes it only while root owns it). A name you type that another device
  holds is never changed: the row says `taken` and the previous name stays.
- Setup's last page and the tray's **Open as domovoi.local** show the name.
  **Copy address** and the phone code keep the address: a phone keeps the
  server it paired with, and a name on the network is no proof of whose
  server it is. Rooms resolve the name and still check the server's key.
- A DomovoiHost from before this feature announces nothing; Settings says
  `not announced` until Setup repairs it.

## Fast transfer's firewall rule

Fast transfer (Friend Houses, "Faster direct connections between friend
houses") sends photos and files straight to a friend house over UDP. Its
helper runs inside Domovoi's Linux system, so a friend's packets have to
get through the Hyper-V firewall in front of it. Setup and each update add
one rule for that, `Domovoi-FastTransfer-<port>`: inbound UDP on fast
transfer's port (6372 unless an admin picked another), from any address,
on Private and Domain networks. Nothing else is opened, and nothing at all
while fast transfer is off.

The rule follows the switch the same way the short address's does: the
core notes whether fast transfer is on, and its port, in
`~/.domovoi/fast_transfer.json`; DomovoiHost reads that as the service
account and keeps it; Setup and every update add or leave out the rule
from what DomovoiHost last read. DomovoiHost isn't an administrator, so it
can't change the firewall itself: turning fast transfer on, off, or to
another port moves the rule at the **next update or Setup run** (to take
it away now, as an administrator:
`Remove-NetFirewallHyperVRule -Name Domovoi-FastTransfer-6372`). Until the
rule is there, a friend house can't reach this one directly. Uninstalling
removes it with every other `Domovoi-` rule.

## Give the PC a fixed address (DHCP reservation)

A fixed address is a convenience, not a requirement. A satellite finds the
server by name first, then at the address that worked last time, and if the
server stays unreachable it searches its own network again, so it follows
the server to a new address by itself. Setup's last page shows the PC's
address and MAC address: if you would rather the address never changed, add
a **DHCP reservation** for that MAC address in your router's settings. Do
the same on a Linux server; it is not specific to Windows.

## Training wake words

**Settings > Voice > Wake words** trains a wake word of your own ("Hey Domovoi")
on this PC, inside the distro, once an admin turns training on there. The
steps, what it costs and the licence of what it makes are in
[`scripts/wake_word/README.md`](../scripts/wake_word/README.md). What this
PC needs for it:

- **Docker's way to the GPU.** WSL hands the distro the PC's NVIDIA cards
  (`/dev/dxg`, and Windows' driver in `/usr/lib/wsl/lib`), but Docker
  Engine in the distro can't use them without the NVIDIA Container
  Toolkit. `scripts/linux/gpu-runtime.sh` adds it, only when the distro
  sees an NVIDIA card: NVIDIA's apt repository with its key checked
  against a pinned fingerprint, the toolkit at pinned versions, the
  `nvidia` runtime in Docker's configuration, and a Docker restart
  (Postgres and the rooms' players stop for a moment and come back by
  themselves). It never installs a Linux NVIDIA driver: the driver is
  Windows'. Setup adds it (`provision.sh`'s `gpu-runtime` step), and
  every **Restart Domovoi** checks it is still in place. A try that failed is not repeated at every Restart: the
  next one is a day later, or at the next Restart after you press **Turn
  on wake-word training** or **Check the GPU and trainer again**. With the
  internet answer **No**, the update downloads nothing, so the toolkit
  isn't installed then. More:
  [LINUX_HOST.md, Wake-word training](LINUX_HOST.md#wake-word-training).
- **Memory.** Training needs the distro to see 24 GB, the line where it
  gets the standard models. By default the distro gets half the PC's
  memory, between 24 and 32 GB (never more than the memory minus 8 GB), so
  that means a PC with about 32 GB or more; below that the card says
  training can't be turned on here, in the PC's terms ("this PC has about
  24 GB"). If you lowered Domovoi's share under 24 GB
  ([How much of this PC Domovoi may use](#how-much-of-this-pc-domovoi-may-use)),
  the card says to raise it.
- **Disk and download.** About 23 GB downloaded, once, and about 32 GB
  more disk the first time (the trainer and its training data), then
  about 0.5 GB per wake word, in the distro's disk
  (`C:\ProgramData\Domovoi\distro\ext4.vhdx`), which grows on the system
  drive. Domovoi can't see how much of C: is free (the distro's own disk
  is a 1 TB virtual one, whatever C: holds), so the card shows no number
  here: it asks you to confirm that C: has at least 40 GB free before it
  turns training on. Look in File Explorer, **This PC**.
- **Time.** About 20 minutes a wake word on the GPU (26 the first time;
  measured on an RTX 4070 Ti SUPER). Generating the synthetic speech fills
  a 16 GB card, so the trainer takes the least busy card, away from the one
  holding the chat model.

Then, as the admin: **Settings > Voice > Wake words > Turn on wake-word training**,
confirm, and wait (about 13 minutes on a fast line: the trainer's build,
then the training data download; you can leave the page). Create a wake word, record at
least 15 clips on a satellite (hundreds for an XVF3800), press **Train**,
and **Push to** a room when it is ready. "Hello Domo", "Hey Domovoi" and
"Domovoi" are three wake words, three models; a satellite listens for one
at a time.

Until the toolkit is in place the card says Docker can't use the
graphics card yet and offers only the processor; **Check the GPU and
trainer again** (or **Try again**) looks again. Once training is set up
for the GPU, a **Train** while Docker can't reach it (the toolkit lost, the card
gone) fails saying so instead of running for over an hour on the
processor. Without an NVIDIA card, training
runs on the processor: about 75 minutes a word on 8 cores, and voice
answers more slowly while it runs. The card says so and asks before
turning training on and again before each **Train**.

## How much of this PC Domovoi may use

Domovoi's Linux side is a virtual machine, and its size is the hidden
account's `.wslconfig` (`memory=`, `processors=`), which WSL reads when
that VM starts. The memory limit can be set in three places, all the same
setting: Setup's memory page, the tray icon's **Memory** item, and
Settings → System → Health → **This PC** (signed in as the admin), which
also shows this PC's memory and processor cores and sets the processor
count:

| | Automatic (the default) | Range | Notes |
|---|---|---|---|
| **Memory** | The installer's share: 10 GB on a PC under 24 GB; above that half the PC's memory, between 24 and 32 GB, never more than the memory minus 8 GB (24 GB PC: 16, 32 GB: 24, 64 GB and up: 32) | 8 GB to the PC's memory minus 4 GB | A warning under 16 GB: the AI models, speech recognition and the rooms' music may not all fit. Wake-word training needs 24 GB. |
| **Processor cores** | All of them (WSL's default) | 2 to all of the PC's logical processors | Fewer cores leave more of the PC to games and work, and make answers and transcription slower. |

**What the limit covers.** A `.wslconfig` belongs to one Windows user and
applies to every WSL distro of that user, because they all run in that
user's one virtual machine. Domovoi's is the `.wslconfig` of its hidden
account, `domovoi-svc`, whose only distro is `domovoi`; so the limit is
Domovoi's alone. Your own `.wslconfig` (in your user folder), your own WSL
distros and Docker Desktop are never changed and keep their own limits.
The catch is that they all share the PC: if you run your own WSL or Docker
Desktop too, that is a second virtual machine with its own limit (by WSL's
default, half the PC's memory), and both together can ask for more than
the PC has. Task Manager shows each as a **VmmemWSL** process; Domovoi's
is the one that runs when nobody is signed in. VmmemWSL counts file cache
too, so it can look bigger than what Domovoi's programs use (the tray's
"using" figure counts the same way).

Inside that limit Domovoi's Linux side has no second, shared limit of its
own, but each of its containers has a ceiling (database 2 GB, search 1 GB, chat
voice mode 2 GB, each room's player 1 GB; the list is in
[LINUX_HOST.md](LINUX_HOST.md#memory-limits)).

**What a lower limit costs.** It leaves more of the PC to everything else.
Domovoi may answer more slowly, it answers fewer requests at once (below),
and larger AI models may not fit: under 23 GB a first Setup installs the
smaller AI models; under 16 GB the AI models, speech recognition and the
rooms' music may not all fit, and Domovoi gets slow; wake-word training
needs 24 GB.

**From the tray icon.** **Memory: using A of B GB · change...** opens the
slider. The tray runs as you, and can't write the hidden account's files,
so **Save** runs Setup's helper (`DomovoiSetupHelper.exe memory --gb N`)
after Windows asks for an administrator; the helper asks DomovoiHost, which
keeps the size as the household's choice and writes `.wslconfig`. **Save
and restart Domovoi...** asks once more ("Should Domovoi restart now?")
before anything restarts, and then DomovoiHost restarts Domovoi's Linux
system its usual way (below): the tray and the helper never run
`wsl --shutdown`, which from your account would stop every WSL distro of
yours. The restart is refused while an update or a restart of Domovoi
runs; the limit is still kept and applies at the next start.

**The newest choice wins.** A choice made on Windows (Setup's page, the
tray) and one made on the card are the same setting. The dashboard's
request stays in the distro after DomovoiHost has read it, so DomovoiHost
takes it again only when it was written after the last choice made on
Windows; the card then shows the Windows choice (`chosen_from` in the
report).

**When it applies.** The VM reads `.wslconfig` only when it starts, so a
new limit applies when Domovoi's Linux system next starts: after Windows
restarts, or at once with **Restart Domovoi now** on the card (Domovoi is
offline for a couple of minutes; the rooms reconnect by themselves). The
card says when Domovoi still runs on the old size. **Restart Domovoi now**
is refused while an update or a Restart of Domovoi runs, and DomovoiHost
checks again itself: a restart for new limits waits until the update has
finished (the card says so), so it never cuts an update off. A restart
asked for more than 15 minutes before DomovoiHost read it (Windows
restarted in between, say) is not done: the VM already starts with the
new size. The dashboard's other
**Restart Domovoi** restarts the services inside the VM and doesn't apply
it.

**The default on a 16 GB PC.** The automatic share there is 10 GB, and
Windows keeps the other 6. It is already tight: Domovoi's programs (the
database, SearXNG, a music player per room, speech recognition, the core
and the dashboard) use between 5 and 10 GB, and the smaller AI models
about 2.5 GB each for the routing and answer models, kept loaded so a
spoken question doesn't wait for them. With less, an AI model may not fit
next to the rest, and answers wait or fail.

**Why 32 GB at most by default.** Domovoi's programs use between 5 and
10 GB, the AI models up to 9 GB more, and wake-word training 24 GB while
it runs. A bigger share mostly fills with file cache, which Windows counts
as used (WSL hands cache back only once the VM idles, which a house
assistant rarely does). Domovoi trims that cache itself, handing back what
is over a few GB every 2 minutes ([LINUX_HOST.md, The file-cache
trim](LINUX_HOST.md#the-file-cache-trim)). A household that wants more
raises it on the card.

**How many answers at once.** The share also sets how many requests the
AI models answer at once, so a spoken question needn't wait behind a chat
reply: one under 24 GB, two from 24 GB, three from 48 GB, and four when
the PC's NVIDIA GPUs have room. Each extra one costs about 1.2 GB of the
share. After setup the core keeps checking inside the VM (its free
memory and its processor cores, so the share above is what counts) and
changes the number while Domovoi runs, restarting the AI models only
while nothing is asking them anything; Settings → Models → **Answers at
once** shows it and can fix it at 1, 2 or 3
([CPU_HOST.md, "Answers at once"](CPU_HOST.md#answers-at-once)).

**How it reaches the PC from Windows.** Setup passes a moved slider to the
helper's `job --memory-gb N`; the job carries it with an id, and
DomovoiHost takes it once per id before it writes `.wslconfig` (a first
install starts with it). The tray's helper call is a one-off request in
`host\in` (verb `memory`), which only an administrator can write.
DomovoiHost keeps the choice in `host\out\host-state.json` (`limits`,
`limits_from`, `limits_windows_at`) and tells the tray in
`host\out\memory.json` every 30 seconds: this PC's memory, the range,
the automatic share, the limit in `.wslconfig`, and, while Domovoi runs,
the VM's `MemTotal` and `MemTotal - MemFree` from `/proc/meminfo` (read as
the service user).

**How it reaches the PC from the dashboard.** The dashboard can't write a Windows file, and
nothing inside the distro can either. The core writes the admin's choice
to `~/.domovoi/hardware_limits/request.json` in the distro; DomovoiHost
reads it every 30 seconds, as the distro's service user, checks it (two
whole numbers or automatic, inside this PC's bounds) and writes
`.wslconfig`. It reports the PC's memory, cores and the limits back to
`/var/lib/domovoi-windows/limits.json` as root, which is what the card
shows. [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#the-file-cache-trim-and-the-windows-ceiling)
says why this is safe.

**Which build.** The card comes with the Windows side of 1.1.0 and
later. An older install gets it when its Windows side updates
([Update Domovoi: both halves](#update-domovoi-both-halves)); that also
writes the current default share into `.wslconfig`, unless you set your
own. Until then the card isn't shown.

**A Linux server** has no such ceiling in Domovoi: its programs share the
machine with nothing Domovoi manages, and the card isn't shown there.

## Media folders

Inside Domovoi's Linux system the media folders are mounts such as
`/srv/media/music`: lines in the distro's `/etc/fstab` that `provision.sh`
writes from the folder chosen in Setup (default `C:\Users\Public\Domovoi`,
with `Music`, `Pictures`, `Videos`, `Documents`, `Audiobooks` and
`Podcasts` in it).
Nobody can open those Linux paths, so **Settings → Household → Media
folders** shows the Windows folders instead (`domovoi/media_folders.py`,
`windows/common/MediaFolders.cs`):

- **Where they are.** Each kind's Windows folder, with **copy path**.
  DomovoiHost tells the Linux side the folders every 30 s
  (`/var/lib/domovoi-windows/media.json`, written as root; the core believes
  it only while root alone owns it and its folder, like `limits.json`). With
  a Windows side older than 1.2.0, the page reads the same folders from
  the distro's `/etc/fstab` and offers neither of the two actions below.
- **Podcasts on an install from before 1.2.0.** Those installs had no
  `Podcasts` folder: downloaded episodes stayed inside Domovoi's
  Linux system (`~/.domovoi/podcasts`, growing its virtual disk, which
  never shrinks). The Setup or update that brings 1.2.0 or later makes
  `Podcasts` beside the other folders (in the media folder Setup knows, or
  in the one chosen from the dashboard; no other folder moves), and
  `provision.sh` moves the episodes before Domovoi uses it: it copies them
  into the folder as Domovoi's account (a file already there at the same
  size counts as copied; one there at another size is never overwritten),
  checks every file arrived at its size, and only then points
  `PODCASTS_DIR` at `/srv/media/podcasts`. If the folder isn't connected,
  isn't writable or the copy fails (a full drive, say), `PODCASTS_DIR` stays
  where it was, the episodes keep playing from there, the setup log says
  why, and the next Setup or repair tries again (from the files already
  copied). A `PODCASTS_DIR` you set yourself is kept, with a warning, and
  nothing is copied. At its next start the core points each episode's
  record at its copy (the database keeps full paths), copies over an
  episode it finished downloading after the move, and removes an old copy
  only once the new folder holds the same bytes and no record names it
  (`domovoi/podcast_relocate.py`). Until the move has happened the page
  shows Podcasts as kept inside Domovoi.
- **Open on the Domovoi PC**, shown only in a browser on that PC while
  Domovoi's icon runs there. DomovoiHost runs as a hidden account and
  can't open a window on your desktop, so the tray does: the page names a
  kind (never a path), the tray (polling the core over loopback every
  5 s, in the session at the PC's screen only, one tray claiming it) looks
  it up in DomovoiHost's own list (`host\out\media-folders.json`, which
  DomovoiHost lets the household's accounts read) and opens File Explorer
  there, but only for a folder that exists, on a drive of this PC, with no
  link (junction or symbolic link) in its path and not a system or profile
  folder. From another device the page shows the path to copy and says
  the folders are on the Domovoi PC.
- **Move the media folders** (admin, the security tier). Type another
  folder on the Domovoi PC (say `D:\Media`) and confirm. Within 30 s
  DomovoiHost reads the request (as the service user, a bounded file it
  treats as data) and checks the folder on Windows: a local drive
  formatted NTFS, not a network folder, not inside Windows, Program Files,
  ProgramData, a profile's AppData, not the Users folder or a profile
  itself, nothing holding one of those, no link in its path, at most 200
  characters. It makes the six folders where missing (a root it makes
  lets the household read and write it, as Setup's does), proves its
  account can write each, rewrites the media block of the distro's
  `/etc/fstab`, and restarts Domovoi's Linux system so the mounts and the
  rooms' music players use the new folders (a couple of minutes offline;
  the core makes each room's player again after the move). The same rules
  as the limits' restart apply: at most one restart every 10 minutes
  (limits and folders together), never while an update or Restart of
  Domovoi runs (it waits), and a request older than 15 minutes is dropped.
  A folder that fails a check is refused with the reason on the page, and
  nothing changes.

  **Your files are not moved.** The old folder stays exactly as it is, and
  the page says where it is. Copy your files into the new folder first,
  then switch: Domovoi forgets an audiobook's place and a queued song
  whose file it can't find when it next looks, so switching to a folder
  that is only half copied loses those. Delete the old folder's files
  once Domovoi plays from the new one. A copy-then-switch inside Domovoi would mean a
  long, unattended copy of possibly hundreds of gigabytes by a service
  account, with a full drive or a removed USB disk halfway through, and a
  choice about every file that is in both places: a household can do that
  more safely by hand, and nothing is ever lost by leaving the old folder
  alone.

  **What it changes on Windows, and the boundary.** This lets Domovoi's
  Linux side (an admin in the dashboard, or a compromised Domovoi) choose
  which of the folders Domovoi's account can reach get mounted, with no
  Windows administrator approving it. What it can't do is the checks
  above: no system, program or profile folder (by its long name too; short
  names like `PROGRA~1` are refused), no link, nothing the account can't
  write. Domovoi's account can only make folders where any standard
  account may, and it changes access rules only on folders it has just
  made. A folder it can't write is refused (run Setup again and choose it
  there: Setup, as administrator, gives Domovoi access). The distro's
  mounts run as that account anyway, so it reaches nothing new.
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#the-media-folders-channel-windows-install)
  has the whole channel.

  **If a move is cut off** (Windows restarts in the middle, say), the page
  says it was interrupted and you can ask again; a folder that becomes a
  link, or turns out to be a system folder, is dropped at DomovoiHost's
  next start and Domovoi goes back to Setup's folder.

  **Going back to an older Domovoi for Windows** (running an older
  `DomovoiSetup.exe`) puts Setup's own folder back at its repair. The page
  then shows what is mounted and offers neither action until the newer
  Windows side runs again. The choice is kept in
  `C:\ProgramData\Domovoi\host\out\host-state.json`; a repair from Setup
  that keeps Setup's own answer keeps it, while a Setup run where you pick
  another folder wins. Uninstall leaves folders made this way and their
  rule for the deleted account in place (harmless once the account is
  gone, like the ones in the table above), and never deletes a file.
- **Linux servers** show each folder's path with **copy path**; Music
  and Videos change in place, and the server refuses a folder that isn't
  there or that its service user can't read. The rooms' music players are
  made again on the new music folder at the next restart.

All of this needs the Windows side of 1.2.0 or later: an update of the
Linux side alone doesn't bring it
([Update Domovoi: both halves](#update-domovoi-both-halves)).

## The trust boundary on a shared PC

**Give children a standard Windows account.** Any Windows administrator on
this PC can [reset Domovoi's admin password](#forgot-the-admin-password).

On a dedicated Linux box, "this computer" means the server alone. Here it
means everyone who signs in to this PC. With WSL's mirrored networking,
**every program of every Windows account on the PC** can reach the
services the distro keeps to itself: Postgres on 6432 (password-protected),
Ollama on 11434, each room's MPD control port from 6650 and the web search
service on 6888 (none of those three needs a password).

The core and the dashboard don't trust such a program more than a device
on your network: an `X-Forwarded-For` from `127.0.0.1` is ignored, so it
can't pose as other addresses to get around the sign-in throttle. The
dashboard proves its own requests to the core with a secret it keeps in
the service account's `~/.domovoi/web-hop-secret`, made by itself the
first time it's needed; there is nothing to set up. A proxy or tunnel you
run on this PC in front of the dashboard isn't told apart from the PC
itself: everyone who comes through it shares one sign-in throttle. Calls
and kids' room listen-in are for the home network only: a proxy or tunnel on
this PC that labels its callers (`X-Forwarded-For`, as most HTTP ones do)
can't make an outside caller look at home; one that adds no header behaves as
before this update.

Ollama, MPD and web search are **still open to every account** (planned:
move them to an address Windows can't reach). So treat every account on
this PC as inside your household's trust boundary, and don't install this
build on a PC that people outside the household sign in to.

## When something goes wrong

Logs are in `C:\ProgramData\Domovoi\logs` (administrators only). The
**Copy logs** button on Setup's error pop-ups, on its last page after a
failure, and on the uninstaller's messages copies them to a new folder in
`Documents\Domovoi logs` (of the account that ran Setup), named
`install-<date>-<time>` or `uninstall-<date>-<time>`; Setup and the icon's
**Save logs for support...** open that new folder, the uninstaller names
it:

| File | What |
|---|---|
| `install.log` | Every change Setup's helper made. |
| `host.log` | DomovoiHost: the import, the holder (`wsl.exe -d domovoi --exec sleep infinity`), restarts, requests, the ports it waited for. |
| `provision.log` | Everything `provision.sh` printed, including its `@@DOMOVOI` progress lines. When the start fails it also holds `systemctl status` of `domovoi-db`, `domovoi-core` and `domovoi-web` and their last 200 journal lines, so it names the real cause (a port already taken, a migration that failed); when the database is the cause, also the Postgres container's state and its last 100 log lines (passwords blanked). |
| `host-status.json` | (in the copy) What DomovoiHost last reported to Setup. |
| `core.log` | The journal of `domovoi-core` and `domovoi-web` inside the distro: the last 72 hours, or since the core last started when that is earlier, at most 5000 lines each (the newest of them, and the newest 2 MB of each). DomovoiHost copies it out to `logs\core.log` once Domovoi is ready and every 10 minutes after; Setup's **Copy logs** and the icon's **Save logs for support...** ask it for a fresh copy first and wait up to 30 seconds. When it can't give one (Domovoi's Linux system isn't running, WSL doesn't answer within 15 seconds) the copy starts with a `NOTE:` line saying why and when the last copy was made; with no copy at all, the file is that one line. The uninstaller's copy takes the last copy as it is. |
| `core-watchdog.log`, `core-watchdog.log.1`, `core-faulthandler.log` | The core's own record of a freeze ([LINUX_HOST.md, The loop watchdog](LINUX_HOST.md#the-loop-watchdog)): each stall's reason with every thread's stack and the event loop's tasks, and what faulthandler wrote when it ended a frozen core. They live in the service user's `~/.domovoi/logs` inside the distro, where the journal doesn't keep them whole; DomovoiHost reads them as that user (never as root) with `core.log`, at the same times, the newest 2 MB of each, every line blanked, into `logs\`, and the copy takes at most 4 MB of each. A file the distro doesn't have (no freeze yet) isn't in the copy. |

Setup's own record of the changes it made is `C:\ProgramData\Domovoi\state\install.log`
(administrators only; `domovoi-svc` can't write there).

None of them is given the account's password or the setup code: the code
travels from the distro to Setup encrypted to a one-time key Setup holds
in memory. Beyond that, passwords, tokens and setup codes are blanked as
far as Setup can recognise them, once when a line is written and again in
the copies: anything shaped like a setup code, what comes before the `@` of
an address (`scheme://user:password@host`), the value of a key that names a
password, token, secret or API key, and `Authorization` / `Bearer` values.
That is a pattern match, not a guarantee: look through the copies before
you share them.

- **Setup stopped partway:** run Setup again; it carries on, and
  `provision.sh` resumes where it stopped. Over an existing Domovoi, a
  Setup that stops keeps Domovoi and its data as they were, and starts it
  again if it was running. A first install that stopped can also be uninstalled, which
  undoes a half-finished setup too. On a Domovoi that was already running, the tray
  icon's menu and the dashboard's Version card say a Setup didn't finish,
  where and why, until one does.
- **Setup run again "didn't update Linux":** by design. Setup over an
  existing install updates the programs on Windows and repairs the Linux
  system, but leaves the server's own code where the dashboard's updates
  put it (`provision.sh`: "the checkout exists; left where it is"). Its last
  page says so when that is what happened (the commit it found isn't the
  one this Setup pins). The server's code updates with **Update Domovoi**
  in the tray icon's menu or in Settings > About & updates.
- **Windows updated WSL** (the icon says *Domovoi stopped: Windows updated
  WSL, starting again…*; or *WSL stopped, starting again…*): Windows
  Update installs new WSL versions by itself, and the install stops every
  WSL virtual machine and WSL's own service. Nothing to do: DomovoiHost
  keeps running, waits for WSL, and starts Domovoi's Linux system again
  (the `.wslconfig`, the distro, the health check), usually within a minute
  or two of the install finishing; rooms and phones reconnect by
  themselves. While an install runs it doesn't touch `wsl.exe` at all (it
  sees Windows Installer's busy flag), then looks again after 5, 10, 20, 30
  seconds and every minute after (after 30 minutes of Windows Installer
  being busy it asks WSL anyway: another product's install can hold it that
  long); `host.log` says *Domovoi is down* and *WSL answers*. The same wait
  covers a start that fails for another reason (at boot, or after a restart
  for new limits): DomovoiHost keeps trying, on the same backoff, and the
  icon says *Domovoi didn't start; trying again…* (a first install that
  fails still waits for Setup, which shows why). A Windows side older
  than 1.1.0 doesn't come back by itself after a WSL update: update its
  Windows side, and meanwhile use **Restart Domovoi** in the icon's menu,
  or `Restart-Service DomovoiHost` from an administrator PowerShell.
- **An update stuck on a release-candidate install** (before 1.0.0):
  **Pull** says `index.lock: File exists` (an earlier update was cut off
  and git left its lock behind), or `unable to unlink old
  'domovoi/searxng/settings.yml': Permission denied` (the search helper's
  container had taken over its settings folder). Those builds can't fix
  either from the dashboard. In the second case the pull stopped after
  writing part of the update, so until it is repaired don't press
  **Restart Domovoi** or restart Windows if you can avoid it: Domovoi would
  start from half-written code. Run a newer Setup over the install (a
  repair, as above): its `provision.sh` removes the stale lock, gives the
  folder back, and puts back the files the stopped pull had written. Then
  **Pull** and **Restart** as usual, in that order. If the repair stops,
  answer **No** when it offers to remove what it changed: "Yes"
  uninstalls, and the uninstall deletes the database. From 1.0.0 on,
  Domovoi cleans both up by itself and the Version card says so
  ([LINUX_HOST.md, An interrupted update](LINUX_HOST.md#an-interrupted-update),
  [The search helper's folder](LINUX_HOST.md#the-search-helpers-folder)).
- **The uninstaller stopped:** read its message and the log it names. The
  most likely cause is WSL itself (being updated, or not answering): wait,
  or restart Windows, then uninstall again. If it says the service is
  missing, run Setup again to repair it first.
- **A port pop-up:** stop the program or container named, or move it to
  another port, then **Retry**. Docker Desktop can keep running. It can
  come during the install too, right before Domovoi starts: then Setup
  carries on by itself once the port is free.
- **The dashboard doesn't open:** the tray icon's dot and tooltip say
  what Domovoi is doing (starting, stopped, or which part isn't
  answering). **Restart Domovoi...** in its menu restarts it, and **Save
  logs for support...** copies the logs, both with an administrator's
  permission.
- **The browser shows an old dashboard, or claiming the admin account
  fails** ("X-Requested-With header required"): an earlier Domovoi's
  service worker is answering from its cache. Use **Open Domovoi** on
  Setup's last page: its address gets past that cache, today's dashboard
  loads, and its worker replaces the old one at once (any later visit to
  `http://127.0.0.1:6369` is current too).
- **The setup code expired, or you lost it before claiming the admin
  account:** run Setup again. It restarts Domovoi and shows the code on its
  last page (a new one if the old one expired). Nothing else changes.
- **Everything offline, the dashboard up** (the satellites and the phone
  app can't reach Domovoi, the dashboard says the server isn't
  answering): the core inside the distro has frozen. It notices by itself
  and restarts within a minute or so; if it hasn't, an admin gets
  **Restart the core** on Settings > System > About & updates, Settings > Household > Rooms and Home
  ([TROUBLESHOOTING.md](TROUBLESHOOTING.md#everything-offline-dashboard-up)).
  The distro runs the same units and the same loop watchdog as a Linux
  server ([LINUX_HOST.md, The loop watchdog](LINUX_HOST.md#the-loop-watchdog)):
  `provision.sh` installs the `Type=notify` core unit with `WatchdogSec=`,
  and keeps the distro's journal on disk, so the record of a freeze
  survives a restart of the PC (a 1.0.0-rc1 install gets the
  `Type=notify` unit at its next run of Setup). By hand, from
  an administrator PowerShell, `Restart-Service DomovoiHost` stops
  Domovoi's Linux system and starts it again, core included (the distro
  is the hidden account's, so your own `wsl` doesn't list it).

### Forgot the admin password

You can reset it from the PC that runs Domovoi:

1. Right-click the Domovoi cat by the clock and choose **Reset the admin
   password...**. Approve Windows' permission prompt, then answer **Yes**.
2. A window shows a code of 12 letters and numbers.
3. On the same PC, open `http://localhost:6369`, go to Settings, choose
   **sign in**, then **Forgot password?**.
4. Type the code and a new password (10 characters or more).

The code works once, for 15 minutes, and five wrong tries end it. **Your old
password keeps working until the new one is set.** Phones and rooms stay
connected; other admin sign-ins end, and so does a phone's day of admin.
Signed-in admins see a notice for a week (one admin's **dismiss** takes it
down for all), and every reset stays listed for admins under Settings →
Household → Phones & browsers and Settings → System → About & updates. A PC
with no screen: use Remote Desktop.

**Who can do this: any Windows administrator on the PC.** Give children a
**standard** Windows account, which Windows asks for an administrator's
password. With Windows' permission prompts (UAC) turned off there is no
prompt. A program already running as you with administrator rights is not
stopped, and neither is something that can see your screen or keyboard while
you reset: it could use the code first. The window draws the code instead of
writing it as text, so other programs can't simply read it (and a screen
reader can't either). Only a browser on this PC can finish: a phone, or this
PC's network address, is refused. If the page looks odd, or Domovoi was
restarting, start again.

If someone else may know your password, also press **Rotate** on the
household token and check the devices under Phones & browsers.

## Not in this build

- The always-on supervisor (health checks and recovery, firewall sync when
  the network changes, the port watch, the media watcher, backups). Until
  then nothing re-checks the subnet in the firewall rules if the PC moves
  to another network.
- Power settings: Setup doesn't change them. The tray icon's **Keep this
  PC awake** keeps the PC up while someone is signed in; with nobody signed
  in Windows sleeps it as its power plan says (the icon's menu says when),
  and a sleeping PC takes Domovoi offline.
- The server PC as a room (a satellite on the same PC).
- Whether everything starts before anyone signs in after a reboot, and
  whether the GPU is used then, is still being proven.
- Code signing (on hold): see [Unsigned](#unsigned).
- The optional details page after the internet question (town, state,
  AcoustID key); set them in the dashboard.

## Updates and the release channel

Setup installs the pinned commit (`DomovoiCommit`), and the dashboard's
updates (the Linux side's; the Windows side's are below) then follow a release channel (`DomovoiChannel` in `pins.iss`,
handed to `provision.sh` as `--track-branch`; the channels are described in
[LINUX_HOST.md, Release channels](LINUX_HOST.md#release-channels)):

- **`stable`**, on a release build: Domovoi's releases only. Settings >
  System > About & updates (and, when the house's internet answer is Yes,
  Home) says when a newer release is out; nothing updates until an admin
  presses **Update**.
- **`main`**, on a build pinned to a commit that is not a release: every
  change, as it lands.

An install made by a release candidate's Setup follows `main` until an
admin switches it to `stable` on the Version card; nothing switches by
itself.

Before it reports success, DomovoiHost checks that the commit the first
install checked out is one Setup pinned (`provision.sh` also refuses a
`--ref` that resolves anywhere else), and fails the install closed
otherwise. Repairs of an install that passed that check keep whatever the
dashboard's updates moved it to.

### Update Domovoi: both halves

A Windows install has two halves. The **Linux side** (Domovoi inside the
distro: its code, libraries, database and room players) updates exactly
as on a Linux server, through the update unit, as root. The **Windows
side** (`DomovoiHost.exe`, the tray icon and the room installer this
server hands out) changes only when a newer `DomovoiSetup.exe` repairs the
install, which keeps your data. **Update Domovoi** does both:

- **In the dashboard** (Settings > System > About & updates): one press,
  one question. Domovoi pulls the latest code, then restarts with it
  through the update unit (backup, dependencies, migrations, health check,
  roll back on failure). Then, when the release the Linux side now
  includes has a newer Windows side, it asks the tray on the PC for the
  Windows part. With the dashboard open **on the PC itself**, Windows'
  administrator prompt appears next. From **another device** (a phone, a
  laptop), the request waits for someone at the PC, and the tray keeps it
  in sight until it is handled ([A request from another device](#a-request-from-another-device)):
  click the icon or its notification, and Windows asks for permission
  there. Meanwhile the card says **Waiting for someone at the PC**, with
  when it was asked, and either that the Domovoi icon on the PC **has seen
  it** (and when), that it is running but hasn't said so (a tray before
  1.2.1), or that it **isn't running** (nobody is signed in on the PC, or
  the icon was closed; no tray heard from for two minutes, which a core
  restart doesn't forget): sign in on the PC to finish. **Cancel request**
  withdraws it until someone at the PC starts it (a started step carries
  on, so there is no button for that); once someone has, the card says so
  and shows how it went. When only the Windows side is behind, the card says **Windows
  side is behind** and **Update Domovoi** is the only button (no **Check
  for updates** beside it): it checks first, and takes the Linux side along
  when that is behind too, else asks the PC for the Windows part alone.
- **Twice, or from two places**: a second press while the PC hasn't
  finished joins the first (the card says the PC has been asked already),
  so one Windows prompt at most, and a declined prompt leaves nothing
  queued behind it. With several accounts signed in, only the first tray
  to claim the request runs it. A second Setup refuses while one runs
  (`SetupMutex`). A press while the Linux side is already updating says
  **already updating** and follows that run.
- **In the tray menu**: **Update Domovoi...**, one confirmation, then
  Windows' administrator prompt, then both halves: the Linux part first
  (inside the elevated program, before anything on Windows changes), then
  the Windows part when a newer one is out. When the Windows part only
  became needed because of the code the Linux part pulled (a release
  tagged since the last update), the tray reads the state again once the
  Linux part is done and goes on to the Windows part, with a second
  Windows prompt (a tray older than this change stops after the Linux
  part: finish with **Update Domovoi** in the dashboard). The card never
  shows the Linux part alone as the Windows side updating. The tray has no
  admin password: the Windows prompt is what allows it. The elevated program
  leaves a one-off request in `C:\ProgramData\Domovoi\host\in`, which only
  administrators can write, and DomovoiHost runs the dashboard's own update
  in the distro (the same checks, the same order).

#### A request from another device

Windows shows a tray notification for a few seconds and then files it
away, and not at all while nobody is at the PC or Do not disturb is on,
so a single notification is easy to miss. So while a request from another device waits
(nobody has claimed it, it still has something to do, and nothing is
updating), the tray (1.2.1 and later):

- **Changes its icon**: a blue **!** badge in place of the status dot,
  and the tooltip **Domovoi update waiting: click to finish**. A single
  click on the icon starts the Windows part, as a click on the
  notification does; a double-click still opens Domovoi. **Finish updating
  Domovoi...** in the menu does the same. An icon hidden with **Hide this
  icon** comes back.
- **Shows the notification again**: at once, then after 5, 15, 30 and 60
  minutes, then every hour; only while someone is at the PC (keyboard or
  mouse input in the last 5 minutes; a locked screen counts as away), and
  at once when someone comes back (input after 5 minutes away, or the
  screen unlocked), never two within 2 minutes.
- **Tells the core it has seen the request** (`?seen=` on its next poll),
  so the card can say so.
- **Stops** when the request is started (here or by another signed-in
  account's icon), withdrawn from the dashboard, answered, or no longer
  needed, and goes back to its usual icon. Each step goes into its log
  (`%LOCALAPPDATA%\Domovoi\tray.log`): the request noticed, each
  notification and why, and how many were shown when it stopped.

The **Version card** shows both halves: the Linux side's release label and
commit, and the Windows side's version and the commit it was built from,
which DomovoiHost writes into the distro as root
(`/var/lib/domovoi-windows/side.json`): before and after every start of
Domovoi, whether that start worked or not, and again whenever what it last
wrote isn't its own version, as soon as the distro is up. (A Windows side
from 1.3.0 or earlier writes it only after a start that worked, so a
Setup whose Linux part failed leaves the card, and the tray, on the old
version.) The card reads that file
only; the version the tray icon reports on its own isn't believed there,
since any program on the PC could send it. When that file still names an
older Windows side than the tray icon itself is, the tray sees through it:
**Update Domovoi** says the Windows side is already up to date, downloads
nothing, and still updates the Linux side. The
Windows side updates on **releases** only. On the `stable` channel both
halves follow releases; on `main` the Linux side follows every change
while the Windows side follows the latest release that code includes, and
the card says so. When no newer Setup signed with the release key exists,
there is no Windows part.

**The Windows part, step by step.** The tray downloads that release's
`DomovoiSetup.exe`, `DomovoiSetup.exe.sig`, `DomovoiSetup.manifest.json`
and `DomovoiSetup.manifest.json.sig` from
`github.com/coders-farm-official/domovoi` into a new folder,
`%LOCALAPPDATA%\Domovoi\updates\<date>-<time>-<id>`, that only your
account, Administrators and SYSTEM can open. It checks, with the release
key's public half built into its own program (in `C:\Program
Files\Domovoi`, which only administrators can change): the manifest's
signature, that it names the release the Linux side expects (tag and
commit) and a version newer than the installed one, the Setup's own
signature, and its size and SHA-256 against the manifest. It reads the
Setup for that check through a handle that lets nobody write, rename or
delete the file, and keeps it so while Windows' prompt is up and the
installed `DomovoiSetupHelper.exe` (from `C:\Program Files\Domovoi`) runs as
an administrator. The helper copies the four files into
`C:\ProgramData\Domovoi\updates\<same name>`, a folder only administrators
can write, checks them again there with the key built into it (and a
version newer than its own; one it can't compare is refused), and starts
that copy: what runs as an administrator is bytes no other account can
change, and its `setup.log` and `result.txt` are written in that folder
too. Setup runs as a silent repair (`/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCANCEL
/update=1`): it keeps the answers this install has (internet, media
folder, AI as the home has it now), shows no page and asks nothing,
never removes anything, and doesn't download the Ubuntu image again when
DomovoiHost's folder already holds the pinned one. Setup ends every tray icon to replace its file, so
the icon goes away for the few minutes the repair takes, and comes back
when it is done with the outcome as a notification. The dashboard shows
the outcome too.

**When something doesn't work:**

| What happened | What you see |
|---|---|
| Windows' prompt was declined | Nothing runs. After a press that updated the Linux side first, the update is half done, and the card says so (the Linux part is updated, the Windows part isn't), with **Try again**; after a press that was the Windows part alone, or from the tray menu, nothing changed and it says that. |
| Internet access is **No** (`never`) | No Windows part is offered; the card says why (the Setup comes from the release, an admin-started download like the pull: [INTERNET.md](INTERNET.md)). |
| The download fails, or the release has no signature files | Said in plain words; nothing runs. A release without them isn't offered again. |
| A signature doesn't check out, it's another key's, another release's, not newer, or the installed version can't be read | Said in plain words; the downloaded Setup is deleted and never run (the tray checks first, the elevated helper again on its own copy). |
| The Linux part fails first (from the tray menu) | Setup stops before it changes anything on Windows, and says why. |
| A Setup's Linux part failed (run by hand or by the tray), while Domovoi kept running | The tray icon's menu says "Domovoi Setup 1.2.1 didn't finish. Run the newest Setup again." under "Domovoi is running", with one notification saying where it stopped and why; the dashboard's Version card says the same, with the step and the error. Both stay until a Setup finishes. DomovoiHost keeps the outcome in `host\out\host-state.json` (`setup`) and tells the tray in `host\out\setup.json`. The tray's **Update Domovoi** still updates the Linux side meanwhile. |
| The repair fails | Everything is kept as it is: the silent repair never answers "Remove what Setup has changed" (which would uninstall), and it starts DomovoiHost again (it was stopped to replace its file), so Domovoi keeps running as it was, whatever step failed (the saved media folder on a drive that isn't plugged in, say). The card and the notification name Setup's log, `C:\ProgramData\Domovoi\updates\<run>\setup.log`, and `C:\ProgramData\Domovoi\logs` has the rest (**Save logs for support...**). Run the Setup in that folder by hand to see where it stops. |

An install whose tray and DomovoiHost are from before this (1.0.0-rc3 and
earlier) updates its Windows side once by hand: run the newer
`DomovoiSetup.exe` over it.

**Limits.** The tray's routes on the core answer any program on this PC
(the shared-PC boundary, [below](#the-trust-boundary-on-a-shared-pc)): one
could read the update state or post an outcome for the tray menu's own
run, which the card shows. It can't answer or end a dashboard request (only
the tray that claimed it can, with its token), mark a release as lacking a
Setup signature, or start anything elevated: Windows' prompt and the release
key stay the gates.

### The release key

The Windows part trusts a Setup only when it carries signatures by
Domovoi's own release key, an Ed25519 key, made once by the maintainer,
kept outside the repository and never committed. Its public half is
`windows/installer/release-signing.pub`, which `windows\build.ps1` builds
into every program; a build without that file pins no key and offers no
Windows part. The release script signs each release with the private half
(`scripts/release/finish-release`, `-SigningKey` / `--signing-key`, or
`DOMOVOI_RELEASE_SIGNING_KEY`), with `ssh-keygen -Y sign` (SSHSIG: namespace
`domovoi-windows-setup` for the Setup, `domovoi-windows-setup-manifest` for
its manifest), and checks both signatures against the public half before
anything is published. To make the key, once (any PC with OpenSSH; Windows
has it built in):

```powershell
mkdir $HOME\.domovoi-release
ssh-keygen -t ed25519 -a 100 -C "Domovoi release key" -f $HOME\.domovoi-release\domovoi-release
# choose a passphrase; keep the private file (domovoi-release) and a backup of it
copy $HOME\.domovoi-release\domovoi-release.pub windows\installer\release-signing.pub
git add windows/installer/release-signing.pub
git commit -m "windows: pin Domovoi's release key"
```

From the next release on, `finish-release` asks for the private file and
its passphrase. Check a download by hand:

```bash
echo "domovoi-release $(cut -d' ' -f1,2 windows/installer/release-signing.pub)" > allowed
ssh-keygen -Y verify -f allowed -I domovoi-release -n domovoi-windows-setup -s DomovoiSetup.exe.sig < DomovoiSetup.exe
```

Losing the private half means no release can update existing Windows
sides any more: their programs pin this key. A new key needs a Setup run
by hand once on each PC.

Inside the distro, updates run as root exactly as on a Linux server, and
so does what keeps them honest: the update unit's root-owned verifier
copies each commit out of a mirror only root can write, verifies its
signature there once signed updates are switched on, and the update runs
from that copy, never from the checkout the service user (`domovoi`, the
core, the dashboard, the plugins) can write ([LINUX_HOST.md, The update
verifier](LINUX_HOST.md#the-update-verifier)). `provision.sh` reads the
checkout the same way on every run, a repair by Setup included. (A
1.0.0-rc1 install moves over by itself at its first update.)

## Building it

From a Windows PowerShell 5.1 prompt in the repository:

```powershell
.\windows\build.ps1                  # exes (DomovoiTray.exe too), unit tests, then DomovoiSetup.exe and DomovoiSatelliteSetup.exe
.\windows\build.ps1 -SkipInstaller   # exes and unit tests only
.\windows\build.ps1 -Pin v1.0.0      # move the pins to a release tag's commit, then build
.\windows\build.ps1 -Pin <sha> -Channel main -PinOnly   # a test pin, nothing built
```

`-Pin` takes a release tag (`refs/tags` only, never a branch) or a full
commit SHA that is in this clone and on `origin/main`'s history, and
rewrites `pins.iss` in one go: `DomovoiCommit`, `DomovoiChannel` (`stable`
unless `-Channel main`; `stable` needs a commit a `v*` tag names),
`ProvisionSha256` (that commit's `provision.sh`, its exact bytes),
`ProvisionBundled` off, `DashboardTabRoutes`, `DashboardWelcome` (on
when that commit's dashboard has the first-run welcome), and `ProvisionAiChoice`
(on when that `provision.sh` takes `--ai-models` / `--no-ai-models`: only
then does Setup ask "Include AI chat and questions?"; a build without it
installs the AI models and refuses `/ai=no` before it changes anything).
A release's Setup is pinned this way at release time:
`scripts/release/finish-release` runs `build.ps1 -Pin <tag>` in a clean
worktree of the tag and refuses any change there but `pins.iss`. The
`pins.iss` committed on `main` is only for builds made from `main` by hand.

Such a build can carry a `provision.sh` newer than the pinned commit's
(`ProvisionBundled`): it is checked against its pin the same way, it
still installs the pinned commit's code, and every file it reads from
that checkout must exist at the pinned commit (the installer's tests check
both). A release never bundles one.

**The AI answer on a repair.** Setup starts the AI page at the
household's own `AI_FEATURES` (what **Settings > Chat & AI > Models**
saved in `domovoi/.env`), which DomovoiHost reads for Setup while Domovoi
runs, else at the answer Setup recorded last time. A Yes that comes from
that record alone and is left as it is goes to `provision.sh` as neither
option, so it keeps what `domovoi/.env` says; any other answer goes as
`--ai-models` or `--no-ai-models`. The last page and the install record
show what `provision.sh` reported (`"ai"` in its final line), not what was
clicked.

The exes are C# for .NET Framework 4.8.1, built with the compiler that
ships in Windows 11 (`%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe`);
the installer needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)
(`winget install JRSoftware.InnoSetup --version 6.7.3`). Output goes to
`windows\build\`. Layout:

| Path | What |
|---|---|
| `windows/installer/DomovoiSetup.iss` | The wizard (Inno Setup Pascal script); the UI only. |
| `windows/installer/DomovoiSatelliteSetup.iss`, `satellite-setup.ps1` | The Windows *satellite* Setup: a per-user wizard in front of `satellite/scripts/install-windows.ps1` for a spare PC that becomes a room; its worker trades the dashboard's setup code for the enrolment payload, held to the server's identity key ([SPARE_DEVICE_SATELLITES.md](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs)). Built first: `DomovoiSetup.exe` carries it, and DomovoiHost places it in the core's cache at every start (`windows/common/SatelliteSetup.cs`), so this server hands it out offline. Tested by `domovoi/tests/test_windows_satellite_setup.py`. |
| `windows/installer/pins.iss` | The commit and every pinned download (URL and SHA-256). |
| `windows/installer/art/` | Domovoi's icon (16-256 px) and the wizard's pictures at every size Inno Setup uses, made from `docs/assets/domovoi-icon.png` by `make_art.py` (Pillow 13.0.0 from `requirements.txt` in a private venv; `--check` compares them pixel for pixel). Don't edit them by hand: change the source or the script and run it again. |
| `windows/helper/` | `DomovoiSetupHelper.exe`: every change to the PC, one verb per call, run elevated from `C:\Program Files\Domovoi`. |
| `windows/host/` | `DomovoiHost.exe`: the service that runs as `domovoi-svc`. |
| `windows/tray/` | `DomovoiTray.exe`: the notification-area icon and its card helper (WinForms, the same compiler). |
| `windows/common/` | Logic both share: progress-line parsing, `wsl --list` answers, port owners, `.wslconfig` and firewall rules, media-folder rules, the uninstall plan and its runner. |
| `windows/tests/` | The unit tests, compiled with `common/`, `helper/`, `host/` and `tray/`. They run Firewall's cleanup script against stand-in cmdlets, the helper's folder code on throwaway junctions under `%TEMP%`, and the card helper on folders that mimic a flashed card, against `card-goldens.json` (the server's own `config.txt`/`cmdline.txt` edits, made and kept current by `domovoi/tests/test_windows_card_parity.py`); nothing else on the PC is touched. |

`build.ps1 -Sign` is the place code signing goes back in; while signing is
on hold it refuses, and every build is unsigned. `DomovoiSatelliteSetup.iss`
holds the matching hook (`SignTool=domovoi` under `#ifdef SignSetup`).

`pytest domovoi/tests/test_windows_installer.py` runs the build and the
unit tests on Windows, and the file checks everywhere.
