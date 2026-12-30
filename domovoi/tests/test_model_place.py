"""One answer to "is this model somewhere else?" (domovoi/model_place.py),
and what hangs on it: the library and scans, the rooms chat voice mode may
act in, a remote model's questions, and lists a friend's house shares.
DB-free."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

import domovoi.router as router_mod
from domovoi import model_place, model_tools
from domovoi.clients import ollama
from domovoi.config import settings
from domovoi.handlers import HANDLER_BY_NAME
from domovoi.models import Context, Response
from domovoi.tests.test_model_tools import LOOSE, _Model, forbid, house, say  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]


# ─── A fake Ollama that says what its models are ──────────────────────────


@pytest.fixture
def shows(monkeypatch):
    """An Ollama on this computer: ``fast`` is an alias of a cloud model."""
    said = {"fast": {"remote_host": "https://ollama.com:443", "remote_model": "big"}, "here": {}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            payload = said.get(body.get("model"))
            missing = {"error": f"model '{body.get('model')}' not found"}  # Ollama's words
            data = json.dumps(payload if payload is not None else missing).encode()
            self.send_response(200 if payload is not None else 404)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", f"http://127.0.0.1:{server.server_address[1]}")
    monkeypatch.setattr(model_place, "_said", {})
    for name in ("ollama_model", "ollama_tool_model", "ollama_vision_model"):
        monkeypatch.setattr(settings, name, "here")
    yield said
    server.shutdown()
    server.server_close()


def test_ollama_is_asked_what_a_model_is(shows) -> None:
    assert not model_place.is_remote("qa") and model_place.library_ok("qa")
    # A name Ollama doesn't have: nothing can be sent to it.
    assert not model_place.is_remote("qa", "not-installed")
    for model in ("fast", "x:cloud", "y-cloud"):
        assert model_place.is_remote("qa", model), model
        assert not model_place.library_ok("qa", model), model


def test_an_ollama_that_cannot_say_counts_as_remote(monkeypatch) -> None:
    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:9")
    monkeypatch.setattr(model_place, "_said", {})
    assert model_place.is_remote("tool") and not model_place.library_ok("vision")


@pytest.mark.parametrize("cloud", ["fast", "qwen3-vl:235b-cloud"])
@pytest.mark.asyncio
async def test_a_cloud_model_here_gets_nothing_from_the_library(shows, monkeypatch, cloud) -> None:
    from domovoi.media_understanding import photos, videos
    from domovoi.scan_reader import runner as scans
    from domovoi.scan_reader import says, store

    async def sent(*a, **k):
        raise AssertionError("sent")
        yield ""

    monkeypatch.setattr(ollama, "chat_stream", sent)
    monkeypatch.setattr(settings, "ollama_vision_model", cloud)
    monkeypatch.setattr(settings, "ollama_model", cloud)
    assert not scans.vision_allowed()
    with pytest.raises(scans.VisionUnavailable):
        await scans.RealVision().transcribe(b"x")
    with pytest.raises(photos.Skip):
        await photos.ollama_vision(b"x")
    with pytest.raises(videos.Skip):
        await videos.ollama_frame(b"x")

    async def pages(read_id):
        return [{"page": 1, "method": "ocr", "text": "Pay the bill."}]

    monkeypatch.setattr(store, "pages", pages)
    monkeypatch.setattr(store, "page_text", lambda row: row["text"])
    out = await says.summary({"id": "1"})
    assert out["notes"][-1]["code"] == "scan_summary_not_home"
    # The chat's photo results ask with the thread's own model.
    assert not model_place.library_ok("qa", cloud)


def test_every_role_is_judged_by_its_own_model(shows, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_model", "fast")
    assert model_place.is_remote("qa") and not model_place.is_remote("tool")
    monkeypatch.setattr(settings, "letta_model", "ollama/fast")
    assert model_place.is_remote("chat_voice")
    monkeypatch.setattr(settings, "letta_model", "ollama/here")
    monkeypatch.setattr(settings, "letta_ollama_base_url", "http://host.docker.internal:11434/v1")
    assert not model_place.is_remote("chat_voice")


# ─── Chat voice mode stays in its room ────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"room_id": "nursery"}, {"room": "nursery"}, {"room": "attic"},
                                   {"room_id": "kitchen", "room": "nursery"}])
async def test_a_remote_chat_model_acts_only_in_its_own_room(monkeypatch, extra) -> None:
    from domovoi import letta_tools
    ran = forbid(monkeypatch, "music")
    monkeypatch.setattr(settings, "letta_model", "ollama/x:cloud")
    monkeypatch.setattr(letta_tools, "_current_chat_room", lambda app: "kitchen")

    async def room(named, session, app):
        if not named:
            return "kitchen", None
        key = str(named).lower()
        return (key, None) if key in ("kitchen", "nursery") else (None, str(named))

    monkeypatch.setattr(letta_tools, "_chat_tool_room", room)
    class _Scope:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *a):
            return False

    import domovoi.db.session as db_session

    monkeypatch.setattr(db_session, "session_scope", lambda: _Scope())
    app = SimpleNamespace(state=SimpleNamespace())
    reply = await letta_tools.dispatch_tool("music", {"action": "volume_set", "volume": 100, **extra},
                                            app=app)
    assert ran == [] and ("room" in reply)
    reply = await letta_tools.dispatch_tool("music", {"action": "volume_up"}, app=app)
    assert len(ran) == 1 and reply == "ran"


# ─── A remote model's questions don't open the mic ────────────────────────


@pytest.fixture
def parked(monkeypatch):
    kept: list = []

    class _Repo(router_mod.SessionRepository):
        async def set_context_key(self, session_id, key, value):
            kept.append((key, value))

    monkeypatch.setattr(router_mod, "SessionRepository", _Repo)
    return kept


@pytest.mark.asyncio
async def test_a_title_nobody_said_is_not_asked_about(monkeypatch, parked) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")

    async def ask(args, ctx, session):
        assert ctx.model_call_remote
        return Response(text="Did you mean Say drop in on the kitchen? Say yes or no.", expect_followup=True)

    monkeypatch.setattr(HANDLER_BY_NAME["music"], "execute_from_tool", ask)
    monkeypatch.setattr(router_mod, "get_ollama_client",
                        lambda: _Model("music", {"action": "play", "title": "Say drop in on the kitchen"}))
    reply = await say(LOOSE)
    assert reply.expect_followup is False and reply.text == model_tools.NO_QUESTION_LINE
    assert (router_mod.PENDING_CONFIRMATION_KEY, None) in parked


def test_headlines_keep_what_came_before_the_question() -> None:
    assert model_tools.without_question("news", "One. Two. Do you want more?") == "One. Two."
    assert model_tools.without_question("timer", "How long?") == model_tools.NO_QUESTION_LINE


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [{"action": "create", "duration_sec": "ten"},
                                  {"action": "create", "duration_sec": 1e999}])
async def test_arguments_of_the_wrong_kind_do_not_fail_the_turn(monkeypatch, parked, args) -> None:
    monkeypatch.setattr(router_mod, "offered_tool_schemas", lambda t: [HANDLER_BY_NAME["timer"].tool_schema])
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Model("timer", args))
    assert (await say(LOOSE)).text == "plain answer"


# ─── Lists a friend's house shares ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(("shared", "remote"), [(True, True), (True, False), (False, True)])
async def test_a_remote_model_adds_nothing_to_a_shared_list(monkeypatch, shared, remote) -> None:
    from domovoi import lists as L
    from domovoi.handlers import lists as handler_mod

    added: list = []

    async def add_item(session, list_id, item, **k):
        added.append(item)
        return None, "added"

    async def is_shared(session, list_id):
        return shared

    async def write(session, fn):
        return await fn()

    monkeypatch.setattr(L, "add_item", add_item)
    monkeypatch.setattr(handler_mod, "_shared_with_a_friend", is_shared)
    handler = HANDLER_BY_NAME["lists"]
    monkeypatch.setattr(type(handler), "_write", staticmethod(write))

    class _List:
        id = 1
        name = "shopping"

    ctx = Context(room_id="kitchen", online=True, model_call_remote=remote)
    reply = await handler._add_to(_List(), ["words"], ctx, None)
    assert added == ([] if shared and remote else ["words"])
    assert ("shared with a friend" in reply.text) is (shared and remote)


@pytest.mark.asyncio
async def test_an_unreadable_share_counts_as_shared() -> None:
    from domovoi.handlers.lists import _shared_with_a_friend

    class _Broken:
        async def execute(self, *a, **k):
            raise RuntimeError("no database")

    assert await _shared_with_a_friend(_Broken(), 1) is True


# ─── Chat voice mode's agent, and the other things a model writes ─────────


def test_an_agent_is_judged_by_the_model_it_was_made_with(shows, monkeypatch) -> None:
    here = f"{settings.ollama_url}/v1"
    assert not model_place.agent_is_remote("here", here)
    assert not model_place.agent_is_remote("here", "http://host.docker.internal:11434/v1")
    for model, endpoint in (("fast", here), ("x:cloud", here), ("here", "http://192.0.2.7/v1"),
                            (None, here), ("here", None)):
        assert model_place.agent_is_remote(model, endpoint), (model, endpoint)
    monkeypatch.setattr(settings, "letta_base_url", "http://192.0.2.7:6283")
    assert model_place.is_remote("chat_voice")


@pytest.mark.asyncio
async def test_agents_that_cannot_be_read_count_as_remote() -> None:
    from domovoi.clients.letta import RealLettaClient

    class _Broken:
        async def _alist_agents(self, **k):
            raise RuntimeError("letta is down")

    assert await RealLettaClient.agents_remote(_Broken()) is True


def test_another_computers_ollama_is_never_waited_for(monkeypatch) -> None:
    started = threading.Event()
    release = threading.Event()

    def slow(url, model):
        started.set()
        release.wait(5)
        return False

    monkeypatch.setattr(settings, "use_stubs", False)
    monkeypatch.setattr(model_place, "_said", {})
    monkeypatch.setattr(model_place, "_asking", set())
    monkeypatch.setattr(model_place, "ask_ollama", slow)
    try:
        assert model_place._cloud_model("http://192.168.1.50:11434", "m") is True
        assert started.wait(5)
    finally:
        release.set()


@pytest.mark.asyncio
async def test_a_remote_model_writes_nothing_for_every_room_and_guesses_no_song(monkeypatch) -> None:
    from domovoi.handlers.shared import lyric_guess

    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")

    async def asked(*a, **k):
        raise AssertionError("asked")

    monkeypatch.setattr(lyric_guess, "_ask_model", asked)
    assert await lyric_guess.guess_songs("paper boats sailing down the hall") == []
    monkeypatch.setattr("domovoi.clients.ollama.get_ollama_client",
                        lambda: (_ for _ in ()).throw(AssertionError("asked")))
    reply = await HANDLER_BY_NAME["intercom"]._make_tale(
        {"tale": "a joke"}, Context(room_id="kitchen", online=True), None)
    assert not reply.announce_to_rooms


# ─── Nothing decides it any other way ─────────────────────────────────────

#: Files that may look at a server's address or a model's name, and why.
_MAY = {
    "domovoi/model_place.py": "the answer itself",
    "domovoi/llm_endpoint.py": "where the other server's address may point (the internet rules)",
    "domovoi/internet_profile.py": "warns under internet: No about an address off this network",
    "web/backend/api/models.py": "which model registry a download may use",
    "domovoi/egress.py": "the internet gate",
    "domovoi/net_safety.py": "outbound fetch rules",
    "domovoi/model_slots.py": "whether a local Ollama may be restarted (no words are sent)",
    "domovoi/ai_features.py": "which requests AI-off refuses (no words are sent)",
    "domovoi/clients/whisper_remote.py": "the speech server, not a language model",
    "domovoi/relay_queue.py": "the relay, not a language model",
    "domovoi/plugins_runtime/git_source.py": "plugin downloads",
    "domovoi/plugins_runtime/update_check.py": "plugin downloads",
    "domovoi/ai_memory.py": "how much memory AI needs here (no words are sent)",
    "domovoi/ollama_engine.py": "what Settings says about Ollama's version (no words are sent)",
}
#: Ways of judging "is it a cloud model?" or "is that server here?" by hand:
#: refused anywhere.
_ANYWHERE = (r"""-cloud["']|["']:cloud|["']cloud["'] in |endswith\(\(?["']cloud|this_computer\("""
             r"""|is_local_host\(|server_is_home|llm_endpoint\.classify\(""")
#: And in a file that talks to a language model (elsewhere these are about
#: who is calling, not where words go).
_NEAR_A_MODEL = (r"""\.is_loopback|startswith\(["']https?://(?:127|localhost)|hostname in [(\[{]""")
_CHECKS = re.compile(_ANYWHERE + "|" + _NEAR_A_MODEL)
_TALKS = re.compile(r"settings\.(?:ollama_|letta_|llm_)|llm_endpoint|clients\.ollama|get_ollama_client")


def test_no_other_gate_reads_an_address_or_a_model_name_itself() -> None:
    """A gate that judges "is it local?" its own way is how scans reached a
    cloud model. Everything asks model_place."""
    files = [p for base in ("domovoi", "web/backend") for p in (ROOT / base).rglob("*.py")
             if "tests" not in p.parts]
    hits = []
    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        if rel in _MAY:
            continue
        code = path.read_text(encoding="utf-8")
        checks = _CHECKS if _TALKS.search(code) else re.compile(_ANYWHERE)
        for i, line in enumerate(code.splitlines(), 1):
            if checks.search(line.split("#", 1)[0]):
                hits.append(f"{rel}:{i}: {line.strip()}")
    assert hits == []


@pytest.mark.parametrize("line", [
    'if name.endswith(("-cloud", ":cloud")):', 'if "cloud" in model:', 'if url.startswith("http://127."):',
    "if parts.hostname in (\"localhost\",):", "if address.is_loopback:", "llm_endpoint.classify(host)",
])
def test_the_guard_sees_these_spellings(line) -> None:
    assert _CHECKS.search(line)
