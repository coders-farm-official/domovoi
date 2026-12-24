"""A call never loses a timer, an alarm or a reminder: the room waits a
little for the call to end, then the line is said over it, and time spent in
a call never counts towards the busy-room cap."""

from __future__ import annotations

import asyncio

import pytest

from domovoi import kids_room, streaming
from domovoi import timer_delivery as td
from domovoi.config import settings
from domovoi.streaming import StreamSession
from domovoi.tests.test_announce_block import _TTS, _wav
from domovoi.tests.test_dropin import FakeWS, make_app
from domovoi.tests.test_timer_delivery import T0, House, Ledger, due
from domovoi.timer_delivery import AnnounceInterrupted, AnnounceNotStarted

# ─── The coordinator ─────────────────────────────────────────────────────


@pytest.mark.parametrize("message", [None, "take your pills"], ids=["timer", "reminder"])
async def test_a_call_longer_than_the_cap_is_spoken_over_after_the_wait(message) -> None:
    h = House("garage", "kitchen")
    h.room("garage").busy("in_call", True, T0 + 10_000)
    await h.fire(due(1, "garage", message=message))
    await h.advance(44.0, step=1.0)
    assert h.room("garage").heard == []
    # A room not on the call heard it at once.
    assert len(h.room("kitchen").heard) == 1

    await h.advance(2.0)
    await h.idle()
    [(at, line)] = h.room("garage").heard
    assert T0 + td.CALL_WAIT_SEC <= at <= T0 + td.CALL_WAIT_SEC + 1
    assert h.room("garage").kwargs[-1]["over_call"] is True
    assert h.outcome(-1, "garage") == ("spoken", "forced_over:in_call")
    if message:
        assert "take your pills" in line


@pytest.mark.parametrize("ends", [3.0, 30.0])
async def test_a_call_that_ends_during_the_wait_is_waited_out(ends) -> None:
    h = House("garage")
    h.room("garage").busy("in_call", True, T0 + ends)
    await h.fire(due(1))
    await h.advance(ends - 0.5)
    assert h.room("garage").heard == []
    await h.advance(1.0)
    await h.idle()
    [(at, _line)] = h.room("garage").heard
    assert at >= T0 + ends
    assert "over_call" not in h.room("garage").kwargs[-1]
    assert h.outcome(-1, "garage") == ("spoken", None)


async def test_several_rooms_on_calls_each_hear_it() -> None:
    h = House("garage", "kitchen", "office")
    for room in ("garage", "kitchen"):
        h.room(room).busy("in_call", True, T0 + 10_000)
    await h.fire(due(1))
    await h.advance(1.0)
    assert len(h.room("office").heard) == 1
    await h.advance(400.0, step=1.0)
    await h.idle()
    for room in ("garage", "kitchen"):
        assert len(h.room(room).heard) == 1
        assert h.outcome(-1, room) == ("spoken", "forced_over:in_call")


@pytest.mark.parametrize("reason", ["responding", "capturing"])
async def test_something_else_in_the_way_during_a_long_call_is_interrupted(reason) -> None:
    h = House("garage")
    room = h.room("garage")
    room.busy("in_call", True, T0 + 10_000)
    room.busy(reason, True, T0 + 10_000)
    await h.fire(due(1))
    await h.advance(td.CALL_WAIT_SEC + settings.timer_announce_max_wait_sec - 1, step=1.0)
    assert room.heard == []
    await h.advance(2.0)
    await h.idle()
    assert len(room.heard) == 1
    assert h.outcome(-1, "garage") == ("spoken", "forced_over:in_call")


async def test_the_cap_starts_again_when_a_call_ends() -> None:
    """A call ends at 40 s and the room is then busy past 300 s from when
    the fire was queued: the time on the call does not count."""
    h = House("garage")
    room = h.room("garage")
    room.busy("in_call", True, T0 + 40.0)
    room.busy("playing", True, T0 + 320.0)
    await h.fire(due(1))
    await h.advance(330.0, step=1.0)
    await h.idle()
    assert h.outcome(-1, "garage")[0] == "spoken"


async def test_fires_queued_behind_a_long_call_are_all_spoken() -> None:
    h = House("garage")
    room = h.room("garage")
    room.busy("in_call", True, T0 + 400.0)
    await h.fire(due(1, label="eggs"), due(2, label="tea"),
                 due(3, message="call mom"))
    await h.advance(60.0, step=1.0)
    await h.idle()
    assert len(room.heard) == 3
    for fire in (-1, -2, -3):
        assert h.outcome(fire, "garage") == ("spoken", "forced_over:in_call")


async def test_a_call_that_refuses_the_over_call_line_gets_it_after() -> None:
    """The call ends while the line is being said over it."""
    h = House("garage")
    room = h.room("garage")
    room.busy("in_call", True, T0 + 60.0)
    room.fail_next(AnnounceNotStarted("call ended", reason="in_call"))
    await h.fire(due(1))
    await h.advance(70.0, step=1.0)
    await h.idle()
    assert len(room.heard) == 1
    assert h.outcome(-1, "garage")[0] == "spoken"


# ─── Real sessions ───────────────────────────────────────────────────────


class _Ws(FakeWS):
    def __init__(self, app):
        super().__init__(app)
        self.binary: list[bytes] = []
        self.on_bytes = None

    async def send_bytes(self, b):
        self.binary.append(b)
        if self.on_bytes is not None:
            await self.on_bytes(len(self.binary))


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_relay_gate_dbfs", -120.0, raising=False)
    monkeypatch.setattr(settings, "announce_chime_enabled", False, raising=False)


    class _Long(_TTS):
        async def synthesize(self, text, *, engine=None, voice=None):
            return _wav(b"\x07\x00" * 6400)     # 0.4 s

    async def voice(_name):
        return (None, None)

    async def no_refusal(*_a, **_kw):
        return None   # the kids'-room read before pairing (test_kids_room.py)

    monkeypatch.setattr(kids_room, "pairing_refusal", no_refusal)
    monkeypatch.setattr(streaming, "get_tts_client", lambda: _Long())
    monkeypatch.setattr(streaming, "resolve_voice", voice)


def _room(app, room_id, satellite_id=None, *, speaker=True) -> StreamSession:
    sess = StreamSession(_Ws(app), room_id)
    sess.satellite_id = satellite_id or room_id
    sess.token_authenticated = True
    sess._connected_at = 0.0
    if speaker:
        app.state.active_sessions[room_id] = sess
    app.state.satellite_full_duplex[sess.satellite_id] = True
    return sess


def _types(sess) -> list[str]:
    return [t.split('"type": "')[1].split('"')[0] for t in sess.ws.sent_text]


_MIC = b"\x55\x10" * 320


async def _talk(sess, other) -> bool:
    """One mic frame from ``sess``: did ``other`` receive it?"""
    before = len(other.ws.binary)
    await sess._on_audio(_MIC)
    return len(other.ws.binary) > before


def _bytes_of(sess, value: bytes) -> int:
    return sum(len(b) for b in sess.ws.binary if b[:2] == value)


async def test_the_satellite_on_the_call_says_it_on_the_call_path(quiet) -> None:
    app = make_app()
    mine, far = _room(app, "office"), _room(app, "kitchen")
    await mine._begin_dropin(far)
    frames = len(_types(mine))
    assert await _talk(mine, far) and await _talk(far, mine)
    with pytest.raises(AnnounceNotStarted):
        await mine.announce("Reminder: take your pills", defer_to_capture=True, kind="alarm")

    during: list[bool] = []

    async def mid(_n):
        if not during and mine.ws.binary[-1][:2] == b"\x07\x00":
            during.append(True)
            during.append(await _talk(mine, far))   # not relayed
            during.append(await _talk(far, mine))   # nor the far end's

    mine.ws.on_bytes = mid
    heard_far = _bytes_of(far, b"\x07\x00")
    await mine.announce(
        "Reminder: take your pills", defer_to_capture=True, kind="alarm", over_call=True,
    )
    mine.ws.on_bytes = None
    assert during == [True, False, False]
    assert _bytes_of(mine, b"\x07\x00") == 12800
    assert _bytes_of(far, b"\x07\x00") == heard_far
    # No response frames on the call path, and the call carries on after.
    assert len(_types(mine)) == frames
    await asyncio.sleep(streaming.CALL_ALARM_TAIL_SEC + 0.05)
    assert await _talk(mine, far) and await _talk(far, mine)
    await mine._end_dropin(ended_by="office")


async def test_a_second_satellites_call_does_not_carry_the_alarm(quiet) -> None:
    app = make_app()
    speaker = _room(app, "office", "desk_pi")
    second = _room(app, "office", "second_pi", speaker=False)
    far = _room(app, "kitchen")
    await second._begin_dropin(far)

    relayed: list[bool] = []

    async def mid(n):
        if n == 1:
            relayed.append(await _talk(second, far))

    speaker.ws.on_bytes = mid
    await speaker.announce("Your timer is done.", defer_to_capture=True,
                           kind="alarm", over_call=True)
    assert relayed == [False]
    assert "response_start" in _types(speaker) and "response_end" in _types(speaker)
    # Unmuted shortly after the line has played out.
    assert second._call_mic_muted_until <= (
        speaker._playout_until + streaming.CALL_ALARM_TAIL_SEC + 0.1
    )
    await asyncio.sleep(max(0.0, second._call_mic_muted_until - streaming.time.monotonic()) + 0.05)
    assert await _talk(second, far)
    await second._end_dropin(ended_by="office")


async def test_a_call_ending_mid_line_leaves_it_to_be_said_again(quiet) -> None:
    app = make_app()
    mine, far = _room(app, "office"), _room(app, "kitchen")
    await mine._begin_dropin(far)

    async def hang_up(n):
        if mine.ws.binary[-1][:2] == b"\x07\x00" and mine.dropin_peer is not None:
            await far._end_dropin(ended_by="kitchen")

    mine.ws.on_bytes = hang_up
    with pytest.raises(AnnounceNotStarted) as exc:
        await mine.announce("Your timer is done.", defer_to_capture=True,
                            kind="alarm", over_call=True)
    assert exc.value.reason == "in_call"
    assert mine._call_alarm_until <= streaming.time.monotonic()
    mine.ws.on_bytes = None
    mine._playout_until = 0.0
    await mine.announce("Your timer is done.", defer_to_capture=True, kind="alarm")
    assert "response_start" in _types(mine)


async def test_a_wake_word_cuts_the_line_said_over_a_call(quiet) -> None:
    app = make_app()
    mine, far = _room(app, "office"), _room(app, "kitchen")
    await mine._begin_dropin(far)

    async def wake(n):
        if mine.ws.binary[-1][:2] == b"\x07\x00":
            mine._cut_announcement()

    mine.ws.on_bytes = wake
    with pytest.raises(AnnounceInterrupted):
        await mine.announce("Your timer is done.", defer_to_capture=True,
                            kind="alarm", over_call=True)
    mine.ws.on_bytes = None
    await mine._end_dropin(ended_by="office")


async def test_a_delivery_reaches_a_room_whose_call_never_ends(quiet, monkeypatch) -> None:
    monkeypatch.setattr(td, "CALL_WAIT_SEC", 0.2)
    monkeypatch.setattr(settings, "timer_announce_max_wait_sec", 0.3)
    app = make_app()
    mine, far = _room(app, "office"), _room(app, "kitchen")
    await mine._begin_dropin(far)
    ledger = Ledger(wall=td.utcnow)
    delivery = td.TimerDelivery(app, lambda: ledger, poll_sec=0.02)
    delivery.set_accepting()
    ledger.due.append(due(1, "office", message="take your pills"))
    await delivery.tick()
    async with asyncio.timeout(10):
        while delivery._tasks:
            await asyncio.sleep(0.02)
    for room in ("office", "kitchen"):
        row = ledger.row(-1, room)
        assert (row["outcome"], row["detail"]) == ("spoken", "forced_over:in_call")
    assert mine.dropin_peer is far
    await mine._end_dropin(ended_by="office")
