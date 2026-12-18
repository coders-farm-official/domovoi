"""Faster direct connections between friend houses: the rules (1.6.0, P1).

Friend Houses ("serverless messaging and friend system between households")
sends photos and files straight between two friend houses over UDP,
encrypted and compressed, instead of over Tor (design note
``1.6.0/TRANSPORT.md``; public wording "faster direct connections between
friend houses", or "fast transfer"). Tor carries only the coordination
(``DIRECT`` frames, :mod:`domovoi.friend_houses.direct_wire`), and bulk data
never falls back to Tor.

This module is the pure part, tested without a database or a network:

* the house settings and their checks (:class:`Settings`), with the
  owner's defaults of 2026-12-02: the router port opened only while it is
  needed, no "try harder" punch, 20 GB a day per friend and 50 GB a day
  for the house, outside lookups on and "Don't ask outside servers" off;
* the gates, in order (:func:`local_gate`, :func:`peer_gate`): the
  internet answer, a Mac house, the house switch, the data-use accept, the
  friend switch, this house's consent that the friend sees its address,
  the helper, then the friend's own answers;
* the limits (:class:`Rates`, :func:`daily_reason`);
* the attempt state machine (:class:`Attempt`);
* the logging rule: no internet address, key or token ever reaches a log
  line (:class:`Redact`, installed on this package's loggers).

The running part (the helper, the signalling, Test) is
:mod:`domovoi.friend_houses.direct_service`.
"""

from __future__ import annotations

import enum
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any

from domovoi.friend_houses import direct_wire as dw

SETTINGS_KEY = "friend_houses_direct"
DEFAULT_PORT = 6372
PORT_MIN, PORT_MAX = 1024, 65535
#: The built-in STUN list: only servers confirmed from their projects'
#: own source (TRANSPORT.md section 7). Unverified ones aren't shipped on.
BUILTIN_STUN: tuple[tuple[str, int], ...] = (
    ("stun.nextcloud.com", 443),
    ("stun.freeswitch.org", 3478),
)
MAX_STUN = 8
GB = 1024 ** 3
LIMIT_DEFAULTS: dict[str, int | None] = {
    "file_gb": 50,
    "share_gb": 100,
    "share_items": 500,
    "friend_in_day_gb": 20,   # owner, 2026-12-02
    "house_in_day_gb": 50,    # owner, 2026-12-02
    "house_out_day_gb": 50,
    "mbit": None,             # no speed limit by default
}
LIMIT_RANGES: dict[str, tuple[int, int]] = {
    "file_gb": (1, 10_000),
    "share_gb": (1, 10_000),
    "share_items": (1, 500),
    "friend_in_day_gb": (1, 10_000),
    "house_in_day_gb": (1, 10_000),
    "house_out_day_gb": (1, 10_000),
    "mbit": (1, 100_000),
}
OFFERS_PER_HOUR = 30      # per friend, both directions counted separately
LIVE_PER_HOUSE = 4
TEST_BYTES = 4 * 1024 * 1024
HELPER_VERSION = 1

_HOST = re.compile(r"^(?=.{1,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\Z")


class DirectError(Exception):
    """Something a person can fix; the message says how."""


# ─── logging ──────────────────────────────────────────────────────────────

_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
# Any run of hex digits, colons and dots with at least two colons: every
# IPv6 form (compressed, scoped, v4-mapped). A time like 12:30:45 goes too.
_IPV6 = re.compile(r"(?<![\w:.])(?=[0-9A-Fa-f.]*:[0-9A-Fa-f.]*:)[0-9A-Fa-f:.]+(?:%\w+)?(?![\w:])")
_LONGHEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")


def redact(text: str) -> str:
    """The backstop for log lines: internet addresses, keys and tokens
    become placeholders. The code never formats them into a log line in
    the first place; this catches a mistake."""
    text = _LONGHEX.sub("[hex]", text)
    text = _IPV6.sub("[address]", text)
    return _IPV4.sub("[address]", text)


class Redact(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 — a bad format string: drop its arguments
            message = str(record.msg)
        record.msg = redact(message)
        record.args = ()
        return True


log = logging.getLogger("domovoi.friend_houses.direct")
if not any(isinstance(f, Redact) for f in log.filters):
    log.addFilter(Redact())


# ─── settings ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    cap_accepted_at: float | None = None
    cap_accepted_by: str | None = None
    monthly_cap_gb: int | None = None
    port: int = DEFAULT_PORT
    upnp: bool = True
    forward: bool = False
    punch: bool = True
    no_outside_lookups: bool = False  # owner: outside lookups ON by default
    stun: tuple[tuple[str, int], ...] | None = None  # None: the built-in list
    limits: dict[str, int | None] = field(default_factory=lambda: dict(LIMIT_DEFAULTS))

    @property
    def stun_list(self) -> tuple[tuple[str, int], ...]:
        return BUILTIN_STUN if self.stun is None else self.stun

    def limit(self, name: str) -> int | None:
        value = self.limits.get(name, LIMIT_DEFAULTS[name])
        return value

    def view(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "data_use_accepted": self.cap_accepted_at is not None,
            "monthly_cap_gb": self.monthly_cap_gb,
            "port": self.port,
            "upnp": self.upnp,
            "forward": self.forward,
            "punch": self.punch,
            "no_outside_lookups": self.no_outside_lookups,
            "stun": [{"host": h, "port": p} for h, p in self.stun_list],
            "stun_is_builtin": self.stun is None,
            "limits": dict(self.limits),
        }


def _stun_entry(value: Any) -> tuple[str, int]:
    if isinstance(value, dict):
        host, port = value.get("host"), value.get("port", 3478)
    elif isinstance(value, (list, tuple)) and len(value) == 2:
        host, port = value
    elif isinstance(value, str):
        host, _, p = value.strip().rpartition(":") if ":" in value else (value.strip(), "", "3478")
        port = p
    else:
        raise DirectError("A STUN server is a name like stun.example.org, with an optional :port.")
    host = str(host or "").strip().lower().rstrip(".")
    try:
        port = int(port)
    except (TypeError, ValueError):
        raise DirectError("A STUN server's port is a number from 1 to 65535.") from None
    if not _HOST.match(host):
        raise DirectError("A STUN server is a name like stun.example.org (not an address).")
    if not 1 <= port <= 65535:
        raise DirectError("A STUN server's port is a number from 1 to 65535.")
    return host, port


def from_stored(raw: Any) -> Settings:
    """The settings from the stored row; anything unreadable falls back to
    its default (never to "on")."""
    if not isinstance(raw, dict):
        return Settings()
    s = Settings()
    try:
        port = int(raw.get("port", DEFAULT_PORT))
        if PORT_MIN <= port <= PORT_MAX:
            s = replace(s, port=port)
    except (TypeError, ValueError):
        pass
    for name in ("upnp", "forward", "punch", "no_outside_lookups"):
        if isinstance(raw.get(name), bool):
            s = replace(s, **{name: raw[name]})
    accepted = raw.get("cap_accepted_at")
    if isinstance(accepted, (int, float)) and accepted > 0:
        by = raw.get("cap_accepted_by")
        s = replace(s, cap_accepted_at=float(accepted), cap_accepted_by=str(by)[:64] if by else None)
    cap = raw.get("monthly_cap_gb")
    if isinstance(cap, int) and 1 <= cap <= 1_000_000:
        s = replace(s, monthly_cap_gb=cap)
    stun = raw.get("stun")
    if isinstance(stun, list):
        try:
            s = replace(s, stun=tuple(_stun_entry(x) for x in stun[:MAX_STUN]))
        except DirectError:
            pass
    limits = dict(LIMIT_DEFAULTS)
    if isinstance(raw.get("limits"), dict):
        for name, (lo, hi) in LIMIT_RANGES.items():
            v = raw["limits"].get(name)
            if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi:
                limits[name] = v
    s = replace(s, limits=limits)
    # On only with the data-use warning accepted (both are required).
    s = replace(s, enabled=raw.get("enabled") is True and s.cap_accepted_at is not None)
    return s


def to_stored(s: Settings) -> dict[str, Any]:
    return {
        "enabled": s.enabled,
        "cap_accepted_at": s.cap_accepted_at,
        "cap_accepted_by": s.cap_accepted_by,
        "monthly_cap_gb": s.monthly_cap_gb,
        "port": s.port,
        "upnp": s.upnp,
        "forward": s.forward,
        "punch": s.punch,
        "no_outside_lookups": s.no_outside_lookups,
        "stun": None if s.stun is None else [[h, p] for h, p in s.stun],
        "limits": dict(s.limits),
    }


def apply_patch(s: Settings, patch: dict[str, Any], *, by: str, now: float | None = None) -> Settings:
    """``s`` changed by an admin's ``patch``, checked (DirectError in plain
    words). Turning fast transfer on needs the data-use warning accepted,
    in this patch or before."""
    now = time.time() if now is None else now
    if "accept_data_use" in patch:
        if patch["accept_data_use"] is True:
            s = replace(s, cap_accepted_at=now, cap_accepted_by=by[:64])
        elif patch["accept_data_use"] is False:
            s = replace(s, cap_accepted_at=None, cap_accepted_by=None, enabled=False)
    if "enabled" in patch:
        on = patch["enabled"]
        if not isinstance(on, bool):
            raise DirectError("Fast transfer is either on or off.")
        if on and s.cap_accepted_at is None:
            raise DirectError("Please read and accept the data-use warning first.")
        s = replace(s, enabled=on)
    if "port" in patch:
        try:
            port = int(patch["port"])
        except (TypeError, ValueError):
            raise DirectError(f"The port is a number from {PORT_MIN} to {PORT_MAX}.") from None
        if not PORT_MIN <= port <= PORT_MAX or port in (6369, 6370):
            raise DirectError(f"The port is a number from {PORT_MIN} to {PORT_MAX}, other than Domovoi's own.")
        s = replace(s, port=port)
    for name in ("upnp", "forward", "punch", "no_outside_lookups"):
        if name in patch:
            if not isinstance(patch[name], bool):
                raise DirectError("That setting is either on or off.")
            s = replace(s, **{name: patch[name]})
    if "monthly_cap_gb" in patch:
        cap = patch["monthly_cap_gb"]
        if cap is not None and (not isinstance(cap, int) or isinstance(cap, bool) or not 1 <= cap <= 1_000_000):
            raise DirectError("The monthly data cap is a whole number of GB, or empty.")
        s = replace(s, monthly_cap_gb=cap)
    if "stun" in patch:
        stun = patch["stun"]
        if stun is None:
            s = replace(s, stun=None)  # back to the built-in list
        else:
            if not isinstance(stun, list) or len(stun) > MAX_STUN:
                raise DirectError(f"The list holds at most {MAX_STUN} servers.")
            entries = tuple(_stun_entry(x) for x in stun)
            if len(set(entries)) != len(entries):
                raise DirectError("That server is already on the list.")
            s = replace(s, stun=entries)
    if "limits" in patch:
        if not isinstance(patch["limits"], dict):
            raise DirectError("Those limits weren't understood.")
        limits = dict(s.limits)
        for name, v in patch["limits"].items():
            if name not in LIMIT_RANGES:
                raise DirectError("Those limits weren't understood.")
            lo, hi = LIMIT_RANGES[name]
            if v is None and name == "mbit":
                limits[name] = None
                continue
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise DirectError(f"That limit is a whole number from {lo} to {hi}.")
            limits[name] = v
        s = replace(s, limits=limits)
    return s


# ─── gates ────────────────────────────────────────────────────────────────


def local_gate(*, policy: str, mac: bool, house: Settings, friend_enabled: bool,
               consent: bool, helper_up: bool) -> dw.Reason | None:
    """Why this house can't start or accept an attempt with a friend, in
    the order the page explains it; None when it can."""
    if policy == "never":
        return dw.Reason.INTERNET_OFF
    if mac:
        return dw.Reason.NOT_AVAILABLE
    if not house.enabled:
        return dw.Reason.OFF_HERE
    if house.cap_accepted_at is None:
        return dw.Reason.CAP_NOT_ACCEPTED
    if not friend_enabled:
        return dw.Reason.OFF_FOR_FRIEND
    if not consent:
        return dw.Reason.NO_CONSENT
    if not helper_up:
        return dw.Reason.HELPER_DOWN
    return None


def peer_gate(peer_proto: int | None, status: dw.Status | None) -> dw.Reason | None:
    """What the friend's own answers say, before any address is sent:
    their Domovoi speaks fast transfer, and their STATUS says it's on for
    this house and they agreed to show their address."""
    from domovoi.friend_houses import session as fs

    if peer_proto is not None and peer_proto < fs.PROTO_DIRECT:
        return dw.Reason.VERSION
    if status is None:
        return dw.Reason.VERSION if peer_proto is None else dw.Reason.OFF_FOR_FRIEND
    if status.has(dw.F_NOT_AVAILABLE):
        return dw.Reason.NOT_AVAILABLE
    if not status.has(dw.F_ON_FOR_FRIEND):
        return dw.Reason.OFF_FOR_FRIEND
    if not status.has(dw.F_CONSENT):
        return dw.Reason.NO_CONSENT
    if not status.has(dw.F_HELPER_UP):
        return dw.Reason.HELPER_DOWN
    return None


# ─── limits ───────────────────────────────────────────────────────────────


class Rates:
    """At most :data:`OFFERS_PER_HOUR` attempts an hour per friend, one live
    attempt per friend, :data:`LIVE_PER_HOUSE` at once for the house."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._offers: dict[str, deque] = {}
        self.live: dict[str, bytes] = {}  # friend id -> attempt id

    def check(self, friend_id: str) -> tuple[dw.Reason | None, int]:
        """(reason, retry_after_s) for starting one more, without counting it."""
        if friend_id in self.live:
            return dw.Reason.BUSY, 30
        if len(self.live) >= LIVE_PER_HOUSE:
            return dw.Reason.BUSY, 60
        times = self._offers.get(friend_id, deque())
        now = self._clock()
        while times and now - times[0] > 3600:
            times.popleft()
        if len(times) >= OFFERS_PER_HOUR:
            return dw.Reason.RATE, max(2, int(3600 - (now - times[0])) + 1)
        return None, 0

    def start(self, friend_id: str, attempt_id: bytes) -> dw.Reason | None:
        reason, _ = self.check(friend_id)
        if reason is not None:
            return reason
        self._offers.setdefault(friend_id, deque()).append(self._clock())
        self.live[friend_id] = attempt_id
        return None

    def end(self, friend_id: str, attempt_id: bytes) -> None:
        if self.live.get(friend_id) == attempt_id:
            del self.live[friend_id]


def daily_reason(*, size: int, friend_in_today: int, house_in_today: int, house: Settings) -> dw.Reason | None:
    """Whether ``size`` more bytes may come in today from this friend."""
    if friend_in_today + size > (house.limit("friend_in_day_gb") or 0) * GB:
        return dw.Reason.DAILY_LIMIT
    if house_in_today + size > (house.limit("house_in_day_gb") or 0) * GB:
        return dw.Reason.DAILY_LIMIT
    return None


def friend_out_day_bytes(house: Settings) -> int:
    """One friend's part of the day's sending allowance: half the house's,
    so one friend can never use it all (R8M-FRIEND-4)."""
    return ((house.limit("house_out_day_gb") or 0) * GB) // 2


def daily_out_reason(*, size: int, house_out_today: int, house: Settings,
                     friend_out_today: int | None = None) -> dw.Reason | None:
    if house_out_today + size > (house.limit("house_out_day_gb") or 0) * GB:
        return dw.Reason.DAILY_LIMIT
    if friend_out_today is not None and friend_out_today + size > friend_out_day_bytes(house):
        return dw.Reason.DAILY_LIMIT
    return None


def share_reason(*, size: int, items: int, largest: int, house: Settings) -> dw.Reason | None:
    """One share against the per-file and per-share limits (P2/P3 use it)."""
    if largest > (house.limit("file_gb") or 0) * GB or size > (house.limit("share_gb") or 0) * GB:
        return dw.Reason.TOO_BIG
    if items > (house.limit("share_items") or 0):
        return dw.Reason.TOO_BIG
    return None


# ─── the attempt state machine ────────────────────────────────────────────


class Phase(enum.Enum):
    NEW = "new"              # being prepared (keys, candidates)
    OFFERED = "offered"      # initiator: OFFER sent, waiting for ANSWER
    ANSWERED = "answered"    # both sides have each other's keys and candidates
    STEPPING = "stepping"    # a GO is running
    CONNECTED = "connected"  # an encrypted direct link is up
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = frozenset({Phase.DONE, Phase.FAILED, Phase.CANCELLED})


class BadTransition(Exception):
    """A frame that doesn't fit where the attempt is: the attempt ends."""


# (initiator?, phase, event) -> next phase
_MOVES: dict[tuple[bool, Phase, str], Phase] = {
    (True, Phase.NEW, "send_offer"): Phase.OFFERED,
    (True, Phase.OFFERED, "recv_answer_ok"): Phase.ANSWERED,
    (True, Phase.OFFERED, "recv_answer_no"): Phase.FAILED,
    (True, Phase.ANSWERED, "send_go"): Phase.STEPPING,
    (True, Phase.STEPPING, "step_ok"): Phase.CONNECTED,
    (True, Phase.STEPPING, "step_failed"): Phase.ANSWERED,
    (True, Phase.ANSWERED, "give_up"): Phase.FAILED,
    (True, Phase.CONNECTED, "finish"): Phase.DONE,
    (False, Phase.NEW, "send_answer_ok"): Phase.ANSWERED,
    (False, Phase.NEW, "send_answer_no"): Phase.FAILED,
    (False, Phase.ANSWERED, "recv_go"): Phase.STEPPING,
    (False, Phase.STEPPING, "step_ok"): Phase.CONNECTED,
    (False, Phase.STEPPING, "step_failed"): Phase.ANSWERED,
    (False, Phase.CONNECTED, "finish"): Phase.DONE,
}
#: At most this many GOs per attempt (dial, dial back, punch).
MAX_STEPS = 3


@dataclass
class Attempt:
    attempt_id: bytes
    friend_id: str
    initiator: bool
    purpose: dw.Purpose
    phase: Phase = Phase.NEW
    steps: list[tuple[str, str]] = field(default_factory=list)  # (step, outcome or reason)
    reason: dw.Reason | None = None
    started: float = field(default_factory=time.monotonic)

    def move(self, event: str) -> Phase:
        if self.phase in TERMINAL:
            raise BadTransition(f"{event} after the attempt ended")
        if event == "cancel":
            self.phase = Phase.CANCELLED
            return self.phase
        nxt = _MOVES.get((self.initiator, self.phase, event))
        if nxt is None:
            raise BadTransition(f"{event} doesn't fit {self.phase.value}")
        if event in ("send_go", "recv_go") and len(self.steps) >= MAX_STEPS:
            raise BadTransition("too many steps")
        self.phase = nxt
        return nxt

    def fail(self, reason: dw.Reason) -> None:
        if self.phase not in TERMINAL:
            self.phase = Phase.CANCELLED if reason is dw.Reason.CANCELLED else Phase.FAILED
        self.reason = reason

    @property
    def done(self) -> bool:
        return self.phase in TERMINAL


def step_order(*, mine: set[str], theirs: set[str], punch_here: bool, punch_there: bool) -> list[str]:
    """The steps to try, in the owner's order: (1) a router mapping or (2) a
    port forward, on either house, as a direct dial (this house's own
    first: that is the dial-back that proves inbound works here), then (3)
    the punch when both allow it. ``mine``/``theirs``: candidate kinds."""
    reachable = {"upnp", "forward", "ipv6"}
    out = []
    if mine & reachable:
        out.append("dial_back")
    if theirs & reachable:
        out.append("dial")
    if punch_here and punch_there:
        out.append("punch")
    elif not out:
        out.append("dial")  # same network, say: LAN candidates
    return out[:MAX_STEPS]


#: How a connection is described on the page, by the kind of address that won.
def connected_sentence(step: str, remote_kind: str, *, friend: str, here: str = "this house") -> str:
    if remote_kind == "lan":
        return "Connected over your home network."
    if remote_kind == "ipv6":
        return "Connected over IPv6."
    if step == "dial_back":
        return f"Connected through {here}'s router or port forward."
    if remote_kind == "upnp":
        return f"Connected through {friend}'s router."
    if remote_kind == "forward":
        return f"Connected through {friend}'s port forward."
    return "Connected directly. A port forward would make this more reliable, but you don't need one."


def nat_sentence(*, nat: str, carrier_nat: bool, two_routers: bool, lookups_off: bool) -> str | None:
    """What the page says about this house's network (TRANSPORT.md 5)."""
    if carrier_nat:
        return ("Your internet provider shares one address between many homes, so a port forward on "
                "your router won't help. If your friend can set up a port forward or UPnP, that works.")
    if two_routers:
        return ("There are two routers between this house and the internet. The forward has to go on "
                "both, or put the internet provider's box in bridge mode.")
    if nat == "changes_port":
        return ("This house's router makes direct connections hard. A port forward or UPnP on either "
                "house fixes it.")
    if nat == "udp_blocked":
        return "This network doesn't allow direct connections at all."
    if lookups_off and nat == "unknown":
        return ("Asking outside servers is off. Domovoi can only guess your address, and a guess "
                "often doesn't work.")
    return None
