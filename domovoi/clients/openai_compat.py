"""A server that speaks the OpenAI API, behind the shape of
``ollama.AsyncClient.chat`` that :mod:`domovoi.clients.ollama` calls.

What maps:

* ``POST /v1/chat/completions`` for Ollama's ``/api/chat`` (plain and
  streamed), ``GET /v1/models`` for ``/api/tags``;
* ``temperature`` → ``temperature``, ``num_predict`` → ``max_tokens``,
  ``format`` → ``response_format``, ``images`` → ``image_url`` parts,
  ``tools`` as they are (arguments come back as a JSON string).

What has no equivalent, and is not sent: ``keep_alive``, ``num_ctx``,
``think`` (reasoning the server sends apart is ignored, a ``<think>`` block
in the text is cut out), pulling, deleting, loaded-model lists and the
server version.

Every request goes through :func:`domovoi.llm_endpoint.check` first. The API
key is a header to that address only: redirects are not followed, proxies
from the environment are not used, and error text never carries it. Every
answer is bounded in size and time.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable

import httpx

from domovoi import llm_endpoint

if TYPE_CHECKING:
    from domovoi.model_place import JudgedTarget

log = logging.getLogger(__name__)

CONNECT_TIMEOUT_SEC = 10.0
MAX_REPLY_BYTES = 4 * 1024 * 1024
MAX_STREAM_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_MODELS_BYTES = 2 * 1024 * 1024
MAX_MODELS = 1000
STREAM_TOTAL_SEC = 30 * 60.0
#: The longest silence a streamed reply may keep (a slow server reading a
#: long prompt counts).
STREAM_IDLE_SEC = 600.0
#: The longest reply kept, whole or streamed.
MAX_REPLY_CHARS = 200_000
_HOLD_CHARS = 2000
_DETAIL_CHARS = 300


class OllamaChatError(RuntimeError):
    """The model server (Ollama, or an OpenAI-compatible one) refused or
    broke off a reply. ``status`` is the HTTP status (404 for a model that
    isn't there), or None for an error sent inside an otherwise good stream;
    ``detail`` is the server's own words. Both are for the server log and
    for telling the cases apart, not for showing to a user."""

    def __init__(self, status: int | None, detail: str, *, ours: bool = False) -> None:
        self.status = status
        self.detail = detail
        # What is logged when the exception is: never the server's own words,
        # which may repeat what was asked. Our own lines are said.
        super().__init__(detail if ours else f"model server error {status} ({len(detail)} characters)")


class Blocked(httpx.ConnectError):
    """Domovoi didn't send: the address isn't allowed now
    (:class:`domovoi.llm_endpoint.Refused`). An ``httpx.ConnectError`` so
    every caller treats it as "the model server can't be reached"."""

    def __init__(self, refusal: llm_endpoint.Refused) -> None:
        super().__init__(str(refusal))
        self.code = refusal.code


def _scrub(text: str, key: str) -> str:
    if key:
        text = text.replace(key, "[key]")
    return text[:_DETAIL_CHARS]


def _detail(body: bytes, key: str) -> str:
    text = body.decode("utf-8", "replace").strip()
    try:
        payload = json.loads(text)
        err = payload.get("error", payload) if isinstance(payload, dict) else payload
        if isinstance(err, dict):
            err = err.get("message") or err.get("detail") or err
        text = str(err)
    except ValueError:
        pass
    return _scrub(text, key)


def _http_error(status: int, body: bytes, key: str) -> OllamaChatError:
    if status in (401, 403):
        # Some servers echo part of the key back; say our own words.
        return OllamaChatError(status, "the server refused the API key")
    if 300 <= status < 400:
        return OllamaChatError(status, "the server answered with a redirect, which is not followed")
    return OllamaChatError(status, _detail(body, key))


class _Call:
    """One checked request: the client, the address and the headers."""

    def __init__(
        self,
        endpoint: llm_endpoint.Endpoint,
        read_timeout: float,
        transport: httpx.AsyncBaseTransport | None,
        base: str | None = None,
    ) -> None:
        self.endpoint = endpoint
        #: The judged base for a request with content; a listing uses the
        #: saved address. Both are canonical already: nothing is rewritten.
        self.dial = base or endpoint.url
        self.read_timeout = read_timeout
        self.transport = transport

    async def __aenter__(self) -> "_Call":
        from domovoi import model_place

        model_place.refuse_ai_off()
        try:
            target = await asyncio.to_thread(
                llm_endpoint.check, self.dial, plain_http_ok=self.endpoint.plain_http_ok,
                internet_ok=self.endpoint.internet_ok, home_only=self.endpoint.home_only, canonical=True,
            )
        except llm_endpoint.Refused as e:
            raise Blocked(e) from None
        self.base = httpx.URL(target.url)
        self.headers = {"Accept-Encoding": "identity"}
        if self.endpoint.api_key:
            self.headers["Authorization"] = f"Bearer {self.endpoint.api_key}"
        self.extensions: dict[str, Any] = {}
        if target.pin:
            self.headers["Host"] = self.base.netloc.decode("ascii")
            self.extensions["sni_hostname"] = self.base.host
            self.base = self.base.copy_with(host=target.pin)
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=CONNECT_TIMEOUT_SEC, read=self.read_timeout, write=60.0, pool=CONNECT_TIMEOUT_SEC
            ),
            follow_redirects=False,
            trust_env=False,
            verify=_ca(),
            transport=self.transport,
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.client.aclose()

    def stream(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        from domovoi import model_place

        # Again at each send: AI may have been switched off since, during the
        # address lookup or between a refusal and its retry.
        model_place.refuse_ai_off()
        url = self.base.copy_with(path=self.base.path.rstrip("/") + path)
        return self.client.stream(
            method, url, json=body, headers=self.headers, extensions=self.extensions
        )


async def _raw(response: httpx.Response, limit: int, deadline: float) -> AsyncIterator[bytes]:
    encoding = (response.headers.get("content-encoding") or "identity").strip().lower()
    if encoding != "identity":
        # Asked for none: a compressed answer could unpack to any size.
        raise OllamaChatError(None, "the server sent a compressed answer", ours=True)
    total = 0
    async for piece in response.aiter_raw():
        total += len(piece)
        if total > limit or time.monotonic() > deadline:
            raise OllamaChatError(None, "the server's answer was too long", ours=True)
        yield piece


async def _read(response: httpx.Response, limit: int, deadline: float) -> bytes:
    return b"".join([piece async for piece in _raw(response, limit, deadline)])


async def _json(
    call: _Call, method: str, path: str, body: dict[str, Any] | None, *, limit: int, total: float
) -> Any:
    async def go() -> Any:
        deadline = time.monotonic() + total
        async with call.stream(method, path, body) as response:
            if response.status_code != 200:
                try:
                    content = await _read(response, 64 * 1024, deadline)
                except OllamaChatError:
                    content = b""
                raise _http_error(response.status_code, content, call.endpoint.api_key)
            content = await _read(response, limit, deadline)
        try:
            return json.loads(content)
        except (ValueError, RecursionError):
            raise OllamaChatError(None, "the server's answer isn't JSON", ours=True) from None

    try:
        return await asyncio.wait_for(go(), total)
    except asyncio.TimeoutError:
        raise httpx.ReadTimeout("the model server took too long to answer") from None


async def list_models(
    endpoint: llm_endpoint.Endpoint, timeout: float = 10.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The model names at ``GET /v1/models``. Raises on any failure."""
    async with _Call(endpoint, timeout, transport) as call:
        payload = await _json(call, "GET", "/v1/models", None, limit=MAX_MODELS_BYTES, total=timeout)
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise OllamaChatError(None, "the server's answer isn't a model list", ours=True)
    names = set()
    for row in rows[:MAX_MODELS]:
        name = row.get("id") if isinstance(row, dict) else None
        if isinstance(name, str):
            try:
                if llm_endpoint.check_model(name):
                    names.add(name.strip())
            except llm_endpoint.Refused:
                continue
    return sorted(names)


def _image_mime(data: str) -> str:
    for prefix, mime in (("iVBOR", "image/png"), ("R0lG", "image/gif"), ("UklGR", "image/webp")):
        if data.startswith(prefix):
            return mime
    return "image/jpeg"


def _messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        content = m.get("content") or ""
        images = m.get("images")
        if images:
            content = [{"type": "text", "text": content}] + [
                {"type": "image_url", "image_url": {"url": f"data:{_image_mime(str(i))};base64,{i}"}}
                for i in images
            ]
        out.append({"role": m.get("role"), "content": content})
    return out


def _body(
    model: str, messages: list[dict[str, Any]], *, stream: bool,
    tools: list[dict[str, Any]] | None = None, options: dict[str, Any] | None = None,
    format: Any = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"model": model, "messages": _messages(messages), "stream": stream}
    options = options or {}
    if options.get("temperature") is not None:
        body["temperature"] = options["temperature"]
    if options.get("num_predict"):
        body["max_tokens"] = options["num_predict"]
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if format is not None:
        body["response_format"] = {"type": "json_object"}
    return body


def _adjust(body: dict[str, Any], error: OllamaChatError) -> bool:
    """A server that refuses one optional field by name is asked again
    without it (or, for the length cap, under its newer name)."""
    if error.status != 400:
        return False
    text = error.detail.lower()
    if "response_format" in body and "response_format" in text:
        del body["response_format"]
    elif "max_tokens" in body and "max_tokens" in text:
        body["max_completion_tokens"] = body.pop("max_tokens")
    elif "temperature" in body and "temperature" in text:
        del body["temperature"]
    else:
        return False
    return True


def strip_thinking(text: str) -> str:
    """``text`` without a leading ``<think>…</think>`` block."""
    head = text.lstrip()
    if not head.startswith("<think>"):
        return text
    end = head.find("</think>")
    return "" if end < 0 else head[end + len("</think>"):].lstrip()


def _tool_calls(message: dict[str, Any], finish: Any) -> list[dict[str, Any]]:
    """The reply's tool calls in Ollama's shape. A call cut off by the length
    cap, or whose arguments aren't one JSON object, is no call at all: the
    router must never act on half of one."""
    if finish == "length":
        return []
    out = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") if isinstance(call, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            return []
        args = function.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except (ValueError, RecursionError):
                return []
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return []
        out.append({"function": {"name": function["name"], "arguments": args}})
    return out


def _ca() -> Any:
    from domovoi import model_place

    return model_place.ca()


def model_place_redirect_line() -> str:
    from domovoi import model_place

    return model_place.REDIRECT_LINE


def _endpoint_of(target: Any) -> llm_endpoint.Endpoint:
    """The server of a judged target. Anything else is refused: only the
    consent gate says where content goes (``model_place.judge``)."""
    from domovoi import model_place

    if not isinstance(target, model_place.JudgedTarget) or target.endpoint is None:
        raise TypeError("a model request takes a model_place.JudgedTarget")
    return target.endpoint


async def complete(
    target: "JudgedTarget", messages: list[dict[str, Any]], *,
    read_timeout: float, tools: list[dict[str, Any]] | None = None,
    options: dict[str, Any] | None = None, format: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """One whole reply, as ``{"message": {"content", "tool_calls"}}``."""
    endpoint, model = _endpoint_of(target), target.model
    body = _body(model, messages, stream=False, tools=tools, options=options, format=format)
    async with _Call(endpoint, read_timeout, transport, base=target.base) as call:
        for attempt in range(4):
            try:
                payload = await _json(
                    call, "POST", "/v1/chat/completions", body,
                    limit=MAX_REPLY_BYTES, total=read_timeout,
                )
                break
            except OllamaChatError as e:
                if attempt == 3 or not _adjust(body, e):
                    raise
    try:
        choice = payload["choices"][0]
        message = choice["message"]
        content = message.get("content") or ""
        if not isinstance(content, str):
            raise TypeError
        calls = _tool_calls(message, choice.get("finish_reason"))
    except (KeyError, IndexError, TypeError, AttributeError):
        raise OllamaChatError(None, "the server's answer isn't a chat reply", ours=True) from None
    return {"message": {"content": strip_thinking(content)[:MAX_REPLY_CHARS], "tool_calls": calls}}


async def stream(
    target: "JudgedTarget", messages: list[dict[str, Any]], *,
    read_timeout: float | None, options: dict[str, Any] | None = None, format: Any = None,
    stats: dict[str, Any] | None = None, transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[str]:
    """The reply's text as it is written (server-sent events)."""
    endpoint, model = _endpoint_of(target), target.model
    body = _body(model, messages, stream=True, options=options, format=format)
    deadline = time.monotonic() + STREAM_TOTAL_SEC
    async with _Call(endpoint, read_timeout or STREAM_IDLE_SEC, transport, base=target.base) as call:
        for attempt in range(4):
            async with call.stream("POST", "/v1/chat/completions", body) as response:
                if response.status_code != 200:
                    content = await _read(response, 64 * 1024, deadline)
                    error = _http_error(response.status_code, content, endpoint.api_key)
                    if attempt < 3 and _adjust(body, error):
                        continue
                    raise error
                async for delta in _deltas(response, deadline, endpoint.api_key, stats):
                    yield delta
                return


async def _deltas(
    response: httpx.Response, deadline: float, key: str, stats: dict[str, Any] | None
) -> AsyncIterator[str]:
    buffer = b""
    # Text held back while it may still be a leading <think> block.
    held: str | None = ""
    closing: dict[str, Any] = {}
    done = False
    sent = 0

    async for piece in _raw(response, MAX_STREAM_BYTES, deadline):
        buffer += piece
        *lines, buffer = buffer.split(b"\n")
        if len(buffer) > MAX_LINE_BYTES:
            raise OllamaChatError(None, "the server's answer was too long", ours=True)
        for line in lines:
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                done = True
                break
            try:
                chunk = json.loads(data)
                if chunk.get("error"):
                    raise OllamaChatError(None, _detail(data, key))
                usage = chunk.get("usage")
                if isinstance(usage, dict):
                    for ours, theirs in (("prompt_eval_count", "prompt_tokens"),
                                         ("eval_count", "completion_tokens")):
                        n = usage.get(theirs)
                        if isinstance(n, int) and 0 <= n < 2**31:
                            closing[ours] = n
                choice = (chunk.get("choices") or [{}])[0]
                if isinstance(choice.get("finish_reason"), str):
                    closing["done_reason"] = choice["finish_reason"][:40]
                delta = (choice.get("delta") or {}).get("content")
            except OllamaChatError:
                raise
            except (ValueError, AttributeError, IndexError, KeyError, TypeError, RecursionError):
                continue
            if not isinstance(delta, str) or not delta:
                continue
            sent += len(delta)
            if sent > MAX_REPLY_CHARS:
                raise OllamaChatError(None, "the server's answer was too long", ours=True)
            if held is None:
                yield delta
                continue
            held += delta
            # Only the end of a long held block can still close it, so the
            # rest isn't kept (nor rescanned for every piece).
            if len(held) > _HOLD_CHARS:
                if held.isspace():
                    held = ""
                elif held.lstrip().startswith("<think>") and "</think>" not in held:
                    held = "<think>" + held[-16:]
            head = held.lstrip()
            if "<think>".startswith(head) or (head.startswith("<think>") and "</think>" not in head):
                continue
            text, held = strip_thinking(held), None
            if text:
                yield text
        if done:
            break
    if held and not held.lstrip().startswith("<think>"):
        yield held
    if stats is not None:
        stats.update({k: v for k, v in closing.items() if v is not None})


class Adapter:
    """``ollama.AsyncClient.chat``'s shape over the functions above, for the
    voice client. ``keep_alive`` and ``think`` are accepted and dropped."""

    def __init__(
        self, read_timeout: Callable[[], float],
        transport: Callable[[], httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self._read_timeout = read_timeout
        self._transport = transport

    async def chat(
        self, model: str, messages: list[dict[str, Any]], stream: bool = False,
        tools: list[dict[str, Any]] | None = None, options: dict[str, Any] | None = None,
        format: Any = None, **_ignored: Any,
    ) -> Any:
        from domovoi import model_place

        target = await model_place.judge(model, endpoint=llm_endpoint.current())
        timeout = self._read_timeout()
        transport = self._transport() if self._transport else None
        if not stream:
            return await complete(
                target, messages, read_timeout=timeout, tools=tools,
                options=options, format=format, transport=transport,
            )
        return _chunks(target, messages, timeout, options, format, transport)


async def _chunks(target, messages, timeout, options, format, transport):
    async for delta in stream(
        target, messages, read_timeout=timeout, options=options,
        format=format, transport=transport,
    ):
        yield {"message": {"content": delta}}


async def test_connection(endpoint: llm_endpoint.Endpoint) -> dict[str, Any]:
    """``{"ok", "models", "message"}`` for the admin's Test connection. The
    message never carries the key or the server's own words."""
    host = httpx.URL(endpoint.url).host
    try:
        models = await list_models(endpoint)
    except Blocked as e:
        return {"ok": False, "models": [], "message": str(e)}
    except OllamaChatError as e:
        if e.status in (401, 403):
            message = ("The server refused the API key." if endpoint.api_key
                       else "The server wants an API key.")
        elif e.status == 404:
            message = ("There is no model list at that address. Check the address, and that the "
                       "server speaks the OpenAI API.")
        elif e.status is not None and 300 <= e.status < 400:
            message = model_place_redirect_line()
        elif e.status is not None:
            message = f"The server answered with an error (status {e.status})."
        else:
            message = "The server's answer wasn't a model list. Check the address."
    except httpx.TimeoutException:
        message = f"{host} didn't answer in time."
    except httpx.HTTPError as e:
        if "certificate" in str(e).lower() or "ssl" in str(e).lower():
            message = f"The security certificate of {host} couldn't be checked."
        else:
            message = f"Couldn't connect to {host}. Check the address and that the server is running."
    except Exception as e:  # noqa: BLE001 — never a traceback with the request in it
        log.warning("model server test failed: %s", type(e).__name__)
        message = "The test failed."
    else:
        if models:
            return {"ok": True, "models": models, "message": f"Connected. {len(models)} models found."}
        message = "Connected, but the server lists no models."
    return {"ok": False, "models": [], "message": message}
