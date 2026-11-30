"""Recent problems (Settings → System → Health): the in-memory buffer of the
last warnings and errors (``domovoi/recent_problems.py``), the core's admin
read, the web's merge (``web/backend/api/recent_problems.py``) and the
opt-in section of "Report a problem".

DB-free: the buffers are driven with records made here, the core and web
apps through ASGI with the auth primitives faked (``install_fake_db``), and
the core hop of the web's merge is replaced at ``get_admin``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

import web.backend.api.help as help_api
from domovoi import admin_auth, recent_problems
from domovoi.help_desk import diagnostics, troubleshoot
from domovoi.help_desk.facts import LiveFacts
from domovoi.log_privacy import MASK, said
from domovoi.main import app as core_app
from domovoi.recent_problems import LINE_MAX, ProblemBuffer
from domovoi.tests.auth_testkit import COOKIE, bearer, install_fake_db, make_request
from web.backend.api import recent_problems as web_problems
from web.backend.main import app as web_app

# The shapes test_log_privacy.py proves blanked in the log file.
TOKEN = "hh-SECRET-TOKEN-1234"
LEAKY = [
    f'"GET /api/files/raw?path=a.pdf&device_token={TOKEN} HTTP/1.1" 401',
    f'127.0.0.1:5 - "WebSocket /ws/state?token={TOKEN}" [accepted]',
    f"auth: Authorization: Bearer {TOKEN}",
    f"pairing_token={TOKEN}, room=kitchen",
    f"client_secret={TOKEN} password={TOKEN} api_key={TOKEN}",
]
ADMIN = "admin-token"


def _logger(buf: ProblemBuffer, name: str = "test.recent_problems") -> logging.Logger:
    """A logger feeding only ``buf``, so nothing else in the run lands in it."""
    lg = logging.getLogger(name)
    lg.handlers = [buf]
    lg.propagate = False
    lg.setLevel(logging.DEBUG)
    return lg


def _real_logger(name: str) -> logging.Logger:
    """A logger on the process's real path (the record factory, then the
    root's handlers, this process's buffer among them), at WARNING whatever
    level the run set the root to. Never under ``test.recent_problems``,
    which :func:`_logger` stops from propagating."""
    lg = logging.getLogger(name)
    lg.handlers = []
    lg.propagate = True
    lg.setLevel(logging.WARNING)
    return lg


def _record(msg: str, *args: Any, level: int = logging.WARNING, exc_info: Any = None) -> logging.LogRecord:
    # Made directly, past the record factory log_privacy installs, so the
    # buffer's own scrub is what is under test.
    return logging.LogRecord("test.raw", level, __file__, 1, msg, args or None, exc_info)


# ─── The buffer ───────────────────────────────────────────────────────────


def test_only_warnings_and_above_are_kept_newest_first() -> None:
    buf = ProblemBuffer()
    lg = _logger(buf)
    lg.debug("chatter")
    lg.info("more chatter")
    lg.warning("disk is filling")
    lg.error("mpd died in %s", "room 2")
    lg.critical("out of memory")
    lines = buf.lines()
    assert [ln["level"] for ln in lines] == ["CRITICAL", "ERROR", "WARNING"]
    assert lines[1]["message"] == "mpd died in room 2"
    assert lines[1]["logger"] == "test.recent_problems"
    when = datetime.fromisoformat(lines[0]["at"])
    assert when.tzinfo is not None and when.utcoffset().total_seconds() == 0
    assert buf.lines(limit=1) == lines[:1]


def test_the_buffer_keeps_only_the_newest_n() -> None:
    buf = ProblemBuffer(capacity=5)
    lg = _logger(buf)
    for i in range(12):
        lg.warning("problem %d", i)
    assert [ln["message"] for ln in buf.lines()] == [f"problem {i}" for i in range(11, 6, -1)]
    assert recent_problems.payload(buffer=buf)["max"] == 5


# ─── A line said again is one line (2026-11-29) ───────────────────────────
#
# One plugin's warning every 20-30 seconds was burying the real errors.


def _at(rec: logging.LogRecord, minute: int) -> logging.LogRecord:
    rec.created = datetime(2026, 11, 29, 12, minute, tzinfo=timezone.utc).timestamp()
    return rec


def test_a_line_said_again_counts_on_the_one_line() -> None:
    buf = ProblemBuffer()
    buf.handle(_at(_record("noisy plugin: feed slow"), 0))
    buf.handle(_at(_record("disk is filling"), 1))
    for minute in range(2, 38):
        buf.handle(_at(_record("noisy plugin: feed slow"), minute))
    lines = buf.lines()
    assert [(ln["message"], ln["count"]) for ln in lines] == [("noisy plugin: feed slow", 37), ("disk is filling", 1)]
    noisy = lines[0]
    assert noisy["first_at"].startswith("2026-11-29T12:00:00")
    assert noisy["last_at"].startswith("2026-11-29T12:37:00") and noisy["at"] == noisy["last_at"]
    assert lines[1]["first_at"] == lines[1]["last_at"] == lines[1]["at"]


def test_the_same_words_from_another_logger_are_another_line() -> None:
    buf = ProblemBuffer()
    buf.handle(_record("timed out"))
    other = _record("timed out")
    other.name = "test.other"
    buf.handle(other)
    buf.handle(_record("timed out"))
    assert sorted((ln["logger"], ln["count"]) for ln in buf.lines()) == [("test.other", 1), ("test.raw", 2)]


def test_the_cap_counts_distinct_lines() -> None:
    buf = ProblemBuffer(capacity=3)
    for _ in range(50):
        buf.handle(_record("noisy"))
    for i in range(3):
        buf.handle(_record("problem %d", i))
    # The noisy line is the oldest distinct one: three new lines push it out,
    # its fifty repeats never took any room.
    assert [ln["message"] for ln in buf.lines()] == ["problem 2", "problem 1", "problem 0"]
    buf.handle(_record("problem 0"))
    buf.handle(_record("fresh"))
    assert [(ln["message"], ln["count"]) for ln in buf.lines()] == [
        ("fresh", 1), ("problem 0", 2), ("problem 2", 1)]


@pytest.mark.asyncio
async def test_the_merge_carries_the_count_and_copy_and_the_report_say_it(monkeypatch) -> None:
    buf = ProblemBuffer()
    for minute in (0, 5, 9):
        buf.handle(_at(_record("noisy plugin: feed slow"), minute))
    monkeypatch.setattr(recent_problems, "BUFFER", buf)
    core_doc = {"max": 200, "lines": [
        # A core from before the count: one line, said once.
        {"at": "2026-11-29T12:07:00.000+00:00", "level": "ERROR", "logger": "domovoi.x", "message": "old core"},
        {"at": "2026-11-29T12:08:00.000+00:00", "level": "WARNING", "logger": "domovoi.y", "message": "again",
         "count": 4, "first_at": "2026-11-29T12:01:00.000+00:00", "last_at": "2026-11-29T12:08:00.000+00:00"},
    ]}

    async def up(path, timeout=10.0, headers=None):
        return 200, core_doc

    monkeypatch.setattr(web_problems, "get_admin", up)
    out = await web_problems.merged(_Req())
    got = [(ln["process"], ln["message"], ln["count"], ln["first_at"][11:16], ln["last_at"][11:16])
           for ln in out["lines"]]
    assert got == [("web", "noisy plugin: feed slow", 3, "12:00", "12:09"),
                   ("core", "again", 4, "12:01", "12:08"),
                   ("core", "old core", 1, "12:07", "12:07")]
    text = web_problems.as_text(out["lines"]).splitlines()
    assert text[0].endswith("test.raw: noisy plugin: feed slow (×3 since 2026-11-29T12:00:00.000+00:00)")
    assert text[2].endswith("domovoi.x: old core")
    report = diagnostics.build(_facts(), [], host="Linux", recent_problems=out["lines"])
    assert "noisy plugin: feed slow (×3 since 2026-11-29T12:00:00.000+00:00)" in report
    assert "domovoi.y: again (×4 since 2026-11-29T12:01:00.000+00:00)" in report


def test_each_line_is_cut() -> None:
    buf = ProblemBuffer()
    lg = _logger(buf)
    lg.error("x" * 5000)
    msg = buf.lines()[0]["message"]
    assert len(msg) == LINE_MAX and msg.endswith("…")


def test_a_cut_never_leaves_half_a_credential() -> None:
    """Scrubbed BEFORE the cut: a token straddling the limit is blanked
    whole, not cut to a prefix the scrub no longer recognises."""
    buf = ProblemBuffer(line_max=60)
    buf.handle(_record("x" * 40 + f" device_token={TOKEN}"))
    msg = buf.lines()[0]["message"]
    assert "SECRET" not in msg and "hh-" not in msg


@pytest.mark.parametrize("line", LEAKY)
def test_credentials_are_blanked_even_past_the_record_factory(line: str) -> None:
    buf = ProblemBuffer()
    buf.handle(_record(line))
    buf.handle(_record("%s", line))
    buf.handle(_record("sent token=%s", TOKEN))
    for ln in buf.lines():
        assert TOKEN not in ln["message"], ln
        assert MASK in ln["message"]


def test_an_exception_adds_its_last_line_scrubbed() -> None:
    buf = ProblemBuffer()
    try:
        raise RuntimeError(f"refused ?device_token={TOKEN}")
    except RuntimeError:
        import sys

        buf.handle(_record("request failed", level=logging.ERROR, exc_info=sys.exc_info()))
    msg = buf.lines()[0]["message"]
    assert msg.startswith("request failed | RuntimeError: refused ?device_token=")
    assert TOKEN not in msg


def test_what_people_said_shows_as_a_word_count() -> None:
    root = logging.getLogger()
    old = root.level
    root.setLevel(logging.INFO)
    try:
        buf = ProblemBuffer()
        _logger(buf).warning("declined %r", said("play the secret song now"))
        assert buf.lines()[0]["message"] == "declined <5 words>"
    finally:
        root.setLevel(old)


def test_install_is_idempotent_on_root_and_uvicorn() -> None:
    buf = ProblemBuffer()
    try:
        recent_problems.install(buf)
        recent_problems.install(buf)
        for name in ("", "uvicorn"):
            assert logging.getLogger(name).handlers.count(buf) == 1
    finally:
        for name in ("", "uvicorn"):
            logging.getLogger(name).removeHandler(buf)


def test_a_record_reaching_two_loggers_is_kept_once() -> None:
    buf = ProblemBuffer()
    rec = _record("seen twice")
    buf.handle(rec)
    buf.handle(rec)
    assert len(buf.lines()) == 1


def test_both_processes_install_it() -> None:
    """Importing either main attached this process's buffer."""
    assert recent_problems.BUFFER in logging.getLogger().handlers


def test_nothing_unredacted_gets_into_the_process_buffer() -> None:
    """Through the real logging path (the record factory, the root
    handler): every line the buffer holds is free of the token."""
    lg = _real_logger("test_real_path.privacy")
    for line in LEAKY:
        lg.warning(line)
        lg.warning("%s", line)
    lg.warning("pairing_token=%s", TOKEN)
    held = recent_problems.BUFFER.lines()
    assert any(ln["logger"] == "test_real_path.privacy" for ln in held)
    assert all(TOKEN not in ln["message"] for ln in held)


# ─── The core's route ─────────────────────────────────────────────────────


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


PATHS = [(core_app, "/v1/admin/health/recent-problems"), (web_app, "/api/health/recent-problems")]
PATH_IDS = ["core", "web"]


@pytest.fixture
def no_core(monkeypatch):
    async def down(path, timeout=10.0, headers=None):
        return 0, None

    monkeypatch.setattr(web_problems, "get_admin", down)


@pytest.mark.asyncio
@pytest.mark.parametrize(("app", "path"), PATHS, ids=PATH_IDS)
async def test_both_routes_are_closed_before_setup(monkeypatch, no_core, app, path) -> None:
    """No pre-setup grace: before an admin exists nobody on the network
    reads the house's warning lines."""
    install_fake_db(monkeypatch, admin=False)
    async with _client(app) as c:
        assert (await c.get(path)).status_code == 501


@pytest.mark.asyncio
@pytest.mark.parametrize(("app", "path"), PATHS, ids=PATH_IDS)
async def test_both_routes_take_only_the_admin_bearer(monkeypatch, no_core, app, path) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token="device-token")
    async with _client(app) as c:
        assert (await c.get(path)).status_code == 401
        assert (await c.get(path, headers={"X-Device-Token": "device-token"})).status_code == 401
        c.cookies.set(COOKIE, ADMIN)
        assert (await c.get(path)).status_code == 403          # the cookie alone renders, never reads this
    async with _client(app) as c:
        assert (await c.get(path, headers=bearer(ADMIN))).status_code == 200


@pytest.mark.asyncio
async def test_the_core_route_answers_its_lines(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    _real_logger("test_real_path.core").warning("core route check")
    async with _client(core_app) as c:
        r = await c.get("/v1/admin/health/recent-problems", params={"limit": 1}, headers=bearer(ADMIN))
    assert r.status_code == 200
    body = r.json()
    assert body["max"] == recent_problems.MAX_LINES and len(body["lines"]) == 1
    assert set(body["lines"][0]) == {"at", "level", "logger", "message", "count", "first_at", "last_at"}


def test_both_routes_wear_the_security_read_gate() -> None:
    from domovoi.tests.route_walk import iter_route_contexts

    def gates(app, path):
        for rc in iter_route_contexts(app.routes):
            if getattr(rc, "path", None) == path:
                out, stack = set(), [rc.dependant]
                while stack:
                    for dep in stack.pop().dependencies:
                        if dep.call is not None:
                            out.add(dep.call)
                        stack.append(dep)
                return out
        raise AssertionError(path)

    for app, path in PATHS:
        calls = gates(app, path)
        assert admin_auth.require_admin_security_read in calls
        for weaker in (admin_auth.require_admin_read, admin_auth.require_device_read, admin_auth.require_device):
            assert weaker not in calls


# ─── The web's merge ──────────────────────────────────────────────────────


def _Req():  # noqa: N802 — reads like the class it stands in for
    return make_request()


@pytest.mark.asyncio
async def test_the_merge_works_with_the_core_down(monkeypatch) -> None:
    buf = ProblemBuffer()
    buf.handle(_record("web-side problem"))
    monkeypatch.setattr(recent_problems, "BUFFER", buf)

    async def down(path, timeout=10.0, headers=None):
        return 0, None

    monkeypatch.setattr(web_problems, "get_admin", down)
    out = await web_problems.merged(_Req())
    assert out["core"] == "unreachable"
    assert [(ln["process"], ln["message"]) for ln in out["lines"]] == [("web", "web-side problem")]


@pytest.mark.asyncio
async def test_the_merge_tags_sorts_and_scrubs_the_core_lines(monkeypatch) -> None:
    buf = ProblemBuffer()
    rec = _record("web at noon")
    rec.created = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc).timestamp()
    buf.handle(rec)
    monkeypatch.setattr(recent_problems, "BUFFER", buf)
    core_doc = {"max": 200, "lines": [
        {"at": "2026-11-28T12:30:00.000+00:00", "level": "ERROR", "logger": "domovoi.x",
         "message": f"later, leaked device_token={TOKEN}"},
        {"at": "2026-11-28T11:00:00.000+00:00", "level": "WARNING", "logger": "domovoi.y", "message": "earlier"},
        {"at": 5, "level": "WARNING", "logger": "bad", "message": "not a line"},
        "nonsense",
    ]}

    async def up(path, timeout=10.0, headers=None):
        assert path == web_problems.CORE_PATH
        return 200, core_doc

    monkeypatch.setattr(web_problems, "get_admin", up)
    out = await web_problems.merged(_Req())
    assert out["core"] == "ok"
    assert [(ln["process"], ln["message"].split(",")[0]) for ln in out["lines"]] == [
        ("core", "later"), ("web", "web at noon"), ("core", "earlier")]
    assert TOKEN not in str(out)
    assert (await web_problems.merged(_Req(), limit=2))["lines"][1]["process"] == "web"
    text = web_problems.as_text(out["lines"])
    assert text.splitlines()[1].startswith("2026-11-28T12:00:00.000+00:00 web WARNING test.raw: web at noon")


@pytest.mark.asyncio
async def test_a_core_that_refuses_is_unavailable_not_unreachable(monkeypatch) -> None:
    monkeypatch.setattr(recent_problems, "BUFFER", ProblemBuffer())

    async def old_core(path, timeout=10.0, headers=None):
        return 404, {"detail": "Not Found"}

    monkeypatch.setattr(web_problems, "get_admin", old_core)
    out = await web_problems.merged(_Req())
    assert out == {"lines": [], "max": recent_problems.MAX_LINES, "core": "unavailable"}


# ─── Report a problem ─────────────────────────────────────────────────────


LINES = [{"at": "2026-11-28T12:30:00.000+00:00", "process": "core", "level": "ERROR",
          "logger": "domovoi.mpd", "message": "kitchen player died at 192.168.1.44"}]


def _facts() -> LiveFacts:
    return LiveFacts(version="1.5.0", internet="always", ai_on=False, rooms=[], plugins=[])


def test_the_report_section_is_there_only_when_lines_are_given() -> None:
    plain = diagnostics.build(_facts(), [], host="Linux")
    assert diagnostics.RECENT_PROBLEMS_HEADING not in plain
    with_lines = diagnostics.build(_facts(), [], host="Linux", recent_problems=LINES)
    assert diagnostics.RECENT_PROBLEMS_HEADING in with_lines
    assert "core ERROR domovoi.mpd: kitchen player died at" in with_lines
    # The report's own last pass runs over them too.
    assert "192.168.1.44" not in with_lines and "[address]" in with_lines
    empty = diagnostics.build(_facts(), [], host="Linux", recent_problems=[])
    assert "no warnings or errors since Domovoi last started" in empty


def test_the_report_carries_at_most_the_newest_fifty() -> None:
    many = [dict(LINES[0], message=f"problem {i}") for i in range(80)]
    out = diagnostics.build(_facts(), [], host="Linux", recent_problems=many)
    assert "problem 49" in out and "problem 50" not in out


@pytest.fixture
def report_state(monkeypatch):
    """The report's reads, fixed; returns what the merge was asked."""
    asked: list[Any] = []

    async def empty_list(*a, **k):
        return []

    async def state(*a, **k):
        return troubleshoot.State()

    async def facts(*a, **k):
        return _facts()

    async def merged(request, limit=None):
        asked.append(limit)
        return {"lines": LINES, "max": 200, "core": "ok"}

    monkeypatch.setattr(help_api, "_rooms", empty_list)
    monkeypatch.setattr(help_api, "_plugins", empty_list)
    monkeypatch.setattr(help_api, "gather_state", state)
    monkeypatch.setattr(help_api, "gather_facts", facts)
    monkeypatch.setattr(help_api, "known_for", empty_list)
    monkeypatch.setattr(web_problems, "merged", merged)
    return asked


@pytest.mark.asyncio
@pytest.mark.parametrize(("ticked", "admin", "included"), [
    (True, True, True), (True, False, False), (False, True, False), (False, False, False),
])
async def test_the_report_includes_the_lines_only_when_an_admin_ticks_it(
    monkeypatch, report_state, ticked, admin, included,
) -> None:
    async def is_admin(_request):
        return admin

    # The report's other admin-only parts follow caller_is_admin; this box
    # follows the security tier (a signed-in admin only, never before setup).
    monkeypatch.setattr(help_api, "caller_is_admin", is_admin)
    monkeypatch.setattr(help_api, "request_is_proven_admin", is_admin)
    body = help_api.ReportBody(include_recent_problems=ticked)
    text = (await help_api.report(body, _Req()))["text"]
    assert (diagnostics.RECENT_PROBLEMS_HEADING in text) is included
    assert ("domovoi.mpd" in text) is included
    assert report_state == ([diagnostics.RECENT_PROBLEMS_MAX] if included else [])


@pytest.mark.asyncio
async def test_the_box_is_ignored_before_setup_and_for_the_cookie_alone(monkeypatch, report_state) -> None:
    """Before setup (and on the cookie alone) caller_is_admin is True for
    the report's other parts, but the box follows the security tier, as
    GET /api/health/recent-problems does: no lines."""
    install_fake_db(monkeypatch, admin=False)
    body = help_api.ReportBody(include_recent_problems=True)
    text = (await help_api.report(body, _Req()))["text"]
    assert diagnostics.RECENT_PROBLEMS_HEADING not in text and report_state == []
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    text = (await help_api.report(body, make_request(cookies={COOKIE: ADMIN})))["text"]
    assert diagnostics.RECENT_PROBLEMS_HEADING not in text and report_state == []
    text = (await help_api.report(body, make_request(headers=bearer(ADMIN))))["text"]
    assert diagnostics.RECENT_PROBLEMS_HEADING in text and report_state == [diagnostics.RECENT_PROBLEMS_MAX]
