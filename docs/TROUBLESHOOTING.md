# Troubleshooting

Symptom → cause → fix, in two parts. [For the household](#for-the-household): what you see and what to press, no commands. [Operators and developers](#operators-and-developers): commands, logs and configuration files for whoever looks after the server ([Which logs to check](#which-logs-to-check) helps when you're not sure where to start).

Terms are in the [Glossary](GLOSSARY.md). Setup is in the [README](../README.md), [WINDOWS_HOST.md](WINDOWS_HOST.md) and `satellite/PROVISIONING.md`. Running without internet? [INTERNET.md](INTERNET.md) says what is expected not to work.

Many rows below name a fix that came with a particular version. If your Domovoi is older, updating (Settings → System → About & updates) is the first thing to try.

**[For the household](#for-the-household)**

- [On the Windows installer](#on-the-windows-installer)
- [Satellite won't connect](#satellite-wont-connect)
- [No TTS audio / Domovoi is silent](#no-tts-audio--domovoi-is-silent)
- [Wake word not triggering](#wake-word-not-triggering)
- [Wake-word training](#wake-word-training)
- [Rooms with several satellites](#rooms-with-several-satellites)
- [Music won't play](#music-wont-play)
- [Song names missing from files Domovoi added a cover to](#song-names-missing-from-files-domovoi-added-a-cover-to)
- [Acquisitions / downloads stuck](#acquisitions--downloads-stuck)
- [Everything offline, dashboard up](#everything-offline-dashboard-up)
- [Chat can't answer](#chat-cant-answer)
- [Web answers and the internet answer](#web-answers-and-the-internet-answer)
- [Printing and scanning](#printing-and-scanning)
- [The dashboard looks out of date](#the-dashboard-looks-out-of-date)
- [Admin locked out](#admin-locked-out)
- [The app or dashboard says "too many wrong tokens"](#the-app-or-dashboard-says-too-many-wrong-tokens)
- [The server's memory looks full](#the-servers-memory-looks-full)

**[Operators and developers](#operators-and-developers)**

- [Restarting by hand](#restarting-by-hand)
- [Satellite won't connect: on the Pi](#satellite-wont-connect-on-the-pi)
- [A satellite died while nobody was using it (the Health section and Last outage)](#a-satellite-died-while-nobody-was-using-it-the-health-section-and-last-outage)
- [No TTS audio: on the satellite](#no-tts-audio-on-the-satellite)
- [Wake word: on the satellite](#wake-word-on-the-satellite)
- [Wake-word training: on the server](#wake-word-training-on-the-server)
- [Domovoi answers itself / a turn nobody spoke](#domovoi-answers-itself--a-turn-nobody-spoke)
- [Music: on the server](#music-on-the-server)
- [Acquisitions: on the server](#acquisitions-on-the-server)
- [Dashboard can't reach the core](#dashboard-cant-reach-the-core)
- [Everything offline: on the server](#everything-offline-on-the-server)
- [Chat: on the server](#chat-on-the-server)
- [I deployed, and the dashboard still shows the old thing](#i-deployed-and-the-dashboard-still-shows-the-old-thing)
- [Admin locked out: on the server](#admin-locked-out-on-the-server)
- [GPU / CUDA issues](#gpu--cuda-issues)
- [Docker issues](#docker-issues)
- [Questions land on the wrong handler](#questions-land-on-the-wrong-handler)
- [Which logs to check](#which-logs-to-check)

---

## For the household

Things anyone in the house can check and fix from the dashboard, the app or the device itself.

### On the Windows installer

The installer runs the server inside a private Linux (WSL2) that belongs to a hidden Windows account, and nobody has a shell in it. So the `journalctl`, `systemctl`, `docker` and `~/.domovoi` commands under [Operators and developers](#operators-and-developers) are for Linux servers and by-hand installs, not for you. What you have instead:

| What you need | What to do |
|---|---|
| To see whether Domovoi is running | The icon beside the clock: its dot and tooltip say starting, stopped, or which part isn't answering |
| To restart it | **Restart Domovoi...** in the icon's menu; or **Restart Domovoi** (and, for a frozen core, **Restart the core**) in the dashboard under Settings → System → About & updates |
| The last warnings and errors, without opening a log | Settings → System → Health → **Recent problems** (admins): the core's and the dashboard's newest warnings and errors since they last started, redacted like the log file, with **copy** |
| Logs to send when you ask for help | **Save logs for support...** in the icon's menu. Setup's own logs are in `C:\ProgramData\Domovoi\logs` (administrators only), and **Copy logs** on a Setup error copies them to `Documents\Domovoi logs` |
| Setup stopped halfway | Run Setup again: it carries on where it stopped |
| Setup says virtualization is turned off, or it couldn't tell | Check Task Manager > **Performance** > **CPU** > **Virtualization**, and turn it on in the firmware ([how](WINDOWS_HOST.md#turning-virtualization-on)) |
| Windows won't start Setup at all, or Setup says Smart App Control is on | Domovoi isn't code-signed yet, and Smart App Control blocks unsigned programs ([Unsigned](WINDOWS_HOST.md#unsigned): read it first, as turning it off may not be reversible) |
| Setup says Domovoi needs Windows 11 version 22H2 or later | The PC runs Windows 10, or Windows 11 before 22H2. It can't be the server; a Windows 10 PC can be a [room](SPARE_DEVICE_SATELLITES.md#windows-laptops-and-pcs) |
| Setup says *Setup couldn't copy itself to carry on after the restart* (before 1.4.0: *Runtime error ... Setup could not copy itself to C:\Program Files\Domovoi\resume\DomovoiSetup.exe to carry on after the restart*) | Before Windows restarts to finish turning on WSL, Setup puts a copy of itself in `C:\Program Files\Domovoi\resume` so it can start again by itself afterwards, and Windows refused that copy. Usually an antivirus blocked it: Domovoi isn't code-signed yet, and an unsigned program copying itself into Program Files looks suspicious to some. Check the antivirus's quarantine (Windows Security → Virus & threat protection → **Protection history**, or your antivirus's own), allow or restore `DomovoiSetup.exe`, then press **Try again** (a Setup from before 1.4.0 has no such button: restart Windows and run Setup again). Close any other Domovoi Setup window too (Task Manager lists it as *Domovoi Setup*): a copy from an earlier try may still be open. If it still fails, press **Stop Setup**, restart Windows, and run Setup again from the same download; after the restart it may not need the copy at all. The message gives Windows' own error and the path of Setup's log (`Setup Log <date> #<n>.txt` in your temporary folder, `%TEMP%`), which says what each try ran into |
| The setup code expired, or you lost it before claiming the admin account | Run Setup again: it restarts Domovoi and shows the code on its last page (a new one if the old one expired) |
| Forgot the admin password | On the PC that runs Domovoi, right-click the cat icon and choose **Reset the admin password...**: [how](WINDOWS_HOST.md#forgot-the-admin-password) |
| The browser shows an old dashboard, or claiming the admin account says "X-Requested-With header required" | Use **Open Domovoi** on Setup's last page: its address gets past the old dashboard's cached copy |
| The icon says *Domovoi stopped: Windows updated WSL, starting again…* | Nothing: Domovoi starts again by itself once the update finishes ([WINDOWS_HOST.md](WINDOWS_HOST.md#when-something-goes-wrong), *Windows updated WSL*). On an install older than 1.1.0, use **Restart Domovoi**, and run the newest Setup over it |
| **Update Domovoi** pressed on a phone or another computer seems to do nothing; the card says **Waiting for someone at the PC** | The Windows part of an update needs an administrator's yes on the PC itself, and Windows hides a notification while nobody is at the PC. | At the PC, click the Domovoi icon (it wears a blue **!** while a request waits; an icon older than 1.2.1 has no badge: use **Finish updating Domovoi...** in its menu), then allow Windows' prompt. If the card says the icon isn't running, sign in on the PC. **Cancel request** on the card withdraws it ([A request from another device](WINDOWS_HOST.md#a-request-from-another-device)) |
| Windows is short of memory while Domovoi runs | Settings → System → Health → **memory** shows what inside Domovoi uses it; see [The server's memory looks full](#the-servers-memory-looks-full) |

More: [When something goes wrong](WINDOWS_HOST.md#when-something-goes-wrong).

### Satellite won't connect

Open the room in Settings → Household → Rooms first: its card and its Health section say what it last saw. Checks on the Pi itself are under [Satellite won't connect: on the Pi](#satellite-wont-connect-on-the-pi).

| Symptom | Likely cause | Fix |
|---|---|---|
| A room's light **double-blinks teal** (a slow teal breath on an XVF3800 ring) and it says **"My Domovoi server has changed, so I can't connect to it"**; the log says `the server changed` | The server at the room's address has a different identity from the one the room was set up for: it was reinstalled without keeping its identity (or another Domovoi took the address). The room refuses it on purpose and never switches by itself (1.5.0 rooms; older ones only blink "no server") | Set the room up again for this server: prepare its card again from Settings → Household → Rooms and write it (a spare computer or phone: pair it again). To avoid it next time, uninstall keeping the data, or download the house identity backup and restore it at install ([LINUX_HOST.md](LINUX_HOST.md#uninstalling-and-reinstalling-without-losing-your-rooms), [WINDOWS_HOST.md](WINDOWS_HOST.md#reinstalling-without-losing-your-rooms)). If you didn't reinstall anything, find what answers at the room's address. The room says it once, then at most every 12 hours, and whenever you say the wake word |
| Room shows connected, then drops ~15 s after Wi-Fi blips | Working as intended | The server pings each satellite every 10 s (5 s timeout); a dead connection is dropped within ~15 s and the satellite reconnects by itself. No action needed |
| The router keeps listing the satellites as new devices; they drop off the server and come back | Satellite software older than 1.0.0 rejoined the Wi-Fi at every server restart, with power saving on | Update the server, upgrade each satellite, then reboot each satellite once. The room's retained log shows what the reboot changed (`network settings (applied as root at boot): changed: …`) |
| The setup page says **"Couldn't join that network. Check the password"**, and the password is right | A card prepared by a version older than 1.0.0 let the Pi offer WPA3 to a WPA2/WPA3 mixed router; a Pi Zero 2 W can't finish WPA3 | Update the server and prepare the card again: the join now uses WPA2 on a mixed router, and says the real reason when it fails. See [satellite/PROVISIONING.md §8.5](../satellite/PROVISIONING.md#85-which-home-wi-fi-networks-a-satellite-can-join) |
| Satellites go offline after you **change the router's Wi-Fi security**, and a power cycle doesn't help | A Pi Zero 2 W can't use WPA3-only | Mixed WPA2/WPA3 and WPA2 rejoin by themselves. With WPA3-only the ring turns red and the room's log says *"the router switched to WPA3-only; this speaker needs WPA2/WPA3 mixed mode"*; set the router back to mixed and it rejoins within 5 minutes. See [satellite/PROVISIONING.md §8.5](../satellite/PROVISIONING.md#85-which-home-wi-fi-networks-a-satellite-can-join) |
| A phone says **"Couldn't connect to network"** to a new satellite's `Domovoi-Setup-<id>` network, with the right key | A card prepared by a version older than 1.0.0 offered WPA3 on the setup network, which some phones take and the Pi can't serve | Update the server, prepare the card again and rewrite it: the setup network is plain WPA2 on 2.4 GHz channel 1, 6 or 11. Meanwhile, set up from another phone. To see what the satellite did, put its card in any PC and open `domovoi/device-info.json`: `setup_network.line` says whether the network came up, on which channel, and how many phones joined it; `error` holds the last failure. `"channel": 1\|6\|11` and `"pmf": "optional"` in `domovoi/ap.json` on the same partition override the defaults (read at every boot) |
| Satellite card shows **setup hotspot** / the Health section (room drawer, **Satellites** tab, the satellite's Settings) says **setup hotspot on** | The satellite is hosting its setup network instead of being on the house Wi-Fi | It recovers by itself (and reboots after 15 min if it cannot); after the satellite upgrade and one reboot the hotspot profile is gone for good (PROVISIONING.md §8.4) |
| Wi-Fi on a satellite card is amber or red | The signal at the satellite: amber -60 to -70 dBm, red below -70 | Move the satellite or the router closer, or away from metal and appliances. The Mbit/s next to it is the last frame's rate and says nothing on its own: an idle link reads 1 Mbit/s |
| Health section says **reboot needed** | The satellite was upgraded; three settings are applied at boot. Or it says **system packages missing (mpg123 …)**: a package its setup did not install, which the boot step installs online | Unplug it for a few seconds and plug it back in, with the Wi-Fi up. For packages, the log then says `base packages (installed as root at boot): …`; if it says `no_network` or `failed`, reboot again once the network is good |
| A satellite on a weak signal (around -75 dBm) drops off the Wi-Fi and stays red for minutes | The link itself went down | It tries to rejoin after 2 minutes, again 2.5 minutes after a failed try, and reboots after about 10 minutes, waiting longer after each recent reboot. Move it or the router closer: below -70 dBm the link will keep dropping |
| The router still lists a satellite as `raspberrypi` | The router learns the name when the satellite asks for an address | Upgrade the satellite and reboot it once. Then check the Health card's **boot network step** and **host name**. *skipped* gives the reason, e.g. a host name someone chose, which is left alone. *not installed* means nothing runs the step at boot (PROVISIONING.md §8.4) |

### No TTS audio / Domovoi is silent

Every voice runs on the server. If the Piper voice fails (missing, or producing silence), Domovoi falls back to the system voice, so total silence is usually a playback problem, not a speech one.

| Symptom | Likely cause | Fix |
|---|---|---|
| A word or name comes out wrong | The converter guessed (it reads unknown words with a small model) | Settings → Voice → Voices → *Say it like*: the word and how it sounds in plain letters, stressed syllable in capitals (`Siobhan` = `shiv-AWN`); the play button tries it before you save |
| A different voice after updating from a pre-1.0 version | The default voice is now Kristin; voices Domovoi no longer offers were moved to it | Settings → Voice → Voices → *Domovoi's voice*: Kristin, Norman or Linda, with a sample of each |
| Robotic voice instead of the Piper voice, on a server answered **No** | The Piper voice isn't on disk, and with the internet off it can't be downloaded | Copy the `.onnx` + `.onnx.json` into `~/.domovoi/piper_voices/`, or switch the answer to **Sometimes** once and say something (the voice downloads), then back to **No** ([what a temporary Sometimes also turns on](INTERNET.md#updating-a-box-answered-no)) |
| Wake word answers with a canned "trouble reaching the network" clip | The Pi hasn't reached the server for 30+ s (`degraded_after_disconnect_sec`) | Fix the satellite↔server link (see the section above); the clip is the designed offline behavior, not a bug |
| A specific uploaded voice produces silence | Bad voice model rendering zero-frame WAVs | The router already treats zero-frame output as failure and falls through; delete or re-upload the voice on the Voices page |

### Wake word not triggering

| Symptom | Likely cause | Fix |
|---|---|---|
| Never triggers, or only when shouting, or you have to say it twice | **Wake sensitivity** too high, **Wake confirmation** too strict for that room, or mic level too low | In the room's Settings tab: lower **Wake sensitivity** (`[wake] threshold`, default 0.7; lower = more sensitive), or set **Wake confirmation** (`[wake] patience_frames`, default 2) to 1. |
| Triggers on random speech/TV | **Wake sensitivity** too low. A Pi or PC room set up before 1.2.1 kept the old default, 0.5, in its config | Raise **Wake sensitivity** (0.7 is the default now), or set **Wake confirmation** to 3. The satellite log's wake lines show the scores around each wake and the near misses. If false triggers happen during playback, check that `[barge_in] require_wake_word` is still `true` (the default) for that room |
| Custom word fires poorly vs. the built-in | Too few / low-quality training clips | Server refuses training below 15 clips, but good models want far more — record hundreds on the actual satellite mic (especially XVF3800), then retrain; use the clip-quality scores shown while recording |
| Word sits in "training" forever | Training is off: nothing trains while it is, and a word queued then waits | Settings → Voice → Wake words → **Turn on wake-word training** (an admin, once; see [Wake-word training](#wake-word-training) below). With training on and no command set (`WAKE_WORD_TRAIN_COMMAND` empty), a queued word fails with a pointer to that card instead |
| The first words of a command are missing | Spoken over the wake acknowledgement, which the satellite does not listen to, by design | Wait for the greeting or chime to finish. If that wait is too long for the room, set **Wake acknowledgement** (dashboard → satellite → Settings, `[wake] ack_mode`) to "Short chime, then listen" (about 0.5 s) or "Light only, listen right away" |
| A long pause after the wake word before it listens | The spoken greeting plays to its end first — about 1.2 s with a Piper voice | The satellite log's `wake ack:` line gives the exact wait. Use the chime or light-only acknowledgement for the room |
| No greeting or chime after the wake word, only the light | The room is set to light only, music was playing (the greeting is skipped then), or the satellite is missing a player | Set **Wake acknowledgement** in the room's Settings tab. If that is already right, see [Wake word: on the satellite](#wake-word-on-the-satellite) |

### Wake-word training

Training runs on the server, in a Docker container, once an admin turns it
on in Settings → Voice → Wake words ([`scripts/wake_word/README.md`](../scripts/wake_word/README.md)).
A word's row shows the end of the trainer's output when it fails. A failed word trains again on the clips it has: press
**Train** on it again (or record more first: each take adds to its clips).
A trained word keeps recording too, and **Train again** uses the new clips;
its model stays in use until the new one lands.

| Symptom | Likely cause | Fix |
|---|---|---|
| "Training can't be turned on here: Internet access is turned off for this server" | The internet answer is **No**: turning training on downloads the trainer and its data, about 23 GB, once | Answer **Sometimes** or **Yes** in Settings → Privacy → Internet while you turn training on and train; the downloaded data stays. Every training is refused under **No** |
| "... training needs a 24 GB server" | The server has less memory than the standard model tier's line (`MemTotal` under 22,528 MiB); training uses about 10 GB beside the voice pipeline | A server with 24 GB or more |
| "Training needs a PC with about 32 GB of memory or more, and this PC has about N GB" (the Windows install) | The distro gets 10 GB on a PC under 24 GB, otherwise about half the PC's memory (at most 32 GB, and never more than the PC's memory minus 8 GB: 24 GB on a 32 GB PC), and training needs it to see 24 GB | A PC with about 32 GB or more ([WINDOWS_HOST.md](WINDOWS_HOST.md#training-wake-words)) |
| "Training needs Domovoi to have 24 GB of memory, and it may use N GB of this PC's M GB now" (the Windows install) | Domovoi's share of the PC is set below 24 GB | Raise **Memory** to 24 GB or more under Settings → System → Health → **This PC**, then restart Domovoi ([WINDOWS_HOST.md](WINDOWS_HOST.md#how-much-of-this-pc-domovoi-may-use)) |
| "Only N GB of disk is free; training needs about M GB plus 5 GB to spare" | Docker's data folder (`/var/lib/docker`, or the home drive under Docker Desktop) lacks the room: about 32 GB the first time | Free space there, then reload the page |
| "Domovoi can't see how much space is free on the Windows drive (C:)"; **Turn it on** stays grey until a box is ticked (the Windows install) | The distro's disk is a 1 TB virtual one inside C:, whatever C: holds, and the distro can't see C: itself | Check that C: has at least 40 GB free (File Explorer, **This PC**), then tick the box |
| The card says the server has an NVIDIA card but Docker can't use it yet; it offers only the CPU | Docker Engine has no NVIDIA Container Toolkit yet (an install older than 1.0.0) | Update from the dashboard (**Update Domovoi**, then **Restart to apply changes**; on a Windows install **Update Domovoi** alone): the update unit installs it ([LINUX_HOST.md](LINUX_HOST.md#wake-word-training)). Then turn training on. Already on: **Check the GPU and trainer again** |
| The setup stops at "Check the GPU": "Docker can't reach the GPU (...)" with **Use the CPU** | `docker run --gpus all` failed: the toolkit is missing or Docker wasn't restarted after it, or (bare metal) the NVIDIA driver isn't working | Update, or **Restart Domovoi** (which reruns `scripts/linux/gpu-runtime.sh`), then **Try again**. Settings → System → About & updates's last update shows a `gpu-runtime` warning with the reason when the helper failed. After a failure the helper waits a day before it tries again at a Restart; pressing **Turn on** or **Check the GPU and trainer again** first makes the next Restart try at once (`/var/lib/domovoi-gpu-runtime/last-failure` says when and why it last failed). **Use the CPU** trains without it: about 75 minutes a word on 8 cores, voice slower meanwhile |
| "Interrupted: Domovoi restarted while training was being set up" | The core stopped (a restart, an update) during the setup job | **Try again**: it reuses what was done (the build cache, the data already downloaded) |
| The setup fails at "Build the trainer" or "Download the training data" | The download or build failed (a network drop, a full disk); the card shows what it printed last | **Try again**: the build cache and a partial data download are reused |
| Every training fails with "image ... not found locally" | `wake_word_trainer_enabled` was switched on in Settings → System → Advanced without the card's setup, or the image was removed | Settings → Voice → Wake words → **Turn on wake-word training** (or, when on, **Check the GPU and trainer again**), which builds it |
| "train command timed out after N s and was stopped", or "exited 124" with "the training time limit ... ran out" | The word took longer than **Training time limit** (Settings → System → Advanced → Wake words): sized to the server by default (an hour on a GPU, at least two on the CPU), too short for raised sample counts | Raise the time limit, or lower **Synthetic clips per wake word**. The container was removed; the synthetic clips made so far are kept and reused when the word trains again |
| "exited 137", or the log shows a stage that "exited -9" | The kernel stopped the training for running out of memory inside its cap (**Memory for training**, 12 GB) | Raise **Memory for training**, or lower the sample counts |
| A word fails with "not trained: training was set up for the GPU, and Docker can't reach it now" | Training was set up on the GPU, and this run's GPU check failed (the toolkit removed, Docker not restarted after it, the card gone or its driver broken). It is refused rather than run for over an hour on the CPU under the GPU's time limit | **Restart Domovoi** (it sets the toolkit up again), then **Check the GPU and trainer again**, and **Train**. Or turn training on again and **Use the CPU** |
| "Stopped: internet access was turned off (Settings > Privacy > Internet)" on the setup card | The internet answer became **No** while the setup was building or downloading; it stopped there | Answer **Sometimes** or **Yes**, then **Try again**: what was downloaded is reused |
| A word went back to *recording* (or, after a **Train again**, *ready*) with "Training stopped from the dashboard." | Someone pressed **Stop training** | **Train** again when you want it: its clips are all there. A ready word kept its old model |
| **Record** says "... is already recording in kitchen" | Takes run one at a time per word; another room (or this one) still has a take open | Pick that room and press **Stop**, then **Record** where you want. Clips from both rooms stay in the one set |
| **Record** says "... is training" | A word records nothing while it trains: the run is reading its clips | Wait for it to finish (or **Stop training**), then record more and **Train again** |
| A word was training when the server restarted | Working as intended | The training container is removed and the word stays queued; it trains again once the core is back |
| Voice is slow while a word trains | A CPU-only server: training takes most of the processor for about 75 minutes a word | Expected, and the dashboard said so before the Train. Lower **CPUs for training** to leave voice more, at the cost of a longer training |

### Rooms with several satellites

A room can hold several satellites (1.5.0). Open the room in Settings →
Rooms first: it lists each satellite with whether it is connected and
which one **speaks for the room**.

| Symptom | Likely cause | Fix |
|---|---|---|
| Two satellites chime or answer for one wake word | One of them is older than 1.5.0, so it can't hand over the turn: it records on its own. The server drops its duplicate, but its chime still plays | Upgrade that satellite (the room's **Satellites** tab, the satellite, **Upgrade satellite**, or **Upgrade all** for the room) |
| Answers, music or alarms sound doubled, like an echo | The room's speakers are more than a few milliseconds apart, or two satellites are close enough to hear each other's speaker | In the room's drawer press **Tune the speakers** (nothing may be playing). If it says a speaker kept its old setting, move the satellites closer to each other for the run, or somewhere quieter, and try again. Setting **Tune speakers on their own** (Settings → Rooms) does it each time a satellite joins |
| A speaker in the room plays nothing | It is an older satellite or phone app (they play only when the room has no other satellite), or it isn't connected | Check its row in the room's drawer, upgrade or update it. A Bluetooth speaker or headphones on a device is that device's own output: check it there |
| **Tune the speakers** is missing, or says tuning needs two speakers | Fewer than two connected speakers in the room can take part (older ones can't) | Connect and update the satellites, stop anything playing in the room, then try again |
| Music starts about half a second after you ask | Working as intended: the speakers play a moment later together | Nothing to fix |
| A satellite never answers (wake word is heard, light fades, no chime) | Another satellite in the room took the turn (it heard the wake word first); this one is a quiet listener. The answer still plays from every speaker, this one included | Nothing is wrong. Say the wake word nearer the satellite you want to hear it first; Domovoi transcribes whichever microphone heard you best |
| A satellite never answers and shows no response at all | Its microphone is muted, or it isn't connected or approved | Its row in the room's drawer, then [Satellite won't connect](#satellite-wont-connect) and [Wake word not triggering](#wake-word-not-triggering) |
| A new satellite appeared as a room of its own | It was approved into **a new room** | Open the room, press **Move to another room** on the satellite and pick the right one; delete the empty room afterwards |
| Two rooms with the same name | Rooms from before 1.5.0 that shared a label | Settings → Rooms offers a merge; nothing merges until you press **Merge into one** and confirm |

### Music won't play

| Symptom | Likely cause | Fix |
|---|---|---|
| "Playing X" but no sound on the Pi | `mpg123` missing on the Pi (the Health card says **system packages missing**) | A card from media prep: reboot it with the network up, and the boot step installs it. The server side succeeds end-to-end without it |
| Music is choppy in a room, local songs too | Wi-Fi dropouts longer than the music the satellite holds. The room's stream arrives exactly as fast as it plays, so the satellite never builds up more than it held at the start | Raise **Music buffer** (`[music] buffer_sec`, default 3 s, up to 10) in that satellite's Settings tab. Songs then start, pause and skip that much later. Improving that room's Wi-Fi signal helps too |
| Song recognition renamed songs to the wrong song, a cover, a remix or an instrumental | Before 1.2.1, a fingerprint answer was taken when only its title matched | Update. Then an admin checks the song names, as in the next row (from 1.5.0 the one-time repair is retired in its favour: it answers `410`). Tracks you edited by hand are never touched |
| Song recognition renamed songs to another song by the same artist (often a neighbour in the same folder) | Before 1.5.0, an answer was taken when its artist agreed, whatever its title | Update. Signed in as admin on the dashboard, open Music → **Smart matching** and press **Check song names**: it changes nothing and lists each wrong song with its names now, what the file says, and what fixing it does (a few minutes on a big library; you can leave the page). Untick any you want to keep, then **Apply selected** (or **Apply all**). "The library changed since the check" means nothing was changed: press **Check again**. **Recent name changes** on the same page has **Undo** for each batch. Tracks you edited by hand are never touched. Scripts can use the same routes: `POST /api/music/library/enrich/rematch` and `POST /api/music/library/tag-changes/undo`, admin Bearer and `X-Requested-With` ([API reference](API_REFERENCE.md), §2.8) |
| Music has no **Smart matching** tab | Song recognition is switched off | Switch it on in Settings → System → Advanced (it needs an AcoustID key or the Shazam add-on, and an internet answer other than No) |
| **Smart matching** shows only its status line, no **Check song names** | Not signed in as admin in this tab, or Domovoi isn't set up yet | Sign in as admin in that tab (a fresh Domovoi: claim the admin account first, Settings → System → Advanced). The household token on a phone or browser is not an admin sign-in |
| Uploaded files don't appear in the library | Index hasn't caught up | Uploads land in `MUSIC_DIR/uploads/` and a reindex is triggered after upload; give the indexer a moment, then check the core log |
| Music stopped in every room after an update or a restart; plays answer "I couldn't reach the music player." | The rooms' music players failed to start. Usually an empty `podcasts` or `audiobooks` folder was deleted from the music folder (it looks like clutter, but the players need it) | Put the empty folder back, then restart Domovoi (Settings → System → About & updates). Current versions recover by themselves; the details are under [Music: on the server](#music-on-the-server) |
| One room's music never starts, other rooms fine | That room's music player on the server is unhealthy | Restart Domovoi; if it stays silent, see [Music: on the server](#music-on-the-server) |

### Song names missing from files Domovoi added a cover to

From 1.3.0 until 1.5.0, writing a Cover Art Archive cover into an MP3
could drop part of the file's tag. When the tag held a frame the writer
didn't know (old iTunes and other taggers wrote such frames), or an
ID3v2.4 tag whose frame sizes it read the wrong way, the writer kept only
the frames it had read: the title, artist, album, lyrics, ReplayGain,
chapters or anything else behind that point were gone from the file.
Domovoi's library usually still shows the names it read before the write
(a rescan of a changed file can have replaced them with names from the
file name); other players and phones read what is left in the file. FLAC
files and files in other formats were never affected, and nothing was
affected unless "Cover art from the Cover Art Archive" was on (it is on by
default when the internet answer is Yes or Sometimes). 1.5.0 writes a
file only when its whole tag reads one way only, skips the rest, and
checks every write frame by frame.

**Check your library.** Signed in as admin on the dashboard, open Music →
Tools → Cover art and press **Check files**. The check runs on the server
(one at a time; you can leave the page and come back) and lists the files
Domovoi wrote a cover into whose tag now lacks a title, artist or album
the library still has, or a year or genre the library once read from that
file, with a count per folder and the names the library has for each. It
changes nothing. The list is split by what Domovoi can prove: **Lost from
the tag** (the kept original tag had the name, the library read it from
that file's tag, or nothing but the file's own tag can have given it: not
the file name, not song recognition, MusicBrainz or an edit),
**Never in the tag** (the file had no ID3v2 tag before Domovoi's write, or
the kept original tag lacked the name; the library got the name from the
file name, song recognition, an edit or an old ID3v1 tag at the end of the
file), and **Can't tell** (the name is also in the file name or in the
file's ID3v1 tag, or song recognition, MusicBrainz, an edit or a plugin
may have set it: Domovoi never recorded where a title, artist or album
came from). Each group is listed by folder; open a folder to see its
files. On the server you can run the same check:
`python -m domovoi.cover_art_check` (add `--json` for everything; inside
the WSL distro on Windows).

**What it can't see.** Lost lyrics, ReplayGain, chapters, comments or
track numbers from a write before 1.5.0: Domovoi never kept those, so only
a backup shows whether a file had them. If you have a backup from before
Domovoi's cover writes, compare the files the check lists against it, and
the rest of the folders it names.

**What can be restored.** For writes before 1.5.0 Domovoi kept only the
pictures it replaced (**Undo** still puts those back), not the rest of the
tag, so it can't bring back lost lyrics, ReplayGain or other frames:
restore those from a backup. The title, artist and album the library has
can be put back: tick files in the list (or **Select all**, or a folder's
box) and press **Put names back**. One confirmation lists every name per
file, with counts per folder and per group, and says when some of the
names were never (or maybe never) in the file's tag. It runs on the server
one file at a time, with progress; only the missing title, artist and
album are added, nothing in the tag is replaced, and a file whose tag
doesn't read cleanly is skipped untouched. **Undo** takes the names out of
one file, and **Undo all from this run** out of every file of a run. From 1.5.0 Domovoi keeps each written
file's whole original tag: Undo puts it back when nobody changed the tag
since, and the check lists any frame of it the file no longer has.

### Acquisitions / downloads stuck

| Symptom | Likely cause | Fix |
|---|---|---|
| Requests pile up as `pending`; Domovoi says it can't fetch media right now | **No fulfiller installed — this is the designed state, not an error** | Core ships with no external media provider. Install a provider plugin that registers as an acquisition fulfiller; the moment one is enabled it drains the whole backlog (including detections queued while you were offline) |
| Row marked `unfulfillable` | The fulfiller determined it can never satisfy this request | Re-request with better terms (different query text or a direct URL) |
| Same song requested twice, second request vanishes | Dedup, working as intended | Three layers: fuzzy match against the library at enqueue, a live-queue identity key, and provider-side re-dedup — an already-owned or already-queued item won't queue again |

### Everything offline, dashboard up

Every satellite offline at once, the phone app saying the core isn't answering, voice commands dead, and yet the dashboard on port 6369 loads: the **core** (port 6370) has stopped answering. Its port may still take connections; nothing answers on it. The dashboard is a separate process, which is why it is still up, and it says so: Home has "the Domovoi server isn't answering", Settings → Household → Rooms says "The server's core isn't answering, so satellites can't connect" (the cards say *can't connect* and when each room was last heard from, not *offline*), and Settings → System → About & updates says the same.

What happens next:

1. **The core restarts itself.** Its loop watchdog notices a stuck event loop after 30 s, or a database it can't reach after three probes, writes every thread's stack to the journal and to `~/.domovoi/logs/core-watchdog.log`, and exits; systemd starts it again 5 s later. Satellites and the app reconnect by themselves. Settings → System → About & updates then shows **last freeze**: when, and why. ([LINUX_HOST.md, The loop watchdog](LINUX_HOST.md#the-loop-watchdog).)
2. **If it hasn't come back after a minute or two**, sign in as admin and press **Restart the core** (Settings → System → About & updates, Settings → Household → Rooms, or Home's row). The dashboard first makes sure the core is really stuck: no answer at all for about 45 s, longer than the core waits before ending itself (the button says *making sure it's stuck* meanwhile; a page left open counts that time already). Then it ends the core and systemd starts it again; the button waits until the core answers. A core that answers at all is never ended: busy for a few seconds, still starting, or waiting on its database. Where the dashboard can't do it (a core not run by systemd, a hand-written unit with `Restart=no`, a core under another account), it says why and shows the command to run instead. The next update adds `Restart=on-failure` to a unit with no restart policy at all.
3. **Still nothing?** Whoever looks after the server restarts it by hand: [Restarting by hand](#restarting-by-hand).

| Symptom | Likely cause | Fix |
|---|---|---|
| **Restart the core** says *busy, not frozen* | The core answered while the dashboard waited | Nothing ended. If it keeps going silent, its watchdog ends it when it stays stuck |
| **Restart the core** says *a restart is already under way* | Another press (another admin, another tab) is waiting or restarting | Wait for that one |

### Chat can't answer

The Chat page (dashboard and Android app) talks to Ollama from the web process. When there is no reply, the message under it says why in plain words.

| Symptom | Likely cause | Fix |
|---|---|---|
| "Pictures need the vision model qwen3-vl:2b-instruct-q4_K_M, which isn't installed on this Domovoi." (also shown by the paperclip) | The vision model isn't pulled; it isn't by default (except by `scripts/linux/provision.sh`) | Settings → Chat & AI → Models: install it, or switch the Vision row to a vision-capable model you have. See [FAQ: pictures in chat](FAQ.md#can-i-send-pictures-in-chat) |
| "This photo is in HEIC format, which the chat can't read. Send it from the Domovoi app…" (dashboard) | A phone camera's HEIC photo; a browser can't convert it | Send it from the Android app, which converts it to a JPEG, or save it as a JPEG first. See [FAQ: pictures in chat](FAQ.md#can-i-send-pictures-in-chat) |
| "This photo is in HEIC format, and this phone can't convert HEIC photos (that needs Android 9 or newer)." (app) | Android 8 has no HEIC decoder | Save the photo as a JPEG (or set the camera to JPEG) and send that |
| "The vision model … can't read pictures." | The Vision row names a text-only model | Pick a vision-capable model for the Vision row in Settings → Chat & AI → Models |
| "The model … isn't installed on this Domovoi." | `OLLAMA_MODEL` (the chat model) isn't pulled | Install it, or pick an installed one, in Settings → Chat & AI → Models |
| "… needs more memory than this Domovoi has free right now." | Other models are loaded (the voice models stay loaded for `OLLAMA_KEEP_ALIVE`) | Try again once they unload, shorten the keep-alive, or pick a smaller model; see [CPU_HOST.md](CPU_HOST.md) |
| "I can't answer that one — I'm set up for home commands. Say 'what can you do' to hear them.", or a chat answers "AI is off on this house, so I can only do house commands, like timers, music and announcements." | AI chat and questions are turned off (by the household, or because setup was told to leave them out) | Expected. An admin turns them on under **AI chat and questions** in Settings → Chat & AI → Models, which shows the download size first. See [FAQ: Is AI optional?](FAQ.md#is-ai-optional) |
| "That document couldn't be read" | The file is damaged, password-protected, scanned pages with no text, or a format chat doesn't take: old .doc and .rtf files are refused | Save a Word file as .docx or PDF and attach that; for scanned pages, use a PDF with text in it. The message says which |
| "Domovoi couldn't find that in the document" | The passages found don't answer the question, so it says so instead of guessing | Ask with words the document uses, or attach the right file. A file longer than about 1,000 pages is read only as far as its first 4 million characters; the attachment says how far it got |
| A document in a phone chat is refused as a PDF | The phone can't read PDFs itself (that needs Android 15, or Android 12 to 14 with the PDF update) | Tap **ask the home server**: it reads the text and keeps nothing ([FAQ](FAQ.md#can-i-ask-a-chat-about-a-document)) |
| A long summary says "this summary was interrupted — carry on?" | The server restarted while it read | Press **carry on**: it reads only the rest. Two summaries at most read in the house at once; a third chat is asked to try again when one finishes |
| A lookup is refused, or says it can't go online | The internet answer is **No**, or you pressed **Not now**, or the lookup took too long (the search helper, Wikipedia or the page was slow), or too many were made in a minute (a limit per device and for the house) | Settings → Privacy → Internet to allow it; **Allow once** or **Allow in this chat** on the card; or wait a minute and ask again. With **No**, only the manual and an offline library answer ([FAQ](FAQ.md#does-domovoi-look-things-up-online)) |

### Web answers and the internet answer

Domovoi answers weather, scores and "check that online" through a search helper on the server, and only when the household's internet answer allows it ([INTERNET.md](INTERNET.md)).

| Symptom | Likely cause | Fix |
|---|---|---|
| Web answers say "I'm set to stay off the internet, so I can't check that" | The server is answered **No** to the internet question | Expected. To allow web answers, switch to **Yes** or **Sometimes** in Settings → Privacy → Internet ([INTERNET.md](INTERNET.md)) |
| A button is greyed with "needs internet · Settings → Privacy → Internet", or an action fails with "internet access is turned off for this box (Settings → Privacy → Internet)" (HTTP 409) | The server is answered **No** | Expected: it would reach the internet. Change the answer in Settings → Privacy → Internet if you want it ([what each answer changes](INTERNET.md#what-each-answer-changes)) |
| "I checked online but couldn't find a clear answer to that" | The search ran and found nothing usable | Rephrase, or ask more specifically; this reply now only comes after a search that really ran |

### Printing and scanning

Domovoi prints to network printers (AirPrint, IPP Everywhere or Mopria) and scans from eSCL ("AirScan") scanners, with no drivers. USB printers and printers that need a maker's driver are not supported. Everything stays on your network, so it keeps working when the internet answer is **No**.

| Symptom | Likely cause | Fix |
|---|---|---|
| Settings → Household → Printers & scanners finds no printer | Domovoi looks once, for about 3 seconds, when the page opens. The printer is asleep, on another network (a guest Wi-Fi, a second router), or only on USB | Wake it and press **Look again** (it also tries the addresses on your network, at most once a minute), or press **Add by address** and type the printer's address or name. Domovoi only takes addresses on your home network, and saves one only after it answers like a printer. On the Windows installer, the line under the list ("by multicast", "by unicast", "by sweep") says how the last look found printers and whether multicast reaches the server |
| "the printer's security certificate changed" | Domovoi remembers each printer's certificate when you add it; a firmware update or a factory reset changes it, and so would someone in between | If you did one of those, an admin presses **Trust the new certificate** on the printer's row. If you didn't, leave it |
| A Word or OpenDocument file says "save it as PDF first" | Print takes PDFs, pictures, text and markdown files and spreadsheets (printed as a plain table), not Word or OpenDocument files | Save it as PDF in Word or Docs, then print the PDF |
| A print is refused for its size | Limits: 100 pages and 20 copies a job, 500 sheets a day for the house | Print fewer pages, or an admin raises the limits in Settings → Household → Printers & scanners |

### The dashboard looks out of date

The dashboard is web pages your browser keeps a copy of; after an update, a page already open keeps running the old one until it reloads.

| Symptom | Likely cause | Fix |
|---|---|---|
| A tab you left open all day is running yesterday's dashboard | Nothing re-fetches a page that has already loaded, and no cache header can change that | The dashboard notices and shows "Domovoi has been updated…" with a reload button. Reload |
| A plugin's panel is still the old one after an upgrade | The browser kept the old plugin script | Reload once |
| You edited `domovoi/.env` by hand (an API key, say), or saved a setting marked **restart** and pressed **Later**, and nothing changed | The services read their settings when they start | Settings → System → About & updates → **Restart Domovoi** (admin sign-in); when an update is also waiting, **Restart to apply changes** does both. Saving such a setting asks **Restart now** or **Later** right there (1.2.1 and later). With the update unit it is a plain restart (no backup, no dependency sync) unless the code on disk isn't what the unit last applied: then the press says so first and runs the full update. A host without the self-restart permission shows the command to run instead ([LINUX_HOST.md](LINUX_HOST.md)) |

More, for whoever updates the server: [I deployed, and the dashboard still shows the old thing](#i-deployed-and-the-dashboard-still-shows-the-old-thing).

### Admin locked out

| Symptom | Likely cause | Fix |
|---|---|---|
| Forgot the admin password | — | On Windows, right-click the cat icon on the PC and choose **Reset the admin password...** ([how](WINDOWS_HOST.md#forgot-the-admin-password)). On a Linux server or a by-hand install, whoever looks after it makes a one-time code there: [Admin locked out: on the server](#admin-locked-out-on-the-server). A Mac install can't reset it yet |
| First-run setup asks for a code you don't have | Proof-of-possession by design: the code is on the server | On the Windows installer, Setup's last page shows it (run Setup again for a fresh one). Otherwise whoever looks after the server reads it there: [Admin locked out: on the server](#admin-locked-out-on-the-server) |
| Login rejected even with the right password | Failed-login backoff | Wrong attempts back off exponentially per source (1 s doubling, capped at 5 min). Wait it out, then log in |
| Settings → System → Advanced says "Advanced settings … need an admin sign-in in this tab" and the Admin card says **signed in (view only after reload)** | The page was reloaded more than the reload window after your last admin change (set shorter than the hour; past the hour the sign-in is over and the card says **signed out**). The admin sign-in lives only in the tab's memory (by design); inside the window a reload takes it back from the session cookie by itself, but past it the cookie only renders pages and changes nothing, and the server withholds the Advanced section and secret values from it. Also seen when the window is set to 0, and behind a reverse proxy that shows the browser another scheme or port than the dashboard's own (the resume is same-origin only) | Press **sign in** on that note, or **sign in again** on the Admin card. Advanced appears straight away, no reload. The window is Settings → System → Advanced → Security → **Stay signed in after a reload** |
| **sign out** on a reloaded page asks for the password | The page was reloaded after the reload window ended (when it is set shorter than the hour). The server ends a session only for a tab that proves it holds one — the cookie alone cannot sign anyone out, or a page on another site could. Inside the window the page takes its sign-in back and signs out without asking | Enter it once; the browser is then signed out for real, reloads included |
| The Admin card says **Not signed out — the Domovoi server did not answer** (or **answered 502**) | You pressed **sign out** while the server was down or restarting, so the server never ended the session; the browser is still signed in, and says so | Press **try again** once the server is back (Settings → System → About & updates shows when). Until then the session is live |
| A reload, or a new tab, is still signed in as the admin without the password | Working as intended: for an hour (by default) after your last admin change in a browser, that browser's reloads and new tabs stay signed in. Only that browser — another device needs the password | To end it now, **sign out** (Settings → System → Advanced → Admin). To shorten it, or turn it off (0), Settings → System → Advanced → Security → **Stay signed in after a reload** |
| The dashboard says **Signed out after 1 hour without admin activity** | Working as intended (1.4.0 and later): an admin sign-in signs out after 1 hour idle — an hour with no change made as admin. Pages that refresh themselves don't count, so a tab left open doesn't stay admin | Press **sign in** on the notice (or the Admin card) when you next need to change something. Everyday use never needs it |

### The app or dashboard says "too many wrong tokens"

The household token is what a phone or a browser presents so the server
knows it belongs to the household (Settings → Household → Phones & browsers → Household token on
an admin's dashboard). The server counts wrong tokens **per address**. It
allows five, then makes that address wait: 1 s, doubling, up to 5 minutes.
The answer is `429` with `Retry-After`. While the wait runs, every device
at that address is turned away, even one holding the right token. A device
that keeps sending an old token restarts the wait each time it ends.

| Symptom | Likely cause | Fix |
|---|---|---|
| The app shows **couldn't load rooms**, **calendar unavailable** and **offline**, and Videos says `429 Too Many Requests … too many wrong X-Device-Token values`. Or a browser shows the same 429 on every panel | Something at that address is sending a household token this server no longer accepts. Usually it is a **browser tab or an app that was paired before the server was reinstalled, moved to a new machine at the same address, or had its household token changed**: for example, an old dashboard tab left open in the phone's own browser locks out the app on that same phone | 1. Find the old holder on that device: an open dashboard tab on the server's address (close it, or pair it again), another app, or an old kiosk link with `device_token=` in it. 2. Wait up to 5 minutes. 3. Pair again with the current token: the app's card or Settings → Household → Phones & browsers → Household token → **replace**; in a browser, **pair again** or **sign in as admin**, which fetches the token by itself. In the app you can also forget the server (tap the server name at the top, then the **✕** on its row) and add it again |
| The app shows **Domovoi doesn't recognise this phone any more** | The server refused the household token this phone holds, and the app stopped sending it | Paste the current household token into the card and press **pair again**. If the card counts a wait down, the new token is tried when the wait is over. If it was a passing fault on the server (its database not answering refuses every token), **try the old token again** |
| The app shows local media and **This looks like a different Domovoi, or it was reinstalled** | The server at the saved address proved a different identity from the one this phone trusted. The app sends it nothing until you decide | If you reinstalled or replaced your Domovoi, compare the new fingerprint with the dashboard's Settings → System → About & updates, then press **it's my Domovoi — trust it again**, and paste that server's household token on the pairing screen that follows (the old token is forgotten with the old identity). Away from home, don't |
| A room only blinks red ("no server") after the server was reinstalled, and Settings → Rooms says **a room device at … checks this server's identity but never joins** | The room was set up for the server's old identity (or for another house) and trusts only that key. Nothing the new server says can change that, by design | Set the room up again for this server: prepare its card again from Settings → Rooms and write it (a spare computer or phone: pair it again). Keeping the server's identity across a reinstall avoids this |
| Pasting the household token says **That token doesn't match this server** | The token is another server's, or an old one: after a reinstall the server has a fresh token, and a custom one you chose before is gone | Copy it from **this** server's dashboard: Settings → Household → Phones & browsers → Household token. Each paste is checked once with the server, so a few wrong ones make it ask you to wait (it counts down) |
| A page or the app says **auth check unavailable**, or **Couldn't check it with the server** | The server could not reach its database for a moment (a restart, too many connections) | Try again in a few seconds. Nothing is dropped, and it doesn't count as a wrong token |
| The dashboard says **This Domovoi doesn't recognise this browser any more** | The server refused the household token this browser stored, and the browser stopped sending it | **pair again** (paste the current token) or **sign in as admin**. Try **try the old token again** only if the server had a passing fault |
| The dashboard says **This Domovoi asked this address to wait** | Too many wrong tokens came from this address, often from another tab or device | Wait out the countdown. The browser sends nothing meanwhile and tries again by itself. Then find whatever still holds the old token (first row) |

### The server's memory looks full

**Where to look:** Settings → System → Health → Server → **memory** (signed in as the admin). The row reads like *using 9.4 GB for programs · 31 GB file cache (handed back when needed)*; **what uses it** opens the breakdown, largest first: each Domovoi service (the server, the dashboard, the updater, Ollama when it runs as a service on that box), each Docker container under a plain name (the music player for a room, the database, the web search helper, a plugin's container, the wake-word trainer; anything else is "other container" with its name), and the few other programs using the most, by name only. A source that couldn't be read in time is left out with a line saying so. The numbers come from the server's `/proc/meminfo`, `systemctl show -p MemoryCurrent`, `docker stats --no-stream` and `/proc/<pid>/status`; a Windows or Mac dev server says *not available on this system*.

| Symptom | Likely cause | Fix |
|---|---|---|
| The total looks nearly used up, but Health says most of it is **file cache** | Normal. Linux keeps files it read lately (music, models, the database) in memory that nothing else is using, and hands it to programs the moment they ask. On a dedicated Linux box Domovoi leaves it there (the memory row says *file cache isn't trimmed here*) | Nothing to do. An operator who wants it trimmed anyway sets `enabled=on` in `/etc/domovoi/cache-trim.conf` ([LINUX_HOST.md](LINUX_HOST.md#the-file-cache-trim)). Only *for programs* is memory programs hold; Health turns amber (*running low*) when less than a tenth is left for programs |
| **On the Windows installer:** Windows is short of memory (Task Manager shows a big *Memory Compression*, the disk busy with paging) while Domovoi runs | Domovoi's private Linux is a virtual machine. It may use up to its share of the PC (Health → **This PC**; by default the installer's: half the RAM, between 24 and 32 GB, and 10 GB on a PC under 24 GB; RAM minus 8 GB up to 64 GB on installs older than 1.1.0), and file cache inside it counts as used to Windows. WSL hands cache back only once the VM has been idle, which a house assistant rarely is. Domovoi trims it itself: every 2 minutes, file cache above max(4 GB, a tenth of the VM) that nothing holds open is handed back (the memory row says *file cache is trimmed automatically above N GB · last trimmed …*). An install gets the trim with its next Domovoi update | Open the breakdown first: a large **wake-word trainer** (a training run in progress) or **other container** is a real user of memory, and so is a large Domovoi service. If the memory row doesn't mention trimming yet, update Domovoi (Settings → System → About & updates). If Windows is still short, give Domovoi a smaller share: Health → **This PC** → **Memory**, below the automatic value, then **Save** and **Restart Domovoi now** (a couple of minutes offline) or restart the PC. Under 16 GB the AI models, speech recognition and the rooms' music may not all fit; wake-word training needs 24 GB. The card comes with the Windows installer from 1.1.0 on: run the newest Setup to repair an older install |
| A **music player for a room** uses hundreds of MB | MPD's database of the library and its buffer | Normal for a large library. One per room |
| **Programs** keep growing and Health stays amber | Something really is holding memory | The breakdown's largest line names it. A Domovoi service that grows for days: restart Domovoi (Settings → System → About & updates) and report it with **Save logs for support** |

---

## Operators and developers

For whoever runs the server: commands on the server or the Pi, logs, configuration files and Docker. On the Windows installer nobody has a shell inside Domovoi's Linux; use [On the Windows installer](#on-the-windows-installer) instead.

### Restarting by hand

When the dashboard can't restart Domovoi ([Everything offline, dashboard up](#everything-offline-dashboard-up)):

- **Over SSH** on a Linux server: `sudo systemctl restart domovoi-core`.
- **On the Windows install:** `Restart-Service DomovoiHost` from an administrator PowerShell.

### A support session (admins, a satellite the Diagnostics tab can't explain)

When a satellite misbehaves and its drawer's **Diagnostics** tab doesn't
say why, an admin can open a shell on it from the dashboard, without SSH:

1. Settings → Household → Rooms, open the room, the **Settings** tab.
2. Turn on **Allow support sessions** (sign in again first if your sign-in
   is more than five minutes old). It stays on for that satellite only.
3. Press **Open support session**, type the admin password, and use the
   terminal. You are the satellite's service account, not root: restart
   the service, read logs under `~/.domovoi`, check the network. For a root
   task use what already exists (a satellite upgrade, Restart, a screen and
   keyboard).

It closes after 30 minutes (warnings at 5 and 1), or after 10 minutes
without typing, and the satellite restarts its service afterwards. The
room hears that it started and ended, its light breathes magenta, and every
dashboard shows a banner with **End**; anyone in the house can end it, or
say "end support session" in the room. Each session's transcript is in
Settings → System → **Support sessions** for 30 days. Only a Raspberry Pi
on a card prepared by Domovoi whose account can't use sudo offers it (press
**Upgrade satellite** on an older one); turn the switch off again when you
are done.

### Satellite won't connect: on the Pi

First stop on the Pi: `systemctl status domovoi-satellite` and `journalctl -u domovoi-satellite -f`.

| Symptom | Likely cause | Fix |
|---|---|---|
| Room never appears in Settings → Household → Rooms | Wrong `domovoi_url` in the Pi's `~/.domovoi/config.toml` | It must be a WebSocket URL to the **core**, port **6370**: `ws://<server>.local:6370` — `ws://`, not `http://`, and not the dashboard's 6369 |
| `.local` hostname doesn't resolve from the Pi | mDNS flakiness | Use the server's LAN IP in `domovoi_url`, or fix mDNS; conversely, from Windows, install Bonjour to resolve the Pi's `.local` name |
| Connection refused | Core not running, or Windows firewall blocking inbound 6370 | Confirm the core is up (`http://<server>:6370/v1/health` from another machine); add an inbound allow rule for the port in Windows Defender Firewall |
| Service inactive after reboot | systemd unit not enabled | `sudo systemctl enable --now domovoi-satellite` (PROVISIONING.md §8) |
| Dashboard **Restart satellite** button reports failure | Missing self-restart sudoers entry on the Pi | Add the one-line entry from PROVISIONING.md §8.1 — exactly `<user> ALL=(root) NOPASSWD: /usr/bin/systemctl --no-block restart domovoi-satellite.service` (sudo matches the whole argument list; `--no-block` is load-bearing) |
| Voice "fix the wifi" / the Wi-Fi watcher does nothing | Missing sudoers entry, or the recovery refused to guess | Add the entry from PROVISIONING.md §6.7 (`nmcli connection up id domovoi-home` on a NetworkManager unit, `wpa_cli … reassociate` otherwise). A log line `wifi recovery not run: …` says why it held back: the house network was not in the last scan while the link was up, or the setup hotspot profile is still on the unit (reboot it after the satellite upgrade, §8.4) |
| TTS chops mid-word for hours at a time | AP rate-control wedge (rx bitrate stuck at 1 Mbit/s) | The satellite's Wi-Fi watcher auto-reassociates once it has lost the server and the server stops answering; say "fix the wifi" to trigger it immediately, or tune `[wifi]` in the satellite config |
| The satellite's clock or time zone differs from the server's (log lines in the wrong zone, or dated months ago) | A Pi has no battery clock and Pi OS ships in Europe/London; a hand-built unit has no `domovoi-sync-time` helper, or the sudoers line for it is missing | A prepared card syncs both from the server at stage 1, stage 2 and on every connect (look for `time sync:` in the satellite log). On a hand-built unit run `sudo timedatectl set-timezone <zone>` once, or install the helper per PROVISIONING.md §8.2 |

### A satellite died while nobody was using it (the Health section and Last outage)

When a satellite went offline while nobody was using it, the Pi's own log is often gone (it lives in memory), but the server keeps what the satellite reported. Open the room in Settings → Household → Rooms; the **Settings** tab has a **Health** section and, under it, a **Last outage** block; the **Logs** tab has a **retained on the server** view beside the live ring.

**Reading the Health section** (the room drawer's **Satellites** tab: open the satellite, then its Settings). One sample a minute while the satellite is connected, and the last one is kept when it goes offline (the pill says *kept from before it went offline*). What to look at:

| Field | Healthy | What a bad value means |
|---|---|---|
| memory | 60–120 MB, peak not far above | Climbing towards 300 MB: a leak; the client exits and restarts itself at `[health] rss_limit_mb` while idle (the Last outage block then says `RSS … above the limit`) |
| cpu | a few % idle, system under 30 % | Pinned at 100 % with nothing to do: a reconnect storm (see *reconnects* and the retained log for `reconnecting in`) or a predict loop stuck behind throttling |
| temperature | under 70 °C, *never throttled this boot* | A red pill names the live `vcgencmd` flag (`under voltage`, `throttled`, `soft temp limit`): the power supply or the case. *throttled earlier this boot* means it happened and recovered |
| uptime | days, with few reconnects | A short uptime you did not cause is a reboot (power cut, the watchdog, the reboot helper); many reconnects on a long uptime is the link |
| wi-fi | 20–70 Mbit/s, NetworkManager *connected* | 1 Mbit/s on an IDLE link is the beacon rate and normal; *disconnected* or no link data while the room is offline is the radio |
| microphone | about 33 fps, wake loop a fraction of a second ago | 0 fps while the mic is on: the USB array stopped delivering (after two checks a minute apart the client reopens the stream, then restarts itself if it is still silent); a wake loop *ago* value that grows while nobody is talking: the mic thread is stuck (the client restarts itself once it has been idle 60 s with no tick, seen twice). Neither counts while a turn, chat, drop-in call or recording is running, nor while capture is stopped on purpose (a refused approval) |
| reachability | *gateway answers*, core reachable, ws up | *gateway silent* (no answer on TCP 53/80/443 nor to a ping, or no default route) with the core unreachable is the network, not Domovoi: after 5 min the client runs the Wi-Fi recovery (sharing one cooldown with the Wi-Fi watcher), after 15 min it reboots through `domovoi-reboot` (new cards; PROVISIONING §8.3 for existing ones), at most once an hour. Nothing is touched while the gateway answers, or while the core's own machine answers (a refused port is an answer): that is the core being down |
| handles | a few dozen fds | Hundreds and climbing: a leak; the client exits at 512 |

**Reading Last outage.** It is what the satellite's previous process life wrote to its SD card before it ended, delivered in its next hello:

* **exit reason** — `self-check: …` names the check that restarted it (the table above); `shutdown: requested` is a restart someone asked for (a config save, the Restart button, an upgrade); *unknown* means the process never got to write one: a power cut, the kernel's OOM killer, or a kernel/firmware wedge (then look at *uptime* — a reboot — and the offline table).
* **the offline table** — one row per failed connect while it was disconnected: the failure (`tcp_refused` = the core's port is closed, the core is down; `tcp_timeout` / `dns` = nothing answers, the network; `closed_before_ready` = the core took the socket and refused the session: pairing, approval — check Settings → Household → Rooms for a pending approval), whether the **gateway** answered (silent = the Pi's own link or the router), whether the **core** answered, the link state, and the action the client took.
* **self-checks** — the last actions it took and why. An action ending in `_held` is one the **restart budget** stopped: a satellite restarts or reboots itself at most 3 times in a rolling hour (at most 1 of them a reboot), counted across restarts in `~/.domovoi/self-restarts.json`; past that the check only logs `HELD BACK` (every 10 minutes) and `last-health.json` shows `restart_budget` with `spent: true`. Every check also has to see its condition twice in a row before it acts. A unit that keeps hitting the budget has a real fault the restarts are not fixing — read the retained log for the `self-check:` lines.

**The retained log** (Logs tab → *retained on the server*) is the Pi's own log as it pushed it, including the lines marked `[offline]` that it wrote while it could not reach the core — the part that used to be lost. It survives the Pi dying and the core restarting; the last 1 MB per room is kept.

A room that shows **no health sample yet** runs satellite software older than 1.0.0: upgrade it from the Overview tab (Maintenance), then it reports within a minute.

### No TTS audio: on the satellite

| Symptom | Likely cause | Fix |
|---|---|---|
| No speech at all, LEDs show "speaking" | Pi playback path, not the server | Check speaker power/cable; on the HAT verify the codec/overlay smoke test (`aplay`) from PROVISIONING.md §5; check `journalctl -u domovoi-satellite` for PortAudio device errors |
| No speech on an XVF3800 satellite | `output_device` not pinned to the array | Set `input_device` / `output_device` (device-name substrings are reboot-proof) in `[audio]`; the client logs a startup warning when the xvf profile runs with output unset. Find IDs with `python -m satellite.client --list-devices` |
| Domovoi is much quieter than music | TTS engines normalize well below full scale | Raise `[playback] gain` on the satellite (2.0–4.0 typical); it scales TTS and greeting clips but leaves music untouched |
| Speech is choppy ("It's Wednes…day…") | WS delivery jitter draining the audio buffer, or the Wi-Fi rate wedge | Confirm `[playback] tts_prebuffer_sec` isn't set to 0; check the Wi-Fi watcher rows above |

### Wake word: on the satellite

| Symptom | Likely cause | Fix |
|---|---|---|
| Never triggers even at a lower **Wake sensitivity** | Mic level too low (HAT boards) | Check mic capture with `arecord` and let the boot-time mic-gain auto-tune run |
| Custom wake word never fires after "push to room" | Model/sidecar mismatch on the Pi | The push writes the slug to `~/.domovoi/wake` and the model must exist as `~/.domovoi/wake_models/<slug>.onnx` (synced from the server's `/v1/wake-models` channel). Check the satellite log for sync errors; delete the `~/.domovoi/wake` sidecar to revert to the configured word |
| No greeting or chime after the wake word, only the light | `[wake] ack_mode = "none"` (or, with ack_mode unset, `[greeting] enabled = false`); or music was playing (the spoken greeting is skipped then); or `mpg123`/`aplay` is missing, or can't open the output device | Set the acknowledgement in the satellite's Settings; the log says `wake ack: greeting skipped (music was playing)`, `could not run …`, or `… exited with status N …` — for the last, check `[music] alsa_device`. Without `mpg123` (`wake ack: mpg123 is not installed`) the satellite plays the chime instead of the greeting until the boot step installs it: reboot it with the network up |
| (Developers) model scores never move when feeding audio manually | openWakeWord chunk-size quirk | `predict()` needs chunks in multiples of 80 ms (1280 samples @ 16 kHz); sub-minimum chunks make the model silently return nothing. The client accumulates 30 ms mic frames into 1280-sample slices — keep that buffering if you touch the audio loop |

### Wake-word training: on the server

The whole output of a word's last training run is in `~/.domovoi/wake_trainer/logs/<slug>.log` on the server. The household side is [Wake-word training](#wake-word-training).

| Symptom | Likely cause | Fix |
|---|---|---|
| "Docker is not running" / "Docker is not installed on this server" | Training runs in a Docker container | Start Docker (`sudo systemctl start docker`; Docker Desktop on a development PC). The provisioning installs Docker Engine on a Linux server and the Windows install |
| The log says `backend = CPU` on a box with an NVIDIA GPU | The trainer's own GPU check failed at the start of that run | As for "Docker can't reach the GPU" above; [DOCKER_TRAINER.md](../scripts/wake_word/DOCKER_TRAINER.md#troubleshooting) has the one-line check |
| `docker ps` shows a `domovoi-wake-train` container while no word trains | Left over from a run the core could not stop (killed hard) | `python scripts/wake_word/train_wake_word.py --stop` from the checkout as the service user, or restart the core, which removes it at its first check |

### Domovoi answers itself / a turn nobody spoke

The satellite hears its own voice, transcribes it, and routes it as a new
command. The tell is a turn whose `user_text` is the *previous* turn's
`assistant_text`: "Stopped." comes back seconds later as the question
"stopped.".

Barge-in is the usual door in: it arms for the whole of playback and fires on
250 ms of anything VAD calls speech, so residual echo that the AEC didn't
fully cancel can trip it — and the frames that tripped it are carried into the
next capture as its opening audio. The core now drops a turn it recognizes as
its own reply verbatim (look for `self-echo: dropping barge-triggered turn`),
but that is a net under the problem, not a fix for it.

| Symptom | Likely cause | Fix |
|---|---|---|
| A turn's `user_text` is the previous turn's `assistant_text` | Barge-in firing on speaker echo | Set `[barge_in] require_wake_word` back to `true` for the room (dashboard → satellite → Settings); it is the default, so someone turned it off. Only the wake word then interrupts, and the echoed frames are not carried into the capture |
| Same, but you want to keep talk-over interruption | Detector tuned below the residual echo floor | Raise `[barge_in] min_speech_ms` (250 → 500–700), raise `vad_aggressiveness_during_tts` (→ 3), raise `[noise_gate] dbfs` (the XVF3800 profile ships a deliberately permissive −60 dB) |
| Turns tagged `barge-in` in the Conversations tab that you didn't start | Same root cause; the pill is the diagnostic | The Logs tab shows the matching `barge-in detected` line with its timestamp |
| The wake greeting appears at the start of transcripts, or a turn is dropped as `greeting echo` | Older satellite software plays the greeting while it is already listening | Upgrade the satellite (Settings → Household → Rooms → the room → **Satellites** → the satellite → **Upgrade satellite**). A current one plays the greeting to the end, then listens, and its log shows `wake ack: … listening N ms after the wake word`. Until then, check `[music] alsa_device` — on an XVF3800 it must be the array (`plughw:CARD=Array,DEV=0`), not `default` |
| Long recordings of room conversation as one "command" | A barge opened a capture with no pre-speech timeout | It runs to `[listen] max_record_seconds` (default 30 s). Lower it, or stop the barge from misfiring above |

### Music: on the server

Per-room playback = an MPD container per room on the server + `mpg123` on the Pi consuming its HTTP stream. Check both ends.

| Symptom | Likely cause | Fix |
|---|---|---|
| "Playing X" but no sound, on a hand-built satellite | `mpg123` missing on the Pi | `sudo apt install mpg123` (PROVISIONING.md §3) |
| No sound, `mpg123` installed | Wrong ALSA device for music | Set `[music] alsa_device` on the satellite (HAT default `plughw:0,0`; on the XVF3800 pin it explicitly to the array so audio routes through its speaker and AEC) |
| Music stopped in every room after an update or a restart; "A container failed: The music player for … stopped (exit code 128)"; plays answer "I couldn't reach the music player." and the core log says `could not connect to MPD at 127.0.0.1:66xx: Connection refused` | The players' starts failed (exit code 128) and Docker never retries a start that failed, `unless-stopped` or not. The usual reason: an empty `podcasts` or `audiobooks` folder inside the music folder was deleted (it looks like clutter in the library, but each room mounts those folders there, and Docker can't make the folder itself in the read-only music mount); the players keep running until the next restart, then none will start ("make mountpoint "/music/audiobooks": … read-only file system"). The other: on a Windows install, Docker started before the music folder was mounted | Current versions recover by themselves: every start makes those two folders again first, the core retries the rooms its start couldn't start for about 10 minutes, a music command starts its stopped room once and tries again, and the container guard starts a stopped player before it reports it (it reports only a start that fails, with Docker's reason). The installer and the update unit also order Docker after the media folders (`/etc/systemd/system/docker.service.d/50-domovoi-media.conf`, from the next boot on). On an older version, or to see why: on the server (inside the WSL distro on Windows) `docker ps -a --filter name=domovoi-mpd-` lists them, `docker inspect -f '{{.State.Error}}' domovoi-mpd-<room>` gives Docker's reason, `findmnt /srv/media/music` shows whether the folder is mounted; make the missing folder in the music folder (an empty `audiobooks` or `podcasts`), then `docker start domovoi-mpd-<room>` (or restart Domovoi). A reason that stays ("bind source path does not exist", "port is already allocated") is in the guard's incident too |
| Room's music never starts, other rooms fine | That room's MPD container unhealthy | `docker ps -a | findstr domovoi-mpd-` — the container is named `domovoi-mpd-<room>`; check `docker logs` on it, `docker start` it, or delete it and reconnect the satellite (the provisioner recreates it; port assignments persist in the `mpd_rooms` table) |
| First room ever takes ages / warning about provision timeout | First MPD boot scans the whole library | Normal on a big library — the provisioner waits 30 s (`MPD_PROVISION_TIMEOUT_SEC`) then logs a warning; the container keeps scanning in the background |
| Track "plays" but library files aren't found | `MUSIC_DIR` mismatch | MPD containers mount `MUSIC_DIR` (default `~/Music`) read-only as `/music`. If you changed `MUSIC_DIR`, existing containers still mount the old path — remove the `domovoi-mpd-*` containers so they're recreated with the new mount |
| First second of every song stutters, or playback starts after a ~5 s pause | `music_ready` handshake not completing | The Pi primes its stream buffer (`[music] prime_sec`, default 1.0) then sends `music_ready`; if the frame never arrives, the server resumes anyway after `MUSIC_PREPARE_FALLBACK_SEC` (5 s). An old satellite build or a dropped WS causes the fallback path — update/restart the satellite |
| First play in a room after its MPD restarted is silent (music LEDs on, no sound); the Pi log says `mpg123 exited rc=1` with `Connection refused` or `no data at all from network resource`; the next play works | The room's stream wasn't open yet — MPD opens its http output only once it actually plays, and every start leaves it paused first | Fixed on both ends: the core opens a closed stream (`pause 0` + `pause 1`, nothing audible) and probes for HTTP 200 before `music_start` (`MUSIC_STREAM_READY_TIMEOUT_SEC`, 3 s), and the Pi retries a refused stream for ~8 s. If it still fails, the Pi logs `music: giving up`, turns its music LEDs off and (with a current core) sends `music_failed`, and the core pauses that room's MPD. Probe from the server with `curl -sS -m 3 -o /dev/null -D - http://127.0.0.1:<port>` — a serving stream prints `HTTP/1.1 200 OK` headers (then the command times out on the endless stream, which is expected); a bare TCP connect proves nothing (Docker's port proxy accepts it even while MPD refuses), and on Windows `curl -m 2` reports a refused port as a timeout |
| Music suddenly very quiet in one room | Stale MPD volume state | Shouldn't persist: the provisioner pins every (re)started MPD to 100% and the satellite's hardware mixer is the one true volume. Restart the room's container, then use the normal voice volume command |

### Acquisitions: on the server

| Symptom | Likely cause | Fix |
|---|---|---|
| Row stuck in `claimed` | The fulfiller crashed mid-job | The row stays marked as claimed by that plugin until it finishes or fails it — check the plugin's log in `~/.domovoi/logs/plugin_<slug>.log`, fix what broke it (network, toolchain), and restart the core so the fulfiller's worker comes back up |
| Row flips to `failed` | The fulfiller retried and gave up | Terminal after 3 attempts (`ACQUISITION_MAX_ATTEMPTS`); the row's `error` field (dashboard detail / `GET /v1/acquisitions`) says why — commonly a dead URL or provider-side failure |

### Dashboard can't reach the core

The dashboard (port 6369) is a separate process that reads the shared Postgres and calls the core's admin API on port 6370. When the core is unreachable, pages still load from the database, but live state degrades.

| Symptom | Likely cause | Fix |
|---|---|---|
| Rooms show status `unknown`; live cards empty; action buttons fail | Core not running or unreachable from the web process | Check `http://localhost:6370/v1/health`; start the core (`sudo systemctl restart domovoi-core` on a Linux server, `python -m domovoi.main` on a by-hand install; on the Windows installer, restart Domovoi from its icon). The web backend deliberately degrades instead of erroring |
| Both on the same box but still unreachable | Core URL override wrong | The web process finds the core via `DOMOVOI_URL` (default `http://localhost:6370`) — unset it or point it at the right host |
| Dashboard unreachable from another device on the LAN | Bind/firewall | The web backend binds `0.0.0.0:6369` by default (`WEB_HOST` / `WEB_PORT`); allow inbound 6369 in Windows Defender Firewall |
| Dashboard up but every page errors | Postgres down | See [Docker issues](#docker-issues) — both processes need the `domovoi-postgres` container |

### Everything offline: on the server

The household side, and what the dashboard does by itself, is [Everything offline, dashboard up](#everything-offline-dashboard-up).

| Symptom | Likely cause | Fix |
|---|---|---|
| The core keeps restarting (Version: **last freeze** keeps changing) | Something freezes it again each time | Read `~/.domovoi/logs/core-watchdog.log`: each report names the stuck thread and line (`(the event loop)` marks the loop's). A plugin's worker there points at that plugin: disable it and tell its author. Report anything in the core with that file attached |
| **last freeze** says *database probes ... got no answer* | Postgres was stuck (not down: a down database is not counted) | `docker logs domovoi-postgres`, and the box's disk and memory |
| **Restart the core** missing, with *Restart=no* | A hand-written core unit | Press **Restart Domovoi** once the core answers (the update run adds the drop-in), or add `Restart=on-failure` yourself |
| **Restart the core** missing, with *Restart=on-abnormal* (or `on-watchdog`, `on-success`) | A restart policy of your own, which doesn't start a core that exited with 70 | The update run leaves it (its last update warns); set `Restart=on-failure` in a drop-in if you want the watchdog's restarts |
| Satellites: *The database isn't answering, so satellites can't connect* | Postgres is down: the core can't serve without it, and the dashboard's own check fails too | Restarting the core won't help, so no button. `docker ps -a --filter name=domovoi-postgres` (Windows) or `systemctl status domovoi-db` (Linux) |
| Satellites: *The server's core is running but can't answer* (Home: *running but can't answer · most likely its database*) | The core's event loop answers (`/v1/alive`), its health check doesn't: almost always its database | As above; once the database is back the core answers by itself |
| After a power cycle, `journalctl -u domovoi-core` shows nothing before the reboot | The journal lived in RAM | Updates keep it on disk from now on ([LINUX_HOST.md](LINUX_HOST.md#the-loop-watchdog)); `core-watchdog.log` is on disk either way |

### Chat: on the server

When a chat gets no reply, the exception itself, with Ollama's address, is in the web backend log (`chat stream failed (thread …, model …, <code>)`). The codes are listed in [API_REFERENCE.md](API_REFERENCE.md), §3.18.

| Symptom | Likely cause | Fix |
|---|---|---|
| "Domovoi couldn't reach its AI." | Ollama is stopped, restarting, or `OLLAMA_URL` points elsewhere | Check `ollama ps` / `systemctl status ollama` on the server, and `OLLAMA_URL` (default `http://localhost:11434`) |

### I deployed, and the dashboard still shows the old thing

The dashboard is static files, and a browser may reuse a file it already
has without asking. A page that is already open keeps running until it
reloads.

| Symptom | Likely cause | Fix |
|---|---|---|
| You pulled and restarted, opened the dashboard from a bookmark or a pinned tab, and it is unchanged | The tab or the browser's copy is older than the restart | **Reload once** — plain Ctrl-R (Cmd-R, or pull-to-refresh on a phone). No hard refresh, no clearing site data |
| Only ONE browser is stale and it has a service worker (a `localhost` or `https://` origin) | A worker registered under the old cache-first rules answers before the network, and it is already in the browser | Reload twice, once. `http://<host>:6369` is not a secure context, so no worker registers there and this cannot happen on the LAN install |
| Everything is stale on every device and a reload does not help | The box did not actually take the release | `GET /v1/admin/version` on the core, with the household token as `X-Device-Token`: compare `running_sha` with `checkout_sha`. A pull without a restart leaves them different |

To check what a given tab is running rather than guessing: its console has
`window.__DOMOVOI_BUNDLE__`, and `GET /api/bundle` on the box says what it
would serve now. Same value = that tab is current.

The mechanism, and what it does and does not promise:
[API_REFERENCE §3.22](API_REFERENCE.md#322-the-static-mount-and-how-a-front-end-change-reaches-a-browser).

### Admin locked out: on the server

| Symptom | Likely cause | Fix |
|---|---|---|
| Forgot the admin password | — | On a Linux server or a by-hand install, as the user Domovoi runs as, in a terminal: `python -m domovoi.main --reset-admin` (on a `provision.sh` box: `cd /opt/domovoi && sudo -u domovoi -H .venv/bin/python -m domovoi.main --reset-admin`). It shows a one-time code (15 minutes, one use, five tries). On the dashboard, from your home network and not through a proxy or tunnel, choose sign in, then **Forgot password?**. The old password works until the new one is set; phones and rooms stay connected; admin sign-ins end. On a house that was never set up, and on a Mac, the command writes a fresh setup code instead |
| First-run setup asks for a code you don't have | Proof-of-possession by design | Read it from `~/.domovoi/setup-code.txt` on the server, as the user the core runs as (on a box set up by `scripts/linux/provision.sh`, that is `domovoi`: `sudo cat /home/domovoi/.domovoi/setup-code.txt`). The core prints it only when it runs in a terminal; it is never in `journalctl -u domovoi-core`, which shows only where the file is. If the file is gone, `--reset-admin` mints a new one |
| Logged in on the dashboard but core admin endpoints 401 | Not using the bearer token | Mutating endpoints accept only `Authorization: Bearer <token>`; the cookie exists solely for page loads. Tokens are shared across both processes — one login covers dashboard and core. See [Security & Privacy](SECURITY_PRIVACY.md) |

### GPU / CUDA issues

| Symptom | Likely cause | Fix |
|---|---|---|
| STT fails at startup: cuBLAS/cuDNN DLLs not found (Windows) | NVIDIA DLL preload didn't run or wheels missing | `domovoi/bootstrap.py` must preload `nvidia/cublas`, `cudnn`, and `cuda_nvrtc` DLLs from pip wheels **before** anything imports `ctranslate2`/`faster-whisper` — don't reorder imports in `domovoi/main.py`. If you have no system CUDA install, make sure the NVIDIA pip wheels are present in the venv |
| Whisper model won't load / out of VRAM | Model too big for the GPU | The core starts anyway on `WHISPER_CPU_FALLBACK_MODEL` (default `small.en`, cpu, int8) and the Models page shows a banner with the load error. Set a smaller `WHISPER_MODEL` (Settings → System → Advanced → Speech-to-text; default is `large-v3`), restart |
| `cuda` configured on a machine with no NVIDIA GPU | — | Same fallback and banner. `WHISPER_DEVICE=cpu` (Settings → System → Advanced → Speech-to-text; `WHISPER_COMPUTE_TYPE=auto` then runs int8), pick a small model, restart. Slower but functional — see the [FAQ](FAQ.md#can-it-run-without-a-gpu) |
| Satellites answer "I can't understand speech right now" | Whisper failed to load at startup, and so did the CPU fallback | The Models page banner shows the error (`GET /v1/admin/hardware` → `stt`; after setup it needs a household credential: the `X-Device-Token`, an admin Bearer or the dashboard cookie, so from a shell pass `-H "X-Device-Token: <the household token>"`). Fix the Speech-to-text settings or install the real clients (`pip install -e ".[real-clients]"`), restart the core |
| Responses stall for up to two minutes then fail gracefully | Ollama wedged or still loading a model | The per-request timeout (`OLLAMA_TIMEOUT_SEC`, 120 s) bounds the turn. Check `ollama ps`, GPU memory pressure from Whisper + both Ollama models, and consider a smaller tool model |
| The first question after a quiet spell takes most of a minute, the next ones are quick | Ollama unloaded the models (its own default is 5 min) and reloaded them cold | Domovoi sends `OLLAMA_KEEP_ALIVE` (default `24h`, Settings → System → Advanced → Models → *Keep models loaded for*) on every call; check it isn't blank or `0`, and that `ollama ps` shows the models between turns. See [CPU_HOST.md](CPU_HOST.md#memory-budget) |
| The satellite says "One moment." before an answer | The answer took more than about 3 seconds to start: a long question, a busy CPU | Nothing to fix now and then. If it happens on most questions, the Q&A model is too big for the box; see [CPU_HOST.md](CPU_HOST.md). Settings → System → Advanced → Models → *Say "one moment" when an answer is slow* turns the line off |
| The satellite says "Just a moment, I'm getting ready." | The question needed a model Ollama didn't have loaded, and the answer took more than about 3 seconds to start | Normal once after Ollama restarts. If it happens often, something is pushing the voice models out of memory — a third model (vision, Letta) or a big context window; see [CPU_HOST.md](CPU_HOST.md#memory-budget). The core log line `cold start in room=…` names the model |
| Driver just updated, everything broke | Driver/toolkit mismatch | Reboot first (Windows driver updates half-apply until then); then verify `nvidia-smi` works before blaming Domovoi |

### Docker issues

Compose commands run from the `domovoi/` directory (where `docker-compose.yml` lives). MPD containers are **not** in compose — they're created lazily per room.

| Symptom | Likely cause | Fix |
|---|---|---|
| Core can't reach Postgres | Container down | `cd domovoi && docker compose up -d postgres`; health-check with `docker ps` (container `domovoi-postgres`) |
| Port conflict on 6432 | Another service (e.g. pgBouncer, another stack) already bound 6432 | Domovoi publishes Postgres on 6432 precisely to avoid the default 5432 — if 6432 itself is taken, change the published port in `docker-compose.yml` and update `DATABASE_URL` to match |
| `psql -h <server> -p 6432` from another machine is refused | By design: Postgres, Letta, SearXNG and the MPD control ports are published on `127.0.0.1` only | Run `psql` (or anything else that needs the database) on the server itself, e.g. `docker exec -it domovoi-postgres psql -U domovoi -d domovoi` |
| Core logs `password authentication failed for user "domovoi"` on first boot | `docker compose up` ran before `python -m domovoi.env_bootstrap`, so the volume was initialised with the template password while `.env` carries a random one (or the other way round) | Make the two agree: either rotate the database to the `.env` value ([LINUX_HOST.md](LINUX_HOST.md#two-more-linux-notes)) or, on a brand-new install with nothing in it, `docker compose down -v` and start again with `env_bootstrap` first |
| Music in one room stopped once right after upgrading the core; log says `recreating it bound to 127.0.0.1` | That room's MPD container was created before the control port moved to loopback; port bindings can't be edited, so the core recreated it once | Nothing to do — the data volume carried over and the new container never trips this again. Say "play" to resume |
| Tables missing after a fresh setup | Migrations never ran | `docker compose run --rm flyway` (prod DB) and `docker compose run --rm flyway-test` (test DB) — they exit after migrating; that's normal |
| `pytest` refuses to run / can't find `domovoi_test` | Test DB missing on a pre-existing volume | The `domovoi_test` DB is only auto-created on a *fresh* Postgres volume; on an existing one create it manually, then `docker compose run --rm flyway-test`. The test suite hard-refuses any non-`_test` database by design |
| Web answers ("check that online", the weather, "double-check that") answer "I can't search the web right now — my search helper isn't running" | The SearXNG container isn't running. The core's log says `SearXNG isn't answering at http://localhost:6888` once | Saving **Yes** or **Sometimes** in Settings → Privacy → Internet starts it, and so do `dev.sh` / `dev.ps1` and the Linux update unit. By hand, from `domovoi/`: `docker compose up -d searxng` (the first start downloads the pinned image); Docker restarts it after reboots. Check with `docker ps --filter name=domovoi-searxng` and `docker logs domovoi-searxng`. It's localhost-only on port 6888, reachable solely from the server itself |
| Web answers say "I couldn't reach my search helper just now" | SearXNG answered with an error, or something that isn't its JSON (a wrong `SEARXNG_URL`, the container still starting) | Try again in a moment; if it persists, `docker logs domovoi-searxng`, and check `SEARXNG_URL` (default `http://localhost:6888`) |
| MPD containers won't start after changing `MUSIC_DIR` or Docker Desktop file-sharing | Stale mounts / unshared drive | Share the drive in Docker Desktop settings; remove the `domovoi-mpd-*` containers so the provisioner recreates them with current paths |
| Chat mode won't start | Letta container not up | Chat mode is off by default; enabling `CHAT_MODE_ENABLED` assumes `docker compose up letta` and the required Ollama models (including the embedding model) are pulled |

### Questions land on the wrong handler

**Symptom:** a plain question gets a tool's answer — "who wrote the odyssey"
comes back as "I'm not sure what to calculate", "who painted the mona lisa"
gets "Yes, that checks out", or a trivia question turns into a news digest.

**Cause:** the utterance missed every fast path and the LLM tool router
picked a tool for it. Small tool models on a CPU host do this: shown a
"verify a claim" or "look up a subject" schema, they read a factual
question as that job. The router prompt, the handlers' tool descriptions
and the per-handler tool-offer gate (`Handler.offers_tool`) all exist to
prevent it, and they are only as good as the model reading them.

**Check:** replay the routing corpus at the running core and read which
handler each case landed on — every `qa` case must come back with no
handler:

```bash
python scripts/eval_routing.py --core http://localhost:6370 --room bench
```

A single utterance is just `curl` at `/v1/intent`, with the household
device token as `X-Device-Token` (see
[SETUP_RUNBOOK.md, Step 4](SETUP_RUNBOOK.md#step-4--first-voice-turn)) — look at `matched_handler` and
`matched_path`, not the dashboard chat box, which never enters the router.
A bare `401` from that curl means the header is missing or stale, not that
routing is broken. `-H "X-Device-Token: $TOKEN"` carries any token an
admin chose (spaces, `$`, backticks, quotes) unchanged. What does break it:

* **A stray carriage return in the token file.** `$(cat …)` strips the
  trailing newline but not a CR. `od -c ~/.domovoi/device-token.txt | tail -2`
  shows it; the core rewrites the file with a bare `\n` when it starts, so
  a CR there means it hasn't restarted since an update.
* **An unquoted YAML value** (Home Assistant) — quote it, see
  [HOME_ASSISTANT.md](HOME_ASSISTANT.md).

**Fix:** try the other small tool model (`ollama_tool_model`, hot setting —
see [CPU_HOST.md](CPU_HOST.md)); if one phrasing keeps misrouting, an
anchored fast path or a tighter `offers_tool` gate on the handler that
poaches it is the deterministic fix. Re-run the corpus after either.

### Which logs to check

| Log | Where | What's in it |
|---|---|---|
| Recent problems | Settings → System → Health → Recent problems (admins); `GET /api/health/recent-problems` | The last 200 warnings and errors each of the core and the web logged since it started, newest first, credentials blanked as in the journal. Memory only: a restart empties it. "Report a problem" can add the newest 50 when an admin ticks *include recent problems* |
| Core log | `journalctl -u domovoi-core` on a Linux server; the `python -m domovoi.main` console on a by-hand install (level via `LOG_LEVEL`) | The whole voice pipeline: routing, handlers, MPD provisioning, workers. Millisecond timestamps; snapshot/health polling spam is filtered out for you |
| Core freezes | `~/.domovoi/logs/core-watchdog.log` (1 MB, one older copy); `core-faulthandler.log` beside it until the next start moves it in | Every time the core was ended for freezing: the reason, every thread's stack, the event loop's tasks. On disk, so it survives a power cycle ([Everything offline, dashboard up](#everything-offline-dashboard-up)) |
| Per-plugin logs | `~/.domovoi/logs/plugin_<slug>.log` (5 MB × 3 rotation) | Everything a given plugin does. Also tailed live on that plugin's dashboard detail page. Crank one plugin to DEBUG without drowning the core: `LOG_LEVEL_PLUGIN_<SLUG>=DEBUG` |
| Web backend log | `journalctl -u domovoi-web` on a Linux server; the `python -m web.backend.main` console on a by-hand install (`LOG_LEVEL`) | Dashboard API, realtime listeners, plugin web pages |
| Satellite log | `journalctl -u domovoi-satellite -f` on the Pi (level via `[log]` in its config) | Wake word, capture, playback, Wi-Fi watcher, sync channels, and one `health:` line every ten minutes |
| Satellite log, retained on the server | Settings → Household → Rooms → room → Logs → *retained on the server*; the file is `~/.domovoi/satellite-logs/<room>.log` (1 MB, one rotation) | The same lines, as the Pi pushed them — including `[offline]` lines written while it could not reach the core. Survives the Pi dying |
| Satellite health | Settings → Household → Rooms → room → Settings → System → Health; `GET /api/satellites/<room>/health`; the core log's `satellite health room=…` lines (one per ten samples) and `reports an outage from its previous life` warnings | Memory, CPU, temperature and throttling, uptime, mic rate, link, reachability — one sample a minute, 24 h kept; and what the previous process life left behind |
| MPD (per room) | `docker logs domovoi-mpd-<room>` | Library scan, stream/decoder errors for that room |
| Postgres / SearXNG / Letta | `docker logs domovoi-postgres` etc. | Infrastructure containers |
| The Windows installer | `C:\ProgramData\Domovoi\logs` (administrators only): `install.log`, `host.log`, `provision.log`, and `core.log` (the core's and the dashboard's journal from inside the distro, last 24 hours); the tray icon's **Save logs for support...** copies them | What Setup and the DomovoiHost service did, and what `provision.sh` printed, with the failing unit's last journal lines when the start fails. Passwords, tokens and setup codes are blanked as far as Setup can recognise them: look through a copy before you share it |

---

*Not covered here? Check the [FAQ](FAQ.md) for behavior that looks broken but is by design, or open an issue — see [Contributing](CONTRIBUTING.md).*
