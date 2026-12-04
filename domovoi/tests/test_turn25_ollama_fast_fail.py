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


async def test_connect_timeout_counts_as_unreachable() -> None:
    class _Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectTimeout("timed out", request=request)

    gate = ollama_mod._reach_gate(_Slow())
    with pytest.raises(httpx.ConnectTimeout):
        await gate.handle_async_request(httpx.Request("GET", "http://192.168.1.20:11434/api/ps"))
    assert ollama_mod.known_unreachable("http://192.168.1.20:11434")


def test_client_connect_limit_is_short_and_separate_from_read() -> None:
    c = ollama_mod.RealOllamaClient(url=DEAD, qa_model="qa", tool_model="tool")
    limits = c._client._client.timeout
    assert limits.connect == ollama_mod.OLLAMA_CONNECT_TIMEOUT_SEC <= 1.5
    assert limits.read == settings.ollama_timeout_sec
    twin = c.for_cold_start()._client._client.timeout
    assert twin.connect == ollama_mod.OLLAMA_CONNECT_TIMEOUT_SEC
    assert twin.read >= settings.ollama_load_timeout_sec


async def test_dead_server_turn_calls_fail_well_inside_the_interim_delay() -> None:
    """Against a port nothing listens on: the warmth check, the routing
    call and the answer (with its retry) together stay well under
    INTERIM_AFTER_SEC, where they used to take ~6 s."""
    c = ollama_mod.RealOllamaClient(url=DEAD, qa_model="qa", tool_model="tool")
    t0 = time.monotonic()
    assert await c.cold_models("tool") is None
    try:
        await c.route("fix the wifi", [])  # answers nothing (or raises)
    except Exception:  # noqa: BLE001
        pass
    assert await c.cold_models("qa") is None
    for _ in range(2):
        with pytest.raises(Exception):
            async for _chunk in c.stream_qa("tell me a joke"):
                pass
    took = time.monotonic() - t0
    assert took < interim.INTERIM_AFTER_SEC - 1.0, took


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
