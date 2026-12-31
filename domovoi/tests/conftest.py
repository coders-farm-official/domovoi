from __future__ import annotations

import asyncio
import inspect
import os
import socket
import sys

# The home first: HOME/USERPROFILE at a temp folder before anything computes
# a path from them (the repo-root conftest.py has already done this, and
# guards the real ~/.domovoi; this covers a run that starts below the root,
# a plugin repo importing this conftest for instance).
from domovoi.tests import home_isolation as _home_isolation  # imports nothing of domovoi

_home_isolation.isolate()
# The record of unsaved off switches (domovoi/off_switches.py) never touches
# the real /run or account home; on Linux the latter isn't read from $HOME.
os.environ["DOMOVOI_HELD_OFF_HOME"] = os.path.expanduser("~")
os.environ["DOMOVOI_HELD_OFF_RUN"] = os.path.join(os.path.expanduser("~"), "no-run-dir")
# Nor does the remembered copy of the settings (domovoi/remembered_settings.py).
os.environ["DOMOVOI_REMEMBERED_DIR"] = os.path.join(os.path.expanduser("~"), "remembered")

# Force stub clients for the entire test run — BEFORE any domovoi import.
# Real clients would try to load Whisper models, connect to Ollama, etc., which
# the test suite shouldn't require.
os.environ.setdefault("USE_STUBS", "true")

# No test hands a document to a locked-down worker unit installed on the
# machine running it (domovoi/doc_sandbox): tests use stand-in workers.
os.environ["DOMOVOI_DOCWORKER_SOCKET"] = ""

# The suite never reaches a live service on the machine running it. A
# Domovoi installed on the same PC answers at the defaults (its core on
# :6370, Ollama on :11434, SearXNG on :6888), and tests that made the web
# forward to the core without pointing it anywhere reached that live core.
# Every service URL a test could fall through to is pinned to a dead port
# here, before anything imports domovoi (the settings read it once) and
# whatever the shell exported; a test that wants a service sets it itself
# (monkeypatch.setenv, or monkeypatch.setattr on settings). A new
# localhost default in the code must join this list:
# domovoi/tests/test_service_isolation.py fails until it does. The test
# database is configured separately, below.
DEAD_SERVICE_URL = "http://127.0.0.1:9"
LIVE_SERVICE_ENV = ("DOMOVOI_URL", "OLLAMA_URL", "SEARXNG_URL", "LETTA_BASE_URL")
for _key in [k for k in os.environ if k.upper() in LIVE_SERVICE_ENV]:
    os.environ.pop(_key, None)
for _key in LIVE_SERVICE_ENV:
    os.environ[_key] = DEAD_SERVICE_URL


def _resolve_test_database_url() -> str:
    """Pick the database pytest will run against.

    Priority:
      1. ``TEST_DATABASE_URL`` env var if set (explicit override).
      2. Auto-derive from ``DATABASE_URL`` by replacing the dbname with
         ``<dbname>_test``. So if prod is at
         ``...:6432/domovoi``, tests hit ``...:6432/domovoi_test``.
      3. Neither: the old local default, which ``db_guard`` refuses
         before anything connects (it is the live install's port).

    The test DB must exist + be migrated; see the README's "Test
    database setup" section.
    """
    explicit = os.environ.get("TEST_DATABASE_URL")
    if explicit:
        return explicit
    prod = os.environ.get("DATABASE_URL")
    if prod:
        # Append `_test` to the dbname (the path component after the last /).
        # Robust to user/password/port present or absent in the URL.
        if "/" in prod:
            head, sep, dbname = prod.rpartition("/")
            # Strip query string if any — pydantic/sqlalchemy may have it.
            dbname_only, _, query = dbname.partition("?")
            new_db = f"{dbname_only}_test"
            return f"{head}{sep}{new_db}{('?' + query) if query else ''}"
    return "postgresql+asyncpg://domovoi:domovoi@localhost:6432/domovoi_test"


# Never a database by accident (domovoi/tests/db_guard.py): no variable set,
# or port 6432 (where an installed Domovoi keeps its live Postgres) without
# the explicit DOMOVOI_TEST_DB_ON_6432=1, stops the run here, before
# anything connects.
from domovoi.tests import db_guard as _db_guard  # noqa: E402  (stdlib only)

_candidate_db = _resolve_test_database_url()
_refused = _db_guard.refusal(os.environ, _candidate_db)
if _refused:
    raise RuntimeError(_refused)

# Override DATABASE_URL with the test variant BEFORE importing settings.
# Pydantic-settings reads env vars first, then .env, then defaults — so
# pinning os.environ here wins over whatever .env says. This is the
# single line that protects the core's prod DB from pytest.
os.environ["DATABASE_URL"] = _candidate_db

# Safety belt: refuse to run if the resolved DB doesn't look like a test
# DB. Catches the contamination class of bug where TEST_DATABASE_URL
# accidentally points at prod (typo, copy-paste, env-var leak from a
# parent shell).
_resolved_db = os.environ["DATABASE_URL"]
_dbname = _resolved_db.rsplit("/", 1)[-1].partition("?")[0]
if not _dbname.endswith("_test"):
    raise RuntimeError(
        f"Refusing to run tests against database {_dbname!r} "
        f"(URL: {_resolved_db}). The test conftest TRUNCATEs "
        f"library_tracks / voice_profiles / voice_notes / etc. — "
        f"running it against prod would wipe real data. Set "
        f"TEST_DATABASE_URL to a database whose name ends with '_test', "
        f"or unset it to auto-derive 'domovoi_test' from "
        f"DATABASE_URL."
    )


def _tcp_reachable(url: str) -> bool:
    """The same cheap probe as ``_db_reachable`` below, on a URL string
    (settings aren't built yet here)."""
    try:
        host_port = url.split("@", 1)[1].split("/", 1)[0]
        host, _, port_s = host_port.rpartition(":")
        with socket.create_connection((host, int(port_s)), timeout=1.0):
            return True
    except (OSError, ValueError, IndexError):
        return False


# Under pytest-xdist (`pytest -n N`) every worker runs on its own copy of
# the lane resolved above — `domovoi8_test` becomes `domovoi8_gw3_test` for
# worker gw3 — made from it on demand and reused (domovoi/tests/xdist_db.py).
# A serial run never gets here: it uses the lane itself, as it always has.
from domovoi.tests import xdist_db as _xdist_db  # noqa: E402  (imports nothing of domovoi)
from domovoi.tests import machine_slot as _machine_slot  # noqa: E402

# Every git a test runs (throwaway repositories) skips fsync and background
# housekeeping (dev disk load, DEV-DISK-LOAD.md item 3).
_machine_slot.quiet_git_env()

if _xdist_db.worker_id() is not None:
    os.environ["DATABASE_URL"] = _xdist_db.worker_database_url(
        _resolved_db, create=_tcp_reachable(_resolved_db)
    )
    _resolved_db = os.environ["DATABASE_URL"]
    _dbname = _resolved_db.rsplit("/", 1)[-1].partition("?")[0]
    assert _dbname.endswith("_test"), _dbname  # worker copies keep the suffix

import pytest
import pytest_asyncio
from sqlalchemy import text

# Contract D21, at import time too: the internet answer must not shape the
# suite. ``domovoi.config`` builds ``settings`` (the followers of the answer,
# and HF_HUB_OFFLINE under never) when it is first imported, from the
# process environment and ``domovoi/.env`` — and an ft run in a worktree
# writes ``INTERNET_ACCESS=never`` into that .env. So: drop any
# INTERNET_ACCESS the shell exported, shadow the .env with an empty value
# while settings are built, and drop it again, so nothing at runtime sees an
# answer pinned in the environment (the autouse fixture below pins the
# policy itself to unset for every test).
for _key in [k for k in os.environ if k.upper() == "INTERNET_ACCESS"]:
    os.environ.pop(_key, None)
_hf_hub_offline_before = os.environ.get("HF_HUB_OFFLINE")
os.environ["INTERNET_ACCESS"] = ""
try:
    from domovoi.config import settings
finally:
    os.environ.pop("INTERNET_ACCESS", None)
if os.environ.get("HF_HUB_OFFLINE") != _hf_hub_offline_before:  # belt and braces
    if _hf_hub_offline_before is None:
        os.environ.pop("HF_HUB_OFFLINE", None)
    else:
        os.environ["HF_HUB_OFFLINE"] = _hf_hub_offline_before
# A domovoi/.env naming a folder inside the real ~/.domovoi (VOICE_MODELS_DIR=…)
# would still aim the settings there: the same folder under the temp home.
for _name in type(settings).model_fields:
    _moved = _home_isolation.relocate(getattr(settings, _name))
    if _moved is not None:
        setattr(settings, _name, _moved)
from domovoi.db.session import SessionLocal, engine

# Per-test truncation set for the fresh V001 baseline. This is the CHURNED
# data — everything a test can write. Deliberately NOT truncated:
#   * reference/seed tables (client_greetings, voices, wake_words,
#     mpd_rooms, document_sessions, model_jobs) — seeded by the baseline or
#     managed by the tests that exercise them directly;
#   * `plugins` and `registered_values` — registry data owned by core boot /
#     plugin registration, not by individual tests.
TABLES_TO_TRUNCATE = [
    # The house's Docker identity and adoption decisions (V106).
    "house_identity",
    "docker_adoptions",
    # Whole-house backups made (V099).
    "house_backups",
    # The household's recipes (V100).
    "recipes",
    # The guest Wi-Fi card and the screens that show it (V096).
    "guest_wifi",
    "guest_wifi_screens",
    # Friend Houses (V066, V067): friends, friend files, requests, the epoch.
    "friend_houses_friends",
    "friend_houses_invites",
    "friend_houses_requests",
    "friend_houses_state",
    "friend_houses_pq_log",  # V103: allowances without the hybrid protocol
    "friend_houses_messages",
    "friend_houses_spaces",
    "friend_houses_space_ops",
    "friend_houses_space_items",
    "friend_houses_blocked",
    "friend_houses_ended",  # V128
    # V117: no foreign key, so no CASCADE reaches it; a goodbye left by one
    # test made store.address_clash refuse the next test's friend statement
    # (test_pq_hybrid_db, CI on ce87abe32).
    "friend_houses_goodbyes",
    # Plugin mail (V084); they cascade from the friend row too.
    "friend_houses_plugin_pairs",
    "friend_houses_plugin_outbox",
    "friend_houses_plugin_inbox",
    "friend_houses_plugin_sender",
    # Fast transfer (V098): the per-friend rows cascade from the friend;
    # the attempt log and the daily counts don't.
    "friend_houses_direct_friends",
    "friend_houses_direct_attempts",
    "friend_houses_direct_usage",
    "timers",
    # The fires ledger (V018). A fire one test left in a room made the next
    # test's "cancel the timer" there an acknowledgement ("Okay.", nothing
    # deleted: test_cancel_removes_row in CI, 2026-12-04).
    "timer_fire_deliveries",
    "timer_fires",
    "timer_own_only_rooms",
    # The owner's "say it like" changes (V027); the defaults are a data file.
    "pronunciations",
    "pronunciations_changed",
    "library_tracks",
    # Generic media-acquisition queue.
    "media_acquisitions",
    "sessions",
    "intents_log",
    "conversation_log",
    # Forgets waiting to be told to plugins (V079, SDK 1.18).
    "voice_history_forgets",
    "calendar_events",
    # Calendars by link and phones' shared calendars (V055).
    "calendar_sources",
    # Phones' calendar keys and tombstones (V057).
    "calendar_phones",
    "voice_notes",
    "connectivity_events",
    "voice_profiles",
    "voice_denylist",
    "web_search_prefs",
    "memories",
    "favorites",
    "people",
    # Playlists. Listed AFTER library_tracks so the CASCADE-via-FK from
    # library_tracks doesn't have to do the work twice (truncating
    # playlist_tracks directly is faster than depending on a cascade from
    # library_tracks since the CASCADE on the playlist_tracks FK to
    # library_tracks is the only inbound edge).
    "playlists",
    "playlist_tracks",
    # Per-room media play history (event data, like intents_log /
    # conversation_log).
    "media_plays",
    # Two-way drop-in call audit rows (event data).
    "dropin_calls",
    # Plugin repositories' pinned ids (V081, M6).
    "plugin_repo_pins",
    # Media understanding (V078): the catalogue and everything worked out
    # about it (media_items CASCADEs to the result tables), the excluded
    # folders, faces. media_runner_state keeps its one seeded row.
    "media_items",
    "media_libraries",
    "media_excluded",
    "face_groups",
    "face_denylist",
    # Spoken audio (podcasts + audiobooks + resume positions).
    # playback_positions FKs people (ON DELETE CASCADE) and podcast_episodes
    # FKs podcast_subscriptions (ON DELETE CASCADE); RESTART IDENTITY CASCADE
    # handles the ordering, but list children first for clarity.
    "playback_positions",
    "podcast_episodes",
    "podcast_subscriptions",
    "audiobooks",
    # News. Children first (news_items / news_briefings / topic_feeds all FK
    # news_topics / news_feeds / people); RESTART IDENTITY CASCADE handles
    # ordering, but list them explicitly for clarity.
    "news_items",
    "news_briefings",
    "topic_feeds",
    "news_topics",
    "news_feeds",
    # Admin auth (single-row credential + bearer sessions) — test state for
    # the auth suite, never reference data.
    "admin_auth",
    "admin_sessions",
    # Satellite WS pairing rows (V002) — test state, never reference data.
    "satellite_pairings",
    # Satellite inventory rows (V003) — adoption/type metadata written by
    # tests, never reference data.
    "satellites",
    "satellite_link_events",  # V131
    # The house's rooms (V073) and which hear each other.
    "room_hear_links",
    "rooms",
    # Which rooms the household's default wake word still applies to (V054).
    "room_wake_words",
    # Printers and scanners (V033) and their job log. print_limits is a
    # seeded single row; the printing tests reset it themselves.
    "print_jobs",
    "scan_jobs",
    # What the scan reader read from scans (V065).
    "scan_reads",
    "scan_read_pages",
    "printer_room_defaults",
    "printers",
    # Co-editing (V042): shared state, edits and version history.
    "collab_snapshots",
    "collab_updates",
    "collab_docs",
    # Household lists (V048). The migration seeds To-do and Shopping; a
    # test that needs them puts them back (test_lists_handler.seed_defaults).
    "list_items",
    "lists",
    # Listening history (V051): every player's songs, and whose a room's
    # music is (event data).
    "music_listens",
    "music_room_listeners",
    # What ListenBrainz said about the library (V056; fetched data).
    "artist_similarity",
    "artist_similarity_lookups",
    "recording_popularity",
    # Library tools (V058): duplicates kept, copies moved to the trash.
    "library_duplicate_keeps",
    "library_trash",
    # Groups (V060): named groups and the shared queues.
    "room_group_rooms",
    "room_groups",
    "shared_queue_rooms",
    "shared_queues",
    # Listen along (V089): the phones listening to a room's music.
    "music_listeners",
    # Announcements held for a call (V127).
    "held_announcements",
    # Routines (V097) and their run log.
    "routine_runs",
    "routines",
    # Phone backup (V101): limits, phones, folders, the manifest, uploads.
    "phone_backup_uploads",
    "phone_backup_files",
    "phone_backup_folders",
    "phone_backup_devices",
    "phone_backup_limits",
    # Kids' room listen-in (V102): the listen log, parents, kids' rooms.
    "kids_listen_log",
    "kids_room_parents",
    "kids_rooms",
    # Calls (V114): each person's ringing choices.
    "call_prefs",
]


def _db_reachable() -> bool:
    """Cheap TCP probe of the DB host:port. Avoids spinning up asyncio or touching
    the shared SQLAlchemy engine during test collection (which could poison the
    connection pool with connections bound to a throwaway event loop).
    """
    url = settings.database_url
    try:
        tail = url.split("@", 1)[1]
        host_port = tail.split("/", 1)[0]
        host, _, port_s = host_port.rpartition(":")
        port = int(port_s)
    except Exception:
        return False
    try:
        with socket.create_connection((host, port), timeout=1.0):
            return True
    except OSError:
        return False


_DB_OK = _db_reachable()

requires_db = pytest.mark.skipif(
    not _DB_OK,
    reason="Postgres not reachable at DATABASE_URL — start with `docker compose up -d postgres flyway`.",
)


def fast_path_winner(transcript: str) -> str | None:
    """Replicate the router's normalization + band-ordered fast-path scan
    WITHOUT dispatching — the §13.2 collision-corpus dry run. Returns the
    winning handler's name, or None when nothing fast-paths (the utterance
    would fall through to LLM tool routing). DB-free by construction, so a
    routing assertion built on it can never hide behind ``requires_db``.

    Imports lazily so conftest doesn't load the whole handler registry
    for every test module that never touches routing.
    """
    from domovoi.handlers import HANDLERS
    from domovoi.router import _LEADING_FILLER_RE

    t = transcript.lower().strip().rstrip(".,!?")
    t = _LEADING_FILLER_RE.sub("", t)
    for handler in HANDLERS:
        for fp in handler.fast_paths:
            if fp.pattern.match(t):
                return handler.name
    return None


_FH_BASELINE: list = []


@pytest.fixture(autouse=True)
def _the_servers_main_leaves_nothing_behind():
    """A test that calls a server's real ``main()`` asks for the queued log
    handlers and the off-loop program start, which are process-wide: put the
    standard ones back, or later tests in the same worker get them."""
    import asyncio
    import subprocess

    from domovoi import log_offload

    names = ("create_subprocess_exec", "create_subprocess_shell")
    standard = [(owner, name, getattr(owner, name))
                for owner in (asyncio, asyncio.subprocess) for name in names]
    posix_spawn = getattr(subprocess, "_USE_POSIX_SPAWN", None)
    yield
    for owner, name, function in standard:
        setattr(owner, name, function)
    if posix_spawn is not None:
        subprocess._USE_POSIX_SPAWN = posix_spawn
    log_offload.stop()
    log_offload._requested = False


@pytest.fixture(autouse=True)
def _forget_voice_model_fit():
    """What was seen about the voice models fitting, and which rooms heard
    "getting ready", never carries from one test to the next."""
    from domovoi import interim, model_fit

    model_fit.reset()
    interim.reset_said()
    yield


@pytest.fixture(autouse=True)
def _test_client_is_at_home(monkeypatch):
    """Starlette's TestClient gives its peer as a word, not an address, which
    the outside gate rightly treats as outside (domovoi/outside_gate.py).
    Tests stand at home unless they give an address of their own. Only here:
    the server has no such exception."""
    from domovoi import outside_gate

    real = outside_gate.peer_address

    def peer_address(conn):
        host = real(conn)
        return "127.0.0.1" if host == "testclient" else host

    monkeypatch.setattr(outside_gate, "peer_address", peer_address)
    outside_gate.reset()


@pytest.fixture(autouse=True)
def _reset_friend_houses_state():
    """Every module-level container, lock and stateful object of
    domovoi.friend_houses goes back to how it stood at import after each
    test (domovoi/tests/fh_state_reset.py). Test-side only: three CI
    failures on 2026-12-17 were state one test left for the next (a goodbye
    row, clashing addresses, hybrid._HOUSE). The guard test
    test_friend_houses_state_reset.py fails on anything it doesn't cover."""
    if not _FH_BASELINE:
        from domovoi.tests.fh_state_reset import Baseline

        _FH_BASELINE.append(Baseline())
    yield
    _FH_BASELINE[0].restore()


@pytest.fixture(autouse=True)
def _no_remembered_settings(monkeypatch, tmp_path_factory):
    """The last values read from a settings file (domovoi/settings_file.py)
    and the copy a house keeps (domovoi/remembered_settings.py) are one
    test's own."""
    from domovoi import remembered_settings, settings_file

    settings_file.forget()
    remembered_settings.forget()
    monkeypatch.setenv("DOMOVOI_REMEMBERED_DIR", str(tmp_path_factory.mktemp("remembered")))


@pytest.fixture(autouse=True)
def _no_earlier_decoder_deaths():
    """The plugin decoders' record of recent deaths is module-wide, and two
    deaths close together charge nobody: a crash an earlier test caused must
    not excuse this one's."""
    iso = sys.modules.get("domovoi.plugins_runtime.isolated")
    if iso is not None:
        iso._DEATHS.clear()
    yield


@pytest.fixture(autouse=True)
def _isolate_admin_config_dir(tmp_path, monkeypatch):
    """Point the admin-auth config dir (setup-code.txt home) at a tmp
    dir for EVERY test. The core lifespan's first-run hook writes the
    setup code whenever no admin credential exists — without this,
    any test that enters the app lifespan would drop files into the
    developer's real ~/.domovoi."""
    from domovoi import admin_auth

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path / "domovoi-config")


@pytest.fixture(autouse=True)
def _isolate_update_state(tmp_path, monkeypatch):
    """Same idea for the update unit's files: a test that pulls must not
    record a prev_sha in the developer's real ~/.domovoi/update, and the
    version panel must not report a real host's last update. Nor may a
    real domovoi-update.service on the machine running pytest (a Linux
    server that has it installed) flip every restart test into update
    mode: the unit search path points at an empty dir unless a test sets
    its own. A restart one test accepted is not under way in the next
    (self_restart._REQUEST), or every later restart and pull is refused."""
    from domovoi import self_restart

    monkeypatch.setattr(settings, "update_state_dir", str(tmp_path / "update-state"))
    monkeypatch.setattr(
        settings, "update_result_file", str(tmp_path / "update-unit" / "last-result.json")
    )
    monkeypatch.setattr(self_restart, "_UNIT_DIRS", (str(tmp_path / "no-systemd-units"),))
    monkeypatch.setattr(self_restart, "_REQUEST", None)
    # Nor the wake phrases one test's house had.
    ollama = sys.modules.get("domovoi.clients.ollama")
    if ollama is not None:
        monkeypatch.setattr(ollama, "_WAKE_PHRASES", None)
    # Nor is one room's upgrade, which would hold the next test's pull.
    main = sys.modules.get("domovoi.main")
    if main is not None:
        monkeypatch.setattr(main.app.state, "satellite_upgrades", {}, raising=False)


@pytest.fixture(autouse=True)
def _isolate_command_captures(tmp_path, monkeypatch):
    """Opt-in command recordings (domovoi/command_captures.py) land under a
    tmp dir for EVERY test: a test that routes a voice turn in a room some
    other test opted in must never write household-speech-shaped files
    into the developer's real ~/.domovoi/captures."""
    monkeypatch.setattr(settings, "command_captures_dir", str(tmp_path / "command-captures"))


@pytest.fixture(autouse=True)
def _friend_houses_quick_retries_off(monkeypatch):
    """Friend Houses' quick retries after a failed delivery or fast-transfer
    CAPS (+30 s, +90 s; Testing r24) are off unless a test turns them on:
    a test's fake friend that can't be reached would otherwise sleep them
    out in every suite that drains its background work. Fresh counts too."""
    from domovoi.friend_houses import direct_service, messages

    monkeypatch.setattr(messages, "QUICK_RETRY_SEC", ())
    monkeypatch.setattr(messages, "_FAILS", {})
    monkeypatch.setattr(messages, "_QUICK", {})
    monkeypatch.setattr(direct_service, "CAPS_RETRY_SEC", ())
    monkeypatch.setattr(direct_service, "_CAPS_RETRY", {})
    from domovoi.friend_houses import friending

    monkeypatch.setattr(friending, "QUICK_RETRY_SEC", ())
    monkeypatch.setattr(friending, "_QUICK_FAILS", {})
    monkeypatch.setattr(friending, "_QUICK", {})


@pytest.fixture(autouse=True)
def _ai_memory_unknown(tmp_path, monkeypatch):
    """A test machine's own memory never decides whether AI can be turned
    on (domovoi/ai_memory.py; CI's runners have 16 GB, under the line). A
    test that wants an answer points MEMINFO at its own file."""
    from domovoi import ai_memory

    monkeypatch.setattr(ai_memory, "MEMINFO", tmp_path / "no-meminfo")


@pytest.fixture(autouse=True)
def _internet_answer_unset():
    """Every test starts with the internet answer UNSET (today's
    behaviour), whatever the machine says: a stray ``domovoi/.env`` (an ft
    run in a worktree writes one) or an ``INTERNET_ACCESS`` exported in
    the developer's shell must never flip the suite (contract D21). A test
    that wants an answer nests ``egress.override_policy("never")``; the
    innermost wins. ``read_policy`` tests pass ``env_path=`` / ``environ=``
    and bypass this."""
    from domovoi import egress

    with egress.override_policy(""):
        yield


@pytest_asyncio.fixture
async def _collab_scratch_stopped():
    yield
    workers = sys.modules.get("web.backend.collab.workers")
    if workers is None:
        return
    if workers._scratch_loop is asyncio.get_running_loop():
        await workers.stop_scratch()


@pytest.fixture(autouse=True)
def _no_scratch_worker_left(request):
    """An async test that started co-editing's scratch worker (a child
    process) stops it while its loop is still open, as the server's shutdown
    does. Left running, its pipes were closed by the collector in some later
    test: "Event loop is closed" in that shard, and the warning's allocations
    landed inside another test's memory measurement."""
    if inspect.iscoroutinefunction(getattr(request, "function", None)):
        request.getfixturevalue("_collab_scratch_stopped")


@pytest.fixture(autouse=True)
def _announce_pace_fresh():
    """No test starts with another test's announcements counted against the
    pace (domovoi/phone_voice.py, round 7 R7-CHAT-6): it is per process,
    and a run sends far more than a household's minute would."""
    import sys

    pv = sys.modules.get("domovoi.phone_voice")
    if pv is not None:
        pv.TYPED_ANNOUNCE_LIMITER.reset()
        pv.TYPED_ANNOUNCE_HOUSE_LIMITER.reset()
    yield


@pytest.fixture(autouse=True)
def _not_shutting_down():
    """No test starts inside a shutdown. A core lifespan teardown (every
    TestClient that enters the app leaves it again) marks the process as
    shutting down (domovoi/lifecycle.py), and from then on the timer
    delivery pops nothing and claims no room — which is right for a core
    that is stopping, and wrong for the next test in the same process."""
    from domovoi import lifecycle

    lifecycle.reset()
    yield
    lifecycle.reset()


@pytest.fixture(autouse=True)
def _no_house_names():
    """No test starts knowing another test's rooms or people by name (the
    intercom's "tell <name> …", domovoi/handlers/shared/house_names.py),
    and none reads them in the background: a test that wants names calls
    ``house_names.remember`` (or the handler reads them on its turn)."""
    from domovoi.handlers.shared import house_names

    def _reset() -> None:
        house_names._NAMES.update(rooms={}, people={}, at=float("inf"), task=None)

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _mpd_clients_rebound():
    """A test that REBINDS the MPD client cache (``mpd._clients = {...}``,
    common in the handler tests) never hands its fakes to the next test in
    the process: the module's own dict is put back afterwards. Without it a
    later test asking for "kitchen" got an earlier test's fake player, one
    that never tells the room playout of a pause (test_room_sound failed
    only after test_music_other_artist on the same worker)."""
    from domovoi.clients import mpd

    own = mpd._clients
    yield
    if mpd._clients is not own:
        mpd._clients = own


@pytest.fixture(autouse=True)
def _no_groups():
    """No test starts with another test's groups or shared queues
    (domovoi/music_groups.py keeps them in memory, as the core does)."""
    from domovoi import music_groups, music_listeners

    def _reset() -> None:
        # Not mirrored to the database unless a test turns it back on
        # (music_groups.PERSIST): unit tests share one test database. The
        # phones listening along (music_listeners.PERSIST) likewise.
        music_groups.reset(persist=False)
        music_listeners.reset(persist=False)
        web_groups = sys.modules.get("web.backend.api.music_groups")
        if web_groups is not None:
            web_groups.forget()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _no_routine_words():
    """No test starts with another test's routine names in the routines
    handler's fast paths (domovoi/routines/triggers.py keeps them in
    memory, as the core does)."""
    from domovoi.routines import triggers

    triggers.clear()
    yield
    triggers.clear()


@pytest.fixture(autouse=True)
def _no_cooking_sessions():
    """No test starts in another test's cooking session (domovoi/recipes/
    cooking.py keeps them in memory, as the core does)."""
    from domovoi.recipes import cooking

    cooking.clear()
    yield
    cooking.clear()


def _armed_loop_watchdog() -> bool:
    """Stand down a real loop watchdog a test left armed; whether it did."""
    lw = sys.modules.get("domovoi.loop_watchdog")
    if lw is None or (lw._ACTIVE is None and not lw._INSTALLED):
        return False
    if lw._ACTIVE is not None:
        lw._ACTIVE.stop()
    lw._ACTIVE, lw._INSTALLED = None, False
    return True


#: A test still running this long says so on the worker's stderr (it reaches
#: the CI log, like faulthandler's dump at 300 s), so a hang names its test.
SLOW_TEST_NOTE_SEC = 240


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    import threading

    def note() -> None:
        try:
            os.write(2, f"\n[slow test] {item.nodeid} still running after {SLOW_TEST_NOTE_SEC} s\n".encode())
        except OSError:
            pass

    timer = threading.Timer(SLOW_TEST_NOTE_SEC, note)
    timer.daemon = True
    timer.start()
    try:
        return (yield)
    finally:
        timer.cancel()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """No test may arm the real loop watchdog (domovoi/loop_watchdog.py
    install()): it writes the ready note and the faulthandler file under
    the real ~/.domovoi and leaves a thread watching the worker for every
    later test. A test that calls main() stubs install(); one that tests
    install() itself monkeypatches its home, _ACTIVE and _INSTALLED. Looked
    at once every fixture is torn down (monkeypatch undone): what is still
    armed is stood down, and the test errors."""
    result = yield
    if _armed_loop_watchdog():
        raise AssertionError(
            f"{item.nodeid} armed the real loop watchdog (loop_watchdog.install): stub "
            "it, or monkeypatch its home, _ACTIVE and _INSTALLED")
    return result


async def _lock_holders() -> str:
    """Every other session on this database, for a lock timeout's message:
    which one holds what the TRUNCATE waited for."""
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(text(
                "SELECT pid, state, application_name, now() - xact_start, left(query, 300) "
                "FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid()"
            ))).all()
    except Exception as e:  # noqa: BLE001 — the timeout is the error; this is extra
        return f"(sessions unreadable: {e})"
    return "; ".join(f"pid {r[0]} {r[1]} {r[2]!r} in a transaction for {r[3]}: {r[4]!r}" for r in rows) or "none"


# ─── db_session: empty only what a test wrote (dev disk load, 2026-12-03) ──
#
# A TRUNCATE gives every table it names (and their indexes) new files on
# disk and writes WAL, even when the table was already empty: TRUNCATE of
# all 58 tables before every test made the test Postgres write 130 GB in 5
# days (design-notes DEV-DISK-LOAD.md, item 1). Most tests write to a few
# tables, so one query asks which tables have rows and only those are
# truncated. "The tables" is the list plus every table its CASCADE reaches
# (one that references a listed table), so nothing a full TRUNCATE would
# have emptied is left behind; a sequence whose table is already empty but
# that was used (a row added, then deleted) is restarted, as RESTART
# IDENTITY would have. If the plan can't be read, the full TRUNCATE runs.

_TRUNCATE_PLAN: tuple[list[str], dict[str, list[str]]] | None = None


async def _truncate_plan(conn) -> tuple[list[str], dict[str, list[str]]]:
    """(every table the full TRUNCATE ... CASCADE reaches, {table: the
    sequences it owns}), from the database's own catalog; once per
    process (the schema doesn't change during a run)."""
    global _TRUNCATE_PLAN
    if _TRUNCATE_PLAN is None:
        tables = [r[0] for r in (await conn.execute(text(
            "WITH RECURSIVE reach(oid) AS ("
            "  SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            "   WHERE n.nspname = 'public' AND c.relname = ANY(:names)"
            "  UNION"
            "  SELECT con.conrelid FROM pg_constraint con JOIN reach r ON con.confrelid = r.oid"
            "   WHERE con.contype = 'f'"
            ") SELECT oid::regclass::text FROM reach ORDER BY 1"
        ), {"names": TABLES_TO_TRUNCATE})).all()]
        seqs: dict[str, list[str]] = {}
        for tbl, seq in (await conn.execute(text(
            "SELECT d.refobjid::regclass::text, s.oid::regclass::text FROM pg_class s "
            "JOIN pg_depend d ON d.objid = s.oid AND d.classid = 'pg_class'::regclass "
            " AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') "
            "WHERE s.relkind = 'S' AND d.refobjid::regclass::text = ANY(:tables)"
        ), {"tables": tables})).all():
            seqs.setdefault(tbl, []).append(seq)
        _TRUNCATE_PLAN = (tables, seqs)
    return _TRUNCATE_PLAN


async def _empty_what_was_written(conn) -> None:
    """TRUNCATE the tables that have rows (with RESTART IDENTITY CASCADE,
    as before) and restart the used sequences of the rest."""
    try:
        tables, seqs = await _truncate_plan(conn)
    except Exception:  # noqa: BLE001 — a catalog we can't read: the old way
        await conn.execute(text(f"TRUNCATE {', '.join(TABLES_TO_TRUNCATE)} RESTART IDENTITY CASCADE"))
        return
    has_rows = (await conn.execute(text(
        "SELECT ARRAY[" + ", ".join(f"EXISTS (SELECT 1 FROM {t})" for t in tables) + "]"
    ))).scalar_one()
    dirty = [t for t, rows in zip(tables, has_rows) if rows]
    if dirty:
        await conn.execute(text(f"TRUNCATE {', '.join(dirty)} RESTART IDENTITY CASCADE"))
    all_seqs = [q for t in tables if t not in dirty for q in seqs.get(t, [])]
    if all_seqs:
        used = (await conn.execute(text(
            "SELECT format('%I.%I', schemaname, sequencename)::regclass::text FROM pg_sequences "
            "WHERE last_value IS NOT NULL "
            "AND format('%I.%I', schemaname, sequencename)::regclass::text = ANY(:seqs)"
        ), {"seqs": all_seqs})).scalars().all()
        for q in used:
            await conn.execute(text(f"ALTER SEQUENCE {q} RESTART"))


@pytest.fixture(autouse=True)
def _no_podcast_feed_precheck(monkeypatch):
    """A podcast subscribe reads the feed first (POD-07), which here would
    reach for the internet; the tests that pin it turn it back on with the
    fetch stubbed (test_web_board_fixes.py)."""
    try:
        from web.backend.api import podcasts
    except Exception:  # noqa: BLE001 — no web backend in this run
        return
    monkeypatch.setattr(podcasts, "FEED_PRECHECK", False)


@pytest_asyncio.fixture
async def db_session():
    """Fresh session per test: what an earlier test wrote is emptied first
    (_empty_what_was_written)."""
    try:
        async with engine.begin() as conn:
            await _empty_what_was_written(conn)
    except Exception as e:
        # A worker's copy has a lock timeout (xdist_db.WORKER_LOCK_TIMEOUT):
        # an earlier test left a transaction open. Say whose, instead of
        # the bare timeout.
        if "lock timeout" not in str(e):
            raise
        raise RuntimeError(
            "db_session: the TRUNCATE waited too long for a lock, so an earlier test in this worker "
            f"left a transaction open. Other sessions: {await _lock_holders()}"
        ) from e
    async with engine.begin() as conn:
        # The Home location (domovoi/home_location.py) starts unset; the rest
        # of household_settings keeps the rows its migrations seeded.
        await conn.execute(text("DELETE FROM household_settings WHERE key = 'home_location'"))
    from domovoi import home_location

    home_location._remember(None)
    async with SessionLocal() as s:
        yield s
        await s.rollback()
    await _back_to_pre_setup()


async def _back_to_pre_setup() -> None:
    """Leave the house as it was found: no admin. Every other table a test
    wrote waits for the next ``db_session`` to empty it, but an admin row
    changes what the NEXT test may do even when that test never asks for
    the database: it ends the pre-setup grace, so every device-tier route
    (``/api/devices/register`` first) answers 401. The chat tests that
    register their own device (chat_devices.DeviceTestClient) take no
    db_session and failed together, "X-Device-Token or admin session
    required", whenever test_calls' or test_kids_room's web-route test (or
    test_house_facts' recordings test) was the last db_session test their
    xdist worker ran before them (CI #160). The same three deletes as
    admin_auth.reset_admin, and only when there is something to delete
    (most tests leave no admin; a DELETE of nothing still writes WAL)."""
    async with engine.begin() as conn:
        claimed = (await conn.execute(text(
            "SELECT EXISTS (SELECT 1 FROM admin_auth) OR EXISTS (SELECT 1 FROM admin_sessions) "
            "OR EXISTS (SELECT 1 FROM admin_phone_grants)"
        ))).scalar_one()
        if claimed:
            await conn.execute(text("DELETE FROM admin_sessions"))
            await conn.execute(text("DELETE FROM admin_phone_grants"))
            await conn.execute(text("DELETE FROM admin_auth"))


# ─── pytest -n (pytest-xdist) and the known-failures summary ────────────────
#
# `pytest -n N` runs the suite on N worker processes, each on its own copy of
# the lane database (above, and domovoi/tests/xdist_db.py). What a database
# per worker can't separate is marked in the test modules:
#
#   bash_harness  a whole bash harness (scripts/linux/tests/test-*.sh) run
#                 under Git Bash: 15-70 minutes on one worker, which would
#                 set the wall time of the whole parallel run. Deselected
#                 under -n; scripts/dev/run-linux-harness.sh runs them in a
#                 Linux container in a minute or two (beside the pytest run).
#   xdist_group   tests that share something outside their process and so
#                 must not overlap each other run on one worker, in turn:
#                 "pg-roles" — the modules that create or drop plugin roles
#                 (roles belong to the Postgres server, not to a database);
#                 "tmp-domovoi-req-core" — the two tests of the satellite
#                 image's requirements filter, which uses a fixed /tmp file.
#                 Groups need --dist loadgroup, so that is what -n means
#                 here unless --dist is given.
#
# A serial run (no -n) runs everything, exactly as before.


# The bash_harness tests a worker left out, for the controller's summary.
_HARNESS_DESELECTED = pytest.StashKey[list]()
# Set when DOMOVOI_FAIL_ON_NEW_ONLY turned an all-known-failures run's exit
# status to 0, for the summary to say so.
_ONLY_KNOWN = pytest.StashKey[bool]()


def pytest_collection_modifyitems(config, items):
    if _xdist_db.worker_id() is None:
        return
    drop = [item for item in items if item.get_closest_marker("bash_harness")]
    if drop:
        config.hook.pytest_deselected(items=drop)
        items[:] = [item for item in items if not item.get_closest_marker("bash_harness")]
    config.stash[_HARNESS_DESELECTED] = [item.nodeid for item in drop]


def pytest_sessionfinish(session):
    # A worker tells the controller what it left out (xdist's workeroutput);
    # every worker leaves out the same tests.
    workeroutput = getattr(session.config, "workeroutput", None)
    if workeroutput is not None:
        workeroutput["domovoi_harness_deselected"] = session.config.stash.get(_HARNESS_DESELECTED, [])
        return
    # CI's opt-in (known_failures.FAIL_ON_NEW_ONLY_ENV): only known failures
    # → exit 0. Any other non-zero status (a usage or collection error, an
    # interrupted run) stands, and the repo-root conftest's home guard runs
    # after this (trylast) and can still fail the run.
    from domovoi.tests import known_failures

    if os.environ.get(known_failures.FAIL_ON_NEW_ONLY_ENV) != "1":
        return
    if session.exitstatus != pytest.ExitCode.TESTS_FAILED:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and known_failures.only_known(reporter.stats):
        session.exitstatus = pytest.ExitCode.OK
        session.config.stash[_ONLY_KNOWN] = True


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    got = getattr(node, "workeroutput", {}).get("domovoi_harness_deselected")
    if got:
        node.config.stash[_HARNESS_DESELECTED] = got


def pytest_configure(config):
    # Every pytest process (the run and each -n worker) runs at low CPU and
    # IO priority, unless DOMOVOI_TEST_FULL_PRIORITY=1 (machine_slot).
    _machine_slot.lower_priority()
    if _xdist_db.worker_id() is None and not config.option.collectonly:
        # With DOMOVOI_TEST_SLOT=on, one pytest run at a time on this
        # machine (machine_slot): waits, saying who holds the slot. Off by
        # default, and never in CI.
        _machine_slot.take_slot(say=lambda line: print(line, file=sys.stderr, flush=True))
    if _xdist_db.worker_id() is not None:
        # The controller chose loadgroup below; a worker reads --dist from the
        # command line, so it is told (it tags each grouped test's id with its
        # group, which is what the controller schedules by).
        if getattr(config, "workerinput", {}).get("domovoi_loadgroup"):
            config.option.loadgroup = True
        return
    # A broken known-failures list stops the run before it starts, rather
    # than after the last test.
    from domovoi.tests import known_failures

    try:
        known_failures.load()
    except (ValueError, OSError) as exc:  # tomllib.TOMLDecodeError is a ValueError
        raise pytest.UsageError(f"domovoi/tests/known_failures.toml: {exc}") from None
    # `-n` alone gives xdist's `load`, which ignores xdist_group; `loadgroup`
    # is `load` that keeps each group on one worker. An explicit --dist wins.
    explicit = any(a == "--dist" or a.startswith("--dist=") for a in config.invocation_params.args)
    if getattr(config.option, "numprocesses", None) and getattr(config.option, "dist", None) == "load" and not explicit:
        config.option.dist = "loadgroup"


def pytest_sessionstart(session):
    # Before any worker starts: will N workers fit in the server's
    # connections? (Postgres is shared with every other run on the box.)
    # And is N kind to one disk? (machine_slot.disk_line)
    workers = getattr(session.config.option, "numprocesses", None)
    if _xdist_db.worker_id() is not None or not workers or workers < 2:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    disk = _machine_slot.disk_line(workers)
    if disk and reporter is not None and not _machine_slot.in_ci():
        reporter.write_line(disk, yellow=True)
    if not _DB_OK:
        return
    warning = _xdist_db.connection_warning(os.environ["DATABASE_URL"], workers)
    if warning and reporter is not None:
        reporter.write_line(warning, yellow=True, bold=True)


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node):
    if node.config.getvalue("dist") == "loadgroup":
        node.workerinput["domovoi_loadgroup"] = True


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if _xdist_db.worker_id() is not None:
        return
    from domovoi.tests import known_failures

    known_failures.summarize(terminalreporter)
    if config.stash.get(_ONLY_KNOWN, False):
        terminalreporter.write_line(
            f"{known_failures.FAIL_ON_NEW_ONLY_ENV}=1: every failure is a known one, so the exit status is 0",
            yellow=True,
        )
    left_out = config.stash.get(_HARNESS_DESELECTED, [])
    if left_out:
        terminalreporter.write_line(
            f"pytest -n left out {len(left_out)} bash_harness test(s) "
            f"({', '.join(n.rsplit('::', 1)[-1] for n in left_out)}): run the harnesses "
            f"with scripts/dev/run-linux-harness.sh all",
            yellow=True,
        )


@pytest.fixture(autouse=True)
def _quiet_hours_off_unless_asked(monkeypatch):
    """Quiet hours (domovoi/quiet_hours.py) are on by default, 22:00-07:00
    on the machine's own clock, so an announcement test run at night would
    see its notice held back. Off for every test; a test about quiet hours
    turns them on itself (or passes its own settings and clock)."""
    from domovoi.config import settings

    monkeypatch.setattr(settings, "quiet_hours_enabled", False)
