"""Ollama LLM client.

Real path: `ollama.AsyncClient` against a local Ollama server.
Stub path: deterministic echo / "no tool call" for tests.

Three entry points:
  - route(transcript, tool_schemas)  → tool-call dict or None (intent routing)
  - qa(transcript, system_prompt?)   → full text response
  - stream_qa(...)                    → async generator yielding token chunks
                                         (for sentence-level TTS streaming)

Every real chat call carries ``keep_alive``, set per call by "Memory use"
(domovoi/smart_memory.py: the household's talking hours in Smart,
``settings.ollama_keep_alive`` in Always ready) so Ollama keeps the models
loaded between the household's questions and frees them at other times —
see ``RealOllamaClient._chat`` for why that matters on a CPU host. Two more
knobs ride along only when set, per role: ``think`` (``ollama_tool_think``
for routing, ``ollama_qa_think`` for the QA-model calls) and
``options.num_ctx`` (``ollama_tool_num_ctx`` / ``ollama_num_ctx``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, AsyncIterator, Protocol

# Module level, not lazy: the web process (which streams the typed chat
# through chat_stream) refuses a NEW domovoi.* import after boot
# (web/backend/plugin_host.py), and this module is preloaded there.
from domovoi.ollama_address import dialled
from domovoi import model_place
from domovoi import ai_features, llm_activity, llm_endpoint, model_fit, model_slots, smart_memory
from domovoi.clients import openai_compat
from domovoi.clients.openai_compat import OllamaChatError
from domovoi.config import normalize_think_setting, settings
from domovoi.log_privacy import said

log = logging.getLogger(__name__)


# ─── Model-management HTTP helpers (list / pull / delete / ps) ─────────────
#
# These talk straight to Ollama's REST API over httpx rather than through
# the `ollama` python client, for three reasons:
#   1. They're needed by BOTH processes — the core (config apply,
#      hardware endpoint) AND the separate web backend (Models page) — and
#      httpx against ``settings.ollama_url`` works identically from either
#      without holding a client singleton.
#   2. ``pull`` is a long streamed transfer whose per-line {completed,total}
#      progress the ollama client doesn't surface as cleanly as the raw
#      newline-delimited JSON stream.
#   3. They must degrade gracefully when Ollama is down (local-first: the
#      installed/active views still render) — a bare httpx call with a
#      short timeout is the simplest thing that returns [] / raises clearly.
#
# All default to ``settings.ollama_url`` but accept an explicit base so a
# test can point them at a stub server.


def _ollama_base(base_url: str | None) -> str:
    # As the gate reads it (domovoi/ollama_address.py): judged = dialled.
    return dialled(base_url or settings.ollama_url)


# ── A dead Ollama fails fast (TURN-25) ──────────────────────────────────
# With the model server down, a voice turn used to take ~6 s to reach the
# outage line, past interim.INTERIM_AFTER_SEC — so the room said "One
# moment." first. Not one long timeout but several connection attempts in
# a row (the /api/ps warmth check for the tool model, the routing call,
# the check for the Q&A model, the answer and its retry), each costing
# what a refused connect costs on the host: nothing on Linux, ~2 s on
# Windows, where a refused SYN is retried before it is given up on.
#
# So: every Ollama request's CONNECT is bounded by its own short limit,
# separate from the read limit (a local or LAN server accepts in
# milliseconds; a long generation is the read side's business), and a
# connect that was refused is remembered for UNREACHABLE_HOLD_SEC — every
# request in that window fails at once with the same httpx.ConnectError,
# so one turn pays for one failed connect, not five.

#: Connect limit for every request to Ollama. Past the ~2 s Windows takes
#: to give up on a refused connect, so a refusal there surfaces as one
#: (httpx.ConnectError, which opens the fail-fast window below) rather
#: than as a timeout; on Linux a refusal is immediate. Short beside the
#: read limit: a reachable server accepts in milliseconds.
OLLAMA_CONNECT_TIMEOUT_SEC = 2.5
#: How long a refused connect stands for the next requests to the same
#: server. Short: one turn's calls, not the next turn's.
UNREACHABLE_HOLD_SEC = 3.0

_unreachable_until: dict[str, float] = {}


def _origin(url: Any) -> str:
    """``host:port`` of a URL (an httpx.URL or a string)."""
    import httpx

    u = url if isinstance(url, httpx.URL) else httpx.URL(str(url))
    port = u.port or (443 if u.scheme == "https" else 80)
    return f"{u.host}:{port}"


def note_unreachable(url: Any) -> None:
    import time

    _unreachable_until[_origin(url)] = time.monotonic() + UNREACHABLE_HOLD_SEC


def note_reachable(url: Any) -> None:
    _unreachable_until.pop(_origin(url), None)


def known_unreachable(url: Any = None) -> bool:
    """Whether a connect to this Ollama (default: the configured one)
    failed in the last UNREACHABLE_HOLD_SEC."""
    import time

    try:
        if url is None:
            url = llm_endpoint.current().url if llm_endpoint.active() else _ollama_base(url)
        until = _unreachable_until.get(_origin(url))
    except Exception:  # noqa: BLE001 — a malformed URL is not an outage
        return False
    return until is not None and time.monotonic() < until


def _is_connect_failure(exc: BaseException) -> bool:
    """A REFUSED connection (nothing listening): the only failure that
    opens the fail-fast window. A connect that timed out may be a slow
    accept on a loaded box, so it fails its own request and no other."""
    import httpx

    return isinstance(exc, httpx.ConnectError)


def _short_check_failed(url: Any, exc: BaseException, *, refusals: bool = True) -> None:
    """A short (2 s) check of Ollama (the /api/ps warmth check, the
    /api/version check) failed. A refusal opens the fail-fast window, and
    so does a CONNECT that timed out: a refused connect takes ~2 s to come
    back on Windows, so inside the check's own 2 s limit it reads as a
    timeout (TURN-25 cycle 2: the window stayed shut, the room said "One
    moment." and the turn took ~6 s). A read that timed out had a
    connection, and opens nothing. The window runs out after
    UNREACHABLE_HOLD_SEC (3 s); while it is open nothing tries the server.

    ``refusals=False`` for a check through the gated client (_reach_gate):
    the gate records a real refusal itself, and its own "refused moments
    ago" error must not hold the window open again."""
    import httpx

    if isinstance(exc, httpx.ConnectTimeout) or (refusals and _is_connect_failure(exc)):
        note_unreachable(url)


def _timeout(read: float | None, *, write: float = 10.0, pool: float = 5.0) -> Any:
    """httpx limits for an Ollama request: the short connect limit, then
    ``read`` between bytes."""
    import httpx

    return httpx.Timeout(connect=OLLAMA_CONNECT_TIMEOUT_SEC, read=read, write=write, pool=pool)


def _reach_gate(inner: Any) -> Any:
    """``inner`` (an httpx async transport; None: httpx's own) behind the
    fail-fast gate. Innermost, under the model slot and the counter."""
    import httpx

    if inner is None:
        inner = httpx.AsyncHTTPTransport()

    class _ReachGate(httpx.AsyncBaseTransport):
        def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
            self._inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            model_place.refuse_ai_off(request)
            if known_unreachable(request.url):
                raise httpx.ConnectError(
                    "ollama refused a connection moments ago; not retrying yet",
                    request=request,
                )
            # A name is dialled at its judged address; callers ask by name.
            urls = [request.url]
            if name := request.extensions.get("sni_hostname"):
                urls.append(request.url.copy_with(host=name))
            try:
                response = await self._inner.handle_async_request(request)
            except BaseException as e:
                if _is_connect_failure(e):
                    for url in urls:
                        note_unreachable(url)
                raise
            for url in urls:
                note_reachable(url)
            return response

        async def aclose(self) -> None:
            await self._inner.aclose()

    return _ReachGate(inner)


def _positive_int(value: Any) -> int | None:
    """``value`` as a positive int, else None. 0 (the setting default),
    negatives and junk all mean "not set"."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def _num_ctx_options(value: Any) -> dict[str, int]:
    """The ``options`` entry for an ``ollama_num_ctx`` / ``ollama_tool_num_ctx``
    value: ``{"num_ctx": n}`` when set, ``{}`` when not — and then the call
    goes out exactly as it did before the setting existed."""
    n = _positive_int(value)
    return {"num_ctx": n} if n is not None else {}


async def list_models(base_url: str | None = None, timeout: float = 5.0) -> list[dict[str, Any]]:
    """Installed-on-disk Ollama models via ``GET /api/tags``.

    Returns the raw ``models`` list (each: name, size, digest, details{...},
    modified_at). Empty list if Ollama is unreachable or the shape changed —
    the caller renders an empty "no models installed / Ollama offline" state
    rather than erroring.
    """
    return await tags_or_none(base_url, timeout) or []


async def tags_or_none(base_url: str | None = None, timeout: float = 5.0) -> list[dict[str, Any]] | None:
    """:func:`list_models`, but None when Ollama couldn't be asked — which,
    unlike an empty list, doesn't mean "nothing is installed". For a caller
    that refuses something because a model is missing (the text chat's
    vision check) and must not do so just because Ollama is down."""
    import httpx

    if ai_features.turned_off():
        return None
    if base_url is None and llm_endpoint.active():
        # Another server's list, in /api/tags' shape (no sizes or details).
        try:
            names = await openai_compat.list_models(llm_endpoint.current(), timeout=timeout)
        except Exception as e:  # noqa: BLE001 — as for Ollama: couldn't be asked
            log.warning("model server /v1/models failed: %s", type(e).__name__)
            return None
        return [{"name": n, "model": n} for n in names]
    url = f"{_ollama_base(base_url)}/api/tags"
    try:
        async with httpx.AsyncClient(timeout=timeout, **model_place.route(url)) as c:
            resp = await c.get(url)
            resp.raise_for_status()
            payload = resp.json()
    except Exception as e:
        log.warning("ollama /api/tags failed: %s", e)
        return None
    models = payload.get("models") if isinstance(payload, dict) else None
    return models if isinstance(models, list) else None


def model_installed(name: str | None, installed: Any) -> bool:
    """Is ``name`` among ``installed`` (model names, or ``/api/tags`` rows)?
    Compared the way Ollama names them: case aside, and a bare name means
    ``:latest`` ("llava" is "llava:latest"). An empty name is never
    installed."""
    if not (name or "").strip():
        return False
    keys = set()
    for m in installed or ():
        n = (m.get("name") or m.get("model")) if isinstance(m, dict) else m
        if n:
            keys.add(_model_key(str(n)))
    return _model_key(name) in keys


async def _ps_or_none(base_url: str | None, timeout: float) -> list[dict[str, Any]] | None:
    """``GET /api/ps``'s model list, or None when Ollama couldn't be asked —
    which, unlike an empty list, doesn't mean "nothing is loaded"."""
    import httpx

    if ai_features.turned_off():
        return None  # not asked, so not known
    if base_url is None and llm_endpoint.active():
        return []  # no such question there
    url = f"{_ollama_base(base_url)}/api/ps"
    if known_unreachable(url):
        # A connect failed moments ago (TURN-25): don't pay for another.
        log.debug("ollama /api/ps skipped: the server refused a connection moments ago")
        return None
    try:
        # The whole check stays inside its own `timeout` (the warmth check
        # must not hold up a turn for longer than it says). Where a refused
        # connect takes longer than that to come back (Windows, ~2 s), it
        # reads as a connect timeout here, which opens the fail-fast window
        # just as the refusal would (_short_check_failed).
        limits = httpx.Timeout(timeout, connect=min(timeout, OLLAMA_CONNECT_TIMEOUT_SEC))
        async with httpx.AsyncClient(timeout=limits, **model_place.route(url)) as c:
            resp = await c.get(url)
            resp.raise_for_status()
            payload = resp.json()
        note_reachable(url)
    except Exception as e:
        _short_check_failed(url, e)
        log.warning("ollama /api/ps failed: %s", e)
        return None
    models = payload.get("models") if isinstance(payload, dict) else None
    return models if isinstance(models, list) else []


async def ps(base_url: str | None = None, timeout: float = 2.0) -> list[dict[str, Any]]:
    """Currently-loaded (VRAM-resident) models via ``GET /api/ps``.

    Distinct from :func:`list_models` (on-disk). Empty list on any failure.
    """
    return await _ps_or_none(base_url, timeout) or []


#: The oldest Ollama Domovoi runs on: Qwen3-VL, every tier's vision model,
#: needs 0.12.7 (ollama.com/library/qwen3-vl, read 2026-10-28). The pinned
#: release (docs/LINUX_HOST.md) is newer; this matters for an Ollama the
#: household brings ("use my existing Ollama", OLLAMA_URL elsewhere).
#: provision.sh's OLLAMA_MIN_VERSION is the same value (a test holds them).
MIN_OLLAMA_VERSION = (0, 12, 7)


async def server_version(base_url: str | None = None, timeout: float = 2.0) -> dict[str, Any]:
    """What ``GET /api/version`` of the configured Ollama says, against
    :data:`MIN_OLLAMA_VERSION`: ``{"version": "0.34.4" | None, "ok": True |
    False | None, "min": "0.12.7"}``. ``ok`` is None when that can't be told:
    Ollama didn't answer, or answered with no usable version (``0.0.0``, a
    build from source). Never raises."""
    import httpx

    minimum = ".".join(map(str, MIN_OLLAMA_VERSION))
    text = None
    if ai_features.turned_off() or (base_url is None and llm_endpoint.active()):
        return {"version": None, "ok": None, "min": minimum}
    try:
        async with httpx.AsyncClient(timeout=timeout, **model_place.route(_ollama_base(base_url))) as c:
            resp = await c.get(f"{_ollama_base(base_url)}/api/version")
            resp.raise_for_status()
            payload = resp.json()
        raw = payload.get("version") if isinstance(payload, dict) else None
        text = raw.strip()[:40] if isinstance(raw, str) and raw.strip() else None
    except Exception as e:  # noqa: BLE001 — unknown, not a failure
        log.debug("ollama /api/version failed: %s", e)
    parsed = _parse_ollama_version(text)
    return {"version": text, "ok": None if parsed is None else parsed >= MIN_OLLAMA_VERSION, "min": minimum}


def _parse_ollama_version(text: Any) -> tuple[int, int, int] | None:
    """``"0.34.2"`` → ``(0, 34, 2)``; a pre-release suffix ("0.9.1-rc0") is
    ignored. None for anything else, and for ``0.0.0``, which is what a
    source build of Ollama reports: that says nothing about its features."""
    m = re.match(r"^\s*v?(\d+)\.(\d+)(?:\.(\d+))?", str(text or ""))
    if m is None:
        return None
    version = (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    return None if version == (0, 0, 0) else version


def _model_key(name: str | None) -> str:
    """A model name as Ollama reports it: lower case, ``:latest`` when no
    tag was given ("llama3.2" → "llama3.2:latest")."""
    n = (name or "").strip().lower()
    return n if ":" in n or not n else n + ":latest"


def _keep_alive_for_model(model: str, priority: str | None = None) -> str | int | float | None:
    """The ``keep_alive`` the voice pipeline sends for ``model``, for a
    caller outside the voice client — the dashboard's text chat — so a chat
    turn on the Q&A model follows "Memory use" (domovoi/smart_memory.py)
    rather than Ollama's 5-minute default (Ollama keeps a model for
    whatever its latest request asked). ``priority`` is the call's
    (a typed turn or background work). None for any other model, a vision
    model included: that one unloads on the Ollama server's own schedule
    instead of crowding the voice models out of memory."""
    return smart_memory.keep_alive_for_model(model, priority=priority)


async def delete_model(name: str, base_url: str | None = None, timeout: float = 30.0) -> None:
    """Delete an installed model via ``DELETE /api/delete``. Raises on failure
    so the caller can surface a toast — deletion is an explicit destructive
    action, not a best-effort read."""
    import httpx

    url = f"{_ollama_base(base_url)}/api/delete"
    async with httpx.AsyncClient(timeout=timeout, **model_place.route(url)) as c:
        # Ollama's delete takes the model name in the JSON body of a DELETE.
        resp = await c.request("DELETE", url, json={"model": name})
        resp.raise_for_status()


async def pull_model(
    name: str,
    base_url: str | None = None,
    connect_timeout: float = 10.0,
) -> AsyncIterator[dict[str, Any]]:
    """Stream ``POST /api/pull`` progress for ``name``.

    Yields each decoded JSON line Ollama emits:
      ``{"status": "pulling manifest"}``
      ``{"status": "downloading <digest>", "completed": 12345, "total": 99999}``
      ``{"status": "verifying sha256 digest"}``
      ``{"status": "success"}``

    The read side has NO overall timeout (a multi-GB pull legitimately takes
    minutes); only the initial connect is bounded. Raises on a transport
    error so the job is marked failed. The caller derives pct from
    completed/total and persists throttled progress.
    """
    import httpx

    url = f"{_ollama_base(base_url)}/api/pull"
    timeout = httpx.Timeout(connect=connect_timeout, read=None, write=30.0, pool=connect_timeout)
    async with httpx.AsyncClient(timeout=timeout, **model_place.route(url)) as c:
        async with c.stream("POST", url, json={"model": name, "stream": True}) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


async def chat_stream(
    messages: list[dict[str, Any]],
    model: str,
    connect_timeout: float = 10.0,
    stats: dict[str, Any] | None = None,
    *,
    think: bool | None = None,
    num_ctx: int | None = None,
    num_predict: int | None = None,
    temperature: float | None = None,
    format: dict[str, Any] | str | None = None,
    priority: str | None = None,
    home_only: bool = False,
) -> AsyncIterator[str]:
    """Stream one multi-turn chat completion via ``POST /api/chat``, yielding
    assistant-content deltas as they arrive.

    ``messages`` is the Ollama chat shape: ``[{"role": "user"|"assistant"|
    "system", "content": str, "images": [<base64>, ...]?}]`` — the optional
    ``images`` list is how vision models receive attachments. Used by the
    web text-chat surface (module-level like :func:`pull_model`; the voice
    pipeline's Protocol clients are untouched). No overall read timeout — a
    long completion on a big model is legitimate; only connect is bounded.
    Raises on transport errors (httpx's own) so the caller can surface the
    failure, and :class:`OllamaChatError` when Ollama answers with an error
    — a status of 400 or more, or an ``error`` line mid-stream.

    Pass a dict as ``stats`` to get Ollama's closing figures for the reply
    copied into it when the stream ends: ``done_reason``, the token counts
    ``prompt_eval_count`` / ``eval_count`` and the nanosecond durations
    ``total_duration`` / ``load_duration`` / ``prompt_eval_duration`` /
    ``eval_duration`` — whichever the server sent. Untouched on failure.

    ``think`` (None: not sent) goes out as Ollama's ``think`` flag. The
    chat sends ``False`` with pictures: several vision models reason
    before they answer unless told not to, and only the answer is
    streamed, so the reader would wait in silence (15-90 s on a CPU, or no
    answer at all within the reply's length). A server that refuses the
    flag (a 400 that names it) is asked once more without it. ``num_ctx``
    is this call's context window; unset or 0 uses ``ollama_num_ctx``.
    ``num_predict`` caps the reply's length in tokens (unset or 0: no cap);
    a reply stopped by it ends with ``done_reason`` ``"length"`` in
    ``stats``. ``temperature`` (None: the model's own) goes out as that
    option: 0 for a call that copies (a letter's transcription).
    ``format`` (None: not sent) is Ollama's structured output: ``"json"``
    or a JSON schema the reply must follow (the photo captions, 1.5.0).

    The stream holds one slot in the core's model queue from before it is
    sent until it ends (domovoi/model_slots.py): ``priority`` (``voice``,
    ``typed``, ``background``), else the caller's
    (:func:`domovoi.model_slots.current_priority`)."""
    import httpx

    refused = await asyncio.to_thread(model_place.offline_refusal, "qa", model)
    if refused is not None:
        raise OllamaChatError(None, refused, ours=True)
    if not (model or "").strip():
        raise OllamaChatError(404, "no model is chosen for this", ours=True)
    if llm_endpoint.active():
        # Another server: none of keep_alive, num_ctx, think or Ollama's
        # queue applies to it.
        options: dict[str, Any] = {}
        if _positive_int(num_predict) is not None:
            options["num_predict"] = _positive_int(num_predict)
        if temperature is not None:
            options["temperature"] = float(temperature)
        endpoint = llm_endpoint.current()
        if home_only:
            endpoint = replace(endpoint, home_only=True)
        target = await model_place.judge(model, endpoint=endpoint)
        async for delta in openai_compat.stream(
            target, messages, read_timeout=None, options=options,
            format=format, stats=stats,
        ):
            yield delta
        return

    # What is already known to be held doesn't wait in the queue for nothing;
    # the gate itself is asked after the wait, just before sending.
    model_place.held_already(model, dialled(settings.ollama_url))
    body: dict[str, Any] = {"model": model, "messages": messages, "stream": True}
    # The call's own context window (the chat's calls with pictures), else
    # the same one as the voice pipeline's QA calls; unset (0) sends
    # nothing, as before.
    options = _num_ctx_options(num_ctx) or _num_ctx_options(settings.ollama_num_ctx)
    cap = _positive_int(num_predict)
    if cap is not None:
        options = {**options, "num_predict": cap}
    if temperature is not None:
        options = {**options, "temperature": float(temperature)}
    if options:
        body["options"] = options
    if think is not None:
        body["think"] = think
    if format is not None:
        body["format"] = format
    # And the same keep_alive when this is one of the voice models.
    keep_alive = _keep_alive_for_model(model, priority)
    if keep_alive is not None:
        body["keep_alive"] = keep_alive
    timeout = httpx.Timeout(connect=connect_timeout, read=None, write=30.0, pool=connect_timeout)

    # A generation in flight for as long as this stream is open
    # (domovoi/llm_activity.py: on a Mac, speech is heard on the processor
    # meanwhile).
    async with (model_slots.slot(priority, f"chat {model}"), llm_activity.generating("chat_stream")):
        # Where it goes, and whether it may, in one answer from the gate, now:
        # an agreement withdrawn or AI turned off while it waited counts.
        target = await model_place.judge(model, base=dialled(settings.ollama_url))
        url = target.url("/api/chat")
        async with httpx.AsyncClient(timeout=timeout, **model_place.route(url)) as c:
            while True:
                async with c.stream("POST", url, json=body) as resp:
                    if 300 <= resp.status_code < 400:  # a redirect isn't followed
                        raise OllamaChatError(resp.status_code, model_place.REDIRECT_LINE, ours=True)
                    if resp.status_code >= 400:
                        # Ollama says what went wrong in the body ({"error": "model
                        # \"x\" not found, try pulling it first"}); raise_for_status
                        # would throw that away and keep only the status and the URL.
                        detail = _error_detail(await resp.aread())
                        if "think" in body and resp.status_code == 400 and "think" in detail.lower():
                            log.warning(
                                "ollama refused the think flag for %s (%s); asking again without it",
                                model, detail,
                            )
                            del body["think"]
                            continue
                        raise OllamaChatError(resp.status_code, detail)
                    async for line in resp.aiter_lines():
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if chunk.get("error"):
                            raise OllamaChatError(None, str(chunk["error"]))
                        delta = (chunk.get("message") or {}).get("content")
                        if delta:
                            yield delta
                        if chunk.get("done"):
                            if stats is not None:
                                stats.update({k: chunk[k] for k in _DONE_STATS if chunk.get(k) is not None})
                            return
                    return


def _error_detail(body: bytes) -> str:
    """The message of an Ollama error body, else the body itself (cut).
    Ollama sends ``{"error": "..."}``, or, for some refusals (an image
    handed to a text-only model), ``{"error": {"message": "...", ...}}``."""
    text = body.decode("utf-8", "replace").strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text[:500]
    err = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return str(err["message"])[:500]
    if err:
        return str(err)[:500]
    return text[:500]


# The closing figures of a streamed chat reply (see chat_stream's ``stats``).
_DONE_STATS = (
    "done_reason", "prompt_eval_count", "eval_count",
    "total_duration", "load_duration", "prompt_eval_duration", "eval_duration",
)


def pct_from_progress(chunk: dict[str, Any]) -> int | None:
    """Map one Ollama pull line to a 0-100 percentage, or None if the line
    carries no byte totals (manifest / verify phases). Clamped to [0,100]."""
    completed = chunk.get("completed")
    total = chunk.get("total")
    try:
        if completed is None or not total:
            return None
        pct = int(round(100.0 * float(completed) / float(total)))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return max(0, min(100, pct))


DEFAULT_SYSTEM_PROMPT = (
    "You are {bot}, a helpful voice assistant. Keep responses concise and "
    "conversational — this is a voice interaction, so avoid markdown, bullet "
    "lists, code blocks, and long structured responses. Speak naturally, in "
    "short sentences. Don't end with a filler question or an offer of more "
    "help (\"Anything else?\", \"Let me know if...\"): ask a question only "
    "when you need the person's answer."
)


# System prompt for the spoken Q&A fallthrough (``qa_with_uncertainty``).
# The reply is spoken exactly as the model wrote it — nothing downstream
# trims it — so this prompt is what keeps a voice answer short: the
# general prompt plus a sentence budget. Plain text on purpose: this
# answer used to be a field of a JSON object, and llama3.2:3b closes a
# JSON string early — after a question mark (the joke's setup without its
# punchline), at a contraction's apostrophe ("I don"), with a placeholder
# ("None") or with nothing at all. Measured 2026-09-28 on llama3.2:3b, 30
# seeds per case: 60/60 jokes with their punchline, explanations down
# from a median of 59 words to 43. Resist spelling out "a joke needs its
# punchline" here: the same measurement found that naming jokes makes the
# model reach for a long setup and stop after it, about one time in five.
#
# The last two sentences (2026-11-11) answer a live turn: after "use the
# voice of May" ("Okay, I'm May now." in the history), "add tarp the
# trailer to my to-do list" fell through to here and the model replied
# 'I've added "Tarp the trailer" to your to-do list ... say "May, what's
# my to-do list?"': it took the voice's name and claimed an action it
# has no tool for. Nothing that reaches this prompt can act — a command
# Domovoi CAN do is a handler's long before Q&A — so it says so. (When a
# lists feature lands, its commands route before here; the list below
# then only covers phrasings the router missed, where "can't yet" is
# still the honest answer.) Measured on llama3.2:3b, 30 seeds per case,
# before -> after: false "done" replies to add-to-list / shopping list /
# lights / order pizza / text mom / an odd reminder 124/180 -> 0/180;
# with the voice switch in the history (old and new wording) 44/60 -> 0/60;
# "what's your name?" after the OLD "Okay, I'm May now." said May 23/30 ->
# 0/30 (Domovoi 10/30 -> 30/30). About one action reply in twenty still
# offers something it can't do inside the refusal ("I can't add it, but I
# can remind you to"), down from most. Jokes 60/60 with their punchline,
# before and after; explanation median 51.5 -> 50 words; a capital-city
# question opened with "Can't do that yet, but ..." 4/30 (1/30 before),
# the answer still right. Rewordings tried (scoped "if asked to do one of
# those", no "You can only talk", "never say you did") were no better:
# the last one put "I can add milk and eggs to your shopping list" back.
#
# Since lists, reminders and timers exist, a request for one that lands
# here is a phrasing the router missed, so a flat "can't do that yet" is
# wrong there; for lights, orders and texts it is right. The reply is now
# one quoted line that is honest either way: "I can't do that yet, I don't
# think. Maybe try again." No suggested command (a "try saying ..." version
# made up commands for lights and texts, 33/90). Measured on llama3.2:3b,
# 30 seeds per case, 19 cases, previous wording -> this one: action
# requests (to-do, shopping, jot, eggs, two odd reminders, "buzz me in ten
# minutes", lights, pizza, text mom, the to-do line after either voice
# switch line) answered with the hedged line 6/360 -> 334/360, 279 of
# them word for word; false "done" replies 0/360 -> 0/360 read by hand
# (the scorer flagged one, "I'm not programmed to remind you"); offers of
# something it can't do inside the reply 18/360 -> 3/360; a command
# suggested for lights / pizza / text mom 0/90 -> 0/90, elsewhere 2/270 ->
# 2/270; median action reply 25.5 -> 11 words. Voice name 60/60 Domovoi
# both; jokes 60/60 with their punchline both; explanation median 50 ->
# 46.5 words; the capital-city question opened with "Can't" 4/30 -> 0/30.
# Weak spots: "give me a nudge about the dentist at three" gets the hedged
# line 13/30 (otherwise "don't forget your dentist appointment" or a plain
# "can't"), the lights 21/30 (otherwise a plain "I'm not able to control
# devices"). Measured and worse: "Maybe try saying it another way" (the
# model then adds ', like "..."' with a made-up command, 63/90 for
# lights / pizza / text); dropping the list of things
# it can't do ("you can only talk, so when asked to do something, say
# ...") brought false "I've added it" replies back, 52/360; "you can't do
# things yourself, like add to lists ..." brought suggestions back.
# The eval script is kept outside the repo (maintainers' test folder).
VOICE_QA_SYSTEM_PROMPT = (
    DEFAULT_SYSTEM_PROMPT + " Most replies should be one to three sentences."
    " You can only talk: you can't add to lists, set reminders, send "
    "messages, order things or control devices, so when asked to, say "
    "plainly \"I can't do that yet, I don't think. Maybe try again.\" "
    "Your name is always {bot}, whatever voice you speak in."
)


# "Tell me, how far away is Saturn from Earth?" opens like an order, and
# the prompt's "you can only talk ... when asked to, say I can't" made the
# QA model refuse it ("I can't do that. Maybe try a search engine?", live
# 2026-11-24) where the bare question is answered. A polite lead-in before
# a question is dropped from what the model reads; the question is kept
# whole. Only before a question word: "tell me a joke", "tell me about
# Mars" and "let me know when ..." stay as they are.
_QUESTION_LEAD_IN_RE = re.compile(
    r"^\s*(?:(?:so|okay|ok|hey|well|um|uh)\b[,.]?\s+)?"
    r"(?:(?:can|could|would|will) you\s+)?(?:please\s+)?"
    r"(?:tell me|do you know|i(?:'d| would) like to know|i want to know|i wonder|i was wondering)"
    r"\s*(?:,|:|\.\.\.)?\s+"
    r"(?P<q>(?:how|what|what's|whats|when|where|who|whom|whose|why|which|is|are|was|were|does|did|has)\b.*)\Z",
    re.IGNORECASE | re.DOTALL,
)


def plain_question(transcript: str) -> str:
    """``transcript`` without a polite lead-in before its question ("tell
    me, how far is Saturn?" → "how far is Saturn?"); else as it was."""
    m = _QUESTION_LEAD_IN_RE.match(transcript or "")
    if m is None:
        return transcript
    q = m.group("q").strip()
    return q[:1].upper() + q[1:]


def voice_qa_system_prompt(profile_prefix: str | None = None) -> str:
    """The spoken Q&A system prompt, with the speaker's profile blob (their
    memories, favorites, preferences) AFTER the fixed instructions. Ollama
    reuses a prompt's cached start up to the first token that differs, and
    the profile differs by speaker (or is absent): in front, a change of
    speaker re-read the instructions too; behind, they stay cached for
    everyone. That is all it saves: the conversation history still comes
    after the profile and is re-read on a change of speaker — measured
    2026-09-30 on llama3.2:3b, 76 of 263 prompt tokens kept against 21
    before, about 55 tokens (~0.2 s on a CPU host). Sending the profile as
    a second system message after the history would keep the history
    cached as well, but llama3.2's Ollama template renders every system
    message at the top (it has no place for one between turns), so it
    would land exactly where it is now."""
    prompt = VOICE_QA_SYSTEM_PROMPT.format(bot=settings.bot_name)
    if profile_prefix and profile_prefix.strip():
        prompt += "\n\n" + profile_prefix.strip()
    return prompt


# System prompt for the typed chat (web/backend/api/chat.py: the dashboard's
# and the app's chat threads, answered over :func:`chat_stream`). Until
# 2026-10-17 those calls sent no system message at all, so the models
# answered as themselves: the owner sent the vision model a picture of
# Domovoi's own promo image with "hey domo!" and qwen3-vl 2B replied "I see
# you're excited to meet Domovoi ... I'm not a voice assistant". Written
# chat, not speech: the reply is rendered as Markdown, so none of the voice
# prompt's "no markdown, short sentences" here. Memories: a typed
# "remember that …" / "forget that …" is done before the model is asked
# (web/backend/api/chat_memory.py), so a model reply that says it will
# remember or has forgotten something is never true; that sentence says
# so (2026-11-25). House actions: a typed command ("announce dinner is
# ready", "set a timer") is done by the house's router before the model is
# asked (chat.py, the router hop), and the model is only asked when nothing
# was done, so a reply that says it announced, set or played something, or
# will, is never true (1.5.0: "I'll let them know…" while nothing was
# announced). The last sentence says so, and gives it a true line to say
# instead; it names no feature, so the model never says it can't set
# timers or print.
CHAT_SYSTEM_PROMPT = (
    "You are {bot}, this household's own assistant. You run on the "
    "household's own server and talk with the people who live here: by "
    "voice around the house, and by text in the {bot} app and dashboard, "
    "where this chat is. When someone greets you or says your name{nick}, "
    "they are talking to you: greet them back and answer as {bot}, in the "
    "first person. You are {bot}, not the person writing to you, and never "
    "talk about {bot} as if it were someone else. Printing is handled by "
    "{bot} itself when someone asks (\"print this\"): never say you "
    "can't print. You can't save or delete memories yourself, so never say "
    "you'll remember something or that you've forgotten it: tell them to "
    "write \"remember that …\" or \"forget that …\" and {bot} will do it. "
    "If you were asked to do something in the house, it wasn't done: say so "
    "plainly and suggest saying it again or saying it in a room; never say "
    "you did it or will. Don't end with a filler question or an offer of "
    "more help (\"Anything else?\", \"Let me know if...\"): ask a question "
    "only when you need the person's answer."
)

# Added for a call that carries pictures (the vision model). The model has
# no instructions of its own about pictures (qwen3-vl's Modelfile has no
# SYSTEM; a model that has one keeps it, see :func:`chat_system_prompt`),
# so this keeps it doing what it was picked for — reading the picture —
# now that the system message also says who it is.
CHAT_PICTURES_PROMPT = (
    "Messages can include pictures. Look at each one closely and answer "
    "about what it actually shows: describe it when you are asked to or "
    "when the message asks nothing else, read out any text in it, and say "
    "plainly when something is unclear.{self_picture}"
)


def chat_system_prompt(
    profile_prefix: str | None = None,
    *,
    pictures: bool = False,
    model_system: str | None = None,
) -> str:
    """The typed chat's system message: who it is (:data:`CHAT_SYSTEM_PROMPT`),
    how to read pictures when the call carries any, the model's own
    Modelfile ``SYSTEM`` (``model_system``: a system message replaces it in
    Ollama, so it is carried over rather than lost), then the person's
    profile blob — last, as in :func:`voice_qa_system_prompt`, so the
    fixed part stays cached across people."""
    bot = settings.bot_name
    domovoi = bot.strip().lower() == "domovoi"
    prompt = CHAT_SYSTEM_PROMPT.format(bot=bot, nick=" (or calls you Domo)" if domovoi else "")
    if pictures:
        prompt += "\n\n" + CHAT_PICTURES_PROMPT.format(
            self_picture=(
                f" A picture that shows the name {bot}"
                + (" or its cat logo" if domovoi else "")
                + " is a picture of you: say so."
            ),
        )
    if model_system and model_system.strip():
        prompt += "\n\n" + model_system.strip()
    if profile_prefix and profile_prefix.strip():
        prompt += "\n\n" + profile_prefix.strip()
    return prompt


async def model_system_or_none(
    model: str, base_url: str | None = None, timeout: float = 5.0,
) -> str | None:
    """The model's own ``SYSTEM`` instructions (its Modelfile, via
    ``POST /api/show``), or None when it has none or Ollama couldn't be
    asked. A chat that sends its own system message carries these over:
    Ollama uses the message in place of the Modelfile's."""
    import httpx

    if not (model or "").strip() or ai_features.turned_off() or (base_url is None and llm_endpoint.active()):
        return None
    try:
        async with httpx.AsyncClient(timeout=timeout, **model_place.route(_ollama_base(base_url))) as c:
            resp = await c.post(f"{_ollama_base(base_url)}/api/show", json={"model": model})
            resp.raise_for_status()
            payload = resp.json()
    except Exception as e:  # noqa: BLE001 — the chat goes ahead without it
        log.warning("ollama /api/show failed for %s: %s", model, e)
        return None
    system = payload.get("system") if isinstance(payload, dict) else None
    return system if isinstance(system, str) and system.strip() else None


# System prompt for the tool-routing call (``RealOllamaClient.route``).
#
# The router runs at temperature 0 with every handler's schema on offer,
# and a small tool model on a CPU host will reach for the nearest tool
# before it will answer "no tool" — measured 2026-09-15 on qwen3:8b:
# "who wrote the odyssey" → calculator, "who painted the mona lisa" →
# double_check (the question was "verified" as a claim); on qwen2.5:14b
# the same questions go to news as a subject lookup. The knowledge-
# question paragraph exists to name that failure explicitly. Keep the
# action bias in the first paragraph: imperfect commands ("…play the
# new TI song") must still route. Verify edits with
# ``scripts/eval_routing.py`` before deploying — this prompt is only as
# good as the model reading it.
ROUTER_SYSTEM_PROMPT = (
    "You are an intent router for a voice assistant. The transcript "
    "is speech-to-text and may contain mis-heard or spurious words, "
    "especially at the start (a garbled wake word or noise) — focus "
    "on the actionable core of the utterance, not stray leading "
    "words. If the user clearly wants an action (play/find/add music, "
    "set a timer, control the home, etc.), pick the closest matching "
    "tool even when the phrasing is imperfect.\n"
    "General-knowledge questions are NOT actions and get NO tool call: "
    "'who wrote the odyssey', 'who painted the mona lisa', 'what is "
    "the capital of mongolia', 'why is the sky blue', 'when was the "
    "declaration signed' are answered by a separate model. Never use "
    "a tool to look up, compute, or verify the answer to a question: "
    "a question is not a claim, and a fact is not news. Verification "
    "is only an explicit request to check something the assistant "
    "already said ('are you sure', 'double check that', 'is it true "
    "that ...'); the calculator is only for numbers, quantities, "
    "units or dates to compute with. When no tool clearly fits, "
    "respond with plain text and no tool call."
)

# The routing call's length cap (``RealOllamaClient._route_options``). The
# longest tool call in the routing corpus is ~40 tokens (a reminder with
# its text and time); 256 leaves room for a long dictated argument. It is
# used only when the model is known not to reason first: a streamed call
# (Ollama 0.9.0+) that sent ``think=false``. Anywhere else a hybrid model
# such as qwen3 may reason before its call — the ``think`` flag latched off
# after a rejection, or a server too old to be sent it — and the reasoning
# counts against the cap: at 256, 4 of 6 LLM-routed commands (qwen3:8b,
# think left out, measured 2026-09-30) stopped mid-thought with no call and
# fell through to Q&A after 35-50 s. Those get the larger cap.
#
# With the stock tool list the router's prompt is ~3,340 tokens, so prompt
# + 256 fits a 4096-token context (a CPU host's Ollama default). Every
# plugin tool adds to the prompt: with the five sibling plugins that bring
# tools it is ~3,900, and prompt + cap no longer fits — raise
# ``ollama_tool_num_ctx`` (docs/CPU_HOST.md). The warm-up logs a warning
# when it sees that (``RealOllamaClient._check_router_context``).
ROUTER_NUM_PREDICT = 256
ROUTER_THINK_NUM_PREDICT = 1024
# The oldest Ollama the routing call is streamed on. 0.8.0 (May 2025) was
# the first to stream tool calls — sent parsed, their tokens held back from
# the text; 0.9.0 added the `think` flag, without which a hybrid model such
# as qwen3 reasons in the text before its call. Older servers get the plain
# request, capped.
ROUTER_STREAM_MIN_OLLAMA = (0, 9, 0)


def _field(obj: Any, name: str) -> Any:
    """``obj[name]`` for a dict, ``obj.name`` for ollama-python's typed
    objects; None when there is no such field."""
    if obj is None:
        return None
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def _message_of(response: Any) -> Any:
    return _field(response, "message")


def _first_tool_call(message: Any) -> dict[str, Any] | None:
    """``{"handler", "args"}`` for the first tool call in a reply message."""
    tool_calls = _field(message, "tool_calls")
    if not tool_calls:
        return None
    func = _field(tool_calls[0], "function")
    name = _field(func, "name")
    if not name:
        return None
    return {"handler": name, "args": _field(func, "arguments") or {}}


def _plain_text_started(content: str) -> bool:
    """Whether the router's streamed text so far means no tool call is
    coming: anything but whitespace or a ``<think>`` block. Only the
    streamed call asks, and only Ollama 0.9.0 or later gets one
    (``ROUTER_STREAM_MIN_OLLAMA``), whose parser holds a real tool call
    back from the text and sends it parsed. Text that merely looks like a
    call is not one — nothing reads a call out of the text — so it isn't
    waited out either: qwen3:8b wrote '{"name": "calculator", ...' as plain
    text for "can penguins fly?" and read to its end, the router took 6.6 s
    against ~0.9 s for other questions, for the same Q&A answer (measured
    2026-09-30)."""
    text = content.lstrip()
    if text.startswith("<think>") or "<think>".startswith(text):
        # Reasoning left in the text (a thinking model on a server that
        # doesn't separate it): judge what comes after it.
        end = text.find("</think>")
        if end < 0:
            return False
        text = text[end + len("</think>"):].lstrip()
    return bool(text)


async def _close_stream(stream: Any) -> None:
    """Close an ollama-python response stream early. Its HTTP response is
    opened inside the generator, so closing the generator closes the
    connection, and Ollama stops generating for a client that left."""
    close = getattr(stream, "aclose", None)
    if close is None:
        return
    try:
        await close()
    except Exception as e:  # noqa: BLE001 — the answer is already in hand
        log.debug("closing the router stream: %s", e)


# What ``qa_with_uncertainty`` hands the router: the spoken answer, plus
# ``needs_verification`` — whether the client has its own reason to think
# the answer should be checked against a web source. The real client
# always says False: the model's self-reported doubt flag it used to ask
# for fired on junk turns and refusals and almost never on a stale fact,
# so the router's offer now rests on the heuristic categorizer and on the
# answer's own words (``domovoi.uncertainty``). ``unreachable`` is True only
# when the Ollama calls themselves failed; an empty ``answer`` with
# ``unreachable`` False means the model answered and said nothing usable.
@dataclass
class QAWithUncertainty:
    answer: str
    needs_verification: bool
    candidate_claim: str = ""
    unreachable: bool = False


@dataclass
class SearchSubject:
    """What a volatile-question gate offer will name + search. The model
    is FORBIDDEN to answer — it only names the subject noun phrase (to
    splice into 'want me to check ___?') and a concise search query, so
    a stale fabricated fact can't leak into the spoken confirmation."""
    subject: str
    refined_query: str


# One candidate memory the implicit extractor returned. The worker
# filters on ``confidence`` against ``memory_extractor_min_confidence``
# and writes rows above the cut as ``status='pending'``.
@dataclass
class ExtractedMemory:
    fact: str
    confidence: float
    topic: str = ""


_EXTRACT_MEMORIES_SYSTEM_PROMPT = (
    "You read a transcript of a conversation between a user and a "
    "voice assistant and extract long-term-worthwhile facts about the "
    "USER (not the assistant). Output ONLY a JSON object of this "
    "exact shape, no preface or explanation:\n"
    '{{"memories": [{{"fact": "<one short factual statement>", '
    '"confidence": <0.0-1.0>, '
    '"topic": "<short tag like \\"food\\", \\"family\\", '
    '\\"work\\", or empty>"}}]}}\n'
    "\n"
    "Rules:\n"
    "- Only include facts that would still be useful WEEKS LATER: "
    "preferences, allergies, family/pet names, recurring routines, "
    "ongoing projects.\n"
    "- Do NOT include transient state (what's happening right now, "
    "today's weather, current emotion).\n"
    "- Do NOT include facts about the assistant or third parties.\n"
    "- Write each fact in the user's own words, first person, the way "
    "they would say it: \"My pets are Biscuit and Pepper\", \"I'm "
    "allergic to peanuts\". Never write \"the user\", \"they\" or "
    "\"their\" for the user.\n"
    "- Confidence: 1.0 = the user explicitly stated it; 0.7 = "
    "strongly implied across multiple turns; 0.5 = only mentioned "
    "once in passing.\n"
    "- If nothing is worth extracting, return {{\"memories\": []}}.\n"
)


_EXTRACT_SUBJECT_SYSTEM_PROMPT = (
    "The user asked a question whose answer changes over time, so it "
    "MUST be looked up online — you must NOT answer it. Identify only: "
    "(a) SUBJECT — a short noun phrase naming what to look up, phrased "
    "to slot into the sentence 'want me to check ___?' "
    "(e.g. 'the weather in Phoenix today', \"Apple's current stock "
    "price\", 'the Lakers score'); and (b) QUERY — a concise web search "
    "query. Output ONLY a JSON object of this exact shape, no preface:\n"
    '{"subject": "<noun phrase>", "query": "<search query>"}\n'
    "NEVER include an answer, guess, number, or fact in either field — "
    "naming the subject is allowed, stating its value is NOT."
)


# A reply that is only a placeholder, not an answer. These are what
# llama3.2:3b wrote into the old JSON "answer" field instead of a refusal
# ("I can't provide information on…" came back as "None"); free text makes
# them rare, and one is retried rather than spoken.
_PLACEHOLDER_ANSWER_RE = re.compile(
    r"^(?:none(?: found)?|null|n/?a|not applicable|unknown|no answer)[.!]?$",
    re.IGNORECASE,
)
# A reply that stops on a contraction's stem ("I don", "that doesn") with no
# closing punctuation was cut off mid-word; the live office log has "I don",
# "I couldn" and "I didn" from the old JSON contract. "can" and "won" are
# left out, and the match is case-sensitive ("Ask Don"): they are words in
# their own right.
_CUT_AT_CONTRACTION_RE = re.compile(
    r"\b(?:don|didn|doesn|couldn|wouldn|shouldn|isn|aren|wasn|weren|hasn|"
    r"haven|hadn|mustn|needn)$"
)
_SENTENCE_END = ".!?…"
_CLOSING_QUOTES = "\"'”’)»"


def _last_complete_sentences(text: str) -> str:
    """``text`` up to its last sentence-ending punctuation, or "" if it has
    none — what is left of a reply after its broken last words are dropped."""
    cut = max(text.rfind(ch) for ch in _SENTENCE_END)
    if cut < 0:
        return ""
    end = cut + 1
    while end < len(text) and text[end] in _CLOSING_QUOTES:
        end += 1
    return text[:end].strip()


def _is_timeout(exc: BaseException) -> bool:
    """A read/connect timeout from httpx (ollama-python lets them through
    unwrapped) or asyncio, as opposed to a refused connection or an error
    reply."""
    return isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower()


def _clean_spoken_answer(raw: str) -> tuple[str, str | None]:
    """Tidy a free-text QA reply for speech and say what, if anything, is
    wrong with it: ``(text, problem)``, where ``problem`` is None for a
    usable answer, else "empty", "placeholder" or "cut". Never shortens a
    good answer — the prompt, not this, keeps voice answers short."""
    text = (raw or "").strip()
    # A reply wrapped whole in one pair of quotes would be read with them.
    if len(text) >= 2 and text[0] == text[-1] == '"' and text.count('"') == 2:
        text = text[1:-1].strip()
    if not text:
        return "", "empty"
    if _PLACEHOLDER_ANSWER_RE.match(text):
        return text, "placeholder"
    if text[-1] not in _SENTENCE_END + _CLOSING_QUOTES and _CUT_AT_CONTRACTION_RE.search(text):
        return text, "cut"
    return text, None


def _parse_subject_json(raw: str, fallback_query: str = "") -> SearchSubject:
    """Parse the JSON from ``extract_search_subject``. Defensive on every
    field — any failure yields an empty subject (the router renders a
    category-phrase fallback offer) and the raw transcript as the query."""
    if not raw:
        return SearchSubject(subject="", refined_query=fallback_query)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return SearchSubject(subject="", refined_query=fallback_query)
    try:
        parsed = json.loads(raw[start : end + 1])
    except Exception:
        return SearchSubject(subject="", refined_query=fallback_query)
    if not isinstance(parsed, dict):
        return SearchSubject(subject="", refined_query=fallback_query)
    subject = str(parsed.get("subject") or "").strip()[:120]
    query = str(parsed.get("query") or "").strip()[:200] or fallback_query
    return SearchSubject(subject=subject, refined_query=query)


def _parse_extracted_memories(raw: str) -> list[ExtractedMemory]:
    """Parse the JSON object returned by ``extract_memories``.

    Defensive on every field — models sometimes wrap the JSON in
    prose, drop the topic, stringify the confidence, or return a
    bare list instead of the expected ``{memories: [...]}`` envelope.
    We accept both shapes and return ``[]`` on anything we can't
    parse. Confidence is clamped to [0.0, 1.0] so a stray ``"high"``
    or ``2`` doesn't break downstream comparisons.
    """
    if not raw:
        return []
    start = raw.find("{")
    list_start = raw.find("[")
    # Prefer the envelope object if both `{...}` and `[...]` appear.
    if 0 <= start <= list_start or (start >= 0 and list_start < 0):
        end = raw.rfind("}")
        if end <= start:
            return []
        blob = raw[start : end + 1]
        try:
            parsed = json.loads(blob)
        except Exception:
            return []
        items = parsed.get("memories") if isinstance(parsed, dict) else None
    else:
        end = raw.rfind("]")
        if end <= list_start:
            return []
        try:
            items = json.loads(raw[list_start : end + 1])
        except Exception:
            return []
    if not isinstance(items, list):
        return []
    out: list[ExtractedMemory] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        fact = str(it.get("fact") or "").strip()
        if not fact:
            continue
        raw_conf = it.get("confidence")
        try:
            conf = float(raw_conf) if raw_conf is not None else 0.0
        except (TypeError, ValueError):
            conf = 0.0
        conf = max(0.0, min(1.0, conf))
        topic = str(it.get("topic") or "").strip()[:64]
        out.append(ExtractedMemory(fact=fact[:500], confidence=conf, topic=topic))
    return out


class OllamaClient(Protocol):
    async def route(
        self, transcript: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any] | None: ...

    async def qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> str: ...

    def stream_qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> AsyncIterator[str]: ...

    async def qa_with_uncertainty(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> QAWithUncertainty: ...

    def stream_voice_answer(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> AsyncIterator[str]: ...

    async def extract_search_subject(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
    ) -> SearchSubject: ...

    async def extract_memories(
        self,
        transcript_block: str,
    ) -> list[ExtractedMemory]: ...


class OllamaStubClient:
    """Deterministic stub. route() always returns None (falls through to qa)."""

    async def route(
        self, transcript: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        return None

    async def qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        return f"(stub qa) I heard: {transcript}"

    async def stream_qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> AsyncIterator[str]:
        yield "(stub qa) I heard: "
        yield transcript

    async def qa_with_uncertainty(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> QAWithUncertainty:
        # Deterministic stub — needs_verification=False so the offer
        # path doesn't fire spuriously in tests that aren't exercising
        # it. ``profile_prefix`` is surfaced in the stubbed answer so
        # router-side tests can assert the personal context made it
        # through (e.g. "user context: favorite genre is jazz" lands
        # in the spoken answer).
        prefix_tag = f" [profile: {profile_prefix}]" if profile_prefix else ""
        return QAWithUncertainty(
            answer=f"(stub qa) I heard: {transcript}{prefix_tag}",
            needs_verification=False,
            candidate_claim="",
        )

    async def stream_voice_answer(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> AsyncIterator[str]:
        # The same text qa_with_uncertainty answers, in two pieces.
        prefix_tag = f" [profile: {profile_prefix}]" if profile_prefix else ""
        yield "(stub qa) I heard: "
        yield f"{transcript}{prefix_tag}"

    async def extract_search_subject(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
    ) -> SearchSubject:
        # Deterministic, non-empty subject so the volatile-gate offer
        # text is exercised under USE_STUBS. Tests covering the
        # empty-subject fallback patch this to return subject="".
        return SearchSubject(subject=transcript, refined_query=transcript)

    async def extract_memories(
        self,
        transcript_block: str,
    ) -> list[ExtractedMemory]:
        # Deterministic stub — empty extraction so the worker is a
        # safe no-op in tests that don't explicitly exercise the
        # extraction path. Tests targeting the extractor patch this
        # method directly.
        return []


def _quiet_ollama_errors() -> None:
    """ollama-python's error prints the server's own words, which may repeat
    what was asked: logged, it says the status and the length. ``error`` still
    holds the words for telling the cases apart."""
    try:
        from ollama import ResponseError
    except Exception:  # noqa: BLE001 — no ollama, nothing to print
        return
    ResponseError.__str__ = lambda self: (  # type: ignore[method-assign]
        f"model server error {self.status_code} ({len(str(self.error))} characters)")


_quiet_ollama_errors()


def _chat_accepts(param: str) -> bool:
    """Whether the installed ollama-python's ``AsyncClient.chat`` takes
    ``param`` as a keyword. Never raises — no ollama, odd signature: report
    False and the caller simply omits the kwarg."""
    try:
        import inspect

        from ollama import AsyncClient

        return param in inspect.signature(AsyncClient.chat).parameters
    except Exception:  # noqa: BLE001 — no ollama, odd signature: just don't send it
        return False


@lru_cache(maxsize=1)
def _client_accepts_think() -> bool:
    """Whether the installed ollama-python accepts ``chat(think=...)``.

    The kwarg arrived well after this repo's ``ollama>=0.3`` floor, so an
    older environment would raise TypeError on every route and silently
    degrade all routing to the QA fallthrough. Probe the signature once
    instead of discovering it per-turn.
    """
    return _chat_accepts("think")


@lru_cache(maxsize=1)
def _client_accepts_keep_alive() -> bool:
    """Whether the installed ollama-python accepts ``chat(keep_alive=...)``.

    It has since long before the ``ollama>=0.3`` floor, so this is expected
    to be True everywhere — the probe is the same cheap insurance as for
    ``think``: an environment that can't take the kwarg must lose keep-alive,
    not every chat call.
    """
    return _chat_accepts("keep_alive")


def _normalize_keep_alive(value: str | None) -> str | int | float | None:
    """Turn ``settings.ollama_keep_alive`` into what Ollama's API expects.

    Ollama takes either a duration string ("24h", "90m") or a NUMBER of
    seconds, where any negative number means "forever". A bare number typed
    as a string ("-1", "3600") is NOT a valid duration to Ollama's parser
    (Go's ``time.ParseDuration`` wants a unit), so those go out as JSON
    numbers. Blank means "don't send it" — the Ollama server's own default,
    or ``OLLAMA_KEEP_ALIVE`` in its unit file, governs instead.
    """
    text = (value or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def _qa_think_value(value: Any) -> bool | None:
    """``settings.ollama_qa_think`` as it goes on the wire: None (leave the
    field out, the default), True or False. A value that is none of the
    setting's spellings is treated as the default rather than failing every
    QA call; the settings validator and the dashboard refuse such values
    before they can get here."""
    try:
        choice = normalize_think_setting(value)
    except ValueError:
        log.warning("ignoring ollama_qa_think=%r: expected default, true or false", value)
        return None
    return None if choice == "default" else choice == "true"


#: The house's wake phrases for :func:`_sayable`, read at most every 5 s
#: (an answer is filtered a sentence at a time).
_WAKE_PHRASES: tuple[float, Any, list[str]] | None = None


async def _wake_phrases() -> list[str]:
    global _WAKE_PHRASES
    from domovoi.friend_houses import messages

    kept = _WAKE_PHRASES
    if kept is not None and kept[1] is messages.wake_phrases and time.monotonic() - kept[0] < 5.0:
        return kept[2]
    phrases = await messages.wake_phrases()
    _WAKE_PHRASES = (time.monotonic(), messages.wake_phrases, phrases)
    return phrases


async def _spoken_stream(stream: AsyncIterator[str]) -> AsyncIterator[str]:
    """A remote model's words are spoken a whole sentence at a time, so a
    wake phrase can be taken out of each first."""
    held = ""
    heard = SpokenGuard()
    async for delta in stream:
        *done, held = re.split(r"(?<=[.!?])(?=\s)", held + delta)
        for sentence in done:
            yield await heard.say(sentence)
    if held:
        yield await heard.say(held)


class SpokenGuard:
    """One reply spoken a piece at a time: no piece says a wake phrase, alone
    or together with the end of the piece before it ("Hey! Domovoi, …")."""

    def __init__(self) -> None:
        self._tail = ""

    async def say(self, sentence: str) -> str:
        said = await _sayable(sentence)
        from domovoi.friend_houses import messages

        try:
            phrases = await _wake_phrases()
            words = said.split()
            cut = 0
            while words[cut:] and messages.says_wake_phrase(f"{self._tail} {' '.join(words[cut:])}", phrases):
                cut += 1
            if cut:
                lead = said[: len(said) - len(said.lstrip())]
                said = lead + " ".join(words[cut:])
        except Exception as e:  # noqa: BLE001 — never said unfiltered
            log.warning("couldn't take wake phrases out of an answer: %s", type(e).__name__)
            return ""
        self._tail = " ".join(f"{self._tail} {said}".split()[-6:])
        return said


async def _sayable(text: str) -> str:
    """``text`` a model wrote, as it may be spoken: it never holds a wake
    phrase, which another room's speaker could hear and take for a person.
    Words without one are left exactly as they are."""
    if not text.strip():
        return text
    from domovoi.friend_houses import messages

    lead = text[: len(text) - len(text.lstrip())]
    try:
        phrases = await _wake_phrases()
        if not messages.holds_wake_phrase(text, phrases):
            return text
        return lead + messages.speakable(text, phrases)
    except Exception as e:  # noqa: BLE001 — never said unfiltered
        log.warning("couldn't take wake phrases out of an answer: %s", type(e).__name__)
        return ""


#: The longest answer a room is given (a few minutes of speech), whatever
#: the model server sends.
VOICE_REPLY_CHARS = 4000


class RealOllamaClient:
    """Async Ollama client with tool-calling + streaming.

    Imports `ollama` lazily inside `__init__` so USE_STUBS=true doesn't require
    the package installed (though it's a core dep — the laziness is cheap
    insurance against transient install issues).
    """

    _THINK_UNSUPPORTED_HINTS = ("think", "reasoning")
    # What a server or client complaint about `keep_alive` looks like: Ollama
    # answers an unparseable value with Go's `time: invalid duration "..."`
    # / `missing unit in duration`; a too-old client raises
    # `unexpected keyword argument 'keep_alive'`.
    _KEEP_ALIVE_UNSUPPORTED_HINTS = ("keep_alive", "keepalive", "duration")

    # The optional per-role knobs, bound in __init__. Declared here as well
    # so a client assembled without __init__ (the tests build one that way)
    # sends exactly what every call sent before these knobs existed.
    _qa_think: bool | None = None
    _send_qa_think: bool = False
    _num_ctx: int | None = None
    _tool_num_ctx: int | None = None
    # The cold-start machinery (`cold_models`, `for_cold_start`), bound in
    # __init__ too. Without a URL a client can't ask Ollama what is loaded,
    # so it reports every model warm and never swaps its HTTP client.
    _url: str | None = None
    _cold_twin: "RealOllamaClient | None" = None
    _tool_keep_alive: str | int | float | None = None
    # Whether the routing call is streamed (see `_route_streams`): None
    # until the server's version has been read, then fixed for this client.
    _route_stream: bool | None = None

    def __init__(
        self,
        *,
        url: str,
        qa_model: str,
        tool_model: str,
    ) -> None:
        from ollama import AsyncClient

        # Bound every request so a stalled Ollama (model loading, GPU hang)
        # can't pin a user-facing voice turn open indefinitely. `read` is the
        # max time between bytes, so a long-but-progressing generation is
        # fine; a truly hung server raises and the turn degrades gracefully.
        self._client = AsyncClient(
            host=dialled(url),
            # A redirect could carry the words to a server nobody agreed to,
            # and so could a proxy named in the environment.
            follow_redirects=False,
            trust_env=False,
            # The connect has its own short limit, and a failed one fails
            # the next requests at once for a moment (`_reach_gate`,
            # TURN-25): a dead Ollama reaches the outage line fast.
            timeout=_timeout(settings.ollama_timeout_sec),
            # Counts each generation in flight (domovoi/llm_activity.py):
            # on a Mac the speech service hears a turn on the processor
            # instead while the shared graphics chip is busy here.
            # ...and each one first takes a slot in the core's queue, where
            # a voice turn goes first (domovoi/model_slots.py).
            transport=model_slots.SlotTransport(
                llm_activity.TrackingTransport(
                    model_place.consent_transport(_reach_gate(None), dialled(url)))
            ),
        )
        self._url = dialled(url)
        # See `cold_models`; shared with the cold-start twin (a shallow copy).
        self._ctx_mismatches: dict[str, set[int]] = {}
        self._qa_model = qa_model
        self._tool_model = tool_model
        # Bound at construction like the model names (reset_ollama_client is
        # the reapply hook for all of them). `_send_think` starts as "the
        # installed client accepts the kwarg" and latches off if the server
        # rejects it for this model — see `route`.
        self._tool_think = settings.ollama_tool_think
        self._send_think = _client_accepts_think()
        # keep_alive degrades the same way — see `_chat`. Its value is set
        # per call by "Memory use" (`_keep_alive_for`); these two are the
        # Always ready values (a blank one sends none in Always ready).
        self._keep_alive = _normalize_keep_alive(settings.ollama_keep_alive)
        self._tool_keep_alive = _normalize_keep_alive(settings.ollama_tool_keep_alive)
        self._send_keep_alive = _client_accepts_keep_alive()
        # The QA-model calls' `think`. None (the default) leaves the field
        # out, as every QA call always has. Otherwise it's sent and degrades
        # exactly like the router's, on a latch of its own: the QA model
        # rejecting the flag says nothing about the tool model.
        self._qa_think = _qa_think_value(settings.ollama_qa_think)
        self._send_qa_think = self._qa_think is not None and _client_accepts_think()
        # options.num_ctx per role; None sends none (the server's default).
        self._num_ctx = _positive_int(settings.ollama_num_ctx)
        self._tool_num_ctx = _positive_int(settings.ollama_tool_num_ctx)

    def _system_prompt(self, override: str | None) -> str:
        if override:
            return override
        return DEFAULT_SYSTEM_PROMPT.format(bot=settings.bot_name)

    async def route(
        self, transcript: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """Ask the model to pick a tool. Returns {handler, args} or None.

        `tool_schemas` is a list of handler tool schemas in Ollama's expected
        function-calling format. We wrap each in `{"type": "function", "function": schema}`.

        None means "no tool": the QA model answers instead, so any plain
        text the router writes is thrown away. On a CPU host that text was
        most of a question's wait — qwen3:8b answered "tell me a joke"
        itself (21-42 tokens, 3-5 s) and "tell me about the history of
        Rome" at 300 tokens (~48 s) before llama3.2:3b answered it again.
        So the call is streamed and dropped at the first word of plain
        text (see ``_stream_route``), and its length is capped either way
        (``_route_options``).
        """
        if not tool_schemas:
            return None

        tools = [{"type": "function", "function": s} for s in tool_schemas]

        try:
            message = await self._route_message(transcript, tools)
        except Exception as e:
            log.warning("ollama route failed: %s — falling through to qa", e)
            return None
        return _first_tool_call(message)

    # ── the routing call: streamed, dropped at the first word of text ────

    async def _route_message(self, transcript: str, tools: list[dict[str, Any]]) -> Any:
        """The router's reply message (``{"tool_calls", "content"}`` when
        streamed, the server's own message when not), with the one-time
        retries ``_route_chat`` and ``_chat`` make for a rejected ``think``
        or ``keep_alive`` — here also for a streamed call, where the
        rejection only surfaces once the stream is read. Each retry
        latches one flag off, so this goes round at most twice more."""
        stream = await self._route_streams()
        while True:
            try:
                if not stream:
                    response = await self._chat_for_route(
                        transcript, tools, send_think=self._send_think,
                        extra_options=self._route_options(),
                    )
                    return _message_of(response)
                return await self._stream_route(transcript, tools)
            except Exception as e:
                if self._send_think and self._looks_like_think_rejection(e):
                    log.info(
                        "tool model %s rejected the 'think' flag (%s) — retrying "
                        "without it and disabling it for this client",
                        self._tool_model, e,
                    )
                    self._send_think = False
                elif stream and self._send_keep_alive and self._looks_like_keep_alive_rejection(e):
                    self._disable_keep_alive(e)
                else:
                    raise

    def _route_options(self) -> dict[str, Any]:
        """``num_predict`` for the routing call. A tool call is 20-40
        tokens, so where the model is known not to reason first — a
        streamed call (``_route_streams``: Ollama 0.9.0+) sent with
        ``think=false`` — the tight cap only ever stops text nobody reads.
        Without a cap that tail was bounded only by the 120 s read timeout,
        and a long one pushed the ~3.4k-token prompt past a 4096-token
        context: Ollama then shifts the context and drops the cached tool
        prefix, and the next routed turn pays the whole prefill again
        (~45 s on a CPU host).

        Anywhere else reasoning may come first, and it counts against the
        cap: thinking asked for, the flag latched off after the server
        rejected it, or a server too old to be sent it (or streamed). There
        256 cut a hybrid model off mid-thought, before its call — a lost
        command — so those get ``ROUTER_THINK_NUM_PREDICT``."""
        think_off = (
            self._route_stream is True and self._send_think and self._tool_think is False
        )
        return {"num_predict": ROUTER_NUM_PREDICT if think_off else ROUTER_THINK_NUM_PREDICT}

    async def _route_streams(self) -> bool:
        """Whether the routing call can be streamed and dropped early: only
        on an Ollama known to stream tool calls and to take ``think``
        (``ROUTER_STREAM_MIN_OLLAMA``). Older servers differ in ways that
        matter here: 0.5.x held a streamed reply back until it was whole
        (streaming saves nothing), and 0.3.x streamed a tool call as raw
        text and never parsed it (streaming would lose every command). A
        server that can't be asked, or reports no usable version, gets the
        plain request, as before. Asked once per client; a failed probe is
        asked again on the next turn."""
        if self._route_stream is not None:
            return self._route_stream
        version = await self._server_version()
        if version is None:
            return False
        self._route_stream = version >= ROUTER_STREAM_MIN_OLLAMA
        if not self._route_stream:
            log.info(
                "Ollama %s streams no tool calls (needs %s) — the router waits for "
                "each whole reply, capped at %d tokens: a question can wait 30-45 s "
                "on a CPU host for text nobody reads. Upgrade Ollama to stop it early.",
                ".".join(map(str, version)),
                ".".join(map(str, ROUTER_STREAM_MIN_OLLAMA)),
                ROUTER_THINK_NUM_PREDICT,
            )
        return self._route_stream

    async def _server_version(self) -> tuple[int, int, int] | None:
        """``GET /api/version`` → (major, minor, patch), None when it can't
        be had. Goes through the ollama client's own HTTP client when it has
        one (same host, same transport), else a short-lived one."""
        if self._url is None or ai_features.turned_off():
            return None
        inner = getattr(self._client, "_client", None)
        try:
            if inner is not None and hasattr(inner, "get"):
                resp = await inner.get("/api/version", timeout=2.0)
            else:
                import httpx

                async with httpx.AsyncClient(timeout=2.0, **model_place.route(_ollama_base(self._url))) as c:
                    resp = await c.get(f"{_ollama_base(self._url)}/api/version")
            resp.raise_for_status()
            version = resp.json().get("version")
        except Exception as e:  # noqa: BLE001 — unknown version, not a failure
            # Through the gate when the client has one (its refusals are
            # recorded there); a short-lived client's refusal counts here.
            _short_check_failed(self._url, e, refusals=not (inner is not None and hasattr(inner, "get")))
            log.debug("ollama /api/version failed: %s", e)
            return None
        return _parse_ollama_version(version)

    async def _stream_route(self, transcript: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
        """Stream the routing call and stop reading — which closes the
        connection, and Ollama stops generating — as soon as the answer is
        known: the first tool call (Ollama sends it whole, and nothing
        after it is used), or the first word of plain text, which means
        "no tool". Measured on qwen3:8b, CPU-only, the live tool list:
        plain text starts ~0.6-0.7 s into a warm call, against 1-48 s for
        the whole throwaway answer; tool calls come with no text before
        them. Text that starts like a tool call written out as text (an
        old or unparsed template) is read to the end, as before."""
        extra: dict[str, Any] = {"think": self._tool_think} if self._send_think else {}
        stream = await self._chat(
            model=self._tool_model,
            messages=self._route_messages(transcript),
            tools=tools,
            stream=True,
            options=self._route_chat_options(self._route_options()),
            **extra,
        )
        if not hasattr(stream, "__aiter__"):
            # A client that answered in one piece after all.
            return _message_of(stream)
        content = ""
        try:
            async for chunk in stream:
                message = _message_of(chunk)
                calls = _field(message, "tool_calls")
                if calls:
                    return {"tool_calls": list(calls), "content": content}
                content += _field(message, "content") or ""
                if _plain_text_started(content):
                    return {"tool_calls": [], "content": content}
                if _field(chunk, "done"):
                    break
        finally:
            await _close_stream(stream)
        return {"tool_calls": [], "content": content}

    @staticmethod
    def _route_messages(transcript: str) -> list[dict[str, str]]:
        return [
            {"role": "system", "content": ROUTER_SYSTEM_PROMPT},
            {"role": "user", "content": transcript},
        ]

    def _route_chat_options(self, extra_options: dict[str, Any] | None) -> dict[str, Any]:
        # Deterministic, best-guess routing. Intent classification wants the
        # model's single most-likely tool for a given transcript, not sampled
        # variety — at Ollama's default temperature (0.8) the same utterance
        # routes inconsistently (observed: a lightly-garbled "…play the new
        # TI song" routed to `music` on some calls and declined to plain text
        # on others). temperature=0 makes a transcript route the same way
        # every time and biases toward acting on borderline commands instead
        # of randomly bailing to the QA fallthrough. num_ctx only when
        # ollama_tool_num_ctx is set.
        return {
            "temperature": 0,
            **_num_ctx_options(self._tool_num_ctx),
            **(extra_options or {}),
        }

    async def _route_chat(
        self,
        transcript: str,
        tools: list[dict[str, Any]],
        extra_options: dict[str, Any] | None = None,
    ) -> Any:
        """The routing chat call, with a one-time retry that drops ``think``.

        Thinking is a per-model capability, so a server can reject the flag
        even when the client understands it. Rather than let that degrade
        every routed turn to the QA fallthrough, retry once without it and
        latch the flag off for this client's lifetime — the cost is paid on a
        single turn, not forever.
        """
        try:
            return await self._chat_for_route(
                transcript, tools, send_think=self._send_think, extra_options=extra_options,
            )
        except Exception as e:
            if not self._send_think or not self._looks_like_think_rejection(e):
                raise
            log.info(
                "tool model %s rejected the 'think' flag (%s) — retrying without it "
                "and disabling it for this client",
                self._tool_model, e,
            )
            self._send_think = False
            return await self._chat_for_route(
                transcript, tools, send_think=False, extra_options=extra_options,
            )

    @classmethod
    def _looks_like_think_rejection(cls, exc: Exception) -> bool:
        text = str(getattr(exc, "error", exc)).lower()
        return any(h in text for h in cls._THINK_UNSUPPORTED_HINTS)

    # ── keep_alive on every call ─────────────────────────────────────────

    @classmethod
    def _looks_like_keep_alive_rejection(cls, exc: Exception) -> bool:
        text = str(getattr(exc, "error", exc)).lower()
        return any(h in text for h in cls._KEEP_ALIVE_UNSUPPORTED_HINTS)

    def _disable_keep_alive(self, exc: Exception) -> None:
        log.warning(
            "ollama rejected keep_alive=%r (%s) — retrying without it and "
            "disabling it for this client; models will now unload on the "
            "Ollama server's own schedule (5 min by default). Check the "
            "ollama_keep_alive setting.",
            self._keep_alive, exc,
        )
        self._send_keep_alive = False

    def _keep_alive_for(self, model: Any) -> str | int | float | None:
        """This call's keep_alive from "Memory use" (domovoi/smart_memory.py):
        the tool model's role when ``model`` is the tool model and not also
        the QA model (Ollama keeps a model for whatever its latest request
        asked, so one model can't have two), the QA role otherwise. In
        Always ready that is ``ollama_tool_keep_alive`` for the tool model
        when it has one, ``ollama_keep_alive`` otherwise; that value also
        caps Smart and Lowest memory."""
        if model == self._tool_model and model != self._qa_model:
            always = self._tool_keep_alive if self._tool_keep_alive is not None else self._keep_alive
            return smart_memory.keep_alive("tool", always=always)
        return smart_memory.keep_alive("qa", always=self._keep_alive)

    async def _chat(self, **kwargs: Any) -> Any:
        """Every Ollama chat call funnels through here so ``keep_alive`` rides
        along on all of them — router, QA, streaming QA, uncertainty, subject
        extraction, memory extraction, warm-up. Without it Ollama falls back
        to its own 5-minute default and a CPU host pays a cold start after
        every quiet spell between household questions: model load plus the
        tool-schema prefill, measured at ~54 s cold against ~4 s warm for the
        same turn.

        Degrades the way ``think`` does: the kwarg is omitted when the
        installed client can't take it, and if the server rejects the value
        (a duration it can't parse) the call is retried once without it and
        the flag latches off for this client's lifetime. A streaming request
        only raises once iterated, so ``stream_qa`` carries its own
        first-chunk retry.
        """
        refused = await asyncio.to_thread(model_place.offline_refusal, "qa", kwargs.get("model"))
        if refused is not None:
            raise OllamaChatError(None, refused, ours=True)
        reply = await self._send_chat(kwargs)
        model_fit.note_used(kwargs.get("model"))
        return reply

    async def _send_chat(self, kwargs: dict[str, Any]) -> Any:
        keep_alive = self._keep_alive_for(kwargs.get("model"))
        if not self._send_keep_alive or keep_alive is None:
            return await self._client.chat(**kwargs)
        try:
            return await self._client.chat(keep_alive=keep_alive, **kwargs)
        except Exception as e:
            if not self._looks_like_keep_alive_rejection(e):
                raise
            self._disable_keep_alive(e)
            return await self._client.chat(**kwargs)

    async def _chat_for_route(
        self,
        transcript: str,
        tools: list[dict[str, Any]],
        *,
        send_think: bool,
        extra_options: dict[str, Any] | None = None,
    ) -> Any:
        extra: dict[str, Any] = {"think": self._tool_think} if send_think else {}
        return await self._chat(
            model=self._tool_model,
            messages=self._route_messages(transcript),
            tools=tools,
            stream=False,
            options=self._route_chat_options(extra_options),
            **extra,
        )

    # ── the QA-model calls' optional knobs ───────────────────────────────

    def _qa_extras(self, extra_options: dict[str, Any] | None = None) -> dict[str, Any]:
        """``options.num_ctx`` and ``think`` for a QA-model call — each only
        when its setting asks for it, so with both unset the call is exactly
        what it was before they existed. ``extra_options`` joins the options
        (the warm-up's one-token limit)."""
        extra: dict[str, Any] = {}
        options = {**_num_ctx_options(self._num_ctx), **(extra_options or {})}
        if options:
            extra["options"] = options
        if self._send_qa_think:
            extra["think"] = self._qa_think
        return extra

    def _disable_qa_think(self, exc: Exception) -> None:
        log.info(
            "QA model %s rejected the 'think' flag (%s) — retrying without it "
            "and disabling it for this client",
            self._qa_model, exc,
        )
        self._send_qa_think = False

    async def _qa_chat(
        self, *, extra_options: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        """A non-streaming QA-model call: ``_chat`` plus :meth:`_qa_extras`,
        with the router's one-time retry when the server rejects ``think``
        (see ``_route_chat``). ``stream_qa`` carries its own retry, because
        a streamed rejection only surfaces once the stream is iterated."""
        try:
            return await self._chat(**kwargs, **self._qa_extras(extra_options))
        except Exception as e:
            if not self._send_qa_think or not self._looks_like_think_rejection(e):
                raise
            self._disable_qa_think(e)
            return await self._chat(**kwargs, **self._qa_extras(extra_options))

    def _build_messages(
        self,
        transcript: str,
        system_prompt: str | None,
        history: list[dict[str, str]] | None,
    ) -> list[dict[str, str]]:
        # `history` comes from SessionRepository.record_exchange — entries have
        # `role` ("user"/"assistant") and `text`; ollama expects `content`.
        messages: list[dict[str, str]] = [
            {"role": "system", "content": self._system_prompt(system_prompt)},
        ]
        for turn in history or ():
            role = turn.get("role")
            content = turn.get("text") or turn.get("content") or ""
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": transcript})
        return messages

    async def qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        response = await self._qa_chat(
            model=self._qa_model,
            messages=self._build_messages(transcript, system_prompt, history),
            stream=False,
        )
        return (await _sayable(self._chunk_content(response))).strip()

    async def stream_qa(
        self,
        transcript: str,
        system_prompt: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> AsyncIterator[str]:
        messages = self._build_messages(transcript, system_prompt, history)
        yielded = False
        spoken = 0
        while True:
            stream = await self._chat(
                model=self._qa_model, messages=messages, stream=True, **self._qa_extras()
            )
            if not hasattr(stream, "__aiter__"):
                # A client that answered in one piece after all.
                content = self._chunk_content(stream)
                if content:
                    yield content
                return
            try:
                async for chunk in stream:
                    content = self._chunk_content(chunk)
                    if content:
                        yielded = True
                        content = content[: VOICE_REPLY_CHARS - spoken]
                        spoken += len(content)
                        yield content
                        if spoken >= VOICE_REPLY_CHARS:
                            await _close_stream(stream)
                            return
                return
            except Exception as e:
                # ollama-python only opens the HTTP stream on first iteration,
                # so a keep_alive or think rejection lands here, not in
                # `_chat`. Retrying is safe only before the first chunk —
                # after that the caller already holds partial text and a
                # restart would duplicate it. Each retry latches one flag
                # off, so this goes round at most twice more.
                if yielded:
                    raise
                if self._send_keep_alive and self._looks_like_keep_alive_rejection(e):
                    self._disable_keep_alive(e)
                elif self._send_qa_think and self._looks_like_think_rejection(e):
                    self._disable_qa_think(e)
                else:
                    raise

    @staticmethod
    def _chunk_content(chunk: Any) -> str:
        """The text of one response / stream chunk, whether ollama-python hands
        back a dict or a typed object; "" when there's none."""
        message = chunk.get("message") if isinstance(chunk, dict) else getattr(chunk, "message", None)
        if message is None:
            return ""
        content = message.get("content") if isinstance(message, dict) else getattr(message, "content", "")
        return content or ""

    async def qa_with_uncertainty(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> QAWithUncertainty:
        """The spoken answer for the voice Q&A fallthrough.

        Plain free text from the QA model under ``VOICE_QA_SYSTEM_PROMPT``
        — never a field of a JSON object. It used to be one
        (``format='json'``, ``{"answer", "needs_verification",
        "candidate_claim"}``), and llama3.2:3b closed that string early
        often enough to be heard: the joke "What do you call a fake
        noodle?" with no punchline, "I don" for "I don't…", "None" for a
        refusal, or nothing at all, which the router then announced as a
        dead language model. Same model, same questions, free text: none
        of those (probe, 2026-09-28).

        A reply that is empty, only a placeholder, or stops on a
        contraction stem is asked for once more. If the retry is no better,
        a cut reply keeps its complete sentences, and an empty one comes
        back as ``answer=""`` with ``unreachable=False`` so the router can
        say so honestly. ``unreachable=True`` is reserved for the Ollama
        calls themselves failing. ``needs_verification`` is always False
        here: the router judges the offer from the question and from what
        the answer says (see ``domovoi.uncertainty``).

        ``profile_prefix`` is the speaker's memories + favorites + prefs
        blob, added to the system prompt so answers can lean on personal
        context — AFTER the fixed instructions (``voice_qa_system_prompt``).
        """
        messages = self._build_messages(
            plain_question(transcript), voice_qa_system_prompt(profile_prefix), history
        )
        text, problem = "", "empty"
        for attempt in (1, 2):
            try:
                response = await self._qa_chat(
                    model=self._qa_model,
                    messages=messages,
                    stream=False,
                )
            except Exception as e:
                log.warning(
                    "qa_with_uncertainty: ollama call failed (attempt %d): %s",
                    attempt, e,
                )
                if attempt == 2 or _is_timeout(e):
                    # A timeout already waited the full read limit; a
                    # second one would only double the silence.
                    return QAWithUncertainty(
                        answer="", needs_verification=False, unreachable=True,
                    )
                continue
            raw = await _sayable(self._chunk_content(response))
            text, problem = _clean_spoken_answer(raw[:VOICE_REPLY_CHARS])
            if problem is None:
                break
            log.warning(
                "qa_with_uncertainty: %s answer for %r (attempt %d): %r",
                problem, said(transcript), attempt, said(raw),
            )
        if problem == "cut":
            text = _last_complete_sentences(text)
        elif problem is not None:
            text = ""
        return QAWithUncertainty(answer=text, needs_verification=False)

    def stream_voice_answer(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
        profile_prefix: str | None = None,
    ) -> AsyncIterator[str]:
        """The spoken answer as it is written: :meth:`stream_qa` with the
        prompt :meth:`qa_with_uncertainty` uses. The checks that turn a
        stream into speakable sentences (retry on nothing usable, never a
        cut tail) are domovoi.spoken_answer's."""
        stream = self.stream_qa(
            plain_question(transcript), system_prompt=voice_qa_system_prompt(profile_prefix),
            history=history,
        )
        return _spoken_stream(stream) if model_place.is_remote("qa") else stream

    # ── cold starts: what's loaded, a long-timeout twin, the warm-up ─────

    async def cold_models(self, *roles: str) -> list[str] | None:
        """The configured models for ``roles`` ("tool", "qa") that Ollama
        doesn't have ready right now — not loaded, or loaded with a
        different context window than this client asks for, which Ollama
        answers by reloading. None when Ollama can't be asked (down, or
        hung past the 2 s /api/ps limit): that is not a cold start, and
        the caller must not wait on it as if it were."""
        if self._url is None:
            return []
        loaded = await _ps_or_none(self._url, 2.0)
        if loaded is None:
            return None
        model_fit.observe(loaded)
        contexts: dict[str, Any] = {}
        for entry in loaded:
            if not isinstance(entry, dict):
                continue
            for field in ("name", "model"):
                if entry.get(field):
                    contexts[_model_key(entry[field])] = entry.get("context_length")
        wanted = {
            "tool": (self._tool_model, self._tool_num_ctx),
            "qa": (self._qa_model, self._num_ctx),
        }
        # Context windows /api/ps has already reported for a model that
        # differ from the one asked for (see below). Per client, so a
        # settings change (a new client) starts afresh.
        mismatches: dict[str, set[int]] = self.__dict__.setdefault("_ctx_mismatches", {})
        cold: list[str] = []
        for role in roles:
            model, num_ctx = wanted[role]
            key = _model_key(model)
            if key not in contexts:
                cold.append(model)
            elif num_ctx and contexts[key] and int(contexts[key]) != num_ctx:
                # Ollama reloads a model asked for with a different window —
                # but it also clamps a num_ctx above the model's trained
                # length and then reports the clamped window for good: a
                # mismatch that never reloads and never goes away. Counting
                # it every time would say "waking up" before every answer,
                # so a given reported window is a cold start only the first
                # time it is seen.
                seen = mismatches.setdefault(key, set())
                if int(contexts[key]) not in seen:
                    seen.add(int(contexts[key]))
                    cold.append(model)
        return list(dict.fromkeys(cold))

    async def missing_models(self, *roles: str) -> list[str] | None:
        """The configured models for ``roles`` ("tool", "qa") that Ollama
        doesn't have at all (not in ``/api/tags``): never pulled, or
        deleted in Settings. None when Ollama can't be asked. A model that
        isn't there can't be "woken up", so the router asks this before it
        says so (router._ready_for)."""
        if self._url is None:
            return []
        tags = await tags_or_none(self._url, 2.0)
        if tags is None:
            return None
        wanted = {"tool": self._tool_model, "qa": self._qa_model}
        out = [wanted[r] for r in roles if wanted.get(r) and not model_installed(wanted[r], tags)]
        return list(dict.fromkeys(out))

    def for_cold_start(self) -> "RealOllamaClient":
        """This client, but with a read timeout long enough for Ollama to
        load a model before its first byte (``ollama_load_timeout_sec``).
        The ordinary ``ollama_timeout_sec`` bounds a stalled server; with a
        cold model the load and the prompt prefill all come before the
        reply, and cutting that off would turn "still loading" into "my
        AI isn't answering". Built once per client; same models
        and knobs."""
        if self._url is None:
            return self
        if self._cold_twin is None:
            import copy

            from ollama import AsyncClient

            twin = copy.copy(self)
            twin._client = AsyncClient(
                host=self._url,
                follow_redirects=False,
                trust_env=False,
                timeout=_timeout(
                    max(settings.ollama_timeout_sec, settings.ollama_load_timeout_sec),
                ),
                transport=model_slots.SlotTransport(
                    llm_activity.TrackingTransport(
                        model_place.consent_transport(_reach_gate(None), self._url))
                ),
            )
            twin._cold_twin = twin
            self._cold_twin = twin
        return self._cold_twin

    async def warm_up(self, tool_schemas: list[dict[str, Any]]) -> list[str] | None:
        """Load the tool-routing and QA models ahead of the first voice
        turn, each with the exact options its real calls send (a different
        num_ctx would only make Ollama load it again), the router's system
        prompt and tool list included so that prefix is already processed.
        One generated token each. Returns the models it loaded, [] when
        both were already loaded, None when Ollama couldn't be asked.

        The router's prompt is read again even when its model is loaded:
        a deploy that changed the routing prompt or any tool's schema, a
        plugin enabled or disabled, leaves Ollama holding the old prefix,
        and the first routed turn after it would re-read ~3.4k tokens
        (~45 s on a CPU host) while someone waits. With the prefix
        unchanged this costs a few tokens. The Q&A model is only warmed
        when cold: its cached prompt may hold a room's conversation."""
        cold = await self.cold_models("tool", "qa")
        if cold is None:
            return None
        # Learn now, not on the first turn, whether routing can stream.
        await self._route_streams()
        twin = self.for_cold_start()
        loaded: list[str] = []
        if tool_schemas:
            reply = await twin._warm_tool_model(tool_schemas)
            await self._check_router_context(reply)
            if self._tool_model in cold:
                loaded.append(self._tool_model)
        if self._qa_model in cold and self._qa_model not in loaded:
            await twin._warm_qa_model()
            loaded.append(self._qa_model)
        return loaded

    async def preload(self, tool_schemas: list[dict[str, Any]]) -> list[str] | None:
        """The wake-word preload (domovoi/smart_memory.py): load whichever
        voice model isn't loaded, the router first (it is always a turn's
        first model call), then the Q&A model — each exactly as
        :meth:`warm_up` loads it, the router's prompt and tools included, so
        Ollama never loads one twice and reading the prompt starts during
        the wake window too. Unlike :meth:`warm_up`, a model already
        loaded is left alone. Returns the models loaded; None when Ollama
        couldn't be asked."""
        cold = await self.cold_models("tool", "qa")
        if cold is None:
            return None
        if not cold:
            return []
        await self._route_streams()
        twin = self.for_cold_start()
        loaded: list[str] = []
        if self._tool_model in cold and tool_schemas:
            await twin._warm_tool_model(tool_schemas)
            loaded.append(self._tool_model)
        if self._qa_model in cold and self._qa_model not in loaded:
            await twin._warm_qa_model()
            loaded.append(self._qa_model)
        return loaded

    async def _warm_tool_model(self, tool_schemas: list[dict[str, Any]]) -> Any:
        tools = [{"type": "function", "function": s} for s in tool_schemas]
        return await self._route_chat("hello", tools, extra_options={"num_predict": 1})

    async def _check_router_context(self, reply: Any) -> None:
        """Warn when the router's prompt, with its reply cap on top, is more
        than the tool model's context window. The prompt grows with every
        plugin tool: ~3,340 tokens with the stock list, ~3,900 with the five
        sibling plugins that bring tools, against the 4096 a CPU host's
        Ollama runs with by default. Past the window Ollama cuts the prompt
        (tools lost from the router's sight), or shifts it out of its cache
        on a long reply (the next routed turn re-reads all of it, ~45 s on a
        CPU). The warm-up's own prompt is the router's (the system prompt
        and the same tool list) with "hello" for the transcript, and
        Ollama reports its whole length, cached or not. Only a warning:
        nothing here changes a setting."""
        prompt = _field(reply, "prompt_eval_count")
        if not isinstance(prompt, int) or isinstance(prompt, bool) or prompt <= 0:
            return
        window = self._tool_num_ctx
        if window is None:
            loaded = await _ps_or_none(self._url, 2.0) if self._url else None
            key = _model_key(self._tool_model)
            for entry in loaded or []:
                if not isinstance(entry, dict):
                    continue
                if key in (_model_key(entry.get("name")), _model_key(entry.get("model"))):
                    window = _positive_int(entry.get("context_length"))
                    break
        if not window:
            return
        cap = int(self._route_options()["num_predict"])
        if prompt + cap <= window:
            return
        suggested = 1 << (prompt + cap - 1).bit_length()
        log.warning(
            "The tool router's prompt is %d tokens with its current tool list; with "
            "its %d-token reply cap that is more than the %d-token context %s runs "
            "with, so Ollama will cut the prompt or drop it from its cache on a "
            "long reply. Set ollama_tool_num_ctx to %d or more (docs/CPU_HOST.md).",
            prompt, cap, window, self._tool_model, suggested,
        )

    async def _warm_qa_model(self) -> None:
        await self._qa_chat(
            model=self._qa_model,
            messages=self._build_messages(
                "hello", VOICE_QA_SYSTEM_PROMPT.format(bot=settings.bot_name), None
            ),
            stream=False,
            extra_options={"num_predict": 1},
        )

    async def extract_search_subject(
        self,
        transcript: str,
        history: list[dict[str, str]] | None = None,
    ) -> SearchSubject:
        """Name the subject + search query for a volatile-question offer
        WITHOUT answering (the QA model is forbidden to state a value).
        Runs on the QA model with ``format='json'``; any failure degrades
        to an empty subject + the raw transcript as the query, which the
        router renders as a category-phrase fallback offer."""
        messages = self._build_messages(
            transcript, _EXTRACT_SUBJECT_SYSTEM_PROMPT, history
        )
        try:
            response = await self._qa_chat(
                model=self._qa_model,
                messages=messages,
                stream=False,
                format="json",
            )
        except Exception as e:
            log.warning("extract_search_subject: ollama call failed: %s", e)
            return SearchSubject(subject="", refined_query=transcript)
        message = (
            response.get("message")
            if isinstance(response, dict)
            else getattr(response, "message", None)
        )
        content = (
            message.get("content")
            if isinstance(message, dict)
            else getattr(message, "content", "")
        ) if message is not None else ""
        return _parse_subject_json(content or "", fallback_query=transcript)

    async def extract_memories(
        self,
        transcript_block: str,
    ) -> list[ExtractedMemory]:
        """Ask the QA model for long-term-worthwhile facts from a
        block of conversation. Returns rows with confidence already
        attached; the worker filters against the configured minimum.

        A server that wasn't reached, or a request the consent gate held,
        is raised: nothing was read, so the worker keeps those turns. On any
        other failure we return ``[]`` so the worker treats this pass as a no-op
        instead of writing garbage memories. Real extraction failures
        are logged for the operator to investigate.
        """
        import httpx

        system_prompt = _EXTRACT_MEMORIES_SYSTEM_PROMPT
        try:
            response = await self._qa_chat(
                model=self._qa_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": transcript_block},
                ],
                stream=False,
                format="json",
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, ConnectionError):
            raise  # ``ollama``'s client turns a connect error into the last one
        except Exception as e:
            log.warning("extract_memories: ollama call failed: %s", e)
            return []
        message = (
            response.get("message")
            if isinstance(response, dict)
            else getattr(response, "message", None)
        )
        content = (
            message.get("content")
            if isinstance(message, dict)
            else getattr(message, "content", "")
        ) if message is not None else ""
        return _parse_extracted_memories(content or "")


class RealOpenAIClient(RealOllamaClient):
    """The voice pipeline against an OpenAI-compatible server: every prompt
    and check of :class:`RealOllamaClient`, with the requests made by
    :class:`domovoi.clients.openai_compat.Adapter`. Nothing there is loaded,
    warmed or kept alive by Domovoi, so none of that runs."""

    def __init__(self) -> None:
        self._client = openai_compat.Adapter(
            lambda: float(settings.ollama_timeout_sec), transport=lambda: _reach_gate(None),
        )
        self.signature = _client_signature()
        self._qa_model = llm_endpoint.model("qa")
        self._tool_model = llm_endpoint.model("tool")
        self._ctx_mismatches = {}
        self._tool_think = False
        self._send_think = False
        self._keep_alive = None
        self._send_keep_alive = False

    async def route(
        self, transcript: str, tool_schemas: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """As the base class, and only a tool that was offered: anything
        else (no tool support, a made-up name) is "no tool"."""
        call = await super().route(transcript, tool_schemas)
        if call is None or call["handler"] not in {s.get("name") for s in tool_schemas}:
            return None
        return call

    async def warm_up(self, tool_schemas: list[dict[str, Any]]) -> list[str] | None:
        return []

    async def preload(self, tool_schemas: list[dict[str, Any]]) -> list[str] | None:
        return []


def _client_signature() -> tuple[str, ...]:
    """What a cached client was built for; a change rebuilds it."""
    ep = llm_endpoint.current()
    if ep.kind != llm_endpoint.OPENAI:
        return (llm_endpoint.OLLAMA,)
    return (ep.kind, ep.model, ep.tool_model)


_client: OllamaClient | None = None


def get_ollama_client() -> OllamaClient:
    global _client
    if _client is not None:
        if getattr(_client, "signature", (llm_endpoint.OLLAMA,)) == _client_signature():
            return _client
        _client = None
    if settings.use_stubs:
        _client = OllamaStubClient()
    elif llm_endpoint.active():
        _client = RealOpenAIClient()
    else:
        _client = RealOllamaClient(
            url=settings.ollama_url,
            qa_model=settings.ollama_model,
            tool_model=settings.ollama_tool_model,
        )
    return _client


def reset_ollama_client() -> None:
    """Drop the cached client so the next ``get_ollama_client()`` rebuilds it
    from the current ``settings``. This is the 'reapply' hook for a live
    ``ollama_model`` / ``ollama_tool_model`` switch from the web Models page
    (and for ``ollama_tool_think`` / ``ollama_qa_think`` / ``ollama_keep_alive``
    / ``ollama_num_ctx`` / ``ollama_tool_num_ctx``, bound alongside):
    the RealOllamaClient binds its qa/tool model names at construction, so a
    settings mutation alone wouldn't take — clearing the singleton makes every
    call site (all of which go through ``get_ollama_client()`` per-use) pick up
    the new model without a core restart. Mirrors
    ``tts.reset_tts_client``."""
    global _client
    _client = None


# Backward-compat alias used by existing code.
ollama_client: OllamaClient = OllamaStubClient()  # replaced at startup in main.py
