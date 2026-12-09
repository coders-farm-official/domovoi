"""The games hub: players, rooms and the message protocol (no I/O).

Every method here is synchronous and runs on the core's event loop, so
there are no locks: a websocket endpoint feeds :meth:`Hub.receive` and
drains each connection's outbox (``Conn.outbox``, an ``asyncio.Queue``).

Profiles are DEVICE-ONLY: a client introduces itself with its profile in
``hello``; the hub keeps it in memory while that player has a room seat or
a live connection, and never writes it anywhere.

A profile id is semi-secret: with the key it proves who a player is.
Nobody is told another player's id (R7-KINFIELD-4): each table gives every
seat an opaque SEAT ID (``Room.seat_ids``, kept with a by-mail table), and
what a page or a friend house is sent (the room info, every view) names
the other players by it. A player's own id stays as it is in what they
are sent (they know it: reconnects, "your turn"), and so do a friend
house's own players' ids in what goes to that house (older houses find
their players that way). A move that names a seat id is turned back into
the player id before the game sees it, so games, the by-mail log and the
stored rows keep profile ids.

``hello`` also carries the player's KEY, a secret the device made with
the profile (R7-PLG-4). The hub binds a profile id to the key that first
said hello with it and refuses a ``hello`` with that id and any other key while the
player is connected or sitting at a table; the key is never sent to
anyone and only its hash is kept (with a by-mail table's seats, so the
binding outlives a restart). A ``hello`` with no key is given one in
``welcome`` (``key``) to keep.

A game is any object a plugin registers under the ``household-games``
capability (see :class:`GameType`). The hub never imports a game plugin.

Client → server messages (JSON objects, field ``t``):

* ``hello``  {profile: {id, name, color, character?}, key?}  — must come first
* ``games``                                            — list game types
* ``rooms``                                            — list open rooms
* ``create`` {game, options?}                          — make a room, sit in it
* ``join``   {code}
* ``leave``
* ``options`` {options}                                — host, before start
* ``start``                                            — host
* ``act``    {...}                                     — a game move (a
  session's ``apply`` returning False means "nothing to push yet")
* ``rematch``                                          — host, after the end

Server → client: ``welcome``, ``games``, ``rooms``, ``room``, ``view``,
``error`` {message}, ``left``.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
import hmac
import itertools
import logging
import random
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol

log = logging.getLogger(__name__)

ROOM_IDLE_SEC = 15 * 60          # a room nobody is connected to goes away
MESSAGE_MAX = 768 * 1024         # one message from a player: a household page's, or a friend's move filled in
MAIL_LOBBY_SEC = 86_400          # a by-mail table nobody started in a day goes away (an invite's life)
ROOMS_MAX = 200                  # tables the hub holds in all (R7-PLG-1)
MAIL_TABLES_PER_PLAYER = 8       # by-mail tables one player may host
MAIL_TABLES_PER_SOURCE = 16      # ... and one device (its address) may open
CODE_TRIES = 64                  # room codes tried before giving up
TICK_FAILS_MAX = 5               # a table whose tick fails this many times in a row is closed
SEED_BITS = 128                  # a deal's seed: never fewer (R8-MAIN151-2)
PIC_REF_MIN = 8 * 1024           # a picture (data URL) this long or longer goes to a page once, then by reference
PIC_IDS_MAX = 512                # pictures the hub remembers an id for
PIC_IDS_BYTES = 32 * 1024 * 1024  # ... and at most this much of them in all (the oldest go first)
CONN_PICS_MAX = 64               # pictures a page is assumed to still hold (the page keeps 128)
OUTBOX_MAX = 1024                # messages waiting for one slow connection before it is closed
KEY_MIN, KEY_MAX = 16, 128       # a player key's length
KEY_RE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")
TURN_SEC = 90.0                  # a friend house's player quiet this long on their turn: a computer plays for them
TURN_SEC_MAIL = 2 * 86_400       # by mail: anyone quiet for two days on their turn
FINISHED_KEEP_SEC = 3 * 86_400   # a finished by-mail table stays this long, to look back at
CODE_ALPHABET = "BCDFGHJKLMNPQRSTVWXZ"   # no vowels: no accidental words
NAME_MAX = 24
ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}\Z")
# The page's cartoon pictures: the keys of games.jsx ICONS, in order (kit.ICON_IDS;
# test_icons.py keeps the two lists the same). Any other icon is dropped, not
# refused, so an old profile still loads: "constructor" or "__proto__" looked
# up in a plain object broke every other player's room page (security F).
ICON_IDS = ("cat", "fox", "owl", "bear", "frog", "bunny", "penguin", "panda",
            "mouse", "dog", "robot", "ghost", "octopus", "bee", "dragon", "star")
_ICON_SET = frozenset(ICON_IDS)


def clean_icon(raw: Any) -> str | None:
    """One of the kit's icon ids, or None (the page draws the initial)."""
    return raw if isinstance(raw, str) and raw in _ICON_SET else None
CHARACTER_MAX = 192 * 1024       # the character data (creator JSON + a small portrait)
SEAT_ID_PREFIX = "s-"            # an opaque per-table seat id: "s-" + 12 hex (never a profile id: no "s-" ids are minted)
SEAT_ID_RE = re.compile(r"^s-[0-9a-f]{12}\Z")
ALIAS_DEPTH = 16                 # how deep a view or a move is searched for ids


def replay(session: Any, events: list) -> None:
    """Re-apply a by-mail table's changes to a freshly dealt session."""
    t = 0.0
    for ev in events:
        kind = ev[0]
        if kind == "act":
            try:
                session.apply(ev[1], ev[2])
            except ValueError:
                pass                       # it was refused then too
        elif kind == "tick":
            # a tick was logged because a computer moved then: let it move
            # now, whatever pace the game keeps between moves
            t += 1.0
            if hasattr(session, "_next"):
                session._next = 0.0
            session.tick(t)
        elif kind == "left":
            getattr(session, "player_left", lambda _p: None)(ev[1])
        elif kind == "returned":
            getattr(session, "player_returned", lambda _p: None)(ev[1])
    if hasattr(session, "_next"):
        session._next = 0.0                # paced computer players: free to move again


def _is_remote(pid: str) -> bool:
    """A player sitting here from a friend house (link/link.py)."""
    return "|" in pid


def _house_of(pid: str) -> str | None:
    return pid.split("|", 1)[0] if _is_remote(pid) else None


def _swap_ids(value: Any, names: dict, depth: int = 0) -> Any:
    """``value`` with every string (and object key) that is one of
    ``names``' keys replaced by its value."""
    if not names or depth > ALIAS_DEPTH:
        return value
    if isinstance(value, str):
        return names.get(value, value)
    if isinstance(value, dict):
        return {(names.get(k, k) if isinstance(k, str) else k): _swap_ids(v, names, depth + 1)
                for k, v in value.items()}
    if isinstance(value, list):
        return [_swap_ids(v, names, depth + 1) for v in value]
    return value


class GameError(ValueError):
    """A move or request the rules refuse; sent back as ``error``."""


class GameTaken(GameError):
    """``hello`` with a profile id another key holds (sent with
    ``code: "profile_taken"``: the page makes itself a fresh id)."""


class GameSession(Protocol):
    finished: bool

    def apply(self, player_id: str, payload: dict) -> None: ...
    def view(self, player_id: str | None) -> dict: ...


class GameType(Protocol):
    """What a game plugin registers (duck-typed; optional members noted).

    ``id``, ``name``, ``plugin`` (the slug whose dashboard script renders
    it: ``window.DomovoiPlugins[plugin].games[id]``), ``min_players``,
    ``max_players``, ``description``, optional ``options`` (a list of
    ``{key, label, choices, default}``), and ``create(players, options,
    seed) -> GameSession``, and ``takes_pictures`` (True for a game whose
    moves carry pictures, a drawing game's: only then are a friend house's
    picture references filled in; for any other game they become "").
    A session may also define ``tick(now) ->
    bool`` (True: views changed), ``tick_hz`` (a real-time game: the hub
    ticks this often while it runs) and ``player_left(player_id)``.

    Player ids and seat ids (R7-KINFIELD-4): a session sees profile ids;
    players see each other as seat ids. The hub turns ANY string in a move
    that equals a seat id back into that player's id, free text included,
    and a view swaps an id back only where it is the same whole string. So
    echo a player's text unchanged, and keep player ids out of free text:
    never build a sentence around an id, or cut or re-case one (put the id
    in its own field and let the page write the name). Otherwise a
    profile id could show to the table."""

    id: str
    name: str
    plugin: str
    min_players: int
    max_players: int

    def create(self, players: list[dict], options: dict, seed: int) -> GameSession: ...


@dataclass
class Conn:
    id: int
    outbox: "asyncio.Queue[dict]"
    player: str | None = None
    source: str | None = None                     # the device's address (per-device caps)
    dead: bool = False                            # its outbox filled: the socket is closed
    sent_pics: "OrderedDict[str, None]" = field(default_factory=lambda: OrderedDict())  # picture ids this page holds

    def put(self, msg: dict) -> None:
        """Queue a message; a client too slow to take them is cut off
        rather than letting its queue grow without bound (R7-PLG-1)."""
        if self.dead:
            return
        try:
            self.outbox.put_nowait(msg)
        except asyncio.QueueFull:
            self.dead = True


@dataclass
class Profile:
    id: str
    name: str
    color: str
    character: Any = None
    icon: str | None = None

    def public(self) -> dict:
        return {"id": self.id, "name": self.name, "color": self.color, "icon": self.icon,
                "character": self.character}


@dataclass
class Room:
    code: str
    game: Any
    host: str
    seats: list[str] = field(default_factory=list)   # player ids, in seat order
    options: dict = field(default_factory=dict)
    session: GameSession | None = None
    idle_since: float | None = None
    last_change: float = 0.0                      # when the views last changed
    afk: set = field(default_factory=set)         # remote players a computer is playing for
    dealing: dict | None = None                   # a fair deal being agreed with friend houses
    deal: dict | None = None                      # its secrets, revealed when the game ends
    revealed: bool = False
    mode: str = "live"                            # "live", or "mail": moves over days, kept across restarts
    seed: int | None = None
    events: list = field(default_factory=list)    # by mail: every change since the deal, to replay
    resigned: set = field(default_factory=set)    # by mail: players who got up (a computer plays their seat)
    last_change_wall: float = 0.0                 # wall clock, for by-mail timers
    source: str | None = None                     # the device that opened it (per-device caps)
    tick_fails: int = 0                           # ticks failed in a row (TICK_FAILS_MAX closes it)
    pushed_state: str = "lobby"                   # the state the views were last pushed in
    seat_ids: dict = field(default_factory=dict)  # player id -> opaque seat id, for as long as the table lasts

    @property
    def state(self) -> str:
        if self.session is None:
            return "lobby"
        return "finished" if getattr(self.session, "finished", False) else "playing"


def clean_profile(raw: Any) -> Profile:
    if not isinstance(raw, dict):
        raise GameError("hello needs a profile")
    pid = str(raw.get("id") or "")
    if not ID_RE.match(pid):
        raise GameError("profile id must be 8-64 letters, digits, - or _")
    name = " ".join(str(raw.get("name") or "").split())[:NAME_MAX]
    if not name:
        raise GameError("a profile needs a name")
    color = str(raw.get("color") or "#888888")
    if not COLOR_RE.match(color):
        color = "#888888"
    character = raw.get("character")
    if character is not None:
        import json

        if len(json.dumps(character)) > CHARACTER_MAX:
            raise GameError("character data is too large")
    return Profile(pid, name, color, character, clean_icon(raw.get("icon")))


def secrets_token() -> str:
    import secrets

    return secrets.token_urlsafe(24)


def secrets_hex(n: int) -> str:
    import secrets

    return secrets.token_hex(n)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def clean_key(raw: Any) -> str | None:
    """A player key as a client sends it, or None when there is none."""
    if raw is None or raw == "":
        return None
    if (not isinstance(raw, str) or not KEY_MIN <= len(raw) <= KEY_MAX
            or not set(raw) <= KEY_RE_CHARS):
        raise GameError(f"a player key is {KEY_MIN}-{KEY_MAX} letters, digits, - or _")
    return raw


class Hub:
    def __init__(
        self,
        games: Callable[[], Iterable[Any]],
        *,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
        rng: random.Random | None = None,
        store: Any = None,
    ) -> None:
        self._games = games
        self.clock = clock
        self.wall = wall
        self.store = store                     # keeps by-mail tables (store.py)
        self.rng = rng or random.Random()
        self._seed_rng = rng                   # a test's own, for repeatable deals
        self.conns: dict[int, Conn] = {}
        self.profiles: dict[str, Profile] = {}
        self.rooms: dict[str, Room] = {}
        self.seat_of: dict[str, str] = {}      # player id → room code ("@house|code": a friend's table)
        self.keys: dict[str, str] = {}         # our player id → hash of their key (R7-PLG-4)
        self._pic_ids: "OrderedDict[str, str]" = OrderedDict()   # picture data URL → its id (newest last)
        self._pic_bytes = 0                                      # total length of the URLs held there
        self._pic_next = itertools.count(1)
        # Picture ids are "<this start>-<n>": a page that outlived a server
        # restart can't match an id from before it to a different picture.
        self._pic_epoch = secrets_token()[:8]
        # By-mail tables put aside after failing (their saved rows are kept):
        # code → {"host", "source"}; they still count toward the table limits
        # and their codes aren't handed out again until a restart reloads them.
        self.paused: dict[str, dict] = {}
        self._ids = itertools.count(1)
        self.link: Any = None                  # Play Online (link/link.py), when Friend Houses is there
        self._games_sent: list | None = None   # the game list pages were last sent

    def attach_link(self, link: Any) -> None:
        self.link = link

    # ── game catalogue ────────────────────────────────────────────────
    def game_types(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for g in self._games():
            out.setdefault(g.id, g)
        return out

    @staticmethod
    def describe(g: Any) -> dict:
        return {
            "id": g.id, "name": g.name, "plugin": g.plugin,
            "min_players": g.min_players, "max_players": g.max_players,
            "description": getattr(g, "description", ""),
            "options": getattr(g, "options", []),
            "online": bool(getattr(g, "online", False)),
            "by_mail": bool(getattr(g, "online", False) and getattr(g, "by_mail", True)),
            "max_friend_houses": getattr(g, "max_friend_houses", None),
        }

    # ── connections ───────────────────────────────────────────────────
    def connect(self, source: str | None = None) -> Conn:
        conn = Conn(next(self._ids), asyncio.Queue(maxsize=OUTBOX_MAX), source=source)
        self.conns[conn.id] = conn
        return conn

    def disconnect(self, conn: Conn) -> None:
        self.conns.pop(conn.id, None)
        if conn.player and not self._connected(conn.player):
            code = self.seat_of.get(conn.player)
            if code and code in self.rooms:
                self._push_room(self.rooms[code])
            elif conn.player not in self.seat_of and not any(
                    conn.player in r.seats for r in self.rooms.values()):
                self.profiles.pop(conn.player, None)

    def _connected(self, player: str) -> bool:
        if _is_remote(player):
            return self.link is not None
        return any(c.player == player for c in self.conns.values())

    def _send(self, player: str, msg: dict, room: "Room | None" = None) -> None:
        """Tell a player something about ``room``. A friend house's player
        (an id with "|") can sit at several of our tables, so their mail
        names the room."""
        if _is_remote(player):
            if self.link is not None and room is not None:
                self.link.forward(player, msg, room)
            return
        self.send_local(player, msg)

    def send_local(self, player: str, msg: dict) -> None:
        for c in self.conns.values():
            if c.player == player:
                self._out(c, msg)

    def _out(self, conn: Conn, msg: dict) -> None:
        """Queue a message for one page. A view's pictures (big data URLs,
        a drawing game's) go to each page ONCE: after that the view carries
        ``{"$pic": id}`` in their place and the page fills it in from what it
        kept (games.jsx). A move that changes one thing no longer re-sends
        every picture to every seat."""
        if msg.get("t") == "view":
            pics: dict[str, str] = {}
            view = self._pic_refs(conn, msg.get("view"), pics, 0)
            msg = {**msg, "view": view}
            if pics:
                msg["pics"] = pics
        conn.put(msg)

    @staticmethod
    def not_delivered(conn: Conn, msg: dict) -> None:
        """A queued message never reached the page (the socket dropped it
        as too big): the pictures it carried aren't there, so the next view
        that needs them sends them again."""
        for pid in msg.get("pics") or {}:
            conn.sent_pics.pop(pid, None)

    def _pic_id(self, url: str) -> str:
        pid = self._pic_ids.get(url)
        if pid is None:
            pid = f"{self._pic_epoch}-{next(self._pic_next)}"   # never reused, so a page's copy is never wrong
            self._pic_ids[url] = pid
            self._pic_bytes += len(url)
            while len(self._pic_ids) > 1 and (len(self._pic_ids) > PIC_IDS_MAX or self._pic_bytes > PIC_IDS_BYTES):
                old, _ = self._pic_ids.popitem(last=False)
                self._pic_bytes -= len(old)
        else:
            self._pic_ids.move_to_end(url)
        return pid

    def _pic_refs(self, conn: Conn, value: Any, pics: dict, depth: int) -> Any:
        if depth > 12:
            return value
        if isinstance(value, str):
            if len(value) < PIC_REF_MIN or not value.startswith("data:image/"):
                return value
            pid = self._pic_id(value)
            if pid in conn.sent_pics:
                conn.sent_pics.move_to_end(pid)
            else:
                pics[pid] = value
                conn.sent_pics[pid] = None
                while len(conn.sent_pics) > CONN_PICS_MAX:
                    conn.sent_pics.popitem(last=False)
            return {"$pic": pid}
        if isinstance(value, dict):
            return {k: self._pic_refs(conn, v, pics, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [self._pic_refs(conn, v, pics, depth + 1) for v in value]
        return value

    def _broadcast(self, msg: dict) -> None:
        for c in self.conns.values():
            if c.player:
                c.put(msg)

    def games_list(self) -> list[dict]:
        return [self.describe(g) for g in self.game_types().values()]

    def push_games_if_changed(self) -> bool:
        """Send every page the game list when it differs from the one last
        seen: a game plugin was switched on or off (CRD-W02). The first
        call only records it. True when it was sent."""
        games = self.games_list()
        before, self._games_sent = self._games_sent, games
        if before is None or before == games:
            return False
        self._broadcast({"t": "games", "games": games})
        return True

    def push_invites(self) -> None:
        if self.link is not None:
            self._broadcast({"t": "invites", "invites": self.link.invites_view()})

    def push_friends(self) -> None:
        if self.link is not None:
            self._broadcast({"t": "friends", "friends": self.link.friends_view()})

    def _remote_seat(self, pid: str) -> bool:
        return self.seat_of.get(pid, "").startswith("@")

    @staticmethod
    def _reply(conn: Conn, msg: dict) -> None:
        conn.put(msg)

    # ── the protocol ─────────────────────────────────────────────────
    def receive(self, conn: Conn, msg: Any) -> None:
        try:
            self._dispatch(conn, msg)
        except GameTaken as e:
            self._reply(conn, {"t": "error", "message": str(e), "code": "profile_taken"})
        except GameError as e:
            self._reply(conn, {"t": "error", "message": str(e)})
        except ValueError as e:   # a game engine's own rule error
            self._reply(conn, {"t": "error", "message": str(e)})
        except Exception:  # noqa: BLE001 — one bad message (or bad stored row) never ends the socket (R7-PLG-2)
            log.exception("games: a %r message failed", msg.get("t") if isinstance(msg, dict) else None)
            self._reply(conn, {"t": "error", "message": "something went wrong with that; try again"})

    def _dispatch(self, conn: Conn, msg: Any) -> None:
        if not isinstance(msg, dict) or not isinstance(msg.get("t"), str):
            raise GameError("messages are JSON objects with a 't' field")
        t = msg["t"]
        if t == "hello":
            return self._hello(conn, msg)
        if conn.player is None:
            raise GameError("say hello with your profile first")
        pid = conn.player
        if t == "games":
            self._reply(conn, {"t": "games", "games": self.games_list()})
        elif t == "rooms":
            self._reply(conn, {"t": "rooms", "rooms": self.room_list()})
        elif t == "create":
            self._create(pid, msg)
        elif t == "join":
            self._join(pid, str(msg.get("code") or "").strip().upper())
        elif t == "leave":
            self._leave(pid)
            self._reply(conn, {"t": "left"})
            self.push_tables([pid])
        elif t == "back":
            self._unfocus(pid)
            self._reply(conn, {"t": "left"})
            self.push_tables([pid])
        elif t == "open":
            self._open(pid, str(msg.get("where") or ""))
        elif t == "tables":
            self._reply(conn, {"t": "tables", "tables": self.tables_for(pid)})
        elif t in ("friends", "invite", "accept_invite", "decline_invite"):
            self._online(conn, pid, t, msg)
        elif self._remote_seat(pid) and t in ("options", "start", "rematch"):
            raise GameError("only the host can do that")
        elif t == "act" and self._remote_seat(pid):
            self.link.act(pid, {k: v for k, v in msg.items() if k != "t"})
        elif t == "options":
            room = self._room_of(pid, host=True)
            if room.session is not None:
                raise GameError("the game has started")
            room.options = self._clean_options(room.game, msg.get("options"))
            room.last_change_wall = self.wall()
            self._persist(room)
            self._push_room(room)
        elif t == "start" or t == "rematch":
            self._start(pid, rematch=(t == "rematch"))
        elif t == "act":
            room = self._room_of(pid)
            if room.session is None:
                raise GameError("the game has not started")
            payload = self.unshown(room, {k: v for k, v in msg.items() if k != "t"})
            # A session returns False for a move that changes nothing
            # anyone sees yet (a real-time game's input): its next tick
            # pushes the views instead.
            self._back_from_quiet(room, pid)
            if room.session.apply(pid, payload) is not False:
                self._log(room, ["act", pid, payload])
                self._push_views(room)
            self._after_move(room)
        elif t == "ping":
            self._reply(conn, {"t": "pong"})
        else:
            raise GameError(f"unknown message {t!r}")

    def _hello(self, conn: Conn, msg: dict) -> None:
        profile = clean_profile(msg.get("profile"))
        if conn.player and conn.player != profile.id:
            raise GameError("this connection already has a player")
        if conn.player:
            # A page says hello once per connection; a second one would only
            # make the hub send the room and every view again.
            raise GameError("you've already said hello on this connection")
        if SEAT_ID_RE.match(profile.id):
            # Shaped like a seat id: a page makes itself a fresh id (GameTaken does that).
            raise GameTaken("that profile id can't be used here")
        key = clean_key(msg.get("key"))
        minted = None
        bound = self.keys.get(profile.id)
        if bound is not None and not self._holds_key(profile.id):
            bound = None                       # nobody holds that id any more: it is free again
        if bound is not None:
            if key is None or not hmac.compare_digest(bound, key_hash(key)):
                raise GameTaken("that profile is in use on another device")
        else:
            if key is None:
                key = minted = secrets_token()
            self.keys[profile.id] = key_hash(key)
        conn.player = profile.id
        self.profiles[profile.id] = profile
        welcome = {
            "t": "welcome", "you": profile.id,
            "games": [self.describe(g) for g in self.game_types().values()],
            "rooms": self.room_list(),
            "online": self.link is not None,
            "invites": self.link.invites_view() if self.link is not None else [],
            "tables": self.tables_for(profile.id),
        }
        if minted is not None:
            welcome["key"] = minted            # only to this connection, never to anyone else
        self._reply(conn, welcome)
        if self._remote_seat(profile.id) and self.link is not None:
            self.link.replay(profile.id)
            return
        code = self.seat_of.get(profile.id)
        if code and code in self.rooms:     # back after a reconnect
            room = self.rooms[code]
            room.idle_since = None
            self._push_room(room)
            if room.session is not None:
                self._out(conn, {"t": "view", "view": self.view_for(room, profile.id)})

    def _holds_key(self, pid: str) -> bool:
        """Is anyone still this player: connected, or sitting at a table
        here or at a friend's house? Then its key binding stands."""
        if any(c.player == pid for c in self.conns.values()):
            return True
        if pid in self.seat_of or any(pid in r.seats for r in self.rooms.values()):
            return True
        if self.link is not None:
            return any(pid in t.players for t in self.link.guest.values())
        return False

    def _forget_keys(self) -> None:
        for pid in [p for p in self.keys if not self._holds_key(p)]:
            self.keys.pop(pid, None)

    # ── rooms ────────────────────────────────────────────────────────
    def _new_code(self) -> str:
        for _ in range(CODE_TRIES):
            code = "".join(self.rng.choice(CODE_ALPHABET) for _ in range(4))
            if code not in self.rooms and code not in self.paused:   # a paused table's row still has its code
                return code
        raise GameError("there are too many tables right now; try again later")

    @staticmethod
    def _clean_options(game: Any, raw: Any) -> dict:
        raw = raw if isinstance(raw, dict) else {}
        out: dict = {}
        for opt in getattr(game, "options", []) or []:
            key = opt["key"]
            choices = opt.get("choices")
            value = raw.get(key, opt.get("default"))
            if choices is not None and value not in choices:
                value = opt.get("default")
            out[key] = value
        return out

    def _create(self, pid: str, msg: dict) -> None:
        game = self.game_types().get(str(msg.get("game") or ""))
        if game is None:
            raise GameError("no such game is installed")
        mode = "mail" if msg.get("mode") == "mail" else "live"
        if mode == "mail" and not (getattr(game, "online", False) and getattr(game, "by_mail", True)):
            raise GameError(f"{game.name} can't be played by mail")
        source = self._source_of(pid)
        self._check_room_caps(pid, mode, source)
        self._unfocus(pid)
        room = Room(self._new_code(), game, pid, [pid],
                    self._clean_options(game, msg.get("options")), mode=mode, source=source)
        room.last_change_wall = self.wall()
        self._seat_id(room, pid)
        self.rooms[room.code] = room
        self.seat_of[pid] = room.code
        self._persist(room)
        self._push_room(room)
        self._broadcast_rooms()

    def _source_of(self, pid: str) -> str | None:
        return next((c.source for c in self.conns.values() if c.player == pid and c.source), None)

    def _check_room_caps(self, pid: str, mode: str, source: str | None) -> None:
        """R7-PLG-1: a bound on tables in all, and on the by-mail tables
        (which outlive a restart) one player or one device may open."""
        # A live table the player sits at is left by the create: it doesn't count.
        here = self.seat_of.get(pid, "")
        leaving = 1 if here in self.rooms and self.rooms[here].mode == "live" else 0
        if len(self.rooms) + len(self.paused) - leaving >= ROOMS_MAX:
            raise GameError("there are too many tables right now; try again later")
        if mode != "mail":
            return
        mine = [(r.host, r.source) for r in self.rooms.values()
                if r.mode == "mail" and r.state != "finished" and pid not in r.resigned
                and (r.host == pid or (source is not None and r.source == source))]
        mine += [(p["host"], p["source"]) for p in self.paused.values()]       # paused tables still count
        if sum(1 for host, _ in mine if host == pid) >= MAIL_TABLES_PER_PLAYER:
            raise GameError(f"you already have {MAIL_TABLES_PER_PLAYER} by-mail tables going; "
                            "finish or leave one first")
        if source is not None and sum(1 for _, src in mine if src == source) >= MAIL_TABLES_PER_SOURCE:
            raise GameError("this device already has a lot of by-mail tables going; "
                            "finish or leave one first")

    def _join(self, pid: str, code: str) -> None:
        room = self.rooms.get(code)
        if room is None:
            raise GameError(f"no room {code or '(empty)'}")
        if pid in room.seats:
            self._push_room(room)
            return
        if room.session is not None:
            raise GameError("that game has already started")
        if len(room.seats) >= room.game.max_players:
            raise GameError("that room is full")
        self._unfocus(pid)
        room.seats.append(pid)
        self._seat_id(room, pid)
        self.seat_of[pid] = code
        room.last_change_wall = self.wall()
        self._persist(room)
        self._push_room(room)
        self._broadcast_rooms()

    def _leave(self, pid: str) -> None:
        code = self.seat_of.pop(pid, None)
        if code and code.startswith("@"):
            if self.link is not None:
                house, _, rcode = code[1:].partition("|")
                self.link.leave(pid, house, rcode)
            return
        room = self.rooms.get(code or "")
        if room is not None:
            self._leave_room(pid, room)

    def _unfocus(self, pid: str) -> None:
        """Stop looking at the current table: a live table is left, a
        by-mail one stays (come back to it from "your tables")."""
        where = self.seat_of.get(pid, "")
        if where.startswith("@"):
            t = self.link._focus_of(pid) if self.link is not None else None
            if t is not None and t.mode == "mail":
                self.seat_of.pop(pid, None)
                return
        elif where in self.rooms and self.rooms[where].mode == "mail":
            self.seat_of.pop(pid, None)
            return
        self._leave(pid)

    def _open(self, pid: str, where: str) -> None:
        if where.startswith("@"):
            if self.link is None:
                raise GameError("that table is at a friend house")
            house, _, code = where[1:].partition("|")
            self._unfocus(pid)
            self.link.open(pid, house, code)
            return
        room = self.rooms.get(where)
        if room is None or pid not in room.seats:
            raise GameError("you're not at that table")
        self._unfocus(pid)
        self.seat_of[pid] = room.code
        self.push_one(room, pid)

    def tables_for(self, pid: str) -> list[dict]:
        """A player's by-mail tables, here and at friends' houses."""
        out = []
        for r in self.rooms.values():
            if r.mode != "mail" or pid not in r.seats or pid in r.resigned:
                continue
            awaiting = getattr(r.session, "awaiting", lambda: None)() if r.session else None
            out.append({"where": r.code, "game": r.game.name, "with": "",
                        "state": r.state, "your_move": awaiting == pid and r.state == "playing",
                        "players": [self.profiles[s].name for s in r.seats if s in self.profiles]})
        if self.link is not None:
            out.extend(self.link.tables_for(pid))
        return out

    def _leave_room(self, pid: str, room: Room) -> None:
        if self.seat_of.get(pid) == room.code:
            self.seat_of.pop(pid, None)
        if room.session is not None and not room.session.finished:
            left = getattr(room.session, "player_left", None)
            if left:
                left(pid)
                self._log(room, ["left", pid])
        if room.mode == "mail" and room.session is not None:
            # By mail, the deal was made with this seat in it: the seat
            # stays (a computer plays it) so the table replays the same
            # after a restart; the player just isn't at it any more.
            room.resigned.add(pid)
            room.afk.add(pid)
            here = [x for x in room.seats if not _is_remote(x) and x not in room.resigned]
            if not here:
                self._close_room(room)
            else:
                if room.host == pid:
                    room.host = here[0]
                self._push_room(room)
                self._push_views(room)
                self._persist(room)
            self._broadcast_rooms()
            return
        room.seats = [s for s in room.seats if s != pid]
        if _is_remote(pid) and not self._seated_elsewhere(pid, room):
            self.profiles.pop(pid, None)
        if not any(not _is_remote(s) for s in room.seats):
            # No player of this house is left: the table can't run here.
            self._close_room(room)
        else:
            if _is_remote(room.host) or room.host == pid:
                room.host = next(s for s in room.seats if not _is_remote(s))
            self._push_room(room)
            if room.session is not None:
                self._push_views(room)
            self._persist(room)
        self._broadcast_rooms()

    def _room_of(self, pid: str, *, host: bool = False) -> Room:
        room = self.rooms.get(self.seat_of.get(pid, ""))
        if room is None:
            raise GameError("you are not in a room")
        if host and room.host != pid:
            raise GameError("only the host can do that")
        return room

    def _start(self, pid: str, *, rematch: bool) -> None:
        room = self._room_of(pid, host=True)
        if room.session is not None and not (rematch and room.state == "finished"):
            raise GameError("the game is already running")
        if room.dealing is not None:
            raise GameError("still shuffling with your friends' houses")
        g = room.game
        if not g.min_players <= len(room.seats) <= g.max_players:
            raise GameError(f"{g.name} needs {g.min_players}-{g.max_players} players")
        houses = {s.split("|", 1)[0] for s in room.seats if _is_remote(s)}
        if houses and self.link is not None:
            # Friend houses at the table: agree the deal's seed with them first.
            self.link.begin_deal(room, houses)
            self.send_local(pid, {"t": "notice", "message": "shuffling with your friends' houses…"})
            return
        self.finish_start(room, self._fresh_seed())

    def _fresh_seed(self) -> int:
        """A deal's seed: 128 bits from ``secrets`` (a test's own rng when it
        passed one). Every game shuffles from it, so a seed small enough to
        try them all lets a player read every hand from their own
        (R8-MAIN151-2)."""
        if self._seed_rng is not None:
            return self._seed_rng.getrandbits(SEED_BITS)
        return secrets.randbits(SEED_BITS)

    def finish_start(self, room: Room, seed: int) -> None:
        players = [self.profiles[s].public() for s in room.seats]
        room.session = room.game.create(players, dict(room.options), seed)
        room.seed = seed
        room.events = []
        room.afk = set()
        room.revealed = False
        self._persist(room)
        self._push_room(room)
        self._push_views(room)
        self._broadcast_rooms()

    def _after_move(self, room: Room) -> None:
        self._persist(room)
        if room.state == "finished":
            self._push_room(room)
            if self.link is not None and not room.revealed:
                room.revealed = True
                self.link.reveal_deal(room)

    def room_list(self) -> list[dict]:
        return [
            {"code": r.code, "game": r.game.id, "game_name": r.game.name,
             "host": self.profiles[r.host].name if r.host in self.profiles else "",
             "players": len(r.seats), "max_players": r.game.max_players,
             "state": r.state}
            for r in self.rooms.values()
        ]

    # ── seat ids (R7-KINFIELD-4) ─────────────────────────────────────
    def _seat_id(self, room: Room, pid: str) -> str:
        """``pid``'s opaque id at this table, made the first time it sits."""
        sid = room.seat_ids.get(pid)
        if sid is None:
            taken = set(room.seat_ids.values()) | set(room.seat_ids) | set(room.seats)
            while sid is None or sid in taken:
                sid = SEAT_ID_PREFIX + secrets_hex(6)
            room.seat_ids[pid] = sid
        return sid

    def _names_for(self, room: Room, viewer: str | None = None, *, house: str | None = None) -> dict:
        """Player id -> what ``viewer`` (or friend house ``house``) is shown
        for it: a seat id, except the viewer's own id and, for a friend
        house, its own players' ids."""
        for s in room.seats:
            self._seat_id(room, s)
        if viewer is not None and house is None:
            house = _house_of(viewer)
        return {pid: sid for pid, sid in room.seat_ids.items()
                if pid != viewer and not (house is not None and _house_of(pid) == house)}

    def shown(self, room: Room, value: Any, viewer: str | None = None, *, house: str | None = None) -> Any:
        """``value`` (a view, a room info) as ``viewer`` is shown it."""
        return _swap_ids(value, self._names_for(room, viewer, house=house))

    def unshown(self, room: Room, payload: Any) -> Any:
        """A move as a player sent it, its seat ids turned back into player ids."""
        return _swap_ids(payload, {sid: pid for pid, sid in room.seat_ids.items()})

    def view_for(self, room: Room, pid: str) -> dict:
        return self.shown(room, room.session.view(pid), pid)

    def room_info(self, room: Room, viewer: str | None = None, *, house: str | None = None) -> dict:
        """The table as ``viewer`` (a player here) or ``house`` (a friend
        house, link/link.py) is shown it: the other players by seat id. A
        friend house's seat says which house (``house``) to a page here,
        for the invite list."""
        names = self._names_for(room, viewer, house=house)
        players = []
        for s in room.seats:
            if s not in self.profiles:
                continue
            entry = {**self.profiles[s].public(), "id": names.get(s, s), "connected": self._connected(s)}
            if house is None and _is_remote(s):
                entry["house"] = _house_of(s)
            players.append(entry)
        return {
            "code": room.code, "game": self.describe(room.game), "host": names.get(room.host, room.host),
            "state": room.state, "options": room.options, "mode": room.mode, "where": room.code,
            "players": players,
        }

    def _turn_timer(self, room: Room, now: float) -> None:
        """A friend house's player quiet on their turn for TURN_SEC: a
        computer plays for them until they move again (a house that went
        offline can't stall the table)."""
        if room.state != "playing" or room.session is None:
            return
        who = getattr(room.session, "awaiting", lambda: None)()
        if not who or who in room.afk:
            return
        if room.mode == "mail":
            # By mail, anyone may go quiet for days: two days on their turn.
            if self.wall() - room.last_change_wall < TURN_SEC_MAIL:
                return
        elif not _is_remote(who) or now - room.last_change < TURN_SEC:
            return
        left = getattr(room.session, "player_left", None)
        if left is None:
            return
        room.afk.add(who)
        left(who)
        self._log(room, ["left", who])
        self._send(who, {"t": "error", "message": "you took a while, so a computer player is "
                                                  "playing for you — make a move to take your seat back"}, room)
        self._push_views(room)
        self._after_move(room)

    def _close_room(self, room: Room) -> None:
        if self.link is not None:
            self.link.close_room(room)
        if room.mode == "mail" and self.store is not None:
            self.store.drop_table(room.code)
        for s in room.seats:
            if self.seat_of.get(s) == room.code:
                self.seat_of.pop(s, None)
            if _is_remote(s) and not self._seated_elsewhere(s, room):
                self.profiles.pop(s, None)
        self.rooms.pop(room.code, None)

    def _unload_room(self, room: Room) -> None:
        """Take a table out of memory only: no goodbye to friend houses and
        its saved row (a by-mail table's) is kept."""
        for s in room.seats:
            if self.seat_of.get(s) == room.code:
                self.seat_of.pop(s, None)
            if _is_remote(s) and not self._seated_elsewhere(s, room):
                self.profiles.pop(s, None)
        self.rooms.pop(room.code, None)

    def _seated_elsewhere(self, pid: str, room: Room) -> bool:
        return any(pid in r.seats for r in self.rooms.values() if r is not room)

    # ── Play Online (link/link.py) ──────────────────────────────────
    def _online(self, conn: Conn, pid: str, t: str, msg: dict) -> None:
        link = self.link
        if link is None:
            raise GameError("playing with friend houses needs Domovoi's Friend Houses turned on")
        if t == "friends":
            async def answer():
                await link.refresh_friends()
                self._reply(conn, {"t": "friends", "friends": link.friends_view()})
            link._spawn(answer())
        elif t == "invite":
            room = self._room_of(pid, host=True)
            house = str(msg.get("house") or "")
            if not self.house_fits(room, house):
                raise GameError(f"{room.game.name} plays with one friend house at a time for now")
            link.invite(room, house)
            self._reply(conn, {"t": "invited", "house": str(msg.get("house") or "")})
        elif t == "accept_invite":
            self._unfocus(pid)
            link.accept(pid, str(msg.get("house") or ""), str(msg.get("invite") or ""))
            self._reply(conn, {"t": "joining"})
        elif t == "decline_invite":
            link.decline(str(msg.get("house") or ""), str(msg.get("invite") or ""))

    def house_fits(self, room: Room, house: str) -> bool:
        """Is there room at this table for players from ``house``? A game
        may take fewer friend houses than players (``max_friend_houses``;
        None means any number)."""
        limit = getattr(room.game, "max_friend_houses", None)
        if limit is None:
            return True
        houses = {s.split("|", 1)[0] for s in room.seats if _is_remote(s)}
        if self.link is not None:
            houses |= {v["house"] for v in self.link.out_invites.values() if v["room"] == room.code}
        return house in houses or len(houses) < limit

    def push_tables(self, pids: Iterable[str]) -> None:
        for pid in pids:
            self.send_local(pid, {"t": "tables", "tables": self.tables_for(pid)})

    def remote_join(self, code: str, rid: str, name: str, color: str) -> None:
        room = self.rooms.get(code)
        house = rid.split("|", 1)[0]
        if room is None:
            self.link.send(house, {"t": "bye", "room": code, "reason": "gone"})
            return
        if rid in room.seats:
            self.push_one(room, rid)
            return
        if room.session is not None:
            self.link.send(house, {"t": "bye", "room": code, "reason": "started"})
            return
        if len(room.seats) >= room.game.max_players or not self.house_fits(room, house):
            self.link.send(house, {"t": "bye", "room": code, "reason": "full"})
            return
        try:
            profile = clean_profile({"id": "x" * 8, "name": name, "color": color})
        except GameError:
            profile = Profile("x" * 8, "Friend", "#888888")
        profile.id = rid
        self.profiles[rid] = profile
        room.seats.append(rid)
        self._seat_id(room, rid)
        # A friend joining counts as a change, as a local join does: the
        # one-day sweep of unstarted by-mail tables starts again from now.
        room.last_change_wall = self.wall()
        self._persist(room)
        self._push_room(room)
        self._broadcast_rooms()

    def remote_act(self, rid: str, code: str, payload: dict) -> None:
        room = self.rooms.get(code)
        if room is None or rid not in room.seats:
            return
        if room.session is None:
            self._send(rid, {"t": "error", "message": "the game has not started"}, room)
            return
        if rid in room.resigned:
            return
        payload = self.unshown(room, payload)
        self._back_from_quiet(room, rid)
        try:
            changed = room.session.apply(rid, payload)
        except ValueError as e:      # GameError and the engines' rule errors
            self._send(rid, {"t": "error", "message": str(e)}, room)
            return
        self._log(room, ["act", rid, payload])
        if changed is not False:
            self._push_views(room)
        self._after_move(room)

    def _back_from_quiet(self, room: Room, pid: str) -> None:
        if pid in room.afk:
            # Back from being quiet: the seat is theirs again.
            room.afk.discard(pid)
            back = getattr(room.session, "player_returned", None)
            if back:
                back(pid)
                self._log(room, ["returned", pid])

    # ── by-mail tables: the event log, saving, replaying ─────────────
    def _log(self, room: Room, event: list) -> None:
        if room.mode == "mail":
            room.events.append(event)

    def _persist(self, room: Room) -> None:
        if room.mode != "mail" or self.store is None:
            return
        self.store.save_table(room.code, {
            "game": room.game.id, "mode": room.mode, "host": room.host,
            "seats": [{"id": s, **{k: v for k, v in self.profiles[s].public().items() if k in ("name", "color", "icon")},
                       **({"key": self.keys[s]} if s in self.keys else {})}
                      for s in room.seats if s in self.profiles],
            "options": room.options, "seed": None if room.seed is None else str(room.seed),
            "events": room.events,
            "afk": sorted(room.afk), "resigned": sorted(room.resigned), "revealed": room.revealed,
            "deal": ({"secret": room.deal["secret"].hex(), "secrets": [x.hex() for x in room.deal["secrets"]]}
                     if room.deal else None),
            "last_change_wall": room.last_change_wall,
            "seat_ids": dict(room.seat_ids),
        })

    def restore_table(self, code: str, row: dict) -> bool:
        """Rebuild a by-mail table after a restart: deal it again from its
        seed and replay every change since. False if it can't be."""
        game = self.game_types().get(row.get("game") or "")
        if game is None:
            return False
        for seat in row.get("seats") or []:
            if isinstance(seat.get("key"), str) and not _is_remote(seat["id"]):
                self.keys.setdefault(seat["id"], seat["key"])
            if seat["id"] not in self.profiles:
                self.profiles[seat["id"]] = Profile(seat["id"], seat.get("name") or "Player",
                                                    seat.get("color") or "#888888",
                                                    icon=clean_icon(seat.get("icon")))
        room = Room(code, game, row["host"], [x["id"] for x in row.get("seats") or []],
                    dict(row.get("options") or {}), mode="mail")
        room.last_change_wall = float(row.get("last_change_wall") or self.wall())
        room.revealed = bool(row.get("revealed"))
        # The seat ids the table had (a row saved before seat ids has none: new ones).
        stored = row.get("seat_ids")
        if isinstance(stored, dict):
            room.seat_ids = {k: v for k, v in stored.items()
                             if isinstance(k, str) and isinstance(v, str) and SEAT_ID_RE.match(v)
                             and k in room.seats}
            if len(set(room.seat_ids.values())) != len(room.seat_ids):
                room.seat_ids = {}
        for s in room.seats:
            self._seat_id(room, s)
        if row.get("deal"):
            room.deal = {"secret": bytes.fromhex(row["deal"]["secret"]),
                         "secrets": [bytes.fromhex(x) for x in row["deal"]["secrets"]]}
        if row.get("seed") is not None:
            players = [self.profiles[s].public() for s in room.seats if s in self.profiles]
            room.seed = int(row["seed"])
            room.session = game.create(players, dict(room.options), room.seed)
            replay(room.session, row.get("events") or [])
            room.events = list(row.get("events") or [])
            room.afk = set(row.get("afk") or [])
            room.resigned = set(row.get("resigned") or [])
        room.last_change = self.clock()
        self.rooms[code] = room
        return True

    def remote_leave(self, rid: str, code: str) -> None:
        room = self.rooms.get(code)
        if room is not None and rid in room.seats:
            self._leave_room(rid, room)

    def push_one(self, room: Room, player: str) -> None:
        self._send(player, {"t": "room", "room": self.room_info(room, player)}, room)
        if room.session is not None:
            self._send(player, {"t": "view", "view": self.view_for(room, player)}, room)

    # ── pushes ───────────────────────────────────────────────────────
    def _push_room(self, room: Room) -> None:
        for s in room.seats:
            self._send(s, {"t": "room", "room": self.room_info(room, s)}, room)

    def _push_views(self, room: Room) -> None:
        if room.session is None:
            return
        room.last_change = self.clock()
        room.last_change_wall = self.wall()
        room.pushed_state = room.state
        for s in room.seats:
            self._send(s, {"t": "view", "view": self.view_for(room, s)}, room)

    def _broadcast_rooms(self) -> None:
        self._broadcast({"t": "rooms", "rooms": self.room_list()})

    # ── time ─────────────────────────────────────────────────────────
    def tick_interval(self, idle: float) -> float:
        """Seconds until the next tick: ``idle`` normally, faster while a
        real-time game (a session with ``tick_hz``) is being played."""
        hz = [getattr(r.session, "tick_hz", 0) for r in self.rooms.values() if r.state == "playing"]
        fastest = max(hz, default=0)
        return min(idle, 1.0 / fastest) if fastest else idle

    def tick(self) -> None:
        """One pass over every table. Each table (and the link) has its own
        guard: one that raises (a game's bug, or a friend's move that makes
        its view fail) is logged and skipped, and the rest still tick."""
        now = self.clock()
        if self.link is not None:
            try:
                self.link.tick()
            except Exception:  # noqa: BLE001
                log.exception("games: the Play Online tick failed")
        for room in list(self.rooms.values()):
            try:
                self._tick_room(room, now)
                room.tick_fails = 0
            except Exception:  # noqa: BLE001
                self._tick_failed(room)
        self._forget_keys()

    def _tick_failed(self, room: Room) -> None:
        """A table's tick raised. The first failure in a row is logged in
        full; after TICK_FAILS_MAX in a row the table is closed and its
        players told, so a table that can never tick again (a game's bug,
        or a view a friend's move broke) doesn't fill the log for its life."""
        room.tick_fails += 1
        if room.tick_fails == 1:
            log.exception("games: a table (%s) failed its tick", room.code)
        if room.tick_fails < TICK_FAILS_MAX or room.code not in self.rooms:
            return
        here = [s for s in room.seats if not _is_remote(s)]
        focused = [s for s in here if self.seat_of.get(s) == room.code]
        if room.mode == "mail":
            # A by-mail game may be weeks of play: it is only put aside. Its
            # saved row stays, so a restart with a fixed game brings it back.
            log.warning("games: pausing by-mail table %s: its tick failed %d times in a row",
                        room.code, room.tick_fails)
            self._unload_room(room)
            self.paused[room.code] = {"host": room.host, "source": room.source}
            message = f"This {room.game.name} game hit a problem and is paused until Domovoi is updated"
        else:
            log.warning("games: closing table %s: its tick failed %d times in a row", room.code, room.tick_fails)
            try:
                self._close_room(room)
            except Exception:  # noqa: BLE001
                log.exception("games: closing table %s failed", room.code)
                self._unload_room(room)
            message = f"the {room.game.name} table stopped working and was closed"
        for pid in here:
            self.send_local(pid, {"t": "error", "message": message})
        for pid in focused:
            self.send_local(pid, {"t": "left"})
        self.push_tables(here)
        self._broadcast_rooms()

    def _tick_room(self, room: Room, now: float) -> None:
        if room.code not in self.rooms:
            return                           # closed earlier in this pass
        tick = getattr(room.session, "tick", None)
        if tick and room.state == "playing" and tick(now):
            self._log(room, ["tick"])
            self._push_views(room)
            self._after_move(room)
        elif room.state == "finished" and room.pushed_state == "playing":
            # The game finished itself between ticks (its own thread, say):
            # the hub stopped ticking it, so push the final views once here.
            self._push_views(room)
            self._after_move(room)
        self._turn_timer(room, now)
        if room.mode == "mail":
            # By mail nobody needs to be connected; a finished table
            # stays a few days to look back at. One nobody started
            # within an invite's life goes away (R7-PLG-1), unless
            # someone is looking at it right now.
            quiet = self.wall() - room.last_change_wall
            if room.state == "finished" and quiet > FINISHED_KEEP_SEC:
                self._close_room(room)
                self._broadcast_rooms()
            elif (room.state == "lobby" and room.dealing is None and quiet > MAIL_LOBBY_SEC
                  and not any(self.seat_of.get(s) == room.code and self._connected(s)
                              for s in room.seats if not _is_remote(s))):
                self._close_room(room)
                self._broadcast_rooms()
            return
        if any(self._connected(s) for s in room.seats if not _is_remote(s)):
            room.idle_since = None
        elif room.idle_since is None:
            room.idle_since = now
        elif now - room.idle_since > ROOM_IDLE_SEC:
            for s in room.seats:
                if not _is_remote(s) and not self._connected(s):
                    self.profiles.pop(s, None)
            self._close_room(room)
            self._broadcast_rooms()
