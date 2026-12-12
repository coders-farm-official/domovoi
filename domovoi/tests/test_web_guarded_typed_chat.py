"""Typed chat's planning in a real web process, import guard on.

2026-11-29: every away chat send failed on the owner's house. The web
process's import guard (web/backend/plugin_host.py
``install_import_guard``) refuses a ``domovoi.*`` module imported after
start, and typed chat's planning (``router.plan_route`` over the core's fast
paths) imported one lazily (fixed by #92). The in-process tests never saw
it: the core is loaded in the same process, so every module was already
imported. These tests start a FRESH interpreter that does what the web
does (import ``web.backend.main``, install the guard), then:

* plans representative typed messages exactly as the web's send does
  (``typed_chat.eligible``, ``lookup_answer.fast_path``,
  ``core_router.plan_route``, ``typed_chat.hands_to_router``) and runs the
  reply backstop (``typed_chat.backstop_reason``) on each: no exception;
* pushes away chat sends through ``web.backend.away_bridge.handle``
  against the test database, the chat model a fake on a free local port
  and the core unreachable: each send ends with a stored reply, the house
  commands with the honest fixed line and a model reply that pretends with
  the backstop's line.

Everything comes from the environment and ``tmp_path``. A subprocess that
can't start skips the test.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from domovoi.tests.auth_testkit import _db  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db

REPO = Path(__file__).resolve().parents[2]

#: Representative typed messages: weather, hello, timers, music, an
#: announcement in a room, "tell X", a message to a friend house, a joke, a
#: list item, a reminder, and the owner's away-chat sentences.
MESSAGES = [
    "Hey Domo! Whats weather like today?",
    "what's the weather",
    "hello?",
    "set a timer for 5 minutes",
    "cancel my timer",
    "play some jazz",
    "pause the music",
    "announce in the kitchen that dinner is ready",
    "In the office, tell Alex dinner is ready",
    "tell Sam I'm on my way",
    "tell everyone dinner's ready",
    "send a message to the lake house saying hi",
    "tell me a joke",
    "add milk to the shopping list",
    "remind me to call mom at 6pm",
    "can you announce that im omw home please?",
    "Nice! can you broadcast in the office that its working",
    "announce in office its working and online",
    "can you announce things?",
]

_PLAN = textwrap.dedent(
    """
    import json, sys, traceback
    sys.path.insert(0, sys.argv[1])
    messages = json.loads(sys.argv[2])

    import web.backend.main  # noqa: F401  (as the web process starts)
    from web.backend import plugin_host
    from web.backend.api import chat as chat_api

    plugin_host.install_import_guard()

    from domovoi import router as core_router
    from domovoi import typed_chat

    for q in messages:
        try:
            plan = None
            hands = None
            if typed_chat.eligible(q):
                chat_api.lookup_answer.fast_path(q)
                chat_api.lookup_answer.is_bare_followup(q)
                plan = core_router.plan_route(q)
                if plan is not None:
                    hands = typed_chat.hands_to_router(plan, q)
            typed_chat.backstop_reason("Office informed: the announcement system is online.", q)
            typed_chat.backstop_reason("Sure, here is a thought about that.", q)
            name = getattr(getattr(plan, "handler", None), "name", None)
            print(json.dumps({"q": q, "ok": True, "handler": name, "hands": hands}))
        except BaseException as e:
            print(json.dumps({"q": q, "ok": False, "error": f"{type(e).__name__}: {e}",
                              "trace": traceback.format_exc(limit=8)}))
    """
)

_SEND = textwrap.dedent(
    """
    import asyncio, json, sys, uuid
    sys.path.insert(0, sys.argv[1])
    phone = json.loads(sys.argv[2])
    texts = json.loads(sys.argv[3])

    import web.backend.main  # noqa: F401
    from web.backend import plugin_host

    plugin_host.install_import_guard()


    async def main():
        from web.backend import away_bridge
        from web.backend.api import chat as chat_api

        chat_api.schedule_title_job = lambda *a, **k: None
        for text in texts:
            req = {"op": "chat.send", "chat_id": None, "client_id": str(uuid.uuid4()), "text": text}
            out = []
            try:
                async for line in away_bridge.handle(phone["device_id"], phone["noise_hex"], req, ""):
                    out.append(json.loads(line))
                print(json.dumps({"text": text, "ok": True, "lines": out}))
            except BaseException as e:
                print(json.dumps({"text": text, "ok": False, "error": f"{type(e).__name__}: {e}"}))


    asyncio.run(main())
    """
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _env(**extra: str) -> dict[str, str]:
    """The parent's environment (its temp home, the test database), every
    service the web could reach pointed at a closed local port."""
    from domovoi.config import settings

    dead = f"http://127.0.0.1:{_free_port()}"
    env = dict(os.environ)
    env.update({
        "USE_STUBS": "true",
        "DATABASE_URL": settings.database_url,
        "DOMOVOI_URL": dead,
        "DOMOVOI_CORE_URL": dead,
        "WEB_URL": dead,
        "OLLAMA_URL": dead,
        "OLLAMA_BASE_URL": dead,
        "WHISPER_REMOTE_URL": dead,
        "PYTHONIOENCODING": "utf-8",
    })
    env.update(extra)
    return env


def _run(script: Path, *args: str, env: dict[str, str], timeout: float = 240.0) -> list[dict]:
    try:
        done = subprocess.run(
            [sys.executable, str(script), str(REPO), *args], env=env, cwd=str(script.parent),
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as e:
        pytest.skip(f"couldn't start a subprocess: {type(e).__name__}: {e}")
    out = [json.loads(x) for x in done.stdout.splitlines() if x.startswith("{")]
    if done.returncode != 0 and not out:
        pytest.fail(f"the guarded web process failed (exit {done.returncode}):\n{done.stderr[-4000:]}")
    return out


def test_typed_chat_planning_runs_under_the_web_import_guard(tmp_path) -> None:
    script = tmp_path / "plan_guarded.py"
    script.write_text(_PLAN, encoding="utf-8")
    out = _run(script, json.dumps(MESSAGES), env=_env(HOME=str(tmp_path), USERPROFILE=str(tmp_path)))
    assert [o["q"] for o in out] == MESSAGES
    failed = [o for o in out if not o["ok"]]
    assert failed == [], "\n\n".join(f"{o['q']!r}: {o['error']}\n{o['trace']}" for o in failed)
    by_q = {o["q"]: o for o in out}
    # The owner's announcements are the intercom's, in the web process too.
    for q in ("can you announce that im omw home please?",
              "Nice! can you broadcast in the office that its working",
              "announce in office its working and online"):
        assert by_q[q]["handler"] == "intercom" and by_q[q]["hands"] is True, by_q[q]


# ─── The away send, guarded, against the test database ───────────────────

#: What the fake chat model answers: a pretend announcement for one
#: message, a plain sentence for the rest.
PRETEND = "Office informed: the announcement system is online."
PLAIN = "Hello! How can I help?"


class _FakeOllama(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    models = [{"name": n, "model": n, "size": 1, "details": {"parameter_size": "3B"}}
              for n in ("llama3.2:3b", "qwen2.5:14b")]

    def log_message(self, *args) -> None:  # quiet
        return

    def _json(self, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/version"):
            self._json({"version": "0.12.0"})
        else:
            self._json({"models": self.models})

    def do_POST(self) -> None:  # noqa: N802
        size = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(size) or b"{}")
        if self.path.startswith("/api/show"):
            self._json({"capabilities": ["completion", "tools"], "details": {"parameter_size": "3B"},
                        "model_info": {"llama.context_length": 8192}})
            return
        if self.path.startswith("/api/generate"):
            self._json({"model": body.get("model"), "response": "A chat", "done": True})
            return
        users = [m for m in body.get("messages") or [] if m.get("role") == "user"]
        last = str(users[-1].get("content") if users else "")
        reply = PRETEND if "office" in last.lower() else PLAIN
        if body.get("stream") is False:
            self._json({"model": body.get("model"), "message": {"role": "assistant", "content": reply},
                        "done": True})
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        for word in reply.split(" "):
            chunk = {"model": body.get("model"), "message": {"role": "assistant", "content": word + " "},
                     "done": False}
            self.wfile.write((json.dumps(chunk) + "\n").encode())
        end = {"model": body.get("model"), "message": {"role": "assistant", "content": ""}, "done": True,
               "eval_count": 4, "prompt_eval_count": 10, "total_duration": 1000, "eval_duration": 500}
        self.wfile.write((json.dumps(end) + "\n").encode())


@pytest.fixture
def fake_model():
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllama)
    except OSError as e:
        pytest.skip(f"couldn't open a local port for the fake model: {e}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@requires_db
@pytest.mark.asyncio
async def test_an_away_send_runs_under_the_web_import_guard(away_db, fake_model, monkeypatch, tmp_path) -> None:  # noqa: F811
    from domovoi.friend_houses import service as svc
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests import away_kit
    from domovoi.tests.auth_testkit import web_client
    from web.backend.api import away as away_api

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    async with web_client() as c:
        base, _admin, _token = await away_kit.claimed(c)
        p = await away_kit.phone(c, base)
        await away_kit.enroll(c, p)
    phone = {"device_id": p["id"], "noise_hex": public_bytes(p["noise"]).hex()}

    texts = [
        "hello?",                                                   # the model's
        "how is the office today?",                                 # the model's: it pretends
        "Nice! can you broadcast in the office that its working",   # the house's (core down)
        "can you announce that im omw home please?",                # the house's (core down)
    ]
    script = tmp_path / "send_guarded.py"
    script.write_text(_SEND, encoding="utf-8")
    env = _env(HOME=str(tmp_path), USERPROFILE=str(tmp_path), OLLAMA_URL=fake_model,
               OLLAMA_BASE_URL=fake_model)
    out = _run(script, json.dumps(phone), json.dumps(texts), env=env)
    assert [o["text"] for o in out] == texts
    failed = [o for o in out if not o["ok"]]
    assert failed == [], failed

    from domovoi import typed_chat
    from web.backend.api import chat as chat_api

    def final(o: dict) -> dict:
        last = o["lines"][-1]
        assert last.get("end") is True, o["lines"]
        return last["b"]

    replies = {}
    for o in out:
        f = final(o)
        assert f.get("type") in ("done", "error"), f
        message = f.get("message") or {}
        replies[o["text"]] = message.get("content")
    assert (replies["hello?"] or "").strip() == PLAIN
    # The pretend announcement is replaced on the away path too.
    assert replies["how is the office today?"] == typed_chat.NO_CLAIM_TEXT
    # House commands with the core unreachable: the fixed line, never the model.
    for t in texts[2:]:
        assert replies[t] == chat_api.ROUTER_UNREACHABLE_TEXT, (t, replies[t])
