"""Friend Houses sessions stay bounded when the friend misbehaves: closing
never waits on a peer that stopped reading, and a wait for an ack or a pong
does not last for as long as the friend keeps pinging
(domovoi/friend_houses/session.py, messages.py)."""

from __future__ import annotations

import asyncio
import time

from domovoi.friend_houses import messages as fm
from domovoi.friend_houses import session as fs


class _StuckWriter:
    """A stream whose other end stopped reading: drain never returns."""

    def __init__(self) -> None:
        self.closed = False

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        await asyncio.sleep(3600)

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        await asyncio.sleep(3600)


class _Transport:
    def encrypt(self, data: bytes) -> bytes:
        return data


async def test_close_does_not_wait_on_a_peer_that_stopped_reading(monkeypatch) -> None:
    monkeypatch.setattr(fs, "CLOSE_DEADLINE_SEC", 0.05)
    writer = _StuckWriter()
    sess = fs.Session(None, writer, _Transport(), None)  # type: ignore[arg-type]
    started = time.monotonic()
    await asyncio.wait_for(sess.close(), 2)
    assert writer.closed and time.monotonic() - started < 1


class _Pinger:
    """A friend that answers every wait with another ping."""

    def __init__(self) -> None:
        self.pongs = 0

    async def recv(self, *, timeout: float = 0, accept=None) -> tuple[fs.Kind, bytes]:
        return fs.Kind.PING, b"x" * 8

    async def send(self, kind: fs.Kind, body: bytes = b"") -> None:
        if kind is fs.Kind.PONG:
            self.pongs += 1


async def test_an_ack_wait_ends_when_the_friend_only_pings() -> None:
    friend = _Pinger()
    kind, _ = await asyncio.wait_for(fm._await_ack(friend, b"\x01" * 16), 2)  # type: ignore[arg-type]
    assert kind is None and friend.pongs == fs.PONGS_PER_WAIT


class _Chatter:
    """A friend this house dialled that answers a wait with frames of its
    choosing. Behaves like Session.recv with ``accept``: a kind outside it
    is refused unread."""

    def __init__(self, kind: fs.Kind) -> None:
        self.kind = kind
        self.reads = 0
        self.accepts: list = []

    async def recv(self, *, timeout: float = 0, accept=None) -> tuple[fs.Kind, bytes]:
        self.accepts.append(accept)
        self.reads += 1
        if accept is not None and self.kind not in accept:
            raise fs.SessionRefused(f"{self.kind.name} isn't expected here")
        return self.kind, b"\x02" * 16

    async def send(self, kind: fs.Kind, body: bytes = b"") -> None:
        pass


async def test_an_ack_wait_reads_only_small_fixed_frames() -> None:
    """Round 7, R7-FH-2: the dialling side parses a friend's frames in the
    core, so the wait accepts only the fixed-size answers; a message, a
    list batch or any large frame closes it at once."""
    assert fm.ACK_WAIT_ACCEPTS == frozenset({fs.Kind.MESSAGE_ACK, fs.Kind.MESSAGE_NACK, fs.Kind.PING,
                                             fs.Kind.PONG, fs.Kind.BYE})
    friend = _Chatter(fs.Kind.MESSAGE)
    kind, _ = await asyncio.wait_for(fm._await_ack(friend, b"\x01" * 16), 2)  # type: ignore[arg-type]
    assert kind is None and friend.reads == 1
    assert friend.accepts == [fm.ACK_WAIT_ACCEPTS]


async def test_an_ack_wait_ends_when_the_friend_only_sends_ignored_frames() -> None:
    """Unsolicited pongs (or acks for other mail) are counted: the wait
    ends after a fixed number instead of lasting as long as they come."""
    friend = _Chatter(fs.Kind.PONG)
    kind, _ = await asyncio.wait_for(fm._await_ack(friend, b"\x01" * 16), 2)  # type: ignore[arg-type]
    assert kind is None and friend.reads == fm.IGNORED_FRAMES_PER_WAIT + 1


async def test_the_im_back_flush_has_a_deadline(monkeypatch) -> None:
    """A friend that says "I'm back" and then never acks can't hold its
    flush (and an event task) forever: it runs under the retry pass's
    deadline."""
    from domovoi.friend_houses import service

    never = asyncio.Event()
    started: list[bytes] = []

    async def stuck_flush(house_key: bytes) -> int:
        started.append(house_key)
        await never.wait()
        return 0

    spawned: list = []
    monkeypatch.setattr(fm, "flush", stuck_flush)
    monkeypatch.setattr(fm, "FLUSH_DEADLINE_SEC", 0.05)
    monkeypatch.setattr(service, "_event", lambda coro, name: spawned.append((name, coro)))
    service.handle_event({"event": "im_back", "house": "ab" * 32})
    flushes = [c for n, c in spawned if n == "friend-houses-flush"]
    for n, c in spawned:
        if n != "friend-houses-flush":
            c.close()
    assert len(flushes) == 1
    await asyncio.wait_for(flushes[0], 2)       # ends by itself, at the deadline
    assert started == [b"\xab" * 32]
