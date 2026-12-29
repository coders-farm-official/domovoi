"""The core's model queue and the headroom decision (domovoi/model_slots.py).

Voice goes first, typed before background, background never starts while
anything else waits; how many at once is decided from fake memory and
/api/ps figures, re-checked, falls back, follows the setting; the status
line; the request to the root helper only when a new number is decided;
the web's hold (web/backend/model_slot_client.py) and the core's route.
No Ollama, no network: every figure is a fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path

import httpx
import pytest

from domovoi import llm_activity, model_slots, voice_activity
from domovoi.config import settings
from domovoi.model_slots import BACKGROUND, TYPED, VOICE, Measurement, Scheduler, decide


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    model_slots._reset_for_tests()
    voice_activity._reset_for_tests()
    llm_activity.reset()
    monkeypatch.setattr(model_slots, "POLL_SEC", 0.01)
    yield
    model_slots._reset_for_tests()
    voice_activity._reset_for_tests()


async def _settle(n: int = 5) -> None:
    for _ in range(n):
        await asyncio.sleep(0.02)


# ─── The queue ──────────────────────────────────────────────────────────


async def test_voice_is_served_before_queued_typed_and_background():
    s = Scheduler(1)
    first = await s.acquire(TYPED, "already running")
    order: list[str] = []

    async def ask(p: str) -> None:
        key = await s.acquire(p, p)
        order.append(p)
        await asyncio.sleep(0.01)
        s.release(key)

    tasks = [asyncio.create_task(ask(BACKGROUND))]
    await _settle(1)
    tasks.append(asyncio.create_task(ask(TYPED)))
    await _settle(1)
    tasks.append(asyncio.create_task(ask(VOICE)))
    await _settle(2)
    assert order == []  # the running one is never stopped
    s.release(first)
    await asyncio.gather(*tasks)
    assert order == [VOICE, TYPED, BACKGROUND]


async def test_background_does_not_start_while_others_wait():
    s = Scheduler(1)
    t1 = await s.acquire(TYPED)
    bg = asyncio.create_task(s.acquire(BACKGROUND))
    await _settle(1)
    typed = asyncio.create_task(s.acquire(TYPED))
    await _settle(2)
    s.release(t1)
    await asyncio.wait_for(typed, 1.0)  # asked second, served first
    await _settle(2)
    assert not bg.done()
    s.release(typed.result())
    await asyncio.wait_for(bg, 1.0)


async def test_two_slots_typed_goes_past_background_after_a_short_wait(monkeypatch):
    """Review M6 / N1: with 2 slots everything but voice holds at most 1;
    a typed request behind background goes ahead after a short limit."""
    monkeypatch.setattr(model_slots, "TYPED_PAST_BACKGROUND_SEC", 0.2)
    s = Scheduler(2)
    b1 = await s.acquire(BACKGROUND)
    typed = asyncio.create_task(s.acquire(TYPED))
    await _settle(2)
    assert not typed.done()  # the other slot is voice's...
    v = await asyncio.wait_for(s.acquire(VOICE), 1.0)
    s.release(v)
    t = await asyncio.wait_for(typed, 1.0)  # ...until the typed request has waited long enough
    s.release(t)
    s.release(b1)


async def test_three_slots_typed_always_has_one_beside_background():
    s = Scheduler(3)
    b1 = await s.acquire(BACKGROUND)
    bg2 = asyncio.create_task(s.acquire(BACKGROUND))
    await _settle(2)
    assert not bg2.done()  # background alone: at most slots - 2
    t = await asyncio.wait_for(s.acquire(TYPED), 1.0)
    v = await asyncio.wait_for(s.acquire(VOICE), 1.0)  # and still one for voice
    for k in (t, v, b1):
        s.release(k)
    s.release(await asyncio.wait_for(bg2, 1.0))


async def test_two_typed_web_holds_and_voice_never_exceed_the_slots():
    """Review N1: Ollama is never sent more than it answers at once."""
    s = Scheduler(2)
    peak = 0

    async def hold(p: str, remote: bool, sec: float) -> None:
        nonlocal peak
        key = await s.acquire(p, p, remote=remote)
        peak = max(peak, s.holding())
        await asyncio.sleep(sec)
        s.release(key)

    tasks = [asyncio.create_task(hold(TYPED, True, 0.1)), asyncio.create_task(hold(TYPED, True, 0.1))]
    await _settle(1)
    tasks += [asyncio.create_task(hold(VOICE, False, 0.05)), asyncio.create_task(hold(VOICE, False, 0.05))]
    await asyncio.wait_for(asyncio.gather(*tasks), 3.0)
    assert peak == 2


async def test_voice_never_waits_behind_the_webs_holds():
    """Review H1(b): remote holds don't count against voice."""
    s = Scheduler(1)
    web = [await s.acquire(TYPED, "web", remote=True)]
    web.append(asyncio.create_task(s.acquire(TYPED, "web 2", remote=True)))
    await _settle(1)
    assert s.remote_open() == 2
    v = await asyncio.wait_for(s.acquire(VOICE), 1.0)
    # The core's own voice request does count: a second voice turn waits.
    v2 = asyncio.create_task(s.acquire(VOICE))
    await _settle(2)
    assert not v2.done()
    s.release(v)
    s.release(await asyncio.wait_for(v2, 1.0))
    web[1].cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await web[1]
    s.release(web[0])
    assert s.remote_open() == 0


async def test_one_slot_holds_typed_and_background_while_a_voice_turn_runs():
    s = Scheduler(1)
    async with voice_activity.turn("satellite"):
        key = await s.acquire(VOICE, "router")  # the turn's own calls go
        s.release(key)
        waiting = asyncio.create_task(_outside_turn(s))
        await _settle(3)
        assert not waiting.done()  # the answer after the router mustn't queue behind it
        key = await s.acquire(VOICE, "answer")
        s.release(key)
    await asyncio.wait_for(waiting, 1.0)


async def _outside_turn(s: Scheduler) -> None:
    # A task that isn't the turn's own code (a chat reply from elsewhere).
    token = voice_activity._in_turn.set(None)
    try:
        key = await s.acquire(TYPED, "chat")
        s.release(key)
    finally:
        voice_activity._in_turn.reset(token)


async def test_a_typed_turn_inside_voice_activity_is_typed_and_not_held_by_itself():
    s = Scheduler(1)
    with model_slots.as_priority(TYPED):
        async with voice_activity.turn("phone"):
            assert model_slots.current_priority() == TYPED
            key = await asyncio.wait_for(s.acquire(model_slots.current_priority()), 1.0)
            s.release(key)
    async with voice_activity.turn("satellite"):
        assert model_slots.current_priority() == VOICE
    assert model_slots.current_priority() == BACKGROUND
    model_slots.set_default_priority(TYPED)  # the web's default
    assert model_slots.current_priority() == TYPED
    assert model_slots.background_unless_tagged() == BACKGROUND


async def test_a_typed_turns_own_call_goes_ahead_of_a_gated_web_chat():
    """Review M1: a phone's typed turn (inside voice_activity.turn) isn't
    held up behind another typed request the voice gate holds back."""
    s = Scheduler(1)
    with model_slots.as_priority(TYPED):
        async with voice_activity.turn("phone"):
            router = await s.acquire(TYPED, "router")
            web = asyncio.create_task(s.acquire(TYPED, "web", remote=True))  # asked first
            await _settle(1)
            s.release(router)
            await _settle(2)
            assert not web.done()  # gated: the turn's answer is coming
            answer = await asyncio.wait_for(s.acquire(TYPED, "answer"), 1.0)
            s.release(answer)
    s.release(await asyncio.wait_for(web, 1.0))


async def test_a_cancelled_waiter_leaves_the_queue():
    s = Scheduler(1)
    key = await s.acquire(BACKGROUND)
    t = asyncio.create_task(s.acquire(TYPED))
    await _settle(1)
    t.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await t
    s.release(key)
    assert s.idle()
    assert s.snapshot()["waiting"] == {VOICE: 0, TYPED: 0, BACKGROUND: 0}


async def test_a_pause_holds_typed_never_voice_and_a_stale_holder_stops_counting(monkeypatch):
    s = Scheduler(1)
    s.pause("restart", max_sec=10)
    t = asyncio.create_task(s.acquire(TYPED))
    await _settle(2)
    assert not t.done()
    v = await asyncio.wait_for(s.acquire(VOICE), 1.0)  # voice is never paused (M4)
    s.release(v)
    s.resume()
    key = await asyncio.wait_for(t, 1.0)
    monkeypatch.setattr(model_slots, "MAX_HOLD_SEC", 0.0)
    assert s.holding() == 0  # left open by a bug: no longer counted
    s.release(key)


async def test_slot_is_a_no_op_until_the_queue_is_on():
    model_slots.SCHEDULER.set_capacity(1)
    hold = await model_slots.SCHEDULER.acquire(BACKGROUND)
    async with model_slots.slot(TYPED):  # off: straight through
        pass
    model_slots.enable(True)
    t = asyncio.create_task(model_slots.held(lambda: asyncio.sleep(0, "done"), TYPED))
    await _settle(2)
    assert not t.done()
    model_slots.SCHEDULER.release(hold)
    assert await asyncio.wait_for(t, 1.0) == "done"


async def test_a_task_holding_a_slot_does_not_wait_for_its_own_but_its_children_queue():
    model_slots.enable(True)
    model_slots.SCHEDULER.set_capacity(1)
    async with model_slots.slot(TYPED, "reply"):
        async with model_slots.slot(TYPED, "asked again mid-reply"):  # no deadlock
            assert model_slots.SCHEDULER.holding() == 1
        child = asyncio.create_task(model_slots.held(lambda: asyncio.sleep(0, "title"), BACKGROUND))
        await _settle(2)
        assert not child.done()  # a task it started queues for its own slot
    assert await asyncio.wait_for(child, 1.0) == "title"


async def test_the_transport_holds_a_slot_until_the_body_is_closed():
    model_slots.enable(True)
    model_slots.SCHEDULER.set_capacity(1)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"done": true}\n')

    transport = model_slots.SlotTransport(httpx.MockTransport(handler))
    async with httpx.AsyncClient(transport=transport, base_url="http://ollama.test") as c:
        async with c.stream("POST", "/api/chat", json={}) as r:
            assert model_slots.SCHEDULER.holding() == 1
            await r.aread()
        assert model_slots.SCHEDULER.holding() == 0
        await c.get("/api/tags")  # a listing takes no slot
        assert model_slots.SCHEDULER.holding() == 0


# ─── How many at once ───────────────────────────────────────────────────

GIB = 1024


def _m(**kw) -> Measurement:
    base = dict(mem_total_mib=32 * GIB, mem_available_mib=14 * GIB, cpu_cores=16,
                loaded={"llama3.2:3b": (3 * GIB, 0), "qwen3:8b": (6 * GIB, 0)},
                unloaded_weights_mib=0, slot_mib=1152, server_slots=1)
    base.update(kw)
    return Measurement(**base)


def test_headroom_decides_n_from_memory_and_cores():
    assert decide(_m()).slots == 2
    assert decide(_m(mem_total_mib=64 * GIB, mem_available_mib=40 * GIB)).slots == 3
    # A small house: no change.
    d = decide(_m(mem_total_mib=16 * GIB, mem_available_mib=9 * GIB))
    assert (d.slots, d.line) == (1, "1 at a time: not enough memory")
    # Not enough free memory for one more window plus the reserve.
    assert decide(_m(mem_available_mib=3 * GIB)).slots == 1
    # The voice models aren't loaded yet: their weights count too.
    assert decide(_m(mem_available_mib=8 * GIB, loaded={}, unloaded_weights_mib=6 * GIB)).slots == 1
    # Four cores per slot on the processor.
    d = decide(_m(cpu_cores=4))
    assert (d.slots, d.line) == (1, "1 at a time: not enough processor cores")
    assert decide(_m()).line == "Running 2 requests at once"


def test_headroom_on_the_graphics_card():
    gpu = {"qwen3:8b": (7 * GIB, 7 * GIB)}
    assert decide(_m(loaded=gpu, server_slots=4, cpu_cores=4)).slots == 4  # the installer's GPU number
    assert decide(_m(loaded=gpu, server_slots=1, gpu_free_mib=None)).slots == 1  # can't see the card: no raise
    assert decide(_m(loaded=gpu, server_slots=1, gpu_free_mib=8 * GIB)).slots == 2


def test_a_card_that_cant_hold_both_voice_models_doesnt_keep_four():
    """12 GB card, the installer's 4: only the 9 GB routing model is loaded
    (with 4 windows); the 2 GB answer model and its windows don't fit beside
    it, so the two would swap on every turn."""
    routing = {"qwen2.5:14b": (11 * GIB, 11 * GIB)}
    short = dict(loaded=routing, unloaded_weights_mib=2 * GIB, slot_mib=2304, server_slots=4)
    d = decide(_m(gpu_free_mib=1 * GIB, **short))
    assert (d.slots, d.line) == (1, "1 at a time: not enough memory")
    # The other one loaded instead: the big one isn't, and doesn't fit either.
    answers = {"llama3.2:3b": (6 * GIB, 6 * GIB)}
    assert decide(_m(loaded=answers, unloaded_weights_mib=9 * GIB, slot_mib=2304, server_slots=4,
                     gpu_free_mib=6 * GIB)).slots == 1
    # A 24 GB card with room for both keeps its 4.
    assert decide(_m(loaded=routing, unloaded_weights_mib=2 * GIB, slot_mib=2304, server_slots=4,
                     gpu_free_mib=12 * GIB)).slots == 4
    # At 1 already, the missing model still counts before going up.
    assert decide(_m(loaded=routing, unloaded_weights_mib=2 * GIB, slot_mib=2304, server_slots=1,
                     gpu_free_mib=5 * GIB)).slots == 1
    # Nothing to tell from (no nvidia-smi): the number is left alone.
    assert decide(_m(gpu_free_mib=None, **short)).slots == 4


def test_keeping_a_number_needs_less_than_raising_to_it():
    # 2 already applied: kept with the smaller reserve.
    assert decide(_m(mem_available_mib=2200, server_slots=2)).slots == 2
    # From 1, the same free memory isn't enough to go up.
    assert decide(_m(mem_available_mib=2200 + 1152, server_slots=1)).slots == 1
    # Memory low right now: 1, whatever else.
    d = decide(_m(mem_available_mib=900, server_slots=2))
    assert (d.slots, d.reason) == (1, "low_memory")
    # Going up needs the wider margin (M2): one window plus 4 GB free.
    assert decide(_m(mem_available_mib=1152 + 4000, server_slots=1)).slots == 1
    assert decide(_m(mem_available_mib=1152 + 4200, server_slots=1)).slots == 2


def test_a_check_with_the_models_unloaded_never_lowers():
    """Review M3: a GPU box whose models were unloaded at check time can't
    tell card from processor; it keeps its number (low memory still drops)."""
    assert decide(_m(loaded={}, server_slots=4, cpu_cores=4)).slots == 4
    assert decide(_m(loaded={}, server_slots=2, cpu_cores=4)).slots == 2
    assert decide(_m(loaded={}, server_slots=4, mem_available_mib=900)).slots == 1
    # Loaded on the processor with few cores: that does lower.
    assert decide(_m(server_slots=2, cpu_cores=4)).slots == 1


async def test_nothing_loaded_never_raises_on_a_graphics_card(helper, monkeypatch):
    """A check with the voice models unloaded used to go up to 3 by the
    box's memory and cores, and the card then swapped them on every turn."""
    from domovoi import smart_memory

    async def fake_apply(self, n):
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    monkeypatch.setattr(smart_memory, "router_on_gpu", lambda: True)
    h = model_slots.HEADROOM
    for _ in range(3):
        await h.check(_m(loaded={}, server_slots=1, mem_total_mib=128 * GIB, mem_available_mib=90 * GIB))
    assert (h.target, h.decision.slots) == (1, 1)


def test_cores_are_physical(monkeypatch):
    """Review L4: one slot per 4 PHYSICAL cores: 8 cores, 16 threads → 2."""
    import psutil

    monkeypatch.setattr(model_slots.os, "sched_getaffinity", lambda _pid: set(range(16)), raising=False)
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: 16 if logical else 8)
    assert model_slots._cpu_cores() == 8
    assert decide(_m(cpu_cores=model_slots._cpu_cores(), mem_total_mib=64 * GIB, mem_available_mib=40 * GIB)).slots == 2
    # A VM given 6 of them: never more than it may run on.
    monkeypatch.setattr(model_slots.os, "sched_getaffinity", lambda _pid: set(range(6)), raising=False)
    assert model_slots._cpu_cores() == 6
    # No physical count: half the threads.
    monkeypatch.setattr(psutil, "cpu_count", lambda logical=True: None if not logical else 6)
    assert model_slots._cpu_cores() == 3


@pytest.fixture
def helper(tmp_path, monkeypatch):
    """A Domovoi Ollama unit, the root helper's files, local Ollama."""
    unit = tmp_path / "ollama.service"
    unit.write_text("[Service]\nExecStart=/usr/local/bin/ollama serve\nUser=ollama\n", encoding="utf-8")
    path_unit = tmp_path / "domovoi-ollama-parallel.path"
    path_unit.write_text("[Path]\n", encoding="utf-8")
    req = tmp_path / "request"
    req.mkdir()
    monkeypatch.setattr(model_slots, "OLLAMA_UNIT_FILE", str(unit))
    monkeypatch.setattr(model_slots, "HELPER_PATH_UNIT", str(path_unit))
    monkeypatch.setattr(model_slots, "REQUEST_FILE", str(req / "parallel"))
    monkeypatch.setattr(model_slots, "STATE_FILE", str(tmp_path / "applied.json"))
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "ollama_parallel", "auto")
    monkeypatch.setattr(model_slots, "path_unit_active", lambda: True)
    return tmp_path


async def test_recheck_confirms_then_falls_back(helper, monkeypatch):
    applied: list[int] = []

    async def fake_apply(self, n):
        applied.append(n)
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    h = model_slots.HEADROOM
    # First check: starts from the unit's number (1), a 2 is only pending.
    await h.check(_m(server_slots=1))
    assert (h.target, h.pending, model_slots.SCHEDULER.capacity) == (1, 2, 1)
    await h.check(_m(server_slots=1))
    await _settle(1)
    assert h.target == 2 and applied == [2]  # confirmed: the helper is asked for 2
    # The core's own limit never runs above what Ollama runs with.
    assert model_slots.SCHEDULER.capacity == 1
    # Ollama now runs 2.
    await h.check(_m(server_slots=2))
    assert model_slots.SCHEDULER.capacity == 2
    # Headroom drops: after a confirming check, back to 1 at once in the core.
    await h.check(_m(server_slots=2, mem_available_mib=800))
    assert model_slots.SCHEDULER.capacity == 2
    await h.check(_m(server_slots=2, mem_available_mib=800))
    await _settle(1)
    assert model_slots.SCHEDULER.capacity == 1 and applied == [2, 1]


async def test_restarts_are_spaced_except_for_low_memory(helper, monkeypatch):
    """Review M2: at most one restart an hour; low memory goes at once."""
    applied: list[int] = []

    async def fake_apply(self, n):
        applied.append(n)
        self._last_apply = model_slots.time.monotonic()
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    h = model_slots.HEADROOM
    await h.check(_m(server_slots=1))
    await h.check(_m(server_slots=1))
    await _settle(1)
    assert applied == [2]
    # The restart didn't take (Ollama still runs 1): no second one within the hour.
    for _ in range(3):
        await h.check(_m(server_slots=1))
    await _settle(1)
    assert applied == [2]
    # Ollama runs 2 now; memory runs low: dropped and applied at once.
    await h.check(_m(server_slots=2, mem_available_mib=800))
    await h.check(_m(server_slots=2, mem_available_mib=800))
    await _settle(1)
    assert applied == [2, 1]
    # An hour on, a raise may go again.
    h._last_apply -= model_slots.MIN_APPLY_INTERVAL_SEC
    await h.check(_m(server_slots=1))
    await h.check(_m(server_slots=1))
    await _settle(1)
    assert applied == [2, 1, 2]


async def test_no_apply_while_the_path_unit_isnt_watching(helper, monkeypatch):
    """Review M4: a path unit that failed (start limit) or was turned off
    isn't written to, and the queue is never paused waiting for it."""
    monkeypatch.setattr(model_slots, "path_unit_active", lambda: False)
    h = model_slots.HEADROOM
    for _ in range(3):
        await h.check(_m(server_slots=1))
    await _settle(1)
    assert h.managed is False and h._apply_task is None
    assert not Path(model_slots.REQUEST_FILE).exists()
    h.target = 2
    assert await h.apply(2) is False
    assert "isn't running" in h.error and not model_slots.SCHEDULER.paused()
    assert not Path(model_slots.REQUEST_FILE).exists()


async def test_voice_waits_for_ollama_while_it_restarts(monkeypatch):
    """Review N2: a voice request during the restart waits for Ollama to
    come back (at most VOICE_RESTART_WAIT_SEC), rather than failing."""
    model_slots.enable(True)
    model_slots.SCHEDULER.set_capacity(1)
    h = model_slots.HEADROOM
    h.restarting = True
    asked = asyncio.create_task(model_slots.held(lambda: asyncio.sleep(0, "answered"), VOICE))
    await asyncio.sleep(0.5)
    assert not asked.done()
    h.restarting = False
    assert await asyncio.wait_for(asked, 1.0) == "answered"
    # Never longer than the limit; typed doesn't wait for it here (the
    # apply's pause holds typed and background).
    monkeypatch.setattr(model_slots, "VOICE_RESTART_WAIT_SEC", 0.3)
    h.restarting = True
    t0 = model_slots.time.monotonic()
    assert await asyncio.wait_for(model_slots.held(lambda: asyncio.sleep(0, "late"), VOICE), 2.0) == "late"
    assert model_slots.time.monotonic() - t0 >= 0.3
    assert await asyncio.wait_for(model_slots.held(lambda: asyncio.sleep(0, "t"), TYPED), 1.0) == "t"
    h.restarting = False


async def test_a_core_restart_keeps_the_hourly_spacing(helper, monkeypatch):
    """The helper's last restart (applied.json's ``at``) still counts
    after the core restarts."""
    import time as _t

    applied: list[int] = []

    async def fake_apply(self, n):
        applied.append(n)
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    state = Path(model_slots.STATE_FILE)
    recent = _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime(_t.time() - 600))
    state.write_text(json.dumps({"requested": 1, "applied": 1, "restarted": True, "at": recent, "error": None}),
                     encoding="utf-8")
    h = model_slots.HEADROOM
    await h.check(_m(server_slots=1))
    await h.check(_m(server_slots=1))
    await _settle(1)
    assert h.target == 2 and applied == []  # 10 minutes ago: not yet
    # A fresh core whose helper restarted two hours ago may go.
    model_slots._reset_for_tests()
    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    old = _t.strftime("%Y-%m-%dT%H:%M:%SZ", _t.gmtime(_t.time() - 7200))
    state.write_text(json.dumps({"requested": 1, "applied": 1, "restarted": True, "at": old, "error": None}),
                     encoding="utf-8")
    h = model_slots.HEADROOM
    await h.check(_m(server_slots=1))
    await h.check(_m(server_slots=1))
    await _settle(1)
    assert applied == [2]


def test_the_secret_is_written_by_rename(tmp_path, monkeypatch):
    from domovoi import admin_auth

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)
    renames: list[tuple[str, str]] = []
    real = model_slots.os.replace

    def spy(a, b):
        renames.append((Path(a).name, Path(b).name))
        return real(a, b)

    monkeypatch.setattr(model_slots.os, "replace", spy)
    path = model_slots.publish_secret()
    assert renames and renames[0][1] == model_slots.SECRET_FILE_NAME and renames[0][0].endswith(".tmp")
    assert path.read_text(encoding="ascii") == model_slots.slot_secret() + "\n"
    assert [p.name for p in tmp_path.iterdir()] == [model_slots.SECRET_FILE_NAME]


async def test_the_pause_covers_every_wait_of_an_apply():
    """Review L1."""
    assert model_slots.APPLY_PAUSE_SEC > model_slots.HELPER_WAIT_SEC + model_slots.OLLAMA_BACK_SEC


async def test_the_override_setting(helper, monkeypatch):
    applied: list[int] = []

    async def fake_apply(self, n):
        applied.append(n)
        return True

    monkeypatch.setattr(model_slots.Headroom, "apply", fake_apply)
    monkeypatch.setattr(settings, "ollama_parallel", "3")
    h = model_slots.HEADROOM
    d = await h.check(_m(server_slots=1, mem_total_mib=8 * GIB))
    await _settle(1)
    assert (d.slots, d.reason, h.target, applied) == (3, "override", 3, [3])
    assert h.status()["line"].startswith("1 at a time now; 3 at once (set by hand)")
    # Ollama outside Domovoi's control: the number sets only the core's limit.
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.30:11434")
    monkeypatch.setattr(settings, "ollama_parallel", "2")
    await h.check(_m(server_slots=None))
    assert model_slots.SCHEDULER.capacity == 2
    monkeypatch.setattr(settings, "ollama_parallel", "auto")
    d = await h.check(_m(server_slots=None))
    assert d.reason == "unmanaged" and model_slots.SCHEDULER.capacity == model_slots.UNMANAGED_SLOTS


def test_the_setting_is_validated():
    from domovoi.config import Settings
    from domovoi.config_schema import EDITABLE_FIELDS

    assert Settings(ollama_parallel=" 2 ").ollama_parallel == "2"
    assert Settings(ollama_parallel="lots").ollama_parallel == "auto"
    spec = {f.name: f for f in EDITABLE_FIELDS}["ollama_parallel"]
    assert spec.choices == ["auto", "1", "2", "3"] and spec.group == "Models"


async def test_the_status_line(helper, monkeypatch):
    h = model_slots.HEADROOM
    st = h.status()
    assert st["line"] == "1 at a time" and st["mode"] == "auto"
    monkeypatch.setattr(model_slots.Headroom, "apply", lambda self, n: asyncio.sleep(0, True))
    await h.check(_m(server_slots=2))
    st = h.status()
    assert st["line"] == "Running 2 requests at once" and st["slots"] == 2 and st["managed"] is True
    assert st["measured"]["mem_available_mib"] == 14 * GIB
    assert set(st["queue"]["waiting"]) == {VOICE, TYPED, BACKGROUND}
    await h.check(_m(server_slots=2, mem_total_mib=16 * GIB))
    await h.check(_m(server_slots=2, mem_total_mib=16 * GIB))
    assert h.status()["line"] == "1 at a time: not enough memory"


# ─── The launch config: only when decided ───────────────────────────────


async def test_unit_slots_reads_domovois_unit_only(helper):
    unit = Path(model_slots.OLLAMA_UNIT_FILE)
    assert model_slots.unit_slots() == 1
    unit.write_text("[Service]\nExecStart=/usr/local/bin/ollama serve\nEnvironment=OLLAMA_NUM_PARALLEL=3\n",
                    encoding="utf-8")
    assert model_slots.unit_slots() == 3
    unit.write_text("[Service]\nExecStart=/opt/other/ollama serve\n", encoding="utf-8")
    assert model_slots.unit_slots() is None
    assert model_slots.helper_installed() is True


async def test_no_request_is_written_when_the_number_does_not_change(helper, monkeypatch):
    monkeypatch.setattr(model_slots, "IDLE_WAIT_MAX_SEC", 1.0)
    h = model_slots.HEADROOM
    for _ in range(3):
        await h.check(_m(server_slots=2))
    await _settle(2)
    assert not Path(model_slots.REQUEST_FILE).exists()


async def test_apply_writes_the_request_at_an_idle_moment_and_waits_for_ollama(helper, monkeypatch):
    monkeypatch.setattr(model_slots, "HELPER_WAIT_SEC", 2.0)
    req = Path(model_slots.REQUEST_FILE)
    state = Path(model_slots.STATE_FILE)
    unit = Path(model_slots.OLLAMA_UNIT_FILE)
    sched = model_slots.SCHEDULER

    async def fake_helper():
        while not req.exists():
            await asyncio.sleep(0.02)
        n = int(req.read_text(encoding="ascii"))
        unit.write_text(f"[Service]\nExecStart=/usr/local/bin/ollama serve\nEnvironment=OLLAMA_NUM_PARALLEL={n}\n",
                        encoding="utf-8")
        state.write_text(json.dumps({"requested": n, "applied": n, "restarted": True, "at": "now", "error": None}),
                         encoding="utf-8")

    async def ollama_back(self, max_sec):
        return True

    monkeypatch.setattr(model_slots.Headroom, "_wait_ollama", ollama_back)
    warmed: list[str] = []
    import domovoi.llm_warmup as warmup

    monkeypatch.setattr(warmup, "schedule_warm_up", lambda reason: warmed.append(reason))
    h = model_slots.HEADROOM
    h.target = 2
    busy = await sched.acquire(TYPED, "a reply")
    helper_task = asyncio.create_task(fake_helper())
    apply = asyncio.create_task(h.apply(2))
    await asyncio.sleep(0.3)
    assert not req.exists()  # a reply is running: no restart under it
    sched.release(busy)
    assert await asyncio.wait_for(apply, 5.0) is True
    await helper_task
    assert req.read_text(encoding="ascii") == "2\n"
    assert model_slots.unit_slots() == 2 and h.error is None and warmed
    assert not sched.paused()


async def test_a_refused_apply_backs_off(helper, monkeypatch):
    monkeypatch.setattr(model_slots, "HELPER_WAIT_SEC", 2.0)
    req = Path(model_slots.REQUEST_FILE)
    state = Path(model_slots.STATE_FILE)

    async def refusing_helper():
        while not req.exists():
            await asyncio.sleep(0.02)
        state.write_text(json.dumps({"requested": 2, "applied": 1, "restarted": False, "at": "now",
                                     "error": "not Domovoi's ollama.service"}), encoding="utf-8")

    h = model_slots.HEADROOM
    h.target = 2
    t = asyncio.create_task(refusing_helper())
    assert await h.apply(2) is False
    await t
    assert "not Domovoi's ollama.service" in h.error and 2 in h._failed
    assert model_slots.SCHEDULER.capacity == 1 and not model_slots.SCHEDULER.paused()


def test_measure_reads_proc_meminfo(tmp_path, monkeypatch):
    mi = tmp_path / "meminfo"
    mi.write_text("MemTotal:       32768000 kB\nMemFree: 1 kB\nMemAvailable:   16384000 kB\n", encoding="ascii")
    assert model_slots._read_meminfo(str(mi)) == (32000, 16000)
    # A window of 0 (the server's default) is counted as Domovoi's own 8192.
    assert model_slots.slot_mib(0, 8192) == (8192 + 8192) * 144 // 1024
    assert model_slots.slot_mib(4096, 4096) == (4096 + 4096) * 144 // 1024


# ─── The web's hold and the core's route ────────────────────────────────


class _FakeRequest:
    def __init__(self) -> None:
        self.gone = False

    async def is_disconnected(self) -> bool:
        return self.gone


async def test_the_hold_route_grants_in_order_and_gives_back_on_disconnect(monkeypatch):
    from domovoi import model_slots_routes

    monkeypatch.setattr(model_slots_routes, "DISCONNECT_POLL_SEC", 0.01)
    model_slots.enable(True)
    sched = model_slots.SCHEDULER
    sched.set_capacity(1)
    voice = await sched.acquire(VOICE)
    req = _FakeRequest()
    gen = model_slots_routes.hold_lines(req, TYPED, "chat")
    first = asyncio.create_task(gen.__anext__())
    await _settle(2)
    assert not first.done()  # behind the voice turn's call
    sched.release(voice)
    assert await asyncio.wait_for(first, 1.0) == b"granted\n"
    assert sched.snapshot()["running"][TYPED] == 1
    req.gone = True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), 1.0)
    assert sched.holding() == 0


async def test_a_grant_that_lands_as_the_caller_goes_is_given_back(monkeypatch):
    """R7F-SLOTS-2: the slot is granted while the hold is asking whether
    the caller is still there, and the caller is gone. Nobody read the
    grant; it must not stay held until the 15-minute expiry."""
    from domovoi import model_slots_routes

    monkeypatch.setattr(model_slots_routes, "DISCONNECT_POLL_SEC", 0.01)
    model_slots.enable(True)
    sched = model_slots.SCHEDULER
    sched.set_capacity(1)
    voice = await sched.acquire(VOICE)

    class _GoesAsGranted:
        async def is_disconnected(self) -> bool:
            sched.release(voice)          # the grant lands during this await
            await _settle(3)
            return True

    gen = model_slots_routes.hold_lines(_GoesAsGranted(), TYPED, "chat")
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), 2.0)
    assert sched.holding() == 0


async def test_the_hold_route_refuses_voice_and_answers_at_once_when_off():
    from fastapi import HTTPException

    from domovoi import model_slots_routes

    with pytest.raises(HTTPException) as e:
        await model_slots_routes.hold_slot(_FakeRequest(), priority="voice", label="")
    assert e.value.status_code == 422
    r = await model_slots_routes.hold_slot(_FakeRequest(), priority="typed", label="chat")
    body = b"".join([chunk async for chunk in r.body_iterator])
    assert body == b"granted\n"
    st = await model_slots_routes.model_slots_status()
    assert st["line"] and st["mode"] == "auto"


async def test_the_hold_route_caps_open_holds():
    from fastapi import HTTPException

    from domovoi import model_slots_routes

    model_slots.enable(True)
    sched = model_slots.SCHEDULER
    # One holds, the rest wait: holds and waits both count.
    tasks = [asyncio.create_task(sched.acquire(TYPED, "web", remote=True))
             for _ in range(model_slots.MAX_REMOTE_OPEN)]
    await _settle(2)
    assert sched.remote_open() == model_slots.MAX_REMOTE_OPEN
    with pytest.raises(HTTPException) as e:
        await model_slots_routes.hold_slot(_FakeRequest(), priority="typed", label="one more")
    assert e.value.status_code == 429
    for t in tasks:
        if t.done():
            sched.release(t.result())
        else:
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert sched.remote_open() == 0


def _core_client():
    from fastapi.testclient import TestClient

    from domovoi.main import app

    return TestClient(app)


def test_only_the_webs_secret_opens_a_hold():
    """Review H1(a): the household device token and an admin Bearer are
    refused at /v1/model-slots/hold; only the core's secret for the web
    gets in (the queue is off here, so it answers granted at once)."""
    from domovoi import admin_auth

    c = _core_client()
    params = {"priority": "typed", "label": "chat"}
    assert c.post("/v1/model-slots/hold", params=params).status_code == 401
    r = c.post("/v1/model-slots/hold", params=params,
               headers={admin_auth.DEVICE_TOKEN_HEADER: "a-household-token"})
    assert r.status_code == 401
    r = c.post("/v1/model-slots/hold", params=params, headers={"Authorization": "Bearer an-admin-token"})
    assert r.status_code == 401
    r = c.post("/v1/model-slots/hold", params=params, headers={model_slots.SECRET_HEADER: "wrong"})
    assert r.status_code == 401
    r = c.post("/v1/model-slots/hold", params=params,
               headers={model_slots.SECRET_HEADER: model_slots.slot_secret()})
    assert r.status_code == 200 and r.text == "granted\n"


def test_the_secret_file_is_private_and_read_by_the_web(tmp_path, monkeypatch):
    import os
    import stat
    import sys

    from domovoi import admin_auth
    from web.backend import model_slot_client

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)
    assert model_slot_client._secret_headers() == {}  # not written yet: no header
    path = model_slots.publish_secret()
    assert path == tmp_path / model_slots.SECRET_FILE_NAME
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert model_slot_client._secret_headers() == {model_slots.SECRET_HEADER: model_slots.slot_secret()}


def test_the_routes_are_on_the_core_app():
    from domovoi.main import app
    from domovoi.webkit import iter_plugin_routes

    paths = {getattr(r, "path", None) for r in iter_plugin_routes([app.router])}
    assert {"/v1/model-slots/hold", "/v1/admin/model-slots"} <= paths


async def test_the_web_gate_goes_ahead_when_the_core_cant_be_asked(monkeypatch):
    from web.backend import model_slot_client

    monkeypatch.setattr(model_slot_client, "domovoi_url", lambda: "http://127.0.0.1:9")
    monkeypatch.setattr(model_slot_client, "CONNECT_SEC", 0.5)
    model_slot_client.install()
    try:
        assert model_slots.current_priority() == TYPED
        async with model_slots.slot(None, "chat") as p:
            assert p == TYPED
    finally:
        model_slot_client.uninstall()
    assert not model_slots.enabled()


async def test_the_web_gate_holds_the_cores_slot_with_the_secret(monkeypatch):
    """The web's hold, over an in-memory transport that streams (a granted
    line, then held until closed); it presents the core's secret."""
    from web.backend import model_slot_client

    released = asyncio.Event()
    seen: list[tuple[str, str | None]] = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"granted\n"
            await asyncio.sleep(3600)

        async def aclose(self) -> None:
            released.set()

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            assert request.url.path == "/v1/model-slots/hold"
            seen.append((request.url.params["priority"], request.headers.get(model_slots.SECRET_HEADER)))
            return httpx.Response(200, stream=Stream())

    real = httpx.AsyncClient

    def client(**kw):
        kw["transport"] = Transport()
        return real(**kw)

    monkeypatch.setattr(model_slot_client.httpx, "AsyncClient", client)
    monkeypatch.setattr(model_slot_client, "domovoi_url", lambda: "http://core.test")
    monkeypatch.setattr(model_slots, "read_secret_file", lambda: "s3cret")
    async with model_slot_client.hold(BACKGROUND, "title"):
        assert seen == [(BACKGROUND, "s3cret")] and not released.is_set()
    assert released.is_set()
