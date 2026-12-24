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
  They also refuse **7676**, where the owner's RomM answers: a plugin's
  own service is just as live as the house (`LIVE_SERVICE_PORTS`).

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

### Sound clip cache and the health wait

A core's first boot on an empty sounds folder renders about 150 clips in
the run's Piper voice (canned lines, the sample, the greeting bank;
`domovoi/canned_sounds.py`) before `/v1/health` answers. ft.py
(`--with-core`) and vt.py keep what a finished boot rendered in
`%USERPROFILE%\.domovoi-ft-cache\sounds-<key>` and copy it into each new
run's `SOUNDS_DIR` before the core starts (`_sounds_cache.py`). `<key>`
hashes what changes the clips: `domovoi/canned_sounds.py`,
`domovoi/phonemizer/`, the migrations that seed voices or greetings, the
Piper voice files and `BOT_NAME` / `TTS_ENGINE` / `TTS_PIPER_VOICE`. A
stale cache is harmless: the core re-renders any clip whose sidecar does
not match. The cache is written once per key, whole, so parallel lanes
share it safely. `FT_CACHE_DIR` moves it; deleting the folder is always
safe.

`up` waits up to 15 minutes for the core's health and prints a progress
line every minute (clips rendered so far, the core log's last line).

### One checkout per concurrent throwaway

The core's settings file is fixed to `<checkout>/domovoi/.env`
(`domovoi/config.py`, `_ENV_FILE`), and every dashboard or admin save
writes into it, including the internet answer ft.py sets at `up`. A
throwaway therefore writes into the checkout it boots from. Two throwaways
on one checkout share that file, so one run's saves leak into the other
and into the next run. Give each concurrent throwaway (each ft.py lane,
vt.py) its own checkout or worktree, through `DOMOVOI_REPO`.

ft.py and vt.py guard this:

- `up` refuses to start when `domovoi/.env` exists, and names its keys
  (never its values). `--allow-existing-env` starts anyway; the run's saves
  then land in that file, and `down` warns if the run changed it.
- `down` warns when the run created the file, naming its keys. `down
  --clean-env` deletes it, but only when this run created it. Without the
  flag, `down` remembers the file (`created-env.json` in the runs folder),
  so a later `down --clean-env` with no run up still deletes it as long as
  nothing changed it since.
- The tools never edit or delete a `.env` that was there before `up`:
  `DOMOVOI_REPO` may name a developer checkout with a real one.

With `--with-core`, ft.py's own internet answer creates the file on every
run, so end a run with `ft.py down --clean-env` (or `reset --clean-env`)
before the next `up` from the same checkout.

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

Commands: `up`, `down`, `reset`, `status`, `logs`, `sql`, `seed`, `room`,
`internet`, `chat-tool`.

`logs --from web|core|listener` picks the log (`web` by default). The Friend
Houses listener container keeps no Docker logs, so `listener` shows the lines
the core logged from it.

`down` (`--clean-env`: see "One checkout per concurrent throwaway" above)
stops the processes `up` recorded, then whatever still listens on
the lane's own web, feed and core ports, until they are free. Under a venv
on Windows the recorded pid is the venv's `Scripts\python.exe` launcher and
the real interpreter is its child, which could outlive it. Only this lane's
ports and pids are touched, never a process chosen by name. `current.json`
also records the real listeners under `listen_pids`.

`up` flags:

- `--with-core` also starts a real core on the same database and unstubs
  the web. Admin is claimed through the normal first-run flow. The
  password is `FT_ADMIN_PASSWORD` if set (to sign in to the throwaway
  dashboard by hand), else random; it is never written to disk. Only the
  bearer it mints is kept, in `runs/current.json`.
- `--plugin ZIP` (repeatable, needs `--with-core`) installs and enables a
  plugin zip through the core's staged install. The plugin port guard
  (below) runs first.
- `--whisper-model`, `--whisper-device cpu|cuda`, `--whisper-compute-type`.
- `--ollama-url` (default: a dead port, so the core sees Ollama as down;
  point it at a throwaway Ollama on another port), `--ollama-model`,
  `--ollama-tool-model`.
- `--env KEY=VAL` (repeatable) adds environment for the web and the core.
- `--skip-fixture pictures|videos|documents`, `--bind HOST`, `--usb-gadget`.
- `--internet never|always|unset` (default `never`): the run's internet
  answer. See "Internet off by default" below.
- `--allow-existing-env` boots over an existing `domovoi/.env` (see "One
  checkout per concurrent throwaway" above).
- `--allow-fixed-containers` lets a plugin or core feature with a
  machine-wide container name through (see "Fixed container names" below).

`seed RECIPE` writes deterministic rows straight into the run's database:
`person`, `voice-profile`, `denylist`, `offline-room`, `files-block`,
`preferences`, `library`, `timer`, `android`, or `all`. Each recipe is
idempotent.

`room` holds a satellite WebSocket session open on the run's core (hello
first, acks `music_start` and `ping`), so "play in a room" works without a
satellite.

`chat-tool JSON` calls `POST /v1/admin/chat-tool` the way the chat
agent's proxy tools do (see "Chat-tool secret" below).

Environment: `DOMOVOI_REPO`, `FT_LANE` (`web`, `mobile`, or `l3`..`l9`;
see the lanes table below), `FT_RUNS_DIR`, `FT_WAKE`.

### Chat-tool secret

`POST /v1/admin/chat-tool` accepts only a request carrying
`X-Chat-Callback` with the secret the core mints for each boot
(`domovoi/admin_auth.py`, `chat_callback_secret`). The core keeps it in
memory only. So ft.py and vt.py pick the secret themselves and seed it
into the core before the app is imported (`_chat_callback.py`): the
core's boot body reads it from `FT_CHAT_CALLBACK`, removes that variable
from its environment, and checks that `chat_callback_secret()` returns
it. If a product change breaks that, the core refuses to boot. Product
code is not changed.

The secret is never written anywhere: not to `current.json`, a file or a log. `up` passes it,
through the environment only, to the core and to a small relay on
loopback (`python _chat_callback.py serve`), which keeps it in memory.
- **Ports:** ft.py lane web port + 6 (6396 on the web lane); vt.py 6395.
- **Use:** card scripts POST `{"tool": ..., "args": {...}}` to `current.json`'s `chat_tool_url`. The relay adds the header and forwards only to this run's core.
- **Shutdown:** `down` stops the relay.

Or use:

```bash
python ft.py chat-tool '{"tool": "play_music", "args": {"query": "ember waltz"}}'
python vt.py chat-tool '{"tool": "play_music", "args": {}}'
```

It prints the status and the reply (`{"text": ...}`) and exits non-zero
on anything but 200.

### Internet off by default

Domovoi asks one internet question, `internet_access` (`always`,
`sometimes`, `never` or unset). Under `never` the product's egress gate
(`domovoi/egress.py`) refuses every outbound path, plugin HTTP clients
included; loopback and LAN addresses (the feed server, MPD, a throwaway
Ollama) stay reachable. Every run starts at `never`.

- With `--with-core`, `up` sets the answer through the throwaway's own
  `POST /v1/admin/config` right after the admin claim, before any plugin is
  installed, then reads it back from `GET /v1/admin/internet` and fails if
  it did not take. It is not pinned in the process environment, because
  the dashboard refuses to change a pinned answer and some cards toggle it.
- `ft.py internet on|off` changes it on the current run the same way
  (`on` = `always`, `off` = `never`); `ft.py internet status` shows it.
  `current.json` records it under `internet`.
- Without a core there is no admin API, so the web's environment carries
  the answer, fixed for the run.
- An `INTERNET_ACCESS` inherited from your shell is dropped.
  `--env INTERNET_ACCESS=...` pins it on purpose; `ft.py internet` then
  refuses to change it.

### Lanes

Each lane is a separate instance with its own ports, containers and run
folder, so several can be up at the same time. The `LANES` table in ft.py
is the source; `domovoi/tests/test_functional_suite_safety.py` and
`test_functional_plugin_guard.py` check that no two lanes share a port.

| Lane | web | feed | core | Postgres | MPD ctrl / http | plugin ports |
|---|---|---|---|---|---|---|
| `web` | 6390 | 6391 | 6394 | 6435 | 6760 / 8160 | 7370-7379 |
| `mobile` | 6690 | 6691 | 6694 | 6636 | 6780 / 8180 | 7380-7389 |
| `lN` (i = N-3) | 7300+10i | 7301+10i | 7304+10i | 7305+10i | 6900+50i / 8300+50i | 7390+10i .. 7399+10i |

So `l3` has plugin ports 7390-7399 and `l9` has 7450-7459.

### Plugin port guard

A plugin can run a service of its own (RomM, a Kiwix reader) on a port from
its settings, and its code calls that port. Left at its default, a
throwaway's plugin would call the owner's real service on this PC. So
before any `--plugin` zip is installed (the install confirm loads and
starts it), ft.py (`_plugin_guard.py`):

1. Reads the plugin's settings from the zip without running it: the
   `[config].env_prefix` in `domovoi-plugin.toml`, any settings table a
   manifest declares, and the fields of every pydantic `*Settings` class
   in its Python files (parsed with `ast`).
2. Picks the service-port settings: an integer setting whose key ends in
   `port` (`port`, `http_port`, ...), or one the schema marks as a port
   (`kind`, `type` or `format` = `port`).
3. Gives each one a port from the lane's plugin-port band, skipping any
   port that already answers on 127.0.0.1 (it is someone else's), and
   writes `<PREFIX><NAME>=<port>` into `<run home>/.domovoi/plugins/<slug>.env`,
   the file the core reads when the plugin registers its settings.
4. Also moves a text setting whose default names a refused port, or a
   loopback URL on a port that already answers, to a dead URL (an Ollama
   URL goes to the run's `--ollama-url`), and suffixes a `container_name`
   setting with `-ft-<lane>`.
5. **Refuses** a plugin whose port can't be moved (the band is full, or
   ft.py's own environment pins `<PREFIX><NAME>`) while something answers
   on that port or it is a refused port: ft.py exits non-zero, naming the
   plugin, the setting and the port, before anything starts.

After the install, ft.py reads the plugin's rows back from
`GET /v1/admin/config` and re-points any port setting the zip scan missed
with `POST /v1/admin/config`. One the core won't take while its port
answers is refused the same way: the plugin is disabled and ft.py exits
non-zero (run `ft.py down`). `current.json` records the ports under
`plugin_ports`.

The lane container names the guard gives (`<default>-ft-<lane>`, such as
`domovoi-kiwix-ft-l5`) are recorded in `current.json` under
`plugin_containers`. `down` removes each of those containers by its exact
name, and only a name that carries the run's own lane suffix; it never
matches containers by pattern, so the owner's `domovoi-kiwix` is never
touched.

Not covered: a plugin that hard-codes a port in its code rather than its
settings.

### Fixed container names

Some containers have a name that is the same on every install: the romm
plugin's `domovoi-romm` and `domovoi-romm-db`, and the core's own
`domovoi-tor`, `domovoi-fh-listener`, `domovoi-wake-warm` and
`domovoi-searxng`. The owner's real house uses those names on this PC, so
a throwaway that runs one would start, stop or replace the real container.
ft.py and vt.py refuse, before anything starts:

- **A plugin whose code fixes a container name** (`--plugin ZIP`). The
  guard reads the zip's Python files with `ast` (never runs them) and
  looks for a module- or class-level string constant named like
  `CONTAINER`, `APP_CONTAINER` or `CONTAINER_NAME`, a literal after
  `"--name"` in a `docker run` list, and `container_name: <literal>` in a
  compose file written as a string. A name in a `*Settings` field is a
  setting, which the guard moves to the lane instead (`-ft-<lane>`). A
  name built at run time is not seen.
- **A core feature that runs one**, when the core's environment turns it
  on (`--env`, or the shell): `FRIEND_HOUSES_ENABLED` (`domovoi-tor`,
  `domovoi-fh-listener`, and the `[isolated]` plugin decoders
  `domovoi-plugin-dec-<slug>-<n>`) and `WAKE_WORD_TRAINER_ENABLED`
  (`domovoi-wake-warm`).
- **The search helper.** The core manages `domovoi-searxng` by default: it
  stops it at boot when the internet answer is `never` (every throwaway's
  default) and starts it under `always`. Both tools therefore start their
  core with `DOMOVOI_MANAGE_SEARXNG=0`, and refuse
  `--env DOMOVOI_MANAGE_SEARXNG=1`. Settings > Privacy > Internet shows the
  search helper as "unmanaged" in a throwaway.

`--allow-fixed-containers` (on `ft.py up`/`reset` and `vt.py up`) lets them
through with a warning. Use it only when no real install runs on the PC.
The guard reads only the environment: turning Friend Houses or the wake
word trainer on from the throwaway's dashboard is not caught, so do not do
that on a PC with a real house. `CORE_FIXED_CONTAINERS` in
`_plugin_guard.py` is the list; `test_functional_plugin_containers.py`
fails when the core gains a fixed container name that is not on it.

Whole-house backup and restore `docker exec` into the container named by
`DOMOVOI_PG_CONTAINER`, which defaults to the real house's
`domovoi-postgres`. Both tools set it to the run's own throwaway Postgres,
and the guard refuses a run where it would be unset or `domovoi-postgres`
(`CORE_NAMED_CONTAINERS`), `--env` included, unless `--allow-fixed-containers`.

### Tiny ZIM fixture

`fixtures/tiny.zim` (under 2 KB) is a ZIM archive for the Kiwix plugin's
cards: a main page and two articles ("Red panda", "Sourdough") plus the
metadata a Kiwix library lists. `fixtures/tiny_zim.py` writes it with the
standard library only (no libzim, which is GPL) and rewrites the same bytes
on every run; `domovoi/tests/test_functional_tiny_zim.py` reads it back.
It has no full-text index, so a lookup goes through Kiwix's title
suggestions. Licence: the code and the article text were written for this
repository and are MIT, like the rest of it. Copy it into the plugin's
archive folder (`KIWIX_ZIM_DIR`, default `~/Kiwix/zims` in the run home).

Sample flow:

```bash
cd tests/functional
python ft.py up --with-core
python ft.py seed all
python ft.py status          # open the dashboard URL it prints in a browser
python ft.py room --room ft-kitchen --token seeded --seconds 60
python ft.py down
```

## vt.py: the voice path

A throwaway core with real speech recognition and text-to-speech, its own
Postgres, a six-track music library, ft.py's two audiobooks (a chaptered
`.m4b` and a folder book, built into the run home's audiobooks folder
before the core boots, and indexed by it at startup) and four fixture radio
stations (served on 6393 for the bundled radio plugin).

| Port | What |
|---|---|
| 6392 | core |
| 6393 | fixture radio streams |
| 6434 | Postgres container |

Commands:

- `up` (flags: `--whisper-model` default `small`, `--whisper-device`,
  `--whisper-compute-type`, `--whisper-cpu-threads`, `--ollama-url` default
  a dead port, `--ollama-model`, `--ollama-tool-model`, `--offline`,
  `--env KEY=VAL`, `--fastlane-model-dir`, `--internet`,
  `--allow-existing-env`, `--allow-fixed-containers`, `--warm-room`),
  `down [--clean-env]`, `status`.
- `up` warms the scripted-satellite room (`vt-sat`, `--warm-room ROOM` for
  another, `--warm-room ""` to skip): it connects once as that room's
  satellite, with no pairing token (strict pairing is off, so nothing gets
  paired), and holds the session until `GET /v1/admin/music/queue/<room>`
  answers 200, up to 10 minutes. The room's MPD container is then running,
  so the first "play ..." in that room does not wait on a cold
  `docker run`. A warm-up that fails is a warning; `current.json` records
  it under `warm_room`.
- `say TEXT` posts a transcript to `/v1/intent` (everything but speech
  recognition).
- `tts TEXT -o FILE.wav` renders a phrase with the repo's own Piper engine,
  offline, as 16 kHz mono.
- `speak FILE.wav` acts as a satellite over `/v1/stream/{room}`: audio in,
  transcript, reply text and reply audio out. `--realtime` paces frames like
  a Pi and prints timings; `--then` sends follow-ups on the same session.
- `listen` holds a satellite session open and prints what arrives.
- `log`, `sql`.
- `chat-tool JSON` posts to `/v1/admin/chat-tool` with the run's
  `X-Chat-Callback` secret (see "Chat-tool secret" under ft.py).

Every turn is appended to `voice-runs/turns.jsonl`. Environment:
`DOMOVOI_REPO`, `VT_RUNS_DIR`.

The internet answer is `never` by default here too, but vt.py never claims
admin and the admin config API refuses writes before setup. So vt.py pins
`INTERNET_ACCESS` in the core's environment (`up --internet
never|always|unset`), and the answer is **fixed for the run**: the
dashboard and the config API refuse to change a pinned answer. Run `down`
and `up --internet always` to change it. `up` reads it back from
`GET /v1/admin/internet` and fails if it did not take.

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

`--fail-items-only` (grouped mode only) is for a board whose full route ×
caller plan lives in a private file, not on the cards, and whose
checklists hold only what `api_matrix.py` found failing. With it a card
covers its whole area: `**Covers:** area:<slug>` and
`**Covers-count:** N` (the area's route count in the code). New area cards
are drafted without a checklist; an existing card never gets `add_items`,
`obsolete_items` or `reword_items` for a route its checklist doesn't name
(a failure item whose route left the code is still renamed `OBSOLETE`);
`update_covers` fires when the area's route count changes or the card is
still in the key form; a card whose area left the code is obsoleted.

**Auth tiers.** A route's `details.auth` is the strongest of three gates:
its FastAPI dependencies (`details.dep_auth`), a check its handler makes
on every call in its own body (`admin_auth.check_admin_request(...)` then
a 401/403, or a same-module helper that does, such as the phone-grant
routes' `_require_household_token`; a check under an `if` does not
count), and, for a web route that forwards the caller's credentials
(`auth_forward_headers`), the tier of the core route it calls.
`details.gate_in` says which one set it (`dependency`, `handler`, `core`,
`none`) and `details.gates` names them (`handler:check_admin_request`,
`core:/v1/plugins/{}/enable`). Before this, the dependencies alone tiered
the signed-in admin's own routes (`/api/auth/sessions`,
`/api/auth/phone-grants`, the password change ...) and the plugin and
room-music proxies `public`.

## api_matrix.py: every API route as every caller

```
python api_matrix.py --inventory inventory.json [--area SLUG ...] \
                     [--route-filter REGEX] [--first-check auth-public] \
                     [--current runs/current.json] [--plan-only] -o OUT_DIR
```

Needs a `ft.py up --with-core` run (its `current.json`: the web and core
addresses, the admin bearer, the household token); it only ever calls
those two loopback addresses. It builds five callers (signed out, the
paired device, a household member: a device it registers with a device
key and makes a new person's through the product's own "Someone new" flow
with self-add switched on for a moment, the admin, a random bearer) and
sends every inventoried route once per caller: dummy ids in the path,
`{}` as a write's body, writes included (it is a throwaway). It skips and
marks `EGRESS` (anything that reaches the internet or the LAN),
`FIXED-CONTAINER` (the Tor daemon, the wake trainer, the container
guard's checks, the player image), `DESTRUCTIVE` (core restarts, a backup
restore, a whole-table wipe) and `WEBSOCKET`. Routes that change the
callers' own credentials run last and never as the admin; the run checks
the admin bearer and the household token every 200 calls and stops, naming
the last route, when one has stopped working.

Each cell is `OPEN-GAP` (a caller below the route's tier got in: a 2xx,
or a 404/422/other 4xx when the route's own dependency is above the caller,
since FastAPI runs dependencies before validation and the handler),
`TOO-STRICT` (a caller at the tier got 401/403), `SERVER-ERROR`,
`NO-ANSWER` or `OK`; the module docstring has the exact rule and its
exceptions. Outputs: `matrix-results.json`, `matrix-summary.txt` (per
area: routes, tested, gaps, too strict, 5xx, skipped) and
`fail-items.json` (per `area:<slug>` card: a one-line result and a
`FAIL <VERDICT> · <METHOD> <path> · <callers and statuses> ⟦<key>⟧` item
for each failing route only, which `board_sync.py --fail-items-only`
leaves alone).

`--first-check auth-public` runs only the routes the inventory tiers
`public` in the auth areas and says, per route, the lowest caller it let
in (`TIERING` when the inventory is wrong, `OPEN` when a caller with no
credential gets in). Against an inventory from before the handler-gate
tiering it checks the thirteen Auth routes that inventory called public;
`--route-filter '^api:[A-Z]+ /api/auth/'` runs every Auth route whatever
its tier. `--plan-only` writes the outputs without sending anything.

## _safety.py

`check_port`, `check_url`, `check_text` and `check_env` raise
`LiveTargetRefused` (a `SystemExit`) for the four refused ports. The tools
check their own default ports when imported, every URL they call or hand to
a child process, and every `--env` value.

Default since 2026-12-04: `down` (and `reset`) clean a `domovoi/.env` THIS
run created (every `--with-core` run creates one, when it sets the internet
answer). `--no-clean-env` keeps it. A file that existed before `up` is never
touched either way.
