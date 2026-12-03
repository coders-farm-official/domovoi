# Functional test tools

Command-line tools that start a throwaway Domovoi and drive it the way a
person, a satellite or the phone app would. They are for checking a change
by hand or from a script on a development machine.

- They run **on demand**. Nothing in CI starts them, and `pytest` does not
  collect them.
- They **never** target a real house. Each tool starts or talks to its own
  throwaway instance: its own Postgres container (tmpfs, removed on `down`),
  its own core and web on their own ports, and its own home folder under
  the tool's run folder.
- Every tool **refuses** these ports, on any host, with an error:
  **6369** (web dashboard), **6370** (core voice API), **6432** (an
  install's Postgres) and **11434** (Ollama). The check lives in
  `_safety.py`; `domovoi/tests/test_functional_suite_safety.py` tests it.

Run folders (`runs/`, `voice-runs/`, `rs-runs/`, `android-runs/`, `cache/`)
are git-ignored. They hold logs, the run's admin bearer and device token,
and evidence. Do not commit them. The admin password is never stored.

## What you need

- The repo installed for development: `pip install -e ".[dev,real-clients]"`
  from the repo root (see `requirements.txt` here for what each tool uses).
- Docker (ft.py, vt.py), and `ffmpeg` / `ffprobe` on `PATH` (fixtures,
  speech files).
- For at.py: the Android SDK (`adb`, the emulator and an AVD), and a JDK
  to build the debug APK.

The tools find the repo from their own location. `DOMOVOI_REPO` points
them at another checkout, such as a worktree.

## ft.py: the web dashboard

A throwaway dashboard with fixtures: two audiobooks, a podcast and two news
feeds served by a local feed server, three pictures, two short videos and
three documents. All of it is generated (ffmpeg tones and test patterns,
hand-written RSS), so a run does not need the internet.

| Port | What |
|---|---|
| 6390 | web dashboard |
| 6391 | fixture feed server |
| 6394 | core (with `--with-core`) |
| 6435 | Postgres container |

Commands: `up`, `down`, `reset`, `status`, `logs`, `sql`, `seed`, `room`.

`up` flags:

- `--with-core` also starts a real core on the same database and unstubs
  the web. Admin is claimed through the normal first-run flow. The
  password is `FT_ADMIN_PASSWORD` if set (to sign in to the throwaway
  dashboard by hand), else random; it is never written to disk. Only the
  bearer it mints is kept, in `runs/current.json`.
- `--plugin ZIP` (repeatable, needs `--with-core`) installs and enables a
  plugin zip through the core's staged install.
- `--whisper-model`, `--whisper-device cpu|cuda`, `--whisper-compute-type`.
- `--ollama-url` (default: a dead port, so the core sees Ollama as down;
  point it at a throwaway Ollama on another port), `--ollama-model`,
  `--ollama-tool-model`.
- `--env KEY=VAL` (repeatable) adds environment for the web and the core.
- `--skip-fixture pictures|videos|documents`, `--bind HOST`, `--usb-gadget`.

`seed RECIPE` writes deterministic rows straight into the run's database:
`person`, `voice-profile`, `denylist`, `offline-room`, `files-block`,
`preferences`, `library`, `timer`, `android`, or `all`. Each recipe is
idempotent.

`room` holds a satellite WebSocket session open on the run's core (hello
first, acks `music_start` and `ping`), so "play in a room" works without a
satellite.

Environment: `DOMOVOI_REPO`, `FT_LANE` (`web`, or `mobile` for a second
instance on ports 6690/6691/6694/6636 that can run at the same time),
`FT_RUNS_DIR`, `FT_WAKE`.

Sample flow:

```bash
cd tests/functional
python ft.py up --with-core
python ft.py seed all
python ft.py status          # open the dashboard URL it prints in a browser
python ft.py room --room ft-kitchen --token <token printed by seed> --seconds 60
python ft.py down
```

## vt.py: the voice path

A throwaway core with real speech recognition and text-to-speech, its own
Postgres, a six-track music library and four fixture radio stations (served
on 6393 for the bundled radio plugin).

| Port | What |
|---|---|
| 6392 | core |
| 6393 | fixture radio streams |
| 6434 | Postgres container |

Commands:

- `up` (flags: `--whisper-model` default `small`, `--whisper-device`,
  `--whisper-compute-type`, `--whisper-cpu-threads`, `--ollama-url` default
  a dead port, `--ollama-model`, `--ollama-tool-model`, `--offline`,
  `--env KEY=VAL`, `--fastlane-model-dir`), `down`, `status`.
- `say TEXT` posts a transcript to `/v1/intent` (everything but speech
  recognition).
- `tts TEXT -o FILE.wav` renders a phrase with the repo's own Piper engine,
  offline, as 16 kHz mono.
- `speak FILE.wav` acts as a satellite over `/v1/stream/{room}`: audio in,
  transcript, reply text and reply audio out. `--realtime` paces frames like
  a Pi and prints timings; `--then` sends follow-ups on the same session.
- `listen` holds a satellite session open and prints what arrives.
- `log`, `sql`.

Every turn is appended to `voice-runs/turns.jsonl`. Environment:
`DOMOVOI_REPO`, `VT_RUNS_DIR`.

Sample flow:

```bash
cd tests/functional
python vt.py up --whisper-model tiny
python vt.py say "what time is it"
python vt.py tts "set a timer for five minutes" -o timer.wav
python vt.py speak timer.wav --room vt-sat
python vt.py down
```

## rs.py: the real satellite

Runs the repo's own `satellite/client.py` (the `windows_pc` profile)
against vt.py's core, with no microphone or speakers. It uses the
satellite's test hooks (`satellite/debug_audio.py`): WAV files dropped into
the run's `mic/` folder are what the microphone hears, and everything the
satellite plays is written to `sink/` as WAV files. HOME is a throwaway
folder, and the satellite is pinned to the vt.py core's fingerprint.

Commands: `up` (`--room`, `--repo`, `--wake-word`, `--greeting/--no-greeting`,
`--wait/--no-wait`), `say PHRASE...` (`--when REGEX`, `--gap`, `--timeout`),
`wait REGEX`, `mark`, `leds`, `heard` (`--transcribe` needs the optional
faster-whisper), `log`, `down`.

Environment: `RS_REPO`, `RS_RUNS_DIR`, `VT_RUNS_DIR`.

Sample flow:

```bash
cd tests/functional
python vt.py up --whisper-model tiny
python rs.py up --room lab
python rs.py say "hey jarvis" "what time is it" --gap 1.5
python rs.py heard
python rs.py leds
python rs.py down
python vt.py down
```

## at.py: the Android app

Drives the debug APK on an emulator over `adb`: build, install, launch,
read the accessibility tree, tap by text, type, swipe, the notification
shade, screenshots, logcat, pushing files. `connect` adds ft.py's throwaway
server in the app's server picker (the host is `10.0.2.2` from inside the
emulator) and pairs the app with the run's device token; `pair` writes the
token straight into the app's own preferences (debug builds only).

Commands: `boot`, `stop`, `build`, `install`, `launch`, `status`, `tree`,
`find`, `tap`, `type`, `hide-keyboard`, `key`, `wait`, `shot`, `logcat`,
`connect`, `pair`, `swipe`, `notif`, `push`. Each has `--help`.

Environment: `DOMOVOI_REPO`, `ANDROID_HOME` or `ANDROID_SDK_ROOT`, `AT_AVD`
(default `domovoi-api35`), `AT_SERIAL` (default `emulator-5554`),
`AT_RUNS_DIR`, and `FT_LANE` / `FT_RUNS_DIR` to pick the ft.py run.

Sample flow:

```bash
cd tests/functional
FT_LANE=mobile python ft.py up --with-core
python at.py boot
python at.py install --build
python at.py launch --clear
FT_LANE=mobile python at.py connect
FT_LANE=mobile python ft.py seed android
python at.py tap "Music"
python at.py shot music
python at.py stop
FT_LANE=mobile python ft.py down
```

## inventory.py and board_sync.py: keeping a test board exhaustive

A test board has one card per thing to test. These two tools say what the
board is missing and what it still tests that the code no longer has.
Neither one talks to a board or the network: the session dumps the board,
runs them, and applies the actions it gets back.

1. `python inventory.py -o inventory.json` lists every testable surface of
   the checkout, each with a stable key, its board and its `file:line`:
   pages and their tabs (`page:#music/queue`, board `web`), Settings
   sections (`setting:rooms`, `web`), dashboard and core HTTP routes with
   their auth tier (`api:GET /api/rooms`, `api:core:POST /v1/...`, board
   `api`), websockets (`ws:...`, `api`), voice intents
   (`intent:timer.create`, `voice`), plugin pages, handlers, settings and
   home cards (`plugin:<slug>:...`, `plugin`), and the phone apps' screens
   (`app:android:<route>`, `app:ios:<route>`, boards `android` / `ios`).
   `--plugin-dir DIR` (repeatable) adds plugins kept outside the repo;
   `--kinds` limits it. Routes come from the two FastAPI apps, built in a
   child process with a throwaway home and dead database and Ollama
   addresses; `--static-routes` reads the route decorators instead. A
   source that moved is a warning on stderr, not a failure.
2. Dump the board to `board.json`:
   `{"cards": [{"id", "name", "desc", "list", "closed"}], "lists": [{"id", "name"}]}`
   (on the API board, each card's `checklists` too; see below).
3. `python board_sync.py --inventory inventory.json --board board.json --board-name web -o actions.json`.
4. Apply `actions.json`:
   - `add`: a drafted card per uncovered key (`PAGE-`, `SETG-`, `API-`,
     `WS-`, `INT-`, `PLG-`, `AND-`, `IOS-` numbers continue the board's),
     with its list. `TODO(session):` marks what the session fills in from
     the code.
   - `obsolete`: prepend the given `Pile: OBSOLETE ...` line. Never delete.
   - `reword`: the card's quoted title, search words or auth tier no
     longer match the code; rewrite it.
   - `suggest_covers`: keys a hand card seems to test. Low confidence:
     check before adding a Covers line.
   - `summary.card`: post it as the run's "Sync <date> @ <sha>" card.

A card covers the keys on its `**Covers:**` line (comma or `·`
separated). A card without one is a hand card and is never obsoleted.

### The API board: grouped by area

The API board keeps one card per router or area (about a hundred), not
one per route. `inventory.py` gives every `api:` and `ws:` item an `area`
(also `details.area`, with `details.area_title`): the router module the
route is defined in (`web/backend/api/rooms.py` -> `rooms`), or, for
routes in the core's `domovoi/main.py`, its first two path segments after
`/v1/` (`core:admin/library`; a path group under 3 routes folds into its
first segment, then into `core:other`). Core areas start `core:`. An area
over 40 routes splits by its next path segment (`satellites/{room_id}`).
It prints the area count. Plugin-mounted routes are not inventoried.

`board_sync.py --board-name api` runs in grouped mode by default
(`--group-by-area` / `--no-group-by-area` choose it for any board). Dump
each card's checklists with the board:
`"checklists": [{"name", "items": [{"id", "name", "state"}]}]`.

An area card is named `API-<AREA-SLUG> · <Area title>`. Its desc has the
usual header lines and `**Covers:** <every route key in the area>`; when
that would take the desc over 2048 characters it has
`**Covers:** area:<slug>` and `**Covers-count:** N` instead, and the
routes live only in the checklist. It has a checklist named
`Routes × callers`: one item per route and caller (signed out, paired
device, member, admin, wrong token; callers the route's auth tier treats
the same are folded into one item), each
`<METHOD> <path> · <callers> → expect <status> ⟦<key>⟧`. A `handler` or
unknown tier says `expect TODO(session):`; read the code and reword it.
A card covers the keys on its Covers line and in its checklist items
(the `⟦key⟧` at the end); an item starting `OBSOLETE` covers nothing.

Apply the grouped actions:

- `add`: create the card (`card.name`, `card.list`, `card.desc`), then
  its checklist `card.checklists[0].name` with each of `items`.
- `add_items`: add each of `items` to the card's `checklist` (create the
  checklist if the card has none).
- `update_covers`: in the card's desc, replace `old_line` with `new_line`
  (`old_line` empty: add `new_line` above the `---` footer).
- `obsolete_items`: rename the checklist item `item_id` to `new_text`
  (`OBSOLETE @ <sha> · ` + the old text). Never delete an item.
- `reword_items`: rename the item `item_id` to `new_text` (its route's
  auth tier changed) and untick it.
- `obsolete`: every route of the card left the code; prepend the given
  `Pile: OBSOLETE ...` line, as on the other boards.
- `reword`, `suggest_covers`, `summary.card`: as above. Cards from
  before grouped mode (a Covers line of route keys, no area) still count
  as covering their keys and are obsoleted or reworded the per-key way.

Run a route × caller item, then tick it; results still go to the card's
`Run history`. The other boards keep one card per key.

## _safety.py

`check_port`, `check_url`, `check_text` and `check_env` raise
`LiveTargetRefused` (a `SystemExit`) for the four refused ports. The tools
check their own default ports when imported, every URL they call or hand to
a child process, and every `--env` value.
