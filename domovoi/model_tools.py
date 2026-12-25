"""What a language model may start.

Two rules, both checked when the tools are offered to the model AND again
when a call it returns is about to run:

* **No model opens a microphone.** A drop-in (and so a call or a listen-in)
  and chat mode start only from the person's own words matching the house's
  direct phrases, or a tap in the dashboard or app (:data:`MIC_TOOLS`).
  That holds for this house's own Ollama too.
* **A model that isn't Ollama on this computer** (any OpenAI-compatible
  server, an Ollama on another computer, an Ollama cloud model) is offered
  only the low-risk tools and actions in :data:`REMOTE_ALLOWED`, and no
  add-on (plugin) tool. It is someone else's program: it can return any call
  it likes for any words.

"This computer" (:func:`this_computer`) is decided from the address as
written, with no lookup: ``localhost`` and loopback addresses, an address
this computer itself has, its own host name, and the names a container or
virtual machine uses for the computer it runs on (``host.docker.internal``,
``host.lima.internal``: the Mac install).
"""

from __future__ import annotations

import copy
import ipaddress
import socket
from typing import Any

from domovoi import llm_endpoint

#: Tools that open a room's microphone: never a model's to start.
MIC_TOOLS = frozenset({"dropin", "chat_mode"})

#: Tool → the ``action`` values a remote model may use (None: the tool has
#: no action to choose).
REMOTE_ALLOWED: dict[str, frozenset[str] | None] = {
    "timer": frozenset({"create", "status"}),
    "reminder": frozenset({"create", "list"}),
    "clock": None,
    "calculator": frozenset({"arithmetic", "percentage", "unit_convert", "date_math", "tip_split"}),
    "calendar": None,
    "lists": frozenset({"add", "read", "lists"}),
    "news": frozenset({"briefing", "my_news"}),
    "music": frozenset({"play", "pause", "resume", "stop", "next", "previous", "now_playing",
                        "volume_set", "volume_up", "volume_down"}),
    "library": frozenset({"search", "have", "added_recently", "count"}),
    "repeat": None,
    "dismiss": None,
}
#: Arguments a remote model may not fill: they widen what a call reaches
#: (every room, a web search in the model's words).
_REMOTE_BANNED_ARGS: dict[str, frozenset[str]] = {
    "timer": frozenset({"everywhere"}),
    "news": frozenset({"subject", "fetch"}),
    "music": frozenset({"lyrics"}),
}

_HOST_NAMES = frozenset({"", "localhost", "host.docker.internal", "host.lima.internal", "0.0.0.0"})


def this_computer(host: str) -> bool:
    """Whether ``host``, as written in an address, is this computer."""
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
    # Only an address of this computer's own can be bound.
    family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as probe:
            probe.bind((str(address), 0))
        return True
    except OSError:
        return False


def _cloud(model: object) -> bool:
    return str(model or "").strip().lower().endswith(("-cloud", ":cloud"))


def _ollama_elsewhere(url: str) -> bool:
    # "nas:11434" is another computer too: the address needs no http://.
    host = llm_endpoint.host_of(url)
    return host is None or not this_computer(host)


def remote() -> bool:
    """Whether the model that picks tools is anything but Ollama on this
    computer."""
    if llm_endpoint.active():
        return True
    from domovoi.config import settings

    return _cloud(settings.ollama_tool_model) or _ollama_elsewhere(settings.ollama_url)


def chat_voice_remote() -> bool:
    """The same question for chat voice mode (Letta), which has its own
    Ollama address."""
    from domovoi.config import settings

    base = settings.letta_ollama_base_url
    # Blank: compose's own default, the Ollama on this computer.
    if _cloud(settings.letta_model):
        return True
    return _ollama_elsewhere(settings.ollama_url) or (bool(base) and _ollama_elsewhere(base))


def may_offer(handler: Any, *, remote_model: bool) -> bool:
    if handler.name in MIC_TOOLS:
        return False
    if not remote_model:
        return True
    return getattr(handler, "plugin_slug", None) is None and handler.name in REMOTE_ALLOWED


def schema_for(handler: Any, *, remote_model: bool) -> dict:
    """The tool schema to send: for a remote model, without the actions and
    arguments it may not use."""
    if not remote_model:
        return handler.tool_schema
    schema = copy.deepcopy(handler.tool_schema)
    props = (schema.get("parameters") or {}).get("properties") or {}
    for name in _REMOTE_BANNED_ARGS.get(handler.name, ()):
        props.pop(name, None)
    allowed = REMOTE_ALLOWED.get(handler.name)
    enum = (props.get("action") or {}).get("enum")
    if allowed is not None and isinstance(enum, list):
        props["action"]["enum"] = [a for a in enum if a in allowed]
    return schema


def _room_key(name: object) -> str:
    text = " ".join(str(name or "").lower().replace("_", " ").replace("-", " ").split())
    return text.removeprefix("the ").replace(" ", "")


def permitted(handler: Any, args: Any, room_id: str | None, *, remote_model: bool) -> bool:
    """Whether a call a model returned may run."""
    if not may_offer(handler, remote_model=remote_model):
        return False
    if not remote_model:
        return True
    if args is not None and not isinstance(args, dict):
        return False
    args = args or {}
    allowed = REMOTE_ALLOWED[handler.name]
    action = args.get("action")
    if allowed is not None and (not isinstance(action, str) or action not in allowed):
        return False
    if any(args.get(name) for name in _REMOTE_BANNED_ARGS.get(handler.name, ())):
        return False
    # Only the room the words were said in.
    named = args.get("room")
    return not named or _room_key(named) == _room_key(room_id)
