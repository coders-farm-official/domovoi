"""Another model server (domovoi/llm_endpoint.py, clients/openai_compat.py):
defaults unchanged, where the household's words and the API key may go, and
the OpenAI-compatible client against a fake server on loopback. DB-free."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import httpx
from httpx import ASGITransport, AsyncClient

from domovoi import model_place
from domovoi import ai_memory, config_env_writer, egress, llm_endpoint, model_slots, net_safety
from domovoi.clients import ollama, openai_compat
from domovoi.config import settings
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import COOKIE, bearer, install_fake_db

KEY = "sk-test-SECRET1234567890"
ADMIN = "admin-token"


# ─── A fake OpenAI-compatible server ──────────────────────────────────────


class Fake:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.mode = "ok"
        self.reply: dict = {"role": "assistant", "content": "Paris."}
        self.finish = "stop"
        self.stream_parts = ["Par", "is."]
        self.redirect_to = ""
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _send(self, status, body: bytes, headers=None):
                self.send_response(status)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                fake.requests.append({"path": self.path, "body": body,
                                      "auth": self.headers.get("Authorization"),
                                      "host": self.headers.get("Host")})
                if fake.mode == "401":
                    self._send(401, json.dumps({"error": {"message": f"bad key {KEY}"}}).encode())
                elif fake.mode == "500-echo":
                    self._send(500, f"boom {self.headers.get('Authorization')}".encode())
                elif fake.mode == "redirect":
                    self._send(307, b"", {"Location": fake.redirect_to + self.path})
                elif fake.mode == "huge":
                    self._send(200, b'{"data": "' + b"x" * (6 * 1024 * 1024) + b'"}')
                elif fake.mode == "slow":
                    time.sleep(2)
                    self._send(200, b"{}")
                elif fake.mode == "no-tools" and body and "tools" in body:
                    self._send(400, b'{"error": {"message": "tools are not supported"}}')
                elif self.path == "/v1/models":
                    self._send(200, json.dumps({"data": [{"id": "big"}, {"id": "small"},
                                                         {"id": "bad\nname"}]}).encode())
                elif body and body.get("stream"):
                    out = "".join(
                        "data: " + json.dumps({"choices": [{"delta": {"content": p}}]}) + "\n\n"
                        for p in fake.stream_parts
                    ) + 'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DONE]\n\n'
                    self._send(200, out.encode(), {"Content-Type": "text/event-stream"})
                else:
                    self._send(200, json.dumps({"choices": [
                        {"message": fake.reply, "finish_reason": fake.finish}]}).encode())

            do_GET = do_POST = _serve

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


@pytest.fixture(autouse=True)
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(config_env_writer, "_ENV_FILE", path)
    for key in llm_endpoint.FIELDS.values():
        monkeypatch.delenv(key, raising=False)
    for name in llm_endpoint.FIELDS:
        monkeypatch.setattr(settings, name, getattr(settings, name))
    monkeypatch.setattr(ollama, "_client", None)
    ollama._unreachable_until.clear()
    yield path
    ollama._unreachable_until.clear()


def use(url: str, **extra) -> None:
    config_env_writer.write_env_values({
        "llm_kind": "openai", "llm_openai_url": url, "llm_openai_model": "big", **extra,
    })
    if extra.get("llm_internet_ok"):
        # A save over the internet keeps the agreement for its models.
        model_place.remember_agreed(
            ["big", *(v for k, v in extra.items() if k.endswith("model") and v)], url=url)


def agreed_to(fake) -> None:
    """For a fake that answers every path the same broken way, the question
    of where the model runs included (held, test_model_consent.py): these
    tests are about what is sent."""
    model_place.remember_agreed(["big"], url=fake.url)


def resolving(monkeypatch, table: dict[str, list[str]]) -> None:
    import ipaddress

    def resolve(host):
        if host not in table:
            raise OSError("no such name")
        return [ipaddress.ip_address(a) for a in table[host]]

    monkeypatch.setattr(net_safety, "resolve_host", resolve)


# ─── Defaults ─────────────────────────────────────────────────────────────


def test_a_house_that_changed_nothing_keeps_ollama(monkeypatch) -> None:
    assert llm_endpoint.current().kind == "ollama" and not llm_endpoint.active()
    assert llm_endpoint.model("qa") == settings.ollama_model
    assert llm_endpoint.model("tool") == settings.ollama_tool_model
    assert llm_endpoint.model("vision") == settings.ollama_vision_model
    assert llm_endpoint.server_url() == settings.ollama_url
    monkeypatch.setattr(settings, "use_stubs", False)
    assert type(ollama.get_ollama_client()) is ollama.RealOllamaClient
    assert ollama.get_ollama_client() is ollama.get_ollama_client()


def test_switching_and_switching_back(monkeypatch) -> None:
    monkeypatch.setattr(settings, "use_stubs", False)
    before = ollama.get_ollama_client()
    use("http://127.0.0.1:9", llm_openai_tool_model="small")
    client = ollama.get_ollama_client()
    assert type(client) is ollama.RealOpenAIClient
    assert (client._qa_model, client._tool_model) == ("big", "small")
    assert llm_endpoint.model("vision") == ""
    assert not model_slots.ollama_is_local()
    config_env_writer.write_env_values({"llm_kind": "ollama"})
    after = ollama.get_ollama_client()
    assert type(after) is ollama.RealOllamaClient and after is not before
    assert after._qa_model == settings.ollama_model


# ─── Where it may send ────────────────────────────────────────────────────


@pytest.mark.parametrize("typed,kept", [
    ("192.168.1.20:8000", "http://192.168.1.20:8000"),
    ("https://API.example.com/v1/", "https://api.example.com"),
    ("http://nas.local/llm/v1", "http://nas.local/llm"),
    ("http://[fd00::5]:8000", "http://[fd00::5]:8000"),
])
def test_addresses_kept(typed, kept) -> None:
    assert llm_endpoint.normalize_url(typed) == kept


@pytest.mark.parametrize("typed", [
    "", "ftp://x", "http://user:pw@host", "http://host/?k=1", "http://host/#a",
    "http://ho st", "http://host\n.evil", "http://host:99999", "http://" + "a" * 600,
    "file:///etc/passwd", "http://fe80::1%eth0",
])
def test_addresses_refused(typed) -> None:
    with pytest.raises(llm_endpoint.Refused):
        llm_endpoint.normalize_url(typed)


def test_where_an_address_is(monkeypatch) -> None:
    resolving(monkeypatch, {
        "nas.lan": ["192.168.1.9"], "api.example.com": ["93.184.216.34"],
        "mixed": ["10.0.0.1", "93.184.216.34"], "localhost": ["::1", "127.0.0.1"],
    })
    assert llm_endpoint.classify("localhost")[0] == "computer"
    assert llm_endpoint.classify("nas.lan")[0] == "home"
    assert llm_endpoint.classify("100.90.1.2")[0] == "home"
    assert llm_endpoint.classify("api.example.com")[0] == "internet"
    assert llm_endpoint.classify("mixed")[0] == "internet"
    for bad in ("nowhere", "169.254.169.254"):
        with pytest.raises(llm_endpoint.Refused):
            llm_endpoint.classify(bad)


def test_with_internet_no_only_the_home_is_allowed(monkeypatch) -> None:
    resolving(monkeypatch, {
        "nas.lan": ["192.168.1.9"], "sneaky.lan": ["93.184.216.34"], "api.example.com": ["192.168.1.9"],
    })
    with egress.override_policy("never"):
        target = llm_endpoint.check("http://nas.lan:8000")
        assert (target.where, target.pin) == ("home", "192.168.1.9")
        # A public-style name is refused as written (no lookup), a
        # home-style name that answers with a public address after the
        # lookup, and a public address outright.
        for url in ("https://api.example.com", "https://sneaky.lan", "https://93.184.216.34"):
            with pytest.raises(llm_endpoint.Refused) as e:
                llm_endpoint.check(url)
            assert e.value.code == "internet-off"


def test_plain_http_to_the_internet_needs_this_address_confirmed(monkeypatch) -> None:
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"], "other.example.com": ["93.184.216.35"]})
    with pytest.raises(llm_endpoint.Refused) as e:
        llm_endpoint.check("http://api.example.com")
    assert e.value.code == "plain-http"
    ok = llm_endpoint.origin("http://api.example.com")
    assert llm_endpoint.check("http://api.example.com", plain_http_ok=ok, internet_ok=ok).pin == "93.184.216.34"
    with pytest.raises(llm_endpoint.Refused):
        llm_endpoint.check("http://other.example.com", plain_http_ok=ok, internet_ok=ok)
    secure = llm_endpoint.origin("https://api.example.com")
    assert llm_endpoint.check("https://api.example.com", internet_ok=secure).where == "internet"
    # A name that moved to the internet since it was saved isn't covered,
    # and the photo library never goes there.
    for kwargs, code in (({}, "leaves-house"), ({"internet_ok": secure, "home_only": True}, "home-only")):
        with pytest.raises(llm_endpoint.Refused) as e:
            llm_endpoint.check("https://api.example.com", **kwargs)
        assert e.value.code == code


@pytest.mark.parametrize("host", ["::ffff:169.254.169.254", "64:ff9b::a9fe:a9fe"])
def test_the_metadata_address_in_disguise(host) -> None:
    with pytest.raises(llm_endpoint.Refused):
        llm_endpoint.classify(host)


def test_a_hand_set_key_with_odd_characters_is_not_used(monkeypatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "abc\ndef")
    assert llm_endpoint.current().api_key == ""


@pytest.mark.asyncio
async def test_a_server_that_goes_silent_is_given_up_on(fake, monkeypatch) -> None:
    fake.mode = "slow"
    monkeypatch.setattr(openai_compat, "STREAM_IDLE_SEC", 0.3)
    use(fake.url)
    with pytest.raises(httpx.ReadTimeout):
        await ollama.chat_stream([], model="big").__anext__()


@pytest.mark.asyncio
async def test_an_endless_thinking_block_is_not_kept(fake, client) -> None:
    fake.stream_parts = ["<think>"] + ["x" * 500] * 40 + ["</think>", "done"]
    assert "".join([d async for d in client.stream_qa("?")]) == "done"


@pytest.mark.asyncio
async def test_a_strangers_model_list_request_reaches_no_server(fake, monkeypatch) -> None:
    from web.backend.api import chat

    use(fake.url, llm_api_key=KEY)
    assert (await chat.chat_models())["installed"] == []
    assert fake.requests == []


def test_the_saved_key_never_follows_to_another_server() -> None:
    saved = llm_endpoint.Endpoint(kind="openai", url="https://a.example.com", api_key=KEY, model="m")
    assert llm_endpoint.key_for("https://a.example.com", None, saved) == KEY
    for url in ("https://b.example.com", "http://a.example.com", "https://a.example.com:8443",
                "https://a.example.com/other"):
        assert llm_endpoint.key_for(url, None, saved) == ""
    assert KEY not in repr(saved)


# ─── The client, against the fake server ──────────────────────────────────

TOOLS = [{"name": "timer", "description": "set a timer",
          "parameters": {"type": "object", "properties": {"minutes": {"type": "integer"}}}}]


def _call(name="timer", args='{"minutes": 5}'):
    return {"role": "assistant", "content": None,
            "tool_calls": [{"id": "1", "type": "function", "function": {"name": name, "arguments": args}}]}


@pytest.fixture
def client(fake, monkeypatch):
    monkeypatch.setattr(settings, "use_stubs", False)
    use(fake.url, llm_api_key=KEY)
    return ollama.get_ollama_client()


@pytest.mark.asyncio
async def test_a_question_and_its_key(fake, client) -> None:
    fake.reply = {"role": "assistant", "content": "<think>hm</think>Paris."}
    assert await client.qa("capital of France?") == "Paris."
    sent = fake.requests[-1]
    assert sent["path"] == "/v1/chat/completions" and sent["auth"] == f"Bearer {KEY}"
    assert sent["body"]["model"] == "big" and sent["body"]["stream"] is False
    assert not {"keep_alive", "options", "think"} & set(sent["body"])


@pytest.mark.asyncio
async def test_streamed_answer_leaves_thinking_out(fake, client) -> None:
    fake.stream_parts = ["<thi", "nk>secret plan</th", "ink>", "Par", "is."]
    assert "".join([d async for d in client.stream_qa("?")]) == "Paris."
    stats: dict = {}
    fake.stream_parts = ["Hi"]
    got = [d async for d in ollama.chat_stream(
        [{"role": "user", "content": "look", "images": ["iVBORabc"]}], model="big",
        num_predict=7, temperature=0.0, stats=stats,
    )]
    assert got == ["Hi"] and stats["done_reason"] == "stop"
    body = fake.requests[-1]["body"]
    assert body["max_tokens"] == 7 and body["temperature"] == 0.0
    assert body["messages"][0]["content"][1]["image_url"]["url"] == "data:image/png;base64,iVBORabc"


@pytest.mark.asyncio
async def test_a_tool_call_is_mapped(fake, client) -> None:
    fake.reply = _call()
    assert await client.route("five minute timer", TOOLS) == {"handler": "timer", "args": {"minutes": 5}}
    body = fake.requests[-1]["body"]
    assert body["tools"][0]["function"]["name"] == "timer" and body["tool_choice"] == "auto"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,finish", [
    ({"role": "assistant", "content": '{"name": "timer", "arguments": {}}'}, "stop"),
    (_call(name="delete_everything"), "tool_calls"),
    (_call(args="{not json"), "tool_calls"),
    (_call(args="[5]"), "tool_calls"),
    (_call(), "length"),
    ({"role": "assistant", "tool_calls": ["nonsense"]}, "tool_calls"),
])
async def test_anything_short_of_a_whole_offered_call_is_no_action(fake, client, reply, finish) -> None:
    fake.reply, fake.finish = reply, finish
    assert await client.route("five minute timer", TOOLS) is None


@pytest.mark.asyncio
async def test_a_server_without_tools_is_no_action_and_still_answers(fake, client) -> None:
    fake.mode = "no-tools"
    assert await client.route("five minute timer", TOOLS) is None
    assert (await client.qa_with_uncertainty("capital?")).answer == "Paris."


@pytest.mark.asyncio
async def test_nothing_is_warmed_or_called_cold(fake, client) -> None:
    assert await client.warm_up(TOOLS) == [] and await client.preload(TOOLS) == []
    assert await client.cold_models("tool", "qa") == []
    assert await client.missing_models("qa") == []
    assert await ollama.ps() == []
    assert (await ollama.server_version())["version"] is None
    assert fake.requests == []
    assert [m["name"] for m in await ollama.list_models()] == ["big", "small"]


@pytest.mark.asyncio
async def test_a_redirect_is_not_followed(fake, client) -> None:
    agreed_to(fake)
    other = Fake()
    try:
        fake.mode, fake.redirect_to = "redirect", other.url
        with pytest.raises(openai_compat.OllamaChatError):
            await client.qa("?")
        assert await ollama.tags_or_none() is None
        assert other.requests == []
    finally:
        other.close()


@pytest.mark.asyncio
async def test_errors_and_logs_never_carry_the_key(fake, client, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    agreed_to(fake)
    said = []
    for mode in ("401", "500-echo"):
        fake.mode = mode
        for attempt in (client.qa("?"), ollama.chat_stream([], model="big").__anext__()):
            with pytest.raises(openai_compat.OllamaChatError) as e:
                await attempt
            said.append(str(e.value))
        said.append(json.dumps(await openai_compat.test_connection(llm_endpoint.current())))
        assert await client.route("x", TOOLS) is None
    assert "500" in " ".join(said)
    assert KEY not in " ".join(said) + caplog.text


@pytest.mark.asyncio
async def test_huge_and_slow_answers_are_bounded(fake, client, monkeypatch) -> None:
    agreed_to(fake)
    fake.mode = "huge"
    with pytest.raises(openai_compat.OllamaChatError, match="too long"):
        await client.qa("?")
    fake.mode = "slow"
    monkeypatch.setattr(settings, "ollama_timeout_sec", 0.3)
    started = time.monotonic()
    assert (await client.qa_with_uncertainty("?")).unreachable
    assert time.monotonic() - started < 1.5


@pytest.mark.asyncio
async def test_environment_proxies_are_not_used(fake, client, monkeypatch) -> None:
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    assert await client.qa("?") == "Paris."


@pytest.mark.asyncio
async def test_a_home_name_is_dialled_at_the_checked_address(fake, client, monkeypatch) -> None:
    port = fake.url.rsplit(":", 1)[1]
    resolving(monkeypatch, {"model.lan": ["127.0.0.1"]})
    use(f"http://model.lan:{port}")
    assert await client.qa("?") == "Paris."
    assert fake.requests[-1]["host"] == f"model.lan:{port}"


@pytest.mark.asyncio
async def test_a_refused_address_is_never_called(fake, client, monkeypatch) -> None:
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    use("http://api.example.com")
    with pytest.raises(openai_compat.Blocked):
        await client.qa("?")
    assert fake.requests == []


# ─── Other parts of the house ─────────────────────────────────────────────


def test_a_small_computer_may_use_a_server_elsewhere(monkeypatch) -> None:
    monkeypatch.setattr(ai_memory, "threshold", lambda: (16, 15000))
    monkeypatch.setattr(ai_memory, "computer_memory_mib", lambda: 4000)
    assert ai_memory.refusal("http://localhost:11434")
    use("http://192.168.1.20:8000")
    assert ai_memory.refusal("http://localhost:11434") is None


def test_pictures_stay_on_the_home_network(monkeypatch) -> None:
    from domovoi.media_understanding import photos

    resolving(monkeypatch, {"sneaky.lan": ["93.184.216.34"], "gpu.lan": ["192.168.1.4"]})
    use("http://gpu.lan", llm_openai_vision_model="see")
    assert photos.vision_model() == "see" and photos.vision_is_local()
    for url in ("https://sneaky.lan", "https://api.example.com"):
        use(url, llm_openai_vision_model="see")
        assert not photos.vision_is_local()


@pytest.mark.asyncio
async def test_a_lyric_guess_asks_the_chosen_server(fake, monkeypatch) -> None:
    from domovoi.handlers.shared import lyric_guess

    monkeypatch.setattr(settings, "use_stubs", False)
    use(fake.url)
    fake.stream_parts = ['{"songs": []}']
    assert await lyric_guess._ask_model("words") == '{"songs": []}'
    assert fake.requests[-1]["body"]["model"] == "big"


# ─── The admin routes ─────────────────────────────────────────────────────


def _http() -> AsyncClient:
    core_app.state.config_apply_lock = asyncio.Lock()
    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False),
                       base_url="http://test")


@pytest.mark.asyncio
async def test_only_an_admin_bearer_may_read_or_change_it(monkeypatch, env_file) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN}, device_token="house")
    body = {"kind": "openai", "url": "http://127.0.0.1:1", "model": "big"}
    async with _http() as c:
        for headers in ({}, {"X-Domovoi-Device-Token": "house"}):
            assert (await c.get("/v1/admin/llm-endpoint", headers=headers)).status_code == 401
            for path in ("/v1/admin/llm-endpoint", "/v1/admin/llm-endpoint/test"):
                assert (await c.post(path, json=body, headers=headers)).status_code == 401
        c.cookies.set(COOKIE, ADMIN)
        assert (await c.post("/v1/admin/llm-endpoint", json=body)).status_code == 403
    assert not env_file.exists()


@pytest.mark.asyncio
async def test_before_setup_nobody_changes_it(monkeypatch, env_file) -> None:
    install_fake_db(monkeypatch, admin=False)
    async with _http() as c:
        r = await c.post("/v1/admin/llm-endpoint", json={"kind": "openai"})
    assert r.status_code == 501 and not env_file.exists()


@pytest.mark.asyncio
async def test_test_then_save_then_read_back(fake, monkeypatch, env_file, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    monkeypatch.setattr("domovoi.reapply.run_for", lambda fields: [])
    texts = []
    async with _http() as c:
        h = bearer(ADMIN)
        r = await c.post("/v1/admin/llm-endpoint/test", json={"url": fake.url, "api_key": KEY}, headers=h)
        assert r.json()["ok"] and r.json()["models"] == ["big", "small"]
        assert not env_file.exists()  # a test saves nothing
        texts.append(r.text)
        r = await c.post("/v1/admin/llm-endpoint", headers=h,
                         json={"kind": "openai", "url": fake.url, "api_key": KEY, "model": "big"})
        assert r.json()["saved"] is True and r.json()["key_set"] is True
        texts.append(r.text)
        for path in ("/v1/admin/llm-endpoint", "/v1/admin/config"):
            texts.append((await c.get(path, headers=h)).text)
    assert llm_endpoint.current().api_key == KEY
    assert KEY not in "".join(texts) + caplog.text


@pytest.mark.asyncio
async def test_words_leaving_the_computer_are_agreed_to_first(monkeypatch, env_file) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    monkeypatch.setattr("domovoi.reapply.run_for", lambda fields: [])
    resolving(monkeypatch, {"api.example.com": ["93.184.216.34"]})
    body = {"kind": "openai", "url": "http://api.example.com", "api_key": KEY, "model": "big"}
    async with _http() as c:
        h = bearer(ADMIN)
        r = await c.post("/v1/admin/llm-endpoint", json=body, headers=h)
        codes = [w["code"] for w in r.json()["confirm"]]
        assert [code.split(":")[0] for code in codes] == ["leaves-house", "plain-http"]
        r = await c.post("/v1/admin/llm-endpoint", json={**body, "confirm": codes[:1]}, headers=h)
        assert r.json()["saved"] is False and not env_file.exists()
        # A yes given for another model doesn't carry over.
        r = await c.post("/v1/admin/llm-endpoint", json={**body, "model": "bigger", "confirm": codes}, headers=h)
        assert r.json()["saved"] is False and not env_file.exists()
        r = await c.post("/v1/admin/llm-endpoint", json={**body, "confirm": codes}, headers=h)
        assert r.json()["saved"] is True
        assert model_place.agreed("big", "http://api.example.com")
        assert llm_endpoint.current().plain_http_ok == "http://api.example.com:80"
        with egress.override_policy("never"):
            r = await c.post("/v1/admin/llm-endpoint", json={"model": "other"}, headers=h)
        assert r.status_code == 400 and "Internet access is turned off" in r.json()["detail"]
        r = await c.post("/v1/admin/llm-endpoint", json={"kind": "ollama"}, headers=h)
        assert r.json()["kind"] == "ollama"


@pytest.mark.asyncio
async def test_a_save_that_cannot_be_written_changes_nothing(monkeypatch) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})

    def full(changes):
        raise OSError("disk full")

    monkeypatch.setattr("domovoi.config_env_writer.write_env_values", full)
    async with _http() as c:
        r = await c.post("/v1/admin/llm-endpoint", headers=bearer(ADMIN),
                         json={"kind": "openai", "url": "http://127.0.0.1:1", "model": "big"})
    assert r.status_code == 500 and not llm_endpoint.active()


def test_the_general_settings_save_cannot_set_any_of_it() -> None:
    from domovoi.config_schema import FIELD_BY_NAME, is_secret_setting, is_write_only_setting

    assert not set(llm_endpoint.FIELDS) & set(FIELD_BY_NAME)
    assert is_secret_setting("llm_api_key") and is_write_only_setting("llm_api_key")


# ─── The dashboard process ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_models_page_with_another_server(fake, monkeypatch) -> None:
    from web.backend.api import models as models_api

    use(fake.url)
    listed = await models_api.get_installed()
    assert listed["kind"] == "openai" and [m["name"] for m in listed["installed"]] == ["big", "small"]
    for attempt in (models_api.start_pull(models_api.PullBody(model="x")),
                    models_api.delete_installed("x")):
        with pytest.raises(Exception) as e:
            await attempt
        assert e.value.status_code == 409

    async def config(path, **kw):
        return 200, {"fields": [{"name": "ollama_model", "value": "llama", "tier": "reapply"}]}

    sent = []

    async def post(path, body=None, **kw):
        sent.append((path, body))
        return 200, {}

    monkeypatch.setattr(models_api, "get_admin", config)
    monkeypatch.setattr(models_api, "post_admin", post)
    monkeypatch.setattr(models_api, "auth_forward_headers", lambda request: {})
    rows = {r["role"]: r for r in (await models_api.get_active(None))["roles"]}
    assert rows["qa"]["model"] == "big" and rows["qa"]["installed"] is True
    # A phone switching a model changes this server's choice, not Ollama's.
    out = await models_api.set_active(models_api.SetActiveBody(role="qa", model="small"), None)
    assert sent == [("/v1/admin/llm-endpoint", {"model": "small"})] and out["rejected"] == {}


@pytest.mark.asyncio
async def test_a_yes_from_a_card_counts_only_for_what_the_card_showed(monkeypatch, env_file) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})

    async def give(client, **changes):
        r = await client.post("/v1/admin/config", json={"changes": changes}, headers=bearer(ADMIN))
        assert r.status_code == 200, r.text
        return r.json()["rejected"]

    use("http://api.example.com")
    async with _http() as c:
        shown = (await c.get("/v1/admin/llm-endpoint", headers=bearer(ADMIN))).json()["internet_models"]
        key = next(m["ask"]["key"] for m in shown if "ask" in m)
        assert key == "big@http://api.example.com:80"
        # A page from before sends names only.
        r = await c.post("/v1/admin/config", json={"changes": {"model_agreement_give": ["big"]}},
                         headers=bearer(ADMIN))
        assert r.status_code == 409 and r.json()["detail"] == model_place.AGREEMENT_CHANGED_LINE
        use("http://other.example.com")
        assert "model_agreement" in await give(c, model_agreement_give_keys=[key])
        assert model_place.agreement_rows() == []
        use("http://api.example.com")
        assert await give(c, model_agreement_give_keys=[key]) == {}
    assert [row["key"] for row in model_place.agreement_rows()] == [key]


@pytest.mark.asyncio
async def test_a_settings_save_counts_a_yes_only_with_the_key_it_was_shown(monkeypatch, env_file) -> None:
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN})
    monkeypatch.setattr("domovoi.reapply.run_for", lambda fields: [])
    monkeypatch.setattr(settings, "ollama_model", settings.ollama_model)
    cloud = "gpt-oss:120b-cloud"

    async def save(client, keys=None, confirmed=True):
        changes = {"ollama_model": cloud, **({} if keys is None else {"model_agreement_keys": keys})}
        r = await client.post("/v1/admin/config", headers=bearer(ADMIN),
                              json={"changes": changes, "confirm_internet_model": confirmed})
        assert r.status_code == 200, r.text
        return r.json()

    async with _http() as c:
        key = (await save(c, confirmed=False))["confirm"][0]["key"]
        for keys in (None, [f"{cloud}@http://elsewhere:11434"]):
            assert "ollama_model" in (await save(c, keys))["rejected"]
        assert model_place.agreement_rows() == []
        assert "ollama_model" in (await save(c, [key]))["applied"]
    assert [row["key"] for row in model_place.agreement_rows()] == [key]


@pytest.mark.asyncio
async def test_the_web_model_switch_passes_the_shown_keys_on(monkeypatch) -> None:
    from web.backend.api import models

    sent: list[dict] = []

    async def post_admin(path, body, **_):
        sent.append(body)
        return 200, {}

    async def no_models():
        return []

    monkeypatch.setattr(models, "post_admin", post_admin)
    monkeypatch.setattr(models, "auth_forward_headers", lambda request: {})
    monkeypatch.setattr(models.ollama_client, "list_models", no_models)
    monkeypatch.setattr(models, "bridge_response", lambda status, payload: payload)
    body = models.SetActiveBody(role="qa", model="m", confirm_internet_model=True,
                                model_agreement_keys=["m@http://x:11434"])
    await models.set_active(body, None)
    assert sent[0]["changes"] == {"ollama_model": "m", "model_agreement_keys": ["m@http://x:11434"]}
