"""What to say instead, when someone asks for a drop-in or chat mode in
words no direct phrase takes. No model starts either one
(domovoi/model_tools.py), so without this the house would only say it
can't."""

from __future__ import annotations

import re

_LEAD = (
    r"^(?:(?:i (?:want|need|would like)(?: to)?|i'd like to|i wanna|let me) )?"
    r"(?:(?:start|open|do|make|use|put|turn on) (?:me |us )?)?(?:a |an |the |my )?"
)
_DROP_IN_RE = re.compile(
    _LEAD + r"(?:drop(?:ping)?[- ]?in|listen(?:ing)?[- ]?in|intercom|eavesdrop|"
    r"(?:mic|microphone) (?:in|on)|video call)\b"
)
#: The same ask naming a room, in words too loose to act on.
_ROOM_ASK_RE = re.compile(
    r"^(?:check(?: in)? on|listen to|open (?:up )?(?:the |a )?(?:line|channel) to|get me|"
    r"i(?:'d like| want) a word with) (?P<room>.+)\Z"
)
_CHAT_RE = re.compile(_LEAD + r"(?:chat|conversation) mode\b")


def mic_hint(transcript: str) -> str | None:
    """The line to say for ``transcript`` (normalized), or None."""
    from domovoi.config import settings
    from domovoi.dropin_common import pretty_room
    from domovoi.handlers.intercom import _resolve_target_rooms

    if _CHAT_RE.match(transcript):
        if not getattr(settings, "chat_mode_enabled", False):
            return None
        return "To chat, say: let's have a chat."
    named = _ROOM_ASK_RE.match(transcript)
    if named is not None:
        rooms = _resolve_target_rooms(named.group("room").strip())
        if rooms is None or len(rooms) != 1:
            return None
        return f"To listen in or talk, say: drop in on the {pretty_room(rooms[0])}."
    if _DROP_IN_RE.match(transcript):
        return "To drop in, say: drop in on the kitchen, using your room's name."
    return None
