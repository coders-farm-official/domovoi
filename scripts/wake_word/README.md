# Custom wake words ("Hey Domovoi")

A room wakes on openWakeWord models: one main word, and since 1.4.0 up to
five per room (a Pi Zero 2 W runs three). A new install's rooms are given
**Domovoi** (`domovoi_v1`, [section 5](#5-licence-sharing-a-model-trained-here));
rooms from an older install keep `hey_jarvis`, which is also every room's
word until its server gives it one. A household can train its own
("Hello Domo", "Hey Domovoi") on the Domovoi server, from the dashboard, with no shell. This page covers
turning training on, training a word, the settings, what a training does to
the server while it runs, and the licence of what it makes. How the trainer
image is built and run: [DOCKER_TRAINER.md](DOCKER_TRAINER.md).

## 1. Turn training on (once)

Training runs openWakeWord's recipe in a Linux container on the server:
Docker Engine on a Linux server and inside the Windows install's WSL
distro, Docker Desktop on a development PC. It needs a 12 GB image and
18 GB of training data, so it is off until an admin asks for it:
**Settings → Voice → Wake words → Wake-word training → Turn on wake-word training**.

Before it starts, the card says what training needs and what this server
has:

| | What training needs | Measured (2026-10-13) |
|---|---|---|
| **Disk** | About 32 GB the first time (the trainer image and its training data), then about 0.5 GB more per wake word. Refused unless that much plus 5 GB to spare is free where Docker keeps its images. | Image 12.4 GB on disk (4.1 GB compressed); training data 17.9 GB (17.3 GB of it one file); per-word run folder 0.5 GB; the model itself 205 KB. |
| **Download** | About 23 GB, once: the trainer's base image, the packages and models its build fetches, its training data, and the speech the false-wake test listens to (0.68 GB). | About 22.5 GB came over the network in a test install: the 3.2 GB base image, the build's packages and models, the 17.9 GB of training data (about 6 min on a ~90 MB/s line). |
| **Memory** | A 24 GB server: the line where the install picks the standard models (`MemTotal` of at least 22,528 MiB). On the Windows install that is a PC with about 32 GB, since its distro gets the PC's memory minus 8 GB. | Peak 14.7 GiB with page cache, 9.3 GiB of its own. |
| **Time per word** | About 20 minutes on an NVIDIA GPU (26 the first time). On the CPU, about 75 minutes on 8 cores; the card scales that to this server's cores. | RTX 4070 Ti SUPER; 8 CPU cores. Generating the synthetic speech is the slow part. |
| **While it runs** | On a GPU: the least busy card and some CPU; voice keeps working. On the CPU: most of the processor, so voice answers more slowly until the word is done. | |

The card refuses with the reason, instead of offering a button that can't
work, when:

- **internet access is turned off** (Settings → Privacy → Internet → No): turning
  it on downloads about 23 GB, once;
- **too little disk** is free (the need above plus 5 GB). On the Windows
  install Domovoi can't see the Windows drive, so the card shows no free
  space there and the confirm dialog asks you to tick that C: has at least
  40 GB free;
- **the server has less than 24 GB of memory** (on the Windows install, the
  card says it in the PC's terms: a PC with about 32 GB or more);
- **Docker is not installed or not running**;
- **the server's processor isn't x86-64** (Intel or AMD): the trainer's base
  image (PyTorch's CUDA runtime) exists for x86-64 only, so on an ARM server,
  the Mac installer's Linux system on Apple silicon among them, the card says
  only that, with no list of needs and no **Train** buttons. A trainer set up
  by hand (`WAKE_WORD_TRAINER_ENABLED` and `WAKE_WORD_TRAIN_COMMAND`) is left
  alone.

On **Turn on wake-word training** a confirm dialog repeats the needs. A
server with no GPU that training can use asks once more: **Train wake words
on the CPU?** with the estimate and "voice answers more slowly". On yes the
core runs one background job, as its own service user:

1. **Build the trainer.** `docker build` of `scripts/wake_word/docker`,
   labelled `org.domovoi.wake-trainer.src=<git tree id of that folder>`.
   About 8 minutes the first time with the base image download, about 3
   with the base image already there.
2. **Check the GPU**, only when the server has an NVIDIA card (an AMD or
   Intel graphics chip is not used; such a server trains on the CPU): a short
   torch check in the image with `--gpus all`. When Docker can't reach the
   card, the job stops and says so, with the CPU estimate and a **Use the
   CPU** button, instead of quietly training on the CPU. On a Linux server
   and in the Windows install, what gives Docker the card is the NVIDIA
   Container Toolkit, which Domovoi's provisioning and update unit set up
   ([LINUX_HOST.md](../../docs/LINUX_HOST.md#wake-word-training),
   [WINDOWS_HOST.md](../../docs/WINDOWS_HOST.md#training-wake-words)).
3. **Download the training data** into the Docker volume
   `domovoi_oww_cache` (the image's `--warm` mode; the progress bar counts
   the gigabytes), so the first Train doesn't start with it.
4. **Switch training on.** `WAKE_WORD_TRAINER_ENABLED=true` and
   `WAKE_WORD_TRAIN_COMMAND` (this server's Python running
   `scripts/wake_word/train_wake_word.py`) go into `domovoi/.env` through
   the repo's `.env` writer and onto the running settings. The trainer
   starts without a restart.

The whole job took 12.8 minutes in the 2026-10-13 test install (the build,
with the base image download and the GPU check, 6.4 minutes; the data about
6). The page can be left; the job carries on. Its progress, and a failure with
the last lines it printed, are kept in `~/.domovoi/wake_trainer/setup.json`,
so a reload, another browser or a restart still shows them. A core restart
in the middle of the job reads "Interrupted: Domovoi restarted while
training was being set up. Turn it on again to finish." The next run
reuses what was done (Docker's build cache, the data already downloaded).

- **Try again** runs the job again after a failure.
- **Use the CPU** appears when the GPU check failed.
- **Check the GPU and trainer again** (once training is on) runs the job
  again: a quick rebuild when nothing changed, the GPU check, the data
  check. Use it after the NVIDIA Container Toolkit arrives. On a box whose
  NVIDIA card Docker can't use yet, it (and **Turn on**) also asks the next
  update or Restart to set the toolkit up at once, even within a day of a
  failed try.
- **Turn off and free the space** (once training is on) shows what the
  trainer image and its data take, then switches training off and removes
  them (the image, Docker's build cache for it, the `domovoi_oww_cache`
  volume with every word's training files). Trained wake words and their
  recordings stay; turning training on again downloads it all again.
- Answering **No** in Settings → Privacy → Internet while the job builds or
  downloads stops it ("Stopped: internet access was turned off"), and stops
  a rebuild an update left running too.

On a Linux server or the Windows install, an update that changes
`scripts/wake_word/docker` rebuilds the image by itself
([LINUX_HOST.md, Updates from the dashboard](../../docs/LINUX_HOST.md#updates-from-the-dashboard)).

## 2. Train a wake word

1. **Create a wake word** (Settings → Voice → Wake words): a name and the phrase,
   e.g. "Hey Domovoi".
2. **Record clips on a satellite**, through the board that satellite
   listens with. Training needs at least 15 selected clips. For an
   XVF3800, record hundreds: its on-chip beamforming, gain control and
   noise suppression reshape the sound, and the model has to learn that.
   Vary distance (arm's length, a metre, across the room), tone (calm,
   raised, half-asked) and background (quiet, normal household noise).
   Use the clip-quality scores to deselect bad takes.

   Each **Record** adds to the clips already there: a new take is numbered
   after them, and takes from different rooms build one set, until you
   train. One room records a word at a time: pressing Record in a second
   room while a take runs says which room has it, and a word that is
   training records nothing until it finishes. Each clip card shows the
   room that recorded it (the grid filters and sorts by room), and its
   sidecar in `.analysis/` keeps the room, when its take started and when
   it was recorded. New clips are selected unless their verdict is poor.
   **Delete all clips** (it asks first, naming the count) is the way to
   start over; the trash icon on a clip deletes just that one.
3. **Train.** The button is greyed with "turn on training above first"
   until section 1 is done. On a CPU-only server it asks first, every
   time: "about N minutes, and voice answers more slowly until it
   finishes". About 20 minutes on the GPU.
4. **Push to a room.** The satellite downloads the model and wakes on it.
5. **More clips later.** A trained word can keep recording. Its model
   stays the one its rooms use; the row says "N new clips since the last
   training: Train again to use them". **Train again** trains on every
   selected clip, old and new, and the rooms keep the old model until the
   new one lands (push it again to rooms that should have it). A Train
   again that fails or is stopped leaves the word ready, with its old
   model and the reason on its row.

Three wake words ("Hello Domo", "Hey Domovoi", "Domovoi") are three
models. Pushing one makes it a room's main word; an admin can add more on
the room's own Settings tab (up to five, or three on a Pi Zero 2 W), and
each extra word makes an accidental wake-up a little more likely. The recipe trains the parts of a phrase as near misses, so a "Hey
Domovoi" model is meant not to wake on "Domovoi" alone; train "Domovoi" as
its own word for that.

A word that fails shows the end of the trainer's output on its row. The
whole output of the last run of each word is in
`~/.domovoi/wake_trainer/logs/<slug>.log` on the server. A failed word
trains again on the clips it has: press **Train** on it again (or **Record**
more first, which adds to its clips). A word whose training was cut off
by a restart is not failed: it stays queued and trains again once the core
is back.

When a word trains again on a different set of clips (more clips recorded,
clips deselected or deleted, or the word deleted and created again under
the same name), the trainer recomputes its features from them; the
synthetic clips it generated before are kept and reused. Each training
copies the selected clips afresh into `<slug>/.training/`, so a grown set
is a different set (new names, new contents) and its features are computed
again; the same set trained twice reuses them.

### Tune Domovoi to your household

The published "Domovoi" word is trained on synthetic voices only. **Tune
Domovoi to your household** (a card on the same page) makes the household's
own copy of it: one wake word, "Domovoi (tuned to this home)" (slug
`domovoi_v1_tuned`, which no other word may take), with the published
word's phrase. Record clips of everyone saying "Domovoi" on it as above,
then train: it trains like any word, plus the published word's own near
misses (`domovoi/wake_tuning.py` `RECIPES`, passed as
`WAKE_EXTRA_NEGATIVES`). Rooms on the published word keep it until the copy
is trained, then move to it, and the household default follows. **Go back
to the standard Domovoi word** moves them back. The copy never leaves the
house; its Download's model card says it includes the household's
recordings and is private.

### Extra training material (the published models' recipe)

A run can be given more than the cache's datasets, none of it recordings
(the published models use these; Settings doesn't set them):

| Mount / variable | What |
|---|---|
| `/data/synthetic` | more synthetic positives (other voices, speeds, pitches), copied into `positive_train` |
| `/data/synthetic_negatives` | more synthetic near misses, copied into `negative_train` |
| `/data/rirs`, `/data/background` | more room echoes and noise/music beds (WAVs) |
| `WAKE_EXTRA_NEGATIVES` | more near-miss phrases for the generator ("domino;the movie") |
| `WAKE_SKIP_MIT_RIRS=1` | leave out the MIT impulse responses (no licence stated) when `/data/rirs` has some |
| `WAKE_FP_VAL_NPY` | a validation features file to use instead of the dataset's (which includes MUSDB18) |

## 3. Settings

**Settings → System → Advanced → Wake words** (admin only).
Each one applies to the next training; none needs a restart.

| Setting (`.env` key) | Default | What it does |
|---|---|---|
| Wake-word training (`WAKE_WORD_TRAINER_ENABLED`) | off | Train queued words. Applies at once. Turned on here without section 1's setup, every training fails with "image not found": use the card. Off: no new training starts. |
| Training time limit (`WAKE_WORD_TRAIN_TIMEOUT_SEC`) | 0 | 0 sizes it to the server: 3600 s on a GPU; on the CPU twice the estimate, at least 7200 s. A word that runs past it is stopped and failed, the message naming this setting. |
| Synthetic clips per wake word (`WAKE_TRAINER_N_SAMPLES`) | 0 = 5000 | 20000 or more cuts near-miss false wakes ("hey dominic" for "hey domovoi") and adds about 15 minutes on a GPU, much more on the CPU: raise the time limit with it. |
| Synthetic validation clips (`WAKE_TRAINER_N_SAMPLES_VAL`) | 0 = 1000 | Held back to check the model while it trains. |
| Training steps (`WAKE_TRAINER_STEPS`) | 0 = 50000 | Fewer is faster and usually worse. |
| Share of recorded clips (`WAKE_TRAINER_REAL_TARGET_FRACTION`) | 0 = 0.2 | How much of the positive set is copies of the recorded clips (each copy gets different room echo and noise). More only helps with many varied recordings. |
| CPUs for training (`WAKE_TRAINER_CPUS`) | 0 | 0 = all but a quarter of the Docker host's CPUs, with at least two left for the voice pipeline. |
| Memory for training (`WAKE_TRAINER_MEMORY_GB`) | 12 | The container's memory cap, no swap on top. A run that needs more stops with an out-of-memory error instead of slowing the server down. |

**Not in the dashboard, on purpose:** `WAKE_WORD_TRAIN_COMMAND`,
`WAKE_TRAINER_IMAGE`, `WAKE_TRAINER_CACHE_VOLUME` and `WAKE_TRAINER_DOCKER`.
What they name (a program, a Docker image, the docker binary) is run by the
core as its service user, so letting an HTTP request write them would be
code execution. They are server configuration: `domovoi/.env`, or the
core's process environment. The card writes the command itself, always the
repo's own wrapper.

**How the knobs reach the trainer.** The core runs the command with an
environment built from the settings above plus every other
`WAKE_TRAINER_*` line in `domovoi/.env` (`WAKE_TRAINER_CPUSET`,
`WAKE_TRAINER_SHM_SIZE`, ...). A variable in the core's own process
environment wins over the `.env` line, as it does for every setting. A
systemd drop-in is no longer needed. Every knob:
[DOCKER_TRAINER.md, Env knobs](DOCKER_TRAINER.md#env-knobs-host-wrapper--container).

## 4. What a training does to the server

- **One at a time.** Words train one after another, never two at once,
  and nothing trains while training is off or while the card's job runs.
  The container has a fixed name, `domovoi-wake-train`, and the label
  `org.domovoi.wake-train=<slug>`; any container with that label still
  there when a run starts is left over from a run that was cut off, and is
  removed first.
- **Nothing left running.** At the time limit the wrapper removes its own
  container a minute before the core gives up (exit code 124). When the
  core stops (systemd stopping `domovoi-core`, a Restart, an update) the
  wrapper is told to stop and removes the container (exit code 128 plus
  the signal); the word stays queued and trains again after the restart.
  The core also asks the command to stop, kills it after 30 s, and runs
  `train_wake_word.py --stop`, which removes every training container. At
  its first check after a start it does that once more, for a container a
  crashed core left behind. A word that ran out of time is failed, the
  message naming the time limit.
- **Stop training.** A word that is training has a **Stop training**
  button: the run stops (its container, and the copies of the recordings
  with it) and the word goes back to *recording* with its clips, not queued
  again.
- **The GPU it was set up for.** Once the setup found the GPU, a training
  whose GPU check fails (the toolkit lost, the card gone) is refused with
  the reason instead of running for over an hour on the CPU under the GPU's
  time limit.
- **No recordings left behind.** The copies of the recorded clips a run
  puts in the cache volume go at its end however it ends: finished,
  failed, stopped, timed out or cut off by a restart (the container gets a
  stop signal and a 10 s grace first). A run killed outright is scrubbed by
  the next stop, run or start. Deleting a wake word removes its training
  files from the volume too. It also deletes the word's model and its
  recorded clips from the server.
- **Live voice keeps priority.** The container gets `--cpus` (all but a
  quarter of the CPUs, at least two left), `--cpu-shares 128` (voice wins
  every contended slice), `--memory 12g` with no swap (never more than the
  Docker host minus 6 GB) and, when set, `WAKE_TRAINER_CPUSET`. Inside, the
  trainer lowers its own priority (nice 10, the idle I/O class).
- **The GPU it uses** is the least busy card, so generating the synthetic
  speech (which fills a 16 GB card) stays off the card holding the chat
  model. Under WSL the card is chosen by its UUID (`CUDA_VISIBLE_DEVICES`),
  because `--gpus device=N` does not isolate a card there.
- **How the words are said.** The core sends the phrase's pronunciations
  (`WAKE_PRONUNCIATIONS`, ARPAbet) from Domovoi's own phonemizer
  (`domovoi/phonemizer/`, MIT): the "say it like" list first (Settings →
  Voice → Voices → Say it like; the shipped list says Domovoi = DOH-moe-voy), and
  its own guess for a word its dictionary lacks. The synthetic clips are
  spoken from the same pronunciations (`WAKE_SYNTH_IPA`, IPA): "Domovoi"
  as DOH-moe-voy, not espeak-ng's DOM-oo-voy, for every word on the list.
  Change a word's "say it like" entry before training to change how the
  synthetic clips say it. The trainer also adds near misses of the phrase
  as negatives ("hey dome", "hey domino", "hello demo"), worked out from
  the dictionary. espeak-ng is GPL and lives only inside the trainer image,
  as a separate program; it pronounces only the words the core sent
  nothing for.

## 5. Licence: sharing a model trained here

You may share a model you trained, under CC BY-NC-SA 4.0 (non-commercial,
share-alike) with the notice the **Download** below includes. The
training data's licences are why it can't be offered on looser terms:

- the negative features the training uses (ACAV100M, from
  `davidscripka/openwakeword_features`) are CC BY-NC-SA 4.0
  (non-commercial, share-alike);
- the background clips (FMA and FSD50K samples) include clips under
  non-commercial licences;
- the validation set includes MUSDB18, licensed for educational use only;
- the MIT room impulse responses state no licence at all.

openWakeWord's own pre-trained models are CC BY-NC-SA 4.0 for the same
reason. Domovoi's code stays MIT, and Domovoi bundles nothing GPL or LGPL.
The trainer image does hold some: espeak-ng (GPL-3.0), the Linux
distribution's own ffmpeg package (Ubuntu's in the default image, Debian's
with a `python:3.12-slim` base; both are built with their GPL parts
turned on), the mutagen library (GPL-2.0-or-later) and libsndfile
(LGPL-2.1-or-later). They live only inside that image, which your own
server builds from the Dockerfile in `scripts/wake_word/docker`; Domovoi
doesn't distribute the image. The NVIDIA Container Toolkit is an
Apache-2.0 operating-system package installed from NVIDIA's repository.

Nothing trained here goes into Domovoi itself, which stays MIT. Coders
Farm publishes its own trained models, under the same CC BY-NC-SA 4.0, in
a separate repository:
[domovoi-wake-word-models](https://github.com/coders-farm-official/domovoi-wake-word-models).
One of them, **Domovoi** (`domovoi_v1`, trained with this trainer on
synthetic voices only), is the wake word a new install's rooms are given:
each server downloads it from that repository's `domovoi-v1` release, held
to a pinned SHA-256, the way it fetches openWakeWord's `hey_jarvis`
(`domovoi/wake_default.py`). Its model card there lists every input and its
licence. A default that could ship anywhere, commercially included, would
need training data with permissive licences throughout.

**Your household's voices.** A model trained on recordings of your
household is yours to share or not. The `.onnx` file holds learned
weights, not the recordings, but those voices shaped it. A word trained
with **Synthetic voices only** carries nobody's voice.

**Download (Settings → Voice → Wake words).** A ready word has a
**Download** button: a zip with `<slug>.onnx` (and its `.onnx.json`
when there is one), `SHA256SUMS`, `MODEL_CARD.md` and
`LICENSE-NOTICE.md`. The card is filled from what the server knows: the
phrase, the threshold, the model's size and SHA-256, when and how it was
trained (recorded by the trainer from this version on; "not recorded" for
an older model), how many of the household's recordings went in, the
datasets and their pins read from `docker/`, and the last **Score clips**
result for that model file. Its "Before sharing" section says whether the
household's recordings shaped the model. The notice carries the
attribution the datasets ask for and offers the model under CC BY-NC-SA
4.0, the strongest terms its data allows; MUSDB18 (educational use only)
and the unlicensed impulse responses still make that a judgement call for
whoever shares it. Nothing private is in the zip: no recordings, clip
names, rooms or paths.

## 6. When the model isn't good enough

- **No detections at all**: the satellite's wake word must match the model
  file's stem (`hey_domovoi.onnx` → `hey_domovoi`); openWakeWord keys its
  predictions on it. A push sets it.
- **Wakes on "okay", "thanks", or names that sound alike**: too few clips,
  or too few synthetic samples. Raise **Synthetic clips per wake word**
  (20000+) and the time limit, record more varied clips (other rooms,
  distances, voices) and **Train again**. A trained word keeps recording:
  new clips add to the set and its model stays in use until the new one
  is trained.
- **Quieter than `hey_jarvis`**: usually the threshold. A new word starts
  at 0.7, the rooms' default; lower that word's toward 0.5 and push it
  again.
- **Works in testing, not on the satellite**: record the clips on that
  satellite's own board (HAT or XVF3800) and train again.
- **Score the recorded clips** against the trained model:
  `python scripts/wake_word/score_clips.py <slug>` from the repo root, or
  the score button on the word's row in Settings → Voice → Wake words.

More: [docs/TROUBLESHOOTING.md, Wake-word training](../../docs/TROUBLESHOOTING.md#wake-word-training).

## 7. By hand (development PCs)

### The command

The trainer worker never trains inside the core. It runs
`WAKE_WORD_TRAIN_COMMAND` with four placeholders filled in, and marks the
word `ready` only when the command exits 0 **and** `<slug>.onnx` is at
`{out}`. The card writes the repo's wrapper; by hand, on a development PC
with Docker Desktop, the same thing looks like this in `domovoi/.env`:

```
WAKE_WORD_TRAINER_ENABLED=true
WAKE_WORD_TRAIN_COMMAND=python "C:\path\to\domovoi\scripts\wake_word\train_wake_word.py" --clips "{clips_dir}" --phrase "{phrase}" --slug "{slug}" --out "{out}"
```

| Placeholder | Value |
|---|---|
| `{clips_dir}` | the selected recorded clips (`<wake_clips_dir>/<slug>/.training/`; the word's own folder when none is selected) |
| `{phrase}` | the phrase (e.g. `hey domovoi`) |
| `{slug}` | the model stem; `{out}` must be `<slug>.onnx` |
| `{out}` | the absolute path of the model the worker then registers |

**Double-quote every placeholder and path.** The template is split into
arguments first (`shlex`, keeping backslashes on Windows) and each value is
put inside one argument, so a phrase or path with spaces stays one
argument either way; the quotes keep the template itself splitting the
same way on every platform. `python` must be the core's own interpreter
(the command runs with no shell, on the core's PATH). The time limit is
the setting above, and the `WAKE_TRAINER_*` knobs reach the wrapper from
`domovoi/.env` or Settings → System → Advanced. Build the image first
([DOCKER_TRAINER.md](DOCKER_TRAINER.md#build-or-pull)), or the first
training fails with "image not found".

openWakeWord's own `automatic_model_training.ipynb` notebook is not a
route any more: it fails on any word its dictionary lacks ("domovoi",
"domo"), because the model it downloads for those is no longer served
([DOCKER_TRAINER.md](DOCKER_TRAINER.md#build-internals--the-dependency-set--upstream-patches),
item 6).

### Recording clips without a satellite

```bash
python scripts/record_wake_word_clips.py \
    --count 30 \
    --out ~/.domovoi/wake_clips/hey_domovoi \
    --phrase "Hey Domovoi"
```

It counts down for each clip, records about 2 seconds, and reports a peak
level; `peak < 2000` means the gain or distance is too low (delete the
file and run it again; it resumes). Clips recorded on a PC microphone
don't match what a satellite hears, so prefer recording on the satellite.

### Testing a model at a microphone

```python
import time
import numpy as np
import sounddevice as sd
from openwakeword.model import Model

# openWakeWord's predict() needs chunks that are multiples of 80 ms
# (1280 samples at 16 kHz); smaller chunks silently score zero. Collect
# mic frames and feed predict() one full chunk at a time.
OWW_CHUNK = 1280  # 80 ms @ 16 kHz

m = Model(wakeword_models=["hey_domovoi.onnx"], inference_framework="onnx")
print("Say the wake phrase a few times — Ctrl+C to stop.")

pending = np.empty(0, dtype=np.int16)

def cb(indata, frames, t, status):
    global pending
    pcm = (indata[:, 0] * 32767).astype(np.int16)
    pending = np.concatenate([pending, pcm])
    while pending.size >= OWW_CHUNK:
        chunk, pending = pending[:OWW_CHUNK], pending[OWW_CHUNK:]
        pred = m.predict(chunk)
        score = pred.get("hey_domovoi", 0.0)
        if score > 0.5:
            print(f"  detected (score={score:.2f})")

with sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=480, callback=cb):
    while True:
        time.sleep(0.1)
```

(`pip install openwakeword onnxruntime numpy sounddevice` first.) Aim for
clean detections at conversational distance and no false wakes during TV
or music.

### Putting a model on a satellite by hand

The dashboard's **Push to a room** is the normal way. By hand:

```bash
scp hey_domovoi.onnx domovoi-kitchen.local:~/.domovoi/
ssh domovoi-kitchen.local
nano ~/.domovoi/config.toml
# [wake]
#   wake_word = "hey_domovoi"
#   wake_word_model_path = "~/.domovoi/hey_domovoi.onnx"
sudo systemctl restart domovoi-satellite
```
