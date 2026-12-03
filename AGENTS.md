# AGENTS.md

Guidance for AI coding agents working in this repository: any agent, from
any vendor. It is also the short version of the house rules for people.

Most coding agents read `AGENTS.md` on their own (Codex, Cursor, GitHub
Copilot's agent, Windsurf, Cline, Roo Code, Junie, Kiro, Zed, Continue,
Amp, opencode, Devin, Jules, Warp, among others). A few get it through a
small shim, and each shim only points here: `CLAUDE.md` and `GEMINI.md`
import this file, and `.aider.conf.yml` reads it into every chat. If your
tool reads none of these, point it here.

Rules go in this file, never in a tool-specific copy, so every agent works
from the same text. Don't add `.github/copilot-instructions.md`, `.rules`,
`.cursorrules` or similar: Zed uses the first of those it finds instead of
this file, and copies drift.

## What this repo is

**Domovoi** — the home computer system that just works (media, files, rooms,
voice and optional AI, all at home), published by Coders Farm
(github.com/coders-farm-official/domovoi). A domovoi is a Slavic household
guardian spirit, often taking the form of a cat; the cat mascot appears
throughout the UI. The system runs on the user's own hardware: a central
server, wake-word satellites in the rooms around the house (a Raspberry
Pi, a spare Windows or Linux PC, or a phone in the Android app's room
mode), a LAN web dashboard, and phone apps for Android and iPhone.

**Host platforms: Linux-first, Windows fully supported.** Linux is the
primary target for a dedicated always-on server; Windows stays first-class
because the household gaming PC is often the best GPU in the house. Neither
is a second-class citizen — when adding platform-touching code, make the
POSIX path work and keep the Windows path intact, guarded by
`sys.platform`. Whisper on CUDA is one supported configuration, not an
assumption: `whisper_device` is `cuda` or `cpu`, and the CUDA runtime
wheels live in their own `cuda` extra. See `docs/LINUX_HOST.md` and
`docs/CPU_HOST.md`.

| Path | What it is |
|---|---|
| `domovoi/` | Core service (FastAPI, port **6370**): STT → intent routing → handlers → TTS, WebSocket streaming for satellites, persistence, background workers, the plugin runtime. |
| `web/` | Management dashboard (separate FastAPI process, port **6369**): reads the same Postgres, proxies live-state actions to core admin endpoints, no-build Babel React frontend. |
| `satellite/` | Satellite client — wake word, VAD, barge-in, audio streaming. Runs on a Raspberry Pi (config in `~/.domovoi/`, systemd unit `domovoi-satellite.service`) and, as the same Python code, on a spare Windows or Linux PC as a room (Linux: `satellite/scripts/install-pc.sh` with `satellite/pc_install.py`; Windows: `DomovoiSatelliteSetup.exe`, runs in the signed-in account; see [docs/SPARE_DEVICE_SATELLITES.md](docs/SPARE_DEVICE_SATELLITES.md)). |
| `android/` | Kotlin/Compose app (`com.domovoi.app`) — dashboard parity + local player, and room mode (a phone or tablet as a room). Has its own app version. |
| `ios/` | Native Swift/SwiftUI app for iPhone and iPad; ships separately on the App Store. See `ios/README.md`. |
| `windows/` | The Windows host: one-click `DomovoiSetup.exe` that runs the Linux core in a private WSL2 distro, `DomovoiHost` (the service that keeps it running) and `DomovoiTray` (the tray icon), plus the Windows satellite installer (`windows/installer/`). See [docs/WINDOWS_HOST.md](docs/WINDOWS_HOST.md). |
| `plugins/` | Bundled plugins. `plugins/radio/` is the open-source radio-stations plugin from Coders Farm and the reference example for plugin development; `plugins/games/` (the Play hub) and `plugins/cards/` are the household games, also Coders Farm, MIT. |
| `docs/` | User and developer documentation. Start at [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); don't duplicate its content here. |

## Permanent conventions — non-negotiable for all changes

These are permanent repo rules, not transitional ones. Gate scripts and
reviews enforce them.

1. **Branding:** the ONLY product/bot/machine name is Domovoi. The
   following reserved token patterns must never appear literally in this
   repo (any case): `har[l]ey`, `ric[h]ard`, `orche[s]trator` — not in
   code, comments, docs, config, assets, or examples. Where prose needs
   to refer to the host machine, say "the Domovoi server".
2. **No media-provider brand names:** this repo must contain ZERO literal
   references to specific external media/download services or the tools
   that scrape them (patterns `yout[u]be`, `yt[-_]?d[l]p`, any case).
   Core uses generic vocabulary only: "media provider", "acquisition",
   "external source". Provider-specific functionality ships as
   separately-installed plugins that do not live in this repo.
   (The bracketed patterns above match the banned tokens without being
   them — reuse that trick in any in-repo gate script.)
3. **Ports:** web dashboard `6369`, core voice API `6370`. The token
   patterns `87[6]5` and `80[0]0` must never appear as service-default
   ports. Per-room MPD stays at control 6650+N / http-stream 8050+N.
   Postgres publishes host port 6432. Ollama 11434.
4. **Config dirs:** server-side `~/.domovoi/`; satellite `~/.domovoi/` on
   the Pi. Database `domovoi` (test DB `domovoi_test`).
5. **No local machine details:** the repo is public. No home-folder path
   with a real user name, no path into your workspace, worktree, temp
   folder or the maintainers' functional test harness (it lives outside
   the repo; a test that reads its files takes the folder from an
   environment variable, never a default path), no real home-network
   addresses, host names or Wi-Fi names. Examples use the user `alex`
   (`C:/Users/alex`, `/home/alex`, `%USERPROFILE%`) and the example
   network `192.168.1.0/24`: router `.1`, server `.20`, PC `.30`,
   satellites `.4x`. `domovoi/tests/test_repo_privacy.py` enforces it.

## Common commands

Run `pip install` and `pytest` from the **repo root** (where `pyproject.toml`
lives). Docker commands run from `domovoi/` (where the compose file lives).

```powershell
# One-shot dev bootstrap (Postgres + Flyway + core)
./domovoi/scripts/dev.sh             # bash / git-bash
./domovoi/scripts/dev.ps1            # PowerShell

# Manual equivalent
pip install -e ".[dev,real-clients]"
pip install -e ".[cuda]"                  # only on an NVIDIA host
pip install --no-deps -r requirements-no-deps.in   # faster-whisper: without its
                                          # declared deps (PyAV; the file says why)
cd domovoi
docker compose up -d postgres
docker compose run --rm flyway            # prod migrations
docker compose run --rm flyway-test       # test-DB migrations
cd ..
python -m domovoi.main               # core voice service on :6370
python -m web.backend.main           # web dashboard on :6369 (separate process)

# Web dashboard (separate process)
./web/scripts/dev.sh                 # bash
./web/scripts/dev.ps1                # PowerShell

# Tests (conftest forces USE_STUBS=true and refuses non-_test DB)
pytest
pytest domovoi/tests/test_router.py
pytest -n 4                          # parallel: one DB copy per worker; bash_harness tests deselected
scripts/dev/run-linux-harness.sh all # the bash harnesses, in a pinned Linux container (Docker)
scripts/dev/run-linux-harness.sh apply-update --case 'searxng_*'   # only some cases (--list names them)
# Failures are labelled NEW or known (domovoi/tests/known_failures.toml).
# Details: docs/CONTRIBUTING.md, "Running the tests".

# Plugin dev loop (console script from pyproject: domovoi = plugins_runtime CLI)
domovoi plugin new <slug>            # scaffold manifest + package + tests
domovoi plugin dev <path>            # register a plugin in place (dev mode)
domovoi plugin pack <path>           # validate + build the installable zip

# Web — regenerate OpenAPI spec after endpoint changes
python -m web.scripts.dump_openapi   # writes web/openapi.json
```

## Key invariants — break these and tests break

- **Local-first.** Every handler declares `requires_network: "no" | "degraded" | "yes"`.
  If not `"no"`, it must implement `fallback_offline()` — enforced by
  `domovoi/tests/test_registry.py`. The router consults `ctx.online`.
- **Intent logging is non-optional.** Every routed turn writes one
  `intents_log` row AND one `conversation_log` row, centrally in
  `router._persist_turn`.
- **The DB is migration-only.** Core migrations live in
  `domovoi/db/migrations/` (Flyway, append-only, V001 frozen once cut).
  Plugins own their migrations in their own Postgres schema — plugins never
  run DDL against core tables.
- **Tests must use the test DB.** `domovoi/tests/conftest.py` derives
  `<dbname>_test` from `DATABASE_URL` and refuses to run otherwise. Set
  `TEST_DATABASE_URL` (or `DATABASE_URL`) every time: with neither, the run
  stops, and a test database on port 6432, the port an installed Domovoi's
  live Postgres uses, needs `DOMOVOI_TEST_DB_ON_6432=1` as well
  (`domovoi/tests/db_guard.py`).
- **Tests never write the real `~/.domovoi`.** The repo-root `conftest.py`
  points `HOME`/`USERPROFILE` at a temp folder before anything imports
  domovoi, and fails the run, naming the paths, if the real folder changed
  (`domovoi/tests/home_isolation.py`). A test that needs a home uses `tmp_path`.
- **Stubs vs. real clients.** `USE_STUBS=true` (set by conftest) makes
  Whisper/Ollama/TTS deterministic fakes. Real clients install via extras.
- **MPD is lazy-provisioned per room** by `domovoi/mpd_provisioner.py`; the
  `mpd_rooms` table persists port/container assignments. Not in compose.
- **Handler ordering is correctness.** Fast-path priority is explicit
  (priority bands documented in `domovoi/handlers/__init__.py`); greedy
  catch-all patterns must stay in the last band or they silently poach
  other handlers' phrasings.
- **Windows host.** DLL preloading in `domovoi/bootstrap.py` must run before
  anything imports `ctranslate2`/`faster-whisper`. Don't reorder imports in
  `domovoi/main.py`. Keep `NullPool` in `domovoi/db/session.py`.

## Two Ollama models, not one

`OLLAMA_MODEL` (default `llama3.2:3b`) answers conversational Q&A.
`OLLAMA_TOOL_MODEL` (default `qwen2.5:14b`) routes tool-call dispatch.
Don't conflate them; change one at a time so a regression points at the
right knob.

## Agent sessions

Standing instructions from the repo owner for every agent session, local
or in the cloud; they override your tool's defaults.

- **Changes reach `main` only through pull requests** (owner decision
  2026-11-17). Work on your own branch; open one pull request per batch of
  related work, not one per small change, and turn on auto-merge
  (`gh pr create` then `gh pr merge --auto --merge`). Every pull request
  needs one approving review from a maintainer other than its author
  (owner decision 2026-11-29); auto-merge then merges it once both that
  review and the required `ci passed` check are in. A small,
  urgent fix may be its own pull request. A branch rule enforces this: a
  push straight to `main` is refused, with no bypass, releases included
  (the release workflow sends its one change to `main` as a pull request).
  docs/CONTRIBUTING.md,
  "Pull requests", has the steps.
- **CI runs on every pull request and every push to main.**
  `.github/workflows/ci.yml` (the pytest suite in shards, ruff, the web and
  docs checks, the bash harnesses, the Android app, the iPhone app's build,
  the Windows build) runs on GitHub's hosted runners, free for
  this public repo (2026-11-14). Don't put `[skip ci]` in commit messages.
  Main stays green: a pull request can't merge until its run passes.
  It fails on NEW test failures only; one listed in
  `domovoi/tests/known_failures.toml` is reported, not fatal.
  docs/CONTRIBUTING.md, "CI", says how to read and re-run a failure.
- **Signing secrets live only in the `release` environment.** Releases
  are signed and published by `.github/workflows/release.yml`, whose
  signing job runs in the GitHub environment `release`: the owner must
  approve each run, and only `main` may use it (owner decision
  2026-11-14). Never add a signing key, keystore, passphrase or token to
  any other workflow, job or environment, or to the repository-level
  secrets; never print or echo one. The local release scripts stay the
  fallback.
- **Android changes: an APK the owner can install.** CI uploads a debug
  APK (artifact `domovoi-debug-apk`) for every push that touches the app.
  To hand one over without waiting for CI, build the debug APK in the
  session and send the file with your tool's file sharing (Claude Code:
  `SendUserFile`). With an Android SDK already on
  the machine that is `cd android && ./gradlew testDebugUnitTest
  assembleDebug` (`gradlew.bat` on Windows). In a fresh Linux container,
  install the SDK first:

  ```bash
  mkdir -p /opt/android-sdk && cd /opt/android-sdk
  curl -sSfLo c.zip https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip
  unzip -q c.zip && rm c.zip && mkdir -p cmdline-tools/latest
  mv cmdline-tools/{bin,lib,NOTICE.txt,source.properties} cmdline-tools/latest/
  export ANDROID_HOME=/opt/android-sdk
  yes | cmdline-tools/latest/bin/sdkmanager --licenses >/dev/null
  cmdline-tools/latest/bin/sdkmanager "platforms;android-36" "build-tools;35.0.0" "platform-tools"
  cd <repo>/android && gradle --no-daemon testDebugUnitTest assembleDebug
  # -> android/app/build/outputs/apk/debug/app-debug.apk
  ```

  Use the container's Gradle if it matches the wrapper version
  (`/opt/gradle-<ver>/bin/gradle`), else `./gradlew`. If Maven Central
  answers Gradle with `429 Too Many Requests`, put Google's mirror first
  with a container-only init script (not a repo change):

  ```groovy
  // ~/.gradle/init.d/central-mirror.gradle
  settingsEvaluated { s ->
      [s.pluginManagement.repositories, s.dependencyResolutionManagement.repositories].each { repos ->
          def r = repos.maven { name = 'CentralMirror'; url = 'https://maven-central.storage-download.googleapis.com/maven2/' }
          repos.remove(r); repos.add(0, r)
      }
  }
  ```

## Where to read more

- Architecture and process boundaries: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- HTTP/WebSocket surface: [docs/API_REFERENCE.md](docs/API_REFERENCE.md)
- Writing a plugin (manifest, SDK, migrations, packaging): [docs/PLUGIN_DEVELOPMENT.md](docs/PLUGIN_DEVELOPMENT.md) — `plugins/radio/` is the worked example
- Contribution workflow and code standards: [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md)
- Satellite hardware (Pi Zero 2 W / Pi 4, ReSpeaker 2-Mics HAT / XVF3800 USB): [docs/SATELLITE_HARDWARE.md](docs/SATELLITE_HARDWARE.md) plus `satellite/PROVISIONING.md`
- Security model (setup code, admin password, LAN posture): [docs/SECURITY_PRIVACY.md](docs/SECURITY_PRIVACY.md)
- UI work: [docs/design/README.md](docs/design/README.md) — the design system: tokens, brand rules (hard rules included), and the pointer to the live component kit in `web/static/`. Claude Code also has it as the `domovoi-design` skill (`.claude/skills/domovoi-design/SKILL.md`), which points to the same file.
