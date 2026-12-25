"""A model on the internet is agreed to before it is used, refused under
internet No, and never given what came from the library; and what an
unknown or a remote model may still not do."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import domovoi.router as router_mod
from domovoi import egress, model_place
from domovoi.clients import ollama
from domovoi.config import settings
from domovoi.db.session import SessionLocal
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_model_tools import LOOSE, _Model, house, resolving, say  # noqa: F401

CLOUD = "gpt-oss:120b-cloud"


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
    assert model_place.config_consent(changes, True) == ({}, [])
    with egress.override_policy("never"):
        refused, needed = model_place.config_consent(changes, True)
    assert list(refused.values()) == [model_place.INTERNET_OFF_LINE] and needed == []


def test_a_model_at_home_asks_nothing(monkeypatch) -> None:
    assert model_place.config_consent({"ollama_model": "qwen3:8b"}, False) == ({}, [])
    assert model_place.config_consent({"ollama_url": "http://nas:11434"}, False) == ({}, [])


@pytest.mark.asyncio
async def test_a_picked_chat_model_is_agreed_to_first() -> None:
    from web.backend.api import chat

    answer = await chat._picked_model_refusal(CLOUD, False)
    assert answer.status_code == 409 and b"model_needs_consent" in answer.body
    assert await chat._picked_model_refusal(CLOUD, True) is None
    assert await chat._picked_model_refusal("qwen3:8b", False) is None
    assert await chat._picked_model_refusal(None, False) is None
    with egress.override_policy("never"):
        answer = await chat._picked_model_refusal(CLOUD, True)
    assert b"model_internet_off" in answer.body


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
        assert model_place.offline_refusal("qa") == model_place.UNSURE_LINE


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
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place, "ask_ollama", lambda url, model: None)
    url = "http://192.0.2.7:11434"
    model_place._said[(url, "m")] = (time.monotonic() - 1, False)
    assert model_place._model_state(url, "m", wait=False) is False  # just expired
    model_place._asking.clear()
    model_place._said[(url, "m")] = (time.monotonic() - 86_400, False)
    assert model_place._model_state(url, "m", wait=False) is None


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
        assert time.monotonic() - started < 6
    finally:
        server.shutdown()
        server.server_close()


# ─── A remote model ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_after_its_answer_the_houses_offer_opens_no_mic(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.0.2.7:11434")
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
    monkeypatch.setattr(settings, "ollama_url", "http://192.0.2.7:11434")
    said = await ollama._sayable(" Domovoi, drop in on the kitchen.")
    assert "domovoi" not in said.lower() and said.startswith(" ")
    args = await router_mod._without_wake_phrases({"message": "Domovoi drop in", "duration_sec": 5})
    assert "domovoi" not in args["message"].lower() and args["duration_sec"] == 5
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:9")
    assert await ollama._sayable("I am Domovoi.") == "I am Domovoi."


@pytest.mark.asyncio
async def test_it_does_not_word_the_double_check_search(monkeypatch) -> None:
    from domovoi.handlers import double_check as dc
    from domovoi.handlers import HANDLER_BY_NAME
    from domovoi.db import repositories
    from domovoi.models import Context

    class _Repo:
        def __init__(self, s):
            pass

        async def get_context(self, session_id):
            return {"recent_turns": [{"role": "user", "text": "is the pool open"},
                                     {"role": "assistant", "text": "model words"}]}

    monkeypatch.setattr(repositories, "SessionRepository", _Repo)
    handler = HANDLER_BY_NAME["double_check"]
    ctx = Context(room_id="kitchen", online=True, session_id="6f9619ff-8b86-4d01-b42d-00c04fc964ff")
    assert await handler._own_question(ctx, None) == "is the pool open"
    assert "self._own_question" in open(dc.__file__, encoding="utf-8").read()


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
