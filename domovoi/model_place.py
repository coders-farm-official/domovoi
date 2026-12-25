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

import ipaddress
import logging
import socket
import threading
import time
from urllib.parse import urlsplit

from domovoi import egress, llm_endpoint

log = logging.getLogger(__name__)

_HOST_NAMES = frozenset({"", "localhost", "host.docker.internal", "host.lima.internal", "0.0.0.0"})
_NONLOCAL_BIND = "/proc/sys/net/ipv4/ip_nonlocal_bind"

#: How long what Ollama said about a model stands.
_KNOWN_SEC = 60.0
#: And how long "it couldn't say" does.
_UNKNOWN_SEC = 5.0
_PROBE_TIMEOUT_SEC = 1.5
_said: dict[tuple[str, str], tuple[float, bool]] = {}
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


def ask_ollama(url: str, model: str) -> bool | None:
    """What the Ollama at ``url`` says ``model`` is: True for a cloud model,
    False for one on that computer, None when it can't say."""
    import httpx

    base = url if "://" in url else "http://" + url
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT_SEC, trust_env=False, follow_redirects=False) as client:
            response = client.post(base.rstrip("/") + "/api/show", json={"model": model})
        if response.status_code != 200:
            return None
        payload = response.json()
    except Exception as e:  # noqa: BLE001 — unknown
        log.debug("couldn't ask what %s is: %s", model, type(e).__name__)
        return None
    if not isinstance(payload, dict):
        return None
    return bool(payload.get("remote_host") or payload.get("remote_model"))


def _cloud_model(url: str, model: str) -> bool:
    """Whether ``model`` on the Ollama at ``url`` runs elsewhere. Unknown
    counts as elsewhere."""
    if cloud_name(model):
        return True
    from domovoi.config import settings

    if not model or settings.use_stubs:
        return False
    key = (url, model)
    hit = _said.get(key)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]
    host = host_of(url)
    if host is not None and this_computer(host):
        return _refresh(url, model)  # this computer answers in milliseconds
    # Another computer's Ollama is never waited for: what it last said
    # stands (nothing yet: elsewhere) while it is asked again.
    if key not in _asking:
        _asking.add(key)
        threading.Thread(target=_refresh, args=(url, model), daemon=True).start()
    return True if hit is None else hit[1]


def _refresh(url: str, model: str) -> bool:
    try:
        answer = ask_ollama(url or "http://localhost:11434", model)
        cloud = True if answer is None else answer
        _said[(url, model)] = (time.monotonic() + (_UNKNOWN_SEC if answer is None else _KNOWN_SEC), cloud)
        return cloud
    finally:
        _asking.discard((url, model))


def _ollama_role(role: str, model: str | None) -> tuple[str, str]:
    """(server address, model) of an Ollama role."""
    from domovoi.config import settings

    url = str(settings.ollama_url or "")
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


def library_ok(role: str, model: str | None = None) -> bool:
    """Whether the library, scans and what is in them may go to ``role``'s
    model. Blocks on DNS for another kind of server."""
    if role != "chat_voice" and llm_endpoint.active():
        if cloud_name(model or llm_endpoint.model(role)):
            return False
        host = host_of(llm_endpoint.current().url)
        if not host or not egress.is_local_host(host):
            return False
        # A home-looking name can still answer with a public address.
        try:
            return llm_endpoint.classify(host)[0] != llm_endpoint.INTERNET
        except llm_endpoint.Refused:
            return False
    url, name = _ollama_role(role, model)
    host = host_of(url)
    if host is None or (host and not (this_computer(host) or egress.is_local_host(host))):
        return False
    if host and not this_computer(host):
        # A home-looking name can still answer with a public address.
        try:
            if llm_endpoint.classify(host)[0] == llm_endpoint.INTERNET:
                return False
        except llm_endpoint.Refused as e:
            # A name nothing answers to (a container's) has nowhere to send to.
            if e.code != "unresolved":
                return False
    return not _cloud_model(url, name)
