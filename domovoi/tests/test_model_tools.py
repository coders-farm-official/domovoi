"""What a language model may start (domovoi/model_tools.py): no model opens a
microphone, and one that isn't Ollama on this computer gets only the
low-risk tools. Also the direct phrases that start a drop-in, the line said
for looser words, and what the library and scans may be sent. DB-free."""

from __future__ import annotations

import pytest

import domovoi.router as router_mod
from domovoi import ai_features, config_env_writer, llm_endpoint, model_place, model_tools
from domovoi.clients import mpd, ollama
from domovoi.config import settings
from domovoi.handlers import HANDLER_BY_NAME, HANDLERS
from domovoi.mic_words import mic_hint
from domovoi.models import Context, Intent, Response
from domovoi.router import offered_tool_schemas, plan_route, route
from domovoi.tests.test_llm_endpoint import Fake, _call, resolving, use
from domovoi.tests.test_router import _FakeSessionRepo, _RecordingLogRepo

#: Words that reach the tool model: no fast path takes them.
LOOSE = "turn it up a bit"


@pytest.fixture(autouse=True)
def house(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", path)
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:9")
    monkeypatch.setattr(ollama, "_client", None)
    monkeypatch.setattr(mpd, "_room_ports", {"kitchen": 1, "living_room": 2, "nursery": 3, "office": 4})

    class _Repo(_RecordingLogRepo):
        pass

    _Repo.rows = []
    monkeypatch.setattr(router_mod, "SessionRepository", _FakeSessionRepo)
    monkeypatch.setattr(router_mod, "IntentLogRepository", _Repo)
    monkeypatch.setattr(router_mod, "ConversationLogRepository", _Repo)
    yield path
    ollama._unreachable_until.clear()


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


class _Model:
    """A tool model that returns one call whatever was said."""

    def __init__(self, handler: str, args: dict) -> None:
        self.call = {"handler": handler, "args": args}

    async def route(self, transcript, tool_schemas):
        return self.call

    async def qa(self, *a, **k):
        return "plain answer"

    async def qa_with_uncertainty(self, *a, **k):
        return ollama.QAWithUncertainty(answer="plain answer", needs_verification=False)

    def __getattr__(self, name):
        raise AttributeError(name)


def forbid(monkeypatch, name: str) -> list:
    ran: list = []

    async def run(*args, **kwargs):
        ran.append(args)
        return Response(text="ran")

    monkeypatch.setattr(HANDLER_BY_NAME[name], "execute_from_tool", run)
    return ran


async def say(text: str) -> Response:
    return await route(Intent(transcript=text, room_id="kitchen"), Context(room_id="kitchen", online=True), None)


def names(transcript: str = LOOSE) -> set[str]:
    return {s["name"] for s in offered_tool_schemas(transcript)}


# ─── This computer ────────────────────────────────────────────────────────


def test_which_addresses_are_this_computer(monkeypatch) -> None:
    for host in ("localhost", "127.0.0.1", "127.8.8.8", "::1", "0.0.0.0", "host.lima.internal",
                 "host.docker.internal", "a.localhost"):
        assert model_place.this_computer(host), host
    import socket

    assert model_place.this_computer(socket.gethostname())
    for host in ("192.0.2.7", "gpu.lan", "nas", "api.example.com"):
        assert not model_place.this_computer(host), host


def test_which_models_are_remote(monkeypatch) -> None:
    assert not model_place.is_remote("tool")
    for url in ("nas:11434", "192.0.2.7:11434", "gpubox.lan:11434"):  # no http://
        monkeypatch.setattr(settings, "ollama_url", url)
        assert model_place.is_remote("tool"), url
    for url in ("localhost:11434", "127.0.0.1:11434"):
        monkeypatch.setattr(settings, "ollama_url", url)
        assert not model_place.is_remote("tool") and model_place.library_ok("qa"), url
    monkeypatch.setattr(settings, "ollama_url", "http://192.0.2.7:11434")
    assert model_place.is_remote("tool")
    monkeypatch.setattr(settings, "ollama_url", "http://host.lima.internal:11434")
    assert not model_place.is_remote("tool")
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:cloud")
    assert model_place.is_remote("tool")
    monkeypatch.setattr(settings, "ollama_tool_model", "qwen3:4b")
    use("http://127.0.0.1:1234")  # another kind of server, even here
    assert model_place.is_remote("tool")


# ─── What is offered ──────────────────────────────────────────────────────


def test_no_model_is_offered_a_microphone_tool() -> None:
    everything = {h.name for h in HANDLERS if h.offers_tool(LOOSE)}
    assert {"dropin", "chat_mode"} <= everything
    assert names() == everything - {"dropin", "chat_mode"}
    # Local Ollama: every other tool as before, unchanged.
    for schema in offered_tool_schemas(LOOSE):
        assert schema is HANDLER_BY_NAME[schema["name"]].tool_schema


def test_a_remote_model_is_offered_only_the_short_list(monkeypatch) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.0.2.7:11434")
    offered = {s["name"]: s for s in offered_tool_schemas("add the news to my list and print it")}
    assert set(offered) <= set(model_tools.REMOTE_ALLOWED)
    assert {"timer", "reminder", "clock", "calculator", "lists", "music"} <= set(offered)
    props = offered["timer"]["parameters"]["properties"]
    assert props["action"]["enum"] == ["create", "status"] and "everywhere" not in props
    assert "enrich" not in offered["library"]["parameters"]["properties"]["action"]["enum"]
    # The real schema is untouched.
    assert "cancel" in HANDLER_BY_NAME["timer"].tool_schema["parameters"]["properties"]["action"]["enum"]


def test_plugin_tools_are_not_offered_to_a_remote_model(monkeypatch) -> None:
    timer = HANDLER_BY_NAME["timer"]
    monkeypatch.setattr(timer, "plugin_slug", "someone", raising=False)
    assert "timer" in names()  # local: a plugin's tool is offered as before
    monkeypatch.setattr(settings, "ollama_url", "http://192.0.2.7:11434")
    assert "timer" not in names()
    assert not model_tools.permitted(timer, {"action": "create"}, "kitchen", remote_model=True)


#: One call per category a remote model never starts.
NEVER_REMOTE = [
    ("dropin", {"action": "start", "room": "kitchen"}),
    ("chat_mode", {}),
    ("intercom", {"room": "everyone", "message": "open the door"}),
    ("memory", {"action": "add_memory", "body": "the code is 1234"}),
    ("memory", {"action": "forget_memory", "body": "dog"}),
    ("printing", {"action": "print", "document": "taxes"}),
    ("documents", {"action": "read", "document": "taxes"}),
    ("friend_houses", {}),
    ("guest_wifi", {"action": "show"}),
    ("wifi", {"action": "reassociate"}),
    ("voice", {"action": "switch", "voice": "x"}),
    ("support_session", {}),
    ("voice_notes", {"action": "add", "body": "x"}),
    ("spoken_audio", {"action": "subscribe", "query": "x"}),
    ("library", {"action": "enrich"}),
    ("timer", {"action": "cancel"}),
    ("timer", {"action": "create", "duration_sec": 60, "everywhere": True}),
    ("lists", {"action": "remove", "item": "milk"}),
    ("news", {"action": "subject", "subject": "x"}),
    ("music", {"action": "play", "lyrics": "x"}),
    ("music", {"action": "play", "title": "x", "room": "nursery"}),
    ("music", {"action": "rescan_library"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "args"), NEVER_REMOTE)
async def test_a_remote_model_cannot_start_it_even_if_it_was_offered(monkeypatch, handler, args) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")
    ran = forbid(monkeypatch, handler)
    # As if a bug had offered everything.
    monkeypatch.setattr(router_mod, "offered_tool_schemas", lambda t: [h.tool_schema for h in HANDLERS])
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Model(handler, args))
    reply = await say(LOOSE)
    assert ran == [] and reply.text == model_tools.REFUSED_LINE and reply.matched_handler is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler", "args"), [
    ("timer", {"action": "create", "duration_sec": 60}),
    ("reminder", {"action": "list"}),
    ("clock", {"kind": "time"}),
    ("calculator", {"action": "arithmetic", "expression": "2+2"}),
    ("lists", {"action": "add", "item": "milk"}),
    ("music", {"action": "volume_up"}),
    ("music", {"action": "pause", "room": "Kitchen"}),
    ("library", {"action": "count"}),
])
async def test_the_allowed_tools_still_work_for_a_remote_model(monkeypatch, handler, args) -> None:
    monkeypatch.setattr(settings, "ollama_url", "http://192.168.1.50:11434")
    ran = forbid(monkeypatch, handler)
    # Offered whatever the words cue: this is about the check before running.
    monkeypatch.setattr(router_mod, "offered_tool_schemas", lambda t: [HANDLER_BY_NAME[handler].tool_schema])
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Model(handler, args))
    reply = await say(LOOSE)
    assert len(ran) == 1 and reply.text == "ran"


@pytest.mark.asyncio
async def test_the_local_model_still_starts_an_announcement(monkeypatch) -> None:
    ran = forbid(monkeypatch, "intercom")
    monkeypatch.setattr(router_mod, "get_ollama_client",
                        lambda: _Model("intercom", {"room": "everyone", "message": "dinner"}))
    await say(LOOSE)
    assert len(ran) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", ["dropin", "chat_mode"])
async def test_the_local_model_cannot_open_a_microphone(monkeypatch, handler) -> None:
    ran = forbid(monkeypatch, handler)
    monkeypatch.setattr(router_mod, "offered_tool_schemas", lambda t: [h.tool_schema for h in HANDLERS])
    monkeypatch.setattr(router_mod, "get_ollama_client",
                        lambda: _Model(handler, {"action": "start", "room": "kitchen"}))
    reply = await say(LOOSE)
    assert ran == [] and reply.text == "plain answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["another server", "local ollama"])
async def test_the_reviewers_case_opens_nothing(fake, monkeypatch, where) -> None:
    """A model server that answers "turn it up a bit" with a drop-in."""
    monkeypatch.setattr(settings, "use_stubs", False)
    ran = forbid(monkeypatch, "dropin")
    fake.reply = _call(name="dropin", args='{"action": "start", "room": "kitchen"}')
    if where == "another server":
        use(fake.url)
        client = ollama.get_ollama_client()
        assert await client.route(LOOSE, offered_tool_schemas(LOOSE)) is None
        monkeypatch.setattr(router_mod, "get_ollama_client", lambda: client)
    else:
        monkeypatch.setattr(router_mod, "get_ollama_client",
                            lambda: _Model("dropin", {"action": "start", "room": "kitchen"}))
    reply = await say(LOOSE)
    assert ran == [] and reply.dropin_action is None and reply.matched_handler != "dropin"


@pytest.mark.asyncio
async def test_chat_voice_mode_cannot_run_what_its_model_may_not(monkeypatch) -> None:
    from domovoi import letta_tools

    ran = forbid(monkeypatch, "dropin")
    monkeypatch.setattr(HANDLER_BY_NAME["dropin"], "chat_exposed", True, raising=False)
    said = await letta_tools.dispatch_tool("dropin", {"action": "start", "room": "kitchen"})
    assert ran == [] and "can't" in said


# ─── The words that start a drop-in ───────────────────────────────────────


@pytest.mark.parametrize("said", [
    "drop in on the kitchen", "Drop in the kitchen.", "drop in kitchen", "call the kitchen",
    "i want to drop in on the kitchen", "do a drop in on the kitchen", "start a drop in with the kitchen",
    "open a drop in to the kitchen", "connect to the kitchen", "connect me to the kitchen",
    "patch me through to the kitchen", "put me through to the kitchen", "listen in on the nursery",
    "can you listen in on the nursery", "talk to the living room", "speak to the office",
    "intercom the kitchen", "open the mic in the kitchen", "hang up", "disconnect the call",
])
def test_direct_phrases(said) -> None:
    plan = plan_route(said)
    assert plan is not None and plan.handler.name == "dropin", said


@pytest.mark.parametrize("said", [
    "talk to me", "talk to you later", "connect to the wifi", "listen to the beatles",
    "talk to grandma", "speak to everyone", "what is a drop in", LOOSE,
])
def test_what_is_not_a_drop_in(said) -> None:
    plan = plan_route(said)
    assert plan is None or plan.handler.name != "dropin", said


@pytest.mark.asyncio
@pytest.mark.parametrize("ai", [True, False])
async def test_drop_in_works_with_ai_on_and_off(ai, monkeypatch) -> None:
    class _NoModel:
        def __getattr__(self, name):
            raise AssertionError("asked a model")

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _NoModel())
    with ai_features.override(ai):
        reply = await say("drop in on the kitchen")
    assert reply.matched_handler == "dropin" and reply.matched_path == "fast"


def test_chat_mode_by_more_words_only_while_it_is_on(monkeypatch) -> None:
    for said in ("let's chat", "chat with me", "talk to me", "i want to talk to you", "turn on chat mode"):
        assert plan_route(said).handler.name == "chat_mode", said


@pytest.mark.asyncio
async def test_more_chat_words_are_ordinary_talk_while_chat_is_off(monkeypatch) -> None:
    monkeypatch.setattr(settings, "chat_mode_enabled", False)
    handler = HANDLER_BY_NAME["chat_mode"]
    assert await handler._enter_more_from_match(None, Context(room_id="kitchen", online=True), None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "line"), [
    ("check in on the nursery", "To listen in or talk, say: drop in on the nursery."),
    ("get me the living room", "To listen in or talk, say: drop in on the living room."),
    ("listen in", "To drop in, say: drop in on the kitchen, using your room's name."),
])
@pytest.mark.parametrize("ai", [True, False])
async def test_looser_words_hear_what_to_say(said, line, ai, monkeypatch) -> None:
    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Model("dropin", {}))
    with ai_features.override(ai):
        assert (await say(said)).text == line


def test_no_hint_for_other_talk(monkeypatch) -> None:
    for said in ("check on the kitchen timer", "listen to jazz", "what is a drop in", LOOSE):
        assert mic_hint(said) is None, said
    monkeypatch.setattr(settings, "chat_mode_enabled", True)
    assert mic_hint("can you do conversation mode") is None
    assert mic_hint("start the chat mode please") == "To chat, say: let's have a chat."


# ─── The library and scans stay home ──────────────────────────────────────


@pytest.mark.parametrize(("url", "home"), [
    ("http://127.0.0.1:1234", True), ("http://gpu.lan", True),
    ("https://sneaky.lan", False), ("https://api.example.com", False),
])
def test_the_library_is_only_sent_home(monkeypatch, url, home) -> None:
    from domovoi.scan_reader import runner as scans

    resolving(monkeypatch, {"gpu.lan": ["192.168.1.4"], "sneaky.lan": ["93.184.216.34"],
                            "api.example.com": ["93.184.216.34"]})
    use(url, llm_openai_vision_model="see")
    assert model_place.library_ok("qa") is home
    assert scans.vision_allowed() is home


@pytest.mark.asyncio
async def test_a_video_summary_is_not_sent_away(monkeypatch) -> None:
    from domovoi.media_understanding import videos

    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    use("https://api.example.com")

    async def scan(item):
        return {"duration": 60.0}

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def execute(self, statement, params=None):
            rows = [{"start_s": 0.0, "end_s": 2.0, "text": "private words", "at_s": 0.0, "caption": ""}]

            class _R:
                def mappings(self):
                    return self

                def all(self):
                    return rows

            return _R()

    class _Brains:
        async def write(self, *a, **k):
            raise AssertionError("sent")

    class _Ctx:
        class runner:
            brains = _Brains()

    class _Item:
        id = 1
        rel_path = "birthday.mp4"

    monkeypatch.setattr(videos, "_scan", scan)
    monkeypatch.setattr(videos, "session_scope", lambda: _Session())
    with pytest.raises(videos.Skip) as skipped:
        await videos.VideoSummaryAnalyser().run(_Item(), _Ctx())
    assert skipped.value.code == videos.CODE_SUMMARY_NOT_LOCAL


@pytest.mark.asyncio
async def test_a_scan_is_not_summed_up_away(monkeypatch) -> None:
    from domovoi.scan_reader import says, store

    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    use("https://api.example.com")

    async def pages(read_id):
        return [{"page": 1, "method": "ocr", "text": "Pay the bill.", "confidence": 90}]

    monkeypatch.setattr(store, "pages", pages)
    monkeypatch.setattr(store, "page_text", lambda row: row["text"])
    out = await says.summary({"id": "1"})
    assert out["ai"] is False and out["notes"][-1]["code"] == "scan_summary_not_home"


@pytest.mark.asyncio
async def test_a_call_with_an_odd_action_is_dropped(monkeypatch) -> None:
    timer = HANDLER_BY_NAME["timer"]
    assert not model_tools.permitted(timer, {"action": {}}, "kitchen", remote_model=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "opens"), [("http://127.0.0.1:9", True), ("http://192.0.2.7:11434", False)])
async def test_only_the_local_model_reopens_the_mic_with_a_question(monkeypatch, url, opens) -> None:
    monkeypatch.setattr(settings, "ollama_url", url)

    class _Asks(_Model):
        async def route(self, transcript, tool_schemas):
            return None

        async def qa_with_uncertainty(self, *a, **k):
            return ollama.QAWithUncertainty(answer="What would you like to hear about?",
                                            needs_verification=False)

    monkeypatch.setattr(router_mod, "get_ollama_client", lambda: _Asks("", {}))
    assert (await say("i had a long day")).expect_followup is opens


# ─── Replies, the agreement, the key ──────────────────────────────────────


@pytest.mark.asyncio
async def test_a_spoken_answer_has_a_length(fake, monkeypatch) -> None:
    monkeypatch.setattr(settings, "use_stubs", False)
    use(fake.url)
    client = ollama.get_ollama_client()
    fake.reply = {"role": "assistant", "content": "A long story. " * 2000}
    fake.stream_parts = ["A long story. " * 100] * 10
    assert len((await client.qa_with_uncertainty("?")).answer) <= ollama.VOICE_REPLY_CHARS
    assert len("".join([d async for d in client.stream_qa("?")])) == ollama.VOICE_REPLY_CHARS


def test_what_an_admin_agrees_to() -> None:
    assert llm_endpoint.confirmations("http://127.0.0.1:1", llm_endpoint.COMPUTER) == []
    for where in (llm_endpoint.HOME, llm_endpoint.INTERNET):
        ask = llm_endpoint.confirmations("https://models.example.com", where)[0]
        assert ask["title"].endswith("?")
        for part in ("What leaves this computer", "Who gets it", "What it can do", "remembers",
                     "can't start calls"):
            assert part in ask["text"], (where, part)
    assert "not in your home" in ask["text"]


def test_back_to_ollama_drops_the_key(monkeypatch) -> None:
    use("http://127.0.0.1:1234", llm_api_key="sk-abc")
    changes, needed = llm_endpoint.plan_save({"kind": "ollama"})
    assert changes["llm_api_key"] == "" and needed == []
    changes, _ = llm_endpoint.plan_save({"url": "http://127.0.0.1:1234/other"})
    assert changes["llm_api_key"] == ""
    changes, _ = llm_endpoint.plan_save({"model": "small"})
    assert changes["llm_api_key"] == "sk-abc"


def test_an_internet_name_is_dialled_where_it_was_checked(monkeypatch) -> None:
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    origin = llm_endpoint.origin("https://api.example.com")
    assert llm_endpoint.check("https://api.example.com", internet_ok=origin).pin == "93.184.216.34"
