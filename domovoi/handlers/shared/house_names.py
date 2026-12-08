"""The house's own names, for "tell X …" and "let X know …" (1.5.0).

"Tell the kitchen dinner's ready", "tell Sam that I'm on my way", "tell the
Bassetts we're running late": who X is decides what happens (the intercom,
domovoi/handlers/intercom.py). X is one of:

* a friend house (Friend Houses' own names, handlers/friend_houses.py);
* a room of the house (``rooms``, and every room with a music player,
  ``clients.mpd._room_ports``);
* a person of the household (``people``), announced in the room they were
  last heard in (:func:`last_heard_room`).

A fast path matches on a pattern, which can't read the database, so the
names are kept here (as Friend Houses keeps its friends'): read again in
the background once older than :data:`NAMES_TTL_SEC`, and read fresh by
the handler when it runs (:func:`refresh`).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

#: How long the names below are trusted before a turn asks for them again.
NAMES_TTL_SEC = 60.0
#: How long ago a person's last turn in a room still says where they are.
PRESENCE_WINDOW_SEC = 15 * 60.0
#: The most words a name is taken to have ("the big upstairs guest room").
NAME_MAX_WORDS = 5

_NAMES: dict[str, Any] = {"rooms": {}, "people": {}, "people_multi": {}, "people_all": [], "at": float("-inf"),
                          "task": None}


def fold(phrase: str) -> str:
    """How a name compares: lowercase, no apostrophes, underscores and
    hyphens as spaces, one space between words, no leading "the"."""
    n = (phrase or "").lower().replace("_", " ").replace("-", " ").replace("'", "").replace("’", "")
    n = " ".join(re.sub(r"[^a-z0-9 ]+", " ", n).split())
    return n[4:] if n.startswith("the ") else n


def spoken_name(name: str | None) -> str:
    from domovoi.person_names import spoken_name as _spoken

    return _spoken(name)


def person_form(name: str) -> str:
    """How a person's name compares (1.6.0): :func:`domovoi.person_names.person_key`
    ("Amber Bee" = "Amber B", "Joe Junior" = "Joe Jr")."""
    from domovoi.person_names import person_key

    return person_key(name)


def remember(rooms: list[tuple[str, str]], people: list[tuple[int, str]]) -> None:
    """Keep ``rooms`` (room_id, name) and ``people`` (id, name) as the
    names the patterns know. A person answers to their whole name and to
    their first name when no one else in the house shares it."""
    room_forms: dict[str, str] = {}
    for room_id, name in rooms:
        for form in (fold(room_id), fold(name or "")):
            if form:
                room_forms.setdefault(form, room_id)
    people_forms: dict[str, tuple[int, str]] = {}
    firsts: dict[str, list[tuple[int, str]]] = {}
    for pid, name in people:
        whole = person_form(name or "")
        if not whole:
            continue
        # An exact full name first: "Joe" is Joe, not Joe Jr.
        # The name as replies say it ("Joe Jr", never "Joe Jr.").
        said = spoken_name(name)
        people_forms.setdefault(whole, (int(pid), said))
        firsts.setdefault(whole.split()[0], []).append((int(pid), said))
    for first, who in firsts.items():
        if len(who) == 1:
            people_forms.setdefault(first, who[0])
    # Names that fit more than one person: a whole name two people share
    # ("Joe" and "joe": names compare without case), or a first name
    # several people start with. ``people`` keeps its first match, as
    # before; a caller that must not guess (calls) reads this instead.
    multi: dict[str, list[tuple[int, str]]] = {}
    wholes: dict[str, list[tuple[int, str]]] = {}
    for pid, name in people:
        whole = person_form(name or "")
        if whole:
            wholes.setdefault(whole, []).append((int(pid), spoken_name(name)))
    for form, who in wholes.items():
        if len(who) > 1:
            multi[form] = who
    for first, who in firsts.items():
        if len(who) > 1 and first not in wholes:
            multi[first] = who
    _NAMES["rooms"] = room_forms
    _NAMES["people"] = people_forms
    _NAMES["people_multi"] = multi
    _NAMES["people_all"] = [(int(pid), (name or "").strip()) for pid, name in people if (name or "").strip()]
    # The rooms as Settings names them, for the speech hint (domovoi/stt_hints.py).
    _NAMES["room_names"] = [(name or "").strip() or str(room_id).replace("_", " ") for room_id, name in rooms]


def glued(heard: str) -> list[tuple[int, str]]:
    """The household people a heard word is with a last part speech glued
    on ("Amberby" is Amber B): :func:`domovoi.person_names.glued_people`."""
    from domovoi.person_names import glued_people

    return glued_people(heard, _NAMES.get("people_all") or [])
    _NAMES["at"] = time.monotonic()


async def refresh(session: Any) -> None:
    """Read the rooms and the people again (the handler's own turn)."""
    from sqlalchemy import text

    rooms = (await session.execute(text("SELECT room_id, name FROM rooms"))).all()
    people = (await session.execute(text(
        "SELECT id, name FROM people WHERE name IS NOT NULL AND btrim(name) <> ''"))).all()
    remember([(r[0], r[1]) for r in rooms], [(p[0], p[1]) for p in people])


def refresh_soon() -> None:
    """Stale names are read again in the background; this turn uses what
    is known."""
    if time.monotonic() - _NAMES["at"] < NAMES_TTL_SEC:
        return
    task = _NAMES.get("task")
    if task is not None and not task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def read() -> None:
        try:
            from domovoi.db.session import session_scope

            async with session_scope() as s:
                await refresh(s)
        except Exception as e:  # noqa: BLE001 — the names it had still apply
            log.debug("house names unreadable: %s", e)
            _NAMES["at"] = time.monotonic()

    _NAMES["task"] = loop.create_task(read(), name="house-names")


def _room_forms() -> dict[str, str]:
    """Every room's names, the music players' rooms included."""
    from domovoi.clients import mpd as _mpd

    forms = dict(_NAMES["rooms"])
    for room_id in list(_mpd._room_ports.keys()):
        forms.setdefault(fold(room_id), room_id)
    return forms


def _friend_forms() -> frozenset[str]:
    from domovoi.handlers import friend_houses as fhv

    return frozenset(fold(f) for f in fhv._NAMES["forms"])


def known_names() -> list[str]:
    """The rooms' and friend houses' names this process knows, as said
    (typed_chat.claims_house_action counts them as house words)."""
    return sorted(set(_room_forms()) | _friend_forms())


@dataclass(frozen=True)
class Target:
    """Who a "tell X …" names: ``kind`` "friend", "room" or "person";
    ``key`` the room_id, or the person's (id, name); ``said`` the name as
    said; ``rest`` what follows it."""

    kind: str
    key: Any
    said: str
    rest: str


_KIND_ORDER = {"friend": 0, "room": 1, "person": 2}


def split_known(rest: str) -> Target | None:
    """The friend house, room or person ``rest`` starts with (whole words,
    longest name first; a friend before a room before a person), and what
    follows; None when it starts with no name the house knows."""
    words = (rest or "").split()
    rooms, people, friends = _room_forms(), _NAMES["people"], _friend_forms()
    best: tuple[int, int, Target] | None = None
    for n in range(min(NAME_MAX_WORDS, len(words)), 0, -1):
        head = " ".join(words[:n])
        bare = head.rstrip(",:;.!?")
        form = fold(bare)
        if not form:
            continue
        tail = " ".join(words[n:])
        if head != bare:
            tail = (head[len(bare):].strip() + " " + tail).strip()
        found: list[tuple[str, Any]] = []
        if form in friends:
            found.append(("friend", bare))
        if form in rooms:
            found.append(("room", rooms[form]))
        pform = person_form(bare)
        if pform in people:
            found.append(("person", people[pform]))
        if not found and n == 1:
            # One word speech glued together ("tell Amberby dinner's
            # ready"): Amber B, when she is the only one it can be.
            stuck = glued(bare)
            if len(stuck) == 1:
                found.append(("person", stuck[0]))
        for kind, key in found:
            cand = (n, -_KIND_ORDER[kind], Target(kind, key, bare, tail))
            if best is None or cand[:2] > best[:2]:
                best = cand
        if best is not None:
            break  # the longest name that is one wins
    return best[2] if best is not None else None


async def last_heard_room(session: Any, person_id: int) -> str | None:
    """The room ``person_id`` last spoke in, within the last
    :data:`PRESENCE_WINDOW_SEC`, when it still has a speaker; else None.
    A phone is no room."""
    from sqlalchemy import text

    from domovoi.clients import mpd as _mpd

    row = (await session.execute(text(
        "SELECT room_id FROM intents_log WHERE person_id = :p AND room_id IS NOT NULL "
        "AND room_id NOT LIKE 'phone-%' AND at >= now() - make_interval(secs => :w) "
        "ORDER BY at DESC LIMIT 1"), {"p": person_id, "w": PRESENCE_WINDOW_SEC})).first()
    if row is None:
        return None
    room = str(row[0])
    for known in _mpd._room_ports:
        if fold(known) == fold(room):
            return known
    return None


def room_name(room_id: str) -> str:
    """How a room is said back: its name in the house, else its id."""
    for form, rid in _NAMES["rooms"].items():
        if rid == room_id and form != fold(room_id):
            return form
    return fold(room_id) or room_id


__all__ = [
    "NAMES_TTL_SEC", "PRESENCE_WINDOW_SEC", "Target", "fold", "known_names", "last_heard_room", "refresh",
    "refresh_soon", "remember", "room_name", "split_known",
]
