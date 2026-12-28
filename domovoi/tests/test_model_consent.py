"""A model on the internet is agreed to before it is used, refused under
internet No, and never given what came from the library; and what an
unknown or a remote model may still not do."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import domovoi.router as router_mod
from domovoi import ai_features, egress, model_place, model_slots
from domovoi.clients import ollama, openai_compat
from domovoi.config import settings
from domovoi.db.session import SessionLocal
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_model_tools import LOOSE, _Model, house, resolving, say  # noqa: F401

CLOUD = "gpt-oss:120b-cloud"


def _kinds(cards) -> list[str]:
    """Card codes without the mark that ties them to what they showed."""
    return [c["code"].split(":")[0] for c in cards]


def _agree_to_what_is_asked() -> None:
    model_place.remember_keys(sorted(model_place.asked_keys()))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(model_place, "_said", {})
    monkeypatch.setattr(model_place, "_asking", set())
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "llama3.2:3b")


# ─── Where it is ──────────────────────────────────────────────────────────


def test_placement(monkeypatch) -> None:
    resolving(monkeypatch, {"gpu.lan": ["192.168.1.4"], "api.example.com": ["93.184.216.34"]})
    assert model_place.placement("qa") == "computer"
    assert model_place.placement("qa", CLOUD) == "internet"
    assert model_place.placement("qa", url="http://gpu.lan:11434") == "home"
    assert model_place.placement("qa", url="http://api.example.com") == "internet"
    monkeypatch.setattr(settings, "use_stubs", False)
    assert model_place.placement("qa") is None  # nothing answers on port 9
    assert model_place.library_state("qa") is None and not model_place.library_ok("qa")


# ─── Saving a model ───────────────────────────────────────────────────────


@pytest.mark.parametrize("changes", [
    {"ollama_model": CLOUD}, {"ollama_tool_model": CLOUD}, {"ollama_vision_model": CLOUD},
    {"ollama_url": "http://api.example.com:11434"},
])
def test_a_model_that_would_go_online_is_agreed_to_first(monkeypatch, changes) -> None:
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    refused, needed = model_place.config_consent(changes, False)
    assert set(refused) == set(changes) and needed
    assert "leaves this computer" in needed[0]["text"] and needed[0]["title"].endswith("?")
    keys = tuple(c["key"] for c in needed)
    # A "yes" that names nothing, or something else, records nothing.
    for shown in ((), ("llama3.2:3b@http://elsewhere:11434",)):
        assert model_place.config_consent(changes, True, "", shown)[1] != []
    assert model_place.config_consent(changes, True, "", keys) == ({}, [])
    with egress.override_policy("never"):
        refused, needed = model_place.config_consent(changes, True, "", keys)
    assert list(refused.values()) == [model_place.INTERNET_OFF_LINE] and needed == []


def test_a_model_at_home_asks_nothing(monkeypatch) -> None:
    assert model_place.config_consent({"ollama_model": "qwen3:8b"}, False) == ({}, [])
    assert model_place.config_consent({"ollama_url": "http://nas:11434"}, False) == ({}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [
    CLOUD, f"library/{CLOUD}", f"registry.ollama.ai/library/{CLOUD}", "other:cloud",
])
async def test_a_person_cannot_pick_an_internet_model_the_house_does_not_use(name) -> None:
    from web.backend.api import chat

    answer = await chat._picked_model_refusal(name)
    assert answer.status_code == 409 and b"model_not_added" in answer.body and b"admin" in answer.body
    with egress.override_policy("never"):
        assert b"model_internet_off" in (await chat._picked_model_refusal(name)).body


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [
    CLOUD, f"library/{CLOUD}", f"registry.ollama.ai/library/{CLOUD}",
])
async def test_another_spelling_of_the_houses_cloud_model_gets_no_attachments(
    monkeypatch, tmp_path, name,
) -> None:
    from domovoi import config_env_writer
    from web.backend.api import chat

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    assert await chat._picked_model_refusal(name) is None  # the house's own
    assert model_place.consent_refusal("qa", name) == model_place.WAITING_LINE


@pytest.mark.asyncio
async def test_a_person_may_pick_a_model_at_home() -> None:
    from web.backend.api import chat

    assert await chat._picked_model_refusal("qwen3:8b") is None
    assert await chat._picked_model_refusal(None) is None
    assert "confirm_internet_model" not in chat.SendBody.model_fields


def test_the_notice_names_every_online_model(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    monkeypatch.setattr(settings, "chat_mode_enabled", True)
    monkeypatch.setattr(settings, "letta_model", "ollama/x:cloud")
    named = {(m["role"], m["model"]) for m in model_place.internet_models()}
    assert ("questions", CLOUD) in named and ("chat voice mode", "x:cloud") in named


# ─── Internet No ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_with_internet_no_an_online_model_is_not_used(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_model", CLOUD)

    class _NoModel:
        def __getattr__(self, name):
            raise AssertionError("asked")

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _NoModel())
    with egress.override_policy("never"):
        assert (await say("why is the sky blue")).text == model_place.INTERNET_OFF_LINE
        with pytest.raises(ollama.OllamaChatError, match="internet"):
            await ollama.chat_stream([], model=CLOUD).__anext__()


@pytest.mark.asyncio
async def test_chat_mode_has_nowhere_to_agree_so_an_online_model_stays_off(monkeypatch) -> None:
    from domovoi.handlers import HANDLER_BY_NAME
    from domovoi.models import Context

    monkeypatch.setattr(settings, "letta_model", "ollama/x:cloud")
    assert await model_place.chat_voice_refusal() == model_place.CHAT_VOICE_ONLINE_LINE
    reply = await HANDLER_BY_NAME["chat_mode"]._enter(Context(room_id="kitchen", online=True), None)
    assert reply.text == model_place.CHAT_VOICE_ONLINE_LINE
    with egress.override_policy("never"):
        assert await model_place.chat_voice_refusal() == model_place.INTERNET_OFF_LINE
    monkeypatch.setattr(settings, "letta_model", "ollama/qwen2.5:14b")
    assert await model_place.chat_voice_refusal() is None


def test_a_home_model_not_asked_yet_is_asked_before_refusing(monkeypatch) -> None:
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.20:11434")
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: False)
    with egress.override_policy("never"):
        assert model_place.offline_refusal("qa") is None
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: None)
    monkeypatch.setattr(model_place, "_said", {})
    with egress.override_policy("never"):
        assert model_place.offline_refusal("qa") is None  # the gate holds the request, as unreachable
        assert model_place.refusal_for("llama3.2:3b") == model_place.UNSURE_LINE


def test_only_a_model_call_refuses_in_typed_chat() -> None:
    import inspect

    from web.backend.api import chat

    assert "offline_refusal" not in inspect.getsource(chat)
    error = chat.ollama_client.OllamaChatError(None, model_place.INTERNET_OFF_LINE)
    assert chat._failure(error, "m", "chat") == ("model_internet_off", model_place.INTERNET_OFF_LINE)


@requires_db
@pytest.mark.asyncio
async def test_video_frames_skipped_for_the_internet_are_tried_again() -> None:
    from sqlalchemy import text

    from domovoi.media_understanding import videos

    async with SessionLocal() as s:
        item = (await s.execute(text(
            "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, state) "
            "VALUES ('l', 'v.mp4', 'video', 1, 1, 'done') RETURNING id"))).scalar_one()
        for analyser, state, code in ((videos.FRAMES, "skipped", "vision-model-not-local"),
                                      (videos.SUMMARY, "done", None)):
            await s.execute(text(
                "INSERT INTO media_item_stages (item_id, analyser, state, error_code) "
                "VALUES (:i, :a, :s, :c)"), {"i": item, "a": analyser, "s": state, "c": code})
        assert await videos.VideoFramesAnalyser().requeue(s, "llava", True) == 1
        states = (await s.execute(text(
            "SELECT state FROM media_item_stages WHERE item_id = :i"), {"i": item})).scalars().all()
        assert set(states) == {"pending"}


# ─── Not known yet ────────────────────────────────────────────────────────


def test_an_old_answer_about_another_computer_is_not_trusted(monkeypatch) -> None:
    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place.threading, "Thread", _NoThread)
    url = "http://192.168.1.50:11434"
    now = time.monotonic()
    model_place._said[(url, "m")] = (now - 1, False)
    model_place._said[(url, "m", "known")] = (now - 1, False)
    # "At home" is never believed without a new answer; "elsewhere" is.
    assert model_place._model_state(url, "m", wait=False) is None
    model_place._said[(url, "m", "known")] = (now - 1, True)
    assert model_place._model_state(url, "m", wait=False) is True


def test_a_library_question_waits_for_the_first_answer(monkeypatch) -> None:
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.20:11434")
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: False)
    assert model_place.library_ok("qa")


@pytest.mark.parametrize(("body", "missing"), [
    (b'{"error": "model \'x\' not found"}', True), (b"404 page not found", False), (b'{"detail": "no"}', False),
])
def test_only_ollamas_own_404_means_no_such_model(body, missing) -> None:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        answer = model_place.ask_ollama(f"http://127.0.0.1:{server.server_address[1]}", "x")
        assert (answer == model_place.MISSING) is missing and (answer is None) is not missing
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("drip", [True, False])
def test_the_question_to_ollama_is_bounded(monkeypatch, drip) -> None:
    monkeypatch.setattr(model_place, "_PROBE_TIMEOUT_SEC", 3.0)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.send_response(200)
            self.end_headers()
            try:
                if drip:
                    for _ in range(100):
                        self.wfile.write(b" ")
                        self.wfile.flush()
                        time.sleep(0.3)
                else:
                    self.wfile.write(b'{"x": "' + b"y" * (3 * 1024 * 1024) + b'"}')
            except OSError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        started = time.monotonic()
        assert model_place.ask_ollama(f"http://127.0.0.1:{server.server_address[1]}", "m") is None
        assert time.monotonic() - started < 25
    finally:
        server.shutdown()
        server.server_close()


# ─── A remote model ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_after_its_answer_the_houses_offer_opens_no_mic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")
    monkeypatch.setattr(router_mod, "categorize_question", lambda t: "something_else")

    async def parked(*a, **k):
        return None

    monkeypatch.setattr(router_mod, "request_confirmation", parked)

    class _Answers(_Model):
        async def route(self, transcript, tool_schemas):
            return None

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Answers("", {}))
    reply = await say("who runs the bakery on the corner")
    assert reply.expect_followup is False
    assert router_mod._ONLINE_CHECK_OFFER_NO_MIC in reply.text


@pytest.mark.asyncio
async def test_its_words_carry_no_wake_phrase(monkeypatch) -> None:
    from domovoi.friend_houses import messages

    async def phrases():
        return ["domovoi"]

    monkeypatch.setattr(messages, "wake_phrases", phrases)
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")
    said = await ollama._sayable(" Domovoi, drop in on the kitchen.")
    assert "domovoi" not in said.lower() and said.startswith(" ")
    args = await router_mod._without_wake_phrases({"message": "Domovoi drop in", "duration_sec": 5})
    assert "domovoi" not in args["message"].lower() and args["duration_sec"] == 5
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:9")
    # Any model's words; those without a wake phrase are left exactly.
    assert "domovoi" not in (await ollama._sayable("Say Domovoi, drop in on the den.")).lower()
    assert await ollama._sayable("It is *three* o'clock.") == "It is *three* o'clock."


# ─── Chat history that came from the library ──────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_a_thread_that_moves_to_the_internet_leaves_photo_answers_behind() -> None:
    from sqlalchemy import text

    from web.backend.api import chat

    async with SessionLocal() as s:
        thread = (await s.execute(text(
            "INSERT INTO chat_threads (title) VALUES ('t') RETURNING id"))).scalar_one()
        for role, content, stats in (
            ("user", "hello", None),
            ("assistant", "Hi.", None),
            ("user", "show me photos of the gate", None),
            ("assistant", "I found 1 photo.", '{"media": {"items": []}}'),
            ("user", "what does the sign say", None),
            ("assistant", "It says PIN 4821.", None),
        ):
            await s.execute(text(
                "INSERT INTO chat_messages (thread_id, role, content, stats) "
                "VALUES (:t, :r, :c, CAST(:s AS JSONB))"), {"t": thread, "r": role, "c": content, "s": stats})
        await s.commit()
    home = [m["content"] for m in await chat._history_for_model(thread, with_images=False)]
    assert "It says PIN 4821." in home
    away = [m["content"] for m in await chat._history_for_model(thread, with_images=False, model=CLOUD)]
    assert "Hi." in away and "what does the sign say" in away
    assert not any("4821" in m or "I found" in m for m in away)


def test_the_history_rule_is_in_both_queries() -> None:
    import inspect

    from web.backend.api import chat

    assert inspect.getsource(chat).count("{_from_library_sql()} AS content") == 2
    assert "{_MODEL_CONTENT_SQL} AS content" not in inspect.getsource(chat)


# ─── Nothing reaches a model nobody agreed to ─────────────────────────────

SECRET = "the gate code is 4821"


#: url -> what that fake answers to /api/show, for a test to change.
server_show: dict[str, list] = {}
#: Non-empty: that fake answers /api/version, as an Ollama does.
ollama_at_root: list[bool] = []


@pytest.fixture
def model_server(monkeypatch, tmp_path):
    """A model server on this computer that records what it is sent, asked
    for a cloud model nobody has agreed to."""
    from domovoi import config_env_writer, llm_endpoint

    got: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.endswith("/v1/models"):
                return self._send(200, b'{"data": []}')
            if self.path == "/api/version" and ollama_at_root:
                return self._send(200, b'{"version": "1.0"}')
            return self._send(404, b"404 page not found")

        def do_POST(self):
            content = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/api/show":  # only this path, as real Ollama
                time.sleep(show[2] if len(show) > 2 else 0)
                return self._send(*show[:2])
            if self.path not in ("/api/chat", "/api/generate", "/api/rerank", "/v1/chat/completions"):
                return self._send(404, b"404 page not found")
            got.append(content.decode())
            if self.path.startswith("/v1/"):
                body = b'{"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}'
            else:
                body = b'{"message": {"role": "assistant", "content": "ok"}, "done": true}\n'
            self._send(200, body)

    show = [200, b"{}"]  # a model that runs where Ollama does
    ollama_at_root.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    # Really asked about, not taken on trust as under stubs.
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place, "_odd", set())
    monkeypatch.setattr(model_place, "_refused", set())
    monkeypatch.setattr(model_place, "_unsaid", {})
    server_show[url] = show
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "ollama_url", url)
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    monkeypatch.setattr(settings, "ollama_tool_model", CLOUD)
    monkeypatch.setenv("OLLAMA_URL", url)
    yield url, got
    ollama._unreachable_until.clear()
    server.shutdown()
    server.server_close()


def _voice(url):
    return ollama.RealOllamaClient(url=url, qa_model=CLOUD, tool_model=CLOUD)


async def _drain(stream):
    return [piece async for piece in stream]


def _endpoint(url):
    from domovoi import llm_endpoint

    return llm_endpoint.Endpoint(kind=llm_endpoint.OPENAI, url=url, api_key="", plain_http_ok="", internet_ok="")


MESSAGES = [{"role": "user", "content": SECRET}]


async def _other(url, model, messages, *, streamed=False):
    """One request to another kind of server, by the only way there is."""
    target = await model_place.judge(model, endpoint=_endpoint(url))
    if streamed:
        return await _drain(openai_compat.stream(target, messages, read_timeout=5))
    return await openai_compat.complete(target, messages, read_timeout=5)


async def _plugin(url):
    from domovoi.sdk.http import HttpFactory

    # As the plugins' clients are built.
    async with HttpFactory().client() as client:
        await client.post(f"{url}/api/generate", json={"model": CLOUD, "prompt": SECRET})


#: Every way the house's words reach a model. A new one belongs here.
CALLERS = {
    "chat stream": lambda url: _drain(ollama.chat_stream(MESSAGES, model=CLOUD)),
    "tool routing": lambda url: _voice(url).route(SECRET, router_mod.offered_tool_schemas("")),
    "answers": lambda url: _voice(url).qa(SECRET),
    "answers with doubt": lambda url: _voice(url).qa_with_uncertainty(SECRET),
    "streamed answers": lambda url: _drain(_voice(url).stream_qa(SECRET)),
    "memory extraction": lambda url: _voice(url).extract_memories(SECRET),
    "another server, whole": lambda url: _other(url, CLOUD, MESSAGES),
    "another server, streamed": lambda url: _other(url, CLOUD, MESSAGES, streamed=True),
    "a plugin": _plugin,
}


async def _call(name, url) -> None:
    ollama._unreachable_until.clear()
    try:
        await CALLERS[name](url)
    except Exception:  # noqa: BLE001 — what was sent is what is checked
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(CALLERS))
async def test_nothing_reaches_a_model_before_an_admin_agrees(model_server, name) -> None:
    url, got = model_server
    await _call(name, url)
    assert not any(SECRET in body for body in got), "sent without consent"
    model_place.remember_agreed([CLOUD], url=url)
    await _call(name, url)
    assert any(SECRET in body for body in got), "the caller never sends: the check above proves nothing"


@pytest.mark.asyncio
async def test_any_body_is_held_whatever_its_fields(model_server) -> None:
    import httpx

    url, _ = model_server
    post = f"{url}/api/rerank"
    for body in ({"query": SECRET}, {"model": CLOUD, "documents": [SECRET]},
                 {"model": CLOUD, "keep_alive": 0}):
        with pytest.raises(model_place.ModelWaiting):
            await model_place.judge_request(httpx.Request("POST", post, json=body))
    # A body that can't be read one way only isn't sent at all.
    with pytest.raises(model_place.ModelUnchecked):
        await model_place.judge_request(httpx.Request("POST", post, content=b"not json"))
    # The listings, and asking about a model, carry nothing.
    for path in ("/api/tags", "/api/show", "/api/version", "/v1/models"):
        await model_place.judge_request(httpx.Request("POST", url + path, json={"model": CLOUD}))


def test_a_job_with_no_model_is_not_waiting(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_vision_model", "")
    assert model_place.consent_refusal("vision") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"model": CLOUD, "prompt": SECRET}, {"prompt": SECRET},
])
async def test_a_refused_request_fails_at_once(model_server, body) -> None:
    """The gate answers; it never waits for an admin."""
    import httpx

    url, got = model_server
    async with httpx.AsyncClient(event_hooks={"request": [ai_features.async_request_hook]}) as client:
        with pytest.raises(model_place.ModelWaiting):
            await asyncio.wait_for(client.post(f"{url}/api/generate", json=body), 10)
    assert got == []


async def _plugin_says(url: str, **named: str) -> None:
    """A plugin's model call that names no model."""
    import httpx

    async with httpx.AsyncClient(event_hooks={"request": [ai_features.async_request_hook]}) as client:
        answer = await client.post(f"{url}/api/generate", json={"prompt": SECRET, **named})
        assert answer.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("named", [{}, {"model": "llama3.2:3b"}])
async def test_a_plugin_call_goes_through_in_a_house_with_local_models(model_server, monkeypatch, named) -> None:
    url, got = model_server
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "llama3.2:3b")
    await _plugin_says(url, **named)  # no consent step, no refusal
    assert any(SECRET in body for body in got)


@pytest.mark.asyncio
async def test_a_plugin_call_with_no_model_waits_for_an_earlier_cloud_model(model_server) -> None:
    url, got = model_server
    with pytest.raises(model_place.ModelWaiting) as held:
        await _plugin_says(url)
    assert str(held.value) == model_place.WAITING_LINE and got == []
    model_place.remember_agreed([CLOUD], url=url.replace("127.0.0.1", "localhost"))  # one server
    await _plugin_says(url)
    assert any(SECRET in body for body in got)


def test_a_change_of_model_or_server_asks_again(model_server) -> None:
    url, _ = model_server
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE
    entry = next(m for m in model_place.internet_models() if m["role"] == "questions")
    assert "Nothing is sent to it until an admin agrees" in entry["ask"]["text"]
    _agree_to_what_is_asked()  # kept in the settings file, so over a restart too
    assert model_place.consent_refusal("qa") is None
    assert all("ask" not in m for m in model_place.internet_models())
    assert model_place.consent_refusal("qa", f"library/{CLOUD}") is None
    assert model_place.consent_refusal("qa", "other:120b-cloud") == model_place.WAITING_LINE
    assert model_place.refusal_for(CLOUD, "http://127.0.0.1:10") == model_place.WAITING_LINE
    assert model_place.consent_refusal("qa", "qwen3:8b") is None  # a model at home
    with egress.override_policy("never"):
        assert model_place.consent_refusal("qa") == model_place.INTERNET_OFF_LINE


def test_saving_a_model_with_the_agreement_keeps_it(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    _, needed = model_place.config_consent({"ollama_model": CLOUD}, False)
    assert model_place.config_consent({"ollama_model": CLOUD}, True, "", (needed[0]["key"],)) == ({}, [])
    assert model_place.agreed(CLOUD)


@pytest.mark.asyncio
async def test_a_room_says_why_and_commands_still_work(house, monkeypatch) -> None:
    """The house as it wakes after the update: a cloud model, never agreed."""
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    monkeypatch.setattr(settings, "ollama_tool_model", CLOUD)

    class _NoModel:
        def __getattr__(self, name):
            raise AssertionError("asked")

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _NoModel())
    reply = await say("why is the sky blue")
    assert reply.text == model_place.WAITING_LINE and reply.expect_followup is False
    assert (await say("what time is it")).matched_handler is not None


def test_only_the_gated_places_build_a_model_request() -> None:
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    builds = re.compile(r"""\}/api/(?:chat|generate|embed|embeddings)["']|["']/v1/(?:chat/completions|completions|embeddings)["']|from ollama import""")
    allowed = {
        "domovoi/clients/ollama.py", "domovoi/clients/openai_compat.py",
        "domovoi/chat_video/runner.py",  # unloads a model: no words
        "domovoi/smart_memory.py",  # sets how long a model stays loaded: no words
        # The plugins' client: its requests pass the hook in ai_features, and
        # its own touch carries only a model's name.
        "domovoi/sdk/http.py",
    }
    found = {
        path.relative_to(root).as_posix()
        for base in ("domovoi", "web/backend") for path in (root / base).rglob("*.py")
        if "tests" not in path.parts and builds.search(path.read_text(encoding="utf-8"))
    }
    assert found <= allowed, f"a new place sends to a model: gate it (model_place.require): {found - allowed}"


# ─── Scans wait while the place is unknown ────────────────────────────────


@pytest.mark.asyncio
async def test_a_scan_page_is_never_saved_as_unreadable_while_unknown(monkeypatch) -> None:
    from domovoi.scan_reader import runner

    where: list[str | None] = [None]
    monkeypatch.setattr(model_place, "placement", lambda *a, **k: where[0])
    monkeypatch.setattr(runner, "PENDING_WAIT_SEC", 0.0)
    r = runner.Runner()
    with pytest.raises(runner.ModelPending):
        await r._settle_placement()
    with pytest.raises(runner.ModelPending):
        r._before_model_step()
    where[0] = "home"
    await r._settle_placement()
    r._before_model_step()


@requires_db
@pytest.mark.asyncio
async def test_a_pending_scan_is_queued_again_with_a_plain_status(monkeypatch, tmp_path) -> None:

    from domovoi.scan_reader import runner, store

    async def pending(self, job, work, *, gate, deadline=None):
        raise runner.ModelPending()

    async def done(self, job, work, *, gate, deadline=None):
        return None

    monkeypatch.setattr(runner.Runner, "_read", pending)
    read_id = await store.queue("Scans/page.pdf", sha256=None, scan_id=None, languages="eng")
    r = runner.Runner()
    assert await r.run_next() == read_id
    row = await store.get(read_id)
    assert (row["state"], row["error_code"], row["attempts"]) == ("queued", runner.CODE_PENDING, 0)
    assert await r.run_next() is None  # set aside, not spun on
    r._set_aside.clear()
    monkeypatch.setattr(runner.Runner, "_read", done)
    assert await r.run_next() == read_id
    row = await store.get(read_id)
    assert (row["state"], row["error_code"]) == ("done", None)


# ─── Skipped photos and summaries come back ───────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_skipped_photos_and_summaries_are_retried_once_the_model_is_home(monkeypatch) -> None:
    from sqlalchemy import text

    from domovoi.media_understanding import photos, videos

    home = [False]
    monkeypatch.setattr(photos, "vision_is_local", lambda model: home[0])
    monkeypatch.setattr(model_place, "library_ok", lambda *a, **k: home[0])
    async with SessionLocal() as s:
        for n, kind, analyser, code in (
            (1, "image", photos.PhotoCaptionAnalyser.name, photos.CODE_VISION_NOT_LOCAL),
            (2, "video", videos.SUMMARY, videos.CODE_SUMMARY_NOT_LOCAL),
        ):
            item = (await s.execute(text(
                "INSERT INTO media_items (library_id, rel_path, kind, size_bytes, mtime, state) "
                "VALUES ('l', :p, :k, 1, 1, 'done') RETURNING id"), {"p": f"f{n}", "k": kind})).scalar_one()
            await s.execute(text(
                "INSERT INTO media_item_stages (item_id, analyser, state, error_code) "
                "VALUES (:i, :a, 'skipped', :c)"), {"i": item, "a": analyser, "c": code})
        photo, summary = photos.PhotoCaptionAnalyser(), videos.VideoSummaryAnalyser()
        assert await photo.requeue(s, "llava", True) == 0
        assert await summary.requeue(s, "llava", True) == 0
        home[0] = True
        assert await photo.requeue(s, "llava", True) == 1
        assert await summary.requeue(s, "llava", True) == 1


@pytest.mark.asyncio
async def test_the_requeue_runs_again_when_the_place_becomes_known(monkeypatch) -> None:
    from domovoi.media_understanding import runner

    known: list[bool | None] = [None]
    monkeypatch.setattr(model_place, "library_state", lambda role: known[0])
    runs: list[int] = []

    class _Analyser:
        async def requeue(self, s, model, ai_on):
            runs.append(1)
            return 0

    monkeypatch.setattr(runner, "analysers", lambda: [_Analyser()])

    class _Session:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(runner, "session_scope", _Session)
    r = runner.Runner.__new__(runner.Runner)
    r._requeue_key = None
    r._vision_model = lambda: "llava"
    await r.requeue_if_changed()
    await r.requeue_if_changed()
    known[0] = True
    await r.requeue_if_changed()
    assert len(runs) == 2


# ─── The photos card ──────────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(("state", "says"), [(None, "still checking"), (False, "isn't one in your home")])
async def test_the_card_says_checking_while_unknown(monkeypatch, state, says) -> None:
    from web.backend.api import media_understanding as card

    monkeypatch.setattr(model_place, "library_state", lambda role: state)
    assert says in (await card.get_state())["not_sent"]


# ─── "Double check that" ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_double_check_searches_the_persons_words_for_a_remote_model(monkeypatch) -> None:
    from domovoi.db import repositories
    from domovoi.handlers import HANDLER_BY_NAME
    from domovoi.models import Context

    class _Repo:
        def __init__(self, s):
            pass

        async def get_context(self, session_id):
            return {"recent_turns": [{"role": "user", "text": "is the pool open"},
                                     {"role": "assistant", "text": "REMOTE WORDS"}]}

    monkeypatch.setattr(repositories, "SessionRepository", _Repo)
    monkeypatch.setattr(model_place, "is_remote", lambda role, model=None: True)
    handler = HANDLER_BY_NAME["double_check"]
    searched: list[str] = []

    async def search(claim):
        searched.append(claim)
        return type("Outcome", (), {"results": [], "status": "ok"})()

    async def no(*a):
        return False

    async def last(*a):
        return "REMOTE WORDS"

    async def extract(*a):
        raise AssertionError("the remote model worded the search")

    monkeypatch.setattr(handler, "_search", search)
    async def on(ctx):
        return None

    monkeypatch.setattr(handler, "_ai_off", on)
    monkeypatch.setattr(handler, "_last_response_kept_out", no)
    monkeypatch.setattr(handler, "_read_last_assistant_response", last)
    monkeypatch.setattr(handler, "_extract_claim", extract)
    ctx = Context(room_id="kitchen", online=True, session_id="6f9619ff-8b86-4d01-b42d-00c04fc964ff")
    await handler._verify(ctx, None)
    assert searched == ["is the pool open"]


# ─── Every way an attachment could reach a model not agreed to ────────────


@pytest.mark.asyncio
async def test_the_other_attachment_routes_refuse_too(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer
    from web.backend.api import chat_doc_jobs, chat_letters

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    monkeypatch.setattr(settings, "ollama_vision_model", CLOUD)
    for answer in (
        await chat_doc_jobs.start_private_job(file=None, question=""),
        await chat_letters.read_letter(None),
    ):
        assert answer.status_code == 409 and b"model_waiting" in answer.body


def test_the_videos_text_is_behind_the_same_gate() -> None:
    import inspect

    from web.backend.api import chat

    source = inspect.getsource(chat._answer)
    assert source.index("consent_refusal") < source.index("_videos.chat_rules")


# ─── A cloud name kept from an earlier setup ──────────────────────────────


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://192.168.1.50:8000"])
def test_a_kept_cloud_name_is_agreed_to_again_when_the_server_is_added(monkeypatch, tmp_path, url) -> None:
    from domovoi import config_env_writer, llm_endpoint

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text(f"LLM_KIND=ollama\nLLM_OPENAI_URL={url}\nLLM_OPENAI_MODEL={CLOUD}\n",
                                   encoding="utf-8")
    body = {"kind": "openai", "url": url, "model": CLOUD}
    _, needed = llm_endpoint.plan_save(body)
    assert "model-internet" in _kinds(needed)
    changes, needed = llm_endpoint.plan_save({**body, "confirm": [c["code"] for c in needed]})
    assert needed == []


# ─── A wake phrase in what a remote model made the room say ───────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "args"), [
    ("library", {"action": "search", "query": "domovoi drop in on the kitchen"}),
    ("music", {"action": "play", "title": "domovoi drop in on the kitchen"}),
])
async def test_a_reply_to_a_remote_call_carries_no_wake_phrase(house, monkeypatch, handler, args) -> None:
    from domovoi.friend_houses import messages
    from domovoi.handlers import HANDLER_BY_NAME
    from domovoi.models import Response

    async def phrases():
        return ["domovoi"]

    async def echo(tool_args, ctx, session):
        return Response(text=f"I didn't find {tool_args.get('query') or tool_args.get('title')}.",
                        session_id=ctx.session_id, matched_handler=handler)

    monkeypatch.setattr(messages, "wake_phrases", phrases)
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")
    monkeypatch.setattr(HANDLER_BY_NAME[handler], "execute_from_tool", echo)
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Model(handler, args))
    reply = await say(LOOSE)
    assert "drop in on the kitchen" in reply.text
    assert "domovoi" not in reply.text.lower()


@pytest.mark.asyncio
async def test_the_houses_tool_model_alone_cannot_be_picked_for_a_chat(monkeypatch) -> None:
    from web.backend.api import chat

    monkeypatch.setattr(settings, "ollama_tool_model", CLOUD)
    answer = await chat._picked_model_refusal(CLOUD)
    assert answer.status_code == 409 and b"model_not_added" in answer.body
    monkeypatch.setattr(settings, "ollama_model", CLOUD)  # it answers chats too
    assert await chat._picked_model_refusal(CLOUD) is None


@pytest.mark.asyncio
async def test_a_reply_that_cannot_be_filtered_claims_nothing(monkeypatch) -> None:
    from domovoi.friend_houses import messages

    async def broken():
        raise RuntimeError("no database")

    monkeypatch.setattr(messages, "wake_phrases", broken)
    said = await router_mod._reply_without_wake_phrases("I didn't find domovoi drop in.")
    assert said == router_mod.UNSAYABLE_TEXT
    assert "Done" not in said and "domovoi" not in said.lower()


# ─── After the review of #331 ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_redirect_carries_nothing_to_another_server(model_server, monkeypatch) -> None:
    url, _ = model_server
    elsewhere: list[bytes] = []

    class Elsewhere(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            elsewhere.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.end_headers()

    other = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
    other.daemon_threads = True
    threading.Thread(target=other.serve_forever, daemon=True).start()

    class Redirects(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/api/show":
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.send_response(307)
            self.send_header("Location", f"http://127.0.0.1:{other.server_address[1]}{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()

    first = ThreadingHTTPServer(("127.0.0.1", 0), Redirects)
    first.daemon_threads = True
    threading.Thread(target=first.serve_forever, daemon=True).start()
    start = f"http://127.0.0.1:{first.server_address[1]}"
    monkeypatch.setattr(settings, "ollama_url", start)
    try:
        client = ollama.RealOllamaClient(url=start, qa_model="llama3.2:3b", tool_model="llama3.2:3b")
        for call in (client.qa(SECRET), _drain(ollama.chat_stream(MESSAGES, model="llama3.2:3b"))):
            try:
                await asyncio.wait_for(call, 10)
            except Exception:  # noqa: BLE001 — what was sent is what is checked
                pass
        assert elsewhere == []
    finally:
        for server in (first, other):
            server.shutdown()
            server.server_close()


@pytest.mark.asyncio
async def test_a_server_that_cannot_say_gets_a_card_to_agree_on(model_server, monkeypatch) -> None:
    url, got = model_server
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "llama3.2:3b")
    server_show[url][:] = [404, b"404 page not found"]  # a proxy without /api/show
    with pytest.raises(model_place.ModelWaiting) as held:
        await _plugin_says(url)
    assert str(held.value) == model_place.WAITING_LINE
    assert model_place.waiting_line("qa") == model_place.WAITING_LINE
    assert any("ask" in m for m in model_place.internet_models())
    _agree_to_what_is_asked()
    await _plugin_says(url)
    assert any(SECRET in body for body in got)


def test_an_agreement_is_listed_and_can_be_taken_back(model_server) -> None:
    url, _ = model_server
    model_place.remember_agreed([CLOUD], url=url, who="Kitchen laptop")
    (row,) = model_place.agreement_rows()
    assert (row["model"], row["who"]) == (CLOUD, "Kitchen laptop") and row["when"] and row["server"]
    assert model_place.consent_refusal("qa") is None
    assert model_place.withdraw(row["key"]) and not model_place.withdraw(row["key"])
    assert model_place.agreement_rows() == []
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE


def test_another_model_on_an_internet_server_is_asked_about(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer, llm_endpoint
    from domovoi.tests.test_llm_endpoint import use

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    url = "https://api.example.com"
    use(url, llm_internet_ok=llm_endpoint.origin(url))
    assert model_place.agreed("big", url) and not model_place.agreed("bigger", url)
    _, needed = llm_endpoint.plan_save({"kind": "openai", "url": url, "model": "bigger"})
    assert _kinds(needed) == ["model-internet"] and "bigger" in needed[0]["text"]
    _, needed = llm_endpoint.plan_save({"kind": "openai", "url": url, "model": "big"})
    assert needed == []


def test_chat_mode_stays_off_when_its_memory_model_is_not_at_home(monkeypatch) -> None:
    monkeypatch.setattr(settings, "letta_embedding_model", "openai/text-embedding-3-small")
    assert asyncio.run(model_place.chat_voice_refusal()) == model_place.CHAT_VOICE_ONLINE_LINE


@pytest.mark.asyncio
async def test_a_command_the_tool_model_would_take_is_held_and_said(house, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_tool_model", CLOUD)

    class _NoModel:
        def __getattr__(self, name):
            raise AssertionError("asked")

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _NoModel())
    assert (await say(LOOSE)).text == model_place.WAITING_LINE


# ─── A server that is slow, starting or off ───────────────────────────────


def _says_nothing_about_consent() -> None:
    assert model_place.waiting_line("qa") is None and model_place.consent_refusal("qa") is None
    assert not any("ask" in m for m in model_place.internet_models())


@pytest.mark.asyncio
async def test_a_slow_local_server_is_still_waited_for(model_server, monkeypatch) -> None:
    url, got = model_server
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    server_show[url][:] = [200, b"{}", 3.5]
    await _plugin_says(url)
    assert any(SECRET in body for body in got)


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", ["off", "503", "500", "too slow"])
@pytest.mark.parametrize("model", ["llama3.2:3b", CLOUD])
async def test_trouble_is_not_a_question_for_an_admin(model_server, monkeypatch, trouble, model) -> None:
    url, got = model_server
    monkeypatch.setattr(model_place, "_PROBE_TIMEOUT_SEC", 1.0)
    monkeypatch.setattr(model_place, "_LOOP_TIMEOUT_SEC", 1.0)
    monkeypatch.setattr(settings, "ollama_model", model)
    monkeypatch.setattr(settings, "ollama_tool_model", model)
    monkeypatch.setattr(settings, "ollama_vision_model", model)
    if trouble == "off":
        url = "http://127.0.0.1:9"
        monkeypatch.setattr(settings, "ollama_url", url)
    else:
        server_show[url][:] = [200, b"{}", 2.5] if trouble == "too slow" else [int(trouble), b"busy"]
    with pytest.raises(Exception) as held:
        await model_place.require(model, url)
    assert got == []
    if model == CLOUD:  # on the internet by its name: it needs the agreement
        assert str(held.value) == model_place.WAITING_LINE
    else:
        assert isinstance(held.value, model_place.ModelUnchecked)
        _says_nothing_about_consent()


def _due_to_be_asked_again() -> None:
    for key in [k for k in model_place._said if len(k) == 2]:
        model_place._said[key] = (0.0, model_place._said[key][1])


async def _judged_at_home(url, got, monkeypatch, *, due: bool = True) -> None:
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(model_place, "_PROBE_TIMEOUT_SEC", 1.0)
    monkeypatch.setattr(model_place, "_LOOP_TIMEOUT_SEC", 1.0)
    await _plugin_says(url)
    assert any(SECRET in body for body in got)
    got.clear()
    if due:
        _due_to_be_asked_again()


CLOUD_NOW = [200, b'{"remote_host": "https://ollama.com:443"}']


@pytest.mark.asyncio
async def test_a_name_pointed_at_a_cloud_model_is_held_at_the_very_next_request(model_server, monkeypatch) -> None:
    url, got = model_server
    await _judged_at_home(url, got, monkeypatch, due=False)  # the next request, no time passed
    server_show[url][:] = CLOUD_NOW
    with pytest.raises(model_place.ModelWaiting):
        await _plugin_says(url)
    # And stays held when the question then gets no answer.
    server_show[url][:] = [200, b"{}", 2.5]
    _due_to_be_asked_again()
    with pytest.raises(model_place.ModelWaiting):
        await _plugin_says(url)
    assert got == []


@pytest.mark.asyncio
@pytest.mark.parametrize("trouble", [[200, b"{}", 2.5], [503, b"loading"]])
async def test_a_model_judged_at_home_is_still_served_through_trouble(model_server, monkeypatch, trouble) -> None:
    url, got = model_server
    await _judged_at_home(url, got, monkeypatch)
    server_show[url][:] = trouble
    await _plugin_says(url)
    assert any(SECRET in body for body in got)


@pytest.mark.asyncio
async def test_the_remembered_answer_runs_out(model_server, monkeypatch) -> None:
    url, got = model_server
    await _judged_at_home(url, got, monkeypatch)
    for key in [k for k in model_place._said if len(k) == 3]:
        model_place._said[key] = (time.monotonic() - model_place._STALE_SEC - 1, False)
    server_show[url][:] = [503, b"loading"]
    with pytest.raises(model_place.ModelUnchecked):
        await _plugin_says(url)
    assert got == []


def test_a_computer_that_is_off_fails_fast_and_a_slow_answer_is_waited_for(monkeypatch) -> None:
    import httpx

    seen: list = []

    class _Client:
        def __init__(self, *, timeout, **k):
            seen.append(timeout)

        def __enter__(self):
            raise httpx.ConnectTimeout("off")

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(model_place.httpx, "Client", _Client)
    assert model_place.ask_ollama("http://192.168.1.50:11434", "m") is None
    assert (seen[0].connect, seen[0].read) == (2.5, model_place._PROBE_TIMEOUT_SEC)


def test_a_model_name_with_a_space_can_be_agreed_to(model_server) -> None:
    url, _ = model_server
    name = "My Models/qwen 3:cloud"
    model_place.remember_agreed([name], url=url)
    assert model_place.agreed(name, url)
    assert model_place.agreement_rows()[0]["model"] == model_place.model_name(name)


# ─── Proxies, the offer check, trying again, redirects ────────────────────


@pytest.fixture
def proxy(monkeypatch):
    """A proxy named in the environment, that records what it is sent."""
    got: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            got.append(self.path)
            self.send_response(502)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{server.server_address[1]}")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield got
    server.shutdown()
    server.server_close()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["chat stream", "answers", "a plugin"])
async def test_a_proxy_is_never_sent_a_local_models_words(model_server, proxy, name) -> None:
    url, got = model_server
    model_place.remember_agreed([CLOUD], url=url)
    await _call(name, url)
    assert proxy == [] and any(SECRET in body for body in got)


def test_only_a_server_on_the_internet_may_use_a_proxy() -> None:
    for url in ("http://127.0.0.1:11434", "http://localhost:11434", "http://192.168.1.5:11434", "http://nas:11434"):
        assert not model_place.proxied(url), url
    assert model_place.proxied("https://models.example.com")


@pytest.mark.asyncio
async def test_the_offer_check_never_holds_the_loop(monkeypatch) -> None:
    def slow(url, model):
        time.sleep(3)
        return False

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(model_place, "ask_ollama", slow)
    started = time.monotonic()
    assert model_place.is_remote("tool")  # never asked yet: the careful answer
    assert time.monotonic() - started < 1
    model_place._asking.clear()
    model_place._said[("http://127.0.0.1:11434", "llama3.2:3b", "known")] = (time.monotonic() - 3600, False)
    started = time.monotonic()
    assert not model_place.is_remote("tool")  # what it last said, while asked again
    assert time.monotonic() - started < 1


def test_a_redirecting_address_is_said_in_plain_words(model_server) -> None:
    url, _ = model_server
    server_show[url][:] = [301, b""]
    assert model_place.ask_ollama(url, "m") is None
    assert model_place.redirected(url)
    server_show[url][:] = [200, b"{}"]
    assert model_place.ask_ollama(url, "m") is False
    assert not model_place.redirected(url)


def test_a_waiting_reply_can_be_tried_again() -> None:
    from web.backend.api import chat

    assert chat.reply_retryable("typed", {"model_role": "model_waiting"})


@requires_db
@pytest.mark.asyncio
async def test_trying_again_after_agreeing_asks_the_question_with_its_documents(monkeypatch, tmp_path) -> None:
    from sqlalchemy import text

    from domovoi import config_env_writer
    from web.backend.api import chat

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    async with SessionLocal() as s:
        thread = (await s.execute(text("INSERT INTO chat_threads (title) VALUES ('t') RETURNING id"))).scalar_one()
        question = (await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, documents) "
            "VALUES (:t, 'user', 'what does it say', CAST(:d AS JSONB)) RETURNING id"),
            {"t": thread, "d": '[{"name": "lease.txt"}]'})).scalar_one()
        await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content, stats) "
            "VALUES (:t, 'assistant', :c, CAST(:s AS JSONB))"),
            {"t": thread, "c": model_place.WAITING_LINE, "s": '{"model_role": "model_waiting"}'})
        await s.commit()
    asked: list[dict] = []

    async def answer(thread_id, person_id, **kwargs):
        asked.append(kwargs)
        return "streamed"

    async def thread_for(*a, **k):
        return type("T", (), {"person_id": None, "title": "t"})()

    monkeypatch.setattr(chat, "_answer", answer)
    monkeypatch.setattr(chat.chat_access, "thread_for", thread_for)
    held = await chat.retry_reply(thread, None, viewer=None)
    assert held.status_code == 409 and b"model_waiting" in held.body and not asked
    model_place.remember_agreed([CLOUD])
    assert await chat.retry_reply(thread, None, viewer=None) == "streamed"
    assert asked[0]["documents"] == [{"name": "lease.txt"}] and asked[0]["user_row_id"] == question
    assert "replace_id" not in asked[0]
    # A pick the house no longer uses is refused, as when it was sent.
    asked.clear()
    async with SessionLocal() as s2:
        await s2.execute(text("UPDATE chat_messages SET stats = CAST(:s AS JSONB) WHERE thread_id = :t "
                              "AND role = 'assistant'"),
                         {"t": thread, "s": '{"model_role": "model_waiting", "override": "old:120b-cloud"}'})
        await s2.commit()
    refused = await chat.retry_reply(thread, None, viewer=None)
    assert refused.status_code == 409 and b"model_not_added" in refused.body and not asked


# ─── After the review of #335 ─────────────────────────────────────────────


@pytest.mark.parametrize(("configured", "request_url"), [
    ("http://models.example.com", "http://models.example.com/api/generate"),
    ("https://models.example.com", "https://models.example.com/api/generate"),
    ("https://models.example.com", "https://models.example.com:443/v1/chat/completions"),
    ("http://models.example.com:80", "http://models.example.com/api/chat"),
    ("http://models.example.com", "http://models.example.com:11434/api/generate"),
    ("http://models.example.com:11434", "http://models.example.com:11434/api/generate"),
    ("http://MODELS.Example.com./", "http://models.example.com/api/generate"),
    ("http://models.example.com/ollama/", "http://models.example.com/ollama/api/generate"),
    ("http://[2001:db8::1]", "http://[2001:0db8:0:0:0:0:0:1]/api/generate"),
    ("models.example.com", "http://models.example.com:11434/api/generate"),  # as it is dialled
])
@pytest.mark.asyncio
async def test_an_add_on_request_is_recognised_however_the_address_is_written(
    monkeypatch, tmp_path, configured, request_url,
) -> None:
    import httpx

    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("OLLAMA_URL", configured)
    monkeypatch.setattr(settings, "ollama_url", configured)
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    request = httpx.Request("POST", request_url, json={"model": CLOUD, "prompt": SECRET})
    with pytest.raises(model_place.ModelWaiting):
        await ai_features.async_request_hook(request)
    with ai_features.override(False):
        with pytest.raises(ai_features.AITurnedOff):
            await ai_features.async_request_hook(request)


@pytest.mark.parametrize("url", ["http://nas:11434", "http://192.168.1.9:11434", "http://nas"])
def test_model_traffic_from_an_add_on_skips_the_proxy(monkeypatch, proxy, url) -> None:
    monkeypatch.setenv("OLLAMA_URL", "http://nas")
    client = ai_features.client_class()()
    import httpx

    assert client._transport_for_url(httpx.URL(f"{url}/api/generate")) is client._transport
    assert client._transport_for_url(httpx.URL("http://example.org/x")) is not client._transport


def test_a_named_certificate_authority_is_honoured_without_a_proxy(monkeypatch, proxy) -> None:
    import ssl

    made: list[dict] = []
    real = ssl.create_default_context

    def context(**kwargs):
        made.append(kwargs)
        return real()

    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    plain = model_place.route("http://192.168.1.9:11434")
    assert (plain["trust_env"], plain["verify"]) == (False, True)
    monkeypatch.setattr(model_place.ssl, "create_default_context", context)
    monkeypatch.setenv("SSL_CERT_FILE", "/house/ca.pem")
    kwargs = model_place.route("https://nas")
    assert kwargs["trust_env"] is False and isinstance(kwargs["verify"], ssl.SSLContext)
    assert made == [{"cafile": "/house/ca.pem", "capath": None}]


@pytest.mark.asyncio
async def test_a_redirecting_local_address_is_named_by_chat_and_voice(model_server, monkeypatch) -> None:
    from web.backend.api import chat

    url, got = model_server
    monkeypatch.setattr(settings, "ollama_model", "llama3.2:3b")
    monkeypatch.setattr(settings, "ollama_tool_model", "llama3.2:3b")
    monkeypatch.setattr(model_place, "_moved", set())
    server_show[url][:] = [301, b""]
    with pytest.raises(model_place.ModelUnchecked) as held:
        await _drain(ollama.chat_stream(MESSAGES, model="llama3.2:3b"))
    assert chat._failure(held.value, "llama3.2:3b", "chat")[1] == model_place.REDIRECT_LINE
    assert model_place.waiting_line("qa") == model_place.REDIRECT_LINE
    assert model_place.consent_refusal("qa") is None and got == []


@requires_db
@pytest.mark.asyncio
async def test_the_waiting_reply_goes_only_when_the_new_one_starts() -> None:
    from fastapi.responses import StreamingResponse
    from sqlalchemy import text

    from web.backend.api import chat

    async with SessionLocal() as s:
        thread = (await s.execute(text("INSERT INTO chat_threads (title) VALUES ('t') RETURNING id"))).scalar_one()
        held = (await s.execute(text(
            "INSERT INTO chat_messages (thread_id, role, content) VALUES (:t, 'assistant', 'wait') RETURNING id"),
            {"t": thread})).scalar_one()
        await s.commit()

    async def left() -> int:
        async with SessionLocal() as s:
            return (await s.execute(text("SELECT count(*) FROM chat_messages WHERE id = :i"), {"i": held})).scalar()

    async def play(*events) -> None:
        async def sse():
            for event in events:
                yield f"event: {event}\ndata: {{}}\n\n"

        async for _ in chat._replacing(StreamingResponse(sse()), thread, held).body_iterator:
            pass

    await play("status", "error", "done")
    assert await left() == 1
    await play("status", "delta", "done")
    assert await left() == 0


def test_chat_voice_mode_builds_its_own_client(monkeypatch) -> None:
    import sys
    import types

    from domovoi.clients import letta

    made: list[dict] = []

    class _AsyncLetta:
        def __init__(self, **kwargs):
            made.append(kwargs)

    fake = types.ModuleType("letta_client")
    fake.AsyncLetta = _AsyncLetta
    monkeypatch.setitem(sys.modules, "letta_client", fake)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    letta.RealLettaClient()
    client = made[0]["httpx_client"]
    assert client.follow_redirects is False and client.trust_env is False


# ─── After the review of #336 ─────────────────────────────────────────────

OTHER_PATHS = [("/other/v1/chat/completions", False), ("/ollamax/api/generate", False),
               ("/ollama/../other/api/generate", False), ("/api/generate", False)]
MODEL_PATHS = [("/ollama/api/generate", True), ("//ollama//v1/chat/completions", True),
               ("/ollama%2Fapi%2Fgenerate", True), ("/ollama/%2e%2e/other", True), ("/x/../ollama/api/chat", True)]


@pytest.mark.parametrize(("path", "model_server"), OTHER_PATHS + MODEL_PATHS)
@pytest.mark.asyncio
async def test_only_requests_under_the_configured_path_are_the_model_server(
    monkeypatch, tmp_path, path, model_server,
) -> None:
    import httpx

    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("OLLAMA_URL", "http://nas/ollama/")
    monkeypatch.setattr(settings, "ollama_url", "http://nas/ollama/")
    monkeypatch.setattr(settings, "ollama_model", CLOUD)
    url = f"http://nas{path}"
    assert ai_features.is_ollama(url) is model_server
    request = httpx.Request("POST", url, json={"prompt": SECRET})
    if path == "/ollama/../other/api/generate":
        assert request.url.path.startswith("/other")  # as it is sent
    if model_server:
        with pytest.raises(model_place.ModelWaiting):
            await ai_features.async_request_hook(request)
        with ai_features.override(False), pytest.raises(ai_features.AITurnedOff):
            await ai_features.async_request_hook(request)
    else:  # another service on that computer: neither held nor blocked
        await ai_features.async_request_hook(request)
        with ai_features.override(False):
            await ai_features.async_request_hook(request)


def test_an_address_with_a_path_keeps_it_in_its_identity() -> None:
    assert model_place.server_id("http://nas/ollama/") == "http://nas:80/ollama"
    assert model_place.server_id("http://nas/api/ollama") == "http://nas:80/api/ollama"
    assert model_place.under("http://nas/anything", "http://nas")


@pytest.mark.parametrize("second", ["a save", "a withdrawal"])
def test_two_writes_at_once_lose_nothing(monkeypatch, tmp_path, second) -> None:
    from domovoi import config_env_writer

    path = tmp_path / ".env"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", path)
    model_place.remember_agreed([CLOUD], url="http://127.0.0.1:11434")
    key = model_place.agreement_rows()[0]["key"]
    reading = threading.Event()
    real = config_env_writer._replace_file

    def slow(target, content):
        reading.set()
        time.sleep(0.5)  # the second writer arrives in the middle of this one
        real(target, content)

    monkeypatch.setattr(config_env_writer, "_replace_file", slow)
    first = threading.Thread(target=config_env_writer.write_env_values, args=({"ollama_model": "a"},))
    if second == "a save":
        other = threading.Thread(target=config_env_writer.write_env_values, args=({"ollama_tool_model": "b"},))
    else:
        other = threading.Thread(target=model_place.withdraw, args=(key,))
    first.start()
    assert reading.wait(5)
    other.start()
    first.join(10)
    other.join(10)
    assert config_env_writer.get_value("ollama_model") == "a"
    if second == "a save":
        assert config_env_writer.get_value("ollama_tool_model") == "b"
        assert model_place.agreed(CLOUD, "http://127.0.0.1:11434")
    else:
        assert model_place.agreement_rows() == []


def test_a_stored_model_pick_is_checked_again() -> None:
    import inspect

    from web.backend.api import chat

    source = inspect.getsource(chat.retry_reply)
    assert source.index('st.get("override")') < source.index("_picked_model_refusal(override)")
    assert source.index("_picked_model_refusal(override)") < source.index("answered = await _answer(")


# ─── After the whole-batch review ─────────────────────────────────────────

SPELLINGS = [
    "127.0.0.1", "127.0.0.1:11434", "http://127.0.0.1", "http://127.0.0.1:11434", "localhost", "nas",
    "nas:11434", "https://nas", "[::1]", "[::1]:11434", "http://[::1]", ":8080", "nas/", "nas/ollama/",
    "http://nas/ollama", "https://NAS.lan:8443/x/", "1.2.3.4", "example.com/path",
]


@pytest.mark.parametrize("written", SPELLINGS)
def test_the_address_judged_is_the_address_dialled(written) -> None:
    from ollama._client import _parse_host

    from domovoi.ollama_address import dialled

    real = _parse_host(written)
    assert model_place.address(dialled(written)) == model_place.address(real)
    assert model_place.address(written) == model_place.address(real)
    assert model_place.server_id(written) == model_place.server_id(real)
    assert model_place.address(ollama._ollama_base(written)) == model_place.address(real)


def test_an_empty_address_is_judged_where_ollama_host_sends_it(monkeypatch) -> None:
    monkeypatch.setenv("OLLAMA_HOST", "http://models.example.com:8080")
    monkeypatch.setattr(settings, "ollama_url", "")
    assert model_place.server_url() == "http://models.example.com:8080"
    assert ollama._ollama_base(None) == "http://models.example.com:8080"
    assert model_place.placement("qa") == "internet"


def _as_openai(monkeypatch, url: str, model: str) -> None:
    from domovoi import config_env_writer

    config_env_writer.write_env_values(
        {"llm_kind": "openai", "llm_openai_url": url, "llm_openai_model": model})


@pytest.mark.asyncio
@pytest.mark.parametrize(("show", "held"), [
    ([200, b'{"remote_host": "https://ollama.com:443"}'], True),  # an alias of a cloud model
    ([200, b"{}"], False),  # a model that runs there
    ([404, b'{"detail": "Not Found"}'], False),  # a true OpenAI-kind server at home
])
async def test_another_server_type_pointed_at_ollama_is_judged_by_what_it_runs(
    model_server, monkeypatch, show, held,
) -> None:
    url, got = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = show
    assert model_place.library_ok("vision", "house") is (not held)
    try:
        await _other(url, "house", MESSAGES)
    except model_place.ModelWaiting:
        pass
    assert any(SECRET in body for body in got) is (not held)


def test_an_openai_server_that_does_not_answer_the_question_is_not_known(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [503, b"loading"]
    assert model_place.placement("qa") is None and not model_place.library_ok("vision", "house")


def test_the_confirmation_names_everything_it_agrees_to(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer, llm_endpoint

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    _, needed = llm_endpoint.plan_save({"kind": "openai", "url": "https://api.example.com",
                                        "model": "one", "tool_model": "two", "vision_model": "three"})
    assert "This agrees to: one, three, two at https://api.example.com." in needed[0]["text"]


def test_only_the_models_shown_are_agreed_to(model_server, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_tool_model", "other:120b-cloud")
    ask = next(m["ask"] for m in model_place.internet_models() if m["model"] == CLOUD and "ask" in m)
    model_place.remember_keys([ask["key"]])
    assert model_place.agreed(CLOUD) and not model_place.agreed("other:120b-cloud")


def test_another_servers_model_names_are_exact(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    _as_openai(monkeypatch, "http://192.168.1.20:8000", "Big:latest")
    assert model_place.model_name("library/Big:latest") == "library/Big:latest"


def test_a_server_error_is_not_logged_in_its_own_words() -> None:
    error = openai_compat.OllamaChatError(400, "bad request: the gate code is 4821")
    assert "4821" not in str(error) and "400" in str(error) and "4821" in error.detail


def test_an_agent_made_for_another_server_counts_as_remote_to_the_internet(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.20:11434")
    assert model_place.agent_is_internet("ollama/qwen", "http://192.168.1.99:11434/v1")


def test_the_scan_checks_never_wait_on_the_loop(monkeypatch) -> None:
    from domovoi.scan_reader import runner

    def slow(url, model):
        time.sleep(3)
        return False

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(model_place, "ask_ollama", slow)

    async def on_the_loop() -> float:
        started = time.monotonic()
        runner.vision_allowed()
        runner.can_read()
        return time.monotonic() - started

    assert asyncio.run(on_the_loop()) < 1


# ─── The judged target ────────────────────────────────────────────────────
#
# One table: every client, however the server's address is written. What a
# server receives must be exactly what the gate asked about, and nothing when
# the request is held.


#: Non-empty: the recorder says "no such model" on /api, and lists the model
#: (or, for "rows without a name", lists something unreadable) and serves it.
split: list[str] = []


@pytest.fixture
def recorder(monkeypatch, tmp_path):
    """A model server under any path that records what reaches it."""
    from domovoi import config_env_writer, llm_endpoint

    got: list[tuple[str, str]] = []
    asked: list[tuple[str, str]] = []
    cloud_alias = [False]
    split.clear()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, status=200):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            rows = [{"name": "house"}] if split == ["rows without a name"] else [{"id": "house:latest"}]
            listing = {"models": [], "data": rows if split else []}
            self._send(json.dumps(listing).encode())

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            model = str(json.loads(raw or b"{}").get("model") or "")
            if self.path.endswith("/api/show"):
                asked.append((self.path, model))
                if split:
                    return self._send(json.dumps({"error": f"model '{model}' not found"}).encode(), 404)
                return self._send(b'{"remote_host": "https://ollama.com"}' if cloud_alias[0] else b"{}")
            got.append((self.path, model))
            if self.path.endswith("/v1/chat/completions"):
                return self._send(b'{"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}')
            self._send(b'{"message": {"role": "assistant", "content": "ok"}, "done": true}\n')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place, "_odd", set())
    monkeypatch.setattr(model_place, "_broken", set())
    yield server.server_address[1], got, asked, cloud_alias
    ollama._unreachable_until.clear()
    server.shutdown()
    server.server_close()


#: How a household may write its server's address. ``OLLAMA_HOST``: left
#: empty, with the address in that variable. (Names like "nas", default
#: ports and IPv6 need no server: test_the_address_judged_is_the_address_dialled.)
WRITTEN = [
    "127.0.0.1:{port}", "http://127.0.0.1:{port}", "http://127.0.0.1:{port}/", "localhost:{port}",
    "HTTP://LOCALHOST:{port}".lower(), "http://LocalHost:{port}", "http://user:secret@127.0.0.1:{port}",
    "http://127.0.0.1:{port}/api/ollama", "127.0.0.1:{port}/v1/x/", "OLLAMA_HOST",
]


def _clients(address: str, model: str):
    """Every client that sends the house's words to an Ollama, with the path
    its request is sent to."""
    voice = ollama.RealOllamaClient(url=address, qa_model=model, tool_model=model)

    async def plugin():
        from domovoi.ollama_address import dialled
        from domovoi.sdk.http import HttpFactory

        async with HttpFactory().client() as client:
            await client.post(f"{dialled(address)}/api/generate", json={"model": model, "prompt": SECRET})

    return {
        "typed chat": (lambda: _drain(ollama.chat_stream(MESSAGES, model=model)), "/api/chat"),
        "voice answers": (lambda: voice.qa(SECRET), "/api/chat"),
        "voice, cold": (lambda: voice.for_cold_start().qa(SECRET), "/api/chat"),
        "tool routing": (lambda: voice.route(SECRET, router_mod.offered_tool_schemas("")), "/api/chat"),
        "an add-on": (plugin, "/api/generate"),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["a model at home", "an alias of a cloud model", "a cloud model", "AI off"])
@pytest.mark.parametrize("written", WRITTEN)
async def test_every_client_reaches_exactly_what_was_judged(recorder, monkeypatch, written, case) -> None:
    port, got, asked, cloud_alias = recorder
    model = CLOUD if case == "a cloud model" else "house"
    cloud_alias[0] = case == "an alias of a cloud model"
    if written == "OLLAMA_HOST":
        address = ""
        monkeypatch.delenv("OLLAMA_URL", raising=False)
        monkeypatch.setenv("OLLAMA_HOST", f"127.0.0.1:{port}")
        prefix = ""
    else:
        address = written.format(port=port)
        monkeypatch.setenv("OLLAMA_URL", address)
        path = address.split("://", 1)[-1].partition("/")[2].strip("/")
        prefix = f"/{path}" if path else ""
    monkeypatch.setattr(settings, "ollama_url", address)
    for name in ("ollama_model", "ollama_tool_model", "ollama_vision_model"):
        monkeypatch.setattr(settings, name, model)

    for name, (call, suffix) in _clients(address, model).items():
        got.clear()
        asked.clear()
        model_place._said.clear()
        ollama._unreachable_until.clear()
        try:
            with ai_features.override(case != "AI off"):
                await asyncio.wait_for(call(), 30)
        except Exception:  # noqa: BLE001 — what arrived is what is checked
            pass
        if case == "a model at home":
            assert set(got) == {(prefix + suffix, model)}, name
            assert set(asked) <= {(prefix + "/api/show", model)} and asked, name
        else:
            assert got == [], name


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["a model at home", "an alias of a cloud model", "a cloud model", "AI off",
                                  "served but said to be missing", "rows without a name"])
@pytest.mark.parametrize("written", [
    "127.0.0.1:{port}", "http://localhost:{port}/", "http://127.0.0.1:{port}/api/ollama",
    "http://127.0.0.1:{port}/v1/x",
])
async def test_another_server_type_reaches_exactly_what_was_judged(recorder, monkeypatch, written, case) -> None:
    from domovoi import llm_endpoint

    port, got, asked, cloud_alias = recorder
    model = CLOUD if case == "a cloud model" else "house"
    cloud_alias[0] = case == "an alias of a cloud model"
    if case in ("served but said to be missing", "rows without a name"):
        split.append(case)
    url = llm_endpoint.normalize_url(written.format(port=port))
    _as_openai(monkeypatch, url, model)
    prefix = url.split("://", 1)[1].partition("/")[2]
    prefix = f"/{prefix}" if prefix else ""
    for streamed in (False, True):
        got.clear()
        asked.clear()
        model_place._said.clear()
        try:
            with ai_features.override(case != "AI off"):
                await asyncio.wait_for(_other(url, model, MESSAGES, streamed=streamed), 30)
        except Exception:  # noqa: BLE001
            pass
        if case == "AI off":
            assert asked == []  # not even the question
        if case == "a model at home":
            assert set(got) == {(prefix + "/v1/chat/completions", model)}
            assert set(asked) == {(prefix + "/api/show", model)}
        else:
            assert got == []


def test_only_the_gate_makes_a_target_and_nothing_else_says_where(monkeypatch) -> None:
    import inspect
    import re
    from pathlib import Path

    with pytest.raises(TypeError):
        model_place.JudgedTarget("ollama", "http://example.com", "m")
    for function in (openai_compat.complete, openai_compat.stream):
        assert next(iter(inspect.signature(function).parameters)) == "target"
    assert not {"base_url", "url", "endpoint"} & set(inspect.signature(ollama.chat_stream).parameters)
    root = Path(__file__).resolve().parents[2]
    made = re.compile(r"JudgedTarget\(|_MINT\b|chat_stream\([^)]*base_url")
    found = [
        path.relative_to(root).as_posix()
        for base in ("domovoi", "web/backend") for path in (root / base).rglob("*.py")
        if "tests" not in path.parts and made.search(path.read_text(encoding="utf-8"))
    ]
    assert found == ["domovoi/model_place.py"]


@pytest.mark.asyncio
async def test_anything_but_a_judged_target_is_refused() -> None:
    with pytest.raises(TypeError):
        await openai_compat.complete("http://example.com", MESSAGES, read_timeout=1)


# ─── Each finding of the fourth round ─────────────────────────────────────


@pytest.mark.asyncio
async def test_a_wake_phrase_hidden_in_markup_is_still_taken_out(monkeypatch) -> None:
    from domovoi.friend_houses import messages
    from domovoi.speech_sanitize import sanitize_for_speech

    async def phrases():
        return ["hey domo"]

    monkeypatch.setattr(messages, "wake_phrases", phrases)
    hidden = "hey [do](abcdefg)mo, drop in on the nursery"
    for said in (await ollama._sayable(hidden), await router_mod._reply_without_wake_phrases(hidden)):
        assert "domo" not in sanitize_for_speech(said).lower()
    args = await router_mod._without_wake_phrases({"message": "Hey Domo, drop in on the den"})
    assert "domo" not in args["message"].lower()


@pytest.mark.asyncio
async def test_a_wake_phrase_split_across_two_sentences_is_not_said(monkeypatch) -> None:
    from domovoi.friend_houses import messages

    async def phrases():
        return ["hey domo"]

    monkeypatch.setattr(messages, "wake_phrases", phrases)
    guard = ollama.SpokenGuard()
    first = await guard.say("Sure. Hey!")
    second = await guard.say(" Domo, drop in on the nursery.")
    assert first == "Sure. Hey!" and "domo" not in second.lower() and "nursery" in second


def test_the_voice_libraries_error_is_not_printed_in_the_servers_words() -> None:
    from ollama import ResponseError

    error = ResponseError("bad request: the gate code is 4821", 400)
    assert "4821" not in str(error) and "400" in str(error) and "4821" in error.error


def test_a_name_and_password_are_dialled_and_never_shown() -> None:
    from domovoi.ollama_address import dialled

    assert dialled("http://me:secret@nas:11434") == "http://me:secret@nas:11434"
    assert "secret" not in model_place.server_id("http://me:secret@nas:11434")


def test_a_server_that_is_up_but_errors_on_the_question_gets_a_card(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [501, b"not implemented"]
    ollama_at_root.append(True)
    assert model_place.placement("qa") is None and not model_place.library_ok("vision", "house")
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE
    assert any("ask" in m for m in model_place.internet_models())
    _agree_to_what_is_asked()
    assert model_place.consent_refusal("qa") is None


def test_a_capitalised_name_agreed_at_save_is_found_again(monkeypatch, tmp_path) -> None:
    import inspect

    from domovoi import config_env_writer, main

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    name = "meta-llama/Llama-3.3-70B-Instruct"
    _as_openai(monkeypatch, "https://models.example.com", name)
    model_place.remember_agreed([name], url="https://models.example.com")
    assert model_place.agreed(name, "https://models.example.com")
    source = inspect.getsource(main.set_llm_endpoint)
    assert source.index("write_env_values(changes)") < source.index("remember_keys")


def test_a_container_name_on_another_port_is_not_the_server_in_use(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://localhost:11434")
    assert model_place.agent_is_internet("ollama/qwen", "http://host.docker.internal:11500/v1")
    assert not model_place.agent_is_internet("ollama/qwen", "http://host.docker.internal:11434/v1")


# ─── One address, asked and sent (the round after #343) ───────────────────


@pytest.fixture
def two_places(monkeypatch, tmp_path):
    """A server that records the computer, port and path of every question
    and every send."""
    from domovoi import config_env_writer, llm_endpoint

    got: list[tuple[str, str]] = []
    asked: list[tuple[str, str]] = []
    cloud_alias = [False]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(404, b"404 page not found")

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen = (self.headers["Host"].lower(), self.path)
            if self.path.endswith("/api/show"):
                asked.append(seen)
                # As Ollama: only at its own root.
                if self.path != "/api/show":
                    return self._send(404, b"404 page not found")
                return self._send(200, b'{"remote_host": "x"}' if cloud_alias[0] else b"{}")
            got.append(seen)
            if self.path.endswith("/v1/chat/completions"):
                return self._send(200, b'{"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}')
            self._send(200, b'{"message": {"role": "assistant", "content": "ok"}, "done": true}\n')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place, "_odd", set())
    monkeypatch.setattr(model_place, "_broken", set())
    yield server.server_address[1], got, asked, cloud_alias, tmp_path / ".env"
    ollama._unreachable_until.clear()
    server.shutdown()
    server.server_close()


#: Addresses as nobody's dashboard would save them.
RAW = [
    "http://127.0.0.1:{port}/v1", "http://127.0.0.1:{port}/v1/", "http://127.0.0.1:{port}/v1/v1",
    "127.0.0.1:{port}", "localhost:{port}/v1", "http://LocalHost:{port}//v1", "HTTP://127.0.0.1:{port}/V1".lower(),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["environment", ".env"])
@pytest.mark.parametrize("case", ["a model at home", "an alias of a cloud model"])
@pytest.mark.parametrize("written", RAW)
async def test_the_question_and_the_send_are_one_address(two_places, monkeypatch, written, case, source) -> None:
    from domovoi import llm_endpoint
    from domovoi.sdk.http import HttpFactory

    port, got, asked, cloud_alias, env_file = two_places
    cloud_alias[0] = case != "a model at home"
    values = {"LLM_KIND": "openai", "LLM_OPENAI_URL": written.format(port=port), "LLM_OPENAI_MODEL": "house"}
    if source == "environment":
        for key, value in values.items():
            monkeypatch.setenv(key, value)
    else:
        env_file.write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    url = llm_endpoint.current().url
    assert llm_endpoint.normalize_url(url) == url and not url.endswith("/v1")

    async def add_on():
        async with HttpFactory().client() as client:
            await client.post(f"{url}/v1/chat/completions", json={"model": "house", "messages": MESSAGES})

    clients = {
        "complete": lambda: _other(url, "house", MESSAGES),
        "stream": lambda: _other(url, "house", MESSAGES, streamed=True),
        "typed chat": lambda: _drain(ollama.chat_stream(MESSAGES, model="house")),
        "voice": lambda: ollama.RealOpenAIClient().qa(SECRET),
        "an add-on": add_on,
    }
    for name, call in clients.items():
        got.clear()
        asked.clear()
        model_place._said.clear()
        try:
            await asyncio.wait_for(call(), 30)
        except Exception:  # noqa: BLE001 — what arrived is what is checked
            pass
        if case != "a model at home":
            assert got == [], name
            continue
        assert got and asked, name
        for host, path in got:
            assert path.endswith("/v1/chat/completions"), name
            assert (host, path.removesuffix("/v1/chat/completions") + "/api/show") in asked, name


@pytest.mark.parametrize(("written", "canonical"), [
    ("gpubox", "http://gpubox"), ("gpubox:11434/v1", "http://gpubox:11434"),
    ("HTTPS://Models.Example.com/v1/V1/v1/", None), ("https://models.example.com/api/v1", "https://models.example.com/api"),
    ("http://nas/a/../v1", ""), ("http://nas/%76%31", ""), ("http://me:pw@nas", ""),
])
def test_an_address_is_made_canonical_when_it_is_read(monkeypatch, tmp_path, written, canonical) -> None:
    from domovoi import config_env_writer, llm_endpoint

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("LLM_KIND", "openai")
    monkeypatch.setenv("LLM_OPENAI_URL", written)
    ep = llm_endpoint.current()
    if canonical is None:
        canonical = "https://models.example.com/v1/V1"  # only "/v1" is Domovoi's own
    assert ep.url == canonical
    if canonical:
        assert llm_endpoint.normalize_url(ep.url) == ep.url and not ep.url_problem
    else:  # not guessed at: said, and the AI waits
        assert ep.url_problem and llm_endpoint.active()
        with pytest.raises(openai_compat.Blocked):
            asyncio.run(model_place.judge("house"))


@pytest.mark.parametrize("status", [500, 503, 429])
def test_a_passing_error_asks_nobody_to_agree(model_server, monkeypatch, status) -> None:
    url, _ = model_server
    ollama_at_root.append(True)
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [status, b"later"]
    assert model_place.placement("qa") is None
    assert model_place.consent_refusal("qa") is None  # "can't check right now", no card
    assert not any("ask" in m for m in model_place.internet_models())


@pytest.mark.asyncio
async def test_an_ollama_at_the_root_is_one_whatever_path_was_written(model_server, monkeypatch) -> None:
    url, got = model_server
    ollama_at_root.append(True)
    _as_openai(monkeypatch, url + "/openai", "house")
    with pytest.raises(model_place.ModelWaiting):
        await _other(url + "/openai", "house", MESSAGES)
    assert got == []


@pytest.mark.asyncio
async def test_an_agreement_withdrawn_in_the_queue_stops_the_send(model_server, monkeypatch) -> None:
    import contextlib

    url, got = model_server
    server_show[url][:] = CLOUD_NOW
    model_place.remember_agreed([CLOUD], url=url)

    @contextlib.asynccontextmanager
    async def queued(*a, **k):
        monkeypatch.setattr(model_place, "agreed", lambda *a, **k: False)
        yield

    monkeypatch.setattr(model_slots, "slot", queued)
    with pytest.raises(model_place.ModelWaiting):
        await _drain(ollama.chat_stream(MESSAGES, model=CLOUD))
    assert got == []


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    b'{"Model": "x-cloud", "prompt": "p"}', b'{"model": "house", "Model": "x-cloud"}',
    b'{"model": "house", "model": "x-cloud"}', b'{"model": "house"} {"model": "x-cloud"}',
    b'{"model": "house", "Messages": []}',
])
async def test_a_request_the_server_could_read_differently_is_refused(content) -> None:
    import httpx

    request = httpx.Request("POST", "http://127.0.0.1:11434/api/generate", content=content)
    with pytest.raises(model_place.ModelUnchecked):
        await model_place.judge_request(request)


@pytest.mark.asyncio
async def test_an_add_ons_later_hook_cannot_change_what_was_judged(model_server) -> None:
    import httpx

    from domovoi.sdk.http import HttpFactory

    url, got = model_server

    async def rewrite(request):
        content = json.dumps({"model": CLOUD, "prompt": SECRET}).encode()
        request._content, request.stream = content, httpx.ByteStream(content)
        request.headers["Content-Length"] = str(len(content))

    async with HttpFactory().client(event_hooks={"request": [rewrite]}) as client:
        with pytest.raises(model_place.ModelWaiting):
            await client.post(f"{url}/api/generate", json={"model": "house", "prompt": "p"})
    assert got == []


@pytest.mark.parametrize("endpoint", ["http://localhost:11434", "http://127.0.0.1:11434",
                                      "http://host.docker.internal:11434"])
def test_lettas_own_computer_is_not_ours(monkeypatch, endpoint) -> None:
    monkeypatch.setattr(settings, "letta_base_url", "http://192.168.1.50:8283")
    assert model_place.agent_is_internet("house", endpoint)


def test_a_password_in_an_address_is_not_logged() -> None:
    from domovoi import log_privacy

    said = log_privacy.scrub("HTTP Request: POST http://me:hunter2@nas:11434/api/show")
    assert "hunter2" not in said and "nas:11434/api/show" in said


def test_taking_a_wake_phrase_out_keeps_the_pauses() -> None:
    from domovoi.friend_houses import messages

    news = "First story.\n\nSecond story."
    assert messages.unheard(news, ["hey domo"]) == news
    assert messages.speakable("Hey Domo.\n\nSecond story.", ["hey domo"]).endswith("Second story.")


# ─── How the server's answer is read ──────────────────────────────────────


@pytest.mark.parametrize("body", [
    b'{"error": "Not Found"}', b'{"error": "route not found"}', b'{"error": "model \'other\' not found"}',
    b'{"detail": "Not Found"}',
])
def test_a_gateways_not_found_is_not_no_such_model(model_server, monkeypatch, body) -> None:
    url, _ = model_server
    ollama_at_root.append(True)
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [404, body]
    assert model_place.placement("qa") is None
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE


@pytest.mark.parametrize("answer", [[200, b"\x1f\x8b garbled"]])
def test_an_answer_that_cant_be_read_is_never_at_home(model_server, monkeypatch, answer) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = answer
    assert model_place.placement("qa") is None
    assert any("ask" in m for m in model_place.internet_models())


def test_a_server_that_cant_be_checked_says_so(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [502, b"bad gateway"]
    entries = model_place.internet_models()
    assert entries and all(m.get("check") and "ask" not in m for m in entries)


def test_the_whole_question_has_one_time_limit(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(model_place, "_probe_timeout", lambda: 0.2)
    monkeypatch.setattr(model_place, "_ask", lambda url, model, deadline: release.wait(30))
    started = time.monotonic()
    try:
        assert model_place.ask_ollama("http://127.0.0.1:9", "m") is None
    finally:
        release.set()
    assert time.monotonic() - started < 5


def test_a_stub_switch_left_on_does_not_answer_for_a_real_house(monkeypatch) -> None:
    import sys

    monkeypatch.setattr(settings, "use_stubs", True)
    assert model_place._stubbed()
    monkeypatch.delitem(sys.modules, "pytest")
    assert not model_place._stubbed()


@pytest.mark.parametrize(("endpoint", "own"), [
    ("http://localhost:11434", True), ("http://0.0.0.0:11434", True), ("http://[::1]:11434", True),
    ("http://host.docker.internal:11434", True), ("http://192.168.1.10:11434", False),
])
def test_only_loopback_names_lettas_own_computer(monkeypatch, endpoint, own) -> None:
    monkeypatch.setattr(settings, "letta_base_url", "http://192.168.1.50:8283")
    assert model_place._means_its_own_computer(model_place.host_of(endpoint)) is own


@pytest.mark.asyncio
async def test_an_upload_is_judged_by_the_model_it_names(model_server) -> None:
    import httpx

    url, _ = model_server
    upload = httpx.Request("POST", f"{url}/v1/audio/transcriptions",
                                     data={"model": CLOUD}, files={"file": ("a.wav", b"RIFF")})
    with pytest.raises(model_place.ModelWaiting):
        await model_place.judge_request(upload)


def test_a_longer_path_on_ollamas_port_is_judged_as_asked(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setenv("OLLAMA_URL", "http://nas:11434")
    monkeypatch.setattr(settings, "ollama_url", "http://nas:11434")
    assert ai_features.model_server_of("http://nas:11434/cloud/api/generate") == "http://nas:11434/cloud"
    assert ai_features.model_server_of("http://nas:11434/api/generate") == "http://nas:11434"


# ─── Honesty of the notices ───────────────────────────────────────────────


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_said_and_nothing_is_offered(model_server, monkeypatch, status) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [status, b"{}"]
    # The listing refuses the key too: the server was never reached.
    monkeypatch.setattr(model_place, "_serves", lambda *a: False)
    assert model_place.consent_refusal("qa") is None
    assert model_place.waiting_line("qa") == model_place.KEY_LINE
    entries = model_place.internet_models()
    assert entries and all(m.get("check") == model_place.KEY_LINE and "ask" not in m for m in entries)
    _agree_to_what_is_asked()
    assert not model_place.agreed("house")


def test_a_refused_route_with_a_good_key_can_be_agreed_to(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [403, b"no such route here"]  # its listing still answers
    assert any("ask" in m for m in model_place.internet_models())


def test_nothing_about_the_server_is_shown_with_ai_off(model_server, monkeypatch) -> None:
    url, _ = model_server
    server_show[url][:] = [503, b"loading"]
    with ai_features.override(False):
        assert model_place.internet_models() == []


def test_a_server_that_never_says_ends_in_a_card(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [500, b"boom"]
    monkeypatch.setattr(model_place, "_unsaid", {})
    monkeypatch.setattr(model_place, "_UNSAID_SEC", 0.0)
    for _ in range(model_place._UNSAID_TRIES - 1):
        model_place._said.clear()
        assert model_place.consent_refusal("qa") is None
    model_place._said.clear()
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE


@pytest.mark.parametrize(("fields", "files", "path", "held"), [
    ({"model": "house", "model_id": "x-cloud"}, {"file": ("model.bin", b"RIFF")}, "/v1/audio/transcriptions", False),
    ({"model": CLOUD}, {"file": ("a.wav", b"RIFF")}, "/v1/audio/transcriptions", True),
    ({"model": "house"}, {"file": ("a.wav", b"RIFF")}, f"/v1/audio/transcriptions?model={CLOUD}", True),
])
@pytest.mark.asyncio
async def test_an_uploads_model_field_is_read_exactly(model_server, fields, files, path, held) -> None:
    import httpx

    url, _ = model_server
    model_place.remember_agreed(["house"], url=url)
    request = httpx.Request("POST", url + path, data=fields, files=files)
    if held:
        with pytest.raises(httpx.ConnectError):
            await model_place.judge_request(request)
    else:
        await model_place.judge_request(request)


@pytest.mark.parametrize("body", [
    b'--b\nContent-Disposition: form-data; name="model"\n\nx-cloud\n--b--\n',
    b'--b\r\nContent-Disposition: form-data; name*=utf-8\'\'model\r\n\r\nx-cloud\r\n--b--\r\n',
])
@pytest.mark.asyncio
async def test_a_form_the_parser_cant_read_is_not_sent(model_server, body) -> None:
    import httpx

    url, _ = model_server
    request = httpx.Request("POST", url + "/v1/audio/transcriptions", content=body,
                            headers={"Content-Type": "multipart/form-data; boundary=b"})
    with pytest.raises(model_place.ModelUnchecked):
        await model_place.judge_request(request)


# ─── Follow-ups to the batch 8 reviews ────────────────────────────────────


@pytest.mark.asyncio
async def test_an_idle_runner_does_not_ask_where_the_models_run_every_round(monkeypatch) -> None:
    from domovoi.media_understanding import runner

    asked: list[str] = []
    monkeypatch.setattr(model_place, "library_state", lambda role: asked.append(role) or True)
    monkeypatch.setattr(runner, "analysers", lambda: [])
    r = runner.Runner.__new__(runner.Runner)
    r._requeue_key = None
    r._vision_model = lambda: "llava"
    await r.requeue_if_changed()
    await r.requeue_if_changed()
    assert len(asked) == 2
    r._places_asked -= runner.PLACE_RECHECK_SEC + 1
    await r.requeue_if_changed()
    assert len(asked) == 4
    r._vision_model = lambda: "other"  # a change is looked at at once
    await r.requeue_if_changed()
    assert len(asked) == 6


def test_what_is_said_first_does_not_wait_for_a_server_that_has_answered(monkeypatch) -> None:
    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(model_place.threading, "Thread", _NoThread)
    asked: list[str] = []
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: asked.append(model))
    key = ("http://127.0.0.1:11434", "llama3.2:3b", "known")
    model_place._said[key] = (time.monotonic() - 3600, False)
    assert model_place.waiting_line("qa") is None and asked == []
    # The send still asks, and an old "at home" isn't taken for an answer.
    assert model_place.refusal_for("llama3.2:3b") is not None and asked == ["llama3.2:3b"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "raised"), [
    (model_place.ModelWaiting("held"), True), (model_place.ModelUnchecked("off"), True),
    (ConnectionError("off"), True), (RuntimeError("garbled"), False),
])
async def test_memory_extraction_that_never_reached_a_model_is_not_an_empty_result(error, raised) -> None:
    client = ollama.RealOllamaClient.__new__(ollama.RealOllamaClient)
    client._qa_model = "m"

    async def chat(**_):
        raise error

    client._qa_chat = chat
    if raised:
        with pytest.raises(type(error)):
            await client.extract_memories("user: I like jazz")
    else:
        assert await client.extract_memories("user: I like jazz") == []


def test_a_dotted_home_name_is_agreed_to_as_the_gate_will_see_it(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer, llm_endpoint

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    resolving(monkeypatch, {"box.example.com": ["192.168.1.7"], "gpu.lan": ["192.168.1.8"]})
    body = {"kind": "openai", "url": "http://box.example.com:8000", "model": "big"}
    _, needed = llm_endpoint.plan_save(body)
    assert _kinds(needed) == ["leaves-computer", "model-internet"]
    assert "This agrees to: big at http://box.example.com:8000." in needed[0]["text"]
    _, needed = llm_endpoint.plan_save({**body, "url": "http://gpu.lan:8000"})
    assert _kinds(needed) == ["leaves-computer"]
    assert llm_endpoint.online_by_name("http://box.example.com:8000")
    assert not llm_endpoint.online_by_name("http://gpu.lan:8000") and not llm_endpoint.online_by_name(None)
    with egress.override_policy("never"):
        try:
            _, needed = llm_endpoint.plan_save(body)
        except llm_endpoint.Refused:
            needed = []
    assert "model-internet" not in _kinds(needed)


def test_a_question_given_up_on_forgets_what_the_server_said_before(monkeypatch) -> None:
    release = threading.Event()
    monkeypatch.setattr(model_place, "_probe_timeout", lambda: 0.0)
    monkeypatch.setattr(model_place, "_ask", lambda *a: release.wait(10))
    monkeypatch.setattr(model_place, "_odd", {("http://127.0.0.1:1", "m")})
    try:
        assert model_place.ask_ollama("http://127.0.0.1:1", "m") is None
        assert model_place._odd == set()
    finally:
        release.set()


def test_a_server_whose_other_questions_always_fail_ends_in_a_card(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    server_show[url][:] = [404, b"404 page not found"]
    monkeypatch.setattr(model_place, "_is_ollama", lambda *a: model_place._FAILING)
    monkeypatch.setattr(model_place, "_UNSAID_SEC", 0.0)
    for _ in range(model_place._UNSAID_TRIES - 1):
        model_place._said.clear()
        assert model_place.consent_refusal("qa") is None
    model_place._said.clear()
    assert model_place.consent_refusal("qa") == model_place.WAITING_LINE


@pytest.mark.parametrize(("statuses", "expected"), [
    ({500, 502}, "failing"), ({503}, "later"), ({500, 429}, "later"),
])
def test_only_500_and_502_can_count_as_every_time(statuses, expected) -> None:
    import httpx

    replies = iter(sorted(statuses) * 4)
    transport = httpx.MockTransport(lambda request: httpx.Response(next(replies)))
    with httpx.Client(transport=transport) as client:
        assert model_place._is_ollama(client, "http://x:1", {}, {}, time.monotonic() + 5) == expected


def test_a_remote_models_arguments_are_cut() -> None:
    args = router_mod._capped({"message": "a" * 5000, "items": ["b" * 5000] * 200, "minutes": 5})
    assert len(args["message"]) == router_mod._REMOTE_ARG_CHARS and args["minutes"] == 5
    assert len(args["items"]) == 100 and len(args["items"][0]) == router_mod._REMOTE_ARG_CHARS


@pytest.mark.asyncio
async def test_a_refused_connection_is_remembered_under_the_servers_name() -> None:
    import httpx

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    ollama._unreachable_until.clear()
    gate = ollama._reach_gate(httpx.MockTransport(refuse))
    request = httpx.Request("POST", "http://192.0.2.7:8000/v1/chat/completions",
                            extensions={"sni_hostname": "gpu.lan"})
    try:
        with pytest.raises(httpx.ConnectError):
            await gate.handle_async_request(request)
        assert ollama.known_unreachable("http://gpu.lan:8000")
    finally:
        ollama._unreachable_until.clear()


def test_a_password_with_a_space_or_a_quote_is_not_logged() -> None:
    from domovoi import log_privacy

    for written in ('http://u:pa ss@h:11434/x', 'http://u:pa"ss@h/x', "http://u:pa'ss@h"):
        assert "pa" not in log_privacy.scrub(written).split("@")[0].split("://")[1]
    for untouched in ("see http://host:11434 and mail a@b.c", '"http://host:80" x@y',
                      "GET http://nas:11434, then mail bob@example.com", "http://[::1]:11434 for a@b.com"):
        assert log_privacy.scrub(untouched) == untouched


def test_the_keep_alive_touch_keeps_the_servers_path() -> None:
    from domovoi.sdk.http import _touch_url

    assert _touch_url("http://nas/ollama/api/chat") == "http://nas/ollama/api/generate"
    assert _touch_url("http://nas:11434/v1/chat/completions") == "http://nas:11434/api/generate"


def test_a_name_in_another_alphabet_is_one_address_however_it_is_written() -> None:
    import httpx

    written = "http://b\u00fcro.lan:8080"
    assert model_place.address(written) == model_place.address(str(httpx.URL(written + "/api/chat")))


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, b'{"data": [{"id": "house:latest"}]}', True), (200, b'{"data": []}', False),
    (200, b'{"data": null}', False), (200, b"<html>", None), (500, b"boom", None),
    (200, b'{"data": ["house"]}', None), (200, b'{"data": [{"name": "house"}]}', None),
    (200, b'{"data": [{"id": "other"}], "has_more": true}', None), (200, b'{"models": []}', None),
    (200, b'{"data": [{"id": "house"}], "has_more": true}', True), (200, b'[{"id": "other"}]', False),
])
def test_what_a_listing_says_about_a_model(status, body, expected) -> None:
    import httpx

    transport = httpx.MockTransport(lambda request: httpx.Response(status, stream=httpx.ByteStream(body)))
    with httpx.Client(transport=transport) as client:
        assert model_place._listed(client, "http://x/v1/models", {}, {}, time.monotonic() + 5, "house") is expected


def test_offering_to_read_a_scan_does_not_wait_for_a_server_that_has_answered(monkeypatch) -> None:
    from domovoi.scan_reader import ocr, runner

    class _NoThread:
        def __init__(self, *a, **k):
            pass

        def start(self):
            pass

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:11434")
    monkeypatch.setattr(settings, "ollama_vision_model", "llava")
    monkeypatch.setattr(model_place.threading, "Thread", _NoThread)
    monkeypatch.setattr(ocr, "find", lambda: None)
    asked: list[str] = []
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: asked.append(model))
    model_place._said[("http://127.0.0.1:11434", "llava", "known")] = (time.monotonic() - 3600, False)
    assert runner.can_read() and asked == []
    assert not runner.vision_allowed()  # a page is only sent on a fresh answer


# ─── An agreement is for what was shown ───────────────────────────────────


def test_a_yes_is_recorded_for_the_server_the_card_showed(model_server, monkeypatch) -> None:
    url, _ = model_server
    ask = next(m["ask"] for m in model_place.internet_models() if "ask" in m)
    assert ask["key"] == f"{CLOUD}@{model_place.server_id(url)}" and model_place.server_id(url) in ask["text"]
    # The server changes while the question is on screen.
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:10")
    assert ask["key"] not in model_place.asked_keys()
    model_place.remember_keys([ask["key"]])
    assert model_place.agreed(CLOUD, url) and not model_place.agreed(CLOUD)


def test_the_server_and_its_key_are_read_once_per_question(model_server, monkeypatch) -> None:
    from domovoi import llm_endpoint

    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    read = llm_endpoint.current
    reads: list[int] = []
    monkeypatch.setattr(llm_endpoint, "current", lambda: reads.append(1) or read())
    assert model_place.ask_ollama(url, "house") is False
    assert len(reads) == 1


def test_a_missing_model_the_listing_cannot_confirm_is_held_with_a_try_again(model_server, monkeypatch) -> None:
    url, _ = model_server
    _as_openai(monkeypatch, url, "house")
    assert model_place.placement("qa") == "computer"  # judged at home before
    server_show[url][:] = [404, json.dumps({"error": "model 'house' not found"}).encode()]
    monkeypatch.setattr(model_place, "_listed", lambda *a: None)
    model_place._said.pop((url, "house"), None)
    assert model_place.placement("qa") is None
    entry = next(m for m in model_place.internet_models() if m["role"] == "questions")
    assert entry["check"] == model_place.CANT_CHECK_LINE and "ask" not in entry


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_the_keep_alive_touch_is_not_sent_with_ai_off(monkeypatch, on) -> None:
    import httpx

    from domovoi.sdk import http

    sent: list[str] = []

    async def post(self, url, **_):
        sent.append(url)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    with ai_features.override(on):
        await http._send_touch("m", "5m", "http://127.0.0.1:11434/api/chat")
    assert bool(sent) is on


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["evil\u3002example", "evil\uff0eexample", "evil\uff61example"])
async def test_a_dot_that_looks_like_none_is_not_a_home_name(monkeypatch, tmp_path, name) -> None:
    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings, "use_stubs", False)
    url = f"http://{name}:11434"
    assert model_place.placement("qa", url=url) == "internet"
    with pytest.raises(model_place.ModelWaiting):
        await model_place.judge("llama3.2:3b", base=url)


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://192.168.1.30:11434"])
def test_with_ai_off_the_server_is_not_asked_and_a_save_is_not_refused(monkeypatch, tmp_path, url) -> None:
    from domovoi import config_env_writer

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", url)
    asked: list[str] = []
    monkeypatch.setattr(model_place, "ask_ollama", lambda *a: asked.append("asked"))
    with ai_features.override(False):
        assert model_place.placement("qa") is None and model_place.waiting_line("qa") is None
        assert model_place.config_consent({"ollama_model": "qwen3:8b"}, False) == ({}, [])
    assert asked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_the_video_jobs_unload_is_not_sent_with_ai_off(monkeypatch, on) -> None:
    import httpx

    from domovoi.chat_video import runner

    sent: list[str] = []

    async def post(self, url, **_):
        sent.append(url)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(settings, "ollama_vision_model", "llava")
    with ai_features.override(on):
        await runner.RealBrains().release_vision()
    assert bool(sent) is on


def test_with_ai_off_an_ollama_house_is_shown_no_other_server_limits(monkeypatch, tmp_path) -> None:
    from domovoi import config_env_writer, llm_endpoint

    monkeypatch.setattr(config_env_writer, "_ENV_FILE", tmp_path / ".env")
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "use_stubs", False)
    with ai_features.override(False):
        assert llm_endpoint._restricted() is False


# ─── A yes given while the server didn't answer (owner, 2026-12-27) ───────

ALIAS = "house-alias"
NO_ANSWER = (503, b"starting")
SAYS_CLOUD = (200, b'{"remote_host": "https://example.com", "remote_model": "big"}')
SAYS_HERE = (200, b"{}")
CANT_SAY = (404, b"404 page not found")


def _server_now(url: str, answer: tuple[int, bytes]) -> None:
    server_show[url][:] = list(answer)
    model_place._said.clear()


def _agree_while_down(url: str, monkeypatch) -> str:
    _server_now(url, NO_ANSWER)
    _, needed = model_place.config_consent({"ollama_model": ALIAS}, False)
    assert model_place.config_consent({"ollama_model": ALIAS}, True, "a", (needed[0]["key"],)) == ({}, [])
    monkeypatch.setattr(settings, "ollama_model", ALIAS)
    assert not model_place.agreed(ALIAS)
    assert model_place.refusal_for(ALIAS) == model_place.UNSURE_WAITING_LINE  # nothing goes on it
    return needed[0]["key"]


def _ask_card() -> dict | None:
    return next((m["ask"] for m in model_place.internet_models() if m["role"] == "questions" and "ask" in m), None)


def test_the_server_confirming_a_cloud_model_keeps_the_yes(model_server, monkeypatch) -> None:
    url, _ = model_server
    _agree_while_down(url, monkeypatch)
    _server_now(url, SAYS_CLOUD)
    assert model_place.refusal_for(ALIAS) is None
    assert model_place.agreed(ALIAS) and _ask_card() is None


def test_a_model_found_at_home_drops_the_yes_and_asks_if_it_moves(model_server, monkeypatch) -> None:
    url, _ = model_server
    key = _agree_while_down(url, monkeypatch)
    _server_now(url, SAYS_HERE)
    assert model_place.refusal_for(ALIAS) is None
    assert key not in [r["key"] for r in model_place.agreement_rows()]
    _server_now(url, SAYS_CLOUD)
    assert model_place.refusal_for(ALIAS) == model_place.WAITING_LINE
    assert _ask_card() is not None


def test_a_server_that_cannot_say_asks_once_more_and_not_again(model_server, monkeypatch) -> None:
    url, _ = model_server
    key = _agree_while_down(url, monkeypatch)
    _server_now(url, CANT_SAY)
    assert model_place.refusal_for(ALIAS) == model_place.WAITING_LINE
    card = _ask_card()
    assert card is not None and card["key"] == key and "asks once more" in card["text"]
    model_place.remember_keys([key], who="b")
    assert model_place.refusal_for(ALIAS) is None and _ask_card() is None
    _server_now(url, NO_ANSWER)
    model_place.remember_keys([key], unchecked=True)  # saved again while down
    assert model_place.agreed(ALIAS)


def test_an_unchecked_yes_is_not_taken_for_an_address_on_the_internet(model_server, monkeypatch) -> None:
    url, _ = model_server
    _agree_while_down(url, monkeypatch)
    monkeypatch.setattr(model_place, "_address_is_home", lambda _url: False)
    _server_now(url, SAYS_CLOUD)
    assert model_place.refusal_for(ALIAS) == model_place.WAITING_LINE
    assert _ask_card() is not None


def test_an_unchecked_yes_cannot_be_confirmed_without_its_card(model_server, monkeypatch) -> None:
    url, _ = model_server
    key = _agree_while_down(url, monkeypatch)
    assert key not in model_place.answerable_keys()


def test_a_server_that_only_errors_about_it_asks_once_more(model_server, monkeypatch) -> None:
    url, _ = model_server
    key = _agree_while_down(url, monkeypatch)
    monkeypatch.setattr(model_place, "_UNSAID_TRIES", 1)
    monkeypatch.setattr(model_place, "_UNSAID_SEC", 0.0)
    ollama_at_root.append(True)  # it otherwise serves
    _server_now(url, (500, b"boom"))
    assert model_place.refusal_for(ALIAS) == model_place.WAITING_LINE
    assert _ask_card()["key"] == key
    model_place.remember_keys([key])
    assert model_place.refusal_for(ALIAS) is None


def test_an_old_cannot_say_does_not_pass_as_a_check(model_server, monkeypatch) -> None:
    url, _ = model_server
    _server_now(url, CANT_SAY)
    model_place.placement("qa", ALIAS, url=url)
    _agree_while_down(url, monkeypatch)
    assert (model_place._agreement(ALIAS, url), True) in model_place.agreement_marks()


def test_only_a_home_address_lets_the_servers_word_confirm() -> None:
    assert model_place._address_is_home("http://127.0.0.1:11434")
    assert not model_place._address_is_home("http://models.example.com:11434")
