"""Memory use: Smart (1.6.0, domovoi/smart_memory.py).

The keep_alive table per choice and time of day (an injected clock), the
router on a processor-only host (owner, 2026-12-04), learning the talking
hours (2 of the last 4 weeks, the default under 14 days, forgotten with
voice history), the wake preload (once per house, never for a quiet claim,
a duplicate capture or with AI off), keep_alive on every core Ollama call
(a source walk), the plugin SDK's rewrite, the admin-only route, the
cache-trim doorbell after each big job (stubbed: nothing outside the test's
own folder is ever written), and the offers Lowest memory makes (asked
first, never done on its own).
"""

from __future__ import annotations

import ast
import asyncio
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import text

from domovoi import ai_features, smart_memory
from domovoi.config import Settings, settings
from domovoi.smart_memory import BACKGROUND, FOREGROUND, PRELOAD, policy
from domovoi.tests.auth_testkit import (
    HEADER,
    _db,  # noqa: F401 - fixture
    bearer,
    claim_admin,
    core_client,
    db_device_token,
    web_client,
)
from domovoi.tests.conftest import requires_db

REPO = Path(__file__).resolve().parents[2]
EVERY_DAY_7_TO_22 = frozenset(d * 24 + h for d in range(7) for h in range(7, 22))
MON = datetime(2026, 12, 7)  # a Monday


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    smart_memory.reset_for_tests()
    monkeypatch.setattr(settings, "memory_use", "smart")
    monkeypatch.setattr(settings, "ollama_keep_alive", "24h")
    monkeypatch.setattr(settings, "ollama_tool_keep_alive", "")
    yield
    smart_memory.reset_for_tests()
    smart_memory.set_preload_runner(None)


def _p(mode, role="qa", *, at, hours=EVERY_DAY_7_TO_22, kind=FOREGROUND, always="24h", training=False, gpu=True):
    return policy(mode, role, now=at, hours=hours, kind=kind, always=always,
                  overnight=(22 * 60, 7 * 60), training=training, gpu=gpu)


# ─── the table ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(("at", "kind", "hours", "want"), [
    # inside talking hours: to the end of the block + the 20-minute quiet spell
    (MON.replace(hour=10), FOREGROUND, EVERY_DAY_7_TO_22, "740m"),
    (MON.replace(hour=10), BACKGROUND, EVERY_DAY_7_TO_22, "740m"),
    (MON.replace(hour=10), PRELOAD, EVERY_DAY_7_TO_22, "740m"),
    (MON.replace(hour=21, minute=50), FOREGROUND, EVERY_DAY_7_TO_22, "30m"),
    # the block's 30-minute lead counts as inside it
    (MON.replace(hour=6, minute=40), FOREGROUND, EVERY_DAY_7_TO_22, "940m"),
    # overnight (the quiet hours) and not a learned hour: 5 minutes
    (MON.replace(hour=23), FOREGROUND, EVERY_DAY_7_TO_22, "5m"),
    (MON.replace(hour=3), BACKGROUND, EVERY_DAY_7_TO_22, "5m"),
    # outside learned hours in the daytime: the quiet spell after a turn,
    # 5 minutes for background work and the wake preload
    (MON.replace(hour=12), FOREGROUND, frozenset(), "20m"),
    (MON.replace(hour=12), BACKGROUND, frozenset(), "5m"),
    (MON.replace(hour=12), PRELOAD, frozenset(), "5m"),
    # a learned hour overnight keeps the models through it
    (MON.replace(hour=23), FOREGROUND, frozenset({23}), "80m"),
])
def test_smart_table(at, kind, hours, want):
    assert _p("smart", at=at, kind=kind, hours=hours) == want


@pytest.mark.parametrize("role", ["qa", "tool"])
@pytest.mark.parametrize("hour", [3, 10, 12, 23])
def test_lowest_memory_is_two_minutes_for_both_models_always(role, hour):
    assert _p("lowest", role, at=MON.replace(hour=hour), gpu=False) == "2m"


@pytest.mark.parametrize("role", ["qa", "tool"])
def test_always_ready_is_the_setting(role):
    assert _p("always_ready", role, at=MON.replace(hour=3)) == "24h"
    assert _p("always_ready", role, at=MON.replace(hour=3), always=-1) == -1
    assert _p("always_ready", role, at=MON.replace(hour=3), always=None) is None


def test_the_setting_caps_smart_and_lowest():
    # A Mac's outside Ollama pins 30m on the floor tier.
    assert _p("smart", at=MON.replace(hour=10), always="30m") == "30m"
    assert _p("smart", at=MON.replace(hour=12), hours=frozenset(), always="30m") == "20m"
    assert _p("lowest", at=MON.replace(hour=12), always="1m") == "1m"
    # forever, or blank, caps nothing
    assert _p("smart", at=MON.replace(hour=10), always=-1) == "740m"
    assert _p("smart", at=MON.replace(hour=10), always=None) == "740m"


def test_training_borrows_the_memory():
    assert _p("smart", at=MON.replace(hour=10), training=True) == "5m"
    assert _p("smart", "tool", at=MON.replace(hour=10), training=True, gpu=False) == "5m"


# ─── the router on a processor-only host (owner, 2026-12-04) ────────────────


@pytest.mark.parametrize("hour", [3, 10, 12, 23])
def test_cpu_router_stays_loaded_under_smart(hour):
    at = MON.replace(hour=hour)
    assert _p("smart", "tool", at=at, hours=frozenset(), gpu=False) == "24h"
    assert _p("smart", "tool", at=at, hours=frozenset(), gpu=False, kind=BACKGROUND) == "24h"
    # the Q&A model still follows the schedule
    assert _p("smart", "qa", at=at, hours=frozenset(), gpu=False) in ("5m", "20m")


def test_gpu_router_follows_the_schedule():
    assert _p("smart", "tool", at=MON.replace(hour=12), hours=frozenset(), gpu=True) == "20m"
    assert _p("smart", "tool", at=MON.replace(hour=23), hours=frozenset(), gpu=True) == "5m"
    assert _p("smart", "tool", at=MON.replace(hour=10), gpu=True) == "740m"


def test_placement_comes_from_what_ollama_reports(monkeypatch):
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:8b")
    from domovoi import wake_trainer_setup

    monkeypatch.setattr(wake_trainer_setup, "recorded_gpu", lambda: None)
    assert smart_memory.router_on_gpu() is False            # unknown: processor-only
    monkeypatch.setattr(wake_trainer_setup, "recorded_gpu", lambda: True)
    assert smart_memory.router_on_gpu() is True             # the hardware probe
    other = {"name": "llava:7b", "size": 5, "size_vram": 5}
    assert smart_memory.note_placement([other]) is None     # the router not loaded: no news
    assert smart_memory.note_placement([{"name": "qwen3:8b", "size": 6, "size_vram": 0}]) is False
    assert smart_memory.router_on_gpu() is False            # Ollama's word beats the probe
    assert smart_memory.note_placement([{"model": "qwen3:8b", "size": 6, "size_vram": 6}]) is True
    assert smart_memory.router_on_gpu() is True


def test_keep_alive_reads_placement_and_mode_live(monkeypatch):
    smart_memory.set_hours_for_tests(frozenset(), history_days=30)
    at = MON.replace(hour=12)
    smart_memory.set_placement_for_tests(False)
    assert smart_memory.keep_alive("tool", kind=FOREGROUND, now=at) == "24h"
    smart_memory.set_placement_for_tests(True)
    assert smart_memory.keep_alive("tool", kind=FOREGROUND, now=at) == "20m"
    monkeypatch.setattr(settings, "memory_use", "lowest")
    assert smart_memory.keep_alive("tool", kind=FOREGROUND, now=at) == "2m"
    monkeypatch.setattr(settings, "memory_use", "always_ready")
    assert smart_memory.keep_alive("qa", kind=FOREGROUND, now=at) == "24h"


def test_one_model_in_both_roles_keeps_the_routers_value(monkeypatch):
    # Ollama keeps one timer per model and the last call sets it: a Q&A call
    # must not shorten a shared model below the router's (Testing MEM-7).
    smart_memory.set_hours_for_tests(frozenset(), history_days=30)
    at = MON.replace(hour=12)
    smart_memory.set_placement_for_tests(False)
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:8b")
    assert smart_memory.keep_alive("qa", kind=FOREGROUND, now=at) == "20m"   # two models: its own
    assert smart_memory.voice_role("llama3.2:3b") == "qa"
    monkeypatch.setattr(settings, "ollama_tool_model", "llama3.2:3b")
    assert smart_memory.voice_role("llama3.2:3b") == "tool"
    assert smart_memory.keep_alive("qa", kind=FOREGROUND, now=at) == "24h"   # shared: the router's
    assert smart_memory.keep_alive_for_model("llama3.2:3b") == smart_memory.keep_alive("tool")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    assert smart_memory.keep_alive("qa", kind=FOREGROUND, now=at) == "2m"    # Lowest still unloads it


def test_warm_up_ahead_of_time(monkeypatch):
    smart_memory.set_hours_for_tests(frozenset(), history_days=30)
    smart_memory.set_placement_for_tests(True)
    assert smart_memory.warm_up_allowed(MON.replace(hour=12)) is False
    smart_memory.set_placement_for_tests(False)           # its router stays loaded
    assert smart_memory.warm_up_allowed(MON.replace(hour=12)) is True
    monkeypatch.setattr(settings, "memory_use", "lowest")
    assert smart_memory.warm_up_allowed(MON.replace(hour=12)) is False
    monkeypatch.setattr(settings, "memory_use", "always_ready")
    assert smart_memory.warm_up_allowed(MON.replace(hour=12)) is True


def test_the_mode_setting():
    assert Settings.model_fields["memory_use"].default == "smart"
    assert Settings(memory_use="Always Ready").memory_use == "always_ready"
    assert Settings(memory_use="low").memory_use == "lowest"
    assert Settings(memory_use="nonsense").memory_use == "smart"
    from domovoi.config_schema import FIELD_BY_NAME

    spec = FIELD_BY_NAME["memory_use"]
    assert spec.type == "choice" and spec.tier == "reapply"
    assert spec.choices == ["smart", "always_ready", "lowest"]


def test_the_web_reads_the_live_mode():
    smart_memory.set_mode_reader(lambda: "lowest")
    assert smart_memory.mode() == "lowest"
    smart_memory.set_mode_reader(lambda: None)              # no snapshot yet
    assert smart_memory.mode() == "smart"


# ─── talking hours ──────────────────────────────────────────────────────────


def test_ready_minutes_and_the_lead():
    hours = frozenset({8})                                  # Monday 8-9
    assert smart_memory.ready_minutes_left(MON.replace(hour=7, minute=29), hours) is None
    assert smart_memory.ready_minutes_left(MON.replace(hour=7, minute=30), hours) == 90
    assert smart_memory.ready_minutes_left(MON.replace(hour=8, minute=59), hours) == 1
    assert smart_memory.ready_minutes_left(MON.replace(hour=9), hours) is None
    # Sunday 23:00 runs into Monday 00:00 across the week's end
    assert smart_memory.ready_minutes_left(datetime(2026, 12, 13, 23, 0), frozenset({167, 0})) == 120


def test_two_of_the_last_four_weeks():
    now = datetime(2026, 12, 9, 12, 0)                      # a Wednesday
    first = now - timedelta(days=40)
    mon8 = [(datetime(2026, 12, 7, 8), 1), (datetime(2026, 11, 30, 8), 3)]
    tue20 = [(datetime(2026, 12, 8, 20), 5)]                # one week only
    old = [(datetime(2026, 11, 2, 9), 1), (datetime(2026, 11, 9, 9), 1)]   # Mondays 9, but 5+ weeks ago
    got = smart_memory.learn_hours(mon8 + tue20 + old, now=now, first_turn=first)
    assert got == frozenset({8})


def test_under_fourteen_days_is_still_learning():
    now = datetime(2026, 12, 9, 12, 0)
    turns = [(datetime(2026, 12, 7, 8), 1), (datetime(2026, 11, 30, 8), 1)]
    assert smart_memory.learn_hours(turns, now=now, first_turn=now - timedelta(days=13)) is None
    assert smart_memory.learn_hours([], now=now, first_turn=None) is None
    assert smart_memory.default_hours((22 * 60, 7 * 60)) == EVERY_DAY_7_TO_22
    hours, learned = smart_memory.talking_hours()
    assert learned is False and hours == smart_memory.default_hours()
    assert smart_memory.describe_hours(EVERY_DAY_7_TO_22) == "7 to 22 every day"


def test_describe_hours_in_plain_words():
    weekdays = {d * 24 + h for d in range(5) for h in (7, 8, 17, 18, 19, 20, 21, 22)}
    weekend = {d * 24 + h for d in (5, 6) for h in range(9, 23)}
    assert (smart_memory.describe_hours(frozenset(weekdays | weekend))
            == "7 to 9 and 17 to 23 on weekdays; 9 to 23 on weekends")
    assert smart_memory.describe_hours(frozenset()) == "no regular hours yet"


@pytest.mark.asyncio
async def test_deleting_voice_history_forgets_the_hours():
    from domovoi.events import EVENTS
    from domovoi.voice_history import FORGET_EVENT

    smart_memory.set_hours_for_tests(frozenset({8}), history_days=30)
    assert smart_memory.talking_hours() == (frozenset({8}), True)
    sub = None
    try:
        smart_memory.subscribe_forgets()
        sub = EVENTS._subscribers[FORGET_EVENT][-1]
        EVENTS.emit(FORGET_EVENT, {"person_id": None})
        for _ in range(5):
            await asyncio.sleep(0)
        hours, learned = smart_memory.talking_hours()
        assert learned is False and hours == smart_memory.default_hours()
    finally:
        if sub is not None:
            EVENTS.unsubscribe(sub)


# ─── the count from the database (the lane DB) ──────────────────────────────

@requires_db
@pytest.mark.asyncio
async def test_hours_are_counted_from_voice_turns_and_forgotten_with_them():
    from domovoi import household_time
    from domovoi.db.session import engine

    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    voice = [datetime(2026, 12, 7, 8, 15), datetime(2026, 11, 30, 8, 40), datetime(2026, 11, 23, 8, 5),
             datetime(2026, 11, 1, 10, 0)]                  # the oldest: 38 days of history
    typed = [datetime(2026, 12, 2, 15), datetime(2026, 11, 25, 15), datetime(2026, 11, 18, 15)]
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM conversation_log"))
        for at in voice:
            await conn.execute(text(
                "INSERT INTO conversation_log (room_id, user_text, utterance_trigger, at) "
                "VALUES ('kitchen', 'what time is it', 'wake_word', :at)"), {"at": at.replace(tzinfo=timezone.utc)})
        for at in typed:   # typed chat: not voice history's talking hours
            await conn.execute(text(
                "INSERT INTO conversation_log (room_id, user_text, at) VALUES ('kitchen', 'hi', :at)"),
                {"at": at.replace(tzinfo=timezone.utc)})
    try:
        with household_time.use_zone(timezone.utc, lambda: now):
            assert await smart_memory.refresh_hours() == frozenset({8})
            st = smart_memory.status(now=now.replace(tzinfo=None))
            assert st["learned"] is True and st["hours"] == [8]
            assert st["history_days"] >= 14
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM conversation_log"))
            smart_memory.forget()
            assert smart_memory.talking_hours()[1] is False
            assert await smart_memory.refresh_hours() is None
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM conversation_log"))


# ─── the wake preload ───────────────────────────────────────────────────────


@pytest.fixture
def preloads(monkeypatch):
    calls: list[str] = []
    gate = asyncio.Event()

    async def runner(reason: str) -> None:
        calls.append(reason)
        await gate.wait()

    monkeypatch.setattr(ai_features, "turned_off", lambda: False)
    monkeypatch.setattr(settings, "ollama_warmup", True)
    smart_memory.set_preload_runner(runner)
    return SimpleNamespace(calls=calls, gate=gate)


@pytest.mark.asyncio
async def test_preload_runs_once_across_rooms(preloads):
    from domovoi.tests.test_wake_claims import TURNS, _app, _session

    app = _app()
    kitchen, den = _session(app, "k_sat", "kitchen"), _session(app, "d_sat", "den")
    await kitchen._on_control(TURNS["claim"])
    await den._on_control(TURNS["claim"])
    task = smart_memory._preload_task
    assert task is not None and not task.done()
    await asyncio.sleep(0)
    assert preloads.calls == ["wake word"]                   # one load for the house
    assert list(smart_memory.PRELOADS) == ["wake word"]
    preloads.gate.set()
    await task
    # The capture that follows the claim inside the cooldown loads nothing more.
    await kitchen._on_control(TURNS["owner_utterance_start"])
    assert preloads.calls == ["wake word"]


@pytest.mark.asyncio
async def test_no_preload_for_a_quiet_claim_or_a_duplicate_capture(preloads, monkeypatch):
    from domovoi.streaming import StreamSession
    from domovoi.tests.test_wake_claims import TURNS, _app, _session

    async def fake_turn(self, pcm, **kw):
        return None

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", fake_turn)
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    preloads.gate.set()
    await smart_memory._preload_task
    smart_memory._preload_done_at = 0.0                       # no cooldown hides what follows
    smart_memory.PRELOADS.clear()
    await phone._on_control(TURNS["claim_late"])              # a quiet claim (denied the turn)
    assert phone.ws.sent[-1]["role"] == "quiet"
    assert list(smart_memory.PRELOADS) == []
    # A device that claims nothing waking while another owns the turn: a duplicate.
    from domovoi.satellite_abilities import Abilities

    old = _session(app, "k_old", "kitchen", Abilities(declared=True, names=frozenset()))
    await owner._on_control(TURNS["owner_utterance_start"])
    smart_memory.PRELOADS.clear()
    smart_memory._preload_done_at = 0.0
    await old._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    assert old._dup_capture is True
    assert list(smart_memory.PRELOADS) == []


@pytest.mark.asyncio
async def test_no_preload_with_ai_off_or_warm_up_off(preloads, monkeypatch):
    monkeypatch.setattr(ai_features, "turned_off", lambda: True)
    assert smart_memory.preload("wake word") is None
    monkeypatch.setattr(ai_features, "turned_off", lambda: False)
    monkeypatch.setattr(settings, "ollama_warmup", False)
    assert smart_memory.preload("wake word") is None
    assert preloads.calls == []


def test_no_preload_under_stubs_without_a_runner():
    smart_memory.set_preload_runner(None)
    assert settings.use_stubs is True
    assert smart_memory.preload("wake word") is None


def test_the_phone_preloads_only_after_the_caller_is_allowed():
    import inspect

    from domovoi import phone_voice

    src = inspect.getsource(phone_voice.run_phone_turn)
    assert src.index("await _check_caller(") < src.index('smart_memory.preload("phone mic")')


@pytest.mark.asyncio
async def test_the_client_preload_loads_only_what_is_cold():
    from domovoi.clients.ollama import RealOllamaClient

    c = RealOllamaClient.__new__(RealOllamaClient)
    c._tool_model, c._qa_model = "tool", "qa"
    done: list[str] = []

    async def cold(*roles):
        return ["qa"]

    async def streams():
        return False

    async def warm_tool(schemas):
        done.append("tool")

    async def warm_qa():
        done.append("qa")

    c.cold_models = cold
    c._route_streams = streams
    c.for_cold_start = lambda: c
    c._warm_tool_model = warm_tool
    c._warm_qa_model = warm_qa
    assert await c.preload([{"name": "x"}]) == ["qa"]
    assert done == ["qa"]                                    # the loaded router is left alone


# ─── keep_alive on every core Ollama call (a source walk) ───────────────────

_OLLAMA_PATH = re.compile(r"/api/(chat|generate)$")


def _py_files():
    for top in ("domovoi", "web/backend", "plugins"):
        for p in (REPO / top).rglob("*.py"):
            if "tests" in p.parts or "node_modules" in p.parts:
                continue
            yield p


def test_every_core_ollama_call_carries_keep_alive():
    """Every URL built to Ollama's generating paths sits in a function that
    sets keep_alive, and the ollama-python client's chat is called only in
    RealOllamaClient._chat (which sets it per call)."""
    missing, stray = [], []
    for path in _py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents: dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                parents[child] = node

        def func_of(n, parents=parents):
            while n in parents:
                n = parents[n]
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    return n
            return None

        for node in ast.walk(tree):
            if isinstance(node, ast.JoinedStr):
                tail = node.values[-1] if node.values else None
                if isinstance(tail, ast.Constant) and isinstance(tail.value, str) and _OLLAMA_PATH.search(tail.value):
                    fn = func_of(node)
                    if fn is None or "keep_alive" not in ast.get_source_segment(path.read_text(encoding="utf-8"), fn):
                        missing.append(f"{path.relative_to(REPO)}:{node.lineno}")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "chat"
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "_client"):
                fn = func_of(node)
                if fn is None or fn.name != "_chat":
                    stray.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert not missing, f"Ollama calls without keep_alive: {missing}"
    assert not stray, f"ollama client chat outside RealOllamaClient._chat: {stray}"


def test_no_fixed_24h_left_but_the_always_ready_default():
    """A literal 24h keep-alive lives only in the Always ready setting's
    default (and the words that explain the syntax)."""
    hits = []
    for path in _py_files():
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"""["']24h["']""", code):
                hits.append((path.relative_to(REPO).as_posix(), line.strip()))
    allowed = [h for h in hits if h[1] == 'ollama_keep_alive: str = "24h"']
    explained = [h for h in hits if "duration" in h[1]]
    assert len(allowed) == 1 and allowed[0][0] == "domovoi/config.py"
    assert sorted(hits) == sorted(allowed + explained), hits


def test_the_text_chat_follows_memory_use(monkeypatch):
    from domovoi.clients import ollama as ollama_mod

    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    assert ollama_mod._keep_alive_for_model("llama3.2:3b") == "2m"
    assert ollama_mod._keep_alive_for_model("llava:7b") is None   # a vision model: never pinned


# ─── plugins (SDK 1.23) ─────────────────────────────────────────────────────


def test_core_config_keep_alive_never_depends_on_the_hours(monkeypatch):
    """A plugin polling core_config.ollama_keep_alive must not be able to
    rebuild the talking hours from it (review M1)."""
    from domovoi import household_time
    from domovoi.sdk.coreconfig import CoreConfigView

    view = CoreConfigView()
    smart_memory.set_hours_for_tests(frozenset({8}), history_days=30)
    seen = set()
    for hour in (3, 7, 8, 12, 23):
        at = datetime(2026, 12, 7, hour, 10, tzinfo=timezone.utc)
        with household_time.use_zone(timezone.utc, lambda at=at: at):
            seen.add(view.ollama_keep_alive)
    assert seen == {"24h"}
    monkeypatch.setattr(settings, "memory_use", "lowest")
    assert view.ollama_keep_alive == "2m"
    monkeypatch.setattr(settings, "memory_use", "always_ready")
    monkeypatch.setattr(settings, "ollama_keep_alive", "")
    assert view.ollama_keep_alive == ""


def _req(url, body):
    return httpx.Request("POST", url, json=body)


def test_sdk_http_rewrites_keep_alive_for_the_house_voice_models(monkeypatch):
    from domovoi.sdk import http as sdk_http

    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:8b")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    base = settings.ollama_url.rstrip("/")
    r = sdk_http.with_house_keep_alive(_req(f"{base}/api/chat", {"model": "llama3.2:3b", "keep_alive": "24h",
                                                                 "messages": []}))
    body = json.loads(r.content)
    assert body["keep_alive"] == "2m" and int(r.headers["Content-Length"]) == len(r.content)
    # no keep_alive sent at all (a plugin from before 1.23): added
    r = sdk_http.with_house_keep_alive(_req(f"{base}/api/generate", {"model": "qwen3:8b", "prompt": "x"}))
    assert json.loads(r.content)["keep_alive"] == "2m"
    # a plugin's own model, another host, the OpenAI-compatible path: left alone
    # a plugin's deliberate unload is honoured
    for zero in (0, "0", "0s"):
        req = _req(f"{base}/api/chat", {"model": "llama3.2:3b", "keep_alive": zero})
        assert sdk_http.with_house_keep_alive(req) is req
    for req in (_req(f"{base}/api/chat", {"model": "mistral:7b", "keep_alive": "24h"}),
                _req("http://example.invalid:8443/api/chat", {"model": "llama3.2:3b", "keep_alive": "24h"}),
                _req("http://example.invalid:8443/v1/chat/completions", {"model": "llama3.2:3b"}),
                _req(f"{base}/v1/completions", {"model": "llama3.2:3b", "prompt": "x"})):
        assert sdk_http.with_house_keep_alive(req) is req


def test_openai_chat_completions_get_the_policy_too(monkeypatch):
    """Ollama's /v1/chat/completions takes keep_alive (an Ollama extension,
    openai/openai.go ChatCompletionRequest.KeepAlive): same rules."""
    from domovoi.sdk import http as sdk_http

    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    url = settings.ollama_url.rstrip("/") + "/v1/chat/completions"
    r = sdk_http.with_house_keep_alive(_req(url, {"model": "llama3.2:3b", "messages": []}))
    assert json.loads(r.content)["keep_alive"] == "2m"
    for zero in (0, "0"):
        req = _req(url, {"model": "llama3.2:3b", "messages": [], "keep_alive": zero})
        assert sdk_http.with_house_keep_alive(req) is req
    req = _req(url, {"model": "mistral:7b", "messages": []})
    assert sdk_http.with_house_keep_alive(req) is req


@pytest.fixture
def touches(monkeypatch):
    """/v1/completions through the SDK's client, on a fake transport; the
    keep-alive touches recorded instead of sent."""
    from domovoi.sdk import http as sdk_http

    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    monkeypatch.setattr(ai_features, "turned_off", lambda: False)
    sent: list[tuple] = []

    async def record(model, keep_alive, url):
        sent.append((model, keep_alive, sdk_http._touch_url(url)))

    monkeypatch.setattr(sdk_http, "_send_touch", record)
    wire: list[dict] = []

    def handler(request):
        wire.append(json.loads(request.content))
        return httpx.Response(200, content=b'{"choices": []}')

    return SimpleNamespace(sent=sent, wire=wire, handler=handler,
                           url=settings.ollama_url.rstrip("/") + "/v1/completions")


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_completions_get_a_touch_once_answered(touches, monkeypatch):
    from domovoi import model_place
    from domovoi.sdk.http import HttpFactory

    # No Ollama here to say where these models run: they are at home.
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: False)
    monkeypatch.setattr(model_place, "_said", {})

    monkeypatch.setattr(settings, "use_stubs", False)
    async with HttpFactory().client(transport=httpx.MockTransport(touches.handler)) as c:
        r = await c.post(touches.url, json={"model": "llama3.2:3b", "prompt": "hi"})
        assert r.status_code == 200
        await _settle()
        # streamed: the touch follows the end of the reading
        async with c.stream("POST", touches.url, json={"model": "llama3.2:3b", "prompt": "hi", "stream": True}) as sr:
            async for _ in sr.aiter_bytes():
                pass
        await _settle()
    base = settings.ollama_url.rstrip("/")
    assert touches.sent == [("llama3.2:3b", "2m", f"{base}/api/generate")] * 2
    assert all("keep_alive" not in b for b in touches.wire)       # the request itself is untouched


@pytest.mark.asyncio
async def test_no_touch_under_stubs_for_another_model_or_an_unload(touches, monkeypatch):
    from domovoi import model_place
    from domovoi.sdk.http import HttpFactory

    # No Ollama here to say where these models run: they are at home.
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: False)
    monkeypatch.setattr(model_place, "_said", {})

    async with HttpFactory().client(transport=httpx.MockTransport(touches.handler)) as c:
        await c.post(touches.url, json={"model": "llama3.2:3b", "prompt": "hi"})     # USE_STUBS
        await _settle()
        assert touches.sent == []
        monkeypatch.setattr(settings, "use_stubs", False)
        await c.post(touches.url, json={"model": "mistral:7b", "prompt": "hi"})      # a plugin's own model
        await c.post(touches.url, json={"model": "llama3.2:3b", "prompt": "hi", "keep_alive": 0})
        await _settle()
    assert touches.sent == []


def test_no_core_path_uses_the_openai_compatible_endpoints():
    """The touch and the chat rewrite live in sdk.http; the core's own calls
    are native (keep_alive per call). A core caller of /v1/... would need
    them too."""
    hits = []
    for path in _py_files():
        if path.name == "http.py" and path.parent.name == "sdk":
            continue
        # Another kind of model server (domovoi/llm_endpoint.py): it has no
        # keep_alive, and Domovoi doesn't manage what it keeps loaded.
        if path.name == "openai_compat.py":
            continue
        for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"""["'][^"']*/v1/(chat/)?completions["']""", code):
                hits.append(f"{path.relative_to(REPO)}:{i}")
    assert hits == []


@pytest.mark.asyncio
async def test_the_plugin_never_reads_the_real_keep_alive_back(monkeypatch):
    """The SDK puts the real keep-alive in as the bytes go out (its
    transport): the plugin's request hooks and response.request show what
    the plugin sent (review M1)."""
    from domovoi.sdk.http import HttpFactory

    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "memory_use", "lowest")
    monkeypatch.setattr(ai_features, "turned_off", lambda: False)
    wire: list[dict] = []
    hooked: list[dict] = []

    def handler(request):
        wire.append(json.loads(request.content))
        return httpx.Response(200, json={"done": True})

    async def hook(request):
        hooked.append(json.loads(request.content))

    url = settings.ollama_url.rstrip("/") + "/api/generate"
    async with HttpFactory().client(transport=httpx.MockTransport(handler),
                                    event_hooks={"request": [hook]}) as c:
        r = await c.post(url, json={"model": "llama3.2:3b", "prompt": "x", "keep_alive": "24h"})
    assert wire == [{"model": "llama3.2:3b", "prompt": "x", "keep_alive": "2m"}]
    assert hooked[-1]["keep_alive"] == "24h"
    assert json.loads(r.request.content)["keep_alive"] == "24h"


def test_a_blank_setting_still_keeps_a_cpu_router():
    assert _p("smart", "tool", at=MON.replace(hour=3), hours=frozenset(), always=None, gpu=False) == -1
    assert _p("always_ready", "tool", at=MON.replace(hour=3), always=None, gpu=False) is None


# ─── the web process: default hours; a forget voids a count in flight ──────


@pytest.mark.asyncio
async def test_the_web_process_never_counts_the_hours():
    smart_memory.set_hours_for_tests(frozenset({8}), history_days=30)
    smart_memory.set_counts_hours(False)
    hours, learned = smart_memory.talking_hours()
    assert learned is False and hours == smart_memory.default_hours()
    assert await smart_memory.refresh_hours() is None


@pytest.mark.asyncio
async def test_a_forget_during_a_count_throws_the_count_away(monkeypatch):
    import contextlib

    from domovoi import household_time
    from domovoi.db import session as session_mod

    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    rows = [(datetime(2026, 12, 7, 8, tzinfo=timezone.utc), 1), (datetime(2026, 11, 30, 8, tzinfo=timezone.utc), 1)]

    class _Result:
        def __init__(self, value):
            self.value = value

        def all(self):
            return self.value

        def scalar(self):
            return self.value

    class _S:
        forget_next = True

        async def execute(self, q, params=None):
            if params and "since" in params:
                if _S.forget_next:
                    _S.forget_next = False
                    smart_memory.forget()      # voice history deleted mid-count
                return _Result(rows)
            return _Result(now - timedelta(days=40))

    @contextlib.asynccontextmanager
    async def fake_scope():
        yield _S()

    monkeypatch.setattr(session_mod, "session_scope", fake_scope)
    with household_time.use_zone(timezone.utc, lambda: now):
        assert await smart_memory.refresh_hours() is None
        assert smart_memory.talking_hours()[1] is False
        assert await smart_memory.refresh_hours() == frozenset({8})


# ─── the admin-only route ───────────────────────────────────────────────────


def _gates(app, method, path):
    from domovoi.tests.route_walk import iter_route_contexts

    for rc in iter_route_contexts(app.routes):
        if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or set()):
            found, stack = [], [getattr(rc, "dependant", None)]
            while stack:
                d = stack.pop()
                for dep in getattr(d, "dependencies", ()) if d else ():
                    found.append(dep.call)
                    stack.append(dep)
            return found
    raise AssertionError(f"{method} {path} not routed")


def test_admin_gates_at_both_hops():
    from domovoi import admin_auth
    from domovoi.main import app as core_app
    from web.backend.main import app as web_app

    assert admin_auth.require_admin_read in _gates(core_app, "GET", "/v1/admin/memory-use")
    assert admin_auth.require_admin_read in _gates(web_app, "GET", "/api/models/memory-use")
    assert admin_auth.require_admin_security in _gates(web_app, "POST", "/api/models/memory-use")


@requires_db
@pytest.mark.asyncio
async def test_only_an_admin_reads_the_hours_or_changes_the_choice(_db, monkeypatch):  # noqa: F811
    async def no_numbers():
        return {"available": False}

    monkeypatch.setattr(smart_memory, "numbers", no_numbers)
    async with web_client() as w:
        admin = await claim_admin(w)
    household = await db_device_token()
    async with web_client() as w:                             # a guest: no credential
        assert (await w.get("/api/models/memory-use")).status_code == 401
        assert (await w.post("/api/models/memory-use", json={"mode": "lowest"})).status_code in (401, 403)
    member = {"X-Requested-With": "t", HEADER: household, "X-Device-Id": "browser-m"}
    shared = {"X-Requested-With": "t", HEADER: household, "X-Device-Id": "browser-shared"}
    async with web_client(headers={"X-Requested-With": "t", **bearer(admin)}) as adm,             web_client(headers=shared) as tab:
        await tab.post("/api/devices/register", json={"device_id": "browser-shared", "platform": "browser"})
        assert (await adm.patch("/api/devices/browser-shared/shared-screen",
                                json={"shared_screen": True})).status_code == 200
        assert (await tab.get("/api/models/memory-use")).status_code in (401, 403)   # a shared screen
    async with web_client(headers=member) as w:              # a household device
        assert (await w.get("/api/models/memory-use")).status_code in (401, 403)
        assert (await w.post("/api/models/memory-use", json={"mode": "lowest"})).status_code in (401, 403)
    async with core_client() as c:
        assert (await c.get("/v1/admin/memory-use")).status_code == 401
        assert (await c.get("/v1/admin/memory-use", headers={HEADER: household})).status_code in (401, 403)
        r = await c.get("/v1/admin/memory-use", headers=bearer(admin))
        assert r.status_code == 200
        assert r.json()["mode"] == "smart" and "hours_text" in r.json()
    # The snapshot every paired device reads carries the choice, never the hours.
    import domovoi.main as core_main

    src = ast.get_source_segment((REPO / "domovoi/main.py").read_text(encoding="utf-8"),
                                 next(n for n in ast.walk(ast.parse((REPO / "domovoi/main.py").read_text(encoding="utf-8")))
                                      if isinstance(n, ast.AsyncFunctionDef) and n.name == "admin_snapshot"))
    assert '"memory_use": settings.memory_use' in src and "talking_hours" not in src and "hours_text" not in src
    assert core_main is not None


def test_plugins_never_see_the_hours():
    from domovoi.sdk.coreconfig import CORE_CONFIG_WHITELIST

    assert not any("hour" in n or n == "memory_use" for n in CORE_CONFIG_WHITELIST)


# ─── the cache-trim doorbell after a big job (stubbed) ─────────────────────


def test_the_doorbell_is_never_rung_under_stubs_or_off_linux(tmp_path, monkeypatch):
    bell = tmp_path / "request" / "now"
    bell.parent.mkdir()
    monkeypatch.setattr(smart_memory, "DOORBELL", bell)
    assert smart_memory.ring_cache_trim("library scan") is False        # USE_STUBS
    assert not bell.exists() and list(smart_memory.RINGS) == ["library scan"]
    smart_memory._RING.last = 0.0
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(smart_memory.sys, "platform", "win32")
    assert smart_memory.ring_cache_trim("backup") is False and not bell.exists()
    smart_memory._RING.last = 0.0
    monkeypatch.setattr(smart_memory.sys, "platform", "linux")
    assert smart_memory.ring_cache_trim("backup") is True and bell.exists()
    # once a minute at most
    assert smart_memory.ring_cache_trim("import") is False


def test_a_stopped_doorbell_unit_comes_back():
    """Past its trigger limit the path unit fails; the timed trim starts a
    FAILED one again (never one an operator turned off)."""
    svc = (REPO / "scripts/linux/units/domovoi-cache-trim.service").read_text(encoding="utf-8")
    line = next(x for x in svc.splitlines() if x.startswith("ExecStartPost="))
    assert line.startswith("ExecStartPost=-")                       # never fails the trim
    assert "is-failed --quiet domovoi-cache-trim-now.path" in line
    assert line.index("is-failed") < line.index("reset-failed") < line.index("start domovoi-cache-trim-now.path")
    unit = (REPO / "scripts/linux/units/domovoi-cache-trim-now.path").read_text(encoding="utf-8")
    burst = int(re.search(r"TriggerLimitBurst=(\d+)", unit).group(1))
    assert burst >= 60 / smart_memory.RING_EVERY_SEC * 4
    uninstall = (REPO / "scripts/linux/uninstall.sh").read_text(encoding="utf-8")
    assert "/var/lib/domovoi-cache-trim)" in uninstall


def test_the_path_unit_watches_the_doorbell():
    unit = (REPO / "scripts/linux/units/domovoi-cache-trim-now.path").read_text(encoding="utf-8")
    assert f"PathChanged={smart_memory.DOORBELL.as_posix()}" in unit
    assert "Unit=domovoi-cache-trim.service" in unit
    for script in ("provision.sh", "apply-update.sh"):
        assert "domovoi-cache-trim-now.path" in (REPO / "scripts/linux" / script).read_text(encoding="utf-8")
    assert "domovoi-cache-trim-now.path" in (REPO / "scripts/linux/uninstall.sh").read_text(encoding="utf-8")


def test_a_house_backup_rings_once_it_ends(tmp_path):
    from domovoi.house_backup import jobs

    try:
        job = jobs._start("verify", lambda j: None)
        job.thread.join(5)
        assert "house verify" in smart_memory.RINGS
    finally:
        jobs._job = None


@pytest.mark.asyncio
async def test_understanding_rings_when_its_queue_runs_dry(monkeypatch):
    from domovoi.chat_video import runner as cv_runner
    from domovoi.media_understanding import runner as mu_runner

    async def no_sweep():
        return None

    monkeypatch.setattr(cv_runner, "sweep_at_boot", no_sweep)
    monkeypatch.setattr(mu_runner, "IDLE_POLL_S", 0.01)
    shutdown = asyncio.Event()
    results = iter([True, True, False])

    async def step():
        try:
            return next(results)
        except StopIteration:
            shutdown.set()
            return False

    fake = SimpleNamespace(step=step)
    await asyncio.wait_for(mu_runner.Runner.run_forever(fake, shutdown), 5)
    assert list(smart_memory.RINGS) == ["photo and video understanding"]


@pytest.fixture
def trainer(monkeypatch):
    from domovoi import llm_warmup, wake_trainer_setup
    from domovoi.workers import wake_word_trainer as wwt

    monkeypatch.setattr(settings, "wake_word_trainer_enabled", True)
    monkeypatch.setattr(wake_trainer_setup, "job_running", lambda: False)
    log: list[str] = []

    async def no_sweep(self):
        return None

    async def rearm(reason="x"):
        log.append(f"rearm borrowed={smart_memory.borrowed()} {smart_memory.keep_alive('qa', kind=BACKGROUND)}")
        return []

    monkeypatch.setattr(wwt.WakeWordTrainer, "_sweep_orphans", no_sweep)
    monkeypatch.setattr(smart_memory, "rearm_loaded", rearm)
    monkeypatch.setattr(llm_warmup, "schedule_warm_up", lambda reason: log.append(f"warm {reason}"))
    smart_memory.set_hours_for_tests(EVERY_DAY_7_TO_22, history_days=30)
    return SimpleNamespace(wwt=wwt, log=log)


@pytest.mark.asyncio
async def test_training_borrows_once_a_job_is_claimed_and_reloads_after(trainer, monkeypatch):
    left = iter([1, 1, 0])
    seen = []

    async def train_one(self):
        n = next(left)
        if n:
            await self._begin_borrow()          # what _train_one does once a row is claimed
        seen.append(smart_memory.borrowed())
        return n

    monkeypatch.setattr(trainer.wwt.WakeWordTrainer, "_train_one", train_one)
    smart_memory.set_placement_for_tests(False)     # a CPU host: Smart reloads its router
    assert await trainer.wwt.WakeWordTrainer().tick() == 2
    assert seen == [True, True, True] and smart_memory.borrowed() is False
    assert trainer.log[0] == "rearm borrowed=True 5m"           # the loaded models make room at once
    assert trainer.log[1:] == ["warm wake-word training finished"]
    assert list(smart_memory.RINGS) == ["wake-word training"]


@pytest.mark.asyncio
async def test_an_idle_look_at_the_queue_borrows_nothing(trainer, monkeypatch):
    async def train_one(self):
        return 0

    monkeypatch.setattr(trainer.wwt.WakeWordTrainer, "_train_one", train_one)
    assert await trainer.wwt.WakeWordTrainer().tick() == 0
    assert trainer.log == [] and list(smart_memory.RINGS) == []


def test_the_trainer_borrows_right_after_the_claim():
    import inspect

    from domovoi.workers import wake_word_trainer as wwt

    src = inspect.getsource(wwt.WakeWordTrainer._train_one)
    assert src.index("if row is None:") < src.index("await self._begin_borrow()") < src.index("wake_word_id = ")


def test_no_reload_after_training_in_lowest_memory(trainer, monkeypatch):
    monkeypatch.setattr(settings, "memory_use", "lowest")
    smart_memory._BORROW.count = 1
    smart_memory.borrow_end("wake-word training")
    assert trainer.log == [] and list(smart_memory.RINGS) == ["wake-word training"]


def test_the_scan_and_the_import_ring_when_they_end():
    import inspect

    from domovoi.workers import library_indexer
    from web.backend.api import files

    assert 'smart_memory.ring_cache_trim("library scan")' in inspect.getsource(library_indexer.index_music_dir)
    src = inspect.getsource(files.import_media)
    assert src.index("_confined_copytree(") < src.index('smart_memory.ring_cache_trim("import")')


# ─── honest numbers ─────────────────────────────────────────────────────────

_MEM = {"available": True, "total_bytes": 16 * 2**30, "free_bytes": 6 * 2**30, "cache_bytes": 3 * 2**30}


def test_up_to_is_what_runs_now_and_a_pending_limit_is_said_plainly():
    n = smart_memory.numbers_from(_MEM, None, [])
    assert n["in_use_bytes"] == 10 * 2**30 and n["up_to_bytes"] == 16 * 2**30
    assert n["ceiling"] == "system" and n["pending_gb"] is None
    pending = {"available": True, "pending": True, "requested": {"memory_gb": 10, "processors": None},
               "memory_gb": {"in_file": 10, "default": 16}}
    n = smart_memory.numbers_from(_MEM, pending, [])
    assert n["up_to_bytes"] == 16 * 2**30 and n["ceiling"] == "windows" and n["pending_gb"] == 10
    settled = {**pending, "pending": False}
    assert smart_memory.numbers_from(_MEM, settled, [])["pending_gb"] is None
    jsx = (REPO / "web/static/health.jsx").read_text(encoding="utf-8")
    assert "GB after the next restart" in jsx


def test_the_models_figure_is_what_sits_in_this_memory():
    rows = [{"name": "qwen3:8b", "size": 6 * 2**30, "size_vram": 6 * 2**30},      # all on the card
            {"name": "llama3.2:3b", "size": 3 * 2**30, "size_vram": 2**30}]        # partly
    n = smart_memory.numbers_from(_MEM, None, rows)
    assert n["models_bytes"] == 2 * 2**30
    assert n["cache_bytes"] == 3 * 2**30 and n["rest_bytes"] == 5 * 2**30


def test_no_regular_hours_reads_as_words():
    jsx = (REPO / "web/static/health.jsx").read_text(encoding="utf-8")
    fn = jsx[jsx.index("const healthMemoryUseHours"):jsx.index("const healthMemoryUseNumbers")]
    assert "no regular talking hours yet" in fn and "(d.hours || []).length" in fn


# ─── what Lowest memory offers (owner, 2026-12-04) ──────────────────────────


def test_the_smaller_model_is_the_floor_tiers():
    manifest = (REPO / "scripts/linux/provision-manifest.conf").read_text(encoding="utf-8")
    assert f"tier_floor_tool_model={smart_memory.SMALL_TOOL_MODEL}" in manifest
    assert ai_features.MODEL_DOWNLOAD_GB[smart_memory.SMALL_TOOL_MODEL] == 2.5


@pytest.mark.asyncio
async def test_choosing_lowest_memory_never_downloads(monkeypatch):
    """No download without an admin's explicit yes: saving the choice
    re-arms what is loaded and nothing else."""
    from domovoi.clients import ollama as ollama_mod

    async def refuse(*a, **kw):
        raise AssertionError("a model download started on its own")
        yield  # pragma: no cover

    monkeypatch.setattr(ollama_mod, "pull_model", refuse)
    monkeypatch.setattr(settings, "memory_use", "lowest")
    smart_memory.on_mode_change()
    await asyncio.sleep(0.05)
    src = (REPO / "domovoi/smart_memory.py").read_text(encoding="utf-8")
    assert "pull_model" not in src and "/api/pull" not in src
    info = await smart_memory.smaller_model()
    assert info["download_gb"] == 2.5 and "installed" in info


def test_the_page_asks_before_it_downloads():
    jsx = (REPO / "web/static/health.jsx").read_text(encoding="utf-8")
    card = jsx[jsx.index("const HealthMemoryUseCard"):jsx.index("const HealthLimitsCard")]
    assert card.count("'/api/models/pull'") == 1
    download_fn = card[card.index("const download = "):]
    assert download_fn.index("'/api/models/pull'") < download_fn.index(";\n")  # inside `download`
    # `download` runs only from the confirmation that names the size, which
    # only the offer button opens.
    assert card.count("onClick={download}") == 1
    confirm = card[card.index("ask === 'download' && ("):card.index("onClick={download}")]
    assert "small.download_gb" in confirm and "Yes, download it" in card
    assert "setAsk('download')" in card and "Download it…" in card


@pytest.mark.parametrize(("limits", "want"), [
    (None, None),
    ({"available": False}, None),
    ({"available": True, "memory_gb": {"min": 8, "max": 28, "default": 16, "chosen": 16, "in_file": None},
      "processors": {"chosen": 8, "in_file": None}, "requested": None, "training_gb": 24},
     {"available": True, "gb": 10, "current_gb": 16, "processors": None, "training_gb": 24}),
    ({"available": True, "memory_gb": {"min": 8, "max": 28, "default": 16, "chosen": 16, "in_file": None},
      "processors": {"chosen": 8, "in_file": 6}, "requested": {"memory_gb": 20, "processors": 4},
      "training_gb": 24},
     {"available": True, "gb": 10, "current_gb": 20, "processors": 4, "training_gb": 24}),
    # already at or under 10 GB, or a PC whose bounds don't reach 10
    ({"available": True, "memory_gb": {"min": 8, "max": 28, "default": 10, "chosen": 10, "in_file": 10},
      "processors": {}, "requested": None}, None),
    ({"available": True, "memory_gb": {"min": 12, "max": 28, "default": 16, "chosen": 16, "in_file": None},
      "processors": {}, "requested": None}, None),
])
def test_the_ten_gb_ceiling_offer(limits, want):
    got = smart_memory.ceiling_offer(limits)
    if want is None:
        assert got["available"] is False
    else:
        assert got == want


def test_the_ceiling_offer_says_what_it_costs_and_when_it_applies():
    jsx = (REPO / "web/static/health.jsx").read_text(encoding="utf-8")
    card = jsx[jsx.index("const HealthMemoryUseCard"):jsx.index("const HealthLimitsCard")]
    assert "'/api/models/host-limits'" in card and "restart_now: false" in card
    confirm = card[card.index("ask === 'ceiling' && d.ceiling_offer && ("):]
    assert "Training wake words needs" in confirm and "bigger AI models" in confirm
    assert "when Windows restarts" in confirm and "Restart Domovoi now" in confirm


def test_the_training_heads_up():
    jsx = (REPO / "web/static/settings.jsx").read_text(encoding="utf-8")
    assert ("Training needs about 24 GB of memory while it runs. Domovoi gives it back "
            in jsx) and "Answers may be slower until then." in jsx
    assert jsx.count("{WAKE_TRAIN_MEMORY_NOTE}") == 2


def test_threads_can_ring():
    ok = []
    t = threading.Thread(target=lambda: ok.append(smart_memory.ring_cache_trim("house backup")))
    t.start()
    t.join()
    assert ok == [False] and "house backup" in smart_memory.RINGS
