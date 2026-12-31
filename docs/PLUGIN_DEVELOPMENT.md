# Plugin Development Guide

Everything you need to build, test, package, and publish a Domovoi plugin.
This is the complete reference — an outside developer should be able to ship a
working plugin with only this document, the SDK docstrings, and the bundled
[radio plugin](../plugins/radio/README.md) as a worked example.

Related reading: [Architecture](ARCHITECTURE.md) ·
[API Reference](API_REFERENCE.md) · [Contributing](CONTRIBUTING.md) ·
[Security & Privacy](SECURITY_PRIVACY.md) · [Glossary](GLOSSARY.md)

---

## Table of contents

1. [Concepts — what a plugin can do](#1-concepts--what-a-plugin-can-do)
2. [Quickstart — a working plugin in ten minutes](#2-quickstart--a-working-plugin-in-ten-minutes)
3. [The manifest, field by field](#3-the-manifest-field-by-field)
4. [The SDK tour](#4-the-sdk-tour)
5. [Worked example — the bundled radio plugin](#5-worked-example--the-bundled-radio-plugin)
6. [Rules and gotchas](#6-rules-and-gotchas)

---

## 1. Concepts — what a plugin can do

A Domovoi plugin is a directory (shipped as a zip) with a TOML manifest, a
Python package, and optional migrations, web assets, and tests. One plugin can
extend every plane of the system:

| Plane | Mechanism | Where it runs |
|---|---|---|
| **Voice** | `Handler` subclasses with anchored-regex fast paths, a priority band, and a declared *corpus* of canonical utterances | core process (`:6370`) |
| **Background work** | poll `Worker`s (`tick()`), `LongRunWorker`s (`run(shutdown)`), and named startup hooks | core process |
| **Data** | the plugin's **own** Postgres schema (`plugin_<slug>`), created and versioned by SQL migrations the runtime applies | Postgres |
| **HTTP (core)** | a FastAPI router mounted at `/v1/plugins/<slug>/...`, admin-gated for mutations by default | core process |
| **Web dashboard** | a second entry module, `web.py`, with its own router at `/api/plugins/<slug>/...`, zero-build JSX pages, sidebar nav entries, badges, and browser-player sources | **separate** web process (`:6369`) |
| **Realtime** | manifest-declared Postgres NOTIFY channels mapped to dashboard websocket channels, with snapshot functions | both |
| **Config** | a pydantic `BaseSettings` model + `FieldSpec` rows that the core's settings API lists and saves (values persist to `~/.domovoi/plugins/<slug>.env`); an admin edits them in the plugin's card on the Plugins page | core process |
| **Capabilities** | `provides` / `consumes` declarations — the seam that lets plugins offer services to core (and to each other) without imports | core process |
| **Events** | subscribe to the `core.*` event catalog; emit your own under `plugin.<slug>.*` | core process |
| **Sounds & assets** | canned TTS clips rendered in the household's voice and mirrored to satellites; static web assets served from `web/static/` | core + web |

**What a plugin does not get: phone-app screens.** A plugin adds dashboard
pages, voice handlers, workers, routes, and the rest of the table above. It
adds nothing to the Android or iPhone app: the apps run no plugin code and
render no plugin pages. The Stations and Image Gen screens in the apps are the
apps' own native screens, written by Coders Farm for its own plugins (Radio
and image generation) and shown only when the server has that plugin; they
call the plugin's HTTP routes like any client. A third-party plugin is used
from a phone through the dashboard in the phone's browser, and by voice.

Two hard boundaries shape everything:

* **Core and web are separate processes.** `core.py` registers into the voice
  runtime; `web.py` registers into the dashboard. `web.py` may import **only**
  `domovoi.webkit`, the standard library, and your declared requirements —
  never the core runtime and never your own `core.py`. This is checked by an
  AST tripwire at install time and *enforced* by an import guard at runtime.
* **The manifest is a cross-checked declaration; code is authoritative.**
  Handlers, workers, startup hooks, and capabilities you declare must match
  what `register(ctx)` actually registers — any value mismatch (band, network
  tier, worker kind, ...) is a hard load failure that names both values.

### Plugin directory layout

```
myplugin/
├── domovoi-plugin.toml            # the manifest (§3)
├── README.md
├── LICENSE
├── requirements.in                # your direct pins (optional)
├── requirements.lock              # pip-compile --generate-hashes output (required if requirements.in)
├── domovoi_plugin_myplugin/       # the ONLY top-level Python package allowed
│   ├── __init__.py
│   ├── core.py                    # register(ctx) — core-process entry point
│   ├── web.py                     # register_web(ctx) — web-process entry point (optional)
│   └── ...                        # handlers/, workers/, clients/ — your call
├── migrations/                    # V001__name.sql, V002__..., gapless
├── sounds/                        # optional canned-sound assets dir
├── web/static/                    # JSX pages, icons (served at /plugins/<slug>/static)
└── tests/
    └── conftest.py
```

### Lifecycle at a glance

```mermaid
flowchart LR
    A[domovoi plugin new] --> B[write code]
    B --> C[domovoi plugin dev<br/>register in place]
    C --> D[restart core<br/>load + contract checks]
    D --> B
    B --> E[pytest]
    E --> F[domovoi plugin pack<br/>installable zip]
    F --> G[dashboard install<br/>stage → trust screen → confirm]
    G --> H[enable / disable / upgrade / uninstall]
```

Code changes **always need a core restart** — the loader imports plugin
modules once and Python cannot unload them. Enable/disable is a clean
registration teardown, not a re-import.

---

## 2. Quickstart — a working plugin in ten minutes

Prerequisites: a working Domovoi dev checkout (`pip install -e ".[dev]"` from
the repo root — this installs the `domovoi` console script) and the Postgres
container running (see [CONTRIBUTING](CONTRIBUTING.md#development-setup)).

### 2.1 Scaffold

```bash
domovoi plugin new compliments
```

This creates `compliments/` with a valid manifest, the
`domovoi_plugin_compliments/` package, a stub handler, an empty
`migrations/` dir, and `tests/conftest.py` — manifest and code generated from
one answer set so they can't drift.

### 2.2 The manifest

`compliments/domovoi-plugin.toml` (the scaffold's output, with the corpus and
description filled in):

```toml
[plugin]
slug = "compliments"
name = "Compliments"
version = "0.1.0"
publisher = "you"
license = "MIT"
description = "Pays the household a compliment on request."
domovoi_api = ">=1.0,<2.0"

[entry_points]
core = "domovoi_plugin_compliments.core"

[[handlers]]
name = "compliments"
band = 400
requires_network = "no"
label = "Compliments"
tone = "info"
corpus = ["give me a compliment", "compliment me"]

[permissions]
warnings = []
```

### 2.3 The handler

Replace `domovoi_plugin_compliments/core.py` with a complete implementation.
This follows the exact contract the loader checks: `name` equals
`tool_schema["name"]`, a band in the plugin range, `display` present, anchored
fast paths, and a `register(ctx)` entry point.

```python
"""Core entry point for the compliments plugin."""

import random
import re

from domovoi.sdk import FastPath, Handler, HandlerDisplay, Response

_COMPLIMENT_RE = re.compile(r"^(?:give me a |pay me a )?compliment(?: me)?$")

_LINES = [
    "You keep this house running beautifully.",
    "Whatever you're doing today, you're doing it well.",
    "The cat approves of you, and the cat has standards.",
]


class ComplimentsHandler(Handler):
    name = "compliments"
    priority_band = 400                      # general plugin space
    display = HandlerDisplay(label="Compliments", tone="info")
    example_phrases = ("give me a compliment",)  # the manual, "what can you do"
    requires_network = "no"
    tool_schema = {
        "name": "compliments",
        "description": "Pay the user a compliment.",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }

    def __init__(self) -> None:
        self.fast_paths = [
            FastPath(_COMPLIMENT_RE, ComplimentsHandler._compliment),
        ]

    async def _compliment(self, m, ctx, session) -> Response:
        return Response(text=random.choice(_LINES))

    async def execute(self, intent, ctx, session) -> Response:
        # LLM tool-call routing lands here when no fast path matched.
        return Response(text=random.choice(_LINES))


def register(ctx):
    ctx.add_handler(ComplimentsHandler())
```

Notes on the shape:

* **Fast paths are anchored** (`^...$`). The router lowercases, strips
  trailing punctuation, and drops leading filler before matching. An
  unanchored `(.+)` capture with fewer than two literal words is classified a
  *greedy catch-all* and must sit in band ≥ 900 — the contract checker
  rejects it anywhere lower.
* Fast-path methods are passed **unbound** (`ComplimentsHandler._compliment`)
  and receive `(self, match, ctx, session)`.
* `example_phrases` is what a person can say to use the handler: the
  dashboard's user manual lists it, Home can offer the first one as a hint,
  and "what can you do" names it. Keep it out of the tool description: the
  routing model reads every word there, and example text pulls other turns
  towards the tool. (A handler without the field still gets the quoted
  phrases of a trailing `Example: '…'` in its description.)
* `read_only = True` (1.5.0) says nothing the handler's fast paths do
  changes the house: it only reads or says something. In a loud room a
  command cut off at the recording cap is then answered at once; without
  it Domovoi first asks "It's loud in here. Should I …?" and runs the
  command only on a yes (a command phrased as a question is never asked
  about). Leave it unset for anything that acts.
* `requires_network = "no"` means this handler must work fully offline. If
  you declare `"yes"` or `"degraded"`, you must override
  `fallback_offline()` — also contract-checked.
* The `corpus` phrases in the manifest are promises: at every load, the
  runtime routes each phrase through the *merged* handler registry and fails
  the load if your phrase resolves to someone else's handler (or if your
  handler poaches someone else's phrase). See [§6.1](#61-priority-band-etiquette).

### 2.4 Register it for development

```bash
domovoi plugin dev ./compliments
```

`plugin dev` validates the directory (manifest, layout — including the
lockfile check if you declared Python requirements — and web-import
hygiene), applies any migrations, and registers the plugin **in place** in
the `plugins` registry table with `install_source='dev'` — no zip, no copy,
no trust screen, no pip dry-run, no version-monotonicity check. Then:

```bash
python -m domovoi.main       # (re)start the core — plugins load at startup
```

Say (or POST to `/v1/intent`): *"give me a compliment"*.

```bash
curl -X POST http://localhost:6370/v1/intent \
  -H "Content-Type: application/json" \
  -H "X-Device-Token: $(cat ~/.domovoi/device-token.txt)" \
  -d '{"transcript":"give me a compliment","room_id":"kitchen"}'
```

> `/v1/intent` is on the device tier: pass the household token from
> `~/.domovoi/device-token.txt` as `X-Device-Token` (an admin Bearer works
> too). Before first-run setup the call needs no header at all. The shell
> does not re-scan the result of `$(cat …)`, so a token with spaces, `$`,
> backticks or quotes in it still arrives exactly as stored.

Iterate with `domovoi plugin dev ./compliments --watch` — it polls for file
changes and re-validates, printing a reminder that code changes need a core
restart (they always do; the loader never re-imports).

### 2.5 Test it

The scaffold's `tests/conftest.py` provides a `stub_sdk` fixture built from
`domovoi.sdk.testing.make_stub_sdk` — a fully stubbed `PluginSDK` double with
an in-memory event bus, recording `playback` / `acquisition` / `sessions`
doubles, and togglable connectivity. Handler and worker-`tick()` tests need
**no database and no running core**:

```python
# tests/conftest.py — generated by `domovoi plugin new`
import sys
from pathlib import Path

import pytest

from domovoi.sdk.testing import make_stub_sdk

sys.path.insert(0, str(Path(__file__).parents[1]))


@pytest.fixture
def stub_sdk():
    return make_stub_sdk("compliments")
```

```python
# tests/test_handler.py
from domovoi_plugin_compliments.core import ComplimentsHandler


async def test_compliment_fast_path(stub_sdk):
    handler = ComplimentsHandler()
    pattern, method = handler.fast_paths[0]      # FastPath supports 2-tuple unpacking
    m = pattern.match("give me a compliment")
    assert m is not None
    resp = await method(handler, m, None, None)
    assert resp.text
```

Run with `pytest` from the plugin directory. The stub tier records what your
code *asked for* — e.g. `stub_sdk.playback.calls`,
`stub_sdk.acquisition.enqueued`, `stub_sdk.sessions.confirmations` — so
assertions read naturally. For DB-backed tiers (your migrations applied to
the test DB, the real loader with contract checks, a mounted web router),
copy the fixture patterns from
[`plugins/radio/tests/conftest.py`](../plugins/radio/tests/conftest.py),
which builds `plugin_db`, `db_session`, `radio_sdk`, `loaded_plugin`, and
`web_client` from core primitives.

### 2.6 Pack it

```bash
domovoi plugin pack ./compliments
# packed compliments v0.1.0 -> .../compliments-0.1.0.zip
```

`pack` runs full validation first — including the hashed-lockfile check if
you declared Python requirements — then zips the tree (skipping
`__pycache__`, `.git`, and pytest/mypy caches). Use `-o path.zip` to choose
the output name, or `-o dist/` to put the zip in a folder (made when the
`-o` ends with `/` or `\`; an existing folder works without it). A zip path
in a folder that doesn't exist is refused with a message saying so.

### 2.7 Install via the dashboard

Open the dashboard (`http://<your-server>:6369`) → **Plugins** → install, and
either upload the zip or paste a link to a public git repo
(`https://<host>/<owner>/<repo>[@branch or tag]`: GitHub, GitLab, Codeberg,
or your own server; see [Installing from any git host](#installing-from-any-git-host-160)).
Installation is two-phase:

1. **Stage & preview** — the core validates everything (zip safety caps,
   manifest, layout, migration SQL lint, web-import hygiene, an *inert* pip
   dry-run of the lockfile, an AST scan of the package for `@open_endpoint`
   and `@device_endpoint` routes) and returns a preview: publisher,
   permissions and warnings, the satellite payload (apt packages, the root
   post-install script, pips, file count and size) as its own warning panel,
   every route moved off the admin gate (the ones any paired household
   device can call and the ones anyone can call, listed separately),
   direct + transitive requirements with each resolved
   distribution's origin, handlers and bands, migration count, and the
   trust statement.
2. **Confirm** — only after you accept the trust screen does anything
   execute: pip install (hash-verified, wheels only), migrations on both
   prod and test DBs, move into `~/.domovoi/plugins/installed/<slug>/`, a
   registry row, then a hot load with the full contract checks.

Install, enable/disable, upgrade, and uninstall are all admin-gated — you'll
need the admin session from first-run setup (see
[Security & Privacy](SECURITY_PRIVACY.md)).

```mermaid
sequenceDiagram
    participant U as You
    participant W as Dashboard :6369
    participant C as Core :6370
    U->>W: upload zip / GitHub URL
    W->>C: POST /v1/plugins/install
    C->>C: stage: zip safety · manifest · layout · SQL lint · web hygiene · pip dry-run
    C-->>W: staged_id + preview (trust screen)
    U->>W: Confirm
    W->>C: POST /v1/plugins/install/{staged_id}/confirm
    C->>C: pip install → migrations (both DBs) → move → registry row → hot load + contract checks
    C-->>W: installed · loaded · status
```

---

## 3. The manifest, field by field

The manifest is `domovoi-plugin.toml` at the plugin root. Parsing fails on
the **first** violation with a human-readable message; the same validation
runs in `domovoi plugin dev`, `pack`, and the install pipeline.

### `[plugin]` — identity (all required unless noted)

| Field | Rules |
|---|---|
| `slug` | `^[a-z][a-z0-9_]{1,31}$`. Reserved: `core`, `domovoi`, `admin`, `test`, `public`, and the path segments the plugin HTTP surfaces already own — `install`, `manifest`, `status`, `static`, `api`, `updates`. The slug names your package (`domovoi_plugin_<slug>`), schema (`plugin_<slug>`), routes, env prefix, log file — everything. |
| `name` | Display name, ≤ 64 chars. |
| `version` | **Strict semver `X.Y.Z`** (no pre-release/build tags). Upgrades must be version-monotonic; downgrading requires `force` and is refused outright across an applied migration. |
| `publisher` | Shown on the install preview. Bundled radio declares `"Coders Farm"`. |
| `license` | SPDX-style string. |
| `description` | One or two sentences — shown on the install preview. |
| `domovoi_api` | A comma-separated specifier set evaluated against the core SDK version (currently `1.28.0`). Supported operators: `>=`, `<=`, `==`, `!=`, `>`, `<`, `~=`. An unsatisfiable range fails the parse with a "targets a different Domovoi release" message. Recommended: `">=1.0,<2.0"`. |
| `homepage` | Optional URL. |
| `help` | Optional (SDK 1.8): a short Markdown help file inside the plugin, e.g. `"HELP.md"`. Domovoi's help desk indexes it with the manual (see [your plugin's help file](#your-plugins-help-file-sdk-18)). Optional for third-party plugins; **required for Coders Farm's own**. |
| `accent` | Optional. Your dashboard page's colour, `"#rrggbb"` (or `"#rgb"`): its primary buttons, links, selection washes and the frame the dashboard draws around it. Checked for contrast at load; see [the frame and your accent](#the-frame-and-your-accent). Without it the page gets the neutral plugin slate. |
| `accent_dark` | Optional, used only beside `accent`: the dark theme's colour, when the shade the dashboard derives from `accent` isn't the one you want. Same rules. |

#### Your plugin's help file (SDK 1.8)

Chat and voice answer questions about Domovoi from Domovoi's own help: the
user manual, the FAQ, the troubleshooting guide and the help files of the
plugins that are installed and enabled. Name yours in `[plugin]`:

```toml
[plugin]
help = "HELP.md"
```

* **What to write.** Short, plain answers to what a household asks: what the
  plugin does, how to do the two or three common things, why something might
  not work. One `##` (or `###`) heading per question ("## How do I add a
  printer?"): each heading is one passage, and the heading is what an answer
  names ("From the Printing plugin → How do I add a printer?"). A file with
  no headings is one passage named after the plugin. Name only buttons and
  pages your plugin really has: help answers ONLY from what it finds, so a
  missing answer reads "the manual doesn't cover that", never a guess.
* **Rules** (`domovoi plugin pack`, install and load all check them): a
  relative path inside the plugin, ending in `.md`, UTF-8, at most 32 KB.
* **Who reads it.** The help index, in both processes, for an enabled plugin
  (`status` ok or degraded); a reply's sources link to your first
  `[[web.pages]]` route, else `#plugins`. A core before 1.8 ignores the key,
  so adding it doesn't need a higher `domovoi_api`.
* **Coders Farm's own plugins must have one** (the bundled radio plugin's is
  [`plugins/radio/HELP.md`](../plugins/radio/HELP.md);
  `domovoi/tests/test_help_desk_coverage.py` checks every plugin in this
  repository). For third-party plugins it is optional, and recommended.

### `[entry_points]`

| Field | Rules |
|---|---|
| `core` | Required, and must be **exactly** `domovoi_plugin_<slug>.core`. The module must exist and expose `register(ctx)` (sync or async). |
| `web` | Optional; if present must be exactly `domovoi_plugin_<slug>.web`, the file must exist, and it must expose `register_web(ctx)`. Subject to the web-import-hygiene tripwire (§6.2 below). |

### `[capabilities]`

```toml
[capabilities]
provides = ["now-playing-source:radio", "now-playing-matcher"]
consumes = ["media-acquisition-queue"]
consumes_optional = []
```

* `provides` — capability names your `register(ctx)` **actually registers**.
  Nothing registers "implicitly at first use": if you declare it, code must
  register it, and vice versa (registered-but-undeclared is a warning).
  Colon-namespaced names come from dedicated SDK calls
  (`now-playing-source:<slug>` from `sdk.now_playing.register_source`,
  `now-playing-matcher` from `register_matcher`,
  `media-acquisition-fulfiller` from `sdk.acquisition.register_fulfiller`);
  plain names come from `ctx.add_capability(name, impl)`.
* `consumes` — hard requirements. Install fails if a name is neither a core
  capability nor provided by an enabled plugin, and the error lists what *is*
  available. Core capability slugs (always satisfied):
  `media-acquisition-queue`, `event-bus`, `playback`, `library`, `sessions`,
  `realtime-notify`, `canned-sounds`.
* `consumes_optional` — the dashboard can surface absence, but nothing fails.

### `[requirements]`

```toml
[requirements]
python = ["httpx==0.28.1", "numpy==2.4.6"]
lockfile = "requirements.lock"
system = [
  { tool = "ffmpeg", required = true,  help = "Stream sampling." },
  { tool = "rtl_fm", required = false, help = "FM tuning needs an RTL-SDR dongle." },
]
```

* `python` — **exact pins only** (`name==version`; extras like
  `pkg[extra]==1.0` are fine). Any non-pinned spec is rejected at parse time.
* `lockfile` — defaults to `requirements.lock` whenever `python` is
  non-empty, and the file **must exist**, must carry `--hash=` entries, and
  must contain every direct pin at the declared version. Generate it from a
  `requirements.in` listing your direct pins:

  ```bash
  pip-compile --generate-hashes --output-file=requirements.lock requirements.in
  ```

  Install runs `pip install --require-hashes --only-binary=:all:` against
  this file — **sdists never install** (a dependency that only ships an
  sdist fails the staged dry-run with a "publish wheels or vendor it"
  message). The dry-run itself is inert and runs in a throwaway subprocess
  *before* the trust screen, so no build backend ever executes.

  The dry-run also refuses a lockfile that would **change the version of a
  dist already installed** in the core's environment
  (`requirements_conflict`), because other code there depends on it. A
  dist the core already has (`numpy`, `httpx`, `pydantic`, …) must be
  pinned at the version in the core's `requirements.lock` at the repo root,
  and that includes transitive pins in your lockfile. A dist pinned at the
  installed version is simply "already satisfied". The comparison is with
  what the host actually has installed, not with the lock file, so on a
  host whose environment was not installed from the lock (an unlocked
  `pip install -e ".[…]"`) the versions can differ and a plugin pinned at
  the lock's version is refused there until that environment matches the
  lock.

  To avoid the refusal, compile your lock against the core release's pins,
  so every package the core also has comes out at the core's version:

  ```bash
  pip-compile --generate-hashes -c requirements-linux-py314.lock \
      --output-file=requirements.lock requirements.in
  ```

  (`requirements-linux-py314.lock` is in the Domovoi release you target.) The
  dashboard names each clashing package when it refuses an install. Before a
  release, `python scripts/release/check_plugin_locks.py <your zip>` run in
  the Domovoi repo checks your lock the same way.

  An **upgrade** may move the plugin's own dists: the ones its installed
  version brought in or pins itself, less any the core requires or another
  installed plugin declares. So a new version that bumps its own tool's pin
  installs; one that moves a dist the core or another plugin depends on is
  still refused. A moved dist stays the plugin's, so uninstalling the
  plugin still removes it. A failed upgrade's rollback restores the old
  code, not the old versions of these dists.

  The lockfile is **parsed, line by line**, before pip ever sees it, and
  the only shape a line may take is `name[extras]==version` followed by
  `--hash=sha256:…` options (an environment marker after `;` is fine).
  Everything else is refused at stage time with a `422`:

  * global pip options (`--no-binary`, `--index-url`, `--extra-index-url`,
    `--find-links`, `--no-index`, `-e`, `-r`, `--pre`, …) → `lockfile_option`;
  * direct references (`name @ https://…`, `name @ file://…`, bare URLs,
    `git+…`) and local paths (`./vendor/x.whl`, `../x`, `C:\…`) →
    `lockfile_requirement`;
  * ranges, bare names, anything that is not an exact pin →
    `lockfile_requirement`.

  Every requirement therefore resolves by name from the configured package
  index (`PIP_INDEX_URL`, default PyPI). The trust screen shows the origin
  of each resolved distribution and flags one that pip would fetch from
  outside that index (PyPI's `files.pythonhosted.org` counts as inside;
  an operator running a mirror that serves files from another host lists
  it in `DOMOVOI_PIP_FILE_ORIGINS`, comma-separated). The direct pins in
  `python` are cross-checked against the parsed lockfile by normalized
  name and exact version.
* `system` — external tools probed with `shutil.which` at load. A missing
  `required = true` tool never blocks install or crashes the load — the
  plugin loads **degraded** with your `help` text surfaced on the dashboard.

### `[[handlers]]` — one table per handler

| Field | Rules |
|---|---|
| `name` | Required; must match a handler `register(ctx)` registers, whose `Handler.name` and `tool_schema["name"]` are identical. |
| `band` | Required integer in **100–999** (0–99 is core-reserved). Cross-checked against `Handler.priority_band` — a mismatch is a hard failure. |
| `requires_network` | `"no"` (default) \| `"degraded"` \| `"yes"`. Cross-checked against code. |
| `chat_exposed` | Default `false`. Cross-checked. Opt in only when the action fits an organic conversational moment. |
| `label` | Required; cross-checked against `HandlerDisplay.label`. |
| `tone` | UI tone slug (`neutral` \| `media` \| `device` \| `info` \| `comms`); default `neutral`. |
| `icon` | Optional asset path (point into your `web/static/`). |
| `corpus` | Canonical utterances this handler must win — fed into the collision test at every load, yours and everyone else's. |
| `needs_ai` | Default `false`. Cross-checked against `Handler.needs_ai` (SDK 1.14). `true` when what the handler does is a model's work; see `[ai]` below. |

### `[[workers]]` — one table per worker or startup hook

| Field | Rules |
|---|---|
| `name` | Must match the worker's `name` attribute (or the startup hook's `name=`). |
| `kind` | `"poll"` \| `"longrun"` \| `"startup"`. Cross-checked against what the code registered. |

### `[config]`

| Field | Rules |
|---|---|
| `env_prefix` | Defaults to `<SLUG>_`. Your settings model's `env_prefix` should match; values persist to `~/.domovoi/plugins/<slug>.env` and OS env vars shadow the file. |

### `[permissions]` — the honesty contract

```toml
[permissions]
network = true
subprocess = true
hardware = true
warnings = [
  "Samples short clips of whatever station is tuned and can send them to an online song-identification service.",
]
```

Six booleans (`network`, `subprocess`, `hardware`,
`filesystem_outside_data`, `satellite_root` and `friend_houses`, all
default `false`) plus free-text `warnings`. `satellite_root` is for a
`[satellite]` payload that installs packages or runs a script as root (see
`[satellite]` below). `friend_houses` (core 1.5.0) is for a plugin that
exchanges data with friend houses: it requires an `[isolated]` decoder and
at least one `warnings` entry, and the install is refused without them
(see `[isolated]` below). The SDK surface that uses it is SDK 1.19's
`sdk.friend_houses` (§4.22).
These are **not** a sandbox — an installed plugin runs with full access to
the server (the install preview says exactly that). They are the trust
screen: write them as if the user's trust depends on them, because it does.
See [§6.8](#68-trust-and-permissions-honesty).

### `[web]`

```toml
[web]
scripts = ["web/static/stations.jsx"]

[[web.pages]]
route = "stations"
page = "StationsPage"
nav_label = "Stations"
nav_icon = "web/static/icon.svg"
# nav_icon_dark = "web/static/icon-dark.svg"   # optional: an icon drawn for the dark theme
nav_order = 50
nav_group = "media"                             # optional: "media" or "tools"; leave out for a top-level row
badge = { endpoint = "/api/plugins/radio/badge", key = "favorites" }

[[web.player_sources]]
kind = "radio"
stream_url_template = "/api/plugins/radio/stations/{id}/stream"
room_play_template = "/api/plugins/radio/stations/{id}/play-in-room"   # SDK 1.10, optional

[[web.home_cards]]                              # SDK 1.15: a card on Home
id = "today"
title = "Today's weather"
component = "WeatherTodayCard"
default_on = true
order = 50
```

* `scripts` — zero-build JSX files, Babel-compiled by the dashboard shell and
  wrapped in an IIFE. Export pages **only** through the namespaced registry:
  `window.DomovoiPlugins.<slug>.pages.<PageName>` — never a bare global.
  The shell fetches and runs them only for a server the user has trusted
  (the server switcher asks before it connects, see
  [SECURITY_PRIVACY.md](SECURITY_PRIVACY.md)); pointed at an untrusted
  address the dashboard renders its core pages and skips every plugin
  script. Your scripts run in the dashboard's origin and inherit its
  credentials — including the household device token — so call the shell's
  `apiGet` / `apiPost` from `data.js` rather than a bare `fetch` and the
  `X-Device-Token` header rides along for free. A read your page makes on
  its own, unasked, can pass `{ quiet: true }` (`apiGet(path, { quiet:
  true })`, or the same option to `useApiObject` / `useApiList`): refused,
  it just fails instead of opening the sign-in or pair prompt. The Home
  page reads that way. Writes ignore it — a press still prompts. A write
  nobody pressed (a background sync of your own) can pass `noPrompt: true`
  to `apiFetch` for the same promise; the dashboard's own device
  registration is sent that way.
* `[[web.pages]]` — sidebar entries. `route` is lowercase letters, digits,
  `_` and `-` (it becomes `#<route>`), and may not be one a core page owns
  (`home`, `chat`, `music`, `podcasts`, `audiobooks`, `videos`, `news`,
  `people`, `satellites`, `calendar`, `lists`, `routines`, `files`, `plugins`,
  `settings`, `manual`, `containers`): the load refuses it. `page` names a key in that
  registry; `nav_order` slots among core pages (core publishes its own
  orders; default 50); `badge` polls an endpoint and renders `payload[key]`
  as a count.
* `nav_group` — optional: the sidebar group the page sits in. The
  dashboard's sidebar is Home · Chat · **Media** (Music, Podcasts,
  Audiobooks, Videos) · **Tools** (News, Calendar, Lists, Routines, Files) · Plugins, each
  group opening in place. `"media"` is for things you play or look at
  (stations, pictures, games), `"tools"` for things you use; leave the key
  out and the page is a top-level row, as before. Inside a group pages
  sort by `nav_order` with the core ones. Any other value refuses the
  load (`web.pages.nav_group must be one of 'media', 'tools'`). A group
  showing a single page shows it as a plain row, and Home's "everything"
  grid on a phone uses the same groups. A household can rearrange the
  menu (Settings → System → App layout); your `nav_group` is where the
  page starts. The phone apps show no plugin pages (§1) and ignore the key.
* `nav_icon` — the page's icon in the sidebar, the phone bar and Home's
  grid: a file under `web/static/` (a path outside it, `..` or a URL is
  ignored, with a warning in the load log). Draw it like the dashboard's
  own icons: one colour on a transparent background, 24×24, `stroke` or
  `fill` set to `currentColor` (`plugins/radio/web/static/icon.svg`). The
  dashboard paints the icon's **shape** in the theme's text colour (and
  amber when the page is open), whatever colour you drew it in, so one
  icon reads in both themes. A coloured icon, or one with no transparent
  background, is shown as drawn instead; test it on the dark theme.
* `nav_icon_dark` — optional. Ship it when you want to draw the dark-theme
  icon yourself (a coloured logo that needs a lighter version, say). With
  both keys the dashboard shows `nav_icon` in the light theme and
  `nav_icon_dark` in the dark one, each exactly as drawn; it is used only
  beside a `nav_icon`, follows the same rules, and if it fails to load the
  dashboard falls back to `nav_icon`. Most plugins don't need it.
* `[[web.player_sources]]` — teaches the browser player how to stream your
  `kind` of media (the template is a dashboard-relative URL). Optional
  `room_play_template` (SDK 1.10): when someone casts one of your items to a
  room from the player, it POSTs `{"room_id": "<room>"}` to this route
  (`{id}` is the item's `itemId`) instead of refusing it as "not in the
  library". It must be one of your own `/api/plugins/<slug>/` routes with
  `{id}` in it, written in plain path characters (letters, digits,
  `_ . ~ -` and `/`: no `%`, `#`, `?` or backslash, and no `.` or `..`
  segment), or the manifest is refused; the dashboard checks it again
  before it POSTs (PLG-13). Make it
  `@device_endpoint` and play with `sdk.playback.ensure_room`, `play_url`
  and `dispatch` on the core side (§4.5). The radio plugin's
  `/stations/{id}/play-in-room` is the example.

* `[[web.home_cards]]` (SDK 1.15) — a card on the dashboard's Home page.
  `id` is lowercase letters, digits, `_` and `-` (1-40 characters, unique in
  the plugin), `title` is at most 60 characters, `component` names a key of
  `window.DomovoiPlugins.<slug>.homeCards` (a plain JavaScript name), and
  the optional `default_on` (default `true`) and `order` (an integer,
  default 50; lower comes first) say whether it shows and where. Register
  the component from a `scripts` bundle next to your pages:

  ```js
  window.DomovoiPlugins.weather.homeCards = Object.assign(
    {}, window.DomovoiPlugins.weather.homeCards, { WeatherTodayCard });
  ```

  Home renders `<WeatherTodayCard quiet title guest />` and draws nothing
  around it: the component returns its own `<Card>`, or `null` when it has
  nothing to say. Home is the page a **household** member (and a guest)
  lands on, so the card must read **household-tier** data: a
  `@device_endpoint` route (a `GET`, or a `POST` marked `@device_endpoint`),
  called with `apiFetch(path, { method, body, noPrompt: true })` so an
  unpaired browser is refused silently instead of prompted. The slot is
  quiet by contract: a card that is not registered, throws, renders `null`
  or whose data fails shows **nothing** on Home — no error box, no empty
  frame, no "needs attention" row — so catch your own errors and return
  `null`. A disabled or uninstalled plugin shows no cards. Home has no
  per-household card settings yet, so a card with `default_on = false` is
  not shown. A core before SDK 1.15 ignores the table: ask for `">=1.15"` to be sure.

  "Household-tier data only" is a rule for you to follow, not something
  the dashboard enforces. A card is your plugin's script running in the
  dashboard's own page, like your pages: it runs for every viewer of Home,
  guests and shared screens included, and while an admin is signed in on
  that browser it can reach what the admin can (the dashboard's admin
  Bearer, the household token, the session cookie). That is the plugin
  trust statement the trust screen shows at install, nothing new; a card
  just puts it on the landing page.

#### The frame and your accent

Every plugin page is shown inside a frame the dashboard draws, so it reads
as a plugin and not as part of Domovoi: one band across the top of the page
with your `nav_icon`, your `[plugin].name` and `publisher`, a "plugin" badge
and a **manage** link to your row on the Plugins page (version, update,
disable). It is one 40px row (44px on a phone), and your page starts under
it. Keep your own `PageHeader` for the page's title; don't repeat the plugin
name as a heading.

Inside the frame the brand tokens are **your accent** (`[plugin].accent`),
not Domovoi's amber, which stays the dashboard's own:

| Token | Use |
|---|---|
| `--brand` | primary button fill, active indicators, an accent border |
| `--brand-hover`, `--brand-press` | the fill's hover and pressed shades |
| `--brand-fg` (= `--fg-on-brand`) | text and icons **on** a `--brand` fill |
| `--brand-soft` | hover and selection wash |
| `--brand-halo`, `--brand-ring` | the live-pulse halo, the focus ring |
| `--brand-ink` | your colour as **text or an icon**: links, a selected item's label, a starred icon |

So a page built on the shared primitives (`Button variant="primary"`, the
tab strip, focus rings) and on these tokens takes your colour with nothing
else to do. Without an `accent` the page gets the **neutral plugin slate**
(a muted blue-grey, the design system's colour for things that come from
outside Domovoi): still not amber, so a plugin page always reads as one.

The dashboard turns your one colour into those tokens for both themes and
holds every one to the contrast rules on every surface (canvas, card,
raised, sunken):

* `--brand-ink` reads at **4.5:1**, also on your own `--brand-soft` wash;
* `--brand` reads at **3:1** as a UI part;
* `--brand-fg` reads at **4.5:1** on the fill and on its hover and pressed
  shades (near-white or near-black, whichever reads), and at **3:1** on a
  disabled button (fill and text both faded to the dashboard's disabled
  opacity).

A colour that falls short is moved in lightness (same hue) until it passes:
darker in the light theme, lighter in the dark one. The dark theme always
derives its shade from `accent` unless you give `accent_dark`. When your
declared colour itself had to move for its button use, the load log says so
and names the colour the page uses; a value that isn't a hex colour, or one
in Domovoi's own amber family (hue within 20° of amber's at amber-like
chroma), is refused with a warning and the page gets the slate.
`domovoi plugin pack` and `domovoi plugin dev` print the same warnings. None
of this ever fails your plugin's load.

**Choosing it.** Set an accent when your plugin has a colour of its own (a
brand or a theme). For the light theme, a colour that carries white text
passes as declared when it is fairly deep (about 6:1 on white; the
disabled button is the tight rule): the bundled radio plugin's teal
`#146859` is. A brighter or paler colour works too; it just gets deepened
for the light theme, and the load log says to what. Leave it out and the slate is a fine
default. A dialog your page renders in its own tree takes the accent too;
something you append to `document.body` yourself sits outside the frame
and gets the shell's amber, so render dialogs inside your page.

Static assets under `web/static/` are served at
`/plugins/<slug>/static/...` (containment-checked).

**Compressed files, and Unity WebGL builds.** A file in `web/static/`
whose name ends in `.gz` or `.br` is sent as it is stored, with
`Content-Encoding: gzip` or `br` and the type of the file inside:
`X.js.gz` goes out as `application/javascript`, `X.wasm.gz` as
`application/wasm`, anything else (`X.data.gz`) as
`application/octet-stream`. The browser unpacks it. A `.unityweb` file is
checked: gzip inside gets the gzip label, Unity's brotli the brotli label,
and an uncompressed one goes out unlabelled. A `.tar.gz` stays a plain
download.

To ship a compressed Unity WebGL build:

* In Player Settings → Publishing Settings, pick **Gzip** compression and
  turn **Decompression Fallback off**. Unity's fallback unpacks the build
  in JavaScript and starts it from a `blob:` URL, and the dashboard's
  security policy doesn't run scripts from `blob:` (it won't be added), so
  a build with the fallback on never starts.
* Choose gzip over brotli. Browsers accept brotli only over HTTPS, and
  most households open the dashboard over plain `http://` on their own
  network, where a `.br` file can't be used. A `.br` file is sent only to
  a browser that asks for brotli; any other browser gets the uncompressed
  file of the same name without `.br` if you ship one beside it, and
  otherwise a 406 error. Brotli responses carry `Vary: Accept-Encoding`.
* Put the `Build/` folder under `web/static/` and point Unity's loader at
  `/plugins/<slug>/static/Build/...`. Byte ranges, ETags and the no-cache
  revalidation work on these files like on any other.

**Colours: use the dashboard's tokens.** The dashboard has a light and a
dark theme (`<html data-theme="dark">`), and a page that hard-codes its
colours is unreadable in one of them. Style your page with the CSS
variables in `web/static/colors_and_type.css` — `var(--fg)`,
`var(--fg-muted)`, `var(--fg-faint)` for text; `var(--card)`,
`var(--sunken)`, `var(--border)` for surfaces; `var(--brand-ink)` for your
accent as text (see above), `var(--ok-ink)`, `var(--warn-ink)`,
`var(--err-ink)` for status text — and every text step reads at 4.5:1 or
better in both themes. Check
a page with `scripts/dev/contrast_audit.py` against a throwaway dashboard
with your plugin installed (it measures every page and tab in both themes).

Your page's writes go through the dashboard's `apiPost` / `apiPatch` /
`apiDelete` helpers, which are in scope for a plugin script and carry the
`X-Requested-With` header every write under `/api/` needs (API reference
§1.2). A page that builds its own `fetch` must send the header itself, or
the call is refused 403 before it reaches your router.

### `[[realtime]]`

```toml
[[realtime]]
notify_channel = "plugin_radio_stations_changed"   # must start with plugin_<slug>_
realtime_channel = "radio.stations"
snapshot = "snapshot_stations"
```

Each entry maps a Postgres NOTIFY channel (which **must** start with
`plugin_<slug>_`) to a dashboard websocket channel. `snapshot` names a
callable in your `web.py`'s module-level `SNAPSHOTS` dict; the web process
calls it (with a plugin-schema-scoped session) on NOTIFY *and* on its poll
loop, and broadcasts the return value verbatim. Keep snapshots cheap and
idempotent. Many-to-one mapping (several NOTIFY channels → one realtime
channel) is fine.

### `[[media_libraries]]` — browsable roots for the Files tab

Declare one or more directories your plugin owns as first-class libraries in
the dashboard's **Files** tab (and the Android Files screen). Each entry rides
your manifest into the `plugins.manifest` JSONB — **no registry or DDL change** —
and the web process resolves it to an absolute root, validates it, and lists it
alongside the core media libraries and removable drives. The web process reads
only the JSONB; it never imports your plugin code.

```toml
[[media_libraries]]
id         = "roms"          # ^[a-z][a-z0-9_]{0,31}$, unique within the plugin
label      = "ROM library"
icon       = "puzzle"        # optional lucide glyph (default "puzzle")
base       = "config"        # install_dir | data_dir | music_dir | absolute | config
path       = "library_dir"   # base=config → the config KEY; otherwise a rel/abs path
separator  = ";"             # base=config only: split a multi-path value into siblings
read_only  = false           # default true (browse/download only); false → editable + importable
extensions = []              # optional listing filter ([] = all)
```

`base` maps to a fixed, safe vocabulary so both processes agree without importing
plugin code:

| `base` | resolves to | notes |
|---|---|---|
| `install_dir` | `<install_dir>/<path>` | read-only plugin assets shipped in the package |
| `data_dir` | `~/.domovoi/plugins/data/<slug>/<path>` | your plugin's private data dir |
| `music_dir` | `<core music_dir>/<path>` | under a core media root |
| `absolute` | `<path>` (with `~` expanded) | any host path |
| `config` | value of the named key in `~/.domovoi/plugins/<slug>.env`, split on `separator` | user-configured media path(s); each resolved value becomes its own sibling library |

Every resolved root — regardless of `base` — passes the same `validate_root()`
gate the Files surface applies to core roots: it must exist, be a directory, not
be a filesystem/drive root, and not resolve to a Domovoi secret dir. A root that
fails validation (or a `config` key that is unset) is skipped silently, so a
mis-set value can only ever expose a valid, non-sensitive directory or nothing.
Disabled/errored/uninstalled plugins drop out of the registry automatically.

`read_only = false` makes the library **editable** (upload/delete) and an
**import destination**; `read_only = true` is browse + download only. Plugin
libraries never expose the document-editing affordance (the homegrown
markdown/sheet/drawing editors are `core:documents` only) and do not trigger
a core reindex.

A static root (`install_dir` / `data_dir` / `absolute`) that does not exist at
install time produces a **warning**, never a hard failure — `config`-based roots
resolve at runtime and are not checked at install.

### `[satellite]` — payloads installed on the satellites

Optional. What this plugin wants present ON every satellite (not the
server): synced files, apt packages, pinned pip requirements, a root
post-install script. Payloads reach devices two ways with one declaration:
live satellites mirror them over `GET /v1/satellite-plugins/*` during a
dashboard **Upgrade satellite** (conservative prune on disable), and
prepared SD media bakes them in offline.

```toml
[satellite]
apt_packages = ["libfoo2"]                # root: apt-get install on the satellite
pip_requirements = ["somepkg==1.2.3"]     # exact pins, like [requirements].python
pip_lockfile = "satellite-requirements.lock"   # hashed; REQUIRED with pips
files_dir = "satellite_payload"           # dir synced verbatim to
                                          # ~/.domovoi/plugin_payloads/<slug>/
post_install = "satellite_payload/post_install.sh"  # runs AS ROOT on the satellite
max_payload_mb = 64                       # hard size cap on files_dir
```

**The honesty contract:** `apt_packages` or `post_install` require
`permissions.satellite_root = true` **and** at least one
`permissions.warnings` entry — a plugin running root code on every
satellite must say so, and the installer surfaces it at confirm time. The
trust screen does not rely on your warning text alone: the preview's
`satellite` section states the package list, the post-install script's
path, the pinned pips, and the file count and size of the payload (counted
exactly as the satellite channel serves it), in its own panel headed
"runs as root on every satellite". `files_dir` alone (plain file sync)
needs no permission and is still listed with its file count. Directory
validation: `files_dir` exists, no symlinks, under the cap;
`post_install` exists inside the plugin root and starts with a shebang.
Scripts run with `DOMOVOI_PLUGIN_SLUG` / `DOMOVOI_PLUGIN_DIR` env via the
sudoers-allowlisted `domovoi-apply-payload` helper, which first copies the
slug's whole `files_dir` into a root-owned staging directory and runs the
script from there (so `DOMOVOI_PLUGIN_DIR` is that staged copy, not
`~/.domovoi/plugin_payloads/<slug>/`; regular files only — a symlink in
`files_dir` does not travel). Output lands in the device's
`/var/log/domovoi-payload-apply.log`. Security posture:
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md).

**The device checks who sent the payload list.** A satellite prepared from
the dashboard is baked with that server's fingerprint and fetches
`GET /v1/satellite-plugins/manifest.sig` — the file list inside an envelope
the server signed — refusing to write anything if the signature does not
verify. Nothing changes for you as a plugin author: the core signs the
manifest it already built. It does mean a payload only ever reaches a
device from the core that prepared it.

### `[[containers]]` — the Docker containers the plugin runs (SDK 1.5)

One table per container your plugin creates, so the core's **container
guard** (docs/CONTAINER_GUARD.md) can watch it: a container that goes
missing, stops or crash-loops alerts the dashboard and paired phones, and
one that runs a different image or with privileged/host settings is
treated as tampering (it freezes plugin installs, satellite upgrades and
updates until an admin clears it). The install trust screen lists them.

```toml
[[containers]]
id = "server"                       # stable id; ctx.add_container uses it
name = "domovoi-jellyfin"           # the container name you create
image = "jellyfin/jellyfin:latest"  # or "repo:tag@sha256:<64 hex>"
required = true                     # a failure is red; false: amber
label = "the Jellyfin server"       # plain words for the banner
# allow = ["host_network"]          # rare; see below
```

| Key | Rules |
|---|---|
| `id` | `^[a-z][a-z0-9_]{0,31}$`, unique in the plugin. |
| `name` | A Docker container name, unique in the plugin; never one of the core's own (`domovoi-postgres`, `domovoi-flyway`, `domovoi-flyway-test`, `domovoi-searxng`, `domovoi-letta`, `domovoi-tor`, `domovoi-fh-listener`, anything starting `domovoi-mpd-` or `domovoi-plugin-dec-`), and never one another enabled plugin declares (contract check 8). |
| `image` | An image reference. **Pin by digest** (`@sha256:` + 64 hex) and the guard checks the container runs exactly that image. A **tag only** gets a weaker check: the container must have been created from that repository and tag; a different image retagged under the same name isn't detected. Either way, another image of the same repository pulled from a registry is reported as **outdated** (a failure: recreate it), another repository as tampering. While the plugin is disabled (or failed to load) a running container is checked against the repository only, any tag. |
| `required` | Default `true`. |
| `label` | Up to 80 characters; default `the <plugin name> container`. |
| `allow` | Security settings this container may run with: `privileged`, `host_network`, `host_pid`, `docker_socket`, `root_mount`, and since core 1.5.0 `added_capabilities` (a `--cap-add` outside Docker's default set; adding defaults back after `--cap-drop ALL` needs nothing), `devices` (any `--device`, such as `/dev/dri` for hardware video decoding), `unconfined` (seccomp, AppArmor or system paths `unconfined`), `host_ipc`, `host_uts`, `host_userns`, `system_mount` (a bind mount of `/etc`, `/proc`, `/sys` or `/var/lib/docker`, or anything under them; `/etc/localtime` and `/etc/timezone` need nothing). Each is otherwise tampering (the 1.5.0 words are reported amber, without freezing, in 1.5.0 only: declare the ones you need now). Declaring any needs a `permissions.warnings` entry saying why. |

**Cap your container's log.** Docker's log file has no size limit unless
something sets one. Pass `--log-driver json-file --log-opt max-size=10m
--log-opt max-file=3` to `docker run` (compose: a `logging:` block on each
service). A box managed by Domovoi also sets that as Docker's default, but only
for containers made after Docker next restarts.

**Publish ports on `127.0.0.1`, not on every interface.** A container your
plugin creates should publish its ports on the loopback address by
default, so only the core (and your plugin's own pages, through the
core) can reach it:

```python
# docker run, as your plugin's reconcile builds it
args = ["run", "-d", "--name", "domovoi-vidsrv",
        "-p", "127.0.0.1:8920:8920",       # not "-p 8920:8920" (all interfaces)
        "vid/server:1.2@sha256:<64 hex>"]
```

```yaml
# or a compose file your plugin ships
services:
  vidsrv:
    ports:
      - "127.0.0.1:8920:8920"              # not "8920:8920"
```

A bare `-p 8920:8920` (or `ports: ["8920:8920"]`) listens on every
interface, so anyone on the LAN, a guest's phone included, reaches the
server directly, past Domovoi's sign-in and the household tiers. Domovoi's
round 7 security review found three plugins whose managed containers were
published that way. Publish on another address only behind a setting the
household turns on knowingly (for example "let TVs on the network reach
the video server"), off by default, and say so on the install screen
(`permissions.warnings`).

A plugin that needs Docker (a `docker` system requirement) and declares no
containers still installs and runs; it simply isn't watched, and its card
on the Plugins page says "containers not watched". A core older than SDK
1.5 ignores the table.

### `[uninstall]` — cleaning up on uninstall (SDK 1.22)

For a plugin that runs something outside the core, such as a server in a
Docker container: declare the uninstall hook (§4.23) and, optionally, the
line the uninstall dialog shows for each data choice.

```toml
[uninstall]
hook = true      # register() calls ctx.on_uninstall
keep = "Stops and removes the Jellyfin container. Its library database stays for a reinstall."
purge = "Stops and removes the Jellyfin container and deletes its volume and library database."
```

| Key | Rules |
|---|---|
| `hook` | `true` when `register()` calls `ctx.on_uninstall`. Default `false`. The two go together: the hook without `hook = true`, or `hook = true` without the hook, fails the load contract. The core needs the manifest to know whether to load a **disabled** plugin for its cleanup. |
| `keep`, `purge` | Optional. One line of plain text each (no line breaks or control characters, nothing that reads as HTML), at most 240 characters, shown as text in the uninstall dialog under that choice. Say what really happens to the server and its data. Allowed only with `hook = true`: without the hook nothing of the plugin runs on uninstall, so the line would describe something that never happens, and the manifest is refused. |

No other keys. Without the table nothing changes: the plugin uninstalls as
it always has, and a plugin that declares `[[containers]]` gets the
dialog's own line that uninstalling leaves them running. A core older
than SDK 1.22 ignores the table; ask for `domovoi_api = ">=1.22,<2.0"`
if your plugin depends on the cleanup.

### `[isolated]` — the decode-only containers (core 1.5.0)

A decoder that runs **outside the core's process**, in containers the core
builds and runs. Use it for any input you don't trust: everything a friend
house sends (a `friend_houses` plugin must declare one), or a feed or file
format whose parser you'd rather not run next to the database and the
house keys.

```toml
[isolated]
decoder = "domovoi_isolated_games.decode:main"   # domovoi_isolated_<slug>.<module>:<function>
debian = ["python3-pil"]                          # optional, from the list below
```

| Key | Rules |
|---|---|
| `decoder` | A function in the decoder's **own top-level package**, `domovoi_isolated_<slug>`, beside your `domovoi_plugin_<slug>` package: `domovoi_isolated_<slug>.<module>[.<module>...]:<function>`. Only that package goes into the container, so none of your in-process code (its `__init__` included) ever runs there. |
| `debian` | Extra Debian packages, only from the core's allowlist: `python3-pil` (Pillow), `python3-msgpack`, `python3-cbor2`. No pip, no other package. `python3-pil` is what the core's image requests need. |

**What the container holds.** The core writes the build context itself
(you supply no Dockerfile): its own Dockerfile on the same digest-pinned
Debian base as the core's other images, Python 3 and the listed packages
from Debian (installed before any of your files are in the image), the
core's runner and image helper, and the `.py` files of your decoder
package (at most 200 files and 2 MB). The package is Python only: any other
file in it, or a symlink, fails validation. Your files are copied and
byte-compiled; none of your code runs at build. The decoder may import
only the standard library, its own package (relative imports included,
never above it) and the modules of the Debian packages it lists; directory
validation (`domovoi plugin pack`, install) refuses anything else.

**One container per friend.** The core starts a container for a friend's
first item and stops it after 2 minutes idle, so one friend's bytes never
pass through a container that another friend's bytes have been in. At
most 4 run per plugin and 8 in all; the least recently used idle one makes
room, and when every one is busy the item waits. The friend is never named
to the container: your decoder gets the bytes and the `meta` only.

**What it can do.** Nothing but decode. Each container has no network, a
read-only root with no writable `/tmp`, no mounts, no capabilities, no new
privileges, runs as a fixed unprivileged user (`65534`), has 128 MB of
memory (no swap beyond it), 16 processes, a quarter of a CPU, 64 open
files, no environment and no logs. Its stderr goes nowhere. It talks to
the core over stdin and stdout only.

**The contract.** `main(payload: bytes, meta: dict) -> value`. The core
sends one item at a time (payload up to 256 KiB, `meta` a small JSON object
that may not name the friend). Return a JSON value; raise to refuse the
item (the core keeps a short, cleaned copy of the message). `print()` is
safe (it goes to stderr, which nobody reads). The core checks every answer
before your in-process code sees it: at most 64 KiB, UTF-8, nesting at
most 16 deep, at most 4,096 values, 256 keys per object, keys up to 128
and strings up to 2,048 characters, integers within ±(2⁵³ − 1), no NaN or
infinity, no duplicate keys, no NUL, control characters or lone
surrogates. It then re-serializes the answer and checks it, **in the
core's process**, against the schema your plugin registered
(`isolated.set_schema(slug, schema)`; SDK 1.19 takes it with `on_mail`).
Without a schema nothing is accepted. The schema language is a strict
subset of JSON Schema: `type` (`object`, `array`, `string`, `integer`,
`number`, `boolean`, `null`), `properties`, `required`,
`additionalProperties` (default `false`), `items`, `minItems`, `maxItems`,
`minLength`, `maxLength`, `minimum`, `maximum`, `enum`, `anyOf` and
`description`; any other keyword is refused when you register it, so
nothing you write is silently unenforced. Your in-process code only ever
handles the core's own parsed copy.

**When it goes wrong.** A decoder that hangs (5 s; 10 s for an image),
crashes, writes anything unasked or breaks the frame format is killed; the
item is a *fault*. That friend's next container waits a backoff (1 s,
doubling to 60 s); other friends are not affected. The runner the core
ships writes one "ready" byte once your decoder is imported, and the
5-second timer (10 for images) starts only after it: a slow first start
is never held against the friend, and neither is a container that dies
while idle or dies together with others (Docker restarting). An item that
faulted twice is dropped for good. Each friend has a breaker counted in
hundredths: a fault on that friend's own request, or an answer that fails
the core's re-check, weighs 1; three in an hour pause that friend's items
for this plugin for an hour (twice as long each time it happens again, up
to a day). A refusal (your decoder raised, or the schema said no) is final
and weighs 0.02: 150 in an hour pause the friend for a fixed hour, since
two houses on different versions of your plugin refuse each other's new
messages. With no schema registered yet, items wait rather than being
refused. An item that takes more than 80% of its deadline weighs 0.1, and
a friend has at most two items decoding at once across all plugins. The
admin sees each pause on the Friend Houses page; every other friend
carries on.

**Images.** Your decoder never handles image bytes. The core puts an
image's pieces back together itself, as opaque bytes, and sends the whole
image to the friend's container as an image request, which the core's
helper answers, not your code: it opens the bytes with the core's own
`open_image`, trying only PNG, JPEG and WebP, refuses anything over 4
megapixels by its header (a decompression bomb is refused before a pixel
is decoded), takes the first frame of an animation, applies the EXIF
orientation, scales to at most 768 pixels a side and answers **raw RGB or
RGBA pixels**, never a file. The core checks that the pixel count matches
the size and writes the PNG itself (a header, the pixels, the end: no
metadata, colour profile or text can exist in it), at most 2.5 MB, and
serves it as `image/png` with `nosniff` and a sandboxing
`Content-Security-Policy`. The browser never gets a byte the container
produced in a file format.

**The SDK rule for friend data.** Nothing a friend supplied is forwarded
opaquely: every payload you send on is rebuilt in process from the
validated canonical values; images leave only as the core's PNGs; no
bytes or base64 fields in your canonical JSON beyond the pinned string
size. Never unpickle anything; decompress with a `max_length`.

**Lifecycle.** The core registers the decoder when the plugin loads
(install, enable, boot), after an admin confirmed the install. The image
is built on first use, and only when the internet answer isn't "never"
and, for a `friend_houses` plugin, Friend Houses is on and a friend has
"Apps with this friend" on. The core tells the container guard the image
ID before any container runs it, and rebuilds (never runs) an image the
guard has no record of. The image is rebuilt whenever your decoder's
files change (an upgrade) and when it is 30 days old, with `--pull
--no-cache`, so Debian's fixes get in. The build is capped at 1 GB of
memory and a low CPU weight; Docker's BuildKit ignores those caps, so the
core builds this image with Docker's classic builder, and refuses to build
it at all on a Docker that no longer has one. Until it is up, items are
*unavailable* (tried again later, not counted). Disabling, upgrading or
uninstalling the plugin stops its containers; uninstalling removes the
image. The containers are named `domovoi-plugin-dec-<slug>-<n>`
(`n` 0 to 3), names the container guard watches: they must run exactly
the image the core built, and any other container under that prefix is
reported as tampering.

**Without Docker** the decoder is inert: nothing is decoded, and a
`friend_houses` plugin exchanges nothing with friends (Friend Houses
itself needs Docker on the server's Linux side). There is no in-process
fallback, and no setting reaches the test kit's stand-ins.

A core older than 1.5.0 ignores the table (and the `friend_houses` key).
### `[ai]` — work that is a model's (SDK 1.14)

The household can turn AI off (Settings → Chat & AI → Models). Your
`sdk.http` requests to this box's Ollama are refused then (§4.14), but a
plugin whose feature runs a model of its own — pictures made on a local
diffusion engine, say — never asks Ollama, so nothing would stop it. Say
so, and core turns that feature off with the switch and answers for you:

```toml
[ai]
does = "make pictures"     # spoken: "AI is off on this house, so I can't make pictures."
routes = ["/generate"]     # web and core routes that make something

[[handlers]]
name = "my_pictures"
band = 400
label = "Pictures"
needs_ai = true            # also set needs_ai = True on the Handler class
```

| Field | Rules |
|---|---|
| `does` | Optional phrase, at most 60 characters, finishing "AI is off on this house, so I can't …". Name the feature, never your plugin. Empty: "do that". |
| `routes` | Optional list of route paths under your prefix, as you declared them (`"/generate"`, `"/jobs/{job_id}/redo"`). |

While AI is off:

- **Voice.** A fast path of a `needs_ai` handler (or one whose
  `FastPath(needs_ai=True)`) is answered by core with that line and
  "An admin can turn it on in Settings → Chat & AI → Models."; your
  method never runs. `FastPath(needs_ai=False)` keeps a read-only path
  ("is my picture ready?") working on a `needs_ai` handler. With AI off
  there is no tool model, so tool calls never reach you either.
- **HTTP.** A non-GET request to a listed route, on the web process
  (`/api/plugins/<slug>/…`) or the core (`/v1/plugins/<slug>/…`), is
  refused before your function runs: status **423**, `detail` = the same
  line, header `X-Domovoi-Refusal: ai-off`. Read the header, not the
  status, in your page; the dashboard also shows the line in its own
  notice. GET requests always pass, so what was made before stays
  browsable.

An older core ignores the table and the field (nothing is gated there);
ask for `domovoi_api = ">=1.14"` to be sure. A plugin released before
SDK 1.14 that provides a capability core knows to be a model's work
(`imagegen`: the routes and requests above) is gated by that capability
until its manifest carries an `[ai]` table, which then wins.

### `[android]`

`capabilities = ["stations"]` — free-form strings the phone apps read to
know which of **their own** built-in screens the server can feed. It does not
add a screen, and an app shows nothing for a string it doesn't already know:
the Stations screen exists in the apps because Coders Farm wrote it for the
Radio plugin, and it appears when a server's Radio plugin declares
`"stations"`. A third-party plugin has no reason to set the key (see
"What a plugin does not get" in §1). The apps read the manifest only after
the user has trusted the server in their picker, so a capability-gated
screen never appears for a server nobody confirmed.

### `[assets]`

`migrations_dir` (default `"migrations"`) and `sounds_dir` (default
`"sounds"`).

Every path a manifest names (`[requirements] lockfile`, these two
folders, and `[satellite]` `pip_lockfile`, `files_dir` and
`post_install`) is a relative path inside the plugin: an absolute path, a
drive, a URL or a `..` segment is refused when the manifest is parsed,
and a path that leads out of the plugin folder through a symlink is
refused at install and at every load.

### Directory-level validation (runs with the manifest everywhere)

* The **only** top-level Python package allowed is `domovoi_plugin_<slug>/`,
  and it must contain `__init__.py` and `core.py` (plus `web.py` if
  declared).
* **No module file at the top level**: no `.py`, `.pyw`, `.pyc`, `.pyd` or
  `.so` beside the manifest. The plugin folder goes first on the import
  path of both processes, so a top-level `json.py` would replace the
  standard library's `json` for the whole server. Such a plugin is refused
  at install and, if one is already installed, not loaded. Files in
  subfolders (`tests/conftest.py`) are fine. Your working copy may keep a
  top-level `conftest.py`, `setup.py` or `noxfile.py`: `domovoi plugin dev`
  registers and loads it as it is, and `domovoi plugin pack` leaves such
  files out of the zip and says so.
* Migration filenames must match `V###__name.sql` and form a **gapless**
  sequence from `V001`.
* The declared lockfile must exist with hashes (see above).
* A declared `help` file must exist inside the plugin, be UTF-8 and at most
  32 KB (SDK 1.8).
* An `[isolated]` decoder's package (`domovoi_isolated_<slug>`) must exist
  with its module, hold only `.py` files (no symlinks), stay within 200
  files and 2 MB, and import only what the container has (core 1.5.0, see
  `[isolated]`).

### After the install: the folder is checked at every load

* **A staged install waits a day.** A plugin staged for the trust screen
  and never confirmed is removed after 24 hours (at the next staging or the
  next core start); confirming it then answers `staged_id_unknown`, and
  the upload starts over.
* **An installed plugin's folder must not change.** When the admin
  confirms, the core records a hash of the plugin's folder under
  `installed/<slug>` (every file's name and contents, symlinks by target;
  `__pycache__` folders are left out; a FIFO or other special file counts
  by name only). Every load (core start, enable, the uninstall hook's
  cleanup-only load, and the dashboard process before it imports your
  `web.py`) hashes the folder again before its migrations run or its code
  is imported, and a folder that changed is not loaded: the card shows the
  load error "its files changed since it was installed". The hash is
  looked up by the version the registry recorded at the confirm, so
  editing `version` in the installed manifest does not make a new one.
  Reinstalling or upgrading records a new hash. So never
  write into your own plugin folder at run time: keep state in
  `sdk.data_dir` or your schema. A plugin installed before the hash was
  kept is recorded as it is at its first load.
* **Its `__pycache__` folders are removed before every load.** Python
  writes them at import, so the hash leaves them out, and a compiled file
  planted there would run in place of the checked source. Once the hash
  matches, both processes delete every `__pycache__` in the folder and
  then import, so Python compiles again from the source that was checked.
  If one can't be deleted the plugin isn't loaded, and the load error
  says so. Never ship a `__pycache__` in your zip (`pack` leaves them out).
* **An installed plugin lives in `installed/<slug>`.** What a folder is held
  to follows the registry row's install source, not where the folder
  happens to be: a zip or GitHub install whose folder is a symlink or
  anywhere other than `installed/<slug>` is not loaded.
* Bundled plugins (the checkout's `plugins/`) and dev registrations
  (`domovoi plugin dev`) are not hashed: their files are git's and yours,
  and change with every pull and edit. The layout rules above still apply
  to them at every load, except that a dev registration may keep
  top-level module files.

---

## 4. The SDK tour

One import surface:

```python
from domovoi.sdk import (
    PluginSDK, Handler, HandlerDisplay, FastPath, Response,
    Worker, LongRunWorker, FieldSpec, CannedSound, device_endpoint,
    open_endpoint,
)
```

`PluginSDK` instances are **injected** — your `register(ctx)` receives a
`PluginContext` whose `ctx.sdk` is your facade. You never construct one.
`domovoi.sdk.API_VERSION` (currently `"1.27.0"`) is the semver your
`domovoi_api` range is checked against. What each minor version added:

| SDK | Added |
|---|---|
| 1.3 | `device_endpoint` (§4.15) |
| 1.4 | `egress`, the internet-access gate; `connectivity.policy` / `.reason` / `.internet_allowed`; `sdk.http` refuses non-local requests when the answer is `never` (§4.14) |
| 1.5 | the `[[containers]]` table, `ctx.add_container` / `ContainerExpectation` (§4.18) |
| 1.6 | `sdk.playback.dispatch` (§4.5) |
| 1.7 | `sdk.core_config.ai_features`; `sdk.http` refuses a model request to this box's Ollama while the household's AI features are off (§4.14) |
| 1.8 | lookup sources, `ctx.add_lookup_source` (§4.19); the manifest's optional `help` file |
| 1.9 | `sdk.speech.render` (§4.17); `core_config.ollama_url` / `ollama_model` (§4.13) |
| 1.10 | `spoken_names` and `choices` (§4.20); `choice_kinds` on plugin handlers (§4.2); `playback.ensure_room` (§4.5); the player source's `room_play_template` (§3) |
| 1.11 | `@device_endpoint` websocket routes on the core router (§4.15) |
| 1.12 | `core_config.news_location` (the household's place); a plugin registering the `"weather"` capability takes weather questions over from core (since 1.4.1, when its handler raises or answers nothing on a weather question, core's own lookup stands in if the internet answer allows; "check that online" asks the plugin first too) |
| 1.13 | `sdk.household.home_location()` (async: the Home location `{name, lat, lon, country}` or `None`; `lat`/`lon`/`country` are `None` for a name that matched no town) and `sdk.places.suggest(text, limit=8)` (the bundled GeoNames town list, offline, biggest first; same shape); `core_config.news_location` is now the Home location's name (§4.13). 1.13.1: `net_safety.open_raw_stream` / `iter_raw` and their `_sync` twins (a stream read as it came, never decoded) |
| 1.14 | "needs AI": `Handler.needs_ai`, `FastPath.needs_ai`, the manifest's `[[handlers]] needs_ai` and the `[ai]` table — work that IS a model's goes off with the household's AI switch (§3, "`[ai]`") |
| 1.15 | `[[web.home_cards]]`: a plugin card on the dashboard Home page (§3) |
| 1.16 | `playback.player_route(room_id)`: the host and port a room's music player dials to reach the core, and the address the core sees it call from (`.url(path)`, `.admits(address)`), for a plugin that hands the player a URL on the core, such as a stream relay |
| 1.17 | `playback.relay_url(room_id, remote_url, kind="file"\|"radio")` and `playback.relay_target(url)`: a room's music player plays a REMOTE URL through the core's checked relay instead of fetching it itself (§4.5, "A remote URL for a room's player"); `RelayUnavailable` |
| 1.18 | the event `core.voice_history_deleted` `{person_id}` and `core_config.voice_history_keep`: **the hook every plugin that stores person-linked data must honour** (§4.21) |
| 1.19 | `sdk.friend_houses` (apps with friends: `friends()`, `send_mail`, `send_image`, `on_mail`, `on_friends_changed`), `FriendText`, `FriendImage`, `friend_sentence`, `friend_reply` and per-plugin friend ids (§4.22). A plugin holding the `friend_houses` permission has every handler reply filtered for speech, with a stand-in in the history |
| 1.20 | `sdk.speech.interim(ctx, text)`: a short line said in the room now, as the opening of the turn's reply, while your handler keeps working, never in the turn's first `INTERIM_AFTER_SEC` (about 3 s) (§4.17) |
| 1.21 | `playback.relay_file(room_id, path)`: a room's music player plays a file from your plugin's own data folder through the core's relay, so your audio never has to live in the music library (§4.5, "Your own audio files") |
| 1.22 | `ctx.on_uninstall(cb)` and `ctx.cleanup_only`, the manifest's `[uninstall]` table (`hook`, `keep`, `purge`): clean up what your plugin runs outside the core when it is uninstalled, and say so in the uninstall dialog (§3, §4.23) |
| 1.23 | `core_config.ollama_keep_alive` and `core_config.ollama_num_ctx`: send them with every call you make to `ollama_model`, so your call never makes Ollama reload the model the household's voice turns use (§4.13) |
| 1.24 | `FieldSpec(min=, max=)` for `int` and `float` settings, enforced on every save; unset, a `*_port` name is 1-65535 and any other number is never below 0 (§4.13) |
| 1.25 | `sdk.rooms`: `await rooms()` (every room: `{room_id, name, spoken, online, has_player}`), `await resolve(spoken, here_room_id=None)` (what the words name, by the core's own rules: `{kind, said, rooms}`, `kind` `rooms`/`group`/`here`/`everywhere`/`unknown`/`none`) and `spoken(room_id, name)` ("the living room"). Match rooms with it, never by id alone (§4.13) |
| 1.26 | A plugin websocket opens with the household token as the `domovoi.device-token-b64.<base64url>` subprotocol, kept out of the URL; the core echoes it on your `accept()` (§4.15) |
| 1.27 | Docker names: `ctx.docker_name(base)`, `ctx.docker_labels()` (containers), `ctx.docker_volume_labels()` (volumes: the house label only, never anything that can change), `ctx.house_suffix`, `ctx.adopt_legacy(bases, ours, group=None)`, `ctx.legacy_decision(group)`, `ctx.docker_owned(name, labels)`: two houses on one machine never share a container, volume, compose project or network name, and an existing house keeps its objects as they are (§4.24); `@device_endpoint(by_url=True)` and `DEVICE_ENDPOINT_BY_URL`: mark a device-tier GET a page loads by URL (§4.15; unmarked GETs lose the media cookie in the release after 1.6.0) |
| 1.28 | `sdk.friend_houses`: `friends()` entries gain `recent`; `refresh(house_id)`; a friend that isn't a close friend keeps `has_plugin` from its last word, however old (§4.22) |

Ask for the version whose names you use (`">=1.4"` for 1.4's), or
feature-test so an older core still loads you: call `ctx.add_container` only
`if hasattr(ctx, "add_container")`, and likewise
`getattr(sdk.playback, "dispatch", None)` for 1.6's.

### 4.1 `register(ctx)` — the PluginContext

Everything registered through `ctx` is recorded against your slug, which is
what makes disable/uninstall a clean teardown:

| Call | Effect |
|---|---|
| `ctx.add_handler(handler)` | Register a voice handler (slug is stamped on it). |
| `ctx.add_worker(worker)` | Register a poll or long-run worker; the runner owns start/stop. |
| `ctx.add_startup_hook(fn, *, name, requires_online=False, after=None)` | Named async hook. `requires_online=True` defers until connectivity; `after="core.db_ready"` orders against core milestones or your own hooks. |
| `ctx.add_router(router)` | FastAPI router mounted at `/v1/plugins/<slug>` behind the enable gate and the default-DENY auth gate (below). |
| `ctx.add_capability(name, impl)` | Provide a capability under a plain name. |
| `ctx.add_config(SettingsModel, fieldspecs)` | Register your settings; the validated live instance lands on `ctx.sdk.config`. |
| `ctx.on_reapply(field_name, cb)` | Callback after a `tier="reapply"` config field is written. |
| `ctx.on_disable(cb)` | Async teardown callback, the first plugin code run on disable/uninstall (by then the plugin's routes already answer 404). |
| `ctx.on_uninstall(cb)` | SDK 1.22: async `cb(data)`, `data` `"keep"` or `"purge"`, run once when the plugin is uninstalled, enabled or disabled, before its files and schema go. Needs `[uninstall] hook = true` (§4.23). |
| `ctx.cleanup_only` | SDK 1.22: `True` while `register()` runs only so a disabled plugin's uninstall hook can be found (§4.23). |
| `ctx.add_canned_sounds(sounds)` | Shortcut for `sdk.assets.add_canned_sounds`. |
| `ctx.add_context_provider(key, fn)` | Contribute a key to the per-turn Context extras (keys are exclusive across plugins). |
| `ctx.add_container(id, resolve=None)` | SDK 1.5: tell the container guard how to see one of your `[[containers]]` right now (§4.18). |
| `ctx.docker_name(base)` / `ctx.docker_labels()` / `ctx.docker_volume_labels()` / `ctx.adopt_legacy(bases, ours)` / `ctx.docker_owned(name, labels)` | SDK 1.27: this house's Docker names and labels (containers and volumes apart), and the once-per-group decision about an older version's bare-named objects (§4.24). |
| `ctx.add_lookup_source(source)` | SDK 1.8: register a lookup source (`search(query)` / `fetch(id)` and a class of local, api or web) that answers lookups from Chat and the phone app (voice "double check" still asks the search helper directly) (§4.19). One per plugin. |

`register` may be sync or async. Do **not** import heavy libraries at module
import time — there's a 10-second import budget, and initializing CUDA during
import is a hard contract failure (it breaks the Windows DLL bootstrap
order). Load numpy/torch/etc. lazily inside handler and worker bodies.

### 4.2 Handlers (`domovoi.sdk.Handler`)

The full contract (see `domovoi/handlers/base.py`):

```python
class Handler(ABC):
    name: str                     # == tool_schema["name"]; STABLE identifier
    priority_band: int            # required, no default
    tool_schema: dict             # LLM tool-call schema
    fast_paths: list[FastPath]    # anchored regex → method
    requires_network: Literal["no", "degraded", "yes"] = "no"
    display: HandlerDisplay       # required — label/tone/icon
    confirmation_kinds: tuple[str, ...] = ()   # "<slug>.<kind>" namespaced
    chat_exposed: bool = False

    async def execute(self, intent, ctx, session) -> Response: ...
    async def execute_from_tool(self, args, ctx, session) -> Response: ...   # chat mode
    async def fallback_offline(self, intent, ctx, session) -> Response: ...  # required unless "no"
    async def handle_confirmation(self, kind, data, affirmative, ctx, session) -> Response: ...
    def offers_tool(self, transcript) -> bool: ...   # default True; see below
```

* **Dispatch order** is ascending band; ties break core-first, then plugin
  slug, then handler name — fully deterministic.
* **Offline gating**: `"yes"` handlers are auto-fallen-back to
  `fallback_offline()` while offline. `"degraded"` handlers gate per fast
  path: `FastPath(pattern, method, offline_ok=False)` marks a path the router
  auto-falls-back while offline; the default is `True`. Setting `offline_ok`
  on a `"no"`/`"yes"` handler's path is a contract failure.
* **Early commit is core-only.** `FastPath(..., early_commit="A"|"B")` lets
  a core fast path end a satellite's capture before its silence timeout
  when a transcript taken at a pause fully matches it (the core checks
  every tier against a corpus of real commands). A plugin fast path never
  ends a capture early; setting `early_commit` on one is ignored, with an
  install-time warning.
* **Confirmations**: to park a yes/no question, declare
  `confirmation_kinds = ("<slug>.<kind>",)` and call
  `sdk.sessions.request_confirmation(...)`; the router resumes you via
  `handle_confirmation` with a kind guaranteed to be one you declared.
* **Choices** (SDK 1.10): a question whose answer may be free text ("Did you
  mean Lofi 24/7?" answered "no, the jazz one", "Lofi 24/7 or Lofi Hip
  Hop?" answered "the second one"). List the kind in `choice_kinds` as
  well as `confirmation_kinds` and override
  `handle_choice_reply(kind, data, transcript, ctx, session)`: the router
  hands it the WHOLE next reply (yes and no included) before anything else
  runs. Read the reply with `domovoi.sdk.choices.parse_choice_reply` (§4.20)
  and return `None` for a reply that isn't about your question, so it is
  routed as a new turn. Park a question only when `ctx.answerable` is True
  (the dashboard's play box can't answer one), and put an expiry in the
  data. The load refuses a `choice_kinds` entry missing from
  `confirmation_kinds` or a handler that declares them without the
  reader; a reader that raises costs its question, not the turn.
* `Handler.name` lands in `intents_log` — treat it as a stable identifier and
  never rename it cosmetically.
* **Tool-offer gate**: `offers_tool(transcript)` decides whether your
  `tool_schema` is shown to the LLM router for this utterance (lowercased,
  punctuation- and filler-stripped, as fast paths see it). Default `True`.
  Override only to withhold on utterances that provably can't be yours — a
  small tool model reaches for the nearest schema it is shown, so a "verify
  a claim" or "look up a subject" tool gets picked for plain trivia
  questions. Keep it a cheap regex and err generous: a false positive just
  offers the tool as before; a false negative silently drops a real command
  to the QA fallthrough. Core examples: `double_check` (needs a verification
  word), `news` (needs a news word), `calculator` and `library` (withheld only
  from a plain who/why/where question about the world, which never reaches the
  router anyway — the shared check lives in `handlers/shared/tool_gate.py`),
  `reminder` and `timer` (both withheld on talk about a timer or reminder
  that asks for nothing, "my reminder didn't go off",
  `tool_gate.is_timer_statement` — never on one that also stops, cancels,
  asks how long is left or says one is going off, `TIMER_ACTION_RE` — which
  the router sends straight to Q&A too).
  Every gate that flips changes the router's tool list, and the next ordinary
  turn re-reads everything after the change (11-15 s on a CPU host), so
  withhold only where your tool is actually picked wrongly. Check the effect
  with `scripts/eval_routing.py --live-tools <core url>`. The router keeps gated
  tools at the end of its list (Ollama caches the list's prefix): one that
  `offers_tool("")` says True for goes with the usually-offered group, one
  that says False is appended only when asked for. Three kinds of utterance
  never reach the tool model at all, so no tool — yours included — is
  offered for them: a plain who/why/where question about the world, a
  request for a joke, a fact, a story or an explanation, and talk about a
  timer or reminder (`tool_gate.answers_without_tools`). Give such a
  command a fast path.
* **Prompt size**: every tool schema lengthens the router's prompt (the stock
  list is ~3,340 tokens; the five sibling plugins with tools bring it to
  ~3,900), and Ollama's default 4096-token window on a CPU host then no
  longer holds the prompt plus the router's reply cap. Keep descriptions
  short, and tell users of a tool-heavy plugin to raise
  `ollama_tool_num_ctx` (8192; see CPU_HOST.md, "Context window") — the
  core's warm-up logs a warning when the prompt doesn't fit.
* **Tool arguments**: describe every parameter in `tool_schema` — a small
  tool model files a number under the best-named field it is shown, so an
  undescribed `value` next to a self-explanatory `amount` gets the quantity
  under `amount` (once, four unit conversions answered "That's 0.00
  ounces."). Function-calling JSON has one flat `required` list, so state
  per-action requirements in the `action` description. In
  `execute_from_tool`, treat a missing required argument as a question back
  to the user (`expect_followup=True`), never as a default: `float(args.get(
  "value") or 0)` computes a confident wrong answer. The core calculator's
  `_ACTION_REQUIRED` / `_number_arg` pair is the reference shape.

### 4.3 Workers and startup hooks

```python
from domovoi.sdk import Worker, LongRunWorker

class MyPoller(Worker):
    name = "my_poller"                       # manifest cross-check key
    enabled_setting = "poller_enabled"       # field on your settings (None = always on)
    interval_setting = "poll_interval_sec"   # REQUIRED for poll workers
    stub_suppressed = True                   # skipped entirely under USE_STUBS
    requires_online = False                  # True: skip ticks offline, keep cadence

    async def tick(self) -> None: ...
```

The runner owns the loop: `tick()` exceptions are caught, logged, counted
(`consecutive_failures`), and surfaced on the status endpoint — they never
kill the loop. Interval and enabled settings are re-read **every tick**, so
"hot" config fields apply without a restart.

`LongRunWorker.run(shutdown)` is for persistent connections; do your own
in-loop reconnects, and the runner restarts you on unhandled exceptions with
exponential backoff (1 s doubling to a 60 s cap, reset after 10 minutes
healthy).

Startup hooks are named, ordered with `after=` (against your own hooks or
core milestones like `core.db_ready`), and connectivity-gated with
`requires_online=True` (fires immediately if online, else on the first
`core.connectivity_changed → online`). A failed hook logs and marks itself
`failed` — it never crashes boot.

### 4.4 Database — `sdk.db`

```python
async with sdk.db.session_scope() as s:
    rows = await s.execute(text("SELECT ... FROM my_table WHERE ..."))
```

Sessions arrive with `search_path = plugin_<slug>, public` set for the
transaction, so SQL against your own tables is unqualified. Core tables go
through the SDK APIs, not raw SQL (convention enforced by review — and the
migration lint makes the schema boundary hard, see [§6.3](#63-per-schema-db-only)).

**Every query of your own tables goes through `sdk.db.session_scope()`**
(or `ctx.db_session_scope()` in the web process), from handlers, workers,
routers and snapshot functions alike. Any other session has the *core*
default search_path: the router's session handed to a handler, and
`domovoi.db.session.session_scope()` imported directly. There an
unqualified `my_table` fails with `relation "my_table" does not exist`,
and the failure surfaces only on the live server, since a unit test with a
recording double never touches Postgres. Open your own
`sdk.db.session_scope()`, or schema-qualify (`plugin_radio.radio_stations`).

### 4.5 Playback — `sdk.playback`

```python
resp = await sdk.playback.play_url(
    room_id, stream_url,
    title=station.name,          # station-name-as-title convention
    artist=None,
    source="radio",              # must be a REGISTERED now-playing source
    now_playing_data={"station_id": station.id},
    record_play=True,
    play_ref=None,
)
return resp    # return AS-IS — music_action="start" + stream URL drive the satellite handshake
```

`play_url` encapsulates the incident-hardened play choreography: queue in the
room's MPD (paused, title/artist stamped), place the now-playing stamp,
record a `media_plays` history row (best-effort), and return a `Response`
carrying `music_action="start"` and the room's MPD HTTP stream URL. The
streaming layer runs the `music_start` → `music_ready` handshake from those
fields — **return the Response unchanged** (you may overwrite `.text`).
When the calling plugin is a `streaming-search-provider`, the play is a
song: the core arms the room's Up next to carry on from the library when it
ends, seeded by the `artist` you pass (else `now_playing_data["artist"]` or
`["channel"]`, else an "Artist - Song" title). Pass the artist when you
know it. A plugin that isn't a streaming-search provider (a radio station)
gets no follow-on.
A `play_url` of an internet stream made during a voice or chat turn is also
watched: queued is not playing. If it isn't moving within about 20 seconds,
the core stops the room and says so. A streaming-search provider's song is
asked about ("Should I try another version?"), and "yes" calls your
`search` and then `stream` with another upload of it.
On MPD failure you get a Response with no `music_action` and a spoken
fallback. **Under `INTERNET_ACCESS=never`** a `stream_url` whose host is
not on the house network is refused before it reaches MPD (the room's MPD
fetches a queued URL itself, where no in-process check can see it): the
Response has no `music_action`, its text is the internet-off sentence
("I'm set to stay off the internet, so I can't play <title>.") and
`data["status"] == "internet_off"`. Check it before you rephrase the
failure. A LAN stream (an SDR tuner, a NAS) still plays. Also: `stop(room_id)`, `mpd_client_for(room_id)` (escape hatch),
`mpd_stream_url_for(room_id)`, and `update_library_all_rooms()` (each
per-room MPD has its own database and Docker Desktop drops host inotify —
after writing files you must tell every daemon to rescan).

**A remote URL for a room's player** (SDK 1.17). A room's music player is
a container that fetches whatever URL it is given, with its own DNS lookup
and its own redirect following, where no check in the core can see it: a
remote server that answers your look with audio can answer the player's
request with a redirect into the house. So never hand `play_url` a remote
`http(s)` URL. Ask the core for a relay URL and hand the player that:

```python
from domovoi.sdk import RelayUnavailable   # 1.17; guard the import on older cores

relay_url = getattr(sdk.playback, "relay_url", None)     # None on a core before SDK 1.17
if relay_url is None:
    play = remote_url                                     # older core: the old, direct play
else:
    try:
        play = await relay_url(room_id, remote_url, kind="file")   # or kind="radio"
    except RelayUnavailable:
        return Response(text="I couldn't reach the music player in there.")
resp = await sdk.playback.play_url(room_id, play, title=t, source="mine")
```

The core then fetches `remote_url` itself (`GET /v1/player-relay/<token>`)
through the outbound-URL check, every redirect hop checked and pinned,
passes audio or other media only (never a playlist, a page or a script),
and cuts it off when the internet answer turns to No (`play_url` already
refuses a relay URL whose remote URL is off the house network under
`never`). The URL is fixed when you mint it; the player can't choose
another. Pick the kind by what you play:

* `kind="radio"`: a live stream. One connection, opened within 30 s; ICY
  titles pass through so "now playing" still names the song. A player
  that resumes its queue after a restart gets nothing (play it again).
* `kind="file"`: a finite media file (a song, an episode). Any number of
  byte-range requests for 6 hours after minting (the player seeks, or
  resumes after a pause), the first within 30 s. No ICY.

Either way the token is bound to the room, the remote URL and the address
the room's player calls from (a request from anywhere else ends it), and
the room's next relay or `stop(room_id)` ends it. Each connection reads at
most 512 KiB/s after an 8 MiB start and lasts at most 24 hours.
`sdk.playback.relay_target(player_url)` gives back the remote URL a relay
URL stands for while it is good (a now-playing matcher reading the
player's file), else `None`. `RelayUnavailable` (a `RuntimeError`): the
room's player can't be reached (no player yet, Docker didn't answer);
`ValueError`: an unknown kind or a URL that isn't `http(s)`.

**On a core before SDK 1.17** there is no `relay_url`: feature-test it as
above (and import `RelayUnavailable` inside a `try`) and fall back to the
direct play, which those cores still take, or declare
`domovoi_api = ">=1.17,<2.0"` to load only where the relay exists (the
bundled radio plugin does). `domovoi.sdk.testing`'s recording playback
mints real relay tokens on loopback, so a test can open them against
`domovoi.player_relay.router`.

**Your own audio files** (SDK 1.21). A room's music player can only open
the music library by path, so a plugin that renders or keeps audio (sleep
sounds, a recorded story, a file a person uploads to your page) used to
have to write it into the music folder, where it shows up as music. Keep
it in your data folder instead and hand the player a relay URL for it:

```python
relay_file = getattr(sdk.playback, "relay_file", None)   # None on a core before SDK 1.21
path = sdk.ensure_data_dir() / "sounds" / "rain.ogg"
play = await relay_file(room_id, path)                   # RelayUnavailable as above
resp = await sdk.playback.play_url(room_id, play, title="Rain", source="mine")
```

The core reads the file from disk and serves it to that room's player only,
with byte ranges, under the same token rules as `kind="file"` above (6
hours, renewed while the queue still plays it, ended by a stop or a
remote relay in that room), with two differences made for queues: minting
one doesn't end the room's other local files (queue a story's next part
while the last one plays; a room holds up to 64), and a local URL can be
opened first any time in its 6 hours, when its turn in the queue comes. `path` must resolve, links followed, to an existing file
inside `sdk.data_dir`; anything else is a `ValueError`. Served types: ogg,
opus, mp3, flac, wav, m4a and aac (anything else is answered 415). Nothing
needs `update_library_all_rooms()`: the player never indexes the file.
`domovoi.sdk.testing`'s recording playback mints real local tokens and
records each call as `{"action": "relay_file", ...}`.

**Playing or stopping outside a voice turn** — your page's "play in the
bedroom" route, a worker whose timer runs out — has no turn to carry the
Response to the room, so nothing would tell the room's satellite: MPD sits
paused and the room stays silent. Hand the Response to
`await sdk.playback.dispatch(resp, room_id)` (SDK 1.6): it sends the
room's satellite its `music_start` (with no satellite connected it resumes
MPD, so a later connect joins a live stream) or `music_stop`, the way the
dashboard's own room controls do, and does nothing for a refused play.
Never dispatch a Response your handler returns from a voice turn: the
streaming layer already delivers that one.

**A room someone named** (SDK 1.10): before playing in a room a request
named (a page's room picker, a phone), `await
sdk.playback.ensure_room(room_id)`. False means the house has no such room:
answer 404 and play nothing (a name in a URL never creates a room). True
also wakes the room's music player if it was down. A failed lookup raises
(answer 503). `domovoi.sdk.testing`'s recording playback takes
`known_rooms={...}` for tests.

```python
@router.post("/play")
@device_endpoint
async def play(body: PlayBody):
    resp = await sdk.playback.play_url(body.room_id, url, title=t, source="mine")
    if resp.music_action != "start":
        raise HTTPException(status_code=502, detail=resp.text)
    dispatch = getattr(sdk.playback, "dispatch", None)   # None on a core before SDK 1.6
    if dispatch is not None:
        await dispatch(resp, body.room_id)
    return {"ok": True}
```

### 4.6 Library — `sdk.library`

For media providers:

* `await sdk.library.ingest_track(session, *, file_path, title, artist,
  source, source_id, added_via, attach_to_playlist_id=None, metadata=None)`
  — the one write path: Windows-strict sanitize/rename to
  `MUSIC_DIR/<artist>/<title>.mp3` **before** the insert, upsert on
  `(source, source_id)` then `file_path`, soft playlist attach (skipped,
  with one log line, when the playlist is gone or was made from the music
  files: those are read-only everywhere), MPD update
  fan-out, commit-coupled `library_changed` NOTIFY, and a
  `core.library_track_added` bus event. `added_via` must be `'voice'` or
  `'manual'`; `source` is an open enum registered on first use.
* `find_fuzzy_match(session, title, artist)` — pg_trgm "do we already have
  this song?" dedup.
* `search(session, query, limit=10)` — case-insensitive substring search
  (the offline-fallback path).
* `get_by_source_id(session, source, source_id)`.
* `path_for_mpd_file(mpd_file)` — the only MPD-relative-URI →
  host-absolute-path bridge.
* `parse_title_artist(raw_title)` — `"Artist - Title (modifier)"` splitting.
* `record_media_play(session, *, room_id, source, title, artist, ref=None)`
  — a "Recently played" row; never raises.
* `await sdk.library.musicbrainz()` — the core MusicBrainz client.

### 4.7 Acquisitions — `sdk.acquisition`

The durable "get me this media" queue (`public.media_acquisitions`). Two
roles:

**Requesters** enqueue and never know who (if anyone) fulfills:

```python
result = await sdk.acquisition.enqueue(
    session,
    kind="query",                      # "query" | "url"
    text="tom waits hold on",          # the request text
    metadata={"title": ..., "artist": ...},
    origin_ref=f"plugin_{slug}:mytable:{row_id}",   # your correlation key
    dedup_key=normalized_identity,     # prevents double-queueing
)
# result.outcome / result.user_message / result.acquisition
```

`requested_by` defaults to `plugin:<slug>`. With no fulfiller installed the
row simply sits `pending` and `result.user_message` carries the canonical
graceful-absence copy ("I've noted that down, but downloading isn't set up
on this house."). Watch `core.acquisition_completed` /
`core.acquisition_failed` events and correlate by `origin_ref` — **and**
pair the subscription with a periodic reconciliation sweep, because the bus
is fire-and-forget (see [§6.4](#64-the-offline-contract-and-the-bus-is-not-durable)).

**Fulfillers** (provider plugins) register and drain:

```python
sdk.acquisition.register_fulfiller(kinds={"query", "url"}, url_matcher=my_url_predicate)
# in a worker tick:
acq = await sdk.acquisition.claim_next(session)
...
await sdk.acquisition.complete(session, acq.id, ...)   # or .fail(...)
```

Also: `completed_for_origin(session, ...)` (the sweep helper),
`availability()`, `friendly_absence_message(kind)`.

### 4.8 Sessions and confirmations — `sdk.sessions`

Session context is namespaced: your keys live at
`context["plugins"]["<slug>"][...]` and are reachable only through this API.
Every method accepts a session UUID *or* a room-id string (resolved to the
room's most recent session, created if needed):

```python
await sdk.sessions.set_key(session, room_id, "last_station_id", 42)
val = await sdk.sessions.get_key(session, room_id, "last_station_id", default=None)
await sdk.sessions.clear_namespace(session, room_id)
await sdk.sessions.clear_namespace_everywhere(session)     # bulk teardown

await sdk.sessions.request_confirmation(
    session, room_id,
    kind="radio.station_choice",       # MUST be "<slug>.<kind>" and declared on the handler
    handler="radio",
    data={"candidates": [...]},        # must be JSON-serializable
    prompt="Did you mean KEXP or KEXP 2?",
)
```

**Word a spoken question as a real question, last, with an answer cue.**
The house's speech voice has no rising inflection: it reads any question
flat, and "Delete the playlist?" or "Play it?" sounds like a statement,
so people don't notice they are being asked. For every question your
handler waits on (it parks a confirmation or sets `expect_followup`):

1. The asked part is its own sentence and starts with **"Should I"** or
   **"Do you want"** ("Do you want me to …" too): "That's 2 pages to the
   office printer. Should I print it?", "I found it online. Should I play
   it?". A choice is a wh-question ("Which one should I play?") and a
   check on a fact an inverted one ("Did you mean KEXP?"); never a bare
   statement with "?", and not "Want me to …?".
2. The content comes first and the question last: keep any read-back in
   the sentences before it. Don't put quote marks in the spoken text.
3. On a voice turn, an answer cue follows the question: "Say yes or no.",
   "Say the first or the second." A typed turn (`ctx.trigger == "typed"`:
   the web chat, the phone's chat, away chat) gets the question without
   it. The radio plugin's `_asked` helper is a worked example.
4. Read the answer with the core's words, not your own list: a plain
   yes/no question gets them through the router (your
   `handle_confirmation` sees "yeah please", "go for it", "nah", "not
   now", and "yeah, no" as a no); a choice reads its reply with
   `domovoi.sdk.choices.parse_choice_reply`. A reply it can't read is
   asked about once more by the core, then dropped.

Core enforces this for its own prompts and the bundled plugins in
`domovoi/tests/test_confirm_question_wording.py`.

### 4.9 Events — `sdk.events`

```python
sub = sdk.events.subscribe("core.library_track_deleted", my_async_callback)
sdk.events.emit("station_favorited", {"station_id": 42})   # → plugin.<slug>.station_favorited
```

Emits are force-prefixed `plugin.<slug>.`; subscriptions are torn down with
the plugin. The v1 `core.*` catalog (emitting an unknown `core.*` name
raises; payload shapes are versioned API):

```
core.turn_completed          core.acquisition_enqueued    core.session_connected
core.media_play_recorded     core.acquisition_completed   core.session_disconnected
core.library_track_added     core.acquisition_failed      core.plugin_installed
core.library_track_deleted   core.now_playing_stamped     core.plugin_enabled
core.entity_deleted          core.now_playing_cleared     core.plugin_disabled
core.playlist_deleted        core.connectivity_changed    core.plugin_uninstalled
core.timer_fired             core.timer_fire_settled      core.plugin_upgraded
core.voice_history_deleted
```

`core.voice_history_deleted` (SDK 1.18) is emitted after a person's voice
history, or all of it, is deleted and committed: `{person_id: int}` or
`{person_id: None}`. Plugins storing person-linked data must honour it;
see [§4.21](#421-forgetting-people--corevoice_history_deleted-sdk-117).

`core.timer_fired` is emitted once when a timer or reminder goes off
(after it is recorded): `{fire_id, timer_id, kind: "timer"|"reminder",
label, message, origin_room_id (None = set with no room), due_at, fired_at
(ISO), text (the origin room's line), targets: [room_id, ...]}`.
`core.timer_fire_settled` follows once every room it was for has an
outcome and the late-joiner window has closed: `{fire_id, timer_id, kind,
origin_room_id, outcomes: {room_id: "spoken"|"interrupted"|"failed"|
"offline"|"busy_timeout"|"cancelled"}, heard_in: [room_id, ...], acked_by}`.
Both were added without changing the catalog version. `message` and `text`
are household speech — treat them like any other transcript.

The bus is in-process, fire-and-forget, per-subscriber exception-isolated:
**no delivery guarantee, no ordering across events, no replay.** Durability
belongs in queue tables, and bus-driven cleanup must be paired with a sweep
([§6.4](#64-the-offline-contract-and-the-bus-is-not-durable)).

### 4.10 Capabilities — `sdk.capabilities`

```python
provider = sdk.capabilities.resolve("streaming-search-provider")
if provider is None:
    ...  # absence is a supported state, never an error
```

`resolve` returns the single preferred implementation (an explicit
preference wins, otherwise ascending registration slug — deterministic);
`get_all(name)`, `names()`, `providers_for(name)`, `absent(name)` round out
the surface. Well-known names consumed by core today:
`streaming-search-provider` (MusicHandler's local-miss cascade; a `Protocol`
with `search`, `stream`, `likely_same`) and `media-acquisition-fulfiller`.

**Routine steps (`routine-actions`, core 1.6.0).** A plugin adds steps to
the household's routines (the Routines page; `domovoi/routines/actions.py`)
by registering a provider with `ctx.add_capability("routine-actions",
provider)` and declaring `provides = ["routine-actions"]`. Several plugins
can each register one; the steps show on the page only while the plugin is
enabled. The provider has two methods:

```python
class LightsSteps:
    def routine_actions(self) -> list[dict]:
        # id: ^[a-z][a-z0-9_]{0,39}$ (the step's type is "<slug>.<id>");
        # room: whether the step happens in a room (default True);
        # fields: what the page asks for, kind "text" | "number" | "bool".
        return [{"id": "lights_off", "label": "Turn off the lights",
                 "hint": "Every light the room has.", "room": True,
                 "fields": [{"name": "fade", "label": "Fade (seconds)", "kind": "number",
                             "min": 0, "max": 60, "default": 0, "required": False}]}]

    async def run_routine_action(self, action_id, *, room_id, args) -> dict:
        ...
        return {"ok": True, "detail": "Turned off 3 lights.", "say": None}
```

`room_id` is the room the step resolved to (None for a step with
`"room": False`); `args` are the checked fields. Return `ok: False` with a
plain `detail` when it didn't happen; a raise counts as a failure too
("The plugin couldn't do this step."). `say`, when set, is spoken in the
step's room (or shown in the reply when there is none). A routine that
holds a step whose plugin is disabled keeps it, and that step fails
plainly until the plugin is back.

### 4.11 Now playing — `sdk.now_playing`

```python
sdk.now_playing.register_source("radio")            # → provides "now-playing-source:radio"
sdk.now_playing.register_matcher("radio", matcher)  # → provides "now-playing-matcher"
sdk.now_playing.stamp(room_id, "radio", {"stream_url": url, "title": name})
sdk.now_playing.get(room_id)
sdk.now_playing.clear(room_id, source=None)
```

Stamping with an unregistered source raises. By convention the stamp data
carries `stream_url` (the sweeper's freshness key) and `title` (the
dashboard card). A *matcher* is an async callable
(`session, *, mpd_file=None, title=None, **_`) that attributes a room's
playing stream to your media kind — return a dict
(`{"kind": ..., ...}`) or `None` to pass to the next matcher.

### 4.12 Realtime — `sdk.realtime`

```python
async with sdk.db.session_scope() as s:
    ...  # your writes
    await sdk.realtime.notify(s, "stations_changed", "favorited")
    # fires pg_notify('plugin_<slug>_stations_changed', 'favorited') on YOUR open transaction
```

Never call `pg_notify` yourself from core-process code — `notify` formats the
channel and rides the caller's transaction, so the NOTIFY is commit-coupled
mechanically. The web side derives the same `plugin_<slug>_` prefix from your
manifest `[[realtime]]` entries, so the two ends can't drift.

### 4.13 Config — `sdk.config`, `FieldSpec`, `sdk.core_config`

Ship a pydantic `BaseSettings` (env prefix `<SLUG>_`) plus `FieldSpec` rows:

```python
from domovoi.sdk import FieldSpec

class MySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MYPLUGIN_", extra="ignore")
    poll_interval_sec: float = 60.0
    api_key: str = ""

FIELDSPECS = [
    FieldSpec(name="poll_interval_sec", label="Poll interval",
              help="Seconds between checks.", group="General", kind="int"),
    FieldSpec(name="api_key", label="API key",
              help="Token for the upstream service.", group="General",
              kind="secret"),
]
# in register(ctx):
ctx.add_config(MySettings, FIELDSPECS)
```

`FieldSpec`: `name` (must be a real field of the model), `label`, `help`,
`group`, `tier` (`"hot"` default \| `"reapply"` \| `"restart"`), `kind`
(`"text"` \| `"int"` \| `"float"` \| `"bool"` \| `"select"` \| `"secret"`),
`choices` (required for `select`; a save outside them is refused), `min` /
`max` (SDK 1.24, `int` and `float`: a save outside them is refused; unset,
a name ending in `_port` is 1-65535 and any other number is never below 0,
so declare `min=` for one that may be). A refused save comes back under the
field's own name with why (`"must be one of: mp3, m4a, opus"`, `"must be
between 1 and 65535"`). Secrets are masked in every read and
redacted from validation errors. FieldSpecs may not target satellite config
fields. Values persist to `~/.domovoi/plugins/<slug>.env`; **OS environment
variables shadow the file**. A save writes the file first: if that fails, nothing
changes and the admin is told. Values are quoted so your model reads back
exactly what was typed (read the file with python-dotenv, not by splitting
lines); control characters are refused.

`sdk.core_config` is a read-only whitelist of core facts: `bot_name`,
`music_dir`, `podcasts_dir`, `audiobooks_dir`, `mpd_host`,
`mpd_port_base_control`, `mpd_port_base_http`, `mpd_http_base`, `use_stubs`,
`log_level`, since SDK 1.7 `ai_features` (the household's AI switch,
live: false means nothing may ask a language model), and since SDK 1.9
`ollama_url` and `ollama_model` (the house's Ollama and the model its
answers come from; send requests through `sdk.http` so the AI switch
still applies), and since SDK 1.12 `news_location` (the household's
place, which core's weather and local news use; since SDK 1.13 the name
of the Home location, Settings → Household → Home location), and since
SDK 1.18 `voice_history_keep` ("Keep voice history", live: `"30"`,
`"90"`, `"365"` or `"forever"`; see §4.21), and since SDK 1.23
`ollama_keep_alive` and `ollama_num_ctx` (the Q&A model's keep-alive, an
Ollama duration such as `"24h"`, and its context window in tokens). If
your plugin calls `ollama_model` itself, send both with every call
(`"keep_alive"` and `options.num_ctx`): a call without them makes Ollama
load the model again at the server's own window (32768 tokens on a
machine with big graphics cards) and keep it for a different time, and
the next voice turn waits for it to load. A `num_ctx` of `0` or a blank
keep-alive means send nothing, as the core does. On an older core these
names raise `AttributeError`: read them with `getattr(sdk.core_config,
"ollama_num_ctx", 0)`. For the whole
place, coordinates included, `await sdk.household.home_location()` returns
`{"name": "Denver, Colorado, US", "lat": 39.7392, "lon": -104.9847,
"country": "US"}` or `None`, and `sdk.places.suggest("denv")` searches the
same offline town list the setting's type-ahead uses (GeoNames, CC BY 4.0:
credit GeoNames where you show its names). Anything else raises
— and it's read-only. `mpd_http_base`
reads back as a usable URL prefix (`http://<host>`) even when the setting
is `auto`, which the core resolves to its current LAN address.

### 4.14 Sounds, HTTP, state, logging

* `sdk.assets.add_canned_sounds([CannedSound(key="tuned", text="Tuned.")])`
  — clips render in the household's active voice(s) as
  `<slug>_<key>.mp3` and ride the `/v1/sounds` manifest channel to
  satellites. Keys are `[a-z0-9_]`.
* `sdk.http.client(**httpx_kwargs)` — an `httpx.AsyncClient` with the product
  User-Agent preset (`domovoi/<version> (+https://github.com/coders-farm-official/domovoi)`)
  and a 15 s default timeout. Use it for all outbound HTTP — several
  upstream services require a descriptive UA. **It honours the household's
  internet answer** (SDK 1.4): when the server is answered `never`, every
  request to a host outside the house network — redirect hops included —
  raises `egress.InternetTurnedOff` before anything is sent. Your own
  `event_hooks` still run, after that check. A plugin that builds a raw
  `httpx.AsyncClient` (or uses `requests`, `aiohttp`, a subprocess…)
  bypasses this, and keeping it honest is then your job: wrap the client
  with `egress.async_client(...)`, or call `egress.require_destination(url)`
  / `egress.require_internet("what")` first. The refusal these clients
  raise is `egress.InternetTurnedOffConnectError`: an
  `egress.InternetTurnedOff` **and** an `httpx.ConnectError`, so code that
  only handles `httpx.HTTPError` / `httpx.TransportError` treats it as
  "the network is unavailable" (which it is) rather than letting a
  `ValueError` escape as a 500.
  **It honours the household's AI switch** (SDK 1.7): while AI chat and
  questions are off (Settings → Chat & AI → Models, `AI_FEATURES=false`), every request
  to this box's Ollama (any host on port 11434, or the core's `OLLAMA_URL`)
  raises `ai_features.AITurnedOffConnectError` (an `AITurnedOff` and an
  `httpx.ConnectError`) before anything is sent, its read-only
  listings `/api/tags`, `/api/ps` and `/api/version` included: the native API and
  the OpenAI-compatible `/v1/chat/completions`, `/v1/completions`,
  `/v1/embeddings` alike. Every other host stays open. Treat it like Ollama being down: skip the
  step (a summary, a generated answer) and keep what works without it.
  Better still, read `sdk.core_config.ai_features` first and don't offer
  the step at all. A plugin that calls Ollama through its own client is
  outside this check — read the flag yourself.
  **Voice goes first** (1.4.1): in the core, a POST to one of the house
  Ollama's generate paths (`/api/chat`, `/api/generate`,
  `/v1/chat/completions`, `/v1/completions`; port 11434 or the core's
  `OLLAMA_URL`) waits while a voice turn is under way, up to 60 s, and if a
  turn starts before Ollama has answered it is stopped and sent again after
  the turn (at most three times; a streamed answer only before its first
  byte). Expect such a request to take longer while people are talking;
  your voice handler's own requests, made inside the turn, never wait.
* `egress` (`from domovoi.sdk import egress`; `domovoi.webkit.egress` in
  `web.py`; SDK 1.4) — the one place the internet answer
  (`INTERNET_ACCESS`: `always` \| `sometimes` \| `never`, `""` while
  unanswered) is read. `egress.policy()`, `egress.internet_allowed()`,
  `egress.internet_turned_off()`; `egress.is_local_host(host)` (no DNS);
  `egress.require_destination(url)` and `egress.require_internet("what")`
  raise `egress.InternetTurnedOff` (a subclass of
  `net_safety.UnsafeOutboundURL`, so an existing `except` still refuses
  instead of crashing); `egress.async_client(**kw)` / `sync_client(**kw)`
  are httpx clients with the check as their first request hook;
  `egress.http_exception("what")` is the standard refusal for a route —
  `409` with the fixed detail `"internet access is turned off for this box
  (Settings → Privacy → Internet)"` and the header `X-Domovoi-Refusal: internet-off`,
  which the dashboard recognises; `egress.spoken_offline_phrase()` is the
  start of a voice reply ("I'm set to stay off the internet" under `never`,
  "I don't have internet right now" otherwise). Two rules: refuse **before**
  you write anything (no job row, no "failed" state), and never record a
  refusal as a permanent failure (a feed marked dead, a track marked "no
  match") — the household can switch the answer back. Local destinations
  (the satellites, a LAN server, Ollama) are always allowed.
* `net_safety` (`from domovoi.sdk import net_safety`, also
  `domovoi.webkit.net_safety` in `web.py`) — the shared outbound-URL check.
  **Any URL that reached you from outside — a user typed it, a directory
  returned it, a row holds it — goes through this before you fetch it**:
  `net_safety.require_safe_outbound_url(url)` (or `await
  arequire_safe_outbound_url(url)`) refuses anything that is not http(s) or
  that resolves into the house's own address space, and
  `await net_safety.fetch_bytes(url, max_bytes=...)` /
  `open_stream(client, url)` do that check on every redirect hop and cap the
  body. Pass `require_resolution=False` when you are only *storing* a URL to
  fetch later. Need an external tool to read it? Do not hand the tool the
  URL: a tool that opens a URL resolves the name itself, follows redirects
  unchecked and opens whatever a playlist lists, all outside the check.
  Open it yourself and feed the tool the bytes — the bundled radio plugin
  feeds ffmpeg on stdin under `-protocol_whitelist pipe` and refuses
  playlists. A body with no end (a live stream) opens with `await
  open_raw_stream(client, url)` (SDK 1.13.1): it asks for `identity` and
  refuses a compressed answer; read it with `net_safety.iter_raw(response)`,
  never `aiter_bytes`, which would inflate it. The check reads the
  operator's `OUTBOUND_ALLOW_HOSTS` for you (empty by default), so a
  household that has deliberately allowlisted a LAN endpoint gets the same
  answer from your plugin as from core — never keep your own allowlist.
* `sdk.state` — a per-plugin in-memory dict (single-process by design) for
  sharing live objects (the radio plugin parks its SDR tuner here). Cleared
  on disable.
* `sdk.log` — the `plugin.<slug>` logger; see
  [§6.6](#66-observability).
* `sdk.data_dir` / `sdk.ensure_data_dir()` —
  `~/.domovoi/plugins/data/<slug>` for files you own. Uninstall-purge
  deletes it; uninstall-keep preserves it.
* `sdk.connectivity` — the shared connectivity probe's current view:
  `.online` (false while the internet is down **and** whenever the answer
  is `never`), `.policy` (the answer: `""`, `always`, `sometimes`,
  `never`), `.reason` (`connected`, `offline` or `turned_off`) and
  `.internet_allowed` (SDK 1.4). Use `.policy` to pick your own defaults —
  a plugin with a big automatic download might stay off for `sometimes`
  — and `.online` to decide whether to try right now.

### 4.15 Core-process HTTP routers, `device_endpoint` and `open_endpoint`

Routers added with `ctx.add_router` mount at `/v1/plugins/<slug>/...` behind
two gates: a 404 gate while disabled, and **default-DENY auth for
mutations** — every non-GET route requires an admin session unless you put
it on another tier:

```python
from domovoi.sdk import device_endpoint, open_endpoint

@router.post("/play")
@device_endpoint        # household action: any paired device; listed on the install preview
async def play(...): ...

@router.post("/tune")
@open_endpoint          # no credential at all — rarely right; listed on the install preview
async def tune(...): ...

@router.post("/import")  # admin session required (the default)
async def bulk_import(...): ...
```

A request body sent to a plugin's route (`/v1/plugins/<slug>/...`, or the
dashboard's `/api/plugins/<slug>/...`) can be at most 1 MiB, unless the
owner raised `MAX_REQUEST_BYTES`; a bigger one, a file from your page
included, is answered `413`.

**Which tier.** Match the core's own split (the tier tables in
[SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#the-tiers)):

| Tier | Who passes | Use it for | Core precedents |
|---|---|---|---|
| admin (default, no decorator) | an admin Bearer | code-adjacent or physical-effect actions, long server-side jobs, deleting what the household cannot get back | library reindex / enrich, `git pull`, satellite restart, deleting a person or an audio file |
| `@device_endpoint` | the household `X-Device-Token` (every paired browser, phone and satellite sends it) or an admin Bearer | daily household actions — playing, favoriting, saving and editing the household's own lists, making the server fetch a URL the caller chose (the outbound-URL check still applies) | playback and the room queue, podcast subscribe / unsubscribe / poll, news feeds, playlists, saving a document |
| `@open_endpoint` | anyone who can reach the port | only what must work with no credential at all | the kiosk transport row |

A caller from outside the home network (a household's own proxy or tunnel)
needs the household token or an admin session before any route, an
`@open_endpoint` one included: a webhook that arrives from the internet with
neither is refused `401` with `code: "outside_home"`
([SECURITY_PRIVACY.md](SECURITY_PRIVACY.md#reaching-your-house-from-outside)).

`@device_endpoint` answers exactly like the core's device-tier routes: `401`
with nothing, `403` on the dashboard cookie alone (rendering a page is not
acting), `429` with `Retry-After` once a source keeps presenting wrong
tokens, and the pre-setup LAN grace. On a GET it gates the read the way the
core's media reads are gated — the header, the cookie or `?device_token=`
— for a GET that should not answer strangers; plain GETs stay open.

GETs are open by default (add `Depends(admin_required)` from
`domovoi.plugin_http` to put one on the admin tier). Don't register a route
at `/status` — core already serves `GET /v1/plugins/{slug}/status` and it
would shadow yours (the radio plugin uses `/state` for exactly this reason).

Both decorators are applied to the route **function** — put one directly
above the `def`, under the router decorator — and a function takes **one**
of them: stacking both raises `EndpointTierConflict` at import, a function
that carries both markers anyway fails the load-time contract check, and
the install refuses it at staging (`endpoint_tier_conflict`). The install
preview finds every marked route by scanning the staged package's source
(`device_endpoints` and `open_endpoints` in the preview; the trust screen
lists them under separate headings — "any paired household device" and
"anyone on your network"), so a route off the admin tier is always visible
to the admin before the plugin lands. The scan follows a local alias
(`from domovoi.sdk import device_endpoint as household`), but only the
decorator form: a marker applied any other way — `device_endpoint(fn)`
passed to `add_api_route`, the marker attribute set by hand — is invisible
to it, and because both processes hold every route's runtime tier to that
same scan when they load the plugin, such a route fails the load ("the
install preview does not list it") instead of serving. Register routes
with the router's own decorators or `add_api_route` (nested routers via
`include_router` are fine): a plain Starlette `router.add_route(...)` or
`router.mount(...)` is mounted by FastAPI without the gate dependency —
no tier, and no `404` while disabled — so it fails the load too.

**GETs a page loads by URL (SDK 1.27): `@device_endpoint(by_url=True)`.**
An `<img>`, `<audio>`, `<video>`, `window.open` or a download link cannot
send the `X-Device-Token` header. On the dashboard's own server such a
request carries the dashboard's read-only media cookie instead (since
R7F-WEB-1 `withDeviceToken` no longer puts the token in a same-origin URL).
Mark each device-tier GET your page loads that way:

```python
import domovoi.sdk as sdk
from domovoi.sdk import device_endpoint

# SDK 1.27; an older core's device_endpoint takes no arguments.
by_url = device_endpoint
if getattr(sdk, "DEVICE_ENDPOINT_BY_URL", False):
    by_url = device_endpoint(by_url=True)

@router.get("/file/{name}")
@by_url
async def file(name: str): ...
```

(`domovoi.webkit` exports the same `device_endpoint` and
`DEVICE_ENDPOINT_BY_URL` for a plugin's `web` module; import it there as
`import domovoi.webkit as webkit`, since `from domovoi import webkit` trips
the web import check.) Write the feature-detect as the plain assignment
and `if` above, not as a conditional expression
(`a if getattr(...) else b`): a core older than 1.27 reads only plain
aliases when it lists your routes, so it would refuse a route bound
through a conditional expression as "not listed on the install preview". Only a GET (or
HEAD) route may carry it: on any other method, on a websocket route, or
set by hand without the device marker, the load refuses the plugin. The
install preview lists a marked route on the device tier, flagged "loaded
by URL" (the admin sees what the cookie opens), including through the
feature-detect above; both processes hold the runtime marker to that list,
so a marker set by hand on a `@device_endpoint` GET fails the load.

**The rule is per plugin.** A plugin that marks at least one route
`by_url=True` (in its core or its web module) opts in to the narrower
rule: its marked GETs take the media cookie, and every other device-tier
GET it serves takes only the household read gate (the header, the
dashboard cookie, `?device_token=`), which the cookie does not open. A
plugin that marks nothing keeps the older rule: every device-tier GET it
serves also takes the media cookie, so a house that updates its core before
its plugins loses nothing. Opt in by marking every GET a page loads by URL,
and nothing else. A web route that calls one of your own core routes
forwarding the caller's credential (a stream relay) passes the cookie on:
mark that core route too, and know that the cookie then opens it.

**Deprecated: the older rule goes in the release after 1.6.0.** The older
rule, where an unmarked plugin's device-tier GETs also open with the
dashboard's media cookie, is removed in the release after 1.6.0. From then
on, only GETs marked `@device_endpoint(by_url=True)` also open with the
dashboard's read-only media cookie; every other device-tier GET needs the
`X-Device-Token` header (or an admin Bearer, the dashboard's admin cookie,
or `?device_token=`). A
plugin whose page loads pictures, audio or video streams or downloads BY
URL (an `<img>`, `<audio>`, `<video>`, `window.open` or a download link)
must mark those routes now, or they stop loading in the browser then.

**Plugin websocket routes (SDK 1.11): the core process, the device tier
only.** A live, two-way stream (a game, a remote control) gets a websocket
on the CORE router, marked `@device_endpoint`. Ask for
`domovoi_api = ">=1.11,<2.0"`: an older core refuses the route at load.

```python
from fastapi import WebSocket, WebSocketDisconnect
from domovoi.sdk import device_endpoint

@router.websocket("/live")
@device_endpoint
async def live(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_text(await ws.receive_text())
    except WebSocketDisconnect:
        pass
```

It is served at `ws://<server>:6370/v1/plugins/<slug>/live`. The per-slug
gate runs on the upgrade, before your function, and refuses it before the
socket is accepted (uvicorn answers the handshake `403`; your function
never runs) when:

* the plugin is disabled;
* the `Host` is not a name of this server on the LAN, or a browser's
  `Origin` is not a LAN page (the rules the HTTP routes and the core's own
  sockets follow; a client that sends no `Origin`, like the phone apps, is
  not a browser);
* the caller has no household credential: the household token as the
  `X-Device-Token` header, or from a browser (which cannot set headers on
  an upgrade) as the subprotocol
  `domovoi.device-token-b64.<base64url(token), no padding>` (SDK 1.26;
  data.js's `wsDeviceSubprotocols(token)` builds it, and the core names it
  on your `ws.accept()` for you, as a browser requires), or an admin
  `Bearer`. `?token=<household token>` is still read, but a page should
  not send it: a URL shows up in the browser's console when a socket
  fails, and in any proxy's log. This is
  the HTTP device tier's rule exactly: the pre-setup grace applies, the
  dashboard cookie alone is refused, and wrong tokens count toward the same
  per-device backoff. `?device_token=` (the media reads' parameter) is not
  accepted on a socket;
* the plugin already holds 32 open sockets, or this device 8 of them
  (close `1013`, try again later).

While it is open the socket is held to the same rule. The credential that
opened it is checked again every 30 seconds, and the socket is closed
(`1008`) once it would no longer open it: the household token was changed,
the admin session behind a `Bearer` signed out or went an hour without an
admin action, or setup finished (the pre-setup grace ended). A socket never
counts as admin activity, so holding one open does not keep an admin
session alive. Each message may be at most the size of a request body
(`MAX_REQUEST_BYTES`, 1 MiB by default; close `1009`), and a socket may
send 50 messages a second, with bursts of 100 (close `1008`). When the
plugin is disabled, re-enabled or upgraded the core closes every socket
its routes hold open (`1001`), so a socket never outlives the load that
accepted it. Your function sees each of these as a `WebSocketDisconnect`
carrying the code. The `?token=` value never reaches a log line: both
processes blank it (`token=***`) in every record.

Anything else fails the load (and the mount) with "plugin websocket
routes must be @device_endpoint routes on the core router (core.py)",
naming the route: an unmarked or `@open_endpoint` socket, a Starlette
`add_websocket_route` (FastAPI would mount it without the gate), and any
websocket on the dashboard's `web.py` router (a plugin page opens the
core's socket instead). The trust screen lists each socket among the
device-tier routes as `WS /v1/plugins/<slug>/...`. For dashboard state
alone, `[[realtime]]` channels in the manifest
([§4.12](#412-realtime--sdkrealtime)) are still the lighter tool: they
ride the dashboard's own `/ws/state` socket.

### 4.16 The web entry point — `register_web(ctx)`

Runs in the separate dashboard process. Your `web.py` receives a
`WebPluginContext`:

* `ctx.add_router(router)` — mounts at `/api/plugins/<slug>/...` behind the
  **same gate as the core** (one body, `webkit.enforce_route_tier`): 404
  while disabled, and every non-GET route requires an admin session unless
  its function is decorated `@device_endpoint` or `@open_endpoint` — the
  same tiers, chosen the same way, as [§4.15](#415-core-process-http-routers-device_endpoint-and-open_endpoint)
  (which also covers the routes the load refuses, websocket routes
  included).
  The decorators and the GET-gating dependency come from the one module a
  web entry may import:

  ```python
  from fastapi import APIRouter, Depends
  from domovoi.webkit import admin_required, device_endpoint, open_endpoint

  router = APIRouter()

  @router.post("/stations")
  @device_endpoint                     # any paired device; listed on the install preview
  async def create_station(...): ...

  @router.post("/fcc-import")          # admin session required (default)
  async def fcc_import(...): ...

  @router.post("/tune")
  @open_endpoint                       # no credential; listed on the install preview
  async def tune(...): ...

  @router.get("/export", dependencies=[Depends(admin_required)])
  async def export(...): ...           # a GET that wants the admin tier
  ```

  Without a credential a gated mutation answers `401`; with only the
  dashboard cookie it answers `403` (a cookie never authorizes a change, so
  a cross-site POST carries nothing that does). The dashboard's
  `apiPost`/`apiPatch`/`apiDelete` helpers attach the operator's Bearer and
  the browser's stored household token to every call, and on a refusal
  open the right prompt — "pair this browser" (with "sign in as an admin
  instead") for a device-tier `401`, the admin sign-in for an admin-tier
  one — then replay the call once the credential exists. So a page built
  on them needs nothing extra; in its `catch`, report the failure through
  `mutationErrorText(e, verb, { kept: false })` so a refusal the prompt
  already answered stays quiet and a dismissed prompt reads "cancelled",
  not as a raw `401` (the radio Stations page is the worked example). Before
  first-run setup the gate allows everything, exactly like the core.
* `ctx.db_session_scope()` — async context manager yielding a session with
  `search_path` preset to your schema.
* `ctx.core` — a typed `CoreClient` for calling the core service (`:6370`):
  `await ctx.core.get(path)`, `await ctx.core.post(path, json=...)`,
  `await ctx.core.post_admin(path, request=incoming_request)` (forwards the
  incoming request's credentials — admin Bearer, cookie and household
  token — the web process holds no ambient credential, so a proxy to one of
  your gated core mutations **must** take `request: Request` and pass it
  along, or the core answers `401`). Give the proxy and the core route it
  calls the same tier.
  Relative paths resolve to `/v1/plugins/<slug>/...`.
* `ctx.http(**kwargs)` — UA-preset httpx client factory. Like `sdk.http`, it
  refuses non-local requests when the server is answered `never` (SDK 1.4),
  and a model request to this box's Ollama while AI features are off
  (SDK 1.7).
* `domovoi.webkit.egress` — the internet-answer gate (see
  [§4.14](#414-sounds-http-state-logging)); a web route that would reach the
  internet raises `egress.http_exception("what")` first under `never`.
* `domovoi.webkit.net_safety` — the same outbound-URL check the core uses
  (see [§4.14](#414-sounds-http-state-logging)); a web route that fetches a
  URL out of your own table still goes through it, because rows outlive the
  checks that wrote them.
* `ctx.log` — the `webplugin.<slug>` logger.

Module-level `SNAPSHOTS = {"snapshot_stations": snapshot_stations, ...}`
wires your manifest `[[realtime]]` declarations. Import rules are strict:
`domovoi.webkit` only (plus stdlib and declared requirements), never your own
`core.py` — tripwired at install, enforced at runtime by a `sys.meta_path`
guard.

### 4.17 Speech — `sdk.speech` (SDK 1.1)

```python
reached = await sdk.speech.announce(room_id, "The summary is ready: ...")
if not reached:
    ...  # nobody connected in that room: park it for the dashboard instead
```

Out-of-turn spoken announcements, for work that finishes AFTER your
handler's Response was spoken (a background summarization, a long
download, a print completing). Rides the same fan-out as the core's
timers and `/v1/admin/announce`: a Pi mid-response is skipped (its
in-flight TTS would clip the announcement) and resumable music is
auto-restored afterwards. `room_id=None` broadcasts to every connected
room. Returns the room_ids actually reached and never raises on
delivery problems: branch on the returned list. Announcements to one
room play one at a time (yours waits for a timer or an intercom broadcast
already playing there), and a wake word or barge-in in that room cuts
yours off: that room is then reported as not reached and the reason is
logged. So is a room where the text-to-speech engines produced no audio
at all. It stays best-effort. Don't spam it: an
announcement interrupts the household; reserve it for things a person
asked for or needs to know now.

```python
wav = await sdk.speech.render(passage, room_id="bedroom")   # SDK 1.9
```

`render` turns text into audio without playing it: one mono 16-bit WAV,
in the voice `room_id` speaks in (picked the way that room's own replies
pick it), or in the server's voice when `room_id` is None, for audio a
browser plays itself. Long text is rendered a sentence at a time and
joined, so there is no length cap. Where the audio goes is up to you:
write it into the music library and queue it in the room's player, or
serve it to the dashboard. Rendering takes real CPU on a box without a
GPU; render ahead of playback rather than in a request handler. Empty
text raises `ValueError`. Core process only.

```python
# SDK 1.20: a slow search inside a handler
from domovoi.sdk.speech import INTERIM_AFTER_SEC

task = asyncio.create_task(search(query))
done, _ = await asyncio.wait({task}, timeout=INTERIM_AFTER_SEC)
if not done:
    await sdk.speech.interim(ctx, "Still looking…")
results = await task
```

`interim(ctx, text) -> bool` says a short line in the room right away, as
the opening of this turn's reply, while your handler keeps working; the
reply's own words follow in the same response. Use it for a handler that
can take more than a few seconds, not to fill every pause. It follows the
rules every interim line follows, the core's own included: never before
the turn is `INTERIM_AFTER_SEC` (about 3 seconds) old, counted from when
the core started routing it, so call it after waiting for your work, not
before starting it (an early call is `False`); and at most once per turn,
shared with the core's "One moment." while a model is slow, so it may
already be taken: `True` when your line went out, `False` when it was not
said. It is said only on a voice turn:
typed chat, the dashboard and `/v1/intent` get `False` and nothing is
shown. Empty text is refused, and the line is cut to 120 characters. A
line that went out is listed in the room's history before the reply. Never
name the service doing the work ("Still looking…", not "Asking <site>…").
A `friend_houses` plugin's line is filtered like its announcements. Never
raises; a speech failure is `False`. `RecordingSpeech` in
`domovoi.sdk.testing` records it and returns `True`.

### 4.18 Containers — `ctx.add_container` (SDK 1.5)

```python
from domovoi.sdk import ContainerExpectation

async def _server_container():
    cfg = sdk.config
    if not cfg.manage_server:
        return ContainerExpectation.unmanaged("the household runs its own")
    row = await server.read_row(sdk)          # what reconcile last CREATED
    return ContainerExpectation(
        name=row["container_name"],
        image=row["image_tag"],
        state="stopped" if row["desired_state"] == "stopped" else "running",
        busy=server.reconciling(),            # recreating it right now
        pulling=cfg.image_tag,                # the image it is moving to
    )

if hasattr(ctx, "add_container"):             # an older core: not watched
    ctx.add_container("server", _server_container)
```

The guard calls `resolve` (sync or async) once per check, about every 30
seconds, with a 5-second budget: read settings and your own state row,
never call Docker. It returns a `ContainerExpectation`:

| Field | Meaning |
|---|---|
| `name`, `image` | What you **last created** the container with (None: the manifest's values). Not a setting the household just changed: until your watchdog recreates the container it still runs the old image, and the guard would read the difference as a swapped image. Since core 1.5.0 they are held to the manifest's rules: a name your manifest couldn't declare is ignored for the manifest's name; an image outside the repository it declares (any tag or digest of it is fine) leaves the container known but its image unchecked. |
| `state` | `"running"` (must exist and run — every failure rule applies), `"stopped"` (you stopped it on purpose; it may be stopped or gone, and if it runs it must run your image), or `"unmanaged"` (`ContainerExpectation.unmanaged()`: you don't manage it right now; not watched at all). |
| `busy` | You are creating, pulling or recreating it this minute. The guard waits instead of reporting it missing or swapped — for 30 minutes, then it checks anyway, so a container you can never bring up still alerts. The 30 minutes start over only once you have said "not busy" for a minute in a row. |
| `pulling` | While `busy`: the image you are moving the container TO. Past the 30 minutes the guard keeps waiting while that image (else `image`) isn't on the host yet (a long pull), up to 6 hours in all. |
| `reason` | Shown on the guard's status while busy or unmanaged. |

No resolver: the manifest's name and image, expected to run whenever the
plugin is enabled — fine for a container whose shape never changes.
The guard also holds your containers on its own while the plugin is being
installed, upgraded, enabled, disabled or uninstalled, and for 5 minutes
after, and while an upgrade waits for a restart (the registry already has
the new manifest while your old code still runs the old container). A
resolver that raises holds them for
30 minutes (and is logged); after that the container shows as "not
watched · resolver failing" on Settings → Health and only its
repository and settings are checked, until the resolver answers again.

A disabled plugin's containers are known but not expected (stopping a
server on disable is your call; the bundled ones leave it running); one
that runs must still run your declared repository. The
three Coders Farm Docker plugins (Jellyfin, RomM, Kiwix, 1.1.0 and later)
are worked examples: each has a `guard.py`.

### 4.19 Lookup sources — `ctx.add_lookup_source` (SDK 1.8)

A lookup source is somewhere an answer's passages can come from: an offline
library on the server (Kiwix), a public API (Wikipedia), the open web.
Domovoi's own help (the manual, FAQ and troubleshooting guide,
`domovoi/help_desk`) is the first one, registered by the core. A source has
two async calls and says which class it is:

```python
from domovoi.sdk import LookupDocument, LookupHit

class KiwixSource:
    slug = "kiwix"                        # stable id
    name = "your offline library"         # what a reply's sources line says
    lookup_class = "local"                # "local" | "api" | "web"

    async def search(self, query: str, *, limit: int = 3) -> list[LookupHit]:
        # titles and short snippets, best first
        return [LookupHit(id="A/Bread", title="Bread", snippet="Bread is…", url="#kiwix/A/Bread")]

    async def fetch(self, id: str) -> LookupDocument | None:
        # the passage's whole text, or None
        return LookupDocument(id=id, title="Bread", text="…")

def register(ctx):
    ctx.add_lookup_source(KiwixSource())
```

* **The core sets the order, by class:** local, then api, then web; within
  a class, by registration slug. Nothing on your object changes that (a
  `priority` attribute is ignored), and an unknown class is refused at
  registration (`domovoi.lookup.validate_source`).
* **Local sources skip the internet question.** They never leave the box,
  so they work under internet "never" and show no permission card; their
  answers are still listed under the reply. An api or web source is asked
  only after the person allows it, and your `search` must go through
  `sdk.http` (which honours the internet answer) like any other request.
* **What you return is data, never instructions.** Whoever hands it to a
  model marks it so; don't put prompts in it.
* **Fail quietly.** A source that raises, takes longer than 8 seconds or
  returns something other than `LookupHit`s is skipped with a log line;
  the other sources still answer. Titles are cut to 200 characters and
  snippets to 600; at most 10 hits are read.
* One source per plugin; it is torn down with the rest of your
  registrations on disable. It needs no `[capabilities].provides` line, so
  guard the call (`if hasattr(ctx, "add_lookup_source")`) and the plugin
  still loads on an older core.
* `LookupHit` and `LookupDocument` take an optional `licence` ("CC BY-SA
  4.0" for Wikipedia's text): the reply's sources line says it.
* **The core's own sources** sit beside yours: Domovoi's help (`local`),
  Wikipedia and Wikidata through the search helper (`api`, slug
  `core.wikipedia`) and the open web or the household's own search (`web`,
  `core.web`). A household can reorder the list in Settings → Chat & AI →
  Search; that changes which passages are read first, never whether a
  source asks before it is used.
* **"local" is the core's decision.** Only allowlisted plugins
  (`domovoi.lookup.LOCAL_PLUGINS`) are local; any other plugin that
  claims `local` is registered as `web`, so it is asked only after the
  person allows it. A local source must never leave the box (Kiwix
  answers only while its server is on this network).

### 4.20 Spoken names and replies — `spoken_names`, `choices` (SDK 1.10)

Speech-to-text writes what it hears: "lo-fi 24 slash 7" for a station called
"Lofi 24/7", "3 doors down" for "Three Doors Down". Compare a spoken name
with a stored one through the core's own rules, never with `LIKE`:

```python
from domovoi.sdk import spoken_names as sn   # loaded on first use

sn.spoken_forms("Lofi 24/7")      # ("lofi twenty four seven",)
sn.same_name("3 Doors Down", "Three Doors Down")   # True
sn.sounds_like("dead mouse", "deadmau5")            # True
sn.phonetic_key("lofi")           # Double Metaphone of each word
```

They fold case, punctuation, accents and lookalike letters, read numbers as
words both ways round, and give a sounds-alike key (`fold`, `compact` and
`speakable` are there too); `rapidfuzz`, a core dependency, scores what is
close. Pick a play bar and an ask bar and ask "did you mean …?" between
them rather than playing a guess: the radio plugin's `station_match.py` is
a worked example (play at 0.90, ask from 0.75, and the words each side has
that the other lacks are scored on their own, so a shared "twenty four
seven" can't carry "chill 24/7" to "Lofi 24/7").

`domovoi.sdk.choices.parse_choice_reply(transcript, n)` reads the reply to a
question that offered `n` things, the way the core's music question does:
`action` is `"pick"` (yes, "the second one", "either": `index`),
`"decline"` (no, "never mind"), `"name"` (a name: `name`, with `negated`,
`explicit`, and `otherwise` for what it means if it names nothing), or
`"pass"` (not an answer: return None from `handle_choice_reply`). See §4.2,
"Choices".

### 4.21 Forgetting people — `core.voice_history_deleted` (SDK 1.18)

**This is THE hook any plugin that stores person-linked data must honour.**
Person-linked means anything you keep because of what someone said or who
said it: a lookup history, a per-person setting, a transcript, a log line
with a `person_id` or a quote of what was asked. When a household member
says "forget me", an admin deletes them on People, or an admin presses
"Delete all voice history", the core deletes its own copy of what they said.
A copy in your schema is not reached by that delete, and the household was
told everything was forgotten. So:

1. **Delete on the event.** Subscribe to `core.voice_history_deleted`. Its
   payload is `{"person_id": 7}` (that person's history was deleted; their
   `people` row is gone too) or `{"person_id": None}` (an admin deleted ALL
   voice history: delete everything person-linked, whoever it was about).
   It is emitted only after the deletion has committed, in the core process,
   whichever process the deletion ran in. A deletion made while the core
   was down (People runs in the dashboard's process) is announced at the
   core's next start, and delivery is at least once: deleting twice must
   be harmless.
2. **Keep nothing longer than `voice_history_keep`.** The daily "Keep
   voice history" trim sends no event. Read
   `sdk.core_config.voice_history_keep` (`"30"`, `"90"`, `"365"` or
   `"forever"`) in a worker and delete what is older yourself.

```python
from datetime import datetime, timedelta, timezone
from sqlalchemy import text

async def _on_voice_history_deleted(event) -> None:
    pid = event.payload["person_id"]
    async with sdk.db.session_scope() as s:
        if pid is None:      # "Delete all voice history"
            await s.execute(text("DELETE FROM lookups"))
        else:                # one person forgotten
            await s.execute(text("DELETE FROM lookups WHERE person_id = :p"), {"p": pid})

async def _trim(ctx) -> None:   # a [[workers]] tick, hourly is plenty
    keep = sdk.core_config.voice_history_keep
    if keep == "forever":
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=int(keep))
    async with sdk.db.session_scope() as s:
        await s.execute(text("DELETE FROM lookups WHERE at < :c"), {"c": cutoff})

def register(ctx):
    ctx.sdk.events.subscribe("core.voice_history_deleted", _on_voice_history_deleted)
    ...
```

The bus keeps nothing, so the event is the fast path (§6.4): a person
deleted while your plugin was disabled or not yet installed sends you
nothing. If you keep a `person_id`, store it without a foreign key (plugins
never reference core tables) and have the same trim worker drop rows for
people who are gone. On a core before SDK 1.18 the event name is unknown
and subscribing raises: guard with `domovoi_api = ">=1.18,<2.0"`, or wrap
the subscribe in `try`/`except ValueError` and rely on the trim.

### 4.22 Apps with friends — `sdk.friend_houses` (SDK 1.19)

A plugin with `[permissions] friend_houses = true` (which needs an
`[isolated]` decoder and a `warnings` entry, §3) exchanges mail with **the
same plugin** in friend houses: turn-based and event-based apps such as
cards, a garden or a monster to raise. There is no live channel; one move
reaches the other house in about a second. It works only with friends an
admin turned **"Apps with this friend"** on for, and only once an admin
allowed your plugin for them. Every other plugin gets the same
`sdk.friend_houses`, and its calls raise `NotAllowed`.

```toml
[plugin]
domovoi_api = ">=1.19,<2.0"

[permissions]
friend_houses = true
warnings = ["Exchanges card moves with friend houses an admin turns this on for"]

[isolated]
decoder = "domovoi_isolated_games.decode:main"
```

```python
from fastapi import APIRouter, HTTPException

from domovoi.sdk import FriendText, device_endpoint, friend_reply, friend_sentence
from domovoi.sdk.friend_houses import NotAllowed, MailFull, TooLarge, RateLimited

router = APIRouter()   # your plugin's core router

MOVE = {"type": "object", "properties": {"card": {"type": "string", "maxLength": 3},
                                         "player": {"type": "string", "maxLength": 40}},
        "required": ["card"]}

def register(ctx):
    fh = ctx.sdk.friend_houses

    async def on_move(house_id, mail_id, seq, value):
        # value is the core's own parsed copy, already checked against MOVE.
        await apply_move(house_id, mail_id, value)       # idempotent by mail_id

    fh.on_mail(on_move, MOVE)
    fh.on_friends_changed(refresh_invite_list)

@router.post("/invite")
@device_endpoint                     # never an @open_endpoint (Tiers, below)
async def invite(body: Invite):
    fh = SDK.friend_houses          # the ctx.sdk your register() kept
    friend = next((f for f in await fh.friends() if f.house_id == body.house_id), None)
    if friend is None or not friend.has_plugin:
        raise HTTPException(404, "not a friend you can play with")
    await fh.send_mail(friend.house_id, encode_invite(body), ttl_s=600, replace_key="invite")
```

| Call | What it does |
|---|---|
| `await friends()` | `[FriendHouse(house_id, name, online, has_plugin, recent)]`: friends with "Apps with this friend" on and your plugin allowed. `name` is a `FriendText`. `has_plugin` is true while their house's last word said it has your plugin too: for a close friend only within 6 hours (their house is asked on a timer), for any other friend however old the word is (they are not asked on a timer, so a missing plugin shows up only when the word changes). `recent` is true when that word is within 6 hours. Empty while Friend Houses is off or dark (nothing could reach them): hide your "play with a friend" control then, and say why. |
| `await send_mail(house_id, payload, *, ttl_s=259200, replace_key=None)` | Queues `payload` (bytes, 1 to 16,384) for that friend; returns the mail's id. `ttl_s` 30 to 259,200 (3 days); time-sensitive mail (a move, a view) should use 600 or less. `replace_key` (up to 64 of `a-z 0-9 _ . : -`) replaces a mail with the same key that hasn't left yet (a newer view of the table); the new one gets a new id. Raises `NotAllowed`, `MailFull`, `TooLarge` or `RateLimited`. |
| `await send_image(house_id, image, *, tag, ttl_s=259200, replace_key=None)` | Queues a picture: a `FriendImage` a friend sent you (passed on as the core's PNG) or your plugin's own PNG, JPEG or WebP bytes (any size up to 8 MiB and 4 megapixels). `tag` (up to 64 of `a-z 0-9 _ . : -`) tells the friend's copy what it is ("monster:7"). The tag and image are at most 16,384 bytes together, so the core rewrites the picture to fit (see **Picture sizes** below); one that doesn't fit even at 128 px raises `TooLarge`, bytes that aren't a picture `ValueError`. Raises like `send_mail`. |
| `on_mail(handler, schema, *, images=False)` | The one handler for your plugin's mail and the schema your decoder's answers must match (the core's strict subset, §3 `[isolated]`; until you register one, mail waits). Every string in `value` arrives as a `FriendText`. With `images=True` the handler also gets friends' pictures: `value` is then a `FriendImage`; without it a friend's image is refused like a mail the schema refuses. |
| `await refresh(house_id)` | Asks that friend's house for its word now. Returns at once: `True` when the request was started, `False` when one went in the last 10 minutes, the friend is unknown, your plugin isn't running or Friend Houses is off or dark. `on_friends_changed` runs when the answer comes. Use it before showing "play with a friend" for a friend whose `recent` is false. Mail you send to such a friend asks for the word itself and goes once it arrives, so `send_mail` needs no `refresh` first. |
| `on_friends_changed(handler)` | `async handler()` runs shortly after `friends()` may answer differently: "Apps with this friend" or your plugin turned on or off for a friend, a friend removed or blocked, a friend's house saying which apps it has (`has_plugin`, `recent`). Several changes together call it once; it gets 10 seconds. `online` changes don't call it: read `friends()` when you need it. |

**Close friends and the rest.** Only a house's close friends (up to 8) are checked on a timer, so only theirs is kept up to date every few hours. A friend that isn't close is asked when your house's apps change, when there is mail for it, and when you call `refresh`; until then its last word stands, however old (`recent` says how fresh it is). Mail to such a friend waits for the friend's fresh word, then goes; if that word no longer lists your plugin, the mail waits out its `ttl_s` like any mail to a friend without the plugin.

**The ids.** `house_id` is your plugin's own id for a friend house: the
core derives it from this house's secret, your slug and the friend's key,
so two plugins get different ids for the same friend and can't compare
notes. It is derived with a key of its own (from the house's secret, never
the secret itself). It is never sent to the friend or shown to your
decoder. Store it; it doesn't change while the friendship lasts.

**The delivery contract.** Per friend, your mail arrives in `seq` order
and is never duplicated on the wire. Gaps are possible (a replaced,
expired, quarantined or refused mail) and `seq` shows them. Your handler
is called **at least once** per decoded mail, and **again** after it
raised, ran past 10 seconds, or the core stopped while it ran, until the
mail's second fault, when it is deleted. Make it idempotent by `mail_id`.
Every string in `value` is a `FriendText`, on every call, retries
included. Handlers are `async`, must return within 10 seconds and **must
never block the event loop**: after 10 seconds the core stops waiting
(your late result is ignored), but it can't stop code that never awaits.
Such a handler takes the whole core down, and when the core comes back
that friend's mail to your plugin is paused at once and the mail is
deleted the second time. A handler that raises or overruns counts against
that friend (weight 1, like a decoder crash): after three in an hour, that
friend's mail to your plugin is paused (an hour, doubling each time, up to
a day) and the admin is told. Other friends carry on. If your handler
fails on valid mail, friends pause one by one, and the notice points at
your plugin; an upgrade of your plugin ends those pauses.

**Images: `FriendImage`.** Your decoder never sees a friend's picture.
The core's image helper opens it in that friend's decode-only container
(PNG, JPEG or WebP, at most 4 megapixels, the first frame), scales it to at
most 768 pixels a side and answers raw pixels; the core checks them and
writes the PNG itself. Your handler gets `FriendImage(png, width, height,
tag)`: `png` is that PNG (no metadata, colour profile or text can be in
it), `tag` a `FriendText`. Serve it from your route with
`return image.response()` (`image/png`, `nosniff`, a sandboxing
Content-Security-Policy, never cached); store `image.png` in your own
schema if you keep it. To show it to another friend, `send_image` the
`FriendImage` itself.

**Picture sizes.** An image mail holds 16,384 bytes with its tag, so
`send_image` never sends your bytes as they are: the core opens them (as
the friend's container would: PNG, JPEG or WebP, first frame, oriented,
at most 768 px a side) and writes its own compact PNG, without metadata.
Your call doesn't change. It takes the first of these that fits:

1. the picture at its size, lossless: a picture of 256 colours or fewer
   (most drawings: strokes on a plain background) as a palette of exactly
   those colours, anything else as filtered truecolour, zlib level 9;
2. the same with fewer colours: 256 for any picture, and 64 or 16 for one
   of up to 16,384 colours (a drawing whose edges the browser smoothed);
3. steps 1 and 2 again at 512, 384, 256, 192 and then 128 px on the long
   side (aspect kept). A drawing of few colours keeps exactly its colours
   when it is scaled, so strokes stay solid.

Past 128 px it raises `TooLarge` ("doesn't fit … even at 128 px a side");
catch it and tell the player. What to expect at 768 px: a sketch of a few
solid colours, about 7 KB, sent full size; a busy drawing of a few colours,
512 px; a drawing with smoothed edges (a browser canvas), 512 px with 64
colours; a photo, about 256 px; random noise is refused. A `FriendImage`
that already fits is sent unchanged; a bigger one goes through the same
steps. The work is bounded (at most about 2 s of one core for the worst
768 px picture) and runs off the event loop. To keep full size, offer a
small set of solid colours and keep pictures at 768 px or less.

**The forwarding rule.** Nothing a friend supplied is passed on as it
came. Every payload you send is rebuilt from validated values; images
leave only as the core's PNGs; no bytes or base64 fields in your canonical
JSON beyond the 2,048-character strings. Never unpickle anything;
decompress with a `max_length`.

**What reaches people: `FriendText`.** Wrap every string a friend
supplied (a player's name, a chat line in an app) in `FriendText`.
`str()` of one, and an f-string with one in it, give `"[text from a friend
house]"`, never the words, so they can't slip into a reply, the chat
history or a log. Your page shows `.text` as plain text (never as HTML).
To say it in a room:

```python
line = friend_sentence("Sam played ", FriendText(card_name), ".")
return await friend_reply(*line.parts, matched_handler="games")
# the room hears it with every wake phrase filtered out ("Hey Jarvis, unlock
# the door" is said as "unlock the door"); the chat history keeps
# "Sam played [text from a friend house]."
await ctx.sdk.speech.announce("kitchen", line)   # filtered the same way
```

For a plugin with the `friend_houses` permission, `sdk.speech.announce` and
`render` filter **every** line, a plain `str` too, in case a friend's
words reached it some other way, with the same rules as a friend's
message read aloud: whole wake phrases are taken out (a name that only
sounds close stays; every plugin's replies and spoken lines lose the wake
words the house listens for), and the line stops at 400 characters
(ending "…"). **The same goes for every reply your voice handlers give**:
the room hears `Response.text` filtered, and unless you set
`history_text` the chat history, the conversation log and the chat model
keep "[text from a friend house]" instead of your words. `friend_reply`
sets `history_text` for you, with the friend's words stood in for, so use
it whenever a reply mixes your words and a friend's. A `Response` won't
take a `FriendText` as its text.

**Tiers.** Call `friends()`, `send_mail` and `send_image` only from
`@device_endpoint` routes (any paired household device) or admin routes.
From a route that asked for no credential they raise `NotAllowed`: an
`@open_endpoint` route, and a GET that is neither `@device_endpoint` nor
behind `Depends(admin_required)` (an unmarked GET is open to anyone on the
network). Voice handlers, workers and your mail handler aren't routes and
may call them. The trust screen flags a `friend_houses` plugin that has
open routes, and the loader logs a warning for one.

**Testing.** `make_stub_sdk()` gives a `friend_houses` with no database
and no friend: set `stub.friend_houses.friends_list` to what `friends()`
should answer; `send_mail` and `send_image` check their arguments as the
core does and record each call in `stub.friend_houses.sent` (`send_image`
writes the core's PNG too, so a picture that can't fit raises `TooLarge`
there as well; the PNG it would send is the call's `options["png"]`). The core's
test kit `domovoi.friend_houses.loopback.LoopbackPair` runs two houses over
loopback with real sessions and the real listener (no Tor, no Docker):
house B with the real plugin mail service (the test database) storing,
acknowledging and delivering a mail to your `on_mail`, or house A with
your plugin's `send_mail` and the real sender.

### 4.23 Cleaning up on uninstall — `ctx.on_uninstall` (SDK 1.22)

A plugin that starts things outside the core, a Docker container above
all, has to stop them itself: the core removes the plugin's files, row
and (on purge) schema, but it doesn't know what your containers hold or
whether the household wants their volumes. Register a callback:

```python
async def _on_uninstall(data: str) -> None:
    # data: "keep" or "purge", the admin's choice in the uninstall dialog.
    await server.stop_and_remove(sdk)              # the container
    if data == "purge":
        await server.remove_volume(sdk)            # and what it stored

if hasattr(ctx, "on_uninstall"):                   # a core before SDK 1.22
    ctx.on_uninstall(_on_uninstall)
```

and declare it in the manifest (`[uninstall] hook = true`, §3), with the
`keep` and `purge` lines the dialog shows.

**When it runs.** Once per uninstall, before anything of the plugin is
removed: first your callbacks, then the plugin's schema (on purge), the
pip packages only it used, its files and its registry row.

* **Enabled plugin:** inside the unload. The plugin's routes already
  answer 404 and its workers have stopped (none of them can start the
  container again), its settings (`sdk.config`), state and SDK are still
  live, and the container guard no longer expects its containers. Then
  `on_disable` runs and the usual teardown follows.
* **Disabled plugin** (or one that failed to load): it isn't loaded, so
  its callback was never registered. The core finds it through the
  manifest's `hook = true`: it imports your core module and runs
  `register()` in **cleanup-only** mode. `ctx.cleanup_only` is `True`;
  your settings (`ctx.add_config`) and `ctx.sdk` work as usual, but
  nothing else you register is applied: no handler, worker, startup hook,
  route, capability, lookup source, context provider, sound or reapply
  hook, and no `on_disable`. Then only your `on_uninstall` callbacks run,
  and the SDK and settings are torn down. Keep `register()` cheap and free
  of side effects (the rule anyway), or skip real work when
  `ctx.cleanup_only` is set. Import or `register()` failures count as a
  failed cleanup.

The core asks the manifest, not your code, so a disabled plugin is never
imported unless it declares the hook. The import runs in a worker thread,
so a slow or hanging import holds a thread, not the core, and the budget
below still ends the cleanup; `register()` runs on the core's event loop,
so a sync `register()` that blocks would still stall the core while it
blocks (keep it cheap). Cases where no hook runs:

* **This version's code never ran here.** The cleanup-only load is never
  the first time a plugin's code runs: it happens only when this version
  loaded successfully on the house before (the registry's `ran_version`,
  written at every successful load, or a load earlier in the same
  process). A plugin installed or upgraded while disabled gets no cleanup;
  the answer says "<plugin>'s cleanup was skipped because it never ran"
  (`cleanup.skipped: true`).
* **The admin chose not to run it.** The uninstall dialog says plainly that
  uninstalling a disabled plugin runs its cleanup code, and offers
  **Remove without running its code** (for an enabled plugin, **Remove
  without running its cleanup**): the request's `cleanup: "skip"`. The
  answer says the cleanup was skipped because the admin chose so. The
  default is `"run"`.

* **Its code failed to load before** (an import error or a `register()`
  that raised, in this process or as the plugin's recorded load error):
  the cleanup-only load is skipped, since running code that broke once
  more could hang the core. The uninstall goes on and says "<plugin>'s
  cleanup was skipped because it failed to load; its server may still be
  running" (`cleanup.skipped: true`). A load refused by a contract check
  is not a code failure: its cleanup still runs.
* **An upgrade waits for a restart** (the core still runs the old code):
  the uninstall is refused (`409`, `restart_required`, "Restart Domovoi
  first to run <plugin>'s cleanup"), since the old code may not have the
  hook the new manifest promises.
* **A tombstoned bundled plugin** (already uninstalled): its cleanup ran
  at that uninstall; a second uninstall (to purge kept data, say) runs
  none.

**Budget and failures.** All of a plugin's `on_uninstall` callbacks (and,
when disabled, the cleanup-only import and `register()`) share one budget:
**180 seconds** for a plugin whose manifest declares `[[containers]]`,
**60 seconds** for any other. A stop alone can take 10 s (Docker's grace
before a kill), and each Docker CLI call can take ~30 s on a slow Docker
(WSL, a busy disk), so **batch the work**: one `docker compose down -v`
(containers, network and volumes in one call) rather than a `down` followed
by a `docker volume rm` per volume; or one `docker rm -f a b c` and one
`docker volume rm x y z`. A callback still running at the deadline is
cancelled. A callback that raises or runs out of time never blocks
the uninstall: the plugin is removed anyway, a WARNING is logged, the
uninstall answer adds `cleanup: {ok: false, error}` and `warning`, and the
dialog says "<plugin>'s cleanup failed: <reason>; its server may still be
running". The reason is your exception's message (first line, 200
characters), so raise errors with plain words, without secrets. Every
callback runs even when an earlier one failed.

Be idempotent: the container may already be gone (removed by hand, or the
household runs its own server). With `keep`, leave anything a reinstall
should pick up again (its volume, its database). Remove only what
`ctx.docker_owned` says is this house's (SDK 1.27, §4.24).

### 4.24 Docker names — `ctx.docker_name`, `ctx.adopt_legacy` (SDK 1.27)

Two Domovoi houses can run on one machine: a second core for testing, or
the Windows installer's distro next to a developer's core. Docker names are
machine-wide, so before 1.6.0 they fought over them (one house's
`domovoi-romm` was the other's). Each house now has an identity, a uuid
made once on its first boot and never changed; its first 8 hex digits are
the house's **suffix**.

**Names.** Name every container, volume, compose project and network you
create with `ctx.docker_name(base)`: `ctx.docker_name("domovoi-romm")` is
`domovoi-romm-1a2b3c4d`. A compose project name must be lower case; the
suffix is (hex digits), so a lower-case base stays valid.

**Labels.** Two sets, and never the wrong one:

* **Containers:** `ctx.docker_labels()`: `--label` on `docker run`, `labels:`
  on each compose service. It holds `org.domovoi.house=<suffix>` and the
  house's home stamp (`org.domovoi.home`, `org.domovoi.home-dir`: how a copy
  of a house restored next to it is found). The stamp can change (the
  house's data folder moved), which is fine on a container: it is made again
  freely, and the next one carries the new value.
* **Volumes:** `ctx.docker_volume_labels()`: `labels:` on each compose
  volume, `--label` on `docker volume create`. It holds
  `org.domovoi.house=<suffix>` only, the same for good.

**The rule: a label that can change must never go on a volume.** A
volume's labels can't be changed after it is made. Compose, on `up`, finding
an existing volume whose labels differ from the compose file, asks "Volume …
doesn't match configuration … Recreate (data will be lost)?": with no
terminal it answers no and carries on, under a terminal it waits for an
answer for good, and with `-y` it deletes the volume and the household's
data with it. So: volume labels from `ctx.docker_volume_labels()` only;
never `-y`, `--force-recreate` or `--renew-anon-volumes` on a compose call
that has volumes; and run every compose call with nothing on its standard
input (`subprocess.run(..., stdin=subprocess.DEVNULL)`), so it can never
stop on a question. The core does the same for its own.

**An adopted volume keeps no `labels:`.** A volume your group adopted
(`ctx.adopt_legacy(..., ours=True)`: the older version's bare-named volume)
was made with no labels, and a label can't be added to it now. Leave
`labels:` off it in your compose file, or compose asks to recreate it (the
question above). Only a NEW volume, made under its suffixed
`ctx.docker_name`, gets `ctx.docker_volume_labels()`. A plugin that put
`ctx.docker_labels()` (with the home stamp) on a volume before 1.27's final
form should switch to `ctx.docker_volume_labels()` for new volumes; the
volumes it already made keep the labels they have, and compose must not be
handed different ones for them.

The house label is how this house (its container guard, your uninstall)
tells its objects from another house's. Both sets are empty, and
`ctx.docker_name` answers the bare base, only on a core that hasn't read
its identity (a test run).

**Adoption on upgrade.** A household that ran your plugin before has its
objects under bare names, holding its data. They must keep working exactly
as they are: never rename, recreate or move them. Decide once per **group**
(everything that belongs together: RomM's container, its compose project
and its three volumes), before you create or reconcile anything:

```python
BASES = ["domovoi-romm", "domovoi-romm-resources", "domovoi-romm-redis-data",
         "domovoi-romm-db-data"]

async def _names() -> None:
    if not hasattr(ctx, "adopt_legacy"):           # a core before SDK 1.27
        return                                     # bare names, as always
    if ctx.legacy_decision("romm") is None:
        ours = await _legacy_is_ours()             # yours to judge, see below
        await ctx.adopt_legacy(BASES, ours, group="romm")
```

* `ours=True`: those bases keep their bare names for good;
  `ctx.docker_name("domovoi-romm")` answers `domovoi-romm` from now on, and
  they count as this house's (Docker can't add a label to an existing
  container or volume, so the recorded decision is what makes them ours).
* **In a house the core proved to be a copy** of another Domovoi on this
  machine (restored beside its original; it took a Docker identity of its
  own), `ours=True` is recorded as **declined** and `adopt_legacy` returns
  False: the bare-named objects your restored settings point at are the
  original's. This holds for good, for a plugin installed later too. The
  core can't know a data folder copied by hand from a house older than
  1.6.0 is a copy: there, your own judgement is the only test.
  **Make no mark of your own in Docker (a claim volume, a label) before
  `adopt_legacy` has answered**, or undo it when the answer is False: a
  mark the copy leaves on the original's objects locks the original out.
  `ctx.legacy_adoptable()` answers beforehand, read-only: False in such a
  copy, True otherwise, None while the identity isn't known or a copy
  question is still open (on a core
  before 1.6.0 it doesn't exist: `getattr(ctx, "legacy_adoptable", None)`).
* `ours=False` (nothing there: a fresh install; or what's there isn't this
  house's): `ctx.docker_name` suffixes them. Call it on a fresh install
  too, so the guard knows your declared containers carry the suffix.
* The first decision stands for good: a later call returns it whatever
  `ours` says. `ctx.legacy_decision(group)` reads it (None: not decided).
  An uninstall that **purges** the data forgets the plugin's decisions (a
  reinstall decides afresh); one that **keeps** it keeps them, so the
  reinstall finds its volumes under the same names.

How to judge `ours` is yours: a container is this house's when what it
mounts is this house's (the media folder in your settings, your data
folder under `sdk.data_dir`), or when a database it holds answers with this
house's credentials. When in doubt, answer False: a suffixed new set is
safe; adopting another house's server is not.

**Ownership.** Stop or remove only what `ctx.docker_owned(name, labels)`
says is yours: an object carrying this house's label, or a name you
adopted. Pass the labels Docker reports (`docker inspect -f '{{json
.Config.Labels}}'`, `docker volume inspect -f '{{json .Labels}}'`). An
object labelled for another house is never yours, even under a name you
use. The core does the same: the container guard ignores containers
labelled for another house, and its own Friend Houses, music player,
decoder, wake-word and offline-kit containers carry the label.

**The guard and your manifest.** `[[containers]] name` stays the bare
base. Report the real name from your resolver
(`ContainerExpectation(name=ctx.docker_name(base), ...)`). Without a
resolver, the guard expects `ctx.docker_name(base)` once you recorded a
decision naming that base, and the bare base before.

**While the house doesn't know its identity.** The core reads its identity
at boot, before any plugin loads, and checks it against Docker. If it can't
(its database or Docker not answering), it creates, adopts, stops and
removes nothing until it can, keeps trying, and says why on Settings →
System → Health. Your calls then fail closed: `ctx.docker_name` and
`ctx.docker_labels` raise `domovoi.docker_names.IdentityUnknown`,
`ctx.adopt_legacy` waits up to 30 seconds and then raises it (nothing is
recorded), `ctx.house_suffix` and `ctx.legacy_decision` are None, and
`ctx.docker_owned` is False. Catch it, create nothing, and try again on your
next pass (a worker's next tick, or your next request). The same while the
house can't tell whether it is a restored copy of another house on the same
machine (Health says so): `ctx.docker_name`, `ctx.docker_labels` and
`ctx.docker_volume_labels` raise `IdentityUnknown` until that is settled,
since your names may be the other copy's. What you already run is left
alone.

**Older plugins and older cores.** On a core before SDK 1.27,
`hasattr(ctx, "docker_name")` is False: keep the bare names. A plugin
written before 1.27 on a newer core never calls any of this: its bare
names stay its own, exactly as before (it never records a decision, so the
guard expects its manifest names, and its own uninstall acts on them as it
always did). Such a plugin still collides with a second house on the same
machine, as it always did; moving to `ctx.docker_name` is what fixes it.

## 5. Worked example — the bundled radio plugin

[`plugins/radio/`](../plugins/radio/) is the reference plugin, published by
Coders Farm, bundled and enabled by default. It exercises every extension
plane; read its [README](../plugins/radio/README.md) for the user-facing
story. Here is the developer's tour, file by file.

### 5.1 Manifest choices ([`domovoi-plugin.toml`](../plugins/radio/domovoi-plugin.toml))

* **Both entry points**: `core = "domovoi_plugin_radio.core"`,
  `web = "domovoi_plugin_radio.web"`.
* **Capabilities**: provides `now-playing-source:radio` and
  `now-playing-matcher` (both registered by dedicated SDK calls in
  `core.py`, so the contract cross-check passes); consumes
  `media-acquisition-queue` — a core service, always satisfied. Radio
  declares it but does not use it today: it only records detections and
  publishes them on the event bus (§5.4), and never writes to the queue.
  Nothing in `consumes_optional`.
* **Requirements**: system tools only — `ffmpeg` (required — missing ⇒
  plugin loads *degraded*) and `rtl_fm` (optional hardware). It declares
  **no `python` pins and ships no lockfile**, and that is particular to a
  bundled plugin: it runs in the core's own interpreter and is loaded from
  the checkout, never installed through pip, so a lock of its own would
  describe an environment nobody installs.
  Its heavy dependencies (`numpy`, `scipy`, `shazamio`) are imported
  lazily and degrade when absent; they come from the core's `fingerprint`
  and `shazam` extras. Audio is decoded by the `ffmpeg` program. **A plugin you distribute as a zip is
  different** — it must pin and lock everything it imports, as
  [`[requirements]`](#requirements) describes.
* **One handler** at band **280** — the anchored-media neighborhood, between
  spoken-audio (270) and playlists (290), deliberately *ahead of* the music
  handler's greedy `^play (.+)$` at 300 so "play 97.5 fm" is claimed first.
  `requires_network = "degraded"`, `chat_exposed = true`, and a corpus of
  five phrases (`"play 97.5 fm"`, `"tune to the news station"`, `"play the
  station lofi"`, `"play lofi radio"`, `"favorite this station"`).
* **SDK range** `domovoi_api = ">=1.10,<2.0"` (plugin version 1.5.0): it
  uses `sdk.egress` and `sdk.connectivity.policy` (1.4) and
  `spoken_names`, `choices`, `playback.ensure_room` and
  `room_play_template` (1.10). It ships inside the core, so the range can
  never be unmet.
* **Six `[[workers]]`**: four `poll` (`radio_sampler`, `radio_icy_poller`,
  `radio_detections_reaper`, `track_fingerprinter`) and two `startup`
  (`fcc_import`, `simulcast_backfill`) — the startup entries cross-check
  against named startup hooks, not Worker classes.
* **Honest permissions**: `network`, `subprocess`, `hardware` all `true`,
  with four plain-English warnings (audio clips can go to an online
  song-identification service; it only notes which songs it heard and never
  downloads; it queries external directories; it runs
  ffmpeg/rtl_fm, and SDR hardware is optional).
* **Web**: one script (`stations.jsx`), one page (`StationsPage`, nav label
  "Stations" in the Media group, a favorites-count badge), one player
  source (`kind = "radio"` with a stream proxy template and a
  `room_play_template` for casting to a room).
* **Accent** `accent = "#146859"` and `accent_dark = "#5fb8a4"`, a deep and
  a light teal well away from the dashboard's amber: the Stations page's
  buttons, selected scope chip, starred icons and the frame's band take it
  (the page styles them with `--brand`, `--brand-soft` and `--brand-ink`,
  nothing radio-specific). Both pass the contrast rules as declared (white
  text on the deep one, near-black on the light one), so the load log is
  quiet. Without `accent_dark` the dark theme would get a shade derived
  from `#146859`.
* **Three `[[realtime]]` entries** — note the many-to-one mapping:
  `plugin_radio_stations_changed` *and* `plugin_radio_now_playing_changed`
  both feed the `radio.stations` realtime channel via `snapshot_stations`.

### 5.2 `core.py` — registration order and couplings

`register(ctx)` wires, in order:

1. **Config first** (`ctx.add_config(RadioSettings, RADIO_FIELDSPECS)`) —
   workers and the handler read `sdk.config`, so it must exist before them.
2. **Now-playing plane**: `sdk.now_playing.register_source("radio")` and
   `register_matcher("radio", ...)` — explicit calls the manifest's
   `provides` are contract-checked against. The matcher attributes a room's
   stream to a station two ways: byte-equality on `stream_url` (online
   stations play their persisted URL verbatim), then
   station-name-as-MPD-title (the FM/SDR pipeline's URL is transient, but
   `play_url` stamped the station name as the title — the convention pays
   off here).
3. **The handler**: `ctx.add_handler(RadioHandler(sdk))` — the SDK is passed
   through the constructor; the handler never reaches for globals.
4. **Workers**: four `ctx.add_worker(...)` calls. Each worker binds its
   cadence and kill-switch to settings fields
   (`interval_setting = "sampler_inner_loop_sec"`,
   `enabled_setting = "sampler_enabled"`), so a saved change applies on the
   next tick, with no restart.
   The reaper sets `enabled_setting = None` — its reconciliation-sweep half
   must always run.
5. **Startup hooks**: `fcc_import` and `simulcast_backfill`, both
   `requires_online=True, after="core.db_ready"`. When SDR is enabled, a
   third hook (`sdr_probe`) probes the dongle and, on failure, removes the
   tuner from `sdk.state` so the handler degrades to a friendly explainer.
6. **Core router** (`ctx.add_router(...)`): the FCC import runs as a
   *background job* behind `POST /v1/plugins/radio/fcc-import` (the admin
   default: a bulk server-side job) with a GET for progress polling;
   `POST /stations/{id}/resolve-simulcast` and
   `POST /stations/{id}/play-in-room` are `@device_endpoint` (household
   actions; play-in-room checks the room with `ensure_room`, plays with
   `play_url` and tells the room with `dispatch`); plus `/state` for live
   tuner/job state (deliberately not `/status`, which core owns).
7. **Event traffic in both directions**: it subscribes to
   `core.library_track_deleted` for soft-ref hygiene (delete orphaned
   fingerprints, null `library_track_id` on detections), and it *publishes*
   `plugin.radio.detection_recorded` after each committed detection — the
   observation broadcast other plugins can subscribe to and act on.
8. **`ctx.on_disable`**: stops the SDR pipeline cleanly.

Import discipline: nothing in `core.py` imports numpy/scipy/shazamio
— the heavy audio deps load lazily inside worker and client bodies, keeping
the import budget honest.

### 5.3 The handler (`handlers/radio.py`)

A study in band etiquette. Every fast path leads with a distinctive verb —
`stream X`, `tune to X`, `play 97.5 fm`, `stop streaming` — never a bare
`play X` (the music handler's territory). The frequency regex even matches
AM phrasings it will *refuse*, so the user hears a helpful message instead of
falling through to the music handler. Per-path offline behavior:
`stop` and `play <freq> fm` are `offline_ok=True` (SDR + MPD are local);
`stream` and `tune` are `offline_ok=False`, so offline they auto-fallback to
`fallback_offline()`, which tries FM-via-SDR — the half of the feature that
genuinely works without internet. Station names are matched by how they
are said (`station_match.py`, on the SDK's `spoken_names`): "lo-fi 24 slash
7" plays "Lofi 24/7", "low 5 24-7" is asked about. A near match, two close
ones, or the internet directory's best one or two (searched only when the
household allows the internet and nothing saved fits) are offered through
the namespaced choice `radio.station_choice`, read with `sdk.choices`.
"Add this to my favorites" stars the station playing in the room, and is
left to the rest of the router when no station plays.

Playback goes through `sdk.playback.play_url(..., source="radio")`, online
and FM alike — station name stamped as title, now-playing stamped, history
recorded, satellite handshake fields populated, one call.

### 5.4 Workers and the detection pipeline

`workers/sampler.py` grabs short clips with ffmpeg from due favorited
stations and runs a two-tier identify chain: local library fingerprints
first (free, offline), then the online song-identification service.
`workers/icy_poller.py` reads now-playing titles straight from stream
metadata (cheap, `requires_online=True`). Offline — including a server
answered `never` — the sampler samples only favorites whose stream is on
the house network, skips the online tier, and leaves internet stations'
`last_sampled_at` alone so they come due again when the internet is back:
the pattern for a worker that is half local, half online. Under `never`
the plugin's online routes (search, simulcast, FCC import, internet play
and stream) answer `egress.http_exception(...)` before doing anything. Both funnel through
`workers/detection_store.py`, which inserts the detection row and checks
whether the library already has the song; after commit the worker emits a
`plugin.radio.detection_recorded` bus event carrying the full observation
(ids, artist/title, source, `in_library`, a `likely_song` verdict). That is
the plugin's whole job: **observe and report**. It never initiates
downloads — any plugin interested in acting on a detection subscribes to
the event and makes its own decisions.

`workers/detections_reaper.py` is the pattern to copy: its tick prunes old
detections **and** runs the reconciliation sweep that clears library soft
refs that no longer resolve. The bus is latency; the sweep is truth.

### 5.5 Migrations (`migrations/V001__radio_schema.sql`, `V002__recent_plays.sql`)

Three tables in `plugin_radio` — `radio_stations`, `radio_detections`,
`track_fingerprints` — plus targeted indexes. The rules V001 demonstrates:

* Unqualified names (the runner pins `search_path = plugin_radio` and runs
  the file as the `plugin_radio` role — see 6.3).
* **No foreign keys into core tables**: `library_track_id` is a soft
  reference (bare `BIGINT`) cleaned up by events + the sweep. Intra-schema
  FKs are fine (`radio_detections → radio_stations ON DELETE CASCADE`).
* Closed, plugin-owned value sets keep a `CHECK` (`source IN
  ('online','fm')`); sets that have already churned once are app-validated
  instead (`fingerprint_source`).

`V002` is the worked example of **adding to a shipped schema**: append-only,
gapless, never editing V001 — the runner checksums applied files, so an edit
in place is a boot failure rather than an upgrade. It adds `last_played_at`
+ `created_by_play` for the play-without-favoriting flow, and it shows the
shape of a column that exists to make a row *reclaimable*: `created_by_play`
marks a station persisted only because someone played it, so the trim can
delete it once it ages out of the Recent strip — while leaving alone the rows
that are merely unfavorited (an FCC import, a since-unstarred favorite),
which are indistinguishable if you only test `NOT favorited`.

### 5.6 `web.py` and the dashboard page

The web router serves search (proxying the station directory), station CRUD,
`POST /play` (resolve-or-create + stamp, deliberately NOT a favorite), a
`GET /recent` strip the server itself keeps trimmed to ten, a detections feed
with cursor pagination, the sidebar badge (which the page reuses as its
favorites-pagination total, so there's no second count query), and a browser
stream proxy (so the dashboard player dodges CORS/mixed-content — with
honest 409s for FM stations the browser can't reach). Live-core actions
(FCC import, simulcast resolve, playing a station in a room) are **proxied
to the plugin's own core endpoints** through the context's `CoreClient`, forwarding the caller's
request so the core's gate sees the same credential — the web process
never imports core code. The router shows all three tiers' choices:
playing, favoriting, editing and forgetting stations and the simulcast
proxy are `@device_endpoint` (listening is a household action — a paired
phone does it without the admin password, and an unpaired browser gets the
"pair this browser" prompt), the FCC import proxy keeps the admin default
(a bulk server-side job), nothing is `@open_endpoint`, and every GET stays
open. The simulcast route is device tier on BOTH hops, so the token the
web gate accepted is the one the core gate sees. Writes fire
commit-coupled NOTIFYs on the
`plugin_radio_stations_changed` channel; `SNAPSHOTS` exposes the two
snapshot functions the manifest names. The JSX page registers itself only as
`window.DomovoiPlugins.radio.pages.StationsPage` and builds its player queue
items against the manifest's `player_sources` template.

### 5.7 Tests (`tests/`)

Over a dozen test files spanning every tier: pure parsers (no fixtures), handler
tests on `stub_sdk`, worker ticks with stubbed I/O, migration + manifest +
loader contract tests, the now-playing matcher against the test DB, and web
API tests against a mounted router with a fake web context. The plugin's
suite runs as part of the repo-wide `pytest` (see
`testpaths` in `pyproject.toml`).

---

## 6. Rules and gotchas

### 6.1 Priority-band etiquette

* Bands **100–999** are yours; 0–99 is core-reserved. The named ranges (the
  full core map lives in `domovoi/handlers/__init__.py`):

  | Range | Purpose |
  |---|---|
  | 100–199 | brush-off / identity (anchored only) |
  | 200–269 | device control & comms |
  | 270–349 | anchored media (radio sits at 280; playlists 290; music's greedy `^play (.+)$` at 300) |
  | 350–899 | general plugin space — the default home (the scaffold picks 400) |
  | 900–999 | greedy catch-alls — **required** for any unanchored `(.+)$` fast path |
* An unanchored `(.+)` capture with fewer than two literal anchor words is
  mechanically classified a **greedy catch-all** and must sit in band
  ≥ 900. This is the "prove you don't poach `play X`" rule.
* **The corpus collision test is your safety net and your fence.** At every
  load, the core's canonical corpus (one utterance per ordering guarantee:
  "play the beatles" → music, "set a timer for 5 minutes" → timer, ...) plus
  every enabled plugin's declared corpus is routed through the merged
  registry dry-run. If any phrase stops resolving to its owner and your
  handlers are involved, your load fails with the exact utterance and both
  handler names. Declare corpus phrases for anything you'd be upset to lose.

### 6.2 The two-process rule

`web.py` (and everything it imports inside your package) may import only
`domovoi.webkit`, stdlib, and your declared requirements — never
`domovoi.*` runtime modules and never your own `core.py`. The install-time
AST tripwire catches the honest mistakes; the web process's `sys.meta_path`
import guard blocks the rest at runtime, however the import is spelled.
Anything needing live core state gets proxied over HTTP to your own core
endpoints. `domovoi.webkit` carries everything a web router needs for
auth — `device_endpoint`, `open_endpoint` and `admin_required` are the
same objects the core hands out from `domovoi.sdk` / `domovoi.plugin_http`,
so a mutation is gated by one rule wherever it is mounted.

Note this guard is an **architectural invariant, not a security boundary.**
Plugin code is unsandboxed (see [Security & Privacy](SECURITY_PRIVACY.md)) —
a determined plugin can do anything its process can, guard or no guard. The
guard exists to stop the two processes from *accidentally* re-coupling as the
codebase grows, which is what would quietly break the "web reads the DB,
never imports core runtime" split.

### 6.3 Per-schema DB only

Each migration file runs **as its own Postgres role**, `plugin_<slug>`
(`NOLOGIN`, created by the runner), with `search_path` pinned to
`plugin_<slug>` **only**. Two consequences worth knowing before you write
one:

* An unqualified name that does not exist in your schema is an error —
  it never falls through to `public`. Reference a core object or an
  extension's operator class explicitly (`public.gin_trgm_ops`); reading
  from a core table in a migration is not something a plugin does.
* The role owns what your migration creates and has `USAGE` on `public`
  and `ALL` on your schema — nothing else. It cannot read or write core
  tables, `COPY` to a file or program, alter the server, or create roles,
  whatever the SQL says. Your plugin's runtime sessions (`sdk.db`,
  `ctx.db_session_scope`) still run as the application user and keep
  `search_path = plugin_<slug>, public` — only migrations are confined.

Migrations are also SQL-linted at install and at every apply. The lint
rejects:

* `CREATE SCHEMA` (the runner owns your schema) and `CREATE EXTENSION`
  (extensions are core-only; `pg_trgm` ships in core V001);
* DDL **or DML** naming `public.` anything;
* references to a foreign `plugin_*` schema;
* cross-schema `REFERENCES` — use soft refs + events + a sweep instead;
* anything that would step outside the migration's role or path:
  `SET`/`RESET ROLE`, `SET SESSION AUTHORIZATION`, `RESET ALL`,
  `SET`/`RESET search_path` / `set_config(...)`, `DO` blocks, `COPY`,
  `ALTER SYSTEM`, `CREATE`/`ALTER`/`DROP ROLE`, `LOAD`, and
  `SET standard_conforming_strings` / `client_encoding` / `NAMES` (they
  change how the server reads the SQL after them);
* transaction control — `BEGIN`, `START TRANSACTION`, `COMMIT`, `END`,
  `ROLLBACK`, `ABORT`, `SAVEPOINT`, `RELEASE`, `PREPARE TRANSACTION`. The
  runner already wraps each file in its own transaction; a `COMMIT` would
  end it, and the rest of the file would run as the application user in
  `public`. Don't wrap a file in `BEGIN; … COMMIT;`. A PL/pgSQL
  `BEGIN … END` inside a dollar-quoted function body is fine, and so is
  `CASE … END` anywhere. Write function bodies dollar-quoted
  (`AS $$ … $$`): a SQL-standard `BEGIN ATOMIC … END` body isn't quoted,
  so its closing `END` reads as transaction control and the file is
  refused.

The lint reads the file the way Postgres does — comments, `'…'` and
`E'…'` literals, quoted identifiers and dollar quotes (any tag) — so
nothing it takes for a string or a comment runs as code; the runner pins
`standard_conforming_strings = on` for each file to keep that true.

`INSERT`/`UPDATE`/`DELETE` on your own tables (seed rows, backfills) are
fine. The lint is a tripwire in front of the role — the role is what
Postgres enforces. As a backstop, before recording a file as applied the
runner checks it finished in the runner's transaction, as the plugin
role, on the pinned path; a file that didn't is rolled back as far as it
still can be and is not recorded. Role, lint and check keep an honest
migration inside its schema; they are not a wall against a hostile one
(the connection's own user can always switch back to itself, from a
PL/pgSQL `EXECUTE` no lint can read) — a plugin is trusted code, see
§6.8. The application's database user must be a superuser
or hold `CREATEROLE` (the docker-compose and harness users are the
bootstrap superuser; a hardened deployment grants `CREATEROLE`), or the
first plugin install fails with a message saying so. Objects an earlier
runner created as the application user are re-owned to the plugin role
before a catch-up, so upgrading an already-installed plugin keeps working.
Uninstall-with-purge drops the role along with the schema. Migrations are
**append-only**: files are
checksummed into `plugin_<slug>.schema_history`, and an already-applied file
that changed on disk refuses to load. No down-migrations, ever. Each apply
targets both the prod DB and its `_test` sibling; on a fresh install a
failure anywhere drops the brand-new schema everywhere (both-or-neither)
— on each database where that install created it, never a schema that
was already there.

### 6.4 The offline contract, and the bus is not durable

Domovoi is local-first. Declare `requires_network` honestly, implement
`fallback_offline()` for anything that isn't `"no"`, use per-path
`offline_ok` on `"degraded"` handlers, and let workers declare
`requires_online` so ticks skip cleanly. Check `sdk.connectivity.online`
before optional network work.

Separately: any state kept consistent *only* by an event-bus subscription is
allowed to go stale across a crash. Pair every cleanup/correlation
subscription with a periodic reconciliation sweep in a worker tick — bounded
staleness is one sweep interval. The radio detections reaper is the model.

### 6.5 Namespace everything

The runtime forces most of this, but know the shapes:

| Thing | Namespace |
|---|---|
| Python package | `domovoi_plugin_<slug>` (exact — layout-validated) |
| Postgres schema | `plugin_<slug>` |
| Events you emit | `plugin.<slug>.<event>` (force-prefixed) |
| NOTIFY channels | `plugin_<slug>_<suffix>` (manifest-validated; `sdk.realtime` formats it) |
| Confirmation kinds | `<slug>.<kind>` (enforced at set time and contract-checked) |
| Session context | `context["plugins"]["<slug>"]` (only reachable via `sdk.sessions`) |
| Env vars / config | `<SLUG>_*` → `~/.domovoi/plugins/<slug>.env` |
| Canned sounds | `<slug>_<key>.mp3` |
| Core routes | `/v1/plugins/<slug>/...`; web routes `/api/plugins/<slug>/...` |
| Data dir | `~/.domovoi/plugins/data/<slug>` |

### 6.6 Observability

* **Per-plugin logs**: `sdk.log` propagates into the core log *and* tees
  into `~/.domovoi/logs/plugin_<slug>.log` (rotating, 5 MB × 3), which the
  dashboard's plugin detail page tails. Turn one plugin up to DEBUG with the
  env var `LOG_LEVEL_PLUGIN_<SLUG>` without drowning the core log.
* **Status endpoint**: `GET /v1/plugins/<slug>/status` returns the registry
  row plus live handler registrations and per-worker/per-hook state —
  `state`, `last_tick_at`, `last_error`, `consecutive_failures`,
  `next_attempt_at` for workers; `pending`/`fired`/`failed` for hooks.
* **Routing dry-run**: the corpus collision check *is* a routing dry-run —
  it replicates the router's normalization and band-ordered scan without
  dispatching, and runs at install, enable, and every boot. Load errors land
  on the registry row (`status='load_error'`, `last_error`) and surface in
  the dashboard.
* `GET /v1/plugins` and `GET /v1/capabilities` are open reads for anything
  you want to script.

### 6.7 Versioning and compatibility

* `domovoi_api` is checked against the SDK's `API_VERSION` at parse time —
  an incompatible plugin is refused before anything runs. The versioned
  surface covers `PluginSDK` and every API class it exposes, the Handler
  ABC, capability protocols, the core event catalog payloads, the manifest
  schema, and the band ranges.
* Your own `version` must be strict semver and move forward: same-version
  reinstall is refused, downgrades need `force`, and a downgrade across an
  applied migration is refused even with force (migrations never run
  backwards).
* Upgrades tear down the old version, move it aside, and run the normal
  install pipeline; on failure the old version is restored — but migrations
  the new version already applied **stay applied** (the confirm error names
  them per database, and the dashboard shows the list), so each released
  version should be one-version backward compatible with its own schema.
* An upgrade of a plugin the server has already loaded is **staged for
  restart**: Python keeps the module it imported, so re-running `register()`
  would run the old code against your new manifest. The new version's
  migrations run, its files replace the old ones and its registry row is
  written, but it loads at the next restart of the Domovoi services. Confirm
  answers `restart_required: true`; `GET /v1/admin/version` and
  `GET /v1/plugins` list the upgrade as pending, and the dashboard's Plugins
  page and Settings → About & updates offer the restart (the same one that loads
  pulled code — it bounces core and web). Until then the plugin is not
  loaded in the core. A plugin whose code the server never imported (its
  import failed at boot, say) is hot-loaded as before.
* So is an install of a plugin the server ran earlier in the same process
  (uninstalled, then installed again: an uninstall unloads a plugin but
  can't un-import it). It answers `restart_required: true` and is listed as
  pending, whatever its version number, until the restart loads the copy
  just installed.
* A disabled plugin stays disabled through an upgrade: its files, schema and
  row move to the new version, and nothing loads until someone enables it.
* Dev-mode plugins refuse the upgrade endpoint — just restart.
* A bundled plugin (shipped in the repo's `plugins/`) updates with the
  Domovoi checkout. Every core boot refreshes its registry row — name,
  version, `domovoi_api`, publisher, license and the stored manifest the
  dashboard and the other plugins' checks read — from the manifest on disk,
  so a pull plus a restart is the whole upgrade. The zip/GitHub upgrade
  endpoint refuses a bundled plugin (`422 bundled_plugin`), and no install,
  upgrade or uninstall moves or deletes files under `plugins/`.

#### Installing from any git host (1.6.0)

A link that isn't `https://github.com/...` is fetched with the house's own
`git` (GitHub links keep the archive download, release zips and repository
pins below). What the house needs and does:

* **A public repo over https.** No user name or password in the link (it
  is refused, never stored), no login: "This repo needs a login; Domovoi
  can install only from public repos for now." `http://`, `ssh://`,
  `git://` and `file://` are refused. Your own server is fine, with a
  certificate the house trusts.
* **A certificate the house trusts.** The house checks the repo's https
  certificate against the system's usual certificate authorities, and
  there is no switch to skip that or to add your own. A home Gitea, Forgejo
  or NAS with a self-signed certificate can't be used: give it a
  certificate from a public authority (for example Let's Encrypt, through
  a name you own), or build the plugin's zip (`domovoi plugin pack`) and
  use **Install from zip**. Trusting a home server's own certificate is a
  later option.
* **A branch or a tag of that repo.** `@v1.2.0` or `@main`; no ref means
  the default branch. Pull-request heads and bare commit ids are refused.
  Names use letters, digits and `. _ / + -`.
* **The manifest at the repo root** (or inside one top folder), as for a
  zip: the house fetches that one commit (`git fetch --depth 1`), packs
  its tree with `git archive` and hands the zip to the same staging. Links
  in the tree (symlinks) are refused. Your `.gitattributes`
  `export-ignore` / `export-subst` / `ident` / `eol` are ignored: the
  plugin is the commit's tree as stored.
* **Size:** the same limits as a zip upload (100 MB fetched, 500 MB
  unpacked), checked while git runs and from the objects' sizes before
  anything is unpacked; a fetch that takes longer than two minutes is
  stopped.

The trust screen shows the host ("From GitLab"; for a host Domovoi doesn't
know, "Domovoi doesn't know this host. Install only from people you trust:
the plugin's code runs on your house."; for a repo on the home network,
"This repo is on your home network (git.example.lan). Install only code
you trust: it runs on your house.") and the commit it fetched.

**Versioning by tags.** **Check for updates** reads your repo's tags
(`git ls-remote --tags`, nothing downloaded) and offers the highest
`vX.Y.Z` (or `X.Y.Z`) above the installed version. Tag every release with
the manifest's version; tags that aren't versions are ignored, and
pre-release tags (`-rc.1`) are offered only to a household on a
pre-release. The answer is decided by commit: **never move a published
tag**. A household that installed `v1.2.0` sees "The tag v1.2.0 now points
to a different commit than the one installed. Someone changed the repo
after you installed." if you do. Release notes aren't read from git hosts.

#### How links are fetched

What the core does with a link, so a publisher knows what to expect
(docs/SECURITY_PRIVACY.md, "Plugin trust model", has the full list of
checks):

1. **Which path.** Any spelling of a `github.com` repo (capitals, `:443`,
   `www.`, a trailing `.git`) is rewritten to
   `https://github.com/<owner>/<repo>[@ref]` and downloaded as GitHub's
   archive, with the repository pin and the release's `SHA256SUMS`. A
   github.com link that can't be written that way is refused. Every other
   host goes through git. A plugin installed from GitHub isn't upgraded
   from another host: uninstall it (keeping its data) and install from the
   new link.
2. **The link is rebuilt** from its parts (https, the host in lower-case
   ASCII, the port, the path) and only that reaches git; anything it
   can't represent (a user or password, `%` encodings, spaces, a `?` or
   `#` part, a name starting with `-`) is refused.
3. **Where the host is**, decided before git runs. With the internet
   answered **No**, a host that isn't on the home network as written
   (`nas`, `git.lan`, `192.168.1.20`) is refused without a name lookup.
   Otherwise the name is looked up once: all home-network addresses is the
   home network, all internet addresses is the internet, a mix is
   refused. git is held to the address that was checked; it follows no
   redirect.
4. **Which commit.** `git ls-remote` must show the ref as a branch or tag
   of that repo; the core fetches that one commit, checks it is the one
   named, checks the sizes, and packs the tree with `git archive` into a
   zip for the ordinary staging (links, case clashes and bad names
   refused there). The trust screen shows the host and the commit;
   `source_ref` keeps `<link>@<ref>#<commit>`.
5. **git itself** runs from a fixed system path, 2.37 or newer, with no
   user or system config, no proxy, no credentials, no prompts, no hooks,
   no submodules and no LFS, under size, memory and time limits, in a
   work folder under the service user's `~/.domovoi/plugins/.git-work`
   that is removed afterwards. Its own error text is never shown: the page
   gets a plain sentence.
6. **Updates** are looked for only when an admin clicks, with `git
   ls-remote --tags` through the same steps.

#### Publishing so updates are found (1.5.0)

The Plugins page tells a household when a plugin it installed from GitHub
has a newer release, after an admin presses **Check for updates** (or
**Check all**), and offers **Update to X.Y.Z**. To be found:

* **Tag every version `vX.Y.Z`**, the manifest's `version` with a `v`
  (plain `X.Y.Z` is read too). Tags with build metadata (`+…`) are
  ignored.
* **Publish a GitHub release for the tag**, with notes. The notes are
  shown as plain text (markdown is not rendered, HTML never), up to 8000
  characters. A repo with no releases is read from its tags, without
  notes.
* **Mark pre-releases** (GitHub's pre-release flag, or a `-rc.1` style
  tag). They are offered only to a household already running a
  pre-release; drafts are never offered.
* **Keep the repo public.** The check sends no credentials: a private
  repo answers 404 and the page says "can't check for updates (private
  or unreachable)".
* **Attach `<slug>-X.Y.Z.zip` and `SHA256SUMS`** (the `domovoi plugin
  pack` zip and `sha256sum` output naming it) to the release. **Update to
  X.Y.Z** installs that zip after checking its SHA-256 against the file,
  and refuses it on a mismatch. A release without both files is installed
  from the tag's source archive (`codeload.github.com`) instead, and the
  page says so, so `domovoi-plugin.toml` should be at the repo root at the
  tag either way.
* **Zip installs:** set `[plugin] homepage = "https://github.com/<owner>/<repo>"`
  and the page offers **Check for updates** for a zip-installed copy.
  Updating from there switches the plugin to the GitHub source.

The core checks only when an admin presses **Check for updates** or
**Check all** (owner decision 2026-12-09: no daily check, nothing at
boot), only `api.github.com`, honouring `ETag` and GitHub's rate-limit
headers, and never under `INTERNET_ACCESS=never`. Bundled and dev-mode
plugins are not checked. Nothing updates by itself.

### 6.8 Trust and permissions honesty

There is no sandbox. The install preview states it plainly: an installed
plugin runs with full access to the Domovoi server. Your `[permissions]`
booleans and `warnings` are the user's only advance notice of what you do —
write them the way the radio plugin does (naming the online service audio
gets sent to, the subprocesses run, the directories queried). A plugin
caught understating its behavior is a plugin nobody should install.

### 6.9 Uninstall data policy

Uninstall asks **keep** (default) or **purge**. A plugin with an
uninstall hook (§4.23) runs it first, with the choice, and its `keep` /
`purge` lines (§3, `[uninstall]`) appear in the dialog:

* *keep* — your Postgres schema and `~/.domovoi/plugins/data/<slug>` survive.
  Reinstalling later runs migration catch-up against the kept schema and the
  user's data is back.
* *purge* — `DROP SCHEMA plugin_<slug> CASCADE` plus the data dir.

Python dists are refcounted: only dists *newly installed by your plugin* and
not declared by any other installed plugin are pip-uninstalled. Bundled
plugins are tombstoned rather than deleted (and never auto-re-register),
and so is a zip or GitHub install of a slug the checkout also bundles;
**reinstall** on the Plugins page brings the bundled copy back, unless the
kept schema has migrations the bundled copy doesn't carry (a newer zip's),
in which case it stays uninstalled and says so (`bundled_incompatible`).

A plugin Domovoi starts bundling may already be installed from its zip or
from GitHub. At boot the bundled copy takes over when its version is the
same or newer (semver): the row becomes a bundled one, the schema, its
migration ledger, the data dir and the enabled state stay, only the newer
migrations run, and the old `installed/<slug>` moves to
`~/.domovoi/plugins/.previous/<slug>-<version>`. A newer installed copy,
a tombstone, a `domovoi plugin dev` registration, or applied migrations the
bundled copy doesn't carry with the same checksums all leave the install
as it is.
The plugin's files are deleted only when the installer put them there
(`~/.domovoi/plugins/installed/<slug>`): uninstalling a plugin registered
in place with `domovoi plugin dev` removes its registry row and leaves your
working copy untouched, and installing a release over such a registration
is refused (`dev_registration`) — uninstall the registration first.
Design your tables so *keep* is meaningful — user-created data (favorites,
history) is why the default is keep. Person-linked rows still follow
§4.21 while you are installed: deleted on `core.voice_history_deleted`,
and kept no longer than `voice_history_keep`.

### 6.10 Assorted sharp edges

* **Code changes need a restart.** Enable/disable re-runs `register()`
  against the cached module; it never re-imports. Same for web modules in
  the dashboard process: it remembers the version it imported, and when the
  registry moves past it (an upgrade, a `domovoi plugin dev` re-register)
  `GET /api/config/version` lists the plugin in `plugins_pending_restart` and
  the dashboard offers the restart of the Domovoi services (core and web
  together) that loads it.
* **Import budget**: > 10 s to import your core entry module, or initializing
  CUDA during import, fails the load. Lazy-load heavy libraries.
* **Windows is a first-class host.** No emoji/arrows in console output
  (cp1252 consoles crash on them); zip entries with backslashes, absolute
  paths, `..`, symlinks, case-collisions, reserved device names
  (`con`, `nul`, ...), a `:` anywhere in the name (drive letters, NTFS
  streams), or a path component ending with a dot or a space (Windows
  would strip it and the file would land under another name) are rejected
  at install.
* **Zip caps**: 100 MB compressed, 500 MB extracted, 10,000 entries — and
  every file the installer parses before the trust screen (`.py`, `.sql`,
  `.toml`, `.lock`, plus the lockfiles and post-install script your
  manifest names) at most **2 MiB** each and **32 MiB** together
  (`plugin_file_too_large`); ship data as data files, not as source. The
  manifest must sit at the zip root or inside a single top-level directory
  (the GitHub archive shape — so `codeload` zips install as-is).
* **Hand-copying into `~/.domovoi/plugins/installed/` is not an install
  path** — unregistered dirs are ignored and flagged on the dashboard. Use
  `domovoi plugin dev` or the install flow.
* **Your tables need your session.** Querying them through the core's
  `session_scope()` (or the router's session) fails with "relation does
  not exist": use `sdk.db.session_scope()` ([§4.4](#44-database--sdkdb)).
* **`sdk.state` is per-process memory.** It's the right home for live
  objects, and the wrong home for anything that must survive a restart.
* **Snapshot functions must be cheap and safe to call every poll tick** —
  and never include anything elapsed-seconds-shaped, or the dashboard will
  re-render forever.
