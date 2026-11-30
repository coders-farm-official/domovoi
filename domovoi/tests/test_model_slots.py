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
    s = Scheduler(2)
    # Two slots: one is kept for voice, so the typed request below waits
    # while the first typed one runs; the background one waits behind it
    # even when it asked first... and a free slot appears for nobody but voice.
    t1 = await s.acquire(TYPED)
    bg = asyncio.create_task(s.acquire(BACKGROUND))
    await _settle(1)
    typed = asyncio.create_task(s.acquire(TYPED))
    await _settle(2)
    assert not bg.done() and not typed.done()
    v = await asyncio.wait_for(s.acquire(VOICE), 1.0)  # voice gets its slot at once
    s.release(v)
    s.release(t1)
    await asyncio.wait_for(typed, 1.0)
    await _settle(2)
    assert not bg.done()  # typed holds the non-voice slot; background still waits
    s.release(typed.result())
    await asyncio.wait_for(bg, 1.0)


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


async def test_a_pause_holds_grants_and_a_stale_holder_stops_counting(monkeypatch):
    s = Scheduler(1)
    s.pause("restart", max_sec=10)
    t = asyncio.create_task(s.acquire(VOICE))
    await _settle(2)
    assert not t.done()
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


def test_keeping_a_number_needs_less_than_raising_to_it():
    # 2 already applied: kept with the smaller reserve.
    assert decide(_m(mem_available_mib=2200, server_slots=2)).slots == 2
    # From 1, the same free memory isn't enough to go up.
    assert decide(_m(mem_available_mib=2200 + 1152, server_slots=1)).slots == 1
    # Memory low right now: 1, whatever else.
    d = decide(_m(mem_available_mib=900, server_slots=2))
    assert (d.slots, d.reason) == (1, "low_memory")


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
    assert model_slots.slot_mib(0, 8192) == (4096 + 8192) * 144 // 1024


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


def test_the_routes_are_on_the_core_app():
    from domovoi.main import app
    from domovoi.webkit import iter_plugin_routes

    paths = {getattr(r, "path", None) for r in iter_plugin_routes([app.router])}
    assert {"/v1/model-slots/hold", "/v1/admin/model-slots"} <= paths


async def test_the_web_gate_goes_ahead_when_the_core_cant_be_asked(monkeypatch):
    from web.backend import model_slot_client

    monkeypatch.setattr(model_slot_client, "domovoi_url", lambda: "http://127.0.0.1:9")

    async def no_auth():
        return {}

    monkeypatch.setattr(model_slot_client, "service_auth_headers", no_auth)
    monkeypatch.setattr(model_slot_client, "CONNECT_SEC", 0.5)
    model_slot_client.install()
    try:
        assert model_slots.current_priority() == TYPED
        async with model_slots.slot(None, "chat") as p:
            assert p == TYPED
    finally:
        model_slot_client.uninstall()
    assert not model_slots.enabled()


async def test_the_web_gate_holds_the_cores_slot(monkeypatch):
    """The web's hold against the core's own route, over an in-memory
    transport that streams (a granted line, then held until closed)."""
    from web.backend import model_slot_client

    released = asyncio.Event()
    granted_for: list[str] = []

    class Stream(httpx.AsyncByteStream):
        def __init__(self, prio: str) -> None:
            self.prio = prio

        async def __aiter__(self):
            granted_for.append(self.prio)
            yield b"granted\n"
            await asyncio.sleep(3600)

        async def aclose(self) -> None:
            released.set()

    class Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            assert request.url.path == "/v1/model-slots/hold"
            return httpx.Response(200, stream=Stream(request.url.params["priority"]))

    real = httpx.AsyncClient

    def client(**kw):
        kw["transport"] = Transport()
        return real(**kw)

    monkeypatch.setattr(model_slot_client.httpx, "AsyncClient", client)
    monkeypatch.setattr(model_slot_client, "domovoi_url", lambda: "http://core.test")

    async def no_auth():
        return {}

    monkeypatch.setattr(model_slot_client, "service_auth_headers", no_auth)
    async with model_slot_client.hold(BACKGROUND, "title"):
        assert granted_for == [BACKGROUND] and not released.is_set()
    assert released.is_set()
