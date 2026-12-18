"""Routines (1.6.0, domovoi/routines/): saving, running, scheduling, the
log and the routes, against the test database.

* the scheduler runs a due routine once: a second tick, two ticks at once
  and a tick after a "restart" (a fresh read of the same row) never run the
  same time again;
* a time more than five minutes old (the house was off or asleep) is
  logged as missed and not run; several missed times make one line;
* a failing step doesn't stop the later ones, unless it is marked to;
  routine and step conditions skip with a reason; "the room I'm in" with
  no room is skipped plainly, words then go to the reply;
* plugin steps through the ``routine-actions`` capability, and a step whose
  plugin is gone fails plainly (and survives an edit);
* the routes: what an empty house lists (no routine, an example), the save
  checks (a phrase that is a command, a shared name), the run log, and the
  tiers (admins make and change; the household reads and runs);
* a routine's name said to the router runs it (typed chat).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth, household_time
from domovoi.capabilities import CAPABILITIES
from domovoi.db.session import session_scope
from domovoi.models import Context, Intent
from domovoi.routines import actions, model, runner, scheduler, store, triggers
from domovoi.tests.conftest import requires_db
from domovoi.tests.household_time_testkit import EASTERN

pytestmark = requires_db

SLUG = "testplug"


class _Provider:
    """A plugin's steps: ``ok``, ``boom`` (raises), ``nope`` (answers not
    ok) and ``say`` (words for the room); every call is recorded."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []

    def routine_actions(self) -> list[dict[str, Any]]:
        return [
            {"id": "ok", "label": "Do a thing"},
            {"id": "boom", "label": "Break"},
            {"id": "nope", "label": "Refuse"},
            {"id": "say", "label": "Say", "fields": [{"name": "text", "label": "Text"}]},
            {"id": "houseonly", "label": "No room", "room": False},
            {"id": "Bad Id", "label": "ignored"},
        ]

    async def run_routine_action(self, action_id, *, room_id, args):
        self.calls.append((action_id, room_id, dict(args)))
        if action_id == "boom":
            raise RuntimeError("kaput")
        if action_id == "nope":
            return {"ok": False, "detail": "The lights didn't answer."}
        if action_id == "say":
            return {"ok": True, "say": args.get("text"), "detail": "Said."}
        return {"ok": True, "detail": "Did it."}


@pytest.fixture
def plug():
    provider = _Provider()
    CAPABILITIES.register(actions.ROUTINE_ACTIONS, provider, slug=SLUG)
    yield provider
    CAPABILITIES.unregister(actions.ROUTINE_ACTIONS, slug=SLUG)


@pytest.fixture
async def clean(db_session):
    yield
    await scheduler.drain()


def _step(kind: str, **extra: Any) -> dict[str, Any]:
    return {"type": f"{SLUG}.{kind}", "room": extra.pop("room", "here"), "args": extra.pop("args", {}),
            "when": extra.pop("when", []), "stop_on_fail": extra.pop("stop_on_fail", False)}


async def _make(name: str, steps: list[dict[str, Any]], **definition: Any) -> dict[str, Any]:
    raw = {"phrases": [], "room": "kitchen", "schedules": [], "conditions": [], "actions": steps}
    raw.update(definition)
    clean = model.check_definition(raw, action_specs=actions.action_specs())
    return await store.create(name, True, clean, now=household_time.utc_now())


async def _set_next(routine_id: int, when: datetime) -> None:
    from sqlalchemy import text

    async with session_scope() as s:
        await s.execute(text("UPDATE routines SET next_run_at = :w WHERE id = :id"),
                        {"w": when, "id": routine_id})


# ─── Running ───────────────────────────────────────────────────────────


async def test_a_failing_step_does_not_stop_the_rest(clean, plug) -> None:
    r = await _make("Goodnight", [_step("ok"), _step("boom"), _step("nope"), _step("ok")])
    out = await runner.run(r, app=None, trigger="button")
    assert [s["status"] for s in out.steps] == ["ok", "failed", "failed", "ok"]
    assert out.result == "partial"
    assert out.steps[1]["detail"] == "The plugin couldn't do this step."
    assert out.steps[2]["detail"] == "The lights didn't answer."
    assert out.detail.startswith("2 of 4 steps didn't work. Step 2 (Break)")
    assert [c[0] for c in plug.calls] == ["ok", "boom", "nope", "ok"]
    # "here" is the routine's own room when nobody said it in one.
    assert {c[1] for c in plug.calls} == {"kitchen"}
    row = await store.get(r["id"])
    assert row["last_result"] == "partial" and row["last_run_at"] is not None
    runs = await store.runs(r["id"])
    assert len(runs) == 1 and runs[0]["trigger"] == "button" and len(runs[0]["steps"]) == 4


async def test_a_step_marked_stop_on_fail_stops_the_routine(clean, plug) -> None:
    r = await _make("Goodnight", [_step("ok"), _step("boom", stop_on_fail=True), _step("ok")])
    out = await runner.run(r, app=None, trigger="button")
    assert [s["status"] for s in out.steps] == ["ok", "failed", "not_run"]
    assert out.result == "failed"
    assert [c[0] for c in plug.calls] == ["ok", "boom"]


async def test_conditions_skip_the_routine_or_one_step(clean, plug) -> None:
    now = datetime(2026, 6, 13, 3, 30, tzinfo=timezone.utc)  # Fri 23:30 Eastern
    with household_time.use_zone(EASTERN, lambda: now):
        r = await _make("Late", [_step("ok")],
                        conditions=[{"kind": "time_between", "start": "06:00", "end": "09:00"}])
        out = await runner.run(r, app=None, trigger="schedule")
        assert out.result == "skipped" and "between 6 am and 9 am" in out.detail
        assert plug.calls == []
        r2 = await _make("Steps", [
            _step("ok", when=[{"kind": "days", "days": [0]}]),
            _step("ok", args={}),
        ])
        out = await runner.run(r2, app=None, trigger="schedule")
    assert [s["status"] for s in out.steps] == ["skipped", "ok"]
    assert out.result == "ok"
    assert len(plug.calls) == 1
    assert (await store.get(r["id"]))["last_result"] == "skipped"


async def test_quiet_and_talked_read_the_conversation_log(clean, plug) -> None:
    from sqlalchemy import text

    r = await _make("Quiet", [_step("ok")], conditions=[{"kind": "quiet_recently", "hours": 2}])
    assert (await runner.run(r, app=None, trigger="button")).result == "ok"
    async with session_scope() as s:
        await s.execute(text("INSERT INTO conversation_log (user_text, utterance_trigger) "
                             "VALUES ('stop the music', 'routine')"))
    # A routine's own step doesn't count as someone talking.
    assert (await runner.run(r, app=None, trigger="button")).result == "ok"
    async with session_scope() as s:
        await s.execute(text("INSERT INTO conversation_log (user_text, utterance_trigger) "
                             "VALUES ('what time is it', 'wake_word')"))
    out = await runner.run(r, app=None, trigger="button")
    assert out.result == "skipped" and "nobody has talked to Domovoi in the last 2 hours" in out.detail


async def test_here_with_no_room_skips_plainly_and_words_go_to_the_reply(clean, plug) -> None:
    r = await _make("Nowhere", [
        _step("ok"),
        {"type": "announce", "room": "here", "args": {"text": "Sleep well."}, "when": [],
         "stop_on_fail": False},
        _step("houseonly"),
    ], room=None)
    out = await runner.run(r, app=None, trigger="typed")
    assert out.steps[0]["status"] == "failed"
    assert "there's no room" in out.steps[0]["detail"]
    assert out.steps[1]["status"] == "ok" and out.reply == ["Sleep well."]
    assert out.steps[2]["status"] == "ok" and plug.calls == [("houseonly", None, {})]
    said = runner.spoken_summary("Nowhere", out)
    assert said.startswith("Sleep well.") and "not every step worked" in said


async def test_one_run_at_a_time(clean, plug) -> None:
    gate = asyncio.Event()
    original = _Provider.run_routine_action

    async def slow(self, action_id, *, room_id, args):
        await gate.wait()
        return await original(self, action_id, room_id=room_id, args=args)

    plug.run_routine_action = slow.__get__(plug)
    r = await _make("Slow", [_step("ok")])
    first = asyncio.create_task(runner.run(r, app=None, trigger="schedule"))
    await asyncio.sleep(0.05)
    second = await runner.run(r, app=None, trigger="voice")
    gate.set()
    assert (await first).result == "ok"
    assert second.result == "skipped" and "already running" in second.detail


async def test_a_gone_plugins_step_fails_plainly_and_survives_an_edit(clean, plug) -> None:
    r = await _make("Lights", [_step("ok"), {"type": "builtin_never", "room": "here"}][:1])
    CAPABILITIES.unregister(actions.ROUTINE_ACTIONS, slug=SLUG)
    out = await runner.run(r, app=None, trigger="button")
    assert out.result == "failed"
    assert out.steps[0]["detail"] == "This step needs a plugin that isn't installed or is turned off."
    # Editing the routine while the plugin is off keeps the step.
    kept = model.check_definition(r["definition"], action_specs=actions.action_specs())
    assert kept["actions"][0]["type"] == f"{SLUG}.ok"
    with pytest.raises(model.RoutineError, match="doesn't know how"):
        model.check_definition({"actions": [{"type": "rm -rf"}]}, action_specs=actions.action_specs())


# ─── The scheduler ─────────────────────────────────────────────────────


async def test_a_due_routine_runs_once(clean, plug) -> None:
    r = await _make("Morning", [_step("ok")],
                    schedules=[{"time": "07:00", "repeat": "daily"}])
    assert r["next_run_at"] is not None
    now = household_time.utc_now()
    await _set_next(r["id"], now - timedelta(seconds=30))
    assert await scheduler.tick(None, now=now, wait=True) == 1
    assert await scheduler.tick(None, now=now, wait=True) == 0
    # A "restart": a later tick reads the row again from the database.
    assert await scheduler.tick(None, now=now + timedelta(seconds=20), wait=True) == 0
    assert len(plug.calls) == 1
    row = await store.get(r["id"])
    assert datetime.fromisoformat(row["next_run_at"]) > now
    runs = await store.runs(r["id"])
    assert [x["trigger"] for x in runs] == ["schedule"] and runs[0]["scheduled_for"] is not None


async def test_two_ticks_at_once_run_a_time_once(clean, plug) -> None:
    r = await _make("Morning", [_step("ok")], schedules=[{"time": "07:00", "repeat": "daily"}])
    now = household_time.utc_now()
    await _set_next(r["id"], now - timedelta(seconds=5))
    started = await asyncio.gather(*(scheduler.tick(None, now=now, wait=True) for _ in range(4)))
    assert sum(started) == 1
    assert len(plug.calls) == 1


async def test_a_time_missed_while_the_house_was_off_is_noted_not_replayed(clean, plug) -> None:
    r = await _make("Morning", [_step("ok")], schedules=[{"time": "07:00", "repeat": "daily"}])
    now = household_time.utc_now()
    # Off for three days: one line, for the latest missed time.
    await _set_next(r["id"], now - timedelta(days=3, hours=1))
    assert await scheduler.tick(None, now=now, wait=True) == 0
    assert plug.calls == []
    runs = await store.runs(r["id"])
    assert len(runs) == 1 and runs[0]["result"] == "missed"
    assert runs[0]["detail"].startswith("Missed at ") and "wasn't run late" in runs[0]["detail"]
    row = await store.get(r["id"])
    assert datetime.fromisoformat(row["next_run_at"]) > now
    assert row["last_result"] == "missed"
    assert await scheduler.tick(None, now=now, wait=True) == 0


async def test_just_inside_the_window_still_runs(clean, plug) -> None:
    r = await _make("Morning", [_step("ok")], schedules=[{"time": "07:00", "repeat": "daily"}])
    now = household_time.utc_now()
    await _set_next(r["id"], now - timedelta(seconds=scheduler.MISSED_AFTER_SEC - 5))
    assert await scheduler.tick(None, now=now, wait=True) == 1


async def test_a_turned_off_routine_has_no_next_time(clean, plug) -> None:
    r = await _make("Morning", [_step("ok")], schedules=[{"time": "07:00", "repeat": "daily"}])
    row = await store.update(r["id"], "Morning", False, r["definition"], now=household_time.utc_now())
    assert row["next_run_at"] is None
    assert await scheduler.tick(None, wait=True) == 0


async def test_the_run_log_keeps_the_newest_twenty(clean, plug) -> None:
    r = await _make("Busy", [_step("ok")])
    for _ in range(store.RUNS_KEPT + 3):
        await runner.run(r, app=None, trigger="button")
    assert len(await store.runs(r["id"])) == store.RUNS_KEPT


# ─── Saving ────────────────────────────────────────────────────────────


async def test_names_and_phrases_are_the_households_own(clean, plug) -> None:
    await _make("Goodnight", [_step("ok")], phrases=["bedtime"])
    with pytest.raises(model.RoutineError, match="already a routine called Goodnight"):
        await _make("goodnight!", [_step("ok")])
    with pytest.raises(model.RoutineError, match="already starts Goodnight"):
        await _make("Sleep", [_step("ok")], phrases=["Bedtime."])
    with pytest.raises(model.RoutineError, match="already starts Goodnight"):
        await _make("Bedtime", [_step("ok")])


# ─── Voice and typed chat ──────────────────────────────────────────────


async def test_saying_its_name_runs_it(clean, plug) -> None:
    from domovoi.router import route

    await _make("Goodnight", [
        {"type": "announce", "room": "here", "args": {"text": "Sleep well."}},
        _step("houseonly"),
    ], phrases=["bedtime"], room=None)
    await triggers.refresh()
    async with session_scope() as s:
        response = await route(Intent(transcript="Bedtime."), Context(trigger="typed"), s)
    assert response.matched_handler == "routines"
    assert response.text == "Sleep well."
    assert plug.calls == [("houseonly", None, {})]
    runs = await store.runs(1)
    assert runs[0]["trigger"] == "typed"


async def test_a_guests_typed_turn_never_runs_a_routine(clean, plug) -> None:
    """The household runs routines; the chat's guest (no household
    credential: ``Context.guest``) is told so plainly and nothing runs."""
    from domovoi.router import route

    await _make("Goodnight", [_step("houseonly")], phrases=["bedtime"], room=None)
    await triggers.refresh()
    for said in ("Bedtime.", "run goodnight", "start the goodnight routine"):
        async with session_scope() as s:
            response = await route(Intent(transcript=said), Context(trigger="typed", guest=True), s)
        assert response.matched_handler == "routines", said
        assert response.text == "Only the household can run routines, so I didn't run Goodnight."
    assert plug.calls == []
    assert await store.runs(1) == []
    # The household's typed turn still runs it.
    async with session_scope() as s:
        await route(Intent(transcript="bedtime"), Context(trigger="typed"), s)
    assert plug.calls == [("houseonly", None, {})]


async def test_the_chat_hop_says_whether_the_caller_is_a_guest(monkeypatch) -> None:
    """``POST /v1/phone/text`` hands the chat path's guest rule
    (``admin_auth.request_is_guest``) to the typed turn."""
    from domovoi import phone_voice
    from domovoi.main import app as core_app

    seen: dict[str, Any] = {}

    async def fake_turn(app, **kwargs):
        seen.update(kwargs)
        return {"handled": False}

    for guest in (True, False):
        async def is_guest(request, _g=guest):
            return _g

        monkeypatch.setattr(admin_auth, "request_is_guest", is_guest)
        monkeypatch.setattr(phone_voice, "run_phone_text_turn", fake_turn)
        core_app.dependency_overrides[admin_auth.require_device_after_setup] = lambda: None
        try:
            async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test") as c:
                r = await c.post("/v1/phone/text", json={"text": "goodnight", "phone_id": "chat-1",
                                                          "thread_id": 1},
                                 headers={"X-Requested-With": "test"})
        finally:
            core_app.dependency_overrides.clear()
        assert r.status_code == 200, r.text
        assert seen["guest"] is guest


# ─── The routes ────────────────────────────────────────────────────────


@pytest.fixture
async def core(clean, plug):
    from domovoi.main import app as core_app

    for dep in (admin_auth.require_admin_mutation, admin_auth.require_device,
                admin_auth.require_device_read):
        core_app.dependency_overrides[dep] = lambda: None
    try:
        async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test") as c:
            yield c
    finally:
        core_app.dependency_overrides.clear()


GOODNIGHT = {
    "name": "Goodnight",
    "enabled": True,
    "definition": {
        "phrases": ["bedtime"],
        "room": "bedroom",
        "schedules": [{"time": "22:30", "repeat": "weekly", "days": [0, 1, 2, 3, 4]}],
        "conditions": [],
        "actions": [{"type": f"{SLUG}.say", "room": "here", "args": {"text": "Sleep well."}}],
    },
}


async def test_an_empty_house_lists_no_routine_and_an_example(core) -> None:
    body = (await core.get("/v1/admin/routines")).json()
    assert body["routines"] == []
    assert body["example"]["name"] == "Goodnight"
    types = [a["type"] for a in body["actions"]]
    assert types[:8] == ["stop_music", "set_volume", "announce", "calendar_weather", "play",
                         "stop_listen_along", "timer", "reminder"]
    assert f"{SLUG}.say" in types and f"{SLUG}.Bad Id" not in types
    # The example is a valid routine as it stands (minus the plugin's steps).
    model.check_definition(body["example"]["definition"], action_specs=actions.action_specs())


async def test_make_read_change_run_and_delete(core) -> None:
    made = await core.post("/v1/admin/routines", json=GOODNIGHT)
    assert made.status_code == 201, made.text
    r = made.json()
    assert r["schedule_text"] == ["Weekdays at 10:30 pm"]
    assert r["say"] == ["Goodnight", "bedtime", "run Goodnight"]
    assert r["next_run_at"] is not None
    assert triggers.lookup("bedtime").routine_id == r["id"]

    ran = (await core.post(f"/v1/admin/routines/{r['id']}/run", json={})).json()
    assert ran["result"] == "failed"  # "the bedroom" isn't connected: nobody heard it
    assert "isn't connected" in ran["steps"][0]["detail"]

    changed = {**GOODNIGHT, "name": "Lights out", "definition": {**GOODNIGHT["definition"], "phrases": []}}
    put = await core.put(f"/v1/admin/routines/{r['id']}", json=changed)
    assert put.status_code == 200 and put.json()["name"] == "Lights out"
    assert triggers.lookup("bedtime") is None and triggers.lookup("lights out") is not None

    one = (await core.get(f"/v1/admin/routines/{r['id']}")).json()
    assert len(one["runs"]) == 1 and one["runs"][0]["trigger"] == "button"

    assert (await core.delete(f"/v1/admin/routines/{r['id']}")).status_code == 200
    assert (await core.get(f"/v1/admin/routines/{r['id']}")).status_code == 404
    assert triggers.lookup("lights out") is None


@pytest.mark.parametrize("change, said", [
    ({"phrases": ["stop the music"]}, "“stop the music” already does something else (Music)"),
    ({"actions": []}, "Add at least one step."),
    ({"actions": [{"type": "shell", "args": {"cmd": "reboot"}}]}, "the house doesn't know how to do that"),
    ({"schedules": [{"time": "25:00", "repeat": "daily"}]}, "a time like 07:30"),
    ({"room": "../etc"}, "names no room"),
    ({"actions": [{"type": "set_volume", "room": "kitchen", "args": {"percent": 150}}]}, "between 0 and 100"),
])
async def test_a_save_that_cant_be_says_why(core, change, said) -> None:
    body = {**GOODNIGHT, "definition": {**GOODNIGHT["definition"], **change}}
    resp = await core.post("/v1/admin/routines", json=body)
    assert resp.status_code == 400
    assert said in resp.json()["detail"]


async def test_a_name_that_is_a_command_works_after_run(core) -> None:
    body = {**GOODNIGHT, "name": "Stop", "definition": {**GOODNIGHT["definition"], "phrases": []}}
    r = (await core.post("/v1/admin/routines", json=body)).json()
    assert r["say"] == ["run Stop"]
    assert "already does something else" in r["name_note"]


def test_the_tiers() -> None:
    """Admins make, change and delete; the household reads and runs."""
    from domovoi.main import app as core_app

    want = {
        ("GET", "/v1/admin/routines"): admin_auth.require_device_read,
        ("POST", "/v1/admin/routines"): admin_auth.require_admin_mutation,
        ("GET", "/v1/admin/routines/{routine_id}"): admin_auth.require_device_read,
        ("PUT", "/v1/admin/routines/{routine_id}"): admin_auth.require_admin_mutation,
        ("DELETE", "/v1/admin/routines/{routine_id}"): admin_auth.require_admin_mutation,
        ("POST", "/v1/admin/routines/{routine_id}/run"): admin_auth.require_device,
    }
    from domovoi.tests.route_walk import iter_route_contexts

    seen = {}
    # FastAPI >= 0.139 keeps an included router as one entry: walk it the
    # way every route-table test does (route_walk.py).
    for route in iter_route_contexts(core_app.routes):
        for method in getattr(route, "methods", None) or ():
            key = (method, getattr(route, "path", ""))
            if key in want:
                seen[key] = [d.call for d in route.dependant.dependencies]
    assert set(seen) == set(want)
    for key, gate in want.items():
        assert gate in seen[key], key
