# Contributing to Domovoi

Thanks for helping look after the house spirit. This guide covers setting up
a development environment, running the tests, which dependencies (and
licences) we take, the code conventions the repo actually follows,
migration discipline, what we expect from pull requests, how to publish a
plugin, and the repository gates every change must keep green.

Related reading: [Architecture](ARCHITECTURE.md) ·
[Plugin Development](PLUGIN_DEVELOPMENT.md) ·
[API Reference](API_REFERENCE.md) · [Troubleshooting](TROUBLESHOOTING.md)

Domovoi is MIT-licensed ([LICENSE](../LICENSE)); contributions are accepted
under the same license.

---

## Development setup

Prerequisites:

* **Python 3.11+** (the codebase uses 3.11 syntax throughout)
* **Docker** (Postgres + Flyway run in containers; Postgres publishes host
  port **6432**)
* **Linux, Windows, or macOS** all work for development. Linux and Windows
  are both supported server hosts (see [LINUX_HOST.md](LINUX_HOST.md); the
  Windows installer runs the same Linux stack in a private WSL2 distro,
  [WINDOWS_HOST.md](WINDOWS_HOST.md)); the CUDA/DLL paths are
  Windows-specific and stubbed in tests
* Optional for real voice work: [Ollama](https://ollama.com) on `:11434`,
  plus an NVIDIA GPU if you want Whisper on CUDA — `pip install -e
  ".[real-clients,cuda]"`. Without one, set `whisper_device=cpu`
  (`whisper_compute_type=auto` then runs int8; [CPU_HOST.md](CPU_HOST.md))

One-shot bootstrap (brings up Postgres, runs migrations, starts the core):

```bash
./domovoi/scripts/dev.sh         # bash
```

```powershell
./domovoi/scripts/dev.ps1        # PowerShell
```

Manual equivalent — note the directory dance: `pip install` and `pytest` run
from the **repo root** (where `pyproject.toml` lives); Docker commands run
from `domovoi/` (where the compose file lives). The first two lines make
`domovoi/.env` for a fresh checkout (a random database password and the two
helper-container secrets that `docker-compose.yml` refuses to run without);
an existing `.env` is never touched:

```powershell
pip install -e ".[dev,real-clients]"
pip install --no-deps -r requirements-no-deps.in   # faster-whisper (see below)
python -m domovoi.env_bootstrap           # creates domovoi/.env on a fresh checkout
python -m domovoi.env_bootstrap --repair  # adds the two secrets to an older .env
cd domovoi
docker compose up -d postgres
docker compose run --rm flyway            # prod-DB migrations
docker compose run --rm flyway-test      # test-DB migrations
cd ..
python -m domovoi.main                    # core voice service on :6370
python -m web.backend.main                # web dashboard on :6369 (separate process)
```

For test-only work, `pip install -e ".[dev]"` is enough — the suite runs
entirely on deterministic stubs (`USE_STUBS=true`), no GPU, no Ollama, no
audio hardware.

**Pinned installs.** Two hash-pinned locks sit at the repo root.
`requirements.lock` is the development set (core + `dev`,
Python 3.12; CI's pytest shards run the Linux lock below on 3.14, as a
house does):

```bash
pip install --require-hashes -r requirements.lock
pip install --no-deps -e .
```

`requirements-linux-py314.lock` is what a Linux server installs: core,
`real-clients` and `voice-profile` (an empty extra since 1.3.0, kept for older
install commands and the lock; no torch), for CPython
3.14 on x86_64 ([LINUX_HOST.md, Install](LINUX_HOST.md#install); the
update unit's re-sync uses it on a box that opts in with
`DOMOVOI_USE_LOCK=1`). Regenerate it with
`DOMOVOI_LOCK_SEED=requirements.lock bash scripts/linux/compile-linux-lock.sh`,
which runs pip-compile in a pinned `python:3.14-slim` container, so it
resolves for the server's platform from any machine with Docker, starting
from the dev lock's versions so every package the two share stays at the
version the suite runs.

When you change a dependency in `pyproject.toml`, regenerate both: the dev
lock first, from a venv that has the versions you actually tested (recipe
in its header), then the Linux lock seeded from it, and commit them
together. The floors on `starlette`,
`python-multipart`, `requests` and `pillow` are one-way — raise freely,
never lower; `domovoi/tests/test_ops_dependency_floors.py` holds the line.

**Voice ID's model**: voice identification runs 3D-Speaker's ERes2Net on
ONNX Runtime (`domovoi/clients/speaker_encoder.py`); its model file isn't
a package but a 25 MB download the server fetches once, pinned by size and
SHA-256, into the voice-models directory. The suite runs on the stub
embedder; the encoder's own tests want the file, named by
`DOMOVOI_TEST_SPEAKER_MODEL` (CI fetches it). Details in
[`domovoi/README.md`](../domovoi/README.md).

Databases: `domovoi` (prod) and `domovoi_test` (tests), both owned by
Flyway for core tables. Config lives under `~/.domovoi/` on the server (and
under `~/.domovoi/` on satellites).

### Useful commands

```powershell
pytest domovoi/tests/test_router.py      # one file
pytest -n 2 $(python scripts/dev/affected_tests.py)  # what your change touches
pytest -n 2                              # full suite on 2 workers (see "In parallel"); CI runs it on every push

domovoi plugin new <slug>                # scaffold a plugin
domovoi plugin dev <path>                # register a plugin dir in place
domovoi plugin pack <path>               # validate + build the installable zip

python -m web.scripts.dump_openapi       # regenerate web/openapi.json after endpoint changes
```

### A second core on the same machine

A dev or test core can run beside an installed house on one Docker (the
Windows installer's distro next to your checkout, say). Each house has its
own Docker identity (`domovoi/docker_names.py`): the containers, volumes,
compose projects and networks it makes carry its own suffix and the label
`org.domovoi.house=<suffix>` (and a home stamp, `org.domovoi.home`, naming its
data folder), and its container guard, plugin uninstalls and purges never
touch the other house's. Give the second core its own database (the identity
lives there) and its own `~/.domovoi` (a copy of the identity lives there
too).

One network is the exception, deliberately: Friend Houses' `domovoi-fh`
(subnet `172.31.254.0/24`, bridge `domovoi-fh0`) is ONE network every house
on the Docker shares, unlabelled, because the installers' firewall is keyed
to that subnet and bridge. Each house's Tor joins it in a container of its
own (its own suffix, its own keys), so the houses stay isolated from each
other; a house uses the network as it finds it, and no house ever removes
it (an empty one costs nothing, and another house's Tor may be on it).

The compose stack (the database, the search helper) is the installed
house's and stays under its bare names. Start the second core with
`DOMOVOI_MANAGE_SEARXNG=0` so it never starts or stops the house's search
helper (SearXNG) through compose, and point it at a database other than the
compose one on 6432, so its container guard doesn't claim the house's
compose containers either. Ports are not shared out: give the second core
its own (`DOMOVOI_*_PORT`, the music players' port bases) where the house's
are taken. Two houses from before 1.6.0 on one Docker carry no labels: the
Linux `uninstall.sh` can't tell them apart and removes both houses'
unlabelled `domovoi-*` objects, as it always did (upgrade both first;
docs/LINUX_HOST.md). And a copy of a house restored next to it (its backup)
is found by its containers' home stamps, so it takes an identity of its
own; a copy made before the original ever made a stamped container can't
be told apart that way, and a copy upgraded to 1.6.0 before its original
may make the ORIGINAL take the new identity (both end up distinct; the
original's music players are made anew).

---

## Running the tests

```powershell
# Which test database: always named, never guessed (domovoi/tests/db_guard.py).
# The dev compose Postgres publishes 6432, the same port an installed
# Domovoi uses for its live database, so that port also needs the opt-in:
$env:TEST_DATABASE_URL = "postgresql+asyncpg://domovoi:domovoi@127.0.0.1:6432/domovoi_test"
$env:DOMOVOI_TEST_DB_ON_6432 = "1"     # "6432 here is my dev compose Postgres"
pytest
```

```bash
export TEST_DATABASE_URL=postgresql+asyncpg://domovoi:domovoi@127.0.0.1:6432/domovoi_test
export DOMOVOI_TEST_DB_ON_6432=1
pytest
```

The `domovoi:domovoi` above is the password of a compose Postgres started
without a `domovoi/.env`. If `dev.sh` / `dev.ps1` (or `python -m
domovoi.env_bootstrap`) made one, its `POSTGRES_PASSWORD` is a random
value: use that one in the URL instead.

On a machine that also runs Domovoi for real (an installed Domovoi, the
Windows installer included, keeps its own Postgres on 6432, so the dev
compose Postgres can't share that port), put the test database on
another port instead (a second Postgres container), and leave
`DOMOVOI_TEST_DB_ON_6432` unset: the suite then can never reach the
household's database. `satellite/tests` alone needs no database at all.

Facts about the suite you should know before touching it:

* `pytest` runs from the repo root; `testpaths` covers **all five** test
  trees in the repo — `domovoi/tests`, the three bundled plugins'
  (`plugins/radio/tests`, `plugins/games/tests`, `plugins/cards/tests`)
  and `satellite/tests`. The bundled plugins' suites and the Pi client's
  suite are part of the repo suite. There is no sixth: `web/` has no test
  directory of its own, the dashboard is tested from `domovoi/tests`.
* `domovoi/tests/conftest.py` runs at import time and, before any other
  domovoi import: forces `USE_STUBS=true`, derives the test database URL by
  appending `_test` to the `DATABASE_URL` dbname, and **refuses to run** if
  the resolved dbname doesn't end in `_test`. This is the single line
  protecting your real data — the suite TRUNCATEs tables. Never weaken it.
  Before that, it stops when neither `TEST_DATABASE_URL` nor `DATABASE_URL`
  is set (there is no built-in default any more), and when the database is
  on port 6432 without `DOMOVOI_TEST_DB_ON_6432=1`
  (`domovoi/tests/db_guard.py`; `python -m domovoi.tests.xdist_db` refuses
  the same).
* Your home is protected the same way. The repo-root `conftest.py`, loaded
  before any other, points `HOME`/`USERPROFILE` at a temp folder of each
  process's own (each `-n` worker too) and `DOMOVOI_HOME` at its
  `.domovoi`, so `Path.home()`, `~` and every default built from them land
  there. It also records your real `~/.domovoi` at the start, and a run that
  created, changed or removed anything in it **fails**, naming the paths
  (`domovoi/tests/home_isolation.py`). A test that needs a home of its own
  uses `tmp_path`. If something else on the machine writes there during a
  run (a satellite running as you), `DOMOVOI_TEST_HOME_GUARD=off` skips the
  check, never the isolation.
* The test DB must exist and be migrated (`docker compose run --rm
  flyway-test` from `domovoi/`). Plugin migrations apply to both DBs
  automatically through the plugin migration runner.
* Async tests need no decorators (`asyncio_mode = "auto"`).
* Stubs make Whisper/Ollama/TTS deterministic; workers marked
  `stub_suppressed` don't start under stubs. Don't write tests that need
  real network, GPU, or audio hardware.
* The one opt-in exception is the routing corpus
  (`scripts/routing_corpus.json`): `domovoi/tests/test_routing_corpus.py`
  asserts everything around the model-driven router step without a DB or a
  model, and additionally POSTs the corpus at a running core when
  `DOMOVOI_EVAL_CORE_URL` is set (skipped otherwise). The same corpus runs
  from the command line via `scripts/eval_routing.py --core URL` or
  `--ollama URL --model NAME`; run it before and after any change to the
  routing prompt, a `tool_schema` description, or an `offers_tool` gate.
* The capability corpus (`scripts/capability_corpus.json`) is its sibling
  for questions about Domovoi's OWN abilities ("can you X?", "what can you
  do?", "are you recording me?"), asked of a house described by a small
  fixture in `scripts/capability_houses/` (each extends `base.json` and
  lists only what differs: internet answer, AI switch, plugins, rooms,
  asker, …). `domovoi/tests/test_capability_corpus.py` checks its shape,
  the global reply checks (no can't-do hedge on a question, no plugin or
  provider names, no secrets, every `Settings → …` path real per
  `web/static/settings.jsx`) and runs every `stub: true` case, with no
  model, network or database; a case with `needs_change` is an expected
  failure (xfail). From the command line:

  ```powershell
  python scripts/eval_capabilities.py                    # stub: fast paths and fixed lines only
  python scripts/eval_capabilities.py --case 4.28 -v     # one case, with its reply
  python scripts/eval_capabilities.py --only-group 16 --json out.json
  python scripts/eval_capabilities.py --ollama http://192.168.1.20:11434 --model llama3.2:3b `
      --judge-model qwen3:8b                             # real model; judge cases scored 0-3
  ```

  Each voice case runs the real `router.route()` (each chat case the
  chat's own house-facts step first), with the database reads a fixture
  holds (Home location, printers, plugins, friends, timers, ...) answered
  from it. Stub mode reports a turn it can't answer honestly as "needs
  model", "needs db" or "needs live" (more of the running core's rooms
  than the fixture gives) instead of guessing. Known gaps print as "known gap (Nx)" and don't fail the run;
  one that starts passing prints as "fixed?". It exits 1 only on an
  unexpected failure.

### In parallel: `pytest -n`

```powershell
pytest -n 2                              # 2 worker processes (pytest-xdist, in the dev extra)
```

`-n 2` is the default for a laptop; `-n 4` is the most for one disk. More
workers make the run a little faster and the machine much slower: the run
says so at the start (see "Keep your machine responsive" below).

* **One database per worker.** Under `-n`, the conftest gives every
  worker its own copy of the test database the run resolved (the "lane"):
  lane `domovoi_test` → `domovoi_gw0_test`, `domovoi_gw1_test`, …; lane
  `domovoi8_test` → `domovoi8_gw0_test`, …. A copy is made with
  `CREATE DATABASE … TEMPLATE <lane>` the first time a worker needs it and
  reused after that; when the lane's Flyway history changes (you migrated
  it), each copy is remade from it on the next run. So keep migrating the
  lane only, as before. The role needs `CREATEDB` (the compose `domovoi`
  user has it). Details: `domovoi/tests/xdist_db.py`.
* **One run per lane at a time** still holds, serial or parallel: copying
  needs the lane to have no other connections, and two runs on one set of
  copies truncate each other's tables. Different lanes
  (`TEST_DATABASE_URL=…/domovoi8_test`) run side by side. A new lane is an
  empty database whose name ends in `_test`, migrated like the test
  database (from `domovoi/`; the password as in the URL above):

  ```bash
  docker compose exec postgres createdb -U domovoi domovoi8_test
  docker compose run --rm flyway-test -url=jdbc:postgresql://postgres:5432/domovoi8_test \
    -user=domovoi -password=<password> -connectRetries=20 migrate
  ```
* **Mind Postgres' connections.** A test that starts the core app opens
  about 18 connections at once while the lifespan brings its workers up,
  so each worker can burst to ~20, and N workers can line their bursts up.
  Against the default `max_connections` of 100, shared with every other
  run on the same server, that makes `-n 4` the safe choice; past it the
  server can run out ("too many clients"), which fails tests in your run
  *and in everyone else's*. The run says so at the start when the numbers
  don't fit (`pytest -n 8: each worker can open ~20 Postgres connections
  …`). More workers need a server with more connections.
* **What doesn't run under `-n`:** tests marked `bash_harness` (in
  `pyproject.toml`): the three whole-harness wrappers
  (`test_apply_update_harness`, `test_provision_harness`,
  `test_install_update_unit_harness`). Each takes 15–70 minutes under
  Git Bash and would set the wall time of the whole run, so they are
  deselected there and the summary says so; run the harnesses with the
  container runner below, beside the pytest run. A serial `pytest` runs them
  as it always has.
* **What runs on one worker, in turn:** tests that share something a
  database per worker doesn't separate carry `@pytest.mark.xdist_group(name)`,
  and every test of a group runs on the same worker. Today: `pg-roles`, the
  modules that create or drop plugin roles (`test_plugin_installer`,
  `test_plugin_loader`, `test_plugin_upgrade_restart`,
  `test_plugin_migrations*`, `test_plugin_migration_role`), because a
  Postgres role belongs to the server, not to one database; and
  `tmp-domovoi-req-core`, the two tests of the satellite image's
  requirements filter, which writes a fixed `/tmp` file. Groups need
  `--dist loadgroup`, so the conftest makes that the default under `-n`
  (an explicit `--dist` wins). A new test that shares a server-wide or
  machine-wide thing (a role, a fixed path, a fixed port) joins a group,
  or better, stops sharing it.
* A test whose parametrize ids differ between two collections (random
  values in the id) stops an `-n` run before it starts ("Different tests
  were collected"): give such parameters fixed `ids=`.
* Remove the copies when you're done with a lane (they are cheap to remake):
  `python -m domovoi.tests.xdist_db --drop` (the lane `TEST_DATABASE_URL`
  names; `--list` to look first).

### Keep your machine responsive

The tests write a lot: every test empties the tables the one before it
wrote, and on a durable Postgres each of those writes files and WAL. A few
runs at once can max out a disk, and anything else on it (a house running
on the same machine, your editor) stops answering. So:

* **Run the tests on a database in RAM.** `scripts/dev/test-db.sh start`
  (Linux, macOS, WSL) or `.\scripts\dev\test-db.ps1 start` (Windows)
  starts a throwaway Postgres in Docker with its data on tmpfs (2 GB, the
  container capped at 3 GB of memory) and durability off (`fsync`,
  `synchronous_commit`, `full_page_writes`, minimal WAL), creates and
  migrates `domovoi_test`, and prints the `TEST_DATABASE_URL` to use (port
  6436; it never takes a house's port). `stop` removes it and its data.
  Durability off is only safe because the data is thrown away: the
  compose file's Postgres stays the one for running a dev house.
  **Its data is thrown away whenever the container stops**: `stop`, a
  `docker restart`, Docker or the computer restarting. That loses nothing
  that matters: run `start` again and it comes back empty and is migrated
  again, and the tests build the rest. Databases you made in it yourself
  (one per worktree, say) are gone too; make them again. If you already
  run a test Postgres on a Docker volume, `replace` swaps it for this one
  under the same name (`DOMOVOI_TEST_DB_NAME`, `DOMOVOI_TEST_DB_PORT`):
  it refuses while anything is connected, and prints the
  `docker volume rm` for the old anonymous volume for you to run. Holding
  many databases? Raise `DOMOVOI_TEST_DB_RAMDISK` (one migrated database
  is about 20 MB) and keep `DOMOVOI_TEST_DB_MEMORY` a gigabyte or two
  above it: the RAM disk counts against the memory cap.
* **`-n 2`.** See "In parallel" above.
* **Run what your change touches.** `python scripts/dev/affected_tests.py`
  lists the test files that name what you changed (since `origin/main`,
  working tree included). Run those, and leave the full suite to CI. A
  change to the shared test setup (`conftest.py`, `xdist_db.py`,
  `machine_slot.py`) is CI's to check.
* **Low priority.** Every pytest process lowers its own CPU and IO
  priority, so the machine stays usable while tests run;
  `DOMOVOI_TEST_FULL_PRIORITY=1` keeps normal priority. CI keeps normal
  priority.
* **One run at a time, if your machine needs it.** On a small laptop, set
  `DOMOVOI_TEST_SLOT=on`: every pytest run then takes this machine's test
  slot first and waits, saying who holds it, while another run has it
  (`domovoi/tests/machine_slot.py`). It's an OS file lock in a per-user
  folder, so a run that crashes leaves nothing behind. Off by default;
  CI never waits.
* **Leave nothing behind.** `python scripts/dev/leftovers.py` (or
  `scripts/dev/leftovers.sh`, `.\scripts\dev\leftovers.ps1`) lists what
  development left on this machine: worktrees whose branch is in
  `origin/main`, clean and untouched for 48 hours; stopped containers our
  dev scripts made (`test-db`); per-worker test database copies whose lane
  is gone; pytest temp folders past its last 3 runs. With `--remove` it
  asks about each one and removes only on your "y" (worktrees with
  `git worktree remove`, never forced). Run it when you start working and
  when you finish.
* **Leave the repo out of Windows Search.** The indexer reads every file a
  checkout, a worktree or a test run creates. Exclude your clone and
  worktree folders: Settings → Privacy & security → Searching Windows →
  "Add an excluded folder" (or Indexing Options → Modify, and untick them).
* **Antivirus.** Real-time scanning of build and test folders costs a lot
  of disk time: every file written is scanned. Whether to exclude those
  folders is your own security choice. Domovoi's scripts never change
  your antivirus settings.
* **Heavy builds go to CI.** The Android and iPhone apps, native code
  (sherpa-onnx, the Tor library) and F-Droid-style builds take minutes of
  sustained disk and CPU. Push your branch and run them on GitHub Actions
  instead: `gh workflow run ci.yml --ref <your-branch>` (also
  `sherpa-onnx-rebuild.yml`, `android-release-verify.yml`,
  `linux-install.yml`), then `gh run watch`.
* **Clean up worktrees.** Each git worktree is a full checkout (about
  150 MB and 6,000 files here). When a branch is merged, remove its
  worktree: `git worktree list`, then `git worktree remove <path>` (it
  refuses a worktree with changes; look before you force it) and
  `git worktree prune`. Reuse a few worktrees, switching branches inside
  them, rather than making a new one for every branch.

### The bash harnesses

The Linux scripts (`scripts/linux/*.sh`) are tested by hermetic bash
harnesses in `scripts/linux/tests/`: `test-apply-update.sh`,
`test-provision.sh` and `test-install-update-unit.sh`. Each case builds a
throwaway repository and PATH shims; nothing touches the machine. Run them
in a pinned Linux container (Ubuntu 26.04, as the server; Docker needed):

```bash
scripts/dev/run-linux-harness.sh apply-update                 # one harness, whole
scripts/dev/run-linux-harness.sh all                          # all three, side by side
scripts/dev/run-linux-harness.sh provision --case 'media_*'   # only some cases
scripts/dev/run-linux-harness.sh apply-update --list          # the case names
```

The runner builds the image from `scripts/dev/linux-harness.Dockerfile`
once (cached by a hash of that file), streams a copy of the checkout in —
tracked files as they are on disk plus new untracked ones — and runs the
harness with no network. It writes nothing into the checkout but its logs,
in `.test-results/linux-harness/` (ignored by git). On Windows run it from
Git Bash; in PowerShell, `bash` is WSL's launcher, so call Git Bash by its
path (`& "C:\Program Files\Git\bin\bash.exe" scripts/dev/run-linux-harness.sh all`).

In the container the harnesses take one to two minutes each; under Git Bash
the same cases take from half an hour to two hours on a busy Windows box
(2026-10-12, same commit: apply-update 72 s against 2 h 06 min,
provision 128 s against 2 h 05 min, install-update-unit 19 s against
41 min), because every case forks thousands of small processes and process
creation is what MSYS is slowest at. Under that load Git Bash also fails
cases whose steps have time bounds, and skips the ones that need symlinks;
the container runs them all. Git Bash still runs them directly, with the
same options:

```bash
bash scripts/linux/tests/test-apply-update.sh --case noop_restart --case 'searxng_*'
```

`--case` takes a case name (the function name without its `case_` prefix)
or a bash glob, and repeats; a `--case` that matches nothing is an error, so
a typo can't pass as a green run. While working on a script, run the cases
you added or changed; the whole harness runs once per batch.

### Known failures

`domovoi/tests/known_failures.toml` lists the tests that fail on main for
a recorded reason (node id, reason, the commit it was first seen on). The
end of every run sorts the failures against it:

```
================ known failures: 1 new, 3 known =================
NEW    domovoi/tests/test_x.py::test_y
known  domovoi/tests/test_whisper_local_files.py::test_… (error in setup)  [since eb4a497] huggingface_hub is not installed …
…
4 failed, 11200 passed, 1 new failure, 3 known failures in 612.3s
```

Only the `NEW` ones are yours to explain. The list only labels: a known
failure still fails, prints its traceback and makes the exit status
non-zero. When a fix lands, take its entry off; the summary prints
`passed …` for an entry whose test passed. CI is the one exception: it
sets `DOMOVOI_FAIL_ON_NEW_ONLY=1`, under which a run whose failures are
all known exits 0 (and says so under the summary).

### Fuzz and property tests

The parsers that read someone else's bytes are fuzzed: audio tags
(`domovoi/media_tags`), ICS calendar feeds (`domovoi/calendar_ics.py`), the
APK signature check (`domovoi/apk_signature.py`), chat documents
(`domovoi/doc_extract`, every kind but PDF) and their zip/XML gate, the chat
video intake's readers (`domovoi/chat_video/media.py`), upload paths
(`files_security.safe_join`), chat drafts (`domovoi/drafts`) and the
regexes user text meets (every handler's fast paths, the router's own, the
draft phrases). Each is one function of raw bytes in
`domovoi/tests/fuzz_targets.py` that runs the parser and checks what it
promises: it answers or refuses with its own error type (anything else is a
finding), keeps to its caps, finishes within 10 s
(`DOMOVOI_FUZZ_SLOW_SEC`), and round-trips where that means something.

They run two ways:

* **In the suite, under Hypothesis** (`domovoi/tests/test_fuzz_parsers.py`):
  random bytes, damaged real files from the fixtures, and built inputs
  (calendars, tags, chat-sized command text). 40 examples a test,
  derandomized, so it is quick and a red run repeats. Dig further with
  `DOMOVOI_FUZZ_EXAMPLES=2000 DOMOVOI_FUZZ_RANDOM=1 pytest
  domovoi/tests/test_fuzz_parsers.py`. Needs no database.
* **Coverage-guided, under Atheris** (`scripts/dev/fuzz.py`; Linux x86_64,
  `pip install --require-hashes -r .github/ci-fuzz-requirements.txt`):
  `python scripts/dev/fuzz.py --list`, then
  `python scripts/dev/fuzz.py --seeds ics corpus/ics` and
  `python scripts/dev/fuzz.py ics -max_total_time=300 corpus/ics`. A
  finding stops the run and saves the input as `crash-…`; replay it with
  `python scripts/dev/fuzz.py ics crash-…`.

A finding is fixed with a plain regression test beside it (the end of
`test_fuzz_parsers.py` has the ones found so far), or, when the fix is not
small, kept as a strict `xfail` whose reason says what is wrong. Hypothesis
(MPL-2.0) and Atheris (Apache-2.0) are test tools, never installed with
Domovoi.

### Writing tests that don't flake

CI runs the suite on shared runners, with several workers at once, so
anything can be many times slower than on your machine. Four rules:

1. **Wait for what happened, never for a while.** `await asyncio.sleep(0.05)`
   followed by an assertion fails on a busy runner. Wait for the condition.
   To assert that something did *not* happen, first wait for something that
   proves the chance has passed: the server finished the connection, the
   poller looked again.
2. **Don't time work with the wall clock.** To show a reader stays linear,
   count CPU time against a smaller run. To show something answers without
   waiting, check the event loop got no turn, or hold the slow thing shut
   until the answer is in. Where a latency promise to a person is the point,
   keep a bound, many times wider than the normal case and well under what
   the bug would take.
3. **The same data every run.** Use fixed bytes or `random.Random(seed)`, a
   new generator for each test: a shared one gives each test different data
   depending on what ran before it.
4. **Put module-wide state back.** A record kept at module level (a cache, a
   list of recent events, a status dict) is emptied or restored by a fixture,
   in `conftest.py` if other files can set it.

Two helpers do most of this:

* `domovoi/tests/waiting.py`: `await until(cond, "what")`;
  `Served(handler)` for a loopback server, then `await served.done(n)`; and
  `Heartbeat()` around long work, to check the event loop kept its turns.
* `domovoi/tests/linear_time.py`: `assert_linear(fn, make, size)`.

### Coverage

`pytest --cov` measures line coverage of the shipped code (`domovoi`, `web`,
`satellite`, `plugins`; tests left out), as `[tool.coverage.run]` in
`pyproject.toml` sets it: Python's `sys.monitoring`, which costs a few per
cent. `pytest --cov --cov-report=term` prints it; `coverage html` makes the
browsable report. In CI every pytest shard measures, and the *coverage*
job combines them and writes the total and a per-package table to its job
summary (`scripts/dev/coverage_summary.py`). It is a report: no threshold
fails a run yet.

### CI

`.github/workflows/ci.yml` runs on every pull request into `main`, every push to `main`, and from the
Actions tab ("ci" → "Run workflow"), which runs every job. GitHub's hosted
runners are free for this public repository. A first job, *what changed*,
compares the push's files and starts only what they touch; a push of
Markdown (and pictures under `docs/`) alone runs the docs gates only.

| Job | Runner | What it runs |
|---|---|---|
| docs gates | ubuntu | `build_manual.py --check` and the file-only gate tests (privacy, licences, version copies, mermaid, the manual, the workflow pins); every push |
| ruff (lint) | ubuntu | `ruff check` ([Linting](#linting)) |
| gradle wrapper | ubuntu | `gradle/actions/wrapper-validation`: `android/gradle/wrapper/gradle-wrapper.jar` against Gradle's published checksums; every push |
| pytest 1 … 6 (Python 3.14) | ubuntu | the whole suite (all three test trees), split by `scripts/dev/ci_shard.py` into six shards of whole files (balanced by each file's test seconds in `scripts/dev/ci_shard_times.json`), each `pytest -n 4 --cov` on its own migrated Postgres; a test still running after 300 s ends its worker and fails by name. They run what a house's server runs: CPython 3.14 (every installer's) and `requirements-linux-py314.lock` |
| pytest satellites-friends (Python 3.13) | ubuntu | the satellite tests (without the slowest files) and the Friend Houses tests on the Python of Raspberry Pi satellites and of the Debian containers |
| coverage (report) | ubuntu | the shards' coverage combined: the total and a per-package table in the job summary ([Coverage](#coverage)); not required by `ci passed` |
| fuzz (atheris) | ubuntu | every fuzz target under Atheris for 20 s from its seed files; a failing input is the `fuzz-findings` artifact ([Fuzz and property tests](#fuzz-and-property-tests)). Not required by `ci passed`: a random search can reach an old bug on any pull request, and the same targets' deterministic property tests already run in the shards |
| web | ubuntu | `node scripts/dev/jsxcheck.js` (every `.jsx` compiles with the vendored Babel; no two dashboard scripts share a top-level name), then `web/openapi.json` and `web/static/manual-content.json` regenerated and diffed against the commit |
| bash harnesses | ubuntu | `scripts/dev/run-linux-harness.sh all`, when `scripts/linux/` changed (a real install on each Linux system is its own workflow: [The fresh-install test](#the-fresh-install-test)) |
| android | ubuntu | `./gradlew testDebugUnitTest assembleDebug`; uploads the debug APK (`domovoi-debug-apk`, 14 days) |
| android repro build a/b, android repro compare | ubuntu | the release APKs built twice in deliberately different environments, unsigned, and compared byte for byte (reproducible builds) |
| android release rehearsal | windows | the release's signing steps on leg a's APKs with a throwaway key: no environment, no secrets, nothing published |
| windows | windows | `windows/build.ps1 -SkipInstaller` (the exes and the C# tests), then the installers when the image has Inno Setup 6 |
| ios | macOS | when `ios/`, `native/`, a file those tests read from elsewhere (the named Kotlin files of the Android app among them) or the job's own section of `ci.yml` changed: the `DomovoiKit` package tests, and the app with its UI-test target compiled for the Simulator, unsigned (the UI test runs stay on a Mac with the stub house: [ios/README.md](../ios/README.md)) |
| mac | macOS | `swift build && swift test` in `mac/` (the Mac server's package) with Xcode 16.4, picked by its path, when `mac/`, a file its tests read from elsewhere or the job's own section of `ci.yml` changed (another workflow, `release.yml` say, starts neither Apple job; the exact paths are in `ci.yml`'s *what changed* job); started by hand ("Run workflow"), also the whole installer the way the release builds it (`mac/build.sh`, a development build, thrown away), failing if a program holds a build path |
| sbom | ubuntu | the server's, the web's and the app's SBOMs, made as the release makes them |
| fast-transfer helper | ubuntu | `scripts/dev/fh_direct_vendor.sh` (the lockfile check, `npm ci --ignore-scripts`, nothing banned, a reproducible `node_modules.tar` held to `domovoi/fh_direct/vendor.json`; the release runs the same script), the helper's tests, then its image built and tried |

A check that only compares text across files (the apps' words against each
other, a name against the server's, a rule read off a source file) is a Python
test in `domovoi/tests` (`test_ios_*.py`, `test_apple_files_agree.py`), not a
Swift one: it then runs on Ubuntu whichever side changed, and needs no macOS
runner.

Reading a red run: open it from the README's CI badge or the Actions tab
and pick the red job. For a pytest shard, the end of its log has the
`known failures: N new, M known` block: only `NEW` lines fail the job,
and the `pytest-junit-<n>` artifact (`py313-junit-…` for the 3.13 job) has the whole report. To run that
shard's files locally: `python scripts/dev/ci_shard.py <n> 6` lists them.
A web job failure names the file that is out of date and the command that
rebuilds it. **Re-running:** "Re-run failed jobs" on the run's page
re-runs the red jobs on the same commit (worth it once for something that
looks flaky; a second red is a real failure, so fix it or add it to
`known_failures.toml` with its reason). Main stays green: a red run on
`main` is fixed before anything else is pushed.

No workflow but the release's signing job uses a secret, and none may:
the signing secrets live only in the `release` environment, behind the
owner's approval ("Releasing", below). Actions are pinned by commit SHA
(`domovoi/tests/test_ops_ci_workflow.py` holds the line).

### The fresh-install test

`.github/workflows/linux-install.yml` installs the server for real on each
supported Linux system that has a cloud image, Ubuntu 26.04 and Debian 13,
in a throwaway KVM virtual machine on GitHub's runner (one job each, side
by side, about 8 minutes each; the job stops at 50). It runs weekly
(Monday 04:17 UTC), from the Actions tab ("linux-install" → "Run
workflow", on any branch: do that on a branch before a change to the
Linux scripts goes to `main`), and on a push to `main` that changes
`scripts/linux/`, a Linux lock, the test's script or the workflow. Linux Mint 22 and Pop!_OS 24.04 install as
Ubuntu 24.04 and have no cloud image there: the provision harness covers
how they are mapped.

`scripts/dev/linux-install-vm.sh` does the work (its header lists every
check): it boots the pinned cloud image, runs `provision.sh` in its
smallest form (`--skip-models --no-ai-models --no-vision-model --tier
floor`: Ollama, the voices and the images are still installed, the AI
models are not), checks the final line, the services and both health
endpoints, which Python the venv runs, and that a second run skips every
step; then it updates the box through `domovoi-update.service` to a
commit that changes the dependencies and the pinned CPython build, and to
one that breaks the core on purpose, which must roll back. Each phase's
time is in the job's summary.

Reading a red run: the job summary names the check that failed; the
`linux-install-<system>` artifact has the provision log, both result
files, the units' journal and the VM's console. To run it by hand, on a
Linux x86_64 box with KVM (never one that runs Domovoi) with
`qemu-system-x86`, `qemu-utils` and `genisoimage` installed:

```bash
scripts/dev/linux-install-vm.sh debian-13            # or ubuntu-26.04
scripts/dev/linux-install-vm.sh debian-13 --keep-vm  # and leave the VM up to look around
```

The images are pinned by release and checksum in the script; a new image
(or the next Ubuntu or Debian) is a new pair of lines there.

**OpenSSF Scorecard** (`.github/workflows/scorecard.yml`) rates the
repository's supply-chain practices on every push to `main`, weekly and
when branch protection changes, publishes the score (the README's badge,
[scorecard.dev](https://scorecard.dev/viewer/?uri=github.com/coders-farm-official/domovoi);
public from 1.3.0, and `publish_results` and the badge only ever change
together) and lists its findings under Security → Code scanning. scorecard.dev only
takes a result from a workflow that keeps its rules (only its approved
actions in that job, no `run` steps, no write permission at the top);
`domovoi/tests/test_scorecard_workflow.py` holds them.

**CodeQL** (`.github/workflows/codeql.yml`) scans the Python, JavaScript and workflow code on pushes to `main`,
pull requests into it and weekly (Security → Code scanning, admins only), skipping the vendored code listed in
`.github/codeql/codeql-config.yml`. What CI installs beyond `requirements.lock` is hash-pinned in
`.github/ci-test-tools-requirements.txt` (hypothesis, coverage, pytest-cov) and
`.github/ci-fuzz-requirements.txt` (Atheris) (`pip install --require-hashes`); bump them by hand with the new version's PyPI hashes.

**sherpa-onnx rebuild** (`.github/workflows/sherpa-onnx-rebuild.yml`)
rebuilds the app's committed speech-recognition libraries
(`android/native/sherpa-onnx/jniLibs/`) from source with `build-native.sh`,
the no-Docker build F-Droid runs, one job per ABI, and checks every file it
writes against that folder's `SHA256SUMS` byte for byte. It runs weekly, by
hand, and on pushes to `main` and pull requests into it that change that
folder or the workflow; never otherwise. A red run's `compare` job summary
lists each file that no longer reproduces (the folder's README says how
the build is pinned).

**Dependabot** (`.github/dependabot.yml`) offers weekly update pull requests
for the workflows' actions, the Android app's Gradle dependencies, the
fast-transfer helper's npm packages and the calls library's four C
submodules, grouped one per kind, each release at least 14 days old, never
a new major version (those are migrations, done on a branch). The helper
and C library ones are notices: each needs a rebuild and new pins before it
can merge (the file's header says which). Python packages get
security alerts only: their hash-pinned lock files are regenerated by our
own tooling. They
are the one exception to "no pull requests": review one like any change and
merge it if CI is green.

**OSV-Scanner** (`.github/workflows/osv.yml`) is what watches those lock
files, which Dependabot can't read: it checks `requirements.lock`, the two
Linux py314 locks, the satellite's `satellite/locks/pc-*.txt`, the three
build-tool requirement files (installer art, g2p training, wake-word
trainer), the wake trainer image's `requirements.lock` and
`torch-cpu.lock`, and away chat's Tor library,
`native/domovoi-tor/Cargo.lock` (Arti, built into both phone apps; its own
step, with the `osv-scanner.toml` beside it), and Friend Houses fast
transfer's helper, `domovoi/fh_direct/package-lock.json` (its own step,
with the root `osv-scanner.toml`; it skips with a note only in a tree
without the helper, and with the helper there a missing lock fails), and
the calls library's C submodules by commit (`scripts/dev/osv_submodules.py`
turns their gitlinks into the scanner's custom lockfile; its own step,
skipping only in a tree without `native/domovoi-calls`), against the OSV
database on every push to `main`, on pull
requests that touch them, by hand, and **daily**, so a new advisory turns
the job red the same day. It fails on any known vulnerability. The fix is a
bump of the lock (a regenerated lock, a new hash-pinned requirement; for
the trainer, scripts/wake_word/DOCKER_TRAINER.md says how its locks were
made). The Android Gradle metadata is listed in the job summary but
doesn't fail it (it includes build-tool jars). The scanner is a release binary
pinned by version and SHA-256 in the workflow; bump both together, to a
release at least 14 days old, with the checksum from the release's own
`SHA256SUMS`.

An advisory that does not apply to us, or has no fix we can take (a
package held back on purpose), is accepted in `osv-scanner.toml`: one
`[[IgnoredVulns]]` entry with the advisory `id`, an `ignoreUntil` date at
most about two months out, and a `reason` that says what the advisory needs
and why we don't meet it. When the date passes the job fails again, so every
acceptance gets looked at again. Never accept something a bump would fix.
OpenSSF Scorecard's Vulnerabilities check runs OSV-Scanner over the whole
repo without `--config`, and then the scanner reads only the
`osv-scanner.toml` in each lock file's own folder: an acceptance for a lock
outside the root (the editor bundles' `scripts/vendor/editors/package-lock.json`,
`native/domovoi-tor/Cargo.lock`)
goes in an `osv-scanner.toml` beside it, under the same rules. The
workflow's scan of `native/domovoi-tor/Cargo.lock` names that file with
`--config` (which replaces the per-folder lookup), so CI and Scorecard
accept the same advisories there; the root file never covers it. A bump
of that lock is a rebuild of both phone apps' Tor libraries
(`native/domovoi-tor/README.md`). The Android
build tools' own libraries are lifted past their advisories by the security
floors in `android/settings.gradle.kts`.
To run it yourself, download the same release binary and run
`osv-scanner scan source --config osv-scanner.toml --no-resolve -L
requirements.txt:requirements.lock` (one `-L` per file, as the workflow
does).

New code needs tests in the same PR. The house pattern is tiered: pure
functions get plain unit tests, handler fast-paths get regex + behavior
tests, worker `tick()`s run against recording doubles
(`domovoi/sdk/testing.py`), and DB-touching code uses the shared fixtures
with per-test truncation.

---

## Dependencies and licences

Domovoi is MIT, and an install has to stay something anyone may run, copy
and ship: a household, the Windows installer, Coders Farm. So, for anything
installed with Domovoi (core, dashboard, satellite, bundled plugins):

* **Permissive licences only**: MIT, BSD, ISC, Apache-2.0, PSF, public
  domain. **No GPL.** **Avoid LGPL** wherever a modest amount of our own
  code does the job; when one can't be avoided, raise it with the
  maintainer instead of adding it. MPL-2.0 is acceptable for third-party
  code we use unmodified (certifi and tqdm on the server, Eigen inside the
  phone's native libraries, option-ext inside away chat's Tor); never patch
  such files. One crate in away chat's Tor is under the Unlicense alone
  (async_executors 0.7.0); like option-ext, the owner approved it on
  2026-11-28, and both apps credit it by name. Also owner-approved
  (2026-11-30), for the crates inside away chat's Tor: Unicode-3.0 (the
  ICU crates and unicode-ident), Zlib (foldhash, slotmap, zlib-rs) and
  CC0-1.0 (notify). Anything else outside this
  list is the owner's call, asked before it lands.
* **Fonts** may be under the SIL Open Font License 1.1, with the licence
  text kept beside the font files: the Liberation Sans and Serif fonts in
  `domovoi/drafts/fonts/` (used for drafts) are, and are credited in
  [LICENSES.md](LICENSES.md).
* **Check the licence at the source**: the package's own LICENSE / COPYING
  and file headers, and what its wheel bundles, not only the PyPI
  classifier. A BSD wrapper can carry an LGPL library (soundfile ships
  libsndfile, PyAV ships FFmpeg's libraries).
* **Check the wheels**: cp314 manylinux x86_64 (a Linux server's Python),
  or pure Python ([LINUX_HOST.md](LINUX_HOST.md)).
* **An external program is not a dependency.** ffmpeg / ffprobe, mpg123 and
  fpcalc are separate programs the OS package manager installs; Domovoi
  runs them and links nothing. Prefer that to a Python binding of a
  copyleft library.

Replaced so far:

| Package | Licence | Replaced by |
|---|---|---|
| mutagen | GPL-2.0-or-later | `domovoi/media_tags`, Domovoi's own tag reader (2026-10-15) |
| python-mpd2 | LGPL-3.0-or-later | `domovoi/clients/mpd_protocol.py` (2026-10-15) |
| lameenc | LGPL-3.0, bundles LAME | the system `ffmpeg`, run as a program (2026-10-15) |
| librosa → soxr, soundfile | LGPL-2.1 libsoxr, libsndfile inside | numpy mel spectrogram in `domovoi/clients/speaker_encoder.py`; `ffmpeg` decode in the radio fingerprinter (2026-10-15) |
| av (PyAV, via faster-whisper) | FFmpeg's LGPL libraries inside | audio arrays handed to faster-whisper, installed `--no-deps` (2026-10-15) |
| piper-tts, piper-phonemize | GPL-3.0 (espeak-ng inside) | `domovoi/phonemizer` on ONNX Runtime (2026-10) |
| edge-tts | LGPL-3.0 | dropped with the online voices (2026-10-12) |
| Unidecode / num2words | GPL / LGPL | anyascii / `spoken_names.int_to_words` |

`domovoi/tests/test_dependency_licences.py` fails if a replaced package
comes back as an import in shipped code, a requirement or a lock pin.

A new **Android dependency** needs its licence decided by hand: check it at
the project's source, then add (or confirm) its rule in
`android/app/src/main/java/com/domovoi/app/ui/screens/settings/OpenSourceLicences.kt`.
The unit tests read the build's own list of libraries and fail until every
one has a permissive rule its POM agrees with; the app's licences screen is
made from the same list.

**Away chat's Tor** (`native/domovoi-tor`, 1.5.0) is a Rust crate both
apps share: Arti, with the app's JNI and C calls. Neither app's build
needs Rust: Gradle and SwiftPM download the libraries published on the
domovoi-models release and stop on any SHA-256 other than the one the
repository records (`android/native/domovoi-tor/SHA256SUMS`,
`ios/Vendor/domovoi-tor/`). To work on the crate itself, `cargo test
--locked` in that folder runs its tests, and
`bash native/domovoi-tor/build-android.sh` (Rust, cargo-ndk and the NDK at
the pinned versions) and `bash native/domovoi-tor/build-ios.sh` (on a Mac,
with Xcode) build the libraries and compare them with the recorded hashes;
the Android build takes a local build with `-Pdomovoi.tor.fromSource`, the
iPhone's with `DOMOVOI_TOR_XCFRAMEWORK`. A change to the crate or its
`Cargo.lock` means both platforms rebuilt, both licence notices written
again (`python3 native/domovoi-tor/third_party_licences.py`, and again
with `--ios`), each new crate's licence checked as above, and a new
domovoi-models release, which the owner approves first.
[native/domovoi-tor/README.md](../native/domovoi-tor/README.md) has the
pins and the steps.

**Calls from away's native library** (`native/domovoi-calls`, 1.6.0) is
C both apps share: the phone's side of the house helper's direct link
(UDX, secret-stream's Noise XX with the call's psk) and libopus 1.5.2,
built from four pinned git submodules (libsodium, libopus, libuv, libudx;
`git submodule update --init native/domovoi-calls`). Its binaries follow
the same release rule as Tor's (Gradle's `domovoiCallsLibs`, SwiftPM's
`ios/Vendor/domovoi-calls`): both apps fetch the published 1.0.2
(Android its canonical Linux build `domovoi-calls-1.0.2-linux1`,
[native/canonical/README.md](../native/canonical/README.md); the iPhone
`domovoi-calls-1.0.2`) and check it, or take a local build with
`-Pdomovoi.calls.fromSource` (Android) or `DOMOVOI_CALLS_XCFRAMEWORK`
(iPhone, Debug only). A change to it means
`bash native/domovoi-calls/tests/interop.sh` (the house's own helper code
against it), both platforms rebuilt with `--install`, and a new release.
[native/domovoi-calls/README.md](../native/domovoi-calls/README.md) has
the pins and the steps.

Printing and scanning (`domovoi/printing/`, 2026-10-21) is Domovoi's own
IPP, PWG Raster/URF, mDNS and eSCL code, plus two permissive libraries,
each checked from its licence files: **pypdfium2** (Apache-2.0 or
BSD-3-Clause; its wheel bundles PDFium, BSD-style, and PDFium's own
libraries: FreeType under the FreeType licence, libjpeg-turbo (IJG and
BSD), libpng, zlib, Little CMS (MIT), OpenJPEG (BSD), ICU (Unicode
licence), Abseil (Apache-2.0)) and **ReportLab** (BSD). The FreeType
licence asks for this credit: *Portions of this software are copyright ©
The FreeType Project (www.freetype.org). All rights reserved.* Not used,
on purpose: pycups and pkipplib (GPL), python-zeroconf and Avahi (LGPL),
Ghostscript and MuPDF (AGPL), img2pdf (LGPL), cups-filters (needs Poppler
or Ghostscript), sane-airscan and AirSane (GPL). ippeveprinter (CUPS,
Apache-2.0) runs only in the printing test harness, never shipped.

Installed without their declared dependencies (`requirements-no-deps.in`,
since 2026-10-15): faster-whisper, which declares PyAV (`av`, FFmpeg's
LGPL libraries inside) though Domovoi hands it arrays and never a file.
Until 1.3.0 resemblyzer was installed this way too, for its weights alone
(it declares librosa, with soxr and soundfile: LGPL); voice ID now runs an
ONNX model with a numpy front end and needs neither it nor torch. So none
of PyAV, librosa, soxr or soundfile is installed. The wake-word trainer
image (`scripts/wake_word/docker`) is a separate tool built on the server
when training is turned on, not part of an install; its upstream training
code uses mutagen and espeak-ng.

---

## Code style

There is no formatter config in the repo (never run `ruff format` or any
other formatter over existing code); match the code around you. What the
codebase actually does, consistently:

* **Modern typed Python.** `from __future__ import annotations` at the top
  of every module; full type hints on public signatures; `X | None` over
  `Optional[X]`; `dataclasses` (often `frozen=True`) for value types;
  `Protocol` for structural seams; `Literal` for closed string sets.
* **Docstrings explain *why*, not just what.** Module docstrings state the
  module's contract and its load-bearing invariants. Non-obvious decisions
  get a comment naming the reason ("band rationale", "Windows consoles
  default to cp1252", ...). If a change depends on ordering or an invariant,
  say so *at the site*.
* Double quotes, 4-space indent, lines ≈ 79–88 columns, `_leading_underscore`
  for module-private names, `UPPER_SNAKE` module constants, sparse section
  dividers (`# ─── ... ───`) in long modules.
* **No silent `except`.** Broad catches exist only where isolation is the
  point (worker ticks, teardown, best-effort writes) and are annotated
  `# noqa: BLE001 — <reason>` with a log line.
* **SQL** goes through `sqlalchemy.text()` with bound parameters — never
  f-string interpolation of values (schema/column names composed from
  validated constants are the only exception).
* **Async everywhere** in core and web; blocking work goes to subprocesses
  or to a named, bounded pool through `domovoi/executors.py`
  (`executors.run("tags", fn)`), not the default `asyncio.to_thread` pool
  that database connects need ([Architecture §4](ARCHITECTURE.md#4-workers-and-startup-hooks)).
* **Keep Windows first-class** (Linux is the primary server): ASCII-only console output (a stray arrow glyph crashes
  cp1252 consoles), path handling through `pathlib`, no reliance on
  inotify, and never reorder the DLL bootstrap imports in
  `domovoi/main.py` / `domovoi/bootstrap.py`. Keep `NullPool` in
  `domovoi/db/session.py`.
* **Handler names are stable identifiers** (they land in `intents_log`);
  priority bands are documented in `domovoi/handlers/__init__.py` — new
  handlers add a `# band rationale:` comment next to `priority_band`.
* Frontend: the dashboard is no-build Babel React; plugin pages register
  only through `window.DomovoiPlugins.<slug>` — never bare globals. For UI
  styling, use the design tokens and component kit under `web/static/`.

### Linting

CI lints the Python with [ruff](https://docs.astral.sh/ruff/) (MIT) in the
`ruff` job, and any finding fails it. The rules are only the ones that catch
real mistakes, set in `pyproject.toml` under `[tool.ruff]`: pyflakes (`F`:
undefined names, unused imports and variables, redefinitions), syntax errors
(`E9`), and two bugbear checks (`B023`, a closure capturing a loop variable;
`B018`, a useless expression). No style rules, and no formatter.

```bash
pip install --require-hashes -r .github/ci-ruff-requirements.txt   # the version CI runs
ruff check .          # what CI runs
ruff check --fix .    # also removes unused imports (read the diff)
```

Vendored code (`web/static/vendor`), `android/` and `ios/` are excluded. Fix
a finding rather than silencing it. Where the code is right and the check is
wrong (an import kept for its side effect or as a re-export, a closure called
inside its own loop pass), add a targeted `# noqa: <code> - <reason>` on that
line. A pytest fixture imported from a helper module and taken as a test
parameter is fine (`F811` is off in `tests/`), but the import itself needs
`# noqa: F401 - fixture`. To bump ruff, change the version and hashes in
`.github/ci-ruff-requirements.txt` and fix what the new release reports.

---

## Migration discipline

The database is migration-only — no runtime DDL, no ORM auto-create.

**Core** (`domovoi/db/migrations/`, Flyway):

* Append-only. `V001__baseline.sql` is frozen; a cut migration is never
  edited — checksum drift breaks every deployment. Fix mistakes with a new
  migration.
* No down-migrations. Write forward-compatible changes.
* Both DBs: whatever you apply to `domovoi`, apply to `domovoi_test`
  (`flyway` + `flyway-test` compose services).

**Plugins** (`<plugin>/migrations/`, the plugin migration runner):

* Files named `V###__name.sql`, gapless from `V001`, append-only,
  sha256-checksummed into `plugin_<slug>.schema_history` — an applied file
  that changed on disk refuses to load.
* Plugins own **only** their own `plugin_<slug>` schema. The install-time
  SQL lint rejects `CREATE SCHEMA`, `CREATE EXTENSION`, DDL against
  `public.`, references to foreign `plugin_*` schemas, and cross-schema
  `REFERENCES` (use soft refs + events + a reconciliation sweep — see
  [Plugin Development §6.3](PLUGIN_DEVELOPMENT.md#63-per-schema-db-only)).
* The runner applies to prod first, then the `_test` sibling; fresh installs
  are both-or-neither. It runs at install/upgrade confirm, at enable and on
  every core boot (catch-up), so a new file in a bundled plugin applies on
  the next restart.
* Plugin code reads and writes its own tables through `sdk.db.session_scope()`,
  which sets the plugin schema's `search_path`; the core's `session_scope()`
  can't see unqualified plugin table names.

Rule of thumb for reviews: if a PR edits an existing migration file, it's
wrong unless that migration has never shipped anywhere.

---

## Pull requests

`main` takes changes only through pull requests (2026-11-17), each with one
approving review from a maintainer other than its author (2026-11-29). A
branch rule refuses direct pushes, with no bypass at all, and stays on
during a release too: the release workflow's own change to `main` comes
as a pull request ("Releasing", step 9).

1. Work on a branch: `git switch -c wf/<name> origin/main`, or a worktree.
2. Open one pull request per batch of related work, not one per small
   change: `gh pr create --base main --fill`. Small urgent fixes may go on
   their own.
3. Turn on auto-merge: `gh pr merge --auto --merge`. CI runs on the pull
   request. Every pull request also needs one approving review from a
   maintainer other than its author (owner decision 2026-11-29). Once both
   that review and the required `ci passed` check are in, GitHub merges it
   with a merge commit and deletes the branch.
4. Red? Read the failed job (see "CI" above), push a fix to the same
   branch, and the run starts again.
5. An emergency that can't wait for CI: the owner switches the rule off in
   **Settings → Rules**, pushes, and switches it back on. A release made
   with the workflow doesn't; only the local fallback's app path does
   ("On the owner's PC", step 2).

### What a pull request should be


* **Keep the suite green.** All tests pass locally before you push; new
  behavior comes with tests that fail without your change.
* **Keep the gates green** (see below) — branding, media-provider
  vocabulary, port and local-machine rules are enforced, not aspirational.
* Small, focused diffs. Refactors and behavior changes travel separately.
* **Don't break the invariants** listed in the repo's `AGENTS.md` and
  [Architecture](ARCHITECTURE.md): local-first (`requires_network` +
  `fallback_offline`), non-optional intent logging, migration-only DB,
  test-DB-only tests, per-band handler ordering, the Windows import order,
  the two Ollama models (`OLLAMA_MODEL` for Q&A, `OLLAMA_TOOL_MODEL` for
  tool dispatch — change one at a time).
* New dependencies need a stated reason in `pyproject.toml` (look at the
  existing comments — every dep says why it's there), a permissive licence
  (above), and wheels for Windows and for the Linux server (cp314 manylinux
  x86_64).
* Update the docs you invalidate (`docs/`, plugin READMEs, endpoint changes
  → regenerate `web/openapi.json` via `python -m web.scripts.dump_openapi`).
* Public API changes (SDK surface, event payloads, manifest schema, band
  ranges, `core.*` catalog) are versioned — extending the surface is a minor
  bump of `domovoi.sdk.API_VERSION`; removing or changing anything is
  breaking. Call this out explicitly in the PR description.
* PR description: what changed, why, how it was tested, and any invariant it
  touches.

### Feature flags for apps

A new web route, query parameter, response field or room-socket behaviour that
a phone app could use gets a flag in `domovoi/feature_flags.py`, in the same
change (docs/API_REFERENCE.md, "Feature flags for apps").
`domovoi/tests/test_feature_flags.py` fails for a new route or query parameter
without one; fields and socket behaviour it can't see, so add those by hand.

### Release notes and the manual

A change a household or operator will notice gets a `*` bullet under
`## Unreleased` in `docs/RELEASE_NOTES.md`. The bullet's **first line ends
with one marker** (GitHub doesn't show it):

* `<!-- manual: rooms -->`: the manual page that covers it, by its piece id
  in `web/static/manual-content.json` (`start` for Start here; several:
  `talk, rooms`). If the manual doesn't say it yet, write it in
  `scripts/manual/manual.md` and run `python scripts/manual/build_manual.py`.
* `<!-- manual: none (why) -->`: only when nobody needs the manual for it
  (CI, tests, internals, a setting only someone running their own proxy
  would touch), with the reason.

`domovoi/tests/test_manual_content.py` fails on an entry with neither, an
unknown page, an empty reason or a marker anywhere else. It checks what is
above the newest released version; released sections stay as they are.

---

## Releasing

A Domovoi release is Domovoi's own version, and one tag: `v1.0.0-rc3`,
`v1.0.0`, `v1.2.1`. The server, the dashboard, the satellites (they run the
code their server hands them) and the Windows Setup all carry it; plugins
keep their own. SemVer: the tag is `v` plus the version, `pyproject.toml`
has its PEP 440 spelling (`1.0.0rc3`).
`domovoi/tests/test_version_copies.py` holds every copy to `pyproject.toml`.
Keep to fewer than ten release candidates (`rc10` sorts before `rc2`).

**The Android app has its own version**:
`versionName` and `versionCode` (its `YYMMDDNN` counter, which only goes
up) in `android/app/build.gradle.kts`, raised only when the app changes,
and never ahead of the release it ships with. That `versionCode` is the
base: each APK's own code is base\*10 + its ABI's digit and the Play
bundle's base\*10, and `android/release.json` names base\*10 for the
release and each APK's own code
([android/README.md, "ABIs and APKs"](../android/README.md#abis-and-apks)).
The release APKs are built in the pinned Linux image so they are
reproducible, and F-Droid can publish them as they are
([android/README.md, "Reproducible builds"](../android/README.md#reproducible-builds)). The app is published only
with a release that changes it, under that release's tag; a release that
doesn't change it ships no APKs and leaves `android/release.json` as it
is, still naming the earlier release that holds them, so servers keep
fetching the app from there. The iPhone app has its own version again and
ships on the App Store ([ios/README.md](../ios/README.md)).

The README's version badges read `pyproject.toml` and `android/release.json`
on `stable`, so they follow each release by themselves. Its **tests** badge
is a fixed number: in the release commit, set it to the sum of
`pytest --collect-only -q` (server, satellites and the bundled plugins),
`./gradlew testDebugUnitTest` (Android) and `windows/build.ps1 -SkipInstaller`
(Windows), rounded down to the hundred.

Two branches: `main` carries every change; **`stable`** points at the
latest release and only ever fast-forwards to one. Release candidates
(`rcN`) are full GitHub releases (the suffix says what they are), tagged
on `main`, and never move `stable`; only a
version without a suffix does. A published tag never moves
and is never deleted, and `stable` is never rewound or force-pushed: a bad
release gets a warning in its notes and a patch release.

There are two paths, by whether the Android app changed: **app changed**
(the APKs are built and signed, then the rest), and **server and Windows
only** (no APKs). Either is made by the release workflow, behind the
owner's approval, or, as the fallback, by the same scripts on the owner's
PC. Release from a `main` whose CI run is green ("CI", above); pushing a
tag starts no workflow. The `android/release.json` commit the app path
makes changes only that file, on top of the release commit whose CI
passed. The release workflow makes it on its own branch,
`release/v<version>`, never on `main`: the tag points at it at once,
and `main` gets it through a pull request the workflow opens right after
signing (step 9 below); the release is finished, and `stable` moves, only
after that pull request merges. GitHub runs no workflow for a push or pull request made
with a workflow's own token, so the workflow starts CI on that branch
itself (`workflow_dispatch`, the one event it may start). Pushed by the
release scripts on the owner's PC (the fallback), it goes to the branch
checked out, and starts CI like any other push.

### With GitHub Actions (the usual way)

`.github/workflows/release.yml` runs only when started by hand, on `main`,
and only from `main`'s tip. Its signing secrets live in the repository's
`release` environment, which waits for the owner's approval; the one-time
setup is [docs/release/ACTIONS-SETUP.md](release/ACTIONS-SETUP.md).

The branch rule *Main through pull requests* **stays on** for the whole
release (since December 2026): the run pushes only the tag, `stable`
(fast-forward), the app tag and, when the app changed, the branch
`release/v<version>`; none of those is `main`. Releases up to 1.5.0
pushed the app's release record straight to `main` and needed the rule
switched off; that step is gone.

1. **The release commit** on `main`, through its own pull request, exactly as
   in step 1 below. It must be `main`'s tip when the run starts: the workflow checks that the
   commit raises `pyproject.toml`'s version and leaves
   `android/release.json` alone, and that GitHub has no tag
   `v<version>` yet. It also checks that every earlier release tag is on
   `main`'s history: the last app release's pull request (step 9) must be
   merged, with a merge commit, before the next release starts.
   Write the three **Highlights** (one line each, plain words, at most 80
   characters, no Markdown) in `docs/release/v<version>.md` (`## Highlights`,
   right above `## At a glance`) and under `### Highlights` in the release's
   dated section of `docs/RELEASE_NOTES.md`, right after its first
   paragraph. The owner approves them before the release workflow runs.
   Houses show them in About & updates before they update (they read them
   from git at the release's commit, with the parser the release script
   uses, `domovoi/release_highlights.py`). From 1.5.0 the plan job and
   finish-release refuse a release without them, or whose two copies
   differ. **1.5.0 checklist:** 1.5.0 is the first release that ships
   them: its three Highlights bullets, owner approves at release.
   Refresh the public status pages in the same commit: the README's
   "Status and roadmap" (**This release**, **Coming in**)
   and `docs/ROADMAP.md` (move what shipped out of **Now**, **Next** and
   **Later**, and name the next work). The docs gates fail on a stale
   version in either (`domovoi/tests/test_version_copies.py`); whether the
   wording is still true is for the person releasing to read.
2. Wait for CI to go green on that commit. Also check the first-party
   plugins' locks against the release's (the plugin repos aren't in this
   one, so CI can't): `python scripts/release/check_plugin_locks.py
   <each plugin's zip or requirements.lock>`. It fails with a table if a
   plugin pins a package at a different version than the core's locks; a
   household that installs that plugin would be refused
   (`requirements_conflict`). Ask the plugin's publisher for a rebuilt
   lock before releasing.
3. **Actions → release → Run workflow**, branch `main` (leave *tag* empty:
   it is `v` + `pyproject.toml`'s version).
4. The **plan** job (no secrets) checks the commit and says which path it
   is: the app changed when its `versionName`/`versionCode` differ from the
   ones `android/release.json` names (for a release with per-ABI codes, its
   `version_code` divided by ten). Its summary shows the plan.
5. GitHub then asks for the `release` environment's approval: **Review
   deployments → release → Approve and deploy**. Nothing is signed or
   published before that. A release that doesn't change the app asks once.
   One that does asks twice: first for **sign and publish the app**, then,
   after its pull request is merged (step 9), for **finish the release**.
6. When the app changed, the **build-app** job (Linux, no secrets) has
   built the unsigned APKs from that commit in the pinned image
   (`android/build-env`; the same bytes CI's reproducibility check and
   F-Droid build). The **sign-app** job (Windows) takes them, and
   `android/scripts/release.ps1 -SkipBuild` signs them with the
   keystore from the environment's secrets (`--alignment-preserved`, then
   `apksigcopier compare`), commits `android/release.json`
   on the branch `release/v<version>` (which the job makes at the
   dispatched commit), pushes it with its tag and publishes the release
   with the APKs, not marked Latest yet (step 2 below). Then the
   **release** job ("finish the release", its own approval) runs, after the
   pull request is merged (step 9). Always, `finish_release.py --signing-agent` (what
   `finish-release.sh` runs) builds the Windows Setup from the tag, signs it with the release key
   (loaded into an `ssh-agent` for that one step: no key file, no prompt),
   publishes the files, checks them and moves `stable` (step 3 below). The
   job's summary links the release.
   When the release carries the app, finish-release also publishes the
   GitHub release of the app tag `app-<versionName>` for F-Droid (step 3).
7. **build-mac** (macOS, read-only, no secrets, while the run waits for
   approval) builds `DomovoiSetup-mac.pkg` with `mac/build.sh --tag`: the
   same Xcode as CI's `mac` job, CMake, Lima and whisper.cpp at their
   pinned versions, each checked, and a stop if any program holds a path
   of the runner. It builds the dispatched commit, since the tag doesn't
   exist yet: for a release that changes the app, the tag will be that
   commit plus `android/release.json`, which the package doesn't hold. The
   package installs the tag itself (`--ref <tag>`), and its build record
   (`DomovoiSetup-mac.build.json`) says which commit it was built from.
   The **release** job waits for it, and finish-release (`--mac-pkg`)
   takes the package only when that record names the tag and describes
   that very file, and the commit is the tag's, or the one under an app
   release's tag; then it signs it for the Mac side's updates and attaches
   it. One approval covers it all. The package is signed ad hoc only (no
   Apple Developer ID), so the release page says how to open it.
8. Two jobs without secrets frame it. **sbom** (Linux, read-only, while
   the run waits for approval) makes the software bills of materials with
   `scripts/release/sbom.py`: the server's Python packages, the
   dashboard's vendored libraries and, when the app changed, the app's
   libraries; finish-release attaches them (`--sbom-dir`) and lists them in
   `SHA256SUMS`. **fh-direct** (Linux, read-only, beside it) makes the
   fast-transfer helper's modules, `domovoi-fh-direct-modules.tar`, with
   `scripts/dev/fh_direct_vendor.sh`, the script CI runs; finish-release
   checks it against the tag's `domovoi/fh_direct/vendor.json`
   (`--fh-direct-tar`), attaches it and lists it in `SHA256SUMS`. Houses
   use it only when its SHA-256 is the pinned one. When the helper's
   lockfile changes, CI's fast-transfer job fails and prints the new
   `vendor.json`: commit that (it comes from a Linux runner; a Windows box
   makes other bytes). **attest** (Linux, after the release) records GitHub's
   build provenance for every file in that `SHA256SUMS`, once the release
   on GitHub holds exactly those files; the signing job hands it
   `SHA256SUMS` as an artifact (`release-sums`), since GitHub drops a job
   output that holds a secret's value. It checks that the attestation's
   Sigstore bundle names exactly those files, and **publish-provenance**
   (Linux, no secrets, `contents: write` only) attaches it as
   `domovoi-v<version>.intoto.jsonl` to the release and, when the app
   changed, to the app's release `app-<versionName>` too (OpenSSF
   Scorecard's *Signed-Releases* looks for it there). If attest fails, the release is
   already out: **Re-run failed jobs** runs it again, and nothing is
   published twice. There is no provenance-only run: the
   `attest_published` box that backfilled 1.3.0's ran attest with no
   approval and attested whatever `SHA256SUMS` the release held, so it was
   removed (OPS-21, round 6). A release whose attest never ran gets its
   provenance by **Re-run failed jobs** on that release's own run, while
   GitHub keeps it. How a user checks a file:
   [SECURITY.md, "Verifying a release"](../SECURITY.md#verifying-a-release).
9. **Only when the app changed: the release's pull request.** Between
   signing and finishing, the
   **release-pr** job (Linux, no secrets) opens the pull request
   `release/v<version>` → `main` ("android: release v<version>"; its only
   change is `android/release.json`), starts CI on that branch
   (`workflow_dispatch`; the pull request itself starts none, being
   opened by the workflow's own token) and turns on auto-merge with a
   merge commit. The **finish the release** job waits for that merge
   (`finish_release.py --wait-for-main`, up to an hour) because
   `windows/build.ps1 -Pin` takes only a tag on `main`'s history. **Approve
   the pull request** (its author
   is `github-actions[bot]`, so the owner's review counts); it merges once
   `ci passed` is green. Never squash or rebase it: the tag's commit, and
   so `stable`, must stay on `main`'s history. Approve **finish the
   release** once it has merged (or before: the job then waits). If it gave
   up waiting, merge the pull request and use **Re-run failed jobs** on the
   same run (it asks for the approval again; if the run's build artifacts
   have expired, after 30 days, use **Re-run all jobs**, which builds them
   again and finishes at the tag). Until then the release is not
   Latest: `releases/latest` still gives the release before. If the job's summary lists
   a step **By hand** (GitHub refused the workflow's token), do that one:
   open the pull request from the compare link it gives (then another
   maintainer approves it), start **Actions → ci → Run workflow** on
   `release/v<version>`, or merge with **Create a merge commit**. If
   `ci passed` doesn't show on the pull request, run CI on the branch the
   same way. Until it merges, houses on `main` still hand phones the
   previous app and `stable` hasn't moved; the next release's plan refuses
   to start until it is merged.

Every check the scripts make still runs; the workflow adds the plan, and a
check that the release key's secrets load and are the key the commit pins
(before anything is pushed). It publishes full releases only (no pre-release switch: a
pre-release goes the local way, `-Prerelease`).

**When a run fails.** Read the failed step; the scripts say what they
refused. Nothing was published before the failure unless the log shows a
push. Then:

- **Before anything was pushed** (the plan, the build, signing, a check):
  fix the cause on `main` (a new release commit if the commit itself was
  wrong) and run the workflow again.
- **After a push** (the tag, or the app's `android/release.json` commit
  on `release/v<version>` and its tag, are on GitHub): **Re-run failed
  jobs**, or run the workflow again on `main` while its tip is still the
  commit the run was started on (for the app path that is only before the
  release's pull request is merged; after it, only **Re-run failed jobs**
  works). The plan sees the tag and finishes the release from it:
  finish-release replaces its files (`--clobber`) and moves `stable` only
  forward; nothing is signed with the app key again.
- **The app path, pushed but its APKs not published** (`release.ps1`
  stopped between its push and the GitHub release holding the APKs): the
  job already carried on twice from the release commit with the signed
  APKs it had; those APKs existed on that runner only. finish-release then
  refuses ("no GitHub release …" or "… has no …apk"), and no later run can
  publish them. Leave the tag as it is, raise `versionCode` (and
  `versionName`) and the version in a new release commit, and release
  that.
- Never delete or move a tag, or the release, to "start over".

### On the owner's PC (the fallback)

Everything below also runs locally, with the keys on the owner's PC; the
workflow runs the same scripts. In order:

1. **The release commit** on `main`, pushed: the version in every copy
   (the test above), the release notes, and `docs/release/v<version>.md`
   when the release has hand-written notes (the full notes, whose
   `## At a glance` section is the GitHub body's: "The release page",
   below; the page is kept under 20 KB). When the app changed, its `versionName` and `versionCode`
   too; when it didn't, `android/` stays as it is (`android/release.json`
   above all).
   Include the README and roadmap refresh from step 1 of the workflow path.
2. **Only when the app changed: `android/scripts/release.ps1`** (or `.sh`)
   from a clean, pushed checkout of `main`, **with Docker Desktop running**:
   builds the APKs in the pinned Linux image (`android/build-env`; it
   stops when Docker isn't running, and only `-NoContainer` builds with
   `gradlew.bat`, warning that the APKs aren't reproducible), signs them
   with the release key (`--alignment-preserved`) and checks the signature
   copies onto the unsigned build (`apksigcopier compare`, required unless
   `-NoCopyCheck`), commits `android/release.json`
   on the commit they were built from (it refuses if anything else was
   committed meanwhile), pushes that commit, its tag `v<pyproject version>`
   and the app tag `app-<versionName>` on the build commit together, and
   publishes the release on that tag with the APKs, as a full release
   (release candidates too; `-Prerelease` makes it a pre-release), not yet
   marked Latest: step 3 does that. `-NoPublish` is its dry run.
   It pushes to the branch checked out. From `main`, that push is refused
   while the rule *Main through pull requests* is on: switch it off for
   that push (**Settings → Rules → Main through pull requests →
   Enforcement: Disabled**, and back to **Active** right after). To keep
   the rule on, run it from the workflow's branch instead:
   `git switch -c release/v<version> origin/main`, then
   `git push -u origin release/v<version>`, then the script; then open the
   pull request into `main` yourself, which another maintainer must
   approve (an author can't approve their own), and merge it with a merge
   commit **before step 3** (the Setup is built only from a tag on
   `main`'s history).
   [android/README.md, "Publishing a release"](../android/README.md#publishing-a-release-the-app-every-domovoi-server-hands-out)
   has the details. Skip this step for a server and Windows release.
3. **`scripts/release/finish-release.ps1`** from a clean checkout at the
   tag or after it (a server and Windows release: at the release commit,
   which it tags), `origin` being the GitHub repository:

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release\finish-release.ps1 -NoPublish   # dry run
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\release\finish-release.ps1
   ```

   The tag is `v` + `pyproject.toml`'s version unless `-Tag` names it.
   With the app changed, it checks the tag (an annotated one is fine), its
   `pyproject.toml` version, that its commit is only `android/release.json`
   on the commit the APKs were built from, and the published APKs. With
   the app unchanged and no tag yet, it tags HEAD here (it must be on
   `origin/main`) and checks that `android/release.json` is byte for byte
   the one of the release it names, that the app's `versionName` and
   `versionCode` are the ones it names (an app change without step 2 is
   refused), and that that release on GitHub holds its APKs. Either way,
   for a version without a suffix, that `stable` can fast-forward; nothing
   on GitHub changes until all of that passes. A tag it made and didn't
   push (a dry run, or a run that stopped first) is deleted again. With the
   app changed it also publishes, after the release's own files, the GitHub
   release of the app tag `app-<versionName>` (release.ps1's; never made or
   moved here) for F-Droid: "Domovoi for Android <versionName>", the same
   two APKs under the same names, notes from
   `android/play/WHATS-NEW-v<versionName>.txt`, never Latest; a second run
   uploads only what it lacks and stops on a file that differs. Then it builds `DomovoiSetup.exe`
   from the tag's own files: a clean worktree of the tag, where
   `windows\build.ps1 -Pin <tag>` moves the Setup's pins to the tag's
   commit and builds, and anything but `pins.iss` changed, or a bundled
   `provision.sh`, is refused. No pins commit is needed; the pinned
   `pins.iss` is kept beside the Setup. It writes one `SHA256SUMS` (LF)
   for every file, sets the notes (`docs/release/v<version>.md`, or a
   summary of the `docs/RELEASE_NOTES.md` entries since the previous tag
   with links into the full file at the tag), uploads the Setup, the tray
   icon (`DomovoiTray.exe`), the spare-PC satellite Setup
   (`DomovoiSatelliteSetup.exe`) and `SHA256SUMS` (with the app unchanged:
   pushes the tag, never forced, then creates the release with them;
   `-Prerelease` marks it a pre-release), checks every file on GitHub
   against `SHA256SUMS`, and
   **last**, for a version without a suffix that GitHub doesn't mark a
   pre-release, checks the tag on GitHub once more and pushes the commit
   it checked, `git push origin <that SHA>:refs/heads/stable` (never
   forced). Run again, it replaces those files and leaves `stable` where
   it is. It never pushes `main`, so the branch rule stays on for it
   (a server and Windows release needs no rule change at all).

   **The Windows update's signatures.** When the tag pins Domovoi's release
   key (`windows/installer/release-signing.pub`), finish-release also
   writes `DomovoiSetup.manifest.json` (kind, tag, version, the tag's
   commit, the Setup's size and SHA-256, and since 1.5.0 `kit_files`: the
   size and SHA-256 of each offline-kit file only the release builds,
   today `rooms/DomovoiSatelliteSetup.exe`, `KIT_FILES` in
   `scripts/release/finish_release.py`; the Mac manifest carries the same)
   and signs the Setup and the
   manifest with `ssh-keygen -Y sign` and the key's private half:
   `-SigningKey <file>` (`--signing-key`, or `DOMOVOI_RELEASE_SIGNING_KEY`),
   a file outside the checkout that the script never reads itself
   (ssh-keygen does, and asks for its passphrase). It checks both
   signatures against the tag's public half before anything is published,
   and attaches `DomovoiSetup.exe.sig`, the manifest and
   `DomovoiSetup.manifest.json.sig` (all in `SHA256SUMS`). A tag that pins
   the key is refused without it; one that pins none is released without
   signatures, and its Windows sides then can't update themselves. The key
   is made once ([WINDOWS_HOST.md, The release
   key](WINDOWS_HOST.md#the-release-key)); keep its private file and a
   backup off the repository, like the Android keystore. `finish-release.sh` is the same for bash; it needs `--setup FILE`
   (a Setup built that way) off Windows. `-NoPublish` leaves the files in
   `windows\build\release\<tag>\`; without a key it leaves the signatures
   out and says so. `-MacPkg FILE` (`--mac-pkg`) also
   attaches `DomovoiSetup-mac.pkg`, the macOS installer, built on a Mac
   from the tag (`mac/build.sh --tag <tag> --ref <tag>`; the release
   workflow's `build-mac` job does it): its build record
   (`DomovoiSetup-mac.build.json`, beside it) must name the tag and its
   commit (or, for a release that changes the app, the commit under it,
   with the tag as the ref it installs) and describe that file. With the
   release key it is signed the same way under its own namespaces
   (`domovoi-mac-setup`, `domovoi-mac-setup-manifest`). Without the option
   the release is as before.

The finished release holds the two APKs (only when the app changed),
`DomovoiSetup.exe` (not code-signed), `DomovoiTray.exe`, `DomovoiSatelliteSetup.exe`,
`DomovoiSetup-mac.pkg` (signed ad hoc, when given; the workflow always gives it), `SHA256SUMS`,
and notes (in the order of "The release page", below) naming the tag's
commit, how the Setup was built and the app's signing certificate. Neither script
touches a keystore or a password outside `release.ps1`'s own prompts (or,
in the workflow, its `-KeystoreCredential`); finish-release never reads the
release key (ssh-keygen does, or asks the agent for it).

### The release page

People open a release page to get Domovoi, so the files come first and
the story after. finish-release writes the page in this order:

1. **Download** (finish-release writes it): a direct link to each file on
   the release, with one plain line on what it is for. `DomovoiSetup.exe`
   for a Windows 11 PC as the server; the Linux one-line install, copied
   from `docs/LINUX_HOST.md` at the tag (never retyped); Google Play and
   both APKs, with which one to pick (a release that doesn't change the
   app links the APKs on the release that holds them);
   `DomovoiSatelliteSetup.exe` for a Windows PC as a room, and the
   manual's page for a Raspberry Pi room; and for a house that has
   Domovoi already, Settings → System → About & updates → **Update
   Domovoi**.
2. **Highlights** (from 1.5.0): the release's three, as `## Highlights`
   with the three bullets of `docs/release/v<version>.md`.
3. **What's new since <the previous release>** (finish-release writes the
   heading), then a **More detail** line linking the release's full notes
   (`docs/release/v<version>.md` at the tag) and its dated section of
   `docs/RELEASE_NOTES.md` at the tag (`## 2026-11-16 — 1.3.0`, anchor
   `#2026-11-16--130`). Under it, the `## At a glance` section of
   `docs/release/v<version>.md` (yours), its `###` headings shown as `##`;
   or, without that file, a summary of the `docs/RELEASE_NOTES.md` entries
   since the previous tag.
4. **Files and checksums** (finish-release writes it): how to check a
   download (and its build provenance, from the release workflow), then,
   collapsed, every file with its SHA-256 and where the files come from.

`docs/release/v<version>.md` is the release's **full notes**: title, intro
and every subsection, as long as it needs, read on GitHub through the More
detail link. Only its one `## At a glance` section goes on the page, so
whatever else is in the file, Download stays first. That section starts
with the highlights (a list), and its own headings are `###` and none of
finish-release's (`Download`, `What's new…`, `Files`, `Files and
checksums`, `Install or update`). From 1.5.0 it also has exactly one
`## Highlights` right above `## At a glance`: exactly three `- ` items,
8 to 80 characters each (Unicode code points: an emoji counts once), plain words (no `` ` * _ [ ] < > | # \ ``), the
same three as the `### Highlights` of its dated section of
`docs/RELEASE_NOTES.md`. The plan job and finish-release both
refuse a file that isn't so (`release_doc_problems` in
`scripts/release/finish_release.py`). The template:

```markdown
# Domovoi 1.4.0

The intro: what this release is, in a paragraph.

## Highlights

- Three lines a household reads before it updates, one each.
- Plain words, at most 80 characters, no Markdown or links.
- The owner approves them before the release runs.

## At a glance

- **One highlight, in a line:** what a household gets. ([Manual page](https://github.com/coders-farm-official/domovoi/blob/v1.4.0/scripts/manual/manual.md#anchor))
- 5 to 8 of these, each linking to its manual or doc section at the tag.

**The one thing everyone must do after updating**, if there is one.

### Security fixes

- **package x.y.z:** what it fixes, in one line.

### Upgrading

- Only what needs someone to act, one line each.

### Known limits

- **The limit:** one line.

### Verifying a release

Only for something this release needs said (finish-release writes the
commands under Files and checksums).

## What is new since 1.3.0

The full story: a ### subsection per area, every detail.

## Security fixes

Each fix in full, with the advisories.

## Upgrading

Every step, in full.
```

Leave out an empty section. Links point at the tag (`/blob/v<version>/`),
not `main`, so the page keeps describing the release it is on. Inside At
a glance, a longer how can go in a `<details>` block, which GitHub
renders collapsed: leave a blank line after `</summary>`, or the Markdown
inside shows raw. Releases up to 1.3.0 have no At a glance section: their
pages were written before it.

---

## Tags and the release branches never move back

Every Domovoi server follows `stable` or `main` and fast-forwards only
([LINUX_HOST.md, Release channels](LINUX_HOST.md#release-channels)), so:

- **Never move or delete a published tag** (`v1.0.0`, `v1.0.1-rc1`): no
  `git tag -f`, no `git push -f` of a tag. Servers keep the copy they
  fetched and show a warning about the labels; a bad release gets a
  warning in its notes and a new version, never a re-tag.
- **Never force-push `main` or `stable`**, and never rewind them. A server
  past the rewound tip can't fast-forward any more: it keeps restarting
  the code it has, with a warning, and takes no update until the branch
  holds that code again.
- **`stable` stays on `main`'s history.** Release commits are made on
  `main` and tagged there; `stable` only fast-forwards to a release's
  commit (`git push origin "vX.Y.Z^{commit}:refs/heads/stable"`). The one
  exception is brief: an app release's `android/release.json` commit sits
  on `release/vX.Y.Z` (tagged, and `stable` at it) until its pull request
  merges, with a merge commit so that very commit lands on `main`; merge it
  promptly, and never squash or rebase it. A release commit made only on
  `stable`, or a `release/1.0` hotfix not merged back, leaves every server
  that switched channels unable to fast-forward until `main` holds it.

---

## Publishing a plugin

Plugins developed against this repo can live anywhere (only bundled plugins
live in `plugins/`). The full authoring guide is
[PLUGIN_DEVELOPMENT.md](PLUGIN_DEVELOPMENT.md); this is the release
checklist.

**Zip layout.** `domovoi plugin pack <path>` produces the canonical shape:
`domovoi-plugin.toml` at the zip root, one `domovoi_plugin_<slug>/` package,
`migrations/`, optional `web/static/`, `requirements.lock`. A zip whose
content sits inside a single top-level directory also installs — that's the
GitHub archive shape, which is what makes install-by-URL work. Caps enforced
at install: 100 MB compressed, 500 MB extracted, 10,000 entries, no
symlinks, no absolute/`..`/backslash paths, no Windows reserved device
names, no case-colliding entries.

**GitHub release + install-by-URL.** Recommended conventions:

* One repo per plugin, `domovoi-plugin-<slug>`, with the plugin tree at the
  repo root (so the archive shape installs directly).
* Tag releases `v<X.Y.Z>` matching the manifest `version` exactly.
* Users install by pasting `https://github.com/<owner>/<repo>[@ref]` into
  the dashboard — no `@ref` means the default branch; pin `@v1.2.0` in your
  install instructions so users get releases, not `main`.
* Ship the packed zip as a release asset too, for offline installs.

**Versioning.** Strict semver `X.Y.Z`. Upgrades are version-monotonic
(same-version reinstall refused; downgrades need `force` and are refused
outright across an applied migration). Declare an honest `domovoi_api`
range (e.g. `">=1.0,<2.0"`) — it's evaluated against the core SDK version at
parse time and an incompatible plugin is refused before anything runs. When
a new Domovoi minor adds SDK surface you depend on, raise your lower bound.

**Requirements.** Exact pins plus a hashed lockfile
(`pip-compile --generate-hashes --output-file=requirements.lock
requirements.in`). Wheels only — a dependency that resolves as an sdist
fails the install dry-run by design.

**Trust and permissions honesty.** The `[permissions]` booleans and
`warnings` in your manifest are shown verbatim on the install trust screen,
which also tells the user plainly that plugins run with full server access.
Name every outbound service, subprocess, and piece of hardware you touch —
the bundled radio plugin's manifest is the bar. Understating behavior is
grounds for delisting from anything Coders Farm recommends.

**Data policy.** Design your schema so uninstall-with-keep is meaningful:
user-created data survives a keep-uninstall and a later reinstall runs
migration catch-up against it.

---

## Repository gates — keep these green

These are permanent repo rules enforced by gate checks and review. The
banned tokens below are written **bracket-split** so this file passes its
own gate; the real patterns are the bracketed fragments joined together
(case-insensitive). Reuse the same trick in any in-repo gate script or doc
that must name them.

1. **Branding.** The only product/bot/machine name is *Domovoi*. The
   following token patterns are permanently banned from the repo — code,
   comments, docs, config, assets, examples — any case: `har[l]ey`,
   `ric[h]ard`, `orche[s]trator`. Where prose needs the host machine,
   write "the Domovoi server".
2. **No media-provider brand names.** Zero literal references to specific
   external media/download services or their scraper tools. Patterns:
   `yout[u]be`, `yt[-_]?d[l]p` (any case). Use the generic vocabulary only —
   "media provider", "acquisition", "external source" — and use the bundled
   radio plugin for examples. Provider-specific functionality ships as
   separately installed plugins that do not live in this repo.
3. **Ports.** Web dashboard `6369`; core voice API `6370`; Postgres
   publishes host `6432`; per-room MPD at control `6650+N` / HTTP stream
   `8050+N`; Ollama `11434`. The patterns `87[6]5` and `80[0]0` must
   never appear as service-default ports.
4. **Config dirs.** Server: `~/.domovoi/`. Satellite: `~/.domovoi/` on the
   Pi. Databases `domovoi` / `domovoi_test`.
5. **No local machine details.** The repo is public: no home-folder path
   with a real user name, no path into a maintainer's own workspace or
   their functional test harness (it lives outside the repo; a test that
   reads its files takes the folder from an environment variable and
   skips without one), and no real home-network addresses, host names or
   Wi-Fi names. Examples use the user `alex` (`C:/Users/alex`,
   `/home/alex`, `%USERPROFILE%`) and the example network `192.168.1.0/24`:
   router `.1`, server `.20`, PC `.30`, satellites `.4x`. The
   `192.168.0.0/16` block itself is fine. Enforced by
   `domovoi/tests/test_repo_privacy.py`.

If you're writing a gate script: scan case-insensitively over the whole
tree, join the bracket-split fragments to build the actual patterns at
runtime, and allowlist nothing.

---

## Questions

Open an issue at
[github.com/coders-farm-official/domovoi](https://github.com/coders-farm-official/domovoi)
— or check the [FAQ](FAQ.md) and [Troubleshooting](TROUBLESHOOTING.md)
first.
