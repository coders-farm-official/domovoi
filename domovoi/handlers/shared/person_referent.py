"""Who "them" is: the person a question just asked about (1.6.0).

"Is Sam home?" then "let them know dinner's ready": the "them" is Sam, so
the message goes where "let Sam know dinner's ready" would send it (the
intercom's person path: the room Sam was last heard in), not to every room.

The referent is read back from the conversation's own recent turns, never
kept anywhere new:

* a phone chat (typed, the chat mic, away chat): the thread's last user
  messages (``chat_messages``), so a question the chat's own model
  answered counts too;
* a room: the room's last turns (``conversation_log`` by room, whatever
  wake started each one).

Short-lived: only the last :data:`LOOKBACK_TURNS` user turns, and only
those from the last :data:`REFERENT_TTL_SEC` seconds. The newest one that
is a question about a person of the household (:data:`PERSON_QUESTION_RE`,
and a name ``house_names`` knows as a person) names the referent. None
of them: there is no referent, and "let them know …" keeps meaning every
room, as before.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from domovoi.handlers.shared import house_names

log = logging.getLogger(__name__)

#: How long ago a question about someone can still be what "them" means.
REFERENT_TTL_SEC = 180
#: How many of the conversation's latest user turns are looked at.
LOOKBACK_TURNS = 4

#: A question about someone: "is Sam home", "where's Sam", "has Sam left",
#: "did Sam eat", "have you seen Sam", "do you know if Sam is up". ``rest``
#: must then START with a person's name (checked against house_names).
PERSON_QUESTION_RE = re.compile(
    r"^(?:(?:so|and|hey|ok|okay|um|uh|oh)[,\s]+)*"
    r"(?:"
    r"(?:is|isn't|was|wasn't|has|hasn't|did|didn't|does|doesn't|will|won't|would|can|could|should)\s+"
    r"|(?:where|when|what|how|why)(?:'s|s| is| was| did| does| will| has| are)\s+"
    r"|(?:have|did|has) (?:you|anyone|anybody|someone|somebody) (?:seen|heard from|heard|talked to|spoken to|"
    r"spoken with)\s+"
    r"|(?:do|does) (?:you|anyone|anybody) know (?:where|if|whether|when) "
    r")(?P<rest>\S.*)\Z"
)


@dataclass(frozen=True)
class Referent:
    """The person "them" points back at: ``person_id``, their stored name,
    and the name as it was said ("Sam")."""

    person_id: int
    stored: str
    said: str


def asks_about(said: str) -> house_names.Target | None:
    """The person a question asks about (``said`` as the router reads it:
    lower case, no closing punctuation), or None."""
    from domovoi.router import normalize_transcript

    m = PERSON_QUESTION_RE.match(normalize_transcript(said or ""))
    if m is None:
        return None
    found = house_names.split_known(m.group("rest"))
    if found is None or found.kind != "person":
        return None
    return found


async def _recent_user_turns(ctx: Any, session: Any) -> list[str]:
    """This conversation's latest user turns, newest first, within the TTL."""
    from sqlalchemy import text

    thread_id = getattr(ctx, "chat_thread_id", None)
    if thread_id is not None:
        rows = (await session.execute(text(
            "SELECT content FROM chat_messages WHERE thread_id = :t AND role = 'user' "
            "AND created_at >= now() - make_interval(secs => :w) ORDER BY id DESC LIMIT :n"
        ), {"t": int(thread_id), "w": REFERENT_TTL_SEC, "n": LOOKBACK_TURNS})).all()
        return [str(r[0] or "") for r in rows]
    room = getattr(ctx, "room_id", None)
    if not room:
        return []
    rows = (await session.execute(text(
        "SELECT user_text FROM conversation_log WHERE room_id = :r "
        "AND at >= now() - make_interval(secs => :w) ORDER BY id DESC LIMIT :n"
    ), {"r": str(room), "w": REFERENT_TTL_SEC, "n": LOOKBACK_TURNS})).all()
    return [str(r[0] or "") for r in rows]


async def recent_person(ctx: Any, session: Any) -> Referent | None:
    """The person a recent question in this conversation asked about, or
    None (see the module docstring)."""
    if session is None:
        return None
    try:
        turns = await _recent_user_turns(ctx, session)
        if not turns:
            return None
        await house_names.refresh(session)
    except Exception as e:  # noqa: BLE001 — then nobody: every room, as before
        log.warning("intercom: couldn't read the recent turns for 'them': %s", type(e).__name__)
        return None
    for said in turns:
        found = asks_about(said)
        if found is not None:
            pid, stored = found.key
            return Referent(int(pid), str(stored), found.said)
    return None


__all__ = ["LOOKBACK_TURNS", "PERSON_QUESTION_RE", "REFERENT_TTL_SEC", "Referent", "asks_about", "recent_person"]
