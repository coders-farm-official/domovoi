"""TURN-25: a dead model server reaches the outage line fast, with no
"One moment." before it.

The ~6 s was not one timeout but several connection attempts in a row
(warmth checks, the routing call, the answer and its retry), each paying
for a refused connect — ~2 s apiece on Windows. Now the connect has its
own short limit, a failed connect fails the next requests to that server
at once for UNREACHABLE_HOLD_SEC, and no interim line is said once the
failure is known.
"""

from __future__ import annotations

import asyncio
import time
import types

import httpx
import pytest

from domovoi import interim, router
from domovoi.clients import ollama as ollama_mod
from domovoi.config import settings

DEAD = "http://127.0.0.1:9"


@pytest.fixture(autouse=True)
def _fresh_gate():
    ollama_mod._unreachable_until.clear()
    yield
    ollama_mod._unreachable_until.clear()


class _Inner(httpx.AsyncBaseTransport):
    def __init__(self, fail: bool) -> None:
        self.fail = fail
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.fail:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"ok": True}, request=request)


async def test_gate_fails_the_next_request_at_once_then_recovers(monkeypatch) -> None:
    inner = _Inner(fail=True)
    gate = ollama_mod._reach_gate(inner)
    req = httpx.Request("POST", "http://192.168.1.20:11434/api/chat")
    with pytest.raises(httpx.ConnectError):
        await gate.handle_async_request(req)
    assert ollama_mod.known_unreachable("http://192.168.1.20:11434")
    with pytest.raises(httpx.ConnectError):
        await gate.handle_async_request(req)
    assert inner.calls == 1, "the second request never tried to connect"
    # Another server is not affected.
    other = httpx.Request("GET", "http://192.168.1.21:11434/api/ps")
    inner.fail = False
    assert (await gate.handle_async_request(other)).status_code == 200
    # The hold runs out; a connect that works clears the mark.
    monkeypatch.setattr(ollama_mod, "UNREACHABLE_HOLD_SEC", 0.0)
    ollama_mod.note_unreachable(req.url)
    assert (await gate.handle_async_request(req)).status_code == 200
    assert not ollama_mod.known_unreachable("http://192.168.1.20:11434")


async def test_a_connect_timeout_fails_only_its_own_request() -> None:
    """A slow accept on a loaded box is not a dead server: the timed-out
    request fails, the next one still tries."""
    class _Slow(httpx.AsyncBaseTransport):
        calls = 0

        async def handle_async_request(self, request):
            _Slow.calls += 1
            if _Slow.calls == 1:
                raise httpx.ConnectTimeout("timed out", request=request)
            return httpx.Response(200, json={}, request=request)

    gate = ollama_mod._reach_gate(_Slow())
    req = httpx.Request("GET", "http://192.168.1.20:11434/api/ps")
    with pytest.raises(httpx.ConnectTimeout):
        await gate.handle_async_request(req)
    assert not ollama_mod.known_unreachable("http://192.168.1.20:11434")
    assert (await gate.handle_async_request(req)).status_code == 200
    assert _Slow.calls == 2


async def test_ps_connect_timeout_opens_the_window(monkeypatch) -> None:
    """TURN-25 cycle 2: on Windows a refused connect takes ~2.04 s, past
    the warmth check's 2 s limit, so it reads as a connect timeout. That
    opens the window too (no "One moment.", no ~6 s turn); a READ timeout
    (it connected) does not."""
    class _Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            raise httpx.ConnectTimeout("timed out", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    assert await ollama_mod._ps_or_none("http://192.168.1.20:11434", 2.0) is None
    assert ollama_mod.known_unreachable("http://192.168.1.20:11434")
    ollama_mod._unreachable_until.clear()

    class _SlowRead(_Client):
        async def get(self, url):
            raise httpx.ReadTimeout("slow", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _SlowRead)
    assert await ollama_mod._ps_or_none("http://192.168.1.20:11434", 2.0) is None
    assert not ollama_mod.known_unreachable("http://192.168.1.20:11434")

    class _Refused(_Client):
        async def get(self, url):
            raise httpx.ConnectError("refused", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "AsyncClient", _Refused)
    assert await ollama_mod._ps_or_none("http://192.168.1.20:11434", 2.0) is None
    assert ollama_mod.known_unreachable("http://192.168.1.20:11434")


def test_client_connect_limit_is_short_and_separate_from_read() -> None:
    c = ollama_mod.RealOllamaClient(url=DEAD, qa_model="qa", tool_model="tool")
    limits = c._client._client.timeout
    assert limits.connect == ollama_mod.OLLAMA_CONNECT_TIMEOUT_SEC < interim.INTERIM_AFTER_SEC
    assert limits.read == settings.ollama_timeout_sec
    twin = c.for_cold_start()._client._client.timeout
    assert twin.connect == ollama_mod.OLLAMA_CONNECT_TIMEOUT_SEC
    assert twin.read >= settings.ollama_load_timeout_sec


async def test_dead_server_turn_calls_fail_well_inside_the_interim_delay() -> None:
    """Against a port nothing listens on: once one request has seen the
    refusal, the rest of the turn's calls (the warmth check, the routing
    call, the answer and its retry) fail at once, where each used to pay for its own
    refused connect (~2 s apiece on Windows)."""
    c = ollama_mod.RealOllamaClient(url=DEAD, qa_model="qa", tool_model="tool")
    t0 = time.monotonic()
    with pytest.raises(Exception):
        async for _chunk in c.stream_qa("fix the wifi"):
            pass
    # The first call pays for the refusal: nothing on Linux; on Windows
    # ~2 s for the refused connect. The short /api/version check before it
    # reads a ~2 s refusal as a connect timeout (its own 2 s limit), which
    # opens the window as the refusal would, so the call after it fails at
    # once (TURN-25 cycle 2).
    first = time.monotonic() - t0
    assert first < ollama_mod.OLLAMA_CONNECT_TIMEOUT_SEC + 0.5, first
    assert ollama_mod.known_unreachable(DEAD)
    t1 = time.monotonic()
    assert await c.cold_models("qa") is None
    try:
        await c.route("what time is it", [{"type": "function", "function": {"name": "clock"}}])
    except Exception:  # noqa: BLE001 — answers nothing, or raises
        pass
    for _ in range(2):
        with pytest.raises(Exception):
            async for _chunk in c.stream_qa("tell me a joke"):
                pass
    rest = time.monotonic() - t1
    assert rest < 0.5, rest


async def test_the_warmth_check_stays_inside_its_own_limit() -> None:
    """/api/ps is asked with a 2 s limit: the connect gets no more than
    that, even though other requests may take 2.5 s to connect."""
    t0 = time.monotonic()
    assert await ollama_mod._ps_or_none(DEAD, 2.0) is None
    assert time.monotonic() - t0 < 2.5


def _ctx(said: list[str]) -> types.SimpleNamespace:
    async def speak(line, handler=None):
        said.append(line)
        return True

    return types.SimpleNamespace(
        speak_interim=speak, interim_said=[], turn_started=time.monotonic() - 10.0,
    )


async def _refused():
    await asyncio.sleep(0.05)
    raise ConnectionError("Failed to connect to Ollama")


async def test_no_interim_line_once_the_failure_is_known(monkeypatch) -> None:
    """A turn already past INTERIM_AFTER_SEC (its routing call failed
    slowly) waits on the Q&A model: with the server known down, the line
    is not said — only the outage line follows."""
    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)
    ollama_mod.note_unreachable(settings.ollama_url)
    said: list[str] = []
    with pytest.raises(ConnectionError):
        await router._waiting_for_model(_ctx(said), interim.UNKNOWN, _refused())
    assert said == []
    assert router._model_wait_line(interim.UNKNOWN) == ""


async def test_interim_line_still_said_for_a_slow_live_model(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)

    async def slow():
        await asyncio.sleep(0.05)
        return "ok"

    said: list[str] = []
    assert await router._waiting_for_model(_ctx(said), interim.WARM, slow()) == "ok"
    assert said == [interim.SLOW_TEXT]


async def test_streamed_answer_says_no_line_once_the_server_is_known_down(monkeypatch) -> None:
    """The streamed Q&A path (streaming._speak_streamed_answer): its wait
    line is read when due, and is silent while the model server is known
    unreachable — the room hears only the outage line, no "One moment."."""
    from domovoi.tests.test_interim_lines import _run_turn

    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.1)
    ollama_mod.note_unreachable(settings.ollama_url)
    seen, starts, _ = await _run_turn(
        monkeypatch, [0.4, "The AI isn't answering right now."], interim.SLOW_TEXT,
    )
    assert interim.SLOW_TEXT not in seen["synth"]
    assert [s["text"] for s in starts] == ["The AI isn't answering right now."]


async def test_streamed_answer_still_says_the_line_for_a_slow_live_model(monkeypatch) -> None:
    from domovoi.tests.test_interim_lines import _run_turn

    monkeypatch.setattr(settings, "ollama_cold_start_notice", True)
    monkeypatch.setattr(interim, "INTERIM_AFTER_SEC", 0.1)
    seen, starts, _ = await _run_turn(monkeypatch, [0.4, "Ulaanbaatar."], interim.SLOW_TEXT)
    assert seen["synth"][0] == interim.SLOW_TEXT


async def test_the_gates_own_refusal_does_not_hold_the_window_open(monkeypatch) -> None:
    """The /api/version check goes through the gate: while the window is
    open the gate's own "refused moments ago" error must not restart it."""
    c = ollama_mod.RealOllamaClient(url=DEAD, qa_model="qa", tool_model="tool")
    ollama_mod.note_unreachable(DEAD)
    until = dict(ollama_mod._unreachable_until)
    await asyncio.sleep(0.01)
    assert await c._server_version() is None
    assert ollama_mod._unreachable_until == until
