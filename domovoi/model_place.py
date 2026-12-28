"""Where a model request goes. The ONE answer to "is this model somewhere
else?", from the server AND the model a role actually uses; every gate asks
here (domovoi/tests/test_model_place.py keeps it that way).

Roles: ``tool`` (picks tools), ``qa`` (answers), ``vision`` (reads
pictures), ``chat_voice`` (chat voice mode, which has its own address and
model). ``model`` overrides the role's configured name (a chat thread's
own choice).

* :func:`is_remote` — anything but Ollama on this computer running a model
  that is on this computer. A remote model gets fewer tools and never
  reopens a room's microphone (domovoi/model_tools.py, domovoi/router.py).
* :func:`library_ok` — may the photo library, home videos, scanned pages
  and what was read or heard in them go there: this computer or one on the
  home network, and not a cloud model.

A cloud model served by a local Ollama is told two ways: its name
(``-cloud`` / ``:cloud``), and what Ollama says it is (``/api/show``
reports ``remote_host`` / ``remote_model`` for one, under any name). When
Ollama can't say, the model counts as remote.
"""

from __future__ import annotations

import asyncio
import ipaddress
import hashlib
import json
import re
import sys
import logging
import os
import posixpath
import socket
import ssl
import threading
import time
from dataclasses import InitVar, dataclass, replace
from datetime import datetime, timezone
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import httpx
from python_multipart.multipart import MultipartParser, parse_options_header

from domovoi.ollama_address import dialled
from domovoi import config_env_writer, egress, llm_endpoint

log = logging.getLogger(__name__)

_HOST_NAMES = frozenset({"", "localhost", "host.docker.internal", "host.lima.internal", "0.0.0.0"})
_NONLOCAL_BIND = "/proc/sys/net/ipv4/ip_nonlocal_bind"

#: How long what Ollama said about a model stands.
_KNOWN_SEC = 60.0
#: And how long "it couldn't say" does.
_UNKNOWN_SEC = 5.0
#: One whole question to Ollama, and the longest answer read. A request waits
#: this long on a busy house server; a question asked on the event loop (a
#: model on this computer never asked about before) waits less.
_PROBE_TIMEOUT_SEC = 15.0
_LOOP_TIMEOUT_SEC = 2.0
_CONNECT_SEC = 2.5
_PROBE_MAX_BYTES = 2 * 1024 * 1024
#: How long a definite "it runs there, not elsewhere" may stand in for a
#: question that gets no answer: long enough to bridge a restart or update of
#: Ollama, or a busy minute, and no more. It is never used instead of asking.
_STALE_SEC = 300.0

COMPUTER = "computer"
HOME = "home"
INTERNET = "internet"
_said: dict[tuple[str, str], tuple[float, bool | None]] = {}
_asking: set[tuple[str, str]] = set()
#: What a container or VM calls the computer it runs on.
_CONTAINER_NAMES = frozenset({"host.docker.internal", "host.lima.internal"})


def host_of(url: object) -> str | None:
    """The host of a server address as the model libraries read it (no
    ``http://`` needed); "" for no address, None when it can't be read."""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        return urlsplit(text if "://" in text else "http://" + text).hostname or None
    except ValueError:
        return None


def this_computer(host: str) -> bool:
    """Whether ``host``, as written in an address, is this computer:
    ``localhost`` and loopback, an address this computer has, its own name,
    and what a container or VM calls the computer it runs on."""
    host = str(host or "").strip().lower().strip("[]").rstrip(".")
    if host in _HOST_NAMES or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        name = socket.gethostname().lower()
        return bool(name) and host in (name, f"{name}.local")
    if address.is_loopback or address.is_unspecified:
        return True
    try:
        with open(_NONLOCAL_BIND, encoding="ascii") as f:
            if f.read(8).strip() == "1":
                return False  # any address binds there: binding says nothing
    except OSError:
        pass
    # Only an address of this computer's own can be bound.
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
        return True
    except OSError:
        return False


def cloud_name(model: object) -> bool:
    return str(model or "").strip().lower().endswith(("-cloud", ":cloud"))


#: Ollama has no model of that name, so there is nothing to send to.
MISSING = "missing"
#: "No such model", which its listing doesn't bear out: not known.
UNTOLD = "untold"


#: (server, model) pairs whose server answered but couldn't say where the
#: model runs (a proxy without /api/show): an admin is asked about these.
_odd: set[tuple[str, str]] = set()
#: Another kind of server that is up (it lists models) but answers the
#: question with an error: not known, held, and an admin is asked.
_broken: set[tuple[str, str]] = set()


def _probe_timeout() -> float:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _PROBE_TIMEOUT_SEC
    return _LOOP_TIMEOUT_SEC


#: What is said about an address that answers with a redirect.
REDIRECT_LINE = "That address sends Domovoi somewhere else. Use the address it points to."
#: Servers that answered the last question with a redirect.
_moved: set[str] = set()


KEY_LINE = ("The model server refused Domovoi's key or sign-in. Check the API key on the "
            "Models page, or the name and password in the server's address.")
#: Servers that refused the key when last asked: nothing is agreed to for one.
_refused: set[str] = set()


def refused_key(url: object) -> bool:
    return server_id(url) in _refused


def redirected(url: object) -> bool:
    return server_id(url) in _moved


def proxied(url: object) -> bool:
    """Whether a request to the model server at ``url`` may use the
    environment's proxy: only one out on the internet, which is sent nothing
    without consent. One on this computer or a home network is reached
    directly, so its words go where the house was told and nowhere else."""
    host = host_of(url)
    return bool(host) and not this_computer(host) and not egress.is_local_host(host)


def ca() -> ssl.SSLContext | bool:
    """What a model client verifies against: the certificate authority named
    by ``SSL_CERT_FILE`` / ``SSL_CERT_DIR``, else the usual ones. Clients that
    ignore the environment's proxies still honour these."""
    cafile, capath = os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR")
    if not cafile and not capath:
        return True
    try:
        return ssl.create_default_context(cafile=cafile or None, capath=capath or None)
    except (OSError, ssl.SSLError) as e:
        log.warning("SSL_CERT_FILE / SSL_CERT_DIR couldn't be read: %s", type(e).__name__)
        return True


def refuse_ai_off(request: object = None) -> None:
    """Raise (``ai_features.AITurnedOffConnectError``, an ``httpx``
    ``ConnectError``) while AI is off: then nothing at all is asked of a model
    server, a model's name or a listing included. Every way there calls this."""
    from domovoi import ai_features

    if ai_features.turned_off():
        raise ai_features.AITurnedOffConnectError("a request to the language model", request=request)


async def _refuse_ai_off_hook(request: object) -> None:
    refuse_ai_off(request)


def route(url: object) -> dict[str, object]:
    """The httpx arguments for an ``httpx.AsyncClient`` of the model server at
    ``url`` (its hook is a coroutine: not for a sync client). Its requests are
    refused while AI is off."""
    return {"trust_env": proxied(url), "verify": ca(),
            "event_hooks": {"request": [_refuse_ai_off_hook]}}


def _says_no_such_model(status: int, payload: object, model: str) -> bool:
    """Ollama's own answer for a model it doesn't have, naming that model. A
    gateway's "Not Found" is not it."""
    if status != 404 or not isinstance(payload, dict):
        return False
    name = re.escape(model.removesuffix(":latest"))
    return re.fullmatch(rf"""model ['"]{name}(:latest)?['"] not found(, try pulling it first)?""",
                        str(payload.get("error") or ""), re.IGNORECASE) is not None


def _says_no_such_thing(status: int, payload: object) -> bool:
    """An answer that shows there is no such question there: not found, or
    readable JSON that isn't the one. Anything else (refused, a redirect, an
    unreadable body) shows nothing."""
    return status in (404, 405, 501) or (status == 200 and isinstance(payload, dict))


#: A probe answered with a passing error.
_LATER = "later"
#: And one answered only with 500 or 502, which may be every time.
_FAILING = "failing"


def _transient(status: int) -> bool:
    """A status that says "not now" rather than "no such thing"."""
    return status in (408, 429) or (status >= 500 and status != 501)


def _time_left(deadline: float) -> float:
    """What is left of the one time limit a whole question has."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise httpx.ReadTimeout("the model server took too long to answer")
    return left


#: A probe the server refused (401 or 403).
_DENIED = "denied"


def _serves(client: httpx.Client, url: str, headers: dict[str, str],
            extensions: dict[str, object], deadline: float) -> bool:
    """Whether the server answers its own listing with the key in use."""
    with client.stream("GET", url, headers=headers, extensions=extensions,
                       timeout=_time_left(deadline)) as answer:
        return answer.status_code == 200


def _is_ollama(client: httpx.Client, base: str, headers: dict[str, str],
               extensions: dict[str, object], deadline: float) -> bool | str | None:
    """Whether the server answers like an Ollama on its other two questions,
    at the configured base or at the root of that computer and port: True;
    False when it positively isn't one; :data:`_LATER` for a passing error;
    None when that can't be told."""
    address_ = httpx.URL(base)
    later = unreadable = denied = False
    errors: set[int] = set()
    for root in dict.fromkeys((base, str(address_.copy_with(path="/")).rstrip("/"))):
        for path, field in (("/api/version", "version"), ("/api/tags", "models")):
            with client.stream("GET", root + path, headers=headers, extensions=extensions,
                               timeout=_time_left(deadline)) as answer:
                status = answer.status_code
                denied = denied or status in (401, 403)
                if _transient(status):
                    later = True
                    errors.add(status)
                    continue
                payload = _bounded_json(answer, deadline) if status == 200 else None
            if status == 200 and isinstance(payload, dict) and field in payload:
                return True
            unreadable = unreadable or not _says_no_such_thing(status, payload)
    if denied:
        return _DENIED
    if later:
        return _FAILING if errors <= {500, 502} else _LATER
    return None if unreadable else False


def _listed(client: httpx.Client, url: str, headers: dict[str, str],
            extensions: dict[str, object], deadline: float, model: str) -> bool | None:
    """Whether the server's model listing offers ``model``. None when that
    can't be told: unreadable, a row without a name, or only part of the
    list without it. False is taken for "not pulled", and what is asked is
    then sent to the server as to one at home."""
    with client.stream("GET", url, headers=headers, extensions=extensions,
                       timeout=_time_left(deadline)) as answer:
        payload = _bounded_json(answer, deadline) if answer.status_code == 200 else None
    rows, partial = payload, False
    if isinstance(payload, dict):
        if "data" not in payload:
            return None
        rows = [] if payload["data"] is None else payload["data"]  # null: Ollama with no model pulled
        partial = any(payload.get(field) for field in ("has_more", "next", "next_page", "nextPageToken"))
    if not isinstance(rows, list):
        return None
    names = [row.get("id") if isinstance(row, dict) else None for row in rows]
    wanted = model.removesuffix(":latest").casefold()
    if any(isinstance(n, str) and n.removesuffix(":latest").casefold() == wanted for n in names):
        return True
    if partial or any(not isinstance(n, str) or not n for n in names):
        return None
    return False


def _bounded_json(response: httpx.Response, deadline: float) -> object:
    """The answer's JSON, read no further than the probe's limit; None when
    it is longer or isn't JSON."""
    body = b""
    for piece in response.iter_raw():
        body += piece
        if len(body) > _PROBE_MAX_BYTES:
            return None
        _time_left(deadline)
    try:
        return json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return None


#: A server that keeps failing the question while its own listing answers:
#: (how many times, since when). That many, over that long, is not passing.
_unsaid: dict[tuple[str, str], tuple[int, float]] = {}
_UNSAID_TRIES = 3
_UNSAID_SEC = 60.0


def _never_says(key: tuple[str, str], status: int, serving: bool) -> bool:
    """Counts a failure to say. "Starting up", "busy" and "slow down" never
    count, nor does a server whose own listing fails too."""
    if status not in (500, 502) or not serving:
        _unsaid.pop(key, None)
        return False
    count, since = _unsaid.get(key, (0, time.monotonic()))
    _unsaid[key] = (count + 1, since)
    return count + 1 >= _UNSAID_TRIES and time.monotonic() - since >= _UNSAID_SEC


def _other_server_says(client: httpx.Client, key: tuple[str, str], response: httpx.Response,
                       target: str, headers: dict[str, str],
                       extensions: dict[str, object], deadline: float) -> bool | str | None:
    """The answer from a server configured as another kind. A definite one
    is Ollama's. Otherwise only a server that is positively not an Ollama is
    left to its address."""
    status = response.status_code
    payload = None if _transient(status) else _bounded_json(response, deadline)
    _time_left(deadline)
    root = target[: -len("/api/show")]
    _odd.discard(key)
    if status == 200 and isinstance(payload, dict) and "error" not in payload:
        _unsaid.pop(key, None)
        return bool(payload.get("remote_host") or payload.get("remote_model"))
    if _says_no_such_model(status, payload, key[1]):
        _unsaid.pop(key, None)
        # Believed only when its own listing doesn't offer the model either: a
        # server that answers /api one way and serves /v1 another won't say.
        listed = _listed(client, root + "/v1/models", headers, extensions, deadline, key[1])
        if listed is False:
            return MISSING
        if listed:
            _broken.add(key)
        return UNTOLD
    if _transient(status):
        # "Not now": asked again, and nothing is agreed to meanwhile. Unless
        # it is every time, while the server otherwise answers.
        serving = status in (500, 502) and _serves(client, root + "/v1/models", headers, extensions, deadline)
        if _never_says(key, status, serving):
            _broken.add(key)
        return None
    kind = _is_ollama(client, root, headers, extensions, deadline)
    _time_left(deadline)
    if kind == _FAILING:
        # The other two questions fail every time: counted like the first.
        if _never_says(key, 500, _serves(client, root + "/v1/models", headers, extensions, deadline)):
            _broken.add(key)
        return None
    _unsaid.pop(key, None)
    if kind == _LATER:
        return None
    if (kind == _DENIED or (kind is not True and status in (401, 403))) and not _serves(
            client, root + "/v1/models", headers, extensions, deadline):
        _refused.add(server_id(key[0]))  # not reached: nothing to agree to
    elif kind is False and _says_no_such_thing(status, payload):
        _odd.add(key)  # positively not an Ollama: judged by its address
    else:
        _broken.add(key)  # it won't say and may be one: an admin is asked
    return None


def ask_ollama(url: str, model: str) -> bool | str | None:
    """What the Ollama at ``url`` says ``model`` is: True for a cloud model,
    False for one on that computer, None when it can't say now. The whole
    question has one time limit, however slowly the server answers."""
    limit = _probe_timeout()
    deadline = time.monotonic() + limit
    answer: list[bool | str | None] = []
    asking = threading.Thread(target=lambda: answer.append(_ask(url, model, deadline)), daemon=True)
    asking.start()
    asking.join(limit + 0.5)
    if not answer:
        # Given up on: what it said last time doesn't judge this time.
        _odd.discard((url, model))
        return None
    return answer[0]


def _ask(url: str, model: str, deadline: float) -> bool | str | None:
    from domovoi import ai_features

    if ai_features.turned_off():
        return None

    base = url if "://" in url else dialled(url)
    key = (url, model)
    _broken.discard(key)
    _refused.discard(server_id(url))
    limit = _probe_timeout()
    # A computer that is off fails fast; a slow answer is still waited for.
    bounds = httpx.Timeout(limit, connect=min(limit, _CONNECT_SEC))
    headers = {"Accept-Encoding": "identity"}
    target = base.rstrip("/") + "/api/show"
    extensions: dict[str, object] = {}
    # Another kind of server may be an Ollama: asked with its own key, and at
    # the very address its requests are dialled at.
    # Read once: the address and the key are one server's.
    saved = llm_endpoint.current()
    other_kind = saved.kind == llm_endpoint.OPENAI and server_id(saved.url) == server_id(base)
    try:
        if other_kind:
            checked = llm_endpoint.check(saved.url, plain_http_ok=saved.plain_http_ok,
                                         internet_ok=saved.internet_ok)
            if saved.api_key:
                headers["Authorization"] = f"Bearer {saved.api_key}"
            if checked.pin:
                address_ = httpx.URL(target)
                headers["Host"] = address_.netloc.decode("ascii")
                extensions["sni_hostname"] = address_.host
                target = str(address_.copy_with(host=checked.pin))
        with httpx.Client(timeout=bounds, trust_env=False, follow_redirects=False, verify=ca()) as client:
            with client.stream("POST", target, json={"model": model}, headers=headers,
                               extensions=extensions) as response:
                status = response.status_code
                if 300 <= status < 400 and not other_kind:
                    _moved.add(server_id(base))
                    return None
                _moved.discard(server_id(base))
                if status in (401, 403) and not other_kind:
                    if not _serves(client, base.rstrip("/") + "/api/tags", headers, extensions, deadline):
                        _refused.add(server_id(url))
                        return None
                # Starting up, or overloaded: ask again later, as for a
                # server that is off.
                if other_kind:
                    return _other_server_says(client, key, response, target, headers, extensions, deadline)
                if status >= 500 or status in (408, 429):
                    # An unchecked "yes" waits for an answer. Errors every
                    # time from a server that otherwise serves count as one
                    # that can't say, so the card is shown again.
                    if _unchecked(model, url):
                        serving = status in (500, 502) and _serves(
                            client, base.rstrip("/") + "/api/version", headers, extensions, deadline)
                        if _never_says(key, status, serving):
                            _broken.add(key)
                    return None
                _unsaid.pop(key, None)
                if status != 200 and not 400 <= status < 500:
                    return None
                body = b""
                for piece in response.iter_raw():
                    body += piece
                    if len(body) > _PROBE_MAX_BYTES:
                        _odd.add(key)  # it answered, with something else
                        return None
                    if time.monotonic() > deadline:
                        return None
    except httpx.TransportError:
        if other_kind:
            _odd.discard(key)  # what it was last time doesn't judge this time
        return None  # off, slow or cut off
    except Exception as e:  # noqa: BLE001 — unknown
        if other_kind:
            _odd.discard(key)
        log.debug("couldn't ask what %s is: %s", model, type(e).__name__)
        return None
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        payload = None
    if _says_no_such_model(status, payload, model):
        # Another server's bare 404 (no such route) says nothing about the
        # model.
        _odd.discard(key)
        return MISSING
    if status != 200 or not isinstance(payload, dict):
        # It answered and can't say (a proxy without /api/show): an admin
        # is asked.
        _odd.add(key)
        return None
    _odd.discard(key)
    return bool(payload.get("remote_host") or payload.get("remote_model"))


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _stubbed() -> bool:
    """Whether a model may be taken on trust: only in the test suite. A
    USE_STUBS left on in a real house doesn't switch the check off."""
    from domovoi.config import settings

    return settings.use_stubs and "pytest" in sys.modules


def _model_state(url: str, model: str, *, wait: bool, offering: bool = False,
                 remembered: bool = False) -> bool | None:
    """Whether ``model`` on the Ollama at ``url`` runs elsewhere (a cloud
    model): True, False, or None when that isn't known (yet). ``wait``: ask
    now rather than answer None while another computer is asked."""
    if cloud_name(model):
        return True

    if not model or _stubbed():
        return False
    from domovoi import ai_features

    if ai_features.turned_off():
        return None  # AI off: nothing at all goes to a model server
    key = (url, model)
    hit = _said.get(key)
    now = time.monotonic()
    # A recent answer stands, except "not elsewhere" for a caller about to
    # send something (``wait``): that one is asked again every time.
    if hit is not None and hit[0] > now and not (wait and hit[1] is False):
        return hit[1]
    host = host_of(url)
    here = host is not None and this_computer(host)
    # ``offering``: only which tools are offered hangs on it, so the event
    # loop never waits; anything that sends asks again (``wait``).
    background = offering and _on_loop()
    # ``remembered``: only what is said first hangs on it, so a server that
    # has answered before isn't waited for again; the send still asks.
    background = background or (remembered and (url, model, "known") in _said)
    if wait or (here and not background):
        return _refresh(url, model)  # always asked; this computer answers in milliseconds
    # Another computer's Ollama isn't waited for on a voice turn: it is asked
    # in the background. Until it answers, only "elsewhere" is believed.
    if key not in _asking:
        _asking.add(key)
        try:
            threading.Thread(target=_refresh, args=(url, model), daemon=True).start()
        except RuntimeError:
            _asking.discard(key)
    known = _said.get((url, model, "known"))
    if known is None:
        return None
    return known[1] if known[1] or (here and background) else None


def _cloud_model(url: str, model: str) -> bool:
    """:func:`_model_state` with unknown counted as elsewhere, for what is
    offered."""
    return _model_state(url, model, wait=False, offering=True) is not False


def _refresh(url: str, model: str) -> bool | None:
    try:
        answer = ask_ollama(url or "http://localhost:11434", model)
        keep = _UNKNOWN_SEC if answer is None or answer in (MISSING, UNTOLD) else _KNOWN_SEC
        if answer == UNTOLD:
            # An earlier "at home" doesn't stand in for this one.
            _said.pop((url, model, "known"), None)
            answer = None
        elif answer == MISSING:
            _said.pop((url, model, "known"), None)
            answer = False  # asked again soon: it may be pulled
        elif answer is not None:
            _said[(url, model, "known")] = (time.monotonic(), answer)
        elif (url, model) in _odd or refused_key(url):
            _said.pop((url, model, "known"), None)
        else:
            # Asked and not answered (slow, starting or off): the last
            # definite answer stands, "not elsewhere" only for a while.
            known = _said.get((url, model, "known"))
            usable = known is not None and (known[1] or time.monotonic() - known[0] <= _STALE_SEC)
            answer = known[1] if usable else None
        _said[(url, model)] = (time.monotonic() + keep, answer)
        return answer
    finally:
        _asking.discard((url, model))


def _ollama_role(role: str, model: str | None) -> tuple[str, str]:
    """(server address, model) of an Ollama role."""
    from domovoi.config import settings

    url = dialled(settings.ollama_url)
    if role == "chat_voice":
        base = str(settings.letta_ollama_base_url or "").rstrip("/").removesuffix("/v1")
        host = host_of(base)
        # Blank, or a container's name for this computer: the house's own
        # address is how this process reaches it.
        if base and host not in _CONTAINER_NAMES:
            url = base
        name = str(model or settings.letta_model or "").removeprefix("ollama/")
        return url, name
    names = {"tool": settings.ollama_tool_model, "qa": settings.ollama_model,
             "vision": settings.ollama_vision_model}
    return url, str(model or names[role] or "").strip()


def is_remote(role: str, model: str | None = None) -> bool:
    """Whether ``role``'s model is anything but one on this computer, run by
    Ollama here."""
    if role != "chat_voice" and llm_endpoint.active():
        return True
    url, name = _ollama_role(role, model)
    if role == "chat_voice":
        from domovoi.config import settings

        # Chat voice mode's own server (Letta) elsewhere is elsewhere.
        letta = host_of(settings.letta_base_url)
        if letta is None or not this_computer(letta):
            return True
    host = host_of(url)
    if host is None or not this_computer(host):
        return True
    return _cloud_model(url, name)


def agent_is_remote(model: object, endpoint: object) -> bool:
    """:func:`is_remote` for a chat voice agent as it was made: it keeps
    the model and address it was created with. Unknown is remote."""
    name = str(model or "").strip().removeprefix("ollama/")
    host = host_of(endpoint)
    if not name or not host or not this_computer(host):
        return True
    url, _ = _ollama_role("chat_voice", name)
    return _cloud_model(url, name)


def placement(role: str, model: str | None = None, *, url: str | None = None,
              wait: bool = True, offering: bool = False, remembered: bool = False) -> str | None:
    """Where what is sent to ``role``'s model ends up: :data:`COMPUTER`,
    :data:`HOME`, :data:`INTERNET`, or None when it can't be told (which
    every gate treats as the internet). ``url`` asks about an Ollama address
    that isn't saved yet. Blocks on DNS, and with ``wait`` on Ollama."""
    if role != "chat_voice" and llm_endpoint.active() and (
        url is None or server_id(url) == server_id(llm_endpoint.current().url)
    ):
        if cloud_name(model or llm_endpoint.model(role)):
            return INTERNET
        asked = url or llm_endpoint.current().url
        host = host_of(asked)
        if not host:
            return None
        if not egress.is_local_host(host):
            return INTERNET
        # A home-looking name can still answer with a public address.
        try:
            where = llm_endpoint.classify(host)[0]
        except llm_endpoint.Refused:
            return INTERNET
        if where == INTERNET:
            return where
        # An Ollama answering as another kind of server says where its model
        # runs: an alias of a cloud model is the internet there too.
        name = model or llm_endpoint.model(role)
        base = asked
        cloud = _model_state(base, name, wait=wait, offering=offering, remembered=remembered)
        if cloud:
            return INTERNET
        if cloud is None and not _cannot_say(name, base):
            return None  # it didn't answer: not known yet
        return where
    server, name = _ollama_role(role, model)
    if url is not None:
        server = url
    host = host_of(server)
    if host is None:
        return None
    here = not host or this_computer(host)
    if role == "chat_voice":
        from domovoi.config import settings

        letta = host_of(settings.letta_base_url)
        if letta is None or (letta and not (this_computer(letta) or egress.is_local_host(letta))):
            return INTERNET
        if _means_its_own_computer(host_of(settings.letta_ollama_base_url)):
            return INTERNET
    if not host or this_computer(host):
        pass
    else:
        if not egress.is_local_host(host):
            return INTERNET
        try:
            if llm_endpoint.classify(host)[0] == llm_endpoint.INTERNET:
                return INTERNET
        except llm_endpoint.Refused as e:
            # A name nothing answers to (a container's) has nowhere to send to.
            if e.code != "unresolved":
                return INTERNET
    cloud = _model_state(server, name, wait=wait, offering=offering, remembered=remembered)
    if cloud is None:
        return None
    if cloud:
        return INTERNET
    if role == "chat_voice":
        from domovoi.config import settings

        here = here and this_computer(host_of(settings.letta_base_url) or "")
    return COMPUTER if here else HOME


def library_state(role: str, model: str | None = None) -> bool | None:
    """:func:`library_ok`, or None while it isn't known."""
    where = placement(role, model)
    return None if where is None else where != INTERNET


def library_ok(role: str, model: str | None = None, *, wait: bool = True,
               offering: bool = False, remembered: bool = False) -> bool:
    """Whether the library, scans and what is in them may go to ``role``'s
    model. Blocks on DNS, and with ``wait`` on Ollama."""
    where = placement(role, model, wait=wait, offering=offering, remembered=remembered)
    return where in (COMPUTER, HOME)


INTERNET_OFF_LINE = (
    "The AI model that is picked runs on the internet, or Domovoi can't tell that it doesn't, and "
    "internet access is turned off. Pick a model that runs at home."
)


UNSURE_LINE = (
    "Internet access is turned off, and Domovoi can't check just now that the AI model runs at home, "
    "so it isn't used."
)
CHAT_VOICE_ONLINE_LINE = (
    "Chat mode's model runs on the internet, or Domovoi can't tell that it doesn't, so chat mode "
    "stays off. Pick a model that runs at home for it."
)


def _means_its_own_computer(host: str | None) -> bool:
    """Whether ``host``, in Letta's configuration, names a computer only
    Letta can see while Letta isn't on this one: its own, which can't be
    asked where its models run."""
    from domovoi.config import settings

    letta = host_of(settings.letta_base_url)
    if not letta or this_computer(letta):
        return False
    if not host or host in _CONTAINER_NAMES or host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        parsed = ipaddress.ip_address(host)
    except ValueError:
        return False  # this house's own network address is this house
    return parsed.is_loopback or parsed.is_unspecified


def agent_is_internet(model: object, endpoint: object) -> bool:
    """A chat voice agent as it was made: whether what is said to it may
    reach the internet. Unknown counts."""
    name = str(model or "").strip().removeprefix("ollama/")
    host = host_of(endpoint)
    if not name or not host or not (this_computer(host) or egress.is_local_host(host)):
        return True
    if _means_its_own_computer(host):
        return True
    url, _ = _ollama_role("chat_voice", name)
    # Judged where the agent sends: a container's name for this computer, or
    # the very server in use. Another address is not asked about elsewhere.
    if host in _CONTAINER_NAMES:
        # This computer, seen from a container: only if the server in use is
        # here too, on the same port.
        used = address(url)
        if used is None or not this_computer(used[0]) or used[1] != (address(endpoint) or ("", 0))[1]:
            return True
    elif address(endpoint) != address(url):
        return True
    return _model_state(url, name, wait=True) is not False


async def chat_voice_refusal() -> str | None:
    """Why chat voice mode may not be used now, or None. Its model is set in
    the server's settings file only, so there is nowhere to agree to one on
    the internet: it isn't used."""

    from domovoi.clients.letta import get_letta_client

    from domovoi.config import settings

    where = await asyncio.to_thread(placement, "chat_voice")
    embedding = str(settings.letta_embedding_model or "")
    if not embedding.startswith("ollama/") or cloud_name(embedding):
        where = INTERNET
    if where in (COMPUTER, HOME):
        made_online = getattr(get_letta_client(), "agents_internet", None)
        if made_online is None or not await made_online():
            return None
        where = INTERNET
    if egress.internet_turned_off():
        return UNSURE_LINE if where is None else INTERNET_OFF_LINE
    return CHAT_VOICE_ONLINE_LINE


def offline_refusal(role: str, model: str | None = None, *, url: str | None = None) -> str | None:
    """With internet access No, the plain reason a model that isn't known to
    run at home isn't used; else None. Blocks."""
    if not egress.internet_turned_off():
        return None

    if _stubbed() and not cloud_name(model or llm_endpoint.model(role)):
        return None
    where = placement(role, model, url=url)
    if where in (COMPUTER, HOME) or (where is None and not unclear(model or llm_endpoint.model(role), url)):
        return None  # can't check: the gate holds the request itself
    return INTERNET_OFF_LINE


def consent(model: str) -> dict[str, str]:
    """What is agreed to before a model that runs on the internet is used."""
    return {
        "code": "model-internet",
        "title": "Send your words out over the internet?",
        "text": "\n\n".join([
            f"The model {model} runs on the internet, not in your home (or Domovoi can't tell that it doesn't).",
            "\u2022 What leaves this computer: what you say and type, with what Domovoi remembers about "
            "whoever is asking, earlier messages in a chat you carry on, and the pictures, videos and "
            "documents you ask about.",
            "\u2022 Who gets it: the company that runs that model. They can read it and keep it, and "
            "Domovoi can't take it back.",
            "\u2022 What it can do: it decides when the house sets timers and reminders, changes your "
            "lists and plays music. It can't start calls, announcements, or anything that listens.",
        ]),
    }


# ─── Consent: nothing leaves the house without it ────────────────────────
#
# THE ONE GATE (owner, 2026-12-26). A model that runs on the internet is sent
# nothing until an admin has agreed to that model on that server: no words,
# memories, chat history, pictures or documents. That includes a model chosen
# before Domovoi asked. Every request that carries a household's data passes
# :func:`require` (the four places that build such a request call it; the
# guard test lists them), so a new caller is covered by using them.
# Agreements are kept in the settings file, which both processes read live.
#
# A "yes" given while the server didn't answer, so Domovoi couldn't check
# where the model runs, is kept marked unchecked (owner, 2026-12-27). It lets
# nothing through by itself. The next time the server answers: the server's
# own word that it is a cloud model, at an address that is at home, is what
# the card said, and the mark comes off; a model at home needs no agreement,
# so it is dropped; anything else shows the card once more, and that answer
# stays.

_AGREED = "llm_internet_agreed"

WAITING_LINE = "An admin needs to agree on the dashboard before I can use the AI."
UNSURE_WAITING_LINE = (
    "I can't check just now where the AI runs, so I haven't sent it anything. Try again in a moment."
)
#: Requests that carry nothing about the household.
_NO_DATA_PATHS = ("/api/tags", "/api/ps", "/api/version", "/api/show", "/api/pull", "/api/delete",
                  "/v1/models")


def model_name(model: object, *, exact: bool | None = None) -> str:
    """A model's identity, however Ollama lets it be written ("x",
    "x:latest", "library/x", "registry.ollama.ai/library/x")."""
    if llm_endpoint.active() if exact is None else exact:
        return str(model or "").strip()  # another server's names are exact
    short = str(model or "").strip().lower().removeprefix("registry.ollama.ai/").removeprefix("library/")
    return short.removesuffix(":latest")


def address(url: object) -> tuple[str, int] | None:
    """The (host, port) a URL reaches, however it is written: the scheme's
    port when none is given, lower case, no trailing dot, and every way of
    writing this computer's loopback as "localhost". The one normaliser:
    consent, AI-off and direct routing all compare by it."""
    text = str(url or "").strip()
    if "://" not in text:
        text = dialled(text)  # only a configured address is written so
    try:
        parts = urlsplit(text)
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return None
    if not host.isascii():
        try:  # as a request's own address has it (punycode)
            host = httpx.URL(f"http://{host}").raw_host.decode("ascii")
        except (httpx.InvalidURL, UnicodeError):
            pass
    try:
        ip = ipaddress.ip_address(host)
        host = "localhost" if ip.is_loopback else ip.compressed
    except ValueError:
        if host == "ip6-localhost" or host.endswith(".localhost"):
            host = "localhost"
    return host, port


def _segments(path: str) -> list[str]:
    """A URL path's parts, percent-decoding first, with "//", "." and ".."
    resolved."""
    return [p for p in posixpath.normpath("/" + unquote(path)).split("/") if p]


def under(url: object, server: object) -> bool:
    """Whether the request ``url`` lies under ``server``'s path (every path
    does when it has none): ``/ollama`` covers ``/ollama/api/…``, not
    ``/ollamax`` or ``/other``. The host and port are :func:`address`'s."""
    try:
        asked = urlsplit(str(url)).path
        text = str(server)
        prefix = _segments(urlsplit(text if "://" in text else "http://" + text).path)
    except ValueError:
        return True  # can't tell: judged as the model server
    spellings = [_segments(asked)]
    if "%" in asked:  # a server that doesn't decode it sees it as written
        spellings.append([p for p in asked.split("/") if p])
    return any(parts[: len(prefix)] == prefix for parts in spellings)


def server_id(url: object) -> str:
    """A model server's identity: scheme, :func:`address` and any path
    before the API's own."""
    text = str(url or "").strip()
    if "://" not in text:
        text = dialled(text)
    where = address(text)
    if where is None:
        return text
    parts = urlsplit(text)
    path = "".join("/" + p for p in _segments(parts.path))
    host = f"[{where[0]}]" if ":" in where[0] else where[0]
    return f"{parts.scheme.lower()}://{host}:{where[1]}{path}"


def server_url() -> str:
    """The server answering now."""
    from domovoi.config import settings

    return llm_endpoint.current().url if llm_endpoint.active() else dialled(settings.ollama_url)


def _agreement(model: str, url: str) -> str:
    return f"{model_name(model)}@{server_id(url)}"


def _kept() -> dict[str, tuple[str, str, bool]]:
    """{agreement: (when, who, unchecked)} as the settings file holds it."""
    from domovoi.config_env_writer import get_value

    try:
        entries = str(get_value(_AGREED) or "").split()
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    out = {}
    for entry in entries:
        key, when, who, *marks = [*entry.split("|"), "", ""]
        # Percent-encoded, so a model name with a space in it can't split.
        out[unquote(key)] = (when, unquote(who), "u" in marks)
    return out


def _keep(kept: dict[str, tuple[str, str, bool]]) -> None:
    from domovoi.config_env_writer import write_env_values

    write_env_values({_AGREED: " ".join(
        f"{quote(key, safe='@:/.-_')}|{when}|{quote(who, safe='')}{'|u' if unchecked else ''}"
        for key, (when, who, unchecked) in sorted(kept.items()))})


def _agreements() -> set[str]:
    """What is agreed to and counts: not what is still marked unchecked."""
    return {key for key, (_when, _who, unchecked) in _kept().items() if not unchecked}


def _unchecked(model: str, url: str) -> bool:
    entry = _kept().get(_agreement(model, url))
    return bool(entry and entry[2])


def _address_is_home(url: str) -> bool:
    host = host_of(url)
    if host is None:
        return False
    if not host or this_computer(host):
        return True
    if not egress.is_local_host(host):
        return False
    try:
        return llm_endpoint.classify(host)[0] != llm_endpoint.INTERNET
    except llm_endpoint.Refused:
        return False


def _server_said_cloud(model: str, url: str) -> bool:
    server = server_id(url)
    return any(key[1] == model and said[1] is True and server_id(key[0]) == server
               for key, said in list(_said.items()))


def _ask_afresh(model: str, url: str) -> None:
    """Forget what the server said about ``model`` without settling it, so
    that a "yes" given now is not taken as checked on an old "can't say"."""
    server = server_id(url)
    for key in [k for k in list(_odd) if k[1] == model and server_id(k[0]) == server]:
        _odd.discard(key)
        _said.pop(key, None)


def agreement_marks() -> set[tuple[str, bool]]:
    """(key, unchecked) of every agreement, for telling what a save added."""
    return {(key, entry[2]) for key, entry in _kept().items()}


def _settle_unchecked(model: str, url: str, where: str | None) -> bool:
    """An unchecked agreement meets ``where``, just found. True when it is
    now confirmed. Unknown leaves it as it is."""
    if where is None or not _unchecked(model, url):
        return False
    at_home = where in (COMPUTER, HOME)
    if not at_home and not (_address_is_home(url) and _server_said_cloud(model, url)):
        return False  # not what the card showed, or not the server's own word
    key = _agreement(model, url)
    try:
        with config_env_writer.LOCK:
            kept = _kept()
            entry = kept.get(key)
            if entry is None or not entry[2]:
                return False  # withdrawn or answered meanwhile
            if at_home:
                del kept[key]
            else:
                kept[key] = (entry[0], entry[1], False)
            _keep(kept)
    except (OSError, ValueError) as e:
        log.warning("couldn't keep what a model check found: %s", type(e).__name__)
    return not at_home


def agreement_rows() -> list[dict[str, str]]:
    """What admins have agreed to, for the Models page."""
    rows = []
    for key, (when, who, _unchecked_one) in sorted(_kept().items()):
        model, _, server = key.partition("@")
        rows.append({"key": key, "model": model, "server": server, "when": when, "who": who})
    return rows


def remember_agreed(models: list[str], *, url: str | None = None, who: str = "") -> None:
    """Keep the agreement for ``models`` on the server at ``url`` (default:
    the one in use). Raises when the settings file can't be written."""
    server = url if url is not None else server_url()
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    with config_env_writer.LOCK:
        kept = _kept()
        new = [key for key in (_agreement(m, server) for m in models if m) if key not in kept or kept[key][2]]
        if new:
            _keep({**kept, **{key: (when, who, False) for key in new}})


def withdraw(key: str) -> bool:
    """Take an agreement back: nothing more is sent from the next request."""
    with config_env_writer.LOCK:
        kept = _kept()
        if kept.pop(key, None) is None:
            return False
        _keep(kept)
    return True


#: Said when a "yes" is for something other than what is configured now.
AGREEMENT_CHANGED_LINE = ("The model or its server changed, or couldn't be checked, so nothing was agreed to. "
                          "Reload the page, read the question again and answer it.")


def asked_keys() -> set[str]:
    """The ``model@server`` of every question on screen now."""
    return {m["ask"]["key"] for m in internet_models() if "ask" in m}


def answerable_keys() -> set[str]:
    """What a "yes" may name: the questions now, and what is already agreed."""
    return asked_keys() | _agreements()


def remember_keys(keys: list[str], *, who: str = "", unchecked: bool = False) -> None:
    """Keep the agreement for exactly the ``model@server`` keys a card showed,
    whatever is configured by the time they arrive. ``unchecked``: the server
    didn't answer, so it is marked to be looked at again. A "yes" already
    checked is never marked. Raises when the settings file can't be
    written."""
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    with config_env_writer.LOCK:
        kept = _kept()
        new = [key for key in keys if key and (key not in kept or (kept[key][2] and not unchecked))]
        if new:
            _keep({**kept, **{key: (when, who, unchecked) for key in new}})


def agreed(model: str, url: str | None = None) -> bool:
    """Whether an admin agreed to send the house's data to ``model`` on the
    server at ``url`` (default: the one in use). Either changing asks again."""
    return _agreement(model, url if url is not None else server_url()) in _agreements()


def _cannot_say(model: str, url: str) -> bool:
    """Whether the server answered that it has no such question: another kind
    of server, judged by its address."""
    server = server_id(url)
    return any(m == model and server_id(u) == server for u, m in list(_odd))


def unclear(model: str, url: str | None = None) -> bool:
    """Whether the server answered and still couldn't say where ``model``
    runs."""
    server = server_id(url if url is not None else server_url())
    return any(m == model and server_id(u) == server for u, m in [*_odd, *_broken])


def refusal_for(model: str, url: str | None = None) -> str | None:
    """Why nothing about the household may go to ``model`` on the server at
    ``url`` now, or None when it may. Unknown counts as not. Blocks."""
    name = str(model or "").strip()
    if name and not egress.internet_turned_off() and agreed(name, url):
        return None  # agreed to: nothing to ask anyone about
    where = None
    if name:
        other = url is not None and server_id(url) != server_id(server_url())
        where = placement("qa", name, url=url if (other or not llm_endpoint.active()) else None)
    at = url if url is not None else server_url()
    if where in (COMPUTER, HOME):
        _settle_unchecked(name, at, where)
        return None
    if egress.internet_turned_off():
        return UNSURE_LINE if where is None else INTERNET_OFF_LINE
    # (agreed again: another request may have confirmed it while this one asked)
    if name and (_settle_unchecked(name, at, where) or agreed(name, at)):
        return None
    if where is None and redirected(url if url is not None else server_url()):
        return REDIRECT_LINE
    if where is None and refused_key(url if url is not None else server_url()):
        return KEY_LINE
    if where is None and not unclear(name, url):
        return UNSURE_WAITING_LINE
    return WAITING_LINE


def consent_refusal(role: str, model: str | None = None) -> str | None:
    """:func:`refusal_for` for the model doing ``role``; None when no model
    does it (there is nowhere to send, and that is its own message). Blocks."""
    name = model or llm_endpoint.model(role)
    why = refusal_for(name) if name else None
    # "Can't check right now" isn't a refusal to show anyone: the request
    # itself is held by the gate, as a server that isn't answering.
    return None if why in (UNSURE_WAITING_LINE, UNSURE_LINE, REDIRECT_LINE, KEY_LINE) else why


def waiting_line(role: str) -> str | None:
    """:data:`WAITING_LINE` when ``role``'s model is known to be on the
    internet and nobody has agreed to it, else None. For saying so before
    anything is tried (an unreachable server is its own message). Blocks."""
    name = llm_endpoint.model(role)
    if not name or egress.internet_turned_off() or agreed(name):
        return None
    # Without waiting on another computer: a switched-off one doesn't slow
    # every turn, and the request itself asks (L1). Nor on one that stopped
    # answering after it was judged: the gate waits for it once, not twice.
    where = placement(role, wait=False, remembered=True)
    if role != "chat_voice" and (_settle_unchecked(name, server_url(), where) or agreed(name)):
        return None
    if where == INTERNET or (where is None and unclear(name)):
        return WAITING_LINE
    if where is None and redirected(server_url()):
        return REDIRECT_LINE  # said instead of "can't reach"
    if where is None and refused_key(server_url()):
        return KEY_LINE
    return None


class ModelUnchecked(httpx.ConnectError):
    """Where the model runs can't be asked right now (the server is off,
    slow or starting): the same to a caller as a server that isn't answering."""


class ModelWaiting(httpx.ConnectError):
    """A request :func:`require` stopped before it left: callers that only
    handle transport errors treat the model as not reachable."""


async def require(model: str, url: str | None = None) -> None:
    """Raise :class:`ModelWaiting` unless the household's data may go to
    ``model`` on the server at ``url`` now."""
    why = await asyncio.to_thread(refusal_for, model, url)
    if why in (REDIRECT_LINE, KEY_LINE):
        raise ModelUnchecked(why)
    if why in (UNSURE_WAITING_LINE, UNSURE_LINE):
        raise ModelUnchecked("the model server can't be asked right now")
    if why is not None:
        raise ModelWaiting(why)


def held_already(model: str, url: str) -> None:
    """Raise now what :func:`judge` is sure to raise, from what is already
    known and without asking anyone: for a caller about to wait in a queue."""
    from domovoi import ai_features

    if ai_features.turned_off():
        raise ai_features.AITurnedOffConnectError("a request to the language model")
    host = host_of(url)
    known = _said.get((url, model, "known"))
    elsewhere = cloud_name(model) or bool(known and known[1]) or bool(
        host and not this_computer(host) and not egress.is_local_host(host)
    )
    if not elsewhere:
        return
    if egress.internet_turned_off():
        raise ModelWaiting(INTERNET_OFF_LINE)
    # An unchecked "yes" is settled by the gate itself, so not judged here.
    if not agreed(model, url) and not _unchecked(model, url):
        raise ModelWaiting(WAITING_LINE)


def carries_data(path: str) -> bool:
    while "//" in path:
        path = path.replace("//", "/")
    path = path.rstrip("/")
    return bool(path) and not path.endswith(_NO_DATA_PATHS)


# ─── The judged target ───────────────────────────────────────────────────
#
# A client that sends the house's content takes a :class:`JudgedTarget` and
# builds its request from it. Only :func:`judge` makes one, after the consent
# rules allowed exactly that model at exactly that base address, so what was
# judged is what is dialled. No server is ever worked out from a request's URL.

_MINT = object()

OLLAMA_KIND = "ollama"
OPENAI_KIND = "openai"


@dataclass(frozen=True)
class JudgedTarget:
    """``model`` at ``base``, allowed now. ``base`` is the exact address the
    client dials; its API paths are added to it. ``endpoint``: another kind
    of server's key and settings."""

    kind: str
    base: str
    model: str
    endpoint: llm_endpoint.Endpoint | None = None
    mint: InitVar[object] = None

    def __post_init__(self, mint: object) -> None:
        if mint is not _MINT:
            raise TypeError("only the gate (model_place.judge) makes a JudgedTarget")

    def url(self, path: str) -> str:
        return self.base.rstrip("/") + path

    def covers(self, url: object) -> bool:
        """Whether ``url`` is a request to this target's server."""
        return address(url) == address(self.base) and under(url, self.base)


async def judge(
    model: str, *, base: str | None = None, endpoint: llm_endpoint.Endpoint | None = None,
) -> JudgedTarget:
    """The target ``model`` may be sent to, or raise: :class:`ModelWaiting`
    (not agreed to, or internet No), :class:`ModelUnchecked` (its server can't
    be asked now), or AI turned off. ``base``: an Ollama address as its client
    dials it (default: the configured one); ``endpoint``: another kind of
    server (default: the one in use, if one is)."""
    from domovoi import ai_features

    if ai_features.turned_off():
        raise ai_features.AITurnedOffConnectError("a request to the language model")
    if base is None and endpoint is None and llm_endpoint.active():
        endpoint = llm_endpoint.current()
    if endpoint is not None:
        # The one canonical base: the question, the send and the agreement
        # are all built from it.
        try:
            base = llm_endpoint.normalize_url(endpoint.url)
        except llm_endpoint.Refused as e:
            from domovoi.clients import openai_compat

            raise openai_compat.Blocked(e) from None
        kind, endpoint = OPENAI_KIND, replace(endpoint, url=base)
        # An address Domovoi may not use at all is said first: there would be
        # nothing for an admin to agree to.
        from domovoi.clients import openai_compat

        try:
            await asyncio.to_thread(
                llm_endpoint.check, base, plain_http_ok=endpoint.plain_http_ok,
                internet_ok=endpoint.internet_ok, home_only=endpoint.home_only, canonical=True,
            )
        except llm_endpoint.Refused as e:
            raise openai_compat.Blocked(e) from None
    else:
        kind, base = OLLAMA_KIND, base or dialled(settings_url())
    await require(model, base)
    refuse_ai_off()  # switched off while the question was out
    return JudgedTarget(kind, base, model, endpoint, mint=_MINT)


def settings_url() -> str:
    from domovoi.config import settings

    return str(settings.ollama_url or "")


def judged_mark(request: httpx.Request, content: bytes) -> str:
    """What of a request was judged: changed afterwards, it is judged again."""
    return f"{request.method} {request.url} {hashlib.sha256(content).hexdigest()}"


#: The fields of a request the gate reads, which Ollama matches whatever
#: their capitals: only the plain spelling is let through.
_READ_FIELDS = frozenset({"model", "messages", "prompt", "images", "tools", "options"})


def _request_fields(content: bytes) -> object:
    """``content`` as the model server will read it, or raise: one JSON value,
    no name twice, none of the gate's names in other capitals."""

    def pairs(items: list[tuple[str, object]]) -> dict[str, object]:
        if len({name for name, _ in items}) != len(items):
            raise ModelUnchecked("a model request names a field twice")
        return dict(items)

    try:
        body = json.loads(content, object_pairs_hook=pairs)
    except (ValueError, UnicodeDecodeError):
        raise ModelUnchecked("a model request isn't one JSON value") from None
    if isinstance(body, dict) and any(
        name.casefold() in _READ_FIELDS and name not in _READ_FIELDS for name in body
    ):
        raise ModelUnchecked("a model request names a field in capitals")
    return body


_UPLOAD_TYPES = ("multipart/form-data", "application/x-www-form-urlencoded", "application/octet-stream")
#: Where each kind of server takes a file.
_UPLOAD_PATHS = {
    OLLAMA_KIND: ("/api/blobs/", "/v1/audio/transcriptions"),
    OPENAI_KIND: ("/v1/audio/transcriptions", "/v1/audio/translations", "/v1/files"),
}


def _form_models(content_type: str, content: bytes) -> list[str] | None:
    """The values of the form fields named exactly ``model``, by the web
    stack's own parser; None when it can't read the body through."""
    boundary = parse_options_header(content_type)[1].get(b"boundary")
    if not boundary:
        return None
    field, value, data = bytearray(), bytearray(), bytearray()
    headers: list[tuple[bytes, bytes]] = []
    named: list[str] = []
    state = {"model": False, "ended": False, "unclear": False}

    def header_end() -> None:
        headers.append((bytes(field).lower(), bytes(value)))
        field.clear()
        value.clear()

    def headers_finished() -> None:
        dispositions = [v for k, v in headers if k == b"content-disposition"]
        options = parse_options_header(dispositions[0])[1] if len(dispositions) == 1 else {}
        extended = dispositions and b"*=" in dispositions[0].replace(b"filename*=", b"")
        state["unclear"] = state["unclear"] or b"name" not in options or bool(extended)
        state["model"] = options.get(b"name") == b"model"
        headers.clear()
        data.clear()

    def part_end() -> None:
        if state["model"]:
            named.append(data.decode("utf-8", "replace"))

    try:
        parser = MultipartParser(boundary, {
            "on_header_field": lambda d, a, b: field.extend(d[a:b]),
            "on_header_value": lambda d, a, b: value.extend(d[a:b]),
            "on_header_end": header_end,
            "on_headers_finished": headers_finished,
            "on_part_data": lambda d, a, b: data.extend(d[a:b]) if state["model"] else None,
            "on_part_end": part_end,
            "on_end": lambda: state.update(ended=True),
        })
        parser.write(content)
        parser.finalize()
    except Exception:  # noqa: BLE001 — unreadable
        return None
    return named if state["ended"] and not state["unclear"] else None


def _upload_fields(request: httpx.Request, content: bytes) -> dict[str, str] | None:
    """A file or form upload's model, when the body is one and can't be read
    as JSON (which Ollama does whatever the type says); else None."""
    content_type = request.headers.get("content-type", "")
    kind = content_type.split(";")[0].strip().lower()
    if (kind not in _UPLOAD_TYPES or request.headers.get("content-encoding")
            or content.lstrip()[:1] in (b"{", b"[")):
        return None
    named: list[str] | None = None
    if kind == "multipart/form-data":
        named = _form_models(content_type, content)
    elif kind == "application/x-www-form-urlencoded":
        named = [v for k, v in parse_qsl(content.decode("utf-8", "replace")) if k == "model"]
    if named is None:
        server = OPENAI_KIND if llm_endpoint.active() else OLLAMA_KIND
        path = request.url.path
        known = any(path.endswith(p) or (p.endswith("/") and p in path) for p in _UPLOAD_PATHS[server])
        if not known or (kind == "multipart/form-data" and b"model" in content.lower()):
            raise ModelUnchecked("a model request's upload can't be read")
        named = []
    return _one_model(named)


def _one_model(named: list[str]) -> dict[str, str]:
    if len(set(named)) > 1:
        raise ModelUnchecked("a model request names two models")
    return {"model": named[0]} if named else {}


async def judge_request(request: httpx.Request, base: str | None = None) -> None:
    """Judge an httpx request to the model server at ``base`` (default: the
    request's own host and port): every one with a body, whatever its fields,
    but the listings and model downloads. The request must lie under the
    judged target."""
    if not carries_data(request.url.path):
        return
    content = await request.aread()
    if not content:
        return
    body = _upload_fields(request, content)
    if body is None:
        body = _request_fields(content)
    # A request that names no model (a plugin's usually) is the house's own
    # model for that kind of call, and is judged as that one.
    model = str(body.get("model") or "") if isinstance(body, dict) else ""
    in_address = request.url.params.get_list("model")
    if in_address:  # some servers read it there
        model = _one_model([*in_address, *([model] if model else [])])["model"]
    if base is None:
        base = f"{request.url.scheme}://{request.url.netloc.decode('ascii')}"
    saved = llm_endpoint.current() if llm_endpoint.active() else None
    if saved is not None and server_id(saved.url) == server_id(base):
        target = await judge(model or _house_default(body), endpoint=saved)
    else:
        target = await judge(model or _house_default(body), base=base)
    if not target.covers(str(request.url)):
        raise ModelWaiting(WAITING_LINE)
    request.extensions["domovoi_judged"] = judged_mark(request, content)


def _house_default(body: object) -> str:
    """The house's model for a request like ``body``: pictures the vision
    model, tools the tool model, else the Q&A model."""
    fields = body if isinstance(body, dict) else {}
    role = "vision" if fields.get("images") else "tool" if fields.get("tools") else "qa"
    return llm_endpoint.model(role) or llm_endpoint.model("qa")


def consent_transport(inner: httpx.AsyncBaseTransport, base: str) -> httpx.AsyncBaseTransport:
    """``inner`` behind the gate, for a client built to dial ``base``."""

    class _ConsentTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self._inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            await judge_request(request, base)
            return await self._inner.handle_async_request(request)

        async def aclose(self) -> None:
            await self._inner.aclose()

    return _ConsentTransport()


def earlier_consent(model: str, server: str = "") -> dict[str, str]:
    """What an admin is asked about a model chosen before Domovoi asked."""
    return {
        "code": "model-internet-earlier",
        "title": "Let Domovoi use this model?",
        "text": "\n\n".join([
            f"The model {model}{f' at {server}' if server else ''} runs on the internet, not in your home (or "
            "Domovoi can't tell that it doesn't). Nothing is sent to it until an admin agrees.",
            "\u2022 If you agree: what people say and type, what Domovoi remembers about them, earlier "
            "messages in a chat, and the pictures, documents and videos they attach go to the company that "
            "runs it. They can read and keep them, and Domovoi can't take them back.",
            "\u2022 Until then the AI waits. Timers, music and other direct commands work as before.",
            "\u2022 Or pick a model that runs at home instead.",
        ]),
    }


CANT_CHECK_LINE = ("Domovoi can't check the model server right now, so the AI waits. "
                   "Check that the server is running, then try again.")


def internet_models() -> list[dict[str, str]]:
    """The jobs whose model runs on the internet now, for the notices. None
    of it while AI is off."""
    from domovoi import ai_features
    from domovoi.config import settings

    if ai_features.turned_off():
        return []

    roles = [("tool", "working out commands"), ("qa", "questions"), ("vision", "pictures")]
    if getattr(settings, "chat_mode_enabled", False):
        roles.append(("chat_voice", "chat voice mode"))
    out = []
    for role, label in roles:
        if role == "chat_voice":
            name = str(settings.letta_model or "").removeprefix("ollama/")
        else:
            name = llm_endpoint.model(role)
        if not name:
            continue
        where = placement(role)
        if role != "chat_voice":
            _settle_unchecked(name, server_url(), where)
        if where == INTERNET or (where is None and role != "chat_voice" and unclear(name)):
            entry = {"role": label, "model": name}
            if role == "chat_voice":
                entry["off"] = "chat mode stays off"
                if not cloud_name(name) and _means_its_own_computer(
                        host_of(settings.letta_ollama_base_url)):
                    entry["off"] = ("chat mode stays off. Its server is on another computer: set "
                                    "LETTA_OLLAMA_BASE_URL to a network address, not localhost, and remove "
                                    "the old chat agents")
            elif egress.internet_turned_off():
                entry["off"] = "internet access is turned off"
            else:
                # One reading: what is shown is what a "yes" records.
                url = server_url()
                if not agreed(name, url):
                    ask = earlier_consent(name, server_id(url))
                    if _unchecked(name, url):
                        ask["text"] = ("Someone agreed to this while Domovoi couldn't check the model "
                                       "server, so it asks once more.\n\n" + ask["text"])
                    entry["ask"] = {**ask, "key": _agreement(name, url)}
            out.append(entry)
        elif where is None and role != "chat_voice" and not agreed(name):
            # Held, with nothing to agree to yet: said, with a way to try again.
            out.append({"role": label, "model": name,
                        "check": KEY_LINE if refused_key(server_url()) else CANT_CHECK_LINE})
    return out


def config_consent(changes: dict, confirmed: bool, who: str = "",
                   shown: tuple[str, ...] = ()) -> tuple[dict[str, str], list[dict[str, str]]]:
    """For a settings save: (fields refused with why, the agreements still
    needed) for any model or Ollama address that would newly send words to
    the internet. ``shown``: the ``model@server`` keys of the cards the admin
    said yes to; a "yes" counts only for those. Blocks."""
    from domovoi.config import settings

    from domovoi import ai_features
    from domovoi.config_env_writer import get_value

    fields = {"ollama_model": "qa", "ollama_tool_model": "tool", "ollama_vision_model": "vision"}
    # The address as the next restart reads it: a saved one isn't live yet.
    in_env = next((v for k, v in os.environ.items() if k.upper() == "OLLAMA_URL"), None)
    saved_url = str(in_env or get_value("ollama_url") or settings.ollama_url or "")
    new_url = changes.get("ollama_url")
    url = str(new_url) if new_url is not None else None
    refused: dict[str, str] = {}
    needed: list[dict[str, str]] = []
    if llm_endpoint.active():
        return refused, needed  # these don't apply while another server answers
    for field_name, role in fields.items():
        if field_name not in changes and url is None:
            continue
        name = str(changes.get(field_name, getattr(settings, field_name)) or "").strip()
        if not name:
            continue
        server = url if url is not None else saved_url
        if name == getattr(settings, field_name) and server == saved_url:
            continue
        _ask_afresh(name, server)
        where = placement(role, name, url=server)
        if where in (COMPUTER, HOME):
            continue
        if where is None and ai_features.turned_off():
            continue  # can't ask with AI off, and nothing is sent: the gate asks later
        key = field_name if field_name in changes else "ollama_url"
        if egress.internet_turned_off():
            refused[key] = INTERNET_OFF_LINE
        elif confirmed and _agreement(name, server) in shown:
            try:
                # No answer at all from the server (one that answers "can't
                # say" has been checked as far as it can be).
                remember_keys([_agreement(name, server)], who=who,
                              unchecked=where is None and not _cannot_say(name, server))
            except (OSError, ValueError) as e:
                log.warning("couldn't keep the agreement for a model: %s", type(e).__name__)
        else:
            refused[key] = (f"{name} runs on the internet. Domovoi asks before using it: "
                            "choose it on the dashboard and agree to what it says."
                            + (" If you just did, reload the page and try again." if confirmed else ""))
            agreement = _agreement(name, server)
            if not any(c["key"] == agreement for c in needed):
                card = consent(name)
                card["text"] += f"\n\nThis agrees to: {name} at {server_id(server)}."
                needed.append({**card, "model": name, "key": agreement})
    if url is not None and redirected(url):
        refused["ollama_url"] = REDIRECT_LINE
        needed = []
    return refused, needed
