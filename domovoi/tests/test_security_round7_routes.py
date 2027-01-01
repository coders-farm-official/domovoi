"""Security review round 7, route tier: the fixes that have no older home.

* R7-ROUTE-5: the open plugin lists keep each plugin's source repo, the
  core's error text, what its workers say and the update answers (repo
  names, release notes) for an admin; ``purge-preview`` is an admin read.
* R7-ROUTE-7: the audiobook download is a device read.
* R7-ROUTE-8: the credential-less add-by-URL path (same-site header, no
  playlist, a fixed log line), and the open question it raised: does the
  FastAPI we pin refuse a JSON-body route called with no Content-Type, or
  with ``text/plain``? (A page on another site can send either without a
  preflight.)
* R7-ROUTE-10: ``.env`` line injection through Unicode line separators,
  the two-save attack included.
* R7-ROUTE-11: answers carry fixed sentences, never exception text.
* R7-ROUTE-12: the failed-login ceiling and a paired caller.
* R7-ROUTE-16: ``/v1/alive`` no longer names the pid.

DB-free: the auth primitives are faked (``install_fake_db``) and anything
past a gate that would reach Postgres is replaced in memory.
"""

from __future__ import annotations

import errno
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from domovoi import admin_auth, config_env_writer
from domovoi import main as core_main
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import COOKIE, HEADER, bearer, install_fake_db
from domovoi.tests.route_walk import iter_route_contexts
from domovoi.tests.test_route_auth_matrix import _dependency_calls
from web.backend.main import app as web_app

ADMIN = "admin-token"
DEVICE = "device-token"
XRW = {"X-Requested-With": "domovoi-tests"}


def _core() -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=core_app, raise_app_exceptions=False),
        base_url="http://test",
    )


def _web() -> TestClient:
    return TestClient(web_app, headers=XRW)


def _gates(app: Any, method: str, path: str) -> list[Any]:
    for rc in iter_route_contexts(app.routes):
        if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or set()):
            return list(_dependency_calls(getattr(rc, "dependant", None)))
    raise AssertionError(f"{method} {path} is not a route")


# ─── R7-ROUTE-8: what FastAPI does with a body that isn't declared JSON ──


class _Body(BaseModel):
    room_id: str
    url: str


def _mini() -> FastAPI:
    app = FastAPI()

    @app.post("/write")
    async def write(body: _Body) -> dict[str, str]:
        return {"room_id": body.room_id}

    return app


JSON_TEXT = b'{"room_id": "kitchen", "url": "https://media.example.org/item/1"}'


def test_the_pinned_fastapi_refuses_a_json_body_with_no_content_type() -> None:
    """The answer to R7-ROUTE-8's open question, pinned: at the FastAPI we
    lock (0.139, ``strict_content_type`` on by default) a model-bodied
    route parses the body as JSON only when the request SAYS it is JSON.
    No Content-Type (what ``fetch(url, {body: new Blob([...])})`` sends
    cross-site, with no preflight) and ``text/plain`` (a string body) are
    both 422 before the handler runs. If this ever fails, an older FastAPI
    is installed (pyproject floors it at 0.115, which parsed a body with
    no Content-Type as JSON): every open core write then needs its own
    same-site check."""
    c = TestClient(_mini())
    assert c.post("/write", content=JSON_TEXT, headers={"Content-Type": "application/json"}).status_code == 200
    r = c.post("/write", content=JSON_TEXT)
    assert "content-type" not in {k.lower() for k in r.request.headers}
    assert r.status_code == 422
    assert c.post("/write", content=JSON_TEXT, headers={"Content-Type": "text/plain"}).status_code == 422
    assert c.post(
        "/write", content=JSON_TEXT, headers={"Content-Type": "application/x-www-form-urlencoded"}
    ).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/v1/admin/music/add-by-url", "/v1/host/media-changed"])
async def test_the_cores_open_writes_refuse_a_body_that_isnt_declared_json(path, monkeypatch) -> None:
    """The same on the real core: the open add-by-URL path and a loopback
    host route answer 422 to a cross-site shaped body."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    async with _core() as c:
        for headers in ({}, {"Content-Type": "text/plain"}):
            r = await c.post(path, content=JSON_TEXT, headers={**XRW, **headers})
            assert r.status_code == 422, (path, headers, r.text)


# ─── R7-ROUTE-8: a guest's add by URL ──────────────────────────────────


@pytest.fixture
def guest_queue(monkeypatch):
    """An install past setup; a URL every fulfiller claims; the queue and
    the intent log in memory."""
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    admin_auth.URL_FETCH_LIMITER._hits.clear()
    seen: dict[str, Any] = {"enqueued": [], "logged": []}

    async def enqueue(_s, **kw):
        seen["enqueued"].append(kw)
        return SimpleNamespace(outcome="enqueued", user_message="Queued",
                               acquisition=SimpleNamespace(id=1), duplicate_of_id=None)

    class _Log:
        def __init__(self, _s):
            pass

        async def log(self, **kw):
            seen["logged"].append(kw)

    class _Result:
        def scalar_one(self) -> int:
            return 0

    class _Session:
        async def execute(self, *_a, **_k):
            return _Result()

    @asynccontextmanager
    async def scope():
        yield _Session()

    async def safe(*_a, **_k):
        return None

    monkeypatch.setattr(core_main.ACQUISITIONS, "enqueue", enqueue)
    monkeypatch.setattr(core_main.ACQUISITIONS, "url_allowed_by_fulfillers", lambda _u: True)
    monkeypatch.setattr("domovoi.db.repositories.IntentLogRepository", _Log)
    monkeypatch.setattr(core_main, "session_scope", scope)
    monkeypatch.setattr("domovoi.egress.internet_turned_off", lambda: False)
    monkeypatch.setattr("domovoi.net_safety.acheck_outbound_url", safe)
    return seen


BODY = {"room_id": "kitchen", "url": "https://media.example.org/item/1",
        "title": "words the guest chose", "attach_to_playlist_id": 7}


@pytest.mark.asyncio
async def test_a_guests_add_by_url_needs_the_same_site_header(guest_queue) -> None:
    async with _core() as c:
        r = await c.post("/v1/admin/music/add-by-url", json=BODY)
        assert r.status_code == 403
        assert r.json()["detail"] == admin_auth.GUEST_CROSS_SITE_DETAIL
    assert guest_queue["enqueued"] == []
    # Refused before the per-source limiter was spent.
    assert not any(admin_auth.URL_FETCH_LIMITER._hits.values())


@pytest.mark.asyncio
async def test_a_guest_never_attaches_to_a_playlist_or_writes_its_words(guest_queue) -> None:
    async with _core() as c:
        r = await c.post("/v1/admin/music/add-by-url", json=BODY, headers=XRW)
        assert r.status_code == 200, r.text
    [kw] = guest_queue["enqueued"]
    assert kw["attach_to_playlist_id"] is None
    assert kw["requested_by"] == "web:guest"
    [line] = guest_queue["logged"]
    assert line["room_id"] == "" and line["transcript"] == "[ui] add by url (guest)"
    assert "words the guest chose" not in str(line)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["household", "admin"])
async def test_a_paired_caller_keeps_its_playlist_and_its_line(guest_queue, who) -> None:
    headers = {HEADER: DEVICE} if who == "household" else bearer(ADMIN)
    async with _core() as c:
        # A credential header forces a preflight: no same-site header needed.
        r = await c.post("/v1/admin/music/add-by-url", json=BODY, headers=headers)
        assert r.status_code == 200, r.text
    [kw] = guest_queue["enqueued"]
    assert kw["attach_to_playlist_id"] == 7
    [line] = guest_queue["logged"]
    assert line["room_id"] == "kitchen" and "words the guest chose" in line["transcript"]


# ─── R7-ROUTE-5: the plugin lists ───────────────────────────────────────


def _host_row(monkeypatch) -> None:
    from web.backend.plugin_host import HOST

    row = {
        "name": "Secret", "version": "1.0.0", "publisher": "x", "license": "MIT",
        "enabled": True, "bundled": False, "install_source": "github",
        "source_ref": "https://github.com/someone/private-repo@v1.0.0",
        "status": "load_error", "last_error": "ImportError at /home/alex/.domovoi/plugins/x",
        "installed_at": None, "updated_at": None, "manifest": {},
    }
    monkeypatch.setattr(HOST, "rows", {"secret": row})


def test_the_web_plugin_list_keeps_repos_errors_and_notes_for_an_admin(monkeypatch) -> None:
    from domovoi.plugins_runtime.update_check import PLUGIN_ERROR_OPEN
    from web.backend.api import plugins as plugins_api

    _host_row(monkeypatch)
    asked: list[Any] = []

    async def notes(headers=None):
        asked.append(headers)
        return {"secret": [{"worker": "w", "note": "paused at /home/alex"}]}

    monkeypatch.setattr(plugins_api, "_worker_notes", notes)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    c = _web()
    for headers in ({}, {HEADER: DEVICE}):
        [p] = c.get("/api/plugins", headers=headers).json()["plugins"]
        assert p["source_ref"] is None
        assert p["last_error"] == PLUGIN_ERROR_OPEN
        assert p["worker_notes"] == []
        assert p["status"] == "load_error"                  # still says it failed
    assert asked == []                                      # the core wasn't even asked
    for headers in (bearer(ADMIN), {"Cookie": f"{COOKIE}={ADMIN}"}):
        [p] = c.get("/api/plugins", headers=headers).json()["plugins"]
        assert p["source_ref"].endswith("private-repo@v1.0.0")
        assert p["last_error"].startswith("ImportError")
        assert p["worker_notes"] == [{"worker": "w", "note": "paused at /home/alex"}]
    # The caller's credential went on to the core, which decides there too.
    assert asked and all(h for h in asked)


def test_purge_preview_is_an_admin_read(monkeypatch) -> None:
    assert admin_auth.require_admin_read in _gates(web_app, "GET", "/api/plugins/{slug}/purge-preview")
    _host_row(monkeypatch)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    c = _web()
    assert c.get("/api/plugins/secret/purge-preview").status_code == 401
    assert c.get("/api/plugins/secret/purge-preview", headers={HEADER: DEVICE}).status_code == 401


@pytest.mark.asyncio
async def test_the_core_update_answers_are_an_admins(monkeypatch) -> None:
    from domovoi.plugins_runtime import update_check

    async def records():
        return []

    monkeypatch.setattr(update_check, "_records", records)
    monkeypatch.setattr(update_check.CHECKER, "view", lambda _r: {
        "plugins": {"secret": {"repo": "someone/private-repo", "notes": "release notes"}},
        "interval_sec": 1, "last_run_at": None, "rate_limited_until": None, "internet_off": False,
    })
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    async with _core() as c:
        for headers in ({}, {HEADER: DEVICE}):
            body = (await c.get("/v1/plugins/updates", headers=headers)).json()
            assert body["plugins"] == {} and body["details_hidden"] is True
            assert "private-repo" not in str(body)
        body = (await c.get("/v1/plugins/updates", headers=bearer(ADMIN))).json()
        assert body["plugins"]["secret"]["repo"] == "someone/private-repo"
        assert "details_hidden" not in body
    # Before setup everything is open anyway: the details too.
    install_fake_db(monkeypatch, admin=False)
    async with _core() as c:
        assert (await c.get("/v1/plugins/updates")).json()["plugins"]


@pytest.mark.asyncio
async def test_the_core_plugin_status_keeps_exception_text_for_an_admin(monkeypatch) -> None:
    """R7-RUNTIME-5 (folded into R7-ROUTE-5): the open status route used to
    return every worker's and startup hook's last exception text, uncut
    (a request URL with a key in it, a SQL statement). An open caller now
    reads a fixed "failed"; an admin the text, cut to 500 characters."""
    from domovoi.plugins_runtime.update_check import PLUGIN_ERROR_OPEN
    from domovoi.plugins_runtime.workers import WORKERS

    secret = "GET https://api.example.org/v1?key=SECRET123 failed " + "x" * 900
    row = SimpleNamespace(slug="secret", name="Secret", version="1.0.0", enabled=True,
                          status="active", last_error="boom at /home/alex/.domovoi")

    class _Result:
        def first(self):
            return row

    class _Session:
        async def execute(self, *_a, **_k):
            return _Result()

    @asynccontextmanager
    async def scope():
        yield _Session()

    monkeypatch.setattr(core_main, "session_scope", scope)
    monkeypatch.setattr(WORKERS, "status", lambda _slug: {
        "workers": [{"name": "poll", "state": "failing", "last_error": secret, "note": "paused: key rejected"},
                    {"name": "idle", "state": "ok", "last_error": None, "note": None}],
        "startup_hooks": [{"name": "boot", "state": "failed", "error": secret}],
    })
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    async with _core() as c:
        for headers in ({}, {HEADER: DEVICE}):
            body = (await c.get("/v1/plugins/secret/status", headers=headers)).json()
            assert "SECRET123" not in str(body) and "/home/alex" not in str(body)
            w, idle = body["workers"]
            assert w["last_error"] == PLUGIN_ERROR_OPEN and w["note"] is None
            assert idle["last_error"] is None                  # nothing failed: nothing said
            assert body["startup_hooks"][0]["error"] == PLUGIN_ERROR_OPEN
            assert body["last_error"] == PLUGIN_ERROR_OPEN
            assert w["state"] == "failing"                     # still says it is failing
        body = (await c.get("/v1/plugins/secret/status", headers=bearer(ADMIN))).json()
        w = body["workers"][0]
        assert w["last_error"].startswith("GET https://api.example.org") and len(w["last_error"]) == 500
        assert w["note"] == "paused: key rejected"
        assert len(body["startup_hooks"][0]["error"]) == 500
        assert body["last_error"] == "boom at /home/alex/.domovoi"


@pytest.mark.asyncio
async def test_plugin_details_visible_tiers(monkeypatch) -> None:
    from domovoi.plugins_runtime.update_check import plugin_details_visible
    from domovoi.tests.auth_testkit import make_request

    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    assert await plugin_details_visible(make_request()) is False
    assert await plugin_details_visible(make_request(headers={HEADER: DEVICE})) is False
    assert await plugin_details_visible(make_request(headers=bearer(ADMIN))) is True
    assert await plugin_details_visible(make_request(headers={"Cookie": f"{COOKIE}={ADMIN}"})) is True
    install_fake_db(monkeypatch, admin=False)
    assert await plugin_details_visible(make_request()) is True


# ─── R7-ROUTE-7: the audiobook download ────────────────────────────────


def test_the_audiobook_download_is_a_device_read(monkeypatch) -> None:
    # Loaded by URL (a download link): the media gate (R7F-WEB-2).
    assert admin_auth.require_device_media in _gates(web_app, "GET", "/api/audiobooks/{book_id}/download")
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    assert _web().get("/api/audiobooks/1/download").status_code == 401


@pytest.mark.asyncio
async def test_a_chapter_that_resolves_out_of_the_library_is_never_zipped(tmp_path, monkeypatch) -> None:
    """R7-MEDIA2-2, where symbolic links can't be made (Windows without the
    privilege; the real-link test in test_device_downloads_api.py runs on
    Linux): a chapter whose resolved path is outside AUDIOBOOKS_DIR is left
    out, and the zip reads the resolved file of the ones kept."""
    import io
    import pathlib
    import zipfile

    from domovoi.config import settings
    from web.backend.api import audiobooks

    books = tmp_path / "books"
    folder = books / "dune"
    folder.mkdir(parents=True)
    (folder / "ch1.mp3").write_bytes(b"one")
    (folder / "ch2.mp3").write_bytes(b"decoy")
    secret = tmp_path / "secret.env"
    secret.write_bytes(b"hunter2")
    monkeypatch.setattr(settings, "audiobooks_dir", str(books))
    real_resolve = pathlib.Path.resolve

    def resolve(self, strict=False):                 # ch2.mp3 "links" to the secret
        return real_resolve(secret if self.name == "ch2.mp3" else self, strict=strict)

    monkeypatch.setattr(pathlib.Path, "resolve", resolve)

    class _Result:
        def mappings(self):
            return self

        def first(self):
            return {"file_path": str(folder), "is_folder": True, "title": "Dune"}

    class _Session:
        async def execute(self, *_a, **_k):
            return _Result()

    @asynccontextmanager
    async def scope():
        yield _Session()

    monkeypatch.setattr(audiobooks, "session_scope", scope)
    resp = await audiobooks.download_book(1)
    body = b"".join([chunk async for chunk in resp.body_iterator])
    assert b"hunter2" not in body
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.namelist() == ["Dune/ch1.mp3"]
        # Compressed audio is stored, not deflated again, and reads back whole.
        assert [i.compress_type for i in zf.infolist()] == [zipfile.ZIP_STORED]
        assert zf.read("Dune/ch1.mp3") == b"one"


def test_the_folder_book_zip_is_streamed_never_built_on_disk() -> None:
    import inspect

    from web.backend.api import audiobooks

    src = inspect.getsource(audiobooks.download_book)
    assert "_zip_stream" in src and "NamedTemporaryFile" not in src


# ─── R7-ROUTE-10: .env line injection ──────────────────────────────────


LS, PS, NEL = " ", " ", "\u0085"


@pytest.mark.parametrize("ch", ["\n", "\r", "\v", "\f", "\x1c", "\x1d", "\x1e", NEL, LS, PS, "\x7f", "\x9f"])
def test_every_line_breaking_character_is_refused(ch) -> None:
    assert config_env_writer.control_character(f"x{ch}WAKE_TRAINER_IMAGE=evil") is not None


def test_no_character_splitlines_breaks_on_gets_through() -> None:
    for o in range(0x110000):
        ch = chr(o)
        if len(f"a{ch}b".splitlines()) > 1:
            assert config_env_writer.control_character(ch) is not None, hex(o)


def test_the_two_save_injection_is_refused(tmp_path) -> None:
    """The attack the review described: save 1 writes a value holding
    U+2028 as one line; save 2's re-read used to split it into real lines."""
    env = tmp_path / ".env"
    with pytest.raises(ValueError):
        config_env_writer.write_env_values({"bot_name": f"x{LS}WAKE_TRAINER_IMAGE=evil{LS}#"}, env)
    assert not env.exists()


def test_a_file_already_holding_a_separator_is_re_read_on_newlines_only(tmp_path) -> None:
    """Even a file someone wrote by hand with U+2028 in a value: the next
    save splits it on "\\n" only, so the separator never becomes a line."""
    env = tmp_path / ".env"
    smuggled = f'BOT_NAME="x{LS}WAKE_TRAINER_IMAGE=evil{LS}#"\nOTHER=1\n'
    env.write_bytes(smuggled.encode("utf-8"))
    config_env_writer.write_env_values({"bot_name": "Domovoi"}, env)
    text = env.read_bytes().decode("utf-8")
    assert text.split("\n") == ["BOT_NAME=Domovoi", "OTHER=1", ""]
    assert "WAKE_TRAINER_IMAGE" not in config_env_writer.env_file_keys(env)
    # A save of another key keeps a separator-bearing line whole, as one line.
    env.write_bytes(smuggled.encode("utf-8"))
    config_env_writer.write_env_values({"other": "2"}, env)
    lines = env.read_bytes().decode("utf-8").split("\n")
    assert lines[0] == f'BOT_NAME="x{LS}WAKE_TRAINER_IMAGE=evil{LS}#"' and lines[1] == "OTHER=2"
    assert "WAKE_TRAINER_IMAGE" not in config_env_writer.env_file_keys(env)


def test_writes_are_lf_and_crlf_files_still_read(tmp_path) -> None:
    env = tmp_path / ".env"
    env.write_bytes(b"# note\r\nBOT_NAME=a\r\n")
    config_env_writer.write_env_values({"bot_name": "b"}, env)
    assert env.read_bytes() == b"# note\nBOT_NAME=b\n"


def test_the_settings_registry_refuses_a_separator_too() -> None:
    from domovoi import config_schema

    spec = next(s for s in config_schema.EDITABLE_FIELDS if s.name == "bot_name")
    with pytest.raises(ValueError):
        config_schema.coerce_and_validate(spec, f"x{LS}y")


# ─── R7-ROUTE-11: fixed sentences, never exception text ────────────────


@pytest.mark.asyncio
async def test_health_never_answers_the_database_drivers_text(monkeypatch) -> None:
    @asynccontextmanager
    async def down():
        raise OSError("could not connect to server at 127.0.0.1:6432 as user domovoi")
        yield  # pragma: no cover

    monkeypatch.setattr(core_main, "session_scope", down)
    async with _core() as c:
        r = await c.get("/v1/health")
    assert r.status_code == 503
    assert r.json() == {"detail": "db unreachable"}


def test_os_errors_become_fixed_reasons() -> None:
    from web.backend.api.files_security import os_error_detail, os_error_reason

    full = OSError(errno.ENOSPC, "No space left on device", "/home/alex/.domovoi/x")
    assert os_error_reason(full) == "the disk is full"
    assert os_error_detail("couldn't save it", full) == "couldn't save it: the disk is full"
    assert os_error_reason(OSError(errno.EACCES, "denied", "/home/alex")) == "permission denied"
    assert os_error_reason(OSError("no errno at /home/alex")) == "a disk error"
    assert "/home/alex" not in os_error_detail("x", OSError(errno.EIO, "io", "/home/alex/f"))


def test_a_config_save_answers_a_fixed_sentence_for_a_disk_error() -> None:
    assert core_main._env_write_refusal(OSError("/home/alex/domovoi/.env: denied")) == (
        "couldn't save the settings"
    )
    # The writer's own refusal of a value (it names the setting) stays.
    msg = "bot_name: a .env value can't hold a control character ('\\n')"
    assert core_main._env_write_refusal(ValueError(msg)) == msg


@pytest.mark.parametrize("module, needle", [
    ("domovoi.main", 'detail=f"db unreachable: {e}"'),
    ("domovoi.main", 'f".env write failed: {e}"'),
    ("web.backend.api.files", 'detail=f"cannot list directory: {e}"'),
    ("web.backend.api.files", 'detail=f"copy failed: {e}"'),
    ("web.backend.api.music", "could not create upload dir {dest}: {e}"),
    ("web.backend.api.documents", "could not create documents_dir {top}: {e}"),
    ("web.backend.api.voices", 'detail=f"could not save model: {e}"'),
    ("web.backend.api.wake_words", 'detail=f"could not delete clip: {e}"'),
    ("web.backend.api.audiobooks", 'detail=f"reindex failed: {e}"'),
    ("web.backend.api.podcasts", 'detail=f"poll failed: {e}"'),
])
def test_the_listed_sites_no_longer_echo_the_exception(module, needle) -> None:
    import importlib
    import inspect

    assert needle not in inspect.getsource(importlib.import_module(module))


# ─── R7-ROUTE-12: the failed-login ceiling and a paired caller ─────────


@pytest.mark.asyncio
async def test_a_paired_caller_is_recognised_for_the_login_ceiling(monkeypatch) -> None:
    from domovoi.tests.auth_testkit import make_request

    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    assert await admin_auth.login_caller_is_paired(make_request()) is False
    assert await admin_auth.login_caller_is_paired(make_request(headers={HEADER: "wrong"})) is False
    assert await admin_auth.login_caller_is_paired(make_request(headers={HEADER: DEVICE})) is True
    assert await admin_auth.login_caller_is_paired(
        make_request(headers={"Cookie": f"{COOKIE}={ADMIN}"})
    ) is True


def test_a_tripped_ceiling_lets_a_paired_browser_sign_in(monkeypatch) -> None:
    b = admin_auth.LoginBackoff()
    monkeypatch.setattr(admin_auth, "LOGIN_BACKOFF", b)
    monkeypatch.setattr(admin_auth, "GLOBAL_LOGIN_MAX_FAILURES", 3)
    monkeypatch.setattr(admin_auth, "GLOBAL_LOGIN_RESERVE", 0)
    for i in range(3):
        b.record_failure(f"192.168.1.{100 + i}")
    from domovoi.tests.auth_testkit import make_request

    with pytest.raises(Exception) as e:
        admin_auth.enforce_login_backoff(make_request())
    assert getattr(e.value, "status_code", None) == 429
    assert admin_auth.enforce_login_backoff(make_request(), trusted=True) == "192.168.1.50"


# ─── R7-ROUTE-4: a person's news ───────────────────────────────────────


@pytest.mark.parametrize("path", [
    "/api/news/people/1/topics", "/api/news/topics/1/feeds",
    "/api/news/people/1/items", "/api/news/people/1/briefing",
])
def test_a_persons_news_needs_a_household_credential(path, monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    assert _web().get(path).status_code == 401
    assert _web().get(path, headers={HEADER: "wrong"}).status_code in (401, 429)


def test_the_news_category_list_stays_open() -> None:
    gates = _gates(web_app, "GET", "/api/news/categories")
    assert admin_auth.require_device_read not in gates and admin_auth.require_device not in gates


# ─── R7-VOICE-4: the voice opt-out list ────────────────────────────────


def test_the_voice_opt_out_list_is_a_household_read(monkeypatch) -> None:
    assert admin_auth.require_device_read in _gates(web_app, "GET", "/api/denylist")
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    assert _web().get("/api/denylist").status_code == 401


def test_the_opt_out_list_never_names_a_phones_device_id(monkeypatch) -> None:
    from datetime import datetime, timezone

    from web.backend.api import denylist as denylist_api

    when = datetime(2026, 11, 29, tzinfo=timezone.utc)

    class _Result:
        def all(self):
            return [(1, when, "opted out from room=phone-7f3a9c2e-1d44-4b8e-a1b2-c3d4e5f60718"),
                    (2, when, "opted out from room=kitchen"), (3, when, None),
                    (4, when, "opted out from room=headphone-x"),
                    (5, when, "an admin's note: phone-abc is Sam's")]

    class _Session:
        async def execute(self, *_a, **_k):
            return _Result()

    @asynccontextmanager
    async def scope():
        yield _Session()

    monkeypatch.setattr(denylist_api, "session_scope", scope)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)
    rows = _web().get("/api/denylist", headers={HEADER: DEVICE}).json()
    # Only the handler's own phone note is rewritten: a room id that merely
    # contains "phone-" and an admin's free text are left as written.
    assert [r["notes"] for r in rows] == [
        "opted out from room=phone", "opted out from room=kitchen", None,
        "opted out from room=headphone-x", "an admin's note: phone-abc is Sam's",
    ]
    assert "7f3a9c2e" not in str(rows)


def test_a_new_phone_opt_out_note_names_phone_not_the_device() -> None:
    import inspect

    from domovoi.handlers import voice_profile

    src = inspect.getsource(voice_profile)
    assert 'notes=f"opted out from room={ctx.room_id}"' not in src
    assert "'phone' if is_phone_room(ctx.room_id) else ctx.room_id" in src


def test_the_sign_in_route_lets_a_household_token_past_a_tripped_ceiling(monkeypatch) -> None:
    """End to end on the web's POST /api/auth/login: with the ceiling
    tripped by other addresses, a request without a credential is 429; the
    same request carrying the household token reaches the password check
    (here, an install with no password yet: 409, past the ceiling)."""
    from web.backend.api import auth as auth_api

    b = admin_auth.LoginBackoff()
    monkeypatch.setattr(admin_auth, "LOGIN_BACKOFF", b)
    monkeypatch.setattr(admin_auth, "GLOBAL_LOGIN_MAX_FAILURES", 3)
    monkeypatch.setattr(admin_auth, "GLOBAL_LOGIN_RESERVE", 0)
    for i in range(3):
        b.record_failure(f"192.168.1.{100 + i}")
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token=DEVICE)

    @asynccontextmanager
    async def scope():
        yield object()

    async def no_password(_s):
        return None

    async def no_lock(_s, **_kw):
        return None

    monkeypatch.setattr(auth_api, "session_scope", scope)
    monkeypatch.setattr(admin_auth, "get_password_hash", no_password)
    monkeypatch.setattr(admin_auth, "lock_password_row", no_lock)
    c = _web()
    body = {"password": "a wrong password", "label": "dashboard"}
    assert c.post("/api/auth/login", json=body).status_code == 429
    r = c.post("/api/auth/login", json=body, headers={HEADER: DEVICE})
    assert r.status_code == 409, r.text


HARNESS = "domovoi/tests/login_paired_header_harness.js"


def _login_headers(stored: dict[str, str]) -> dict[str, str]:
    import json
    import shutil
    import subprocess
    from pathlib import Path

    node = shutil.which("node")
    if node is None:
        pytest.fail("node is needed to run the shipped auth.js")
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run([node, str(root / HARNESS), str(root), json.dumps({"stored": stored})],
                         capture_output=True, text=True, timeout=60, check=True)
    data = json.loads(out.stdout)
    [post] = [p for p in data["posts"] if p["path"].endswith("/api/auth/login")]
    return post["headers"]


def test_the_dashboard_sign_in_sends_the_household_token() -> None:
    """R7-ROUTE-12, review: the shipped auth.js's Auth.login() carries the
    browser's household token, so a paired browser whose session ended is
    not held by the ceiling another LAN host trips."""
    token = "acorn-maple-river-thistle-harbor-quartz-willow-ember"
    headers = _login_headers({"domovoi-device-token": token})
    assert headers.get("X-Device-Token") == token
    assert headers.get("X-Requested-With")
    # No token, nothing sent; a token the server refused is not sent again.
    assert "X-Device-Token" not in _login_headers({})
    assert "X-Device-Token" not in _login_headers(
        {"domovoi-device-token": token, "domovoi-device-token-refused": token}
    )


# ─── R7-ROUTE-16: /v1/alive ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_alive_no_longer_names_the_pid() -> None:
    async with _core() as c:
        r = await c.get("/v1/alive")
    assert r.status_code == 200 and r.json() == {"alive": True}
