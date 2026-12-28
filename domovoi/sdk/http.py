"""HttpFactory — pre-branded outbound HTTP clients (design §4.10).

Every plugin's outbound requests carry the product UA (several upstream
services — MusicBrainz among them — require a descriptive UA), and the
factory is the single place a future outbound-proxy/timeout policy
lands.

The internet answer is enforced here (SDK 1.4): every client the factory
hands out runs :func:`domovoi.egress.async_request_hook` first, for every
request and every redirect hop, so under ``INTERNET_ACCESS=never`` a
plugin's request to a host that is not on this network raises
``egress.InternetTurnedOff`` before anything is sent. A plugin that builds
its own raw ``httpx`` client is outside this gate — its author's job
(docs/PLUGIN_DEVELOPMENT.md).

The household's AI switch is enforced here too (SDK 1.7): while AI
features are off (``domovoi/ai_features.py``) every request to this box's
Ollama (port 11434, or the configured ``OLLAMA_URL``), its read-only
listings included, raises ``ai_features.AITurnedOffConnectError`` before anything is
sent — denied by host and port, so the OpenAI-compatible ``/v1/...`` paths
are covered as well as the native ones — so a plugin's
summary or answer step fails cleanly, the way it fails when Ollama is
down. ``sdk.core_config.ai_features`` says which it is up front.

Voice goes first (S3-7): the house's Ollama answers one request at a time,
so a request that makes it generate (``/api/chat``, ``/api/generate`` and
the OpenAI-compatible completions) waits while a voice turn is under way,
and is stopped and sent again after the turn if one starts before Ollama
has answered (:func:`domovoi.voice_first.ahead_of_voice`). A streamed
answer is only ever stopped before its first byte. A plugin's own voice
handler, called inside the turn, is never held up.

Each such request also takes a slot in the core's model queue
(:mod:`domovoi.model_slots`): at background priority, or voice inside a
voice turn, from before it is sent until its body is closed.

Memory use (1.6.0, :mod:`domovoi.smart_memory`): an ``/api/chat``,
``/api/generate`` or OpenAI-compatible ``/v1/chat/completions`` request (the
last takes ``keep_alive`` as an Ollama extension) to one of the house's two
voice models on the house's Ollama has its ``keep_alive`` set to the value Memory use gives
that call (5 minutes for background work outside talking hours), whatever
the plugin sent: a plugin built before SDK 1.23, or one that read
``core_config.ollama_keep_alive`` once and kept it, still follows the
household's choice. It is set in the transport, as the bytes go out, so
the plugin never reads it back (not in its request hooks, not in
``response.request``): the value would tell when the household talks.
A plugin's explicit ``keep_alive: 0`` (unload now) is kept. Other models
(a plugin's own) are left alone. ``/v1/completions`` takes no keep-alive
(Ollama keeps a loaded model's previous timer, or OLLAMA_KEEP_ALIVE on a
fresh load), so once its answer has been read the SDK sends Ollama a
native touch: ``POST /api/generate {model, keep_alive}`` with no prompt,
which only sets the timer. Best effort, in the background, never under
stubs.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

USER_AGENT_TEMPLATE = (
    "domovoi/{version} (+https://github.com/coders-farm-official/domovoi)"
)


#: Paths on the house's Ollama that make it generate an answer.
GENERATING_PATHS = ("/api/chat", "/api/generate", "/v1/chat/completions", "/v1/completions")

_CLIENT_CLASS: Any = None


def ai_features_is_ollama(url: str) -> bool:
    from domovoi import ai_features

    return ai_features.is_ollama(url)


def generates(method: str, url: str) -> bool:
    """Whether a request makes the house's Ollama generate an answer."""
    from domovoi import ai_features

    if method.upper() != "POST" or not ai_features.is_ollama(url):
        return False
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    while "//" in path:
        path = path.replace("//", "/")
    return path.rstrip("/").endswith(GENERATING_PATHS)


#: The native paths whose JSON body carries ``keep_alive``.
_KEEP_ALIVE_PATHS = ("/api/chat", "/api/generate", "/v1/chat/completions")
#: The OpenAI-compatible path without a keep-alive: touched after it.
_TOUCH_PATHS = ("/v1/completions",)
_UNLOAD = (0, "0", "0s", "0m")


def _voice_call(request: Any, paths: tuple[str, ...]) -> tuple[dict[str, Any], str, Any] | None:
    """(body, role, policy value) for a voice-model request on ``paths`` to
    the house's Ollama, else None (another model or host, an unreadable
    body, a plugin's explicit unload, or nothing to send)."""
    import json

    try:
        path = urlsplit(str(request.url)).path
        while "//" in path:
            path = path.replace("//", "/")
        if not path.rstrip("/").endswith(paths) or not generates(request.method, str(request.url)):
            return None
        body = json.loads(request.content)
    except Exception:  # noqa: BLE001 - a streamed or non-JSON body
        return None
    if not isinstance(body, dict) or body.get("keep_alive") in _UNLOAD:
        return None
    from domovoi import model_slots, smart_memory

    role = smart_memory.voice_role(body.get("model"))
    if role is None:
        return None
    value = smart_memory.keep_alive(role, priority=model_slots.background_unless_tagged())
    if value is None:
        return None
    return body, role, value


def with_house_keep_alive(request: Any) -> Any:
    """``request`` with its JSON body's ``keep_alive`` set by Memory use when
    it asks one of the house's voice models on the house's Ollama to
    generate (:func:`generates`); otherwise ``request`` unchanged. Never
    raises: a body it can't read goes out as it was."""
    import json

    import httpx

    found = _voice_call(request, _KEEP_ALIVE_PATHS)
    if found is None:
        return request
    body, _role, value = found
    if body.get("keep_alive") == value:
        return request
    body["keep_alive"] = value
    content = json.dumps(body).encode("utf-8")
    headers = httpx.Headers(request.headers)
    headers["Content-Length"] = str(len(content))
    return httpx.Request(request.method, request.url, headers=headers, content=content,
                         extensions=request.extensions)


def _touch_url(url: str) -> str:
    """The same Ollama's native generate path, where :func:`_send_touch`
    sends its body of ``{model, keep_alive}`` (always with keep_alive)."""
    parts = urlsplit(url)
    cut = max(parts.path.rfind("/api/"), parts.path.rfind("/v1/"))
    prefix = parts.path[:cut] if cut >= 0 else ""
    return f"{parts.scheme}://{parts.netloc}{prefix}/api/generate"


async def _send_touch(model: str, keep_alive: Any, url: str) -> None:
    """``POST /api/generate {model, keep_alive}``, no prompt: Ollama only
    sets the model's timer (it loads it if it isn't loaded, which after an
    answer it is). Best effort: a failure is logged at debug level."""
    import logging

    import httpx

    try:
        from domovoi import ai_features, model_place

        if ai_features.turned_off():  # switched off since the answer began
            return
        async with httpx.AsyncClient(timeout=10.0, **model_place.route(url)) as c:
            await c.post(_touch_url(url), json={"model": model, "keep_alive": keep_alive})
    except Exception as e:  # noqa: BLE001 - the next call sets it anyway
        logging.getLogger(__name__).debug("keep-alive touch for %s failed: %s", model, type(e).__name__)


def schedule_touch(model: str, keep_alive: Any, url: str) -> Any:
    """Start :func:`_send_touch` in the background; never under stubs, and
    never blocking the plugin. Returns the task (None when none ran)."""
    import asyncio

    from domovoi.config import settings

    if settings.use_stubs:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    return loop.create_task(_send_touch(model, keep_alive, url), name="sdk-keep-alive-touch")


def _touch_stream_class() -> Any:
    import httpx

    class TouchAfter(httpx.AsyncByteStream):
        """A response body that, once closed (read to the end, or the
        reader stopped), schedules the keep-alive touch once."""

        def __init__(self, inner: Any, model: str, keep_alive: Any, url: str) -> None:
            self._inner, self._model, self._keep_alive, self._url = inner, model, keep_alive, url
            self._done = False

        async def __aiter__(self) -> Any:
            async for part in self._inner:
                yield part

        async def aclose(self) -> None:
            try:
                await self._inner.aclose()
            finally:
                if not self._done:
                    self._done = True
                    schedule_touch(self._model, self._keep_alive, self._url)

    return TouchAfter


def _TouchAfter(inner: Any, model: str, keep_alive: Any, url: str) -> Any:  # noqa: N802 - a class, built lazily
    global _TOUCH_CLASS
    if _TOUCH_CLASS is None:
        _TOUCH_CLASS = _touch_stream_class()
    return _TOUCH_CLASS(inner, model, keep_alive, url)


_TOUCH_CLASS: Any = None


def _keep_alive_transport_class() -> Any:
    import httpx

    class KeepAliveTransport(httpx.AsyncBaseTransport):
        """``inner``, with Memory use's keep-alive put into a voice-model
        request as it is sent (:func:`with_house_keep_alive`). The client
        sets ``response.request`` to its own request, so the plugin sees
        what it sent, never the value."""

        def __init__(self, inner: Any) -> None:
            self._inner = inner

        async def handle_async_request(self, request: Any) -> Any:
            touch = _voice_call(request, _TOUCH_PATHS)
            response = await self._inner.handle_async_request(with_house_keep_alive(request))
            if touch is None:
                return response
            # /v1/completions takes no keep-alive: once its answer has been
            # read (or the reader stopped), a native touch sets the timer.
            body, _role, value = touch
            return httpx.Response(
                status_code=response.status_code, headers=response.headers,
                stream=_TouchAfter(response.stream, str(body.get("model")), value, str(request.url)),
                extensions=response.extensions,
            )

        async def aclose(self) -> None:
            await self._inner.aclose()

    return KeepAliveTransport


def _client_class() -> Any:
    """``httpx.AsyncClient`` whose model requests let voice go first; built
    on first use (httpx is imported lazily)."""
    global _CLIENT_CLASS
    if _CLIENT_CLASS is None:

        keep_alive_transport = _keep_alive_transport_class()

        from domovoi import ai_features

        class VoiceFirstAsyncClient(ai_features.client_class()):
            def _transport_for_url(self, url: Any) -> Any:
                inner = super()._transport_for_url(url)
                if not ai_features_is_ollama(str(url)):
                    return inner
                return keep_alive_transport(inner)

            async def send(self, request: Any, **kwargs: Any) -> Any:
                if not generates(request.method, str(request.url)):
                    return await super().send(request, **kwargs)
                from domovoi import model_slots, voice_first

                send = super().send
                stream = bool(kwargs.pop("stream", False))

                async def held() -> Any:
                    # One slot in the core's model queue (background, or
                    # voice inside a turn) until the body is closed.
                    cm = model_slots.slot(model_slots.background_unless_tagged(), "a plugin's model request")
                    await cm.__aenter__()
                    try:
                        response = await send(request, stream=True, **kwargs)
                    except BaseException as e:
                        await cm.__aexit__(type(e), e, e.__traceback__)
                        raise
                    response.stream = model_slots._SlotStream(response.stream, cm)
                    if not stream:
                        try:
                            await response.aread()
                        finally:
                            await response.aclose()
                    return response

                return await voice_first.ahead_of_voice(held, label="a plugin's model request")

        _CLIENT_CLASS = VoiceFirstAsyncClient
    return _CLIENT_CLASS


class HttpFactory:
    def __init__(self, version: str = "1.0.0") -> None:
        self.user_agent = USER_AGENT_TEMPLATE.format(version=version)

    def client(self, **kwargs: Any):
        """A new ``httpx.AsyncClient`` with the product UA preset (caller
        headers are merged over it) and the internet-answer hook installed
        FIRST in ``event_hooks["request"]`` (the caller's own hooks run
        after it). httpx is imported lazily — it ships with plugin/web
        extras, not the minimal core install."""
        from domovoi import ai_features, egress

        headers = {"User-Agent": self.user_agent}
        headers.update(kwargs.pop("headers", None) or {})
        kwargs.setdefault("timeout", 15.0)
        return egress.async_client(
            client_class=_client_class(), headers=headers, **ai_features.with_request_hook(kwargs),
        )
