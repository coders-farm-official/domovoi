"""AI off: nothing at all is asked of a model server.

One table of every way Domovoi (or an add-on) reaches one. With AI off none
of them may open a connection, a listing or a model's name included; with AI
on each one does, so a row that stopped dialling for some other reason shows.

A new way there is added here: the last two tests fail when a file that
reaches a model server gains a request (``test_model_imports.SENDS``) or
builds a client that skips the AI-off refusal.
"""

from __future__ import annotations

import ast
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from domovoi import ai_features, config_env_writer, llm_endpoint, model_place
from domovoi.clients import ollama, openai_compat
from domovoi.config import settings
from domovoi.router import offered_tool_schemas
from domovoi.tests.test_model_imports import NAMES_ONLY, SENDS, SENDS_WORDS, _sources

MESSAGES = [{"role": "user", "content": "the gate code is 4821"}]


@pytest.fixture
def server(monkeypatch, tmp_path):
    """A model server on this computer that counts who connects."""
    dialled: list[object] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self):
            body = json.dumps({
                "models": [{"name": "m", "model": "m"}], "data": [{"id": "m"}], "version": "99.0.0",
                "message": {"role": "assistant", "content": "ok"}, "done": True,
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
            }).encode() + b"\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _take(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self._send()

        do_GET = do_POST = do_DELETE = do_PATCH = do_PUT = _take

    class Counting(ThreadingHTTPServer):
        daemon_threads = True

        def get_request(self):
            got = super().get_request()
            dialled.append(got[1])
            return got

    httpd = Counting(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OLLAMA_URL", url)
    for name, value in (("ollama_url", url), ("ollama_model", "m"), ("ollama_tool_model", "m"),
                        ("ollama_vision_model", "llava"), ("letta_base_url", url), ("use_stubs", False)):
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(model_place, "_said", {})
    monkeypatch.setattr(model_place, "_asking", set())
    monkeypatch.setattr(ollama, "_client", None)
    ollama._unreachable_until.clear()
    yield url, dialled
    ollama._unreachable_until.clear()
    httpd.shutdown()
    httpd.server_close()


async def _drain(stream):
    return [piece async for piece in stream]


def _voice(url):
    return ollama.RealOllamaClient(url=url, qa_model="m", tool_model="m")


def _endpoint(url):
    return llm_endpoint.Endpoint(kind=llm_endpoint.OPENAI, url=url, api_key="", plain_http_ok="", internet_ok="")


async def _other(url, *, streamed):
    target = await model_place.judge("m", endpoint=_endpoint(url))
    if streamed:
        return await _drain(openai_compat.stream(target, MESSAGES, read_timeout=5))
    return await openai_compat.complete(target, MESSAGES, read_timeout=5)


async def _as_other_kind(url, call):
    config_env_writer.write_env_values(
        {"llm_kind": "openai", "llm_openai_url": url, "llm_openai_model": "m"})
    return await call()


async def _plugin(url, method, path):
    from domovoi.sdk.http import HttpFactory

    async with HttpFactory().client() as client:
        await client.request(method, url + path, **({"json": {"model": "m"}} if method == "POST" else {}))


async def _web_plugin(url):
    from web.backend.plugin_host import WebPluginContext

    async with WebPluginContext("kiwix").http() as client:
        await client.get(url + "/api/tags")


async def _touch(url):
    from domovoi.sdk import http

    await http._send_touch("m", "5m", url + "/api/chat")


async def _release(url):
    from domovoi.chat_video import runner

    await runner.RealBrains().release_vision()


async def _homelab(url):
    from domovoi.handlers import homelab

    await homelab._query_loaded_models()


async def _rearm(url):
    from domovoi import smart_memory

    await smart_memory.rearm_loaded()


async def _smaller(url):
    from domovoi import smart_memory

    await smart_memory.smaller_model()


async def _wait_for_restart(url):
    from domovoi import model_slots

    headroom = model_slots.Headroom.__new__(model_slots.Headroom)
    await headroom._wait_ollama(1.5)


async def _warm_up(url):
    from domovoi import llm_warmup

    await llm_warmup.warm_up_models("test")


async def _bare_client(url):
    import httpx

    async with httpx.AsyncClient(**model_place.route(url)) as client:
        await client.get(url + "/api/tags")


def _thread(function, *args):
    return asyncio.to_thread(function, *args)


#: name -> one way to a model server, given its address.
CALLERS = {
    "installed list": lambda url: ollama.tags_or_none(),
    "installed list, or empty": lambda url: ollama.list_models(),
    "loaded models": lambda url: ollama.ps(),
    "server version": lambda url: ollama.server_version(),
    "a model's own instructions": lambda url: ollama.model_system_or_none("m"),
    "remove a model": lambda url: ollama.delete_model("m"),
    "download a model": lambda url: _drain(ollama.pull_model("m")),
    "typed chat and every job through it": lambda url: _drain(ollama.chat_stream(MESSAGES, model="m")),
    "tool routing": lambda url: _voice(url).route("turn on the kettle", offered_tool_schemas("")),
    "answers": lambda url: _voice(url).qa("why"),
    "answers, cold": lambda url: _voice(url).for_cold_start().qa("why"),
    "answers with doubt": lambda url: _voice(url).qa_with_uncertainty("why"),
    "streamed answers": lambda url: _drain(_voice(url).stream_qa("why")),
    "memory extraction": lambda url: _voice(url).extract_memories("user: hi"),
    "search subject": lambda url: _voice(url).extract_search_subject("who won"),
    "voice warm-up": lambda url: _voice(url).warm_up([]),
    "voice preload": lambda url: _voice(url).preload([]),
    "cold models": lambda url: _voice(url).cold_models("qa"),
    "missing models": lambda url: _voice(url).missing_models("qa"),
    "voice client's version check": lambda url: _voice(url)._server_version(),
    "where a model runs": lambda url: _thread(model_place.ask_ollama, url, "m"),
    "placement": lambda url: _thread(model_place.placement, "qa"),
    "what is said first": lambda url: _thread(model_place.waiting_line, "qa"),
    "refusal check": lambda url: _thread(model_place.refusal_for, "m"),
    "the waiting cards": lambda url: _thread(model_place.internet_models),
    "library check": lambda url: _thread(model_place.library_ok, "vision"),
    "homelab status": _homelab,
    "keep loaded": _rearm,
    "smaller model offer": _smaller,
    "wait after a restart": _wait_for_restart,
    "boot warm-up": _warm_up,
    "add-on keep-alive": _touch,
    "video job's unload": _release,
    "add-on listing": lambda url: _plugin(url, "GET", "/api/tags"),
    "add-on request": lambda url: _plugin(url, "POST", "/api/generate"),
    "web add-on listing": _web_plugin,
    "any client built for a model server": _bare_client,
    "other server: model list": lambda url: openai_compat.list_models(_endpoint(url)),
    "other server: test connection": lambda url: openai_compat.test_connection(_endpoint(url)),
    "other server: whole reply": lambda url: _other(url, streamed=False),
    "other server: streamed reply": lambda url: _other(url, streamed=True),
    "other server: installed list": lambda url: _as_other_kind(url, ollama.tags_or_none),
    "other server: typed chat": lambda url: _as_other_kind(
        url, lambda: _drain(ollama.chat_stream(MESSAGES, model="m"))),
    "other server: voice answers": lambda url: _as_other_kind(url, lambda: ollama.RealOpenAIClient().qa("why")),
    "other server: where a model runs": lambda url: _as_other_kind(
        url, lambda: _thread(model_place.ask_ollama, url, "m")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [False, True], ids=["AI off", "AI on"])
@pytest.mark.parametrize("name", list(CALLERS))
async def test_with_ai_off_no_caller_dials_the_model_server(server, monkeypatch, name, on) -> None:
    from domovoi import llm_warmup

    url, dialled = server
    monkeypatch.setattr(llm_warmup, "_RETRY_DELAY_SEC", 0.0)
    with ai_features.override(on):
        try:
            await asyncio.wait_for(CALLERS[name](url), 30)
        except Exception:  # noqa: BLE001 — who connected is what is checked
            pass
        await asyncio.sleep(0.05)
    if on:
        assert dialled, f"{name} no longer reaches the server: the AI-off row proves nothing"
    else:
        assert dialled == [], name


@pytest.mark.asyncio
async def test_chat_voice_mode_asks_letta_nothing_with_ai_off(server, monkeypatch) -> None:
    pytest.importorskip("letta_client")
    from domovoi.clients import letta
    from domovoi.plugins_runtime.letta_resync import resync_tools

    _url, dialled = server
    monkeypatch.setattr(settings, "chat_mode_enabled", True)
    with ai_features.override(False):
        for call in (lambda: letta.RealLettaClient().agents_remote(),
                     lambda: letta.RealLettaClient().agents_internet(),
                     lambda: letta.RealLettaClient().ensure_agent(agent_key="k"),
                     resync_tools):
            try:
                await asyncio.wait_for(call(), 30)
            except Exception:  # noqa: BLE001
                pass
    assert dialled == []


@pytest.mark.asyncio
async def test_the_chat_tool_resync_is_skipped_with_ai_off(server, monkeypatch) -> None:
    from domovoi.plugins_runtime.letta_resync import resync_tools

    _url, dialled = server
    monkeypatch.setattr(settings, "chat_mode_enabled", True)
    with ai_features.override(False):
        assert (await resync_tools())["skipped"] is True
    assert dialled == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["judge", "other server send"])
async def test_ai_switched_off_on_the_way_stops_the_send(server, monkeypatch, path) -> None:
    url, dialled = server
    on = [True]
    monkeypatch.setattr(ai_features, "turned_off", lambda: not on[0])
    if path == "judge":
        async def switched_off_meanwhile(*_a):
            on[0] = False

        monkeypatch.setattr(model_place, "require", switched_off_meanwhile)
        with pytest.raises(ai_features.AITurnedOff):
            await model_place.judge("m", base=url)
    else:
        async with openai_compat._Call(_endpoint(url), 5, None) as call:
            on[0] = False
            with pytest.raises(ai_features.AITurnedOff):
                call.stream("POST", "/v1/chat/completions", {})
    assert dialled == []


@pytest.mark.asyncio
async def test_the_admins_model_buttons_are_refused_with_ai_off(server) -> None:
    from fastapi import HTTPException

    from domovoi import main
    from web.backend.api import models

    _url, dialled = server
    with ai_features.override(False):
        for call in (lambda: models.start_pull(models.PullBody(model="m")),
                     lambda: models.delete_installed("m"),
                     lambda: main.test_llm_endpoint(main.LlmEndpointBody())):
            with pytest.raises(HTTPException) as refused:
                await call()
            assert refused.value.status_code == 409
    assert dialled == []


#: The requests each file that reaches a model server makes, as this table
#: covers them. When this and ``SENDS`` differ, add the new caller above.
COVERED = {
    "domovoi/clients/ollama.py": 9, "domovoi/clients/openai_compat.py": 3, "domovoi/clients/letta.py": 0,
    "domovoi/sdk/http.py": 3, "domovoi/ai_features.py": 2, "domovoi/model_place.py": 5,
    "domovoi/chat_video/runner.py": 1, "domovoi/smart_memory.py": 1, "domovoi/handlers/homelab.py": 0,
    "web/backend/api/models.py": 0,
}


def test_a_new_request_to_a_model_server_needs_a_row_here() -> None:
    assert {name: sum(calls.values()) for name, calls in SENDS.items()} == COVERED


#: Reads (``.get``) on a client in a file that reaches a model server: each
#: behind a client that refuses. A new one needs its row above.
READS = {
    "domovoi/clients/ollama.py": 5, "domovoi/handlers/homelab.py": 1,
}


def test_no_reading_request_or_sync_client_slips_past() -> None:
    sources = _sources()
    found: dict[str, int] = {}
    for name in set(SENDS_WORDS) | set(NAMES_ONLY):
        for node in ast.walk(ast.parse(sources[name])):
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            assert called not in ("httpx.get", "httpx.post", "httpx.request", "httpx.stream", "httpx.delete"), (
                name, node.lineno)
            # Only where the probe is: it asks nothing with AI off.
            assert called != "httpx.Client" or name == "domovoi/model_place.py", (name, node.lineno)
            if called in ("c.get", "client.get", "inner.get"):
                found[name] = found.get(name, 0) + 1
    assert found == READS


def test_every_client_for_a_model_server_carries_the_refusal() -> None:
    #: Built without ``route``, and refused elsewhere: the other-server call
    #: in ``_Call``, the add-on client in ``client_class``.
    elsewhere = {"domovoi/clients/openai_compat.py", "domovoi/ai_features.py"}
    sources = _sources()
    for name in set(SENDS_WORDS) | set(NAMES_ONLY):
        if name in elsewhere:
            continue
        for node in ast.walk(ast.parse(sources[name])):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "httpx.AsyncClient":
                assert any(k.arg is None and "route(" in ast.unparse(k.value) for k in node.keywords), (
                    name, node.lineno)
