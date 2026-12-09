"""Play Online: one games hub talking to the same hub in friend houses.

The house that opens a table is its HOST: the table runs there, exactly as
a local one does. Players from a friend house sit at it as REMOTE SEATS
(ids ``<house_id>|<their player id>``; a local profile id can't contain
``|``). The guest house keeps no game of its own: its players' moves go to
the host as ``act`` mail, and the host sends each of them ``room`` and
their own ``view`` back. A guest house never receives anyone else's hand.

A table is LIVE (played now; 10-minute mail, a 90-second turn timer) or
by MAIL (correspondence: moves over days; 3-day mail, a 2-day turn timer,
and both houses keep the table across restarts). A player can sit at
several tables; the one they're looking at is their FOCUS
(``hub.seat_of``), and only it pushes to their screen.

Everything travels as Friend Houses plugin mail through a TRANSPORT:

* ``await transport.friends()`` → ``[{house_id, name, online, has_plugin}]``
* ``await transport.send(house_id, payload: bytes, ttl_s, replace_key)``
* incoming mail reaches :meth:`Link.on_mail` (already decoded and checked
  against ``contract.SCHEMA`` by core; strings are ``FriendText``).

Production binds the transport to ``sdk.friend_houses``
(:mod:`domovoi_plugin_games.link.fh`); the tests bind two links over an
in-memory wire that decodes and checks exactly as core does.

A game can adapt what crosses at the GUEST's house with three async hooks
on its game type (say, a piece that never leaves its home house, which
sends a stand-in for it): ``guest_act(table, pid, payload)`` → the payload to
send, ``guest_view(table, pid, view)`` → the view to show, and
``guest_finished(table, pid, view)`` with each view that arrives (the
game acts once, when its view says the game there has ended).

Pictures (a drawing game's drawings) travel on their own as image mail and
moves and views carry references to them (:mod:`.pictures`).

Delivery is at least once, in order per friend, possibly with gaps, and
moves can arrive late: mail ids are remembered (a repeat is ignored),
pushes carry a counter ``n`` (an older one is dropped), and a move for a
table that has gone is answered with ``bye``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable

from domovoi_plugin_games.link import contract as c
from domovoi_plugin_games.hub import SEED_BITS
from domovoi_plugin_games.link import pictures as pix

log = logging.getLogger(__name__)

TTL_MOVE = 600            # live: a move, a view, a room is stale after 10 minutes
TTL_MAIL = 259_200        # by mail: core's longest, 3 days
TTL_INVITE = 600
TTL_INVITE_MAIL = 86_400
TTL_HELLO = 3600
HELLO_EVERY = 600         # answer a friend's hello at most this often
INVITE_SEC = 600
INVITE_MAIL_SEC = 86_400
INVITES_PER_HOUSE = 8     # live invites kept from one friend house (the oldest goes) (R7-PLG-3)
SEEN_MAX = 2000           # mail ids remembered against repeats
DEAL_WAIT_SEC = 20        # how long the host waits for guests' secrets (live)
DEAL_WAIT_MAIL_SEC = 6 * 3600
HOST_QUIET_SEC = 15 * 60  # a live host this quiet mid-game: tell the guests
SEP = "|"
SDK_REFUSALS = frozenset({"NotAllowed", "MailFull", "RateLimited", "TooLarge", "ValueError", "TypeError"})
SEND_RETRY_PAUSES = (0.2, 0.6, 1.5)
PICTURE_WAIT_SEC = 60     # a friend's move waits this long for its picture


def remote_id(house: str, pid: str) -> str:
    return f"{house}{SEP}{pid}"


def is_remote(pid: str) -> bool:
    return SEP in pid


def split_remote(rid: str) -> tuple[str, str]:
    house, _, pid = rid.partition(SEP)
    return house, pid


# How a friend table's seed is derived. 1: the first 4 bytes of the hash
# mod 2**30 (Games 0.1.14 and before); 2: all 128 bits (0.1.15). A guest
# checks a deal with the formula it was dealt with (GuestTable.seed_v).
SEED_V = 2
SEED_VERSIONS = (1, 2)


def derive_seed(host_secret: bytes, guest_secrets: list[bytes], version: int = SEED_V) -> int:
    """The deal's seed from the host's secret and every guest house's."""
    h = hashlib.sha256(host_secret + b"".join(sorted(guest_secrets))).digest()
    if version == 1:
        # Only to check a deal made before 0.1.15: never to deal one.
        return int.from_bytes(h[:4], "big") % (1 << 30)
    # All 128 bits, never reduced: a 30-bit seed let a player try every one
    # against their own hand and read the others' (R8-MAIN151-2).
    return int.from_bytes(h[:SEED_BITS // 8], "big")


def _key(*parts: str) -> str:
    """A replace_key (core allows a-z 0-9 _ . : -)."""
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:40]


@dataclass
class GuestTable:
    """A friend's table some of our players sit at."""

    house: str
    code: str
    mode: str = "live"
    players: set = field(default_factory=set)         # our player ids
    info: dict | None = None                          # the host's last room info
    views: dict = field(default_factory=dict)         # our pid → last view
    first: dict = field(default_factory=dict)         # our pid → first view of this game
    commit: str | None = None                         # the host's seed commitment
    secret: bytes | None = None                       # our share of the seed
    heard: float = 0.0                                # last mail from the host about it
    quiet_told: bool = False
    game: str | None = None                           # the game our player was invited to
    seed_v: int = SEED_V                              # the seed formula its deal was made with

    def to_store(self) -> dict:
        return {"mode": self.mode, "players": sorted(self.players), "info": self.info,
                "views": self.views, "first": self.first, "commit": self.commit,
                "secret": self.secret.hex() if self.secret else None, "heard": self.heard,
                "game": self.game, "seed_v": self.seed_v}

    @classmethod
    def from_store(cls, house: str, code: str, d: dict) -> "GuestTable":
        # A friend house chose what's in info and the views: only the shapes
        # the hub reads are kept (R7-PLG-2), so one bad row can't break the lobby.
        info = d.get("info") if _room_info_ok(d.get("info")) else None
        game = d.get("game") if isinstance(d.get("game"), str) else None
        if game is None and info is not None:
            game = info["game"].get("id") if isinstance(info["game"].get("id"), str) else None
        if game is not None and info is not None and info["game"].get("id") != game:
            info = None
        return cls(house, code, d.get("mode") or "mail", set(d.get("players") or []), info,
                   _views_ok(d.get("views")), _views_ok(d.get("first")), d.get("commit"),
                   bytes.fromhex(d["secret"]) if d.get("secret") else None, float(d.get("heard") or 0),
                   game=game,
                   # Saved before 0.1.15 (no field): dealt with the old formula.
                   seed_v=d.get("seed_v") if d.get("seed_v") in SEED_VERSIONS else 1)


def _views_ok(raw: Any) -> dict:
    """Stored views keyed by our player id, objects only."""
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, dict)}


def _room_info_ok(info: Any) -> bool:
    """A host's room info with the parts the hub reads in the shape it reads them."""
    return (isinstance(info, dict) and isinstance(info.get("game"), dict)
            and isinstance(info["game"].get("name"), str)
            and isinstance(info.get("players", []), list)
            and all(isinstance(p, dict) and isinstance(p.get("id"), str) and isinstance(p.get("name"), str)
                    for p in info.get("players", [])))


def _clean_players(players: Any) -> list:
    """A host's players with only an icon our page knows (security F: a
    host could name "constructor"); other fields are shown as text."""
    from domovoi_plugin_games.hub import clean_icon

    out = []
    for p in players or []:
        if "icon" in p:
            p = {**p, "icon": clean_icon(p.get("icon"))}
        out.append(p)
    return out


class Link:
    def __init__(self, hub: Any, transport: Any, *, clock: Callable[[], float] = time.time,
                 store: Any = None) -> None:
        self.hub = hub
        self.transport = transport
        self.clock = clock
        self.store = store                            # persistence for mail tables (store.py)
        self.peers: dict[str, dict] = {}              # house → {"proto", "games", "at"}
        self._hello_sent: dict[str, float] = {}
        self.friends: list[dict] = []
        # host side
        self.out_invites: dict[str, dict] = {}        # invite → {room, house, expires}
        self._n: dict[str, int] = {}                  # room code → push counter
        # guest side
        self.in_invites: dict[tuple[str, str], dict] = {}   # (house, invite) → invite
        self.guest: dict[tuple[str, str], GuestTable] = {}  # (house, room) → table
        self._last_n: dict[tuple, int] = {}
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        # pictures (pictures.py)
        self.pic_in: dict[tuple[str, str], OrderedDict] = {}      # host: (house, room) → ref → FriendImage
        self.pic_origin: dict[tuple[str, str], tuple[str, str, Any]] = {}  # host: (room, our ref) → (house, their ref, image)
        self.pic_url: dict[tuple[str, str, str], tuple[str, str]] = {}    # host: (house, room, their ref) → (data URL, our ref), made once
        self.pic_sent: dict[tuple[str, str, str], bool] = {}     # host: (house, room, ref) → it could travel
        self.pic_have: dict[tuple[str, str], OrderedDict] = {}    # guest: (house, room) → ref → data URL
        self.parked: list[dict] = []                              # host: moves waiting for their picture
        self._vseq: dict[tuple[str, str, str], int] = {}          # guest: views being adapted by a game

    # ── sending ──────────────────────────────────────────────────────
    def _spawn(self, coro) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:          # no loop (a sync caller in tests)
            coro.close()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def send(self, house: str, msg: dict, *, ttl: int = TTL_MOVE, key: str | None = None) -> None:
        msg = {"v": c.V, **msg}
        try:
            payload = c.encode(msg)
        except c.TooLarge:
            log.warning("games link: a %s mail is too large to send", msg.get("t"))
            return

        self._spawn(self._with_retry(str(msg.get("t")), lambda: self.transport.send(
            house, payload, ttl_s=ttl, replace_key=key)))

    def send_image(self, house: str, image: Any, tag: str, *, ttl: int = TTL_MOVE,
                   on_fail: Callable[[], None] | None = None) -> None:
        """A picture as image mail: our own bytes, or a friend's FriendImage
        (core fits it to the mail, or refuses with TooLarge)."""
        async def go():
            if not await self._with_retry("image", lambda: self.transport.send_image(
                    house, image, tag=tag, ttl_s=ttl)) and on_fail is not None:
                on_fail()
        self._spawn(go())

    @staticmethod
    async def _with_retry(what: str, call: Callable) -> bool:
        for pause in SEND_RETRY_PAUSES + (None,):
            try:
                await call()
                return True
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ in SDK_REFUSALS or pause is None:
                    # NotAllowed, MailFull, RateLimited, TooLarge: the SDK
                    # said no, and trying again now won't change that.
                    log.info("games link: %s to a friend not sent: %s", what, type(e).__name__)
                    return False
                # Anything else (the database said "try again": a
                # deadlock with mail arriving at the same moment) is
                # worth another go: a lost move stalls a table.
                log.info("games link: %s send failed (%s), retrying", what, type(e).__name__)
                await asyncio.sleep(pause)
        return False

    async def drain(self) -> None:
        """Wait for every send in flight (tests)."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            await asyncio.sleep(0)       # let the finished tasks' done-callbacks run

    # ── friends and versions ─────────────────────────────────────────
    def my_games(self) -> dict[str, int]:
        return {g.id: int(getattr(g, "online_version", 1))
                for g in self.hub.game_types().values() if getattr(g, "online", False)}

    async def refresh_friends(self) -> list[dict]:
        try:
            raw = await self.transport.friends()
        except Exception:  # noqa: BLE001 — Friend Houses off, not allowed…
            raw = []
        self.friends = [dict(f) for f in raw]
        now = self.clock()
        for f in self.friends:
            if f.get("has_plugin") and now - self._hello_sent.get(f["house_id"], -1e9) > HELLO_EVERY:
                self._hello(f["house_id"])
        return self.friends

    def _hello(self, house: str) -> None:
        self._hello_sent[house] = self.clock()
        self.send(house, {"t": "hello", "proto": [c.PROTO], "games": self.my_games()},
                  ttl=TTL_HELLO, key=_key("hello"))

    def house_name(self, house: str) -> str:
        return next((f["name"] for f in self.friends if f["house_id"] == house), "a friend house")

    def can_play(self, house: str, game_id: str) -> str | None:
        """None when ``house`` can play ``game_id`` with us, else why not."""
        friend = next((f for f in self.friends if f["house_id"] == house), None)
        if friend is None:
            return "that friend house isn't set up for games with us"
        if not friend.get("has_plugin"):
            return "their house hasn't turned games on for us yet"
        peer = self.peers.get(house)
        if peer is None:
            return "still checking which games their house has"
        if c.PROTO not in peer["proto"]:
            return "their games plugin is a different version — one of you needs to update"
        mine = self.my_games().get(game_id)
        if mine is None:
            return "that game can't be played online"
        theirs = peer["games"].get(game_id)
        if theirs is None:
            return "their house doesn't have that game installed"
        if theirs != mine:
            return "your houses have different versions of that game — one of you needs to update"
        return None

    def friends_view(self) -> list[dict]:
        games = self.my_games()
        return [{
            "house": f["house_id"], "name": f["name"], "online": bool(f.get("online")),
            "has_plugin": bool(f.get("has_plugin")),
            "checking": f["house_id"] not in self.peers and bool(f.get("has_plugin")),
            "games": {g: self.can_play(f["house_id"], g) is None for g in games},
        } for f in self.friends]

    # ── host side ────────────────────────────────────────────────────
    @staticmethod
    def _ttl(room: Any) -> int:
        return TTL_MAIL if getattr(room, "mode", "live") == "mail" else TTL_MOVE

    def invite(self, room: Any, house: str) -> None:
        from domovoi_plugin_games.hub import GameError

        why = self.can_play(house, room.game.id)
        if why:
            raise GameError(why)
        if room.session is not None:
            raise GameError("invite friends before the game starts")
        mail = getattr(room, "mode", "live") == "mail"
        invite = secrets.token_hex(8)
        expires = int(self.clock() + (INVITE_MAIL_SEC if mail else INVITE_SEC))
        self.out_invites[invite] = {"room": room.code, "house": house, "expires": expires}
        host = self.hub.profiles.get(room.host)
        self.send(house, {
            "t": "invite", "invite": invite, "room": room.code, "game": room.game.id,
            "game_v": self.my_games()[room.game.id], "game_name": room.game.name,
            "host_name": host.name if host else "", "mode": "mail" if mail else "live",
            "seats": max(0, room.game.max_players - len(room.seats)), "expires": expires,
        }, ttl=TTL_INVITE_MAIL if mail else TTL_INVITE)

    def forward(self, rid: str, msg: dict, room: Any) -> None:
        """The hub wants to tell remote player ``rid`` something about ``room``."""
        house, pid = split_remote(rid)
        code = room.code
        ttl = self._ttl(room)
        n = self._n[code] = self._n.get(code, 0) + 1
        if msg["t"] == "room":
            self.send(house, {"t": "room", "room": code, "n": n, "info": self._info_for(room, house)},
                      ttl=ttl, key=_key("room", code))
        elif msg["t"] == "view":
            view = self._pictures_out(house, code, msg["view"], ttl)
            self.send(house, {"t": "view", "room": code, "player": pid, "n": n, "view": view},
                      ttl=ttl, key=_key("view", code, pid))
        elif msg["t"] == "error":
            self.send(house, {"t": "error", "room": code, "player": pid,
                              "message": str(msg.get("message", ""))[:200]}, ttl=ttl)

    def _info_for(self, room: Any, house: str) -> dict:
        # Other houses' players and ours by seat id; this house's own by their ids.
        info = self.hub.room_info(room, house=house)
        players = []
        for p in info["players"]:
            entry = {"id": p["id"], "name": p["name"], "color": p.get("color") or "#888888",
                     "connected": bool(p.get("connected"))}
            if is_remote(p["id"]) and split_remote(p["id"])[0] == house:
                entry["mine"] = True
            players.append(entry)
        g = info["game"]
        return {"game": {k: g[k] for k in ("id", "name", "plugin", "min_players", "max_players",
                                           "description", "options", "online")},
                "host": info["host"], "state": info["state"], "options": info["options"],
                "mode": getattr(room, "mode", "live"), "players": players}

    def _pictures_out(self, house: str, code: str, view: Any, ttl: int) -> Any:
        """A view for a guest house: each picture becomes a reference, and
        a picture that house doesn't have yet goes to it as image mail
        (once; core fits it). One core couldn't send becomes "" (the game
        shows a gap)."""
        def out(s: str) -> str:
            if not pix.is_picture(s):
                return s
            ours = pix.ref_of(s)
            origin = self.pic_origin.get((code, ours))
            if origin is not None and origin[0] == house:
                return pix.PREFIX + origin[1]          # they drew it: they have it
            key = (house, code, ours)
            sent = self.pic_sent.get(key)
            if sent is None:
                image = origin[2] if origin is not None else pix.picture_bytes(s)
                sent = image is not None
                self.pic_sent[key] = sent
                if sent:
                    def failed(key=key):
                        if key in self.pic_sent:
                            self.pic_sent[key] = False
                    self.send_image(house, image, pix.tag_for(code, ours), ttl=ttl, on_fail=failed)
            return pix.PREFIX + ours if sent else ""
        return pix.swap(view, out)

    def _pictures_in(self, house: str, code: str, payload: Any) -> Any:
        """A friend's move with its pictures put back as the core's PNGs.
        A data URL a friend wrote into the move itself is dropped: their
        pictures reach us only through the core's image path."""
        have = self.pic_in.get((house, code), {})

        def back(s: str) -> str:
            if pix.REF_RE.match(s):
                ref = s[len(pix.PREFIX):]
                image = have.get(ref)
                made = self.pic_url.get((house, code, ref))
                if image is None or made is None:
                    return ""
                url, ours = made                   # built once, when the picture arrived
                self.pic_origin[(code, ours)] = (house, ref, image)
                return url
            return "" if s.startswith("data:") else s
        return pix.swap(payload, back)

    def _picture_arrived(self, house: str, image: Any) -> None:
        tag = getattr(image.tag, "text", None)
        found = pix.parse_tag(tag if isinstance(tag, str) else "")
        if found is None:
            return
        code, ref = found
        room = self.hub.rooms.get(code)
        if room is not None and any(is_remote(s) and split_remote(s)[0] == house for s in room.seats):
            kept = self.pic_in.setdefault((house, code), OrderedDict())
            if ref in kept:
                # A new picture under a reference already held: the old
                # one's URL and origin go first, or they'd stay until the
                # table closes (Security delta, games-fhmail item 1).
                self._forget_picture(house, code, ref)
            kept[ref] = image
            url = pix.png_data_url(image.png)
            self.pic_url[(house, code, ref)] = (url, pix.ref_of(url))
            while len(kept) > pix.PER_TABLE:
                old, _ = kept.popitem(last=False)
                self._forget_picture(house, code, old)
            self._unpark(house, code)
        t = self.guest.get((house, code))
        if t is not None:
            self._keep(t, ref, pix.png_data_url(image.png))
            for pid in self._focused(t):
                if pid in t.views:
                    self._show_view(t, pid)

    def _forget_picture(self, house: str, code: str, ref: str) -> None:
        """A friend's picture that left ``pic_in``: its data URL and its
        origin go with it, so neither grows past the table's limit."""
        made = self.pic_url.pop((house, code, ref), None)
        if made is not None and self.pic_origin.get((code, made[1]), (None, None))[:2] == (house, ref):
            self.pic_origin.pop((code, made[1]), None)

    def _unpark(self, house: str, code: str) -> None:
        for item in [x for x in self.parked if x["house"] == house and x["room"] == code]:
            have = self.pic_in.get((house, code), {})
            if all(r in have for r in pix.refs_in(item["payload"])):
                self.parked.remove(item)
                self._remote_act(house, item["room"], item["player"], item["payload"])

    def _remote_act(self, house: str, code: str, player: str, payload: dict) -> None:
        rid = remote_id(house, player)
        room = self.hub.rooms.get(code)
        if room is None and code in self.hub.paused:
            # Kept here, just not running: the friend's house keeps it too.
            self.send(house, {"t": "error", "room": code, "player": player,
                              "message": "that game is paused at the host's house until it is updated"},
                      ttl=TTL_MAIL)
            return
        if room is None or rid not in room.seats:
            self.send(house, {"t": "bye", "room": code, "reason": "gone"})
            return
        if not getattr(room.game, "takes_pictures", False):
            # A game that takes no pictures gets none: references and data
            # URLs become "", so nothing big reaches its log (Main's review).
            self.hub.remote_act(rid, code, pix.swap(
                payload, lambda s: "" if pix.REF_RE.match(s) or s.startswith("data:") else s))
            return
        if pix.too_many_refs(payload):
            # Refused before any picture is filled in (R7-FHMAIL-1).
            self.send(house, {"t": "error", "room": code, "player": player,
                              "message": "that move has too many pictures in it"}, ttl=self._ttl(room))
            return
        from domovoi_plugin_games.hub import MESSAGE_MAX

        # Filled in, a friend's move is never bigger than a household
        # player's message may be (and it is kept in a by-mail table's log).
        filled = pix.filled_bytes(payload, lambda r: len(self.pic_url.get((house, code, r), ("",))[0]))
        if filled + len(json.dumps(payload, separators=(",", ":"))) > MESSAGE_MAX:
            self.send(house, {"t": "error", "room": code, "player": player,
                              "message": "the pictures in that move are too big"}, ttl=self._ttl(room))
            return
        if any(r not in self.pic_in.get((house, code), {}) for r in pix.refs_in(payload)):
            self.parked.append({"house": house, "room": code, "player": player, "payload": payload,
                                "until": self.clock() + PICTURE_WAIT_SEC})
            return
        self.hub.remote_act(rid, code, self._pictures_in(house, code, payload))

    def _keep(self, t: "GuestTable", ref: str, url: str) -> None:
        kept = self.pic_have.setdefault((t.house, t.code), OrderedDict())
        kept[ref] = url
        while len(kept) > pix.PER_TABLE:
            kept.popitem(last=False)

    def _show_view(self, t: "GuestTable", pid: str) -> None:
        """Our player's view, as the game adapts it here (if it does)."""
        view = self._view_for(t, pid)
        hook = self._hook(t, "guest_view")
        if hook is None:
            self.hub.send_local(pid, {"t": "view", "view": view})
            return
        key = (t.house, t.code, pid)
        n = self._vseq[key] = self._vseq.get(key, 0) + 1

        async def go():
            try:
                shown = await hook(self.focus_key(t.house, t.code), pid, view)
            except Exception:  # noqa: BLE001
                log.exception("games link: a game couldn't adapt a friend's view")
                shown = view
            if self._vseq.get(key) == n and pid in self._focused(t):   # still the newest
                self.hub.send_local(pid, {"t": "view", "view": shown})
        self._spawn(go())

    @staticmethod
    async def _call(fn: Callable, *args: Any) -> None:
        try:
            await fn(*args)
        except Exception:  # noqa: BLE001
            log.exception("games link: a game's hook failed")

    def _view_for(self, t: "GuestTable", pid: str) -> Any:
        """Our player's view with the host's picture references filled in
        ("" for one still on its way)."""
        have = self.pic_have.get((t.house, t.code), {})
        view = t.views[pid]
        if pix.too_many_refs(view) or pix.filled_bytes(view, lambda r: len(have.get(r, ""))) > pix.MAX_FILLED_BYTES:
            # Over the limits (a stored view from before the check): shown with gaps, never filled (R7-FHMAIL-1).
            return pix.swap(view, lambda s: "" if pix.REF_RE.match(s) else s)
        return pix.swap(view, lambda s: have.get(s[len(pix.PREFIX):], "") if pix.REF_RE.match(s) else s)

    def close_room(self, room: Any) -> None:
        """The host's table is gone: tell every guest house."""
        self._forget_pictures(room.code)
        houses = {split_remote(s)[0] for s in room.seats if is_remote(s)}
        for house in houses:
            self.send(house, {"t": "bye", "room": room.code, "reason": "closed"}, ttl=self._ttl(room))
        for inv, data in list(self.out_invites.items()):
            if data["room"] == room.code:
                self.out_invites.pop(inv, None)
                self.send(data["house"], {"t": "invite_cancel", "invite": inv})

    def _forget_pictures(self, code: str) -> None:
        for k in [k for k in self.pic_in if k[1] == code]:
            del self.pic_in[k]
        for k in [k for k in self.pic_origin if k[0] == code]:
            del self.pic_origin[k]
        for k in [k for k in self.pic_url if k[1] == code]:
            del self.pic_url[k]
        for k in [k for k in self.pic_sent if k[1] == code]:
            del self.pic_sent[k]
        self.parked = [x for x in self.parked if x["room"] != code]

    # ── a fair deal (host side) ──────────────────────────────────────
    def begin_deal(self, room: Any, houses: set[str]) -> None:
        secret = secrets.token_bytes(32)
        wait = DEAL_WAIT_MAIL_SEC if getattr(room, "mode", "live") == "mail" else DEAL_WAIT_SEC
        room.dealing = {"secret": secret, "houses": set(houses), "got": {},
                        "deadline": self.clock() + wait}
        h = hashlib.sha256(secret).hexdigest()
        for house in houses:
            self.send(house, {"t": "seed_commit", "room": room.code, "hash": h}, ttl=self._ttl(room))

    def _deal_reveal_in(self, house: str, code: str, secret_hex: str) -> None:
        room = self.hub.rooms.get(code)
        d = room.dealing if room is not None else None
        if d is None or house not in d["houses"]:
            return
        d["got"][house] = bytes.fromhex(secret_hex)
        if set(d["got"]) == d["houses"]:
            self._finish_deal(room)

    def _finish_deal(self, room: Any) -> None:
        d, room.dealing = room.dealing, None
        theirs = sorted(d["got"].values())
        room.deal = {"secret": d["secret"], "secrets": theirs}
        self.hub.finish_start(room, derive_seed(d["secret"], theirs))

    def reveal_deal(self, room: Any) -> None:
        """The game is over: show the guests the seed was what we promised."""
        deal, room.deal = room.deal, None
        if not deal:
            return
        houses = {split_remote(s)[0] for s in room.seats if is_remote(s)}
        for house in houses:
            self.send(house, {"t": "deal_proof", "room": room.code, "secret": deal["secret"].hex(),
                              "secrets": [x.hex() for x in deal["secrets"]]}, ttl=self._ttl(room))

    def tick(self) -> None:
        now = self.clock()
        gone = [k for k, v in self.in_invites.items() if v["expires"] < now]
        for k in gone:
            self.in_invites.pop(k, None)
        for k in [k for k, v in self.out_invites.items() if v["expires"] < now]:
            self.out_invites.pop(k, None)
        if gone:
            self.hub.push_invites()
        for room in list(self.hub.rooms.values()):
            if room.dealing is not None and now >= room.dealing["deadline"]:
                self._finish_deal(room)          # without the houses that didn't answer
        for item in [x for x in self.parked if now >= x["until"]]:
            self.parked.remove(item)             # its picture never came
            self.send(item["house"], {"t": "error", "room": item["room"], "player": item["player"],
                                      "message": "your picture didn't reach the table — try again"})
        for t in self.guest.values():
            if (t.mode == "live" and t.info and t.info.get("state") == "playing"
                    and now - t.heard > HOST_QUIET_SEC and not t.quiet_told):
                t.quiet_told = True
                for pid in self._focused(t):
                    self.hub.send_local(pid, {"t": "error", "message":
                        "the host's house hasn't answered for a while — you can leave the table"})

    # ── guest side: our players at friends' tables ───────────────────
    @staticmethod
    def focus_key(house: str, code: str) -> str:
        return f"@{house}{SEP}{code}"

    def _focus_of(self, pid: str) -> GuestTable | None:
        where = self.hub.seat_of.get(pid, "")
        if not where.startswith("@"):
            return None
        house, _, code = where[1:].partition(SEP)
        return self.guest.get((house, code))

    def _focused(self, t: GuestTable) -> list[str]:
        key = self.focus_key(t.house, t.code)
        return [pid for pid in t.players if self.hub.seat_of.get(pid) == key]

    @property
    def remote_seats(self) -> dict[str, tuple[str, str]]:
        """Our players looking at a friend's table → (house, room)."""
        out = {}
        for t in self.guest.values():
            for pid in self._focused(t):
                out[pid] = (t.house, t.code)
        return out

    def _save(self, t: GuestTable) -> None:
        if self.store is not None and t.mode == "mail":
            keys = {p: self.hub.keys[p] for p in sorted(t.players) if p in self.hub.keys}
            self.store.save_guest(t.house, t.code, {**t.to_store(), "keys": keys})

    def _drop(self, t: GuestTable) -> None:
        self.guest.pop((t.house, t.code), None)
        self.pic_have.pop((t.house, t.code), None)
        if self.store is not None and t.mode == "mail":
            self.store.drop_guest(t.house, t.code)

    def restore_guest(self, house: str, code: str, data: dict) -> None:
        t = GuestTable.from_store(house, code, data)
        if t.info is not None:
            # The same rule as a room mail: one of our online games, the one
            # it was pinned to, rendered with our copy (a row saved before
            # 0.1.10 never went through that check).
            game = self._online_game(t.info["game"].get("id"))
            if game is None or (t.game is not None and game.id != t.game):
                t.info = None
                if not isinstance(data.get("game"), str):
                    t.game = None          # it came from that info: pin to the next good one instead
                # Ask the host for the table again, or it stays hidden until it sends one.
                self.send(house, {"t": "resync", "room": code}, ttl=TTL_MAIL if t.mode == "mail" else TTL_MOVE)
            else:
                t.game = game.id
                t.info = {**t.info, "game": {**t.info["game"], "plugin": game.plugin},
                          "players": _clean_players(t.info.get("players"))}
        self.guest[(house, code)] = t
        keys = data.get("keys")
        if isinstance(keys, dict):
            for pid, h in keys.items():
                if pid in t.players and isinstance(h, str):
                    self.hub.keys.setdefault(pid, h)

    def accept(self, pid: str, house: str, invite: str) -> None:
        from domovoi_plugin_games.hub import GameError

        inv = self.in_invites.get((house, invite))
        if inv is None or inv["expires"] < self.clock():
            raise GameError("that invite has expired")
        if self._online_game(inv["game"]) is None:
            raise GameError("that game can't be played with friend houses here")
        profile = self.hub.profiles[pid]
        held = self.guest.get((house, inv["room"]))
        if held is not None and held.game is not None and held.game != inv["game"]:
            raise GameError("that table is playing a different game now")
        t = self.guest.setdefault((house, inv["room"]), GuestTable(house, inv["room"], inv.get("mode") or "live"))
        if t.game is None:
            t.game = inv["game"]
        t.players.add(pid)
        t.heard = self.clock()
        self.hub.seat_of[pid] = self.focus_key(house, inv["room"])
        self._save(t)
        self.send(house, {"t": "join", "invite": invite,
                          "player": {"id": pid, "name": profile.name, "color": profile.color}},
                  ttl=TTL_MAIL if t.mode == "mail" else TTL_MOVE)

    def _online_game(self, game_id: Any) -> Any:
        """Our own game type for ``game_id`` when it is one we play with
        friend houses, else None."""
        g = self.hub.game_types().get(game_id) if isinstance(game_id, str) else None
        return g if g is not None and getattr(g, "online", False) else None

    def decline(self, house: str, invite: str) -> None:
        if self.in_invites.pop((house, invite), None) is not None:
            self.send(house, {"t": "decline", "invite": invite})
            self.hub.push_invites()

    def _hook(self, t: "GuestTable", name: str) -> Callable | None:
        game = self.hub.game_types().get(((t.info or {}).get("game") or {}).get("id"))
        return getattr(game, name, None)

    def act(self, pid: str, payload: dict) -> None:
        t = self._focus_of(pid)
        if t is None:
            return
        hook = self._hook(t, "guest_act")
        if hook is None:
            self._send_act(t, pid, payload)
            return

        async def go():
            try:
                self._send_act(t, pid, await hook(self.focus_key(t.house, t.code), pid, payload))
            except ValueError as e:                  # the game's own "no" (its ValueError subclass)
                self.hub.send_local(pid, {"t": "error", "message": str(e)})
            except Exception:  # noqa: BLE001
                log.exception("games link: a move for a friend's table failed")
                self.hub.send_local(pid, {"t": "error", "message": "that move couldn't be sent"})
        self._spawn(go())

    def _send_act(self, t: "GuestTable", pid: str, payload: dict) -> None:
        from domovoi_plugin_games.hub import GameError

        ttl = TTL_MAIL if t.mode == "mail" else TTL_MOVE
        images: list[tuple[str, bytes]] = []

        def out(s: str) -> str:
            if not pix.is_picture(s):
                return s
            raw = pix.picture_bytes(s)
            if not raw or len(raw) > pix.SOURCE_MAX:
                raise GameError("that picture is too big to send to a friend house")
            ref = pix.ref_of(s)
            images.append((ref, raw))
            self._keep(t, ref, s)                    # the host refers to it by this
            return pix.PREFIX + ref
        payload = pix.swap(payload, out)
        for ref, raw in images:                      # the picture first, then the move
            self.send_image(t.house, raw, pix.tag_for(t.code, ref), ttl=ttl,
                            on_fail=lambda pid=pid: self.hub.send_local(pid, {
                                "t": "error", "message": "your picture couldn't be sent to the table"}))
        self.send(t.house, {"t": "act", "room": t.code, "player": pid, "payload": payload}, ttl=ttl)

    def leave(self, pid: str, house: str | None = None, code: str | None = None) -> None:
        """Our player gets up from a friend's table (by mail: resigns)."""
        t = self.guest.get((house, code)) if house else self._focus_of(pid)
        if t is None or pid not in t.players:
            return
        t.players.discard(pid)
        t.views.pop(pid, None)
        if self.hub.seat_of.get(pid) == self.focus_key(t.house, t.code):
            self.hub.seat_of.pop(pid, None)
        self.send(t.house, {"t": "leave", "room": t.code, "player": pid},
                  ttl=TTL_MAIL if t.mode == "mail" else TTL_MOVE)
        if not t.players:
            self._drop(t)
        else:
            self._save(t)

    def open(self, pid: str, house: str, code: str) -> None:
        """Look at a friend's table we sit at (by-mail tables)."""
        from domovoi_plugin_games.hub import GameError

        t = self.guest.get((house, code))
        if t is None or pid not in t.players:
            raise GameError("you're not at that table")
        self.hub.seat_of[pid] = self.focus_key(house, code)
        self.replay(pid)

    def replay(self, pid: str) -> None:
        """Show our player the table they're looking at again."""
        t = self._focus_of(pid)
        if t is None:
            return
        if t.info:
            self.hub.send_local(pid, {"t": "room", "room": self._local_room(t, pid)})
        if pid in t.views:
            self._show_view(t, pid)

    def _me(self, t: GuestTable, pid: str) -> str:
        return next((p["id"] for p in (t.info or {}).get("players", [])
                     if p.get("mine") and split_remote(p["id"])[1] == pid), pid)

    def _local_room(self, t: GuestTable, pid: str) -> dict:
        return {**t.info, "code": t.code, "me": self._me(t, pid), "remote": True,
                "where": self.focus_key(t.house, t.code), "host_house": self.house_name(t.house)}

    def tables_for(self, pid: str) -> list[dict]:
        """Our player's seats at friends' by-mail tables, for the lobby."""
        out = []
        for t in self.guest.values():
            if pid not in t.players or t.mode != "mail" or not t.info:
                continue
            try:
                view = t.views.get(pid)
                view = view if isinstance(view, dict) else {}
                out.append({"where": self.focus_key(t.house, t.code), "game": t.info["game"]["name"],
                            "with": self.house_name(t.house), "state": t.info.get("state"),
                            "your_move": view.get("turn") == self._me(t, pid) and t.info.get("state") == "playing",
                            "players": [p["name"] for p in t.info.get("players", [])]})
            except Exception:  # noqa: BLE001 — one friend's odd table never hides the rest (R7-PLG-2)
                log.warning("games link: a friend's table (%s) couldn't be listed", t.code)
        return out

    def invites_view(self) -> list[dict]:
        now = self.clock()
        return [{"house": h, "invite": i, "game": v["game"], "game_name": v.get("game_name") or v["game"],
                 "host_name": v["host_name"], "seats": v["seats"], "mode": v.get("mode") or "live",
                 "house_name": self.house_name(h)}
                for (h, i), v in self.in_invites.items() if v["expires"] >= now]

    # ── receiving ────────────────────────────────────────────────────
    async def on_mail(self, house: str, mail_id: str, seq: int, value: Any) -> None:
        """Core's mail handler (at least once, in seq order, maybe gaps)."""
        if mail_id in self._seen:
            return
        self._seen[mail_id] = None
        while len(self._seen) > SEEN_MAX:
            self._seen.popitem(last=False)
        if hasattr(value, "png") and hasattr(value, "tag"):      # a FriendImage
            try:
                self._picture_arrived(house, value)
            except Exception:  # noqa: BLE001
                log.exception("games link: a picture from a friend failed")
            return
        msg = c.plain(value)
        try:
            self._dispatch(house, msg)
        except Exception:  # noqa: BLE001 — never let one mail pause the friend
            log.exception("games link: a %s mail from a friend failed", msg.get("t"))

    def _dispatch(self, house: str, m: dict) -> None:
        t = m["t"]
        hub = self.hub
        table = self.guest.get((house, m["room"])) if "room" in m else None
        if table is not None:
            table.heard = self.clock()
            table.quiet_told = False
        if t == "hello":
            first = house not in self.peers
            self.peers[house] = {"proto": list(m["proto"]), "games": dict(m["games"]), "at": self.clock()}
            if first or self.clock() - self._hello_sent.get(house, -1e9) > HELLO_EVERY:
                self._hello(house)
            hub.push_friends()
        elif t == "invite":
            now = self.clock()
            if self._online_game(m["game"]) is None:
                return                  # not a game we play with friend houses
            if m["expires"] >= now:
                # A friend sets the expiry: held to our own invites' longest
                # life, and at most a handful kept per friend (R7-PLG-3).
                m = {**m, "expires": min(int(m["expires"]), int(now + INVITE_MAIL_SEC))}
                self.in_invites.pop((house, m["invite"]), None)
                self.in_invites[(house, m["invite"])] = m
                theirs = [k for k in self.in_invites if k[0] == house]
                for k in theirs[:max(0, len(theirs) - INVITES_PER_HOUSE)]:
                    self.in_invites.pop(k, None)
                hub.push_invites()
        elif t == "invite_cancel":
            if self.in_invites.pop((house, m["invite"]), None) is not None:
                hub.push_invites()
        # ── host side ──
        elif t == "join":
            inv = self.out_invites.get(m["invite"])
            if inv is None or inv["house"] != house or inv["expires"] < self.clock():
                self.send(house, {"t": "bye", "room": inv["room"] if inv else "XXXX", "reason": "expired"})
                return
            p = m["player"]
            hub.remote_join(inv["room"], remote_id(house, p["id"]), p["name"], p.get("color") or "#888888")
        elif t == "decline":
            self.out_invites.pop(m["invite"], None)
        elif t == "act":
            self._remote_act(house, m["room"], m["player"],
                             m["payload"] if isinstance(m["payload"], dict) else {})
        elif t == "leave":
            hub.remote_leave(remote_id(house, m["player"]), m["room"])
        elif t == "resync":
            room = hub.rooms.get(m["room"])
            if room is not None:
                for s in room.seats:
                    if is_remote(s) and split_remote(s)[0] == house:
                        hub.push_one(room, s)
        elif t == "seed_reveal":
            self._deal_reveal_in(house, m["room"], m["secret"])
        # ── guest side ──
        elif table is None:
            if t in ("room", "view") and m.get("room"):
                pass                    # not a table any of our players sits at (any more)
        elif t == "room":
            if not _room_info_ok(m["info"]) or self._stale(("room", house, m["room"]), m["n"]):
                return
            # The table must stay the game our player was invited to, and one
            # we play online; the page renders it with OUR copy of that game,
            # whatever plugin the host names (R7-BRAWL-3).
            game = self._online_game(m["info"]["game"].get("id"))
            if game is None or (table.game is not None and game.id != table.game):
                return
            if table.game is None:
                table.game = game.id
            if m["info"].get("state") == "lobby":
                table.first.clear()                       # a new game at this table
            table.info = {**m["info"], "game": {**m["info"]["game"], "plugin": game.plugin},
                          "players": _clean_players(m["info"].get("players"))}
            table.mode = m["info"].get("mode") or table.mode
            self._save(table)
            for pid in self._focused(table):
                hub.send_local(pid, {"t": "room", "room": self._local_room(table, pid)})
            hub.push_tables(table.players)
        elif t == "view":
            pid = m["player"]
            if not isinstance(m["view"], dict):
                return                  # a view is an object; anything else is dropped (R7-PLG-2)
            if pid not in table.players or self._stale(("view", house, m["room"], pid), m["n"]):
                return
            table.views[pid] = m["view"]
            table.first.setdefault(pid, m["view"])
            self._save(table)
            if pid in self._focused(table):
                self._show_view(table, pid)
            done = self._hook(table, "guest_finished")
            if done is not None:            # the game knows when its own view means "over"
                self._spawn(self._call(done, self.focus_key(house, table.code), pid, m["view"]))
            hub.push_tables({pid})
        elif t == "error":
            if m["player"] in self._focused(table):
                hub.send_local(m["player"], {"t": "error", "message": m["message"]})
        elif t == "bye":
            reason = {"closed": "the host closed the table", "expired": "that invite expired",
                      "full": "that table is full", "started": "that game had already started",
                      "gone": "that table has ended"}.get(m.get("reason") or "", "the table ended")
            for pid in self._focused(table):
                hub.seat_of.pop(pid, None)
                hub.send_local(pid, {"t": "error", "message": reason})
                hub.send_local(pid, {"t": "left"})
            players = set(table.players)
            self._drop(table)
            hub.push_tables(players)
        elif t == "seed_commit":
            table.commit = m["hash"]
            table.secret = secrets.token_bytes(32)
            # The host deals with the formula its version has: a house still
            # on proto 1 (a rematch at a table from before the update) uses 1.
            peer = self.peers.get(house)
            table.seed_v = 1 if peer is not None and c.PROTO not in peer["proto"] else SEED_V
            self._save(table)
            self.send(house, {"t": "seed_reveal", "room": m["room"], "secret": table.secret.hex()},
                      ttl=TTL_MAIL if table.mode == "mail" else TTL_MOVE)
        elif t == "deal_proof":
            self._check_deal(table, m)

    def _stale(self, key: tuple, n: int) -> bool:
        last = self._last_n.get(key, -1)
        if n <= last:
            return True
        self._last_n[key] = n
        return False

    # ── a fair deal (guest side) ─────────────────────────────────────
    def _check_deal(self, table: GuestTable, m: dict) -> None:
        commit, mine = table.commit, table.secret
        table.commit = table.secret = None
        host_secret = bytes.fromhex(m["secret"])
        theirs = sorted(bytes.fromhex(x) for x in m["secrets"])
        verdict: bool | None
        if commit is None or mine is None:
            verdict = None
        elif hashlib.sha256(host_secret).hexdigest() != commit or mine not in theirs:
            verdict = False
        else:
            verdict = self._replay_deal(table, derive_seed(host_secret, theirs, table.seed_v))
        self._save(table)
        if verdict is None:
            return
        for pid in table.players:
            self.hub.send_local(pid, {"t": "deal_check", "ok": verdict, "message":
                "the deal checked out: it was shuffled fairly" if verdict else
                "this deal didn't match what the host's house promised"})

    def _replay_deal(self, table: GuestTable, seed: int) -> bool | None:
        """Deal the game again from the agreed seed and compare it with the
        first view each of our players got."""
        info = table.info
        game = self.hub.game_types().get(info["game"]["id"]) if info else None
        if game is None:
            return None
        players = [{"id": p["id"], "name": p["name"], "color": p.get("color") or "#888888"}
                   for p in info["players"]]
        try:
            fresh = game.create(players, dict(info.get("options") or {}), seed)
        except Exception:  # noqa: BLE001 — a different version: can't tell
            return None
        check = getattr(fresh, "deal_matches", None)
        results = []
        for p in info["players"]:
            if not p.get("mine"):
                continue
            first = table.first.get(split_remote(p["id"])[1])
            if check is not None and first is not None:
                results.append(check(first, p["id"]))
        known = [r for r in results if r is not None]
        return None if not known else all(known)
