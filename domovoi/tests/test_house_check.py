""""Is my house OK?" (1.6.0, domovoi/house_check.py): the checks, the one
sentence, who hears what, the voice and typed answer with its offer, and the
two routes.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import house_check, typed_chat
from domovoi.house_check import ERR, IDLE, INFO, OK, WARN, Check
from domovoi.models import Context, Intent
from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db, web_client
from domovoi.tests.conftest import requires_db

ADMIN_TOKEN = "admin-token"
DEVICE_TOKEN = "device-token"


def _c(key: str, tone: str, problem: str | None = None, say: str | None = None) -> Check:
    return Check(key, key, tone, f"{key} text", say=say or f"{key} said.", problem=problem)


# ─── the one sentence ────────────────────────────────────────────────────

def test_everything_fine_is_one_short_sentence() -> None:
    lead, problems, notes = house_check.summary([_c("server", OK), _c("rooms", OK), _c("backup", IDLE)])
    assert (lead, problems, notes) == ("Everything looks fine.", [], [])


def test_problems_are_counted_and_named() -> None:
    one = house_check.summary([_c("rooms", WARN, "kitchen is offline"), _c("disk", OK)])
    assert one[0] == "One thing needs attention: kitchen is offline."
    two = house_check.summary([_c("rooms", WARN, "kitchen is offline"),
                               _c("disk", ERR, "the server's disk is almost full"), _c("speech", OK)])
    assert two[0] == ("Two things need attention: kitchen is offline and the server's disk is almost full.")
    three = house_check.summary([_c("a", WARN, "a"), _c("b", WARN, "b"), _c("c", ERR, "c")])
    assert three[0] == "Three things need attention: a, b and c."


def test_an_update_is_a_note_never_a_problem() -> None:
    upd = Check("update", "updates", INFO, "Domovoi 1.6.1 is available")
    lead, problems, notes = house_check.summary([_c("server", OK), upd])
    assert lead == "Everything looks fine. Domovoi 1.6.1 is available."
    assert problems == [] and notes == ["Domovoi 1.6.1 is available"]


def test_a_friend_house_that_is_away_is_no_problem_of_this_house() -> None:
    lead, problems, _ = house_check.summary([Check("friend_houses", "Friend Houses", INFO, "none reachable")])
    assert lead == "Everything looks fine." and problems == []


# ─── who hears what ("Who sees problems") ────────────────────────────────

@pytest.mark.parametrize(("admin", "visibility", "who"), [
    (True, "admins", "all"), (True, "everyone", "all"),
    (False, "everyone", "open"), (False, "summary", "summary"), (False, "admins", "none"),
    (False, "nonsense", "summary"),
])
def test_the_audience_follows_who_sees_problems(admin: bool, visibility: str, who: str) -> None:
    assert house_check.audience(admin=admin, visibility=visibility) == who


def test_a_summary_audience_hears_a_count_and_no_names() -> None:
    checks = [_c("rooms", WARN, "kitchen is offline"), _c("disk", ERR, "the disk is full")]
    lead, problems, notes = house_check.summary_for(checks, "summary")
    assert lead == "Two things need an admin's attention." and problems == [] and notes == []
    assert "kitchen" not in lead
    assert house_check.summary_for(checks, "none")[0] == house_check.ADMINS_ONLY_TEXT
    assert house_check.summary_for([_c("rooms", OK)], "summary")[0] == "Everything looks fine."


@pytest.mark.asyncio
async def test_gather_leaves_the_checks_out_below_the_open_audience(monkeypatch) -> None:
    async def fake(app, *, admin=False):
        return [_c("rooms", WARN, "kitchen is offline"), _c("disk", OK)]

    monkeypatch.setattr(house_check, "gather_checks", fake)
    full = await house_check.gather(None, admin=False, visibility="everyone")
    assert full["ok"] is False and full["attention"] == 1 and full["audience"] == "open"
    assert [c["key"] for c in full["checks"]] == ["rooms", "disk"]
    assert full["checks"][0]["fix"] == "#settings/rooms" and full["checks"][0]["fix_label"] == "rooms"
    assert full["summary"] == "One thing needs attention: kitchen is offline."
    summ = await house_check.gather(None, admin=False, visibility="summary")
    assert summ["checks"] == [] and summ["problems"] == [] and summ["attention"] == 1
    assert "kitchen" not in str(summ)
    none = await house_check.gather(None, admin=False, visibility="admins")
    assert none["ok"] is None and none["attention"] is None and none["checks"] == []
    admin = await house_check.gather(None, admin=True, visibility="admins")
    assert admin["audience"] == "all" and admin["checks"]


# ─── the checks ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_disk_s_numbers_are_an_admin_s(monkeypatch) -> None:
    gb = 1024 ** 3
    monkeypatch.setattr(house_check, "_disk_usage", lambda p: (100 * gb, 93 * gb, 7 * gb))
    member = await house_check.check_disk(admin=False, path=Path("."))
    admin = await house_check.check_disk(admin=True, path=Path("."))
    assert member.tone == WARN and member.text == "the server's disk is almost full" and "%" not in member.text
    assert admin.tone == WARN and admin.text == "home disk is 93% full · 7.0 GB free"
    monkeypatch.setattr(house_check, "_disk_usage", lambda p: (100 * gb, 96 * gb, 4 * gb))
    assert (await house_check.check_disk(admin=False, path=Path("."))).tone == ERR
    monkeypatch.setattr(house_check, "_disk_usage", lambda p: (100 * gb, 40 * gb, 60 * gb))
    fine = await house_check.check_disk(admin=False, path=Path("."))
    assert (fine.tone, fine.text, fine.problem) == (OK, "plenty of space", None)


@pytest.mark.asyncio
async def test_a_recent_freeze_needs_attention_and_its_reason_is_an_admin_s(monkeypatch) -> None:
    from domovoi import loop_watchdog

    async def db_ok():
        return True

    now = time.time()
    at = datetime.fromtimestamp(now - 3 * 3600, timezone.utc).isoformat()
    monkeypatch.setattr(house_check, "_db_answers", db_ok)
    monkeypatch.setattr(loop_watchdog, "last_stall",
                        lambda: {"at": at, "reason": "the loop stopped beating", "pid": 1, "log": "x"})
    member = await house_check.check_server(admin=False, now=now)
    admin = await house_check.check_server(admin=True, now=now)
    assert member.tone == WARN and member.text == "froze and restarted itself in the last day"
    assert "loop stopped" not in member.text and "loop stopped" in admin.text
    assert member.problem == "Domovoi froze and restarted itself in the last day"
    old = datetime.fromtimestamp(now - 9 * 24 * 3600, timezone.utc).isoformat()
    monkeypatch.setattr(loop_watchdog, "last_stall", lambda: {"at": old, "reason": "r"})
    assert (await house_check.check_server(admin=False, now=now)).tone == OK


@pytest.mark.asyncio
async def test_a_database_that_doesn_t_answer_is_the_server_s_problem(monkeypatch) -> None:
    async def db_down():
        raise OSError("connection refused")

    monkeypatch.setattr(house_check, "_db_answers", db_down)
    c = await house_check.check_server(admin=False)
    assert c.tone == ERR and c.problem == "the database isn't answering"
    assert "refused" not in c.text


class _Sats:
    rows: list[dict[str, Any]] = []

    def __init__(self, s) -> None:
        pass

    async def all(self):
        return list(self.rows)


class _Scope:
    async def __aenter__(self):
        return None

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
@pytest.mark.parametrize(("rows", "online", "tone", "text"), [
    ([], set(), IDLE, "no rooms yet"),
    ([("k1", "kitchen")], {"k1"}, OK, "the room is online"),
    ([("k1", "kitchen"), ("o1", "office")], {"k1", "o1"}, OK, "all 2 rooms are online"),
    ([("k1", "kitchen"), ("o1", "office")], {"o1"}, WARN, "kitchen is offline"),
    ([("k1", "kitchen"), ("o1", "office"), ("b1", "bedroom")], {"o1"}, WARN,
     "two rooms are offline: bedroom and kitchen"),
    ([("k1", "kitchen"), ("k2", "kitchen")], {"k1"}, WARN, "a satellite in kitchen is offline"),
])
async def test_rooms_online_by_room_not_by_device(monkeypatch, rows, online, tone, text) -> None:
    from domovoi.db import repositories, session

    _Sats.rows = [{"satellite_id": sid, "room_id": room, "room_label": room} for sid, room in rows]
    monkeypatch.setattr(repositories, "SatellitesRepository", _Sats)
    monkeypatch.setattr(session, "session_scope", lambda: _Scope())
    app = SimpleNamespace(state=SimpleNamespace(active_satellites={sid: object() for sid in online}))
    c = await house_check.check_rooms(app)
    assert (c.tone, c.text) == (tone, text)
    if tone == WARN:
        assert c.problem == text


@pytest.mark.asyncio
async def test_the_backup_slot_says_not_set_up_until_a_backup_module_plugs_in() -> None:
    # The house backup module registers itself on import (domovoi.main):
    # put back whatever was there, so a later test in this worker still
    # sees the real source (test_house_backup).
    previous = house_check._BACKUP_SOURCE
    house_check.set_backup_source(None)
    try:
        c = await house_check.check_backup()
        assert (c.tone, c.text, c.say) == (IDLE, "not set up", None)
    finally:
        house_check.set_backup_source(previous)

    async def source():
        return {"tone": WARN, "text": "last backup 12 days ago", "say": "The last backup was 12 days ago.",
                "problem": "the last backup is 12 days old", "at": "2026-11-20T10:00:00+00:00"}

    house_check.set_backup_source(source)
    try:
        c = await house_check.check_backup()
        assert (c.tone, c.problem) == (WARN, "the last backup is 12 days old")
        assert house_check.summary([c])[0] == "One thing needs attention: the last backup is 12 days old."
    finally:
        house_check.set_backup_source(previous)


@pytest.mark.asyncio
async def test_a_check_that_can_t_be_read_is_grey_never_fine(monkeypatch) -> None:
    async def broken():
        raise RuntimeError("boom")

    c = await house_check._bounded("containers", "Domovoi containers", broken())
    assert (c.tone, c.text) == (IDLE, "couldn't check right now")
    assert house_check.summary([c])[0] == "Everything looks fine."


@pytest.mark.asyncio
async def test_friend_houses_only_when_on(monkeypatch) -> None:
    from domovoi.config import settings
    from domovoi.friend_houses import service

    monkeypatch.setattr(settings, "friend_houses_enabled", False)
    assert await house_check.check_friend_houses(admin=False) is None
    monkeypatch.setattr(settings, "friend_houses_enabled", True)
    monkeypatch.setattr(service, "status", lambda: {"status": "error", "detail": "the firewall rules aren't in place"})
    member = await house_check.check_friend_houses(admin=False)
    admin = await house_check.check_friend_houses(admin=True)
    assert member.tone == WARN and member.problem == "Friend Houses can't connect"
    assert "firewall" not in member.text and "firewall" in admin.text


# ─── the question ────────────────────────────────────────────────────────

@pytest.mark.parametrize("said", [
    "is my house ok", "is the house okay", "Is my house OK?", "is everything ok", "is everything alright at home",
    "is everything fine with the house", "how's the house", "how is my house doing", "is domovoi ok",
    "is the server working", "does anything need attention", "is there anything wrong with the house",
    "house check", "run a health check", "so, is the house ok", "is my home in good shape",
])
def test_the_question_s_phrasings(said: str) -> None:
    from domovoi.router import normalize_transcript, plan_route

    assert house_check.QUESTION_RE.match(normalize_transcript(said)), said
    p = plan_route(said)
    assert p is not None and p.handler.name == "house_facts", (said, p and p.handler.name)
    assert p.fast_path.method.__name__ == "_house_check"


@pytest.mark.parametrize("said", [
    "how's domovoi doing", "play is everything ok by the band", "is the kitchen ok",
    "add is everything ok to my list", "set a timer for ten minutes",
])
def test_what_is_not_the_question(said: str) -> None:
    from domovoi.router import normalize_transcript, plan_route

    assert not house_check.QUESTION_RE.match(normalize_transcript(said)), said
    p = plan_route(said)
    assert p is None or getattr(p.fast_path.method, "__name__", "") != "_house_check", said


def test_typed_chat_takes_the_house_check_but_no_other_house_fact() -> None:
    from domovoi.handlers import HANDLER_BY_NAME

    hf = HANDLER_BY_NAME["house_facts"]
    by_name = {fp.method.__name__: fp for fp in hf.fast_paths}
    assert typed_chat.chat_own("house_facts", by_name["_house_check"]) is False
    assert typed_chat.chat_own("house_facts", by_name["_question"]) is True
    from domovoi.router import plan_route

    plan = plan_route("is my house ok?")
    assert typed_chat.hands_to_router(plan, "is my house ok?")


# ─── the voice and typed answer ──────────────────────────────────────────

class _NoModel:
    async def route(self, *a, **kw):  # pragma: no cover - must not run
        raise AssertionError("the tool model was asked")

    async def qa_with_uncertainty(self, *a, **kw):  # pragma: no cover
        raise AssertionError("the answer model was asked")


def _fake_checks(monkeypatch, checks: list[Check], seen: list | None = None) -> None:
    async def fake(app, *, admin=False):
        if seen is not None:
            seen.append(admin)
        return checks

    monkeypatch.setattr(house_check, "gather_checks", fake)


PROBLEMS = [
    Check("rooms", "rooms", WARN, "kitchen is offline", say="Kitchen is offline, so nobody can talk to Domovoi there.",
          problem="kitchen is offline"),
    Check("disk", "disk space", OK, "plenty of space", say="There's plenty of disk space."),
    Check("backup", "last backup", IDLE, "not set up"),
]


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("trigger", "cue"), [("wake_word", " Say yes or no."), ("typed", "")])
async def test_the_answer_leads_with_one_sentence_then_offers_the_details(
        db_session, monkeypatch, trigger: str, cue: str) -> None:
    from domovoi import router
    from domovoi.config import settings

    monkeypatch.setattr(settings, "home_problems_visibility", "everyone")
    monkeypatch.setattr(router, "get_ollama_client", lambda: _NoModel())
    seen: list = []
    _fake_checks(monkeypatch, PROBLEMS, seen)
    sid = uuid4()
    ctx = Context(session_id=sid, room_id="kitchen", online=True, trigger=trigger)
    r = await router.route(Intent(transcript="Is my house OK?", room_id="kitchen"), ctx, db_session)
    assert (r.matched_handler, r.matched_path) == ("house_facts", "fast")
    assert r.text == "One thing needs attention: kitchen is offline. Should I go through them?" + cue
    assert r.expect_followup is True
    assert seen == [False], "a voice or member turn is never an admin's"
    ctx = Context(session_id=r.session_id, room_id="kitchen", online=True, trigger=trigger)
    r = await router.route(Intent(transcript="yes", room_id="kitchen"), ctx, db_session)
    assert r.matched_handler == "house_facts"
    assert r.text == "Kitchen is offline, so nobody can talk to Domovoi there. There's plenty of disk space."


@requires_db
@pytest.mark.asyncio
async def test_no_thanks_and_the_all_clear(db_session, monkeypatch) -> None:
    from domovoi import router
    from domovoi.config import settings

    monkeypatch.setattr(settings, "home_problems_visibility", "everyone")
    monkeypatch.setattr(router, "get_ollama_client", lambda: _NoModel())
    _fake_checks(monkeypatch, [Check("disk", "disk space", OK, "plenty of space", say="There's plenty of disk space.")])
    sid = uuid4()
    r = await router.route(Intent(transcript="is everything ok", room_id="kitchen"),
                           Context(session_id=sid, room_id="kitchen", online=True), db_session)
    assert r.text == "Everything looks fine. Should I go through the details? Say yes or no."
    r = await router.route(Intent(transcript="no", room_id="kitchen"),
                           Context(session_id=r.session_id, room_id="kitchen", online=True), db_session)
    assert (r.matched_handler, r.text) == ("house_facts", "OK.")


@requires_db
@pytest.mark.asyncio
async def test_who_sees_problems_holds_for_the_voice_too(db_session, monkeypatch) -> None:
    from domovoi import router
    from domovoi.config import settings

    monkeypatch.setattr(router, "get_ollama_client", lambda: _NoModel())
    _fake_checks(monkeypatch, PROBLEMS)
    monkeypatch.setattr(settings, "home_problems_visibility", "summary")
    r = await router.route(Intent(transcript="is my house ok", room_id="kitchen"),
                           Context(session_id=uuid4(), room_id="kitchen", online=True), db_session)
    assert r.text == "One thing needs an admin's attention." and not r.expect_followup
    monkeypatch.setattr(settings, "home_problems_visibility", "admins")
    r = await router.route(Intent(transcript="is my house ok", room_id="kitchen"),
                           Context(session_id=uuid4(), room_id="kitchen", online=True), db_session)
    assert r.text == house_check.ADMINS_ONLY_TEXT


@pytest.mark.asyncio
async def test_a_stale_yes_doesn_t_read_old_details() -> None:
    from domovoi.handlers import HANDLER_BY_NAME

    hf = HANDLER_BY_NAME["house_facts"]
    ctx = Context(session_id=uuid4(), room_id="kitchen", online=True)
    data = {"details": ["Kitchen is offline."], "expires_at": time.time() - 1}
    r = await hf.handle_confirmation(house_check.DETAILS_KIND, data, True, ctx, None)
    assert r.text.startswith("It's been a while since I checked.")
    data["expires_at"] = time.time() + 60
    r = await hf.handle_confirmation(house_check.DETAILS_KIND, data, True, ctx, None)
    assert r.text == "Kitchen is offline."


# ─── the routes ──────────────────────────────────────────────────────────

def _core() -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False), base_url="http://test")


@pytest.mark.asyncio
async def test_the_core_route_is_a_device_read_and_knows_an_admin(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    seen: list[bool] = []

    async def fake(app, *, admin=False, visibility=None):
        seen.append(admin)
        return {"ok": True, "summary": "Everything looks fine.", "admin": admin}

    monkeypatch.setattr(house_check, "gather", fake)
    async with _core() as c:
        assert (await c.get("/v1/house-check")).status_code == 401
        r = await c.get("/v1/house-check", headers={HEADER: DEVICE_TOKEN})
        assert r.status_code == 200, r.text
        r = await c.get("/v1/house-check", headers=bearer(ADMIN_TOKEN))
        assert r.status_code == 200, r.text
    assert seen == [False, True]


@pytest.mark.asyncio
async def test_the_web_route_forwards_the_credential(monkeypatch) -> None:
    from web.backend.api import config as config_api

    calls: list[tuple[str, dict]] = []

    async def fake_core(path, timeout=10.0, headers=None):
        calls.append((path, dict(headers or {})))
        return 200, {"ok": True, "summary": "Everything looks fine."}

    monkeypatch.setattr(config_api, "get_admin", fake_core)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with web_client() as client:
        refused = await client.get("/api/house-check")
        allowed = await client.get("/api/house-check", headers={HEADER: DEVICE_TOKEN})
    assert refused.status_code == 401, refused.text
    assert allowed.status_code == 200 and allowed.json()["summary"] == "Everything looks fine."
    assert calls == [("/v1/house-check", calls[0][1])] and calls[0][1][HEADER] == DEVICE_TOKEN


def test_the_checks_name_only_dashboard_places_that_exist() -> None:
    """Each fix link is a route the dashboard has (settings.jsx / health.jsx)."""
    root = Path(__file__).resolve().parents[2] / "web" / "static"
    text = "".join((root / f).read_text(encoding="utf-8") for f in ("settings.jsx", "health.jsx", "friend_houses.jsx"))
    for key, href in house_check.FIX.items():
        part = href.split("/")[1]
        assert f"'{part}'" in text or f'"{part}"' in text or f"{part}:" in text, (key, href)


def test_old_stall_wording_helper() -> None:
    assert house_check._when(10 * 60) == "in the last hour"
    assert house_check._when(5 * 3600) == "in the last day"
    assert house_check._when(30 * 3600) == "yesterday"
    assert house_check._when(4 * 24 * 3600) == "four days ago"
    assert house_check.join_words(["a"]) == "a" and house_check.join_words(["a", "b"]) == "a and b"
    assert (datetime.now(timezone.utc) - timedelta(days=1)).tzinfo is not None
