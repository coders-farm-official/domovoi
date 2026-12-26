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

Which model is "remote" is :func:`domovoi.model_place.is_remote`'s answer
and nobody else's.
"""

from __future__ import annotations

import copy
import re
from typing import Any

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
    # Only the room the words were said in, under whatever name an argument
    # gives it.
    return all(
        _room_key(value) == _room_key(room_id)
        for name, value in args.items() if "room" in str(name).lower() and value
    )


#: Said for a call a remote model may not make: never answered by a model,
#: which could answer as if it had been done.
REFUSED_LINE = "I can't do that one with this AI server. Try saying it the direct way."
#: Said in place of a question a remote model's call led to.
NO_QUESTION_LINE = "I need more than that. Say it again with the details."


def without_question(handler_name: str, reply: str) -> str:
    """The reply to a remote model's call, with no question in it: the room
    won't listen for an answer, and the question's words may be the model's.
    Headlines keep what came before the question; anything else is replaced."""
    if handler_name == "news":
        kept = []
        for sentence in re.split(r"(?<=[.!?])\s+", reply.strip()):
            if sentence.rstrip("\"')").endswith("?"):
                break
            kept.append(sentence)
        if kept:
            return " ".join(kept)
    return NO_QUESTION_LINE
