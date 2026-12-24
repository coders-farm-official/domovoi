"""A drop-in whose turn is cancelled by a new wake word, a phone that drops as
it answers, and a second satellite speaking beside a call (the AM-1 to AM-4
findings of the batch 3 review)."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from domovoi import calls, calls_store, dropin_common, kids_room, streaming
from domovoi.config import settings
from domovoi.models import Response
from domovoi.tests.test_dropin import FakeWS, make_app
from domovoi.tests.test_dropin_races import (
    _Gate,
    _fake_log,
    _kids,
    _nothing_opened,
    _room,
    _types,
)


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setattr(settings, "dropin_silence_timeout_sec", 0.0, raising=False)
    monkeypatch.setattr(settings, "dropin_accept_mode", "auto", raising=False)
    monkeypatch.setattr(settings, "dropin_ring_timeout_sec", 0.3, raising=False)

    async def no_ask_first(*_a, **_kw):
        return False

    monkeypatch.setattr(calls_store, "asks_first_now", no_ask_first)


def _said(sess) -> list[str]:
    lines: list[str] = []

    async def say(line, **_kw):
        lines.append(line)
        return True

    sess.say_call_line = say
    return lines


def _restored(monkeypatch) -> list[str]:
    """Which rooms had their music brought back."""
    rooms: list[str] = []

    async def restore(self, target):
        rooms.append(target.room_id)

    monkeypatch.setattr(streaming.StreamSession, "_restore_music_for", restore)
    return rooms


def _prompted(monkeypatch, gate: _Gate | None = None, *, fails: bool = False) -> list[str]:
    """``ring_target_for_dropin`` without a database: notes the ask, then
    waits at ``gate`` as the prompt's synthesis would."""
    asked: list[str] = []

    async def ring(initiator_room, target, *, caller=None, voice_from=None, prompt=None,
                   caller_label=None):
        dropin_common.note_ask(target.ws.app, target.room_id, initiator_room,
                               caller=caller, voice_from=voice_from)
        if gate is not None:
            await gate()
        if fails:
            raise RuntimeError("no voice")
        asked.append(target.room_id)
        return True

    monkeypatch.setattr(streaming, "ring_target_for_dropin", ring)
    return asked


async def _until(check, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "never happened"
        await asyncio.sleep(0.02)


async def _cancel(task) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def _yes_to_the_child(app, child) -> Response:
    ask = dropin_common.note_ask(app, "kitchen", "nursery", caller=child, voice_from="nursery")
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    return Response(text="Okay.", matched_handler="dropin", dropin_action="accept",
                    dropin_room="nursery", dropin_ask_id=ask)


# ─── A wake word while a question is being put ───────────────────────────


async def test_a_wake_word_during_the_second_question_does_not_cut_it_off(monkeypatch):
    app = make_app()
    child, kitchen = _room(app, "nursery"), _room(app, "kitchen")
    restored, gate = _restored(monkeypatch), _Gate()
    asked = _prompted(monkeypatch, gate)
    heard = _said(kitchen)
    turn = asyncio.create_task(kitchen._handle_dropin_action(_yes_to_the_child(app, child)))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(turn)
    gate.go.set()
    await _until(lambda: heard)
    assert asked == ["nursery"]
    assert heard == ["The nursery didn't answer."]
    assert "kitchen" in restored and "nursery" in restored
    _nothing_opened(app, child, kitchen)


async def test_a_second_question_that_cannot_be_put_is_told_and_cleaned_up(monkeypatch):
    app = make_app()
    child, kitchen = _room(app, "nursery"), _room(app, "kitchen")
    restored = _restored(monkeypatch)
    _prompted(monkeypatch, fails=True)
    heard = _said(kitchen)
    # As its own turn: the line waits for that turn to finish.
    await asyncio.create_task(kitchen._handle_dropin_action(_yes_to_the_child(app, child)))
    await _until(lambda: heard)
    assert heard == ["The call didn't connect."]
    assert "kitchen" in restored and "nursery" in restored
    assert dropin_common.ask_for(app, "nursery")["outcome"] == dropin_common.ASK_EXPIRED


async def test_a_ring_first_ask_outlives_its_turn_and_brings_the_music_back(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    monkeypatch.setattr(settings, "dropin_accept_mode", "ring", raising=False)
    restored, gate = _restored(monkeypatch), _Gate()
    asked = _prompted(monkeypatch, gate)
    heard = _said(a)
    turn = asyncio.create_task(a._handle_dropin_action(Response(
        text="Asking the kitchen.", matched_handler="dropin", dropin_action="request",
        dropin_room="kitchen")))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(turn)
    gate.go.set()
    await _until(lambda: "office" in restored)
    assert asked == ["kitchen"] and heard == ["The kitchen didn't answer."]
    assert "kitchen" in restored
    _nothing_opened(app, a, b)


async def test_a_line_waits_for_a_room_that_is_listening(monkeypatch):
    app = make_app()
    a = _room(app, "office")
    tries: list[str] = []

    async def say(line):
        tries.append(line)
        return len(tries) > 2

    a.say_call_line = say
    await a._say_after_turn("The call didn't connect.", None)
    assert len(tries) == 3


@pytest.mark.parametrize("kids", [True, False])
async def test_a_yes_cut_off_before_pairing_tells_the_caller(monkeypatch, kids):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    rows = _fake_log(monkeypatch)
    restored = _restored(monkeypatch)
    heard = _said(a)
    gate = _Gate()

    async def slow_check(*_a, **_kw):
        await gate()

    monkeypatch.setattr(kids_room, "pairing_refusal", slow_check)
    ask = dropin_common.note_ask(app, "kitchen", "office", caller=a)
    dropin_common.settle_ask(app, "kitchen", ask, dropin_common.ASK_ACCEPTED)
    turn = asyncio.create_task(b._handle_dropin_action(Response(
        text="Okay.", matched_handler="dropin", dropin_action="accept", dropin_room="office",
        dropin_ask_id=ask)))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(turn)
    await _until(lambda: heard)
    assert heard == ["The call didn't connect."]
    assert "office" in restored
    assert list(rows.values()) == ["failed"]
    _nothing_opened(app, a, b)


# ─── The log row of a call that never opened ─────────────────────────────


async def test_a_cancel_before_pairing_finishes_the_row(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    rows = _fake_log(monkeypatch)
    gate = _Gate()

    async def slow_check(*_a, **_kw):
        await gate()

    monkeypatch.setattr(kids_room, "pairing_refusal", slow_check)
    opening = asyncio.create_task(a._begin_dropin(b))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(opening)
    await _until(lambda: list(rows.values()) == ["failed"])
    _nothing_opened(app, a, b)


@pytest.mark.parametrize("how", ["timeout", "cancel", "raises_after_commit"])
async def test_a_row_written_after_the_call_was_given_up_on_is_finished(monkeypatch, how):
    from domovoi.db import repositories

    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    rows = _fake_log(monkeypatch)
    _kids(monkeypatch)
    gate = _Gate()
    if how == "raises_after_commit":
        @asynccontextmanager
        async def scope():
            yield None
            if rows and list(rows.values()) == [None]:
                raise OSError("connection lost after the commit")

        monkeypatch.setattr(streaming, "session_scope", scope)
    else:
        real = repositories.DropInCallsRepository.start

        async def late(self, *args, **kw):
            await gate()
            return await real(self, *args, **kw)

        monkeypatch.setattr(repositories.DropInCallsRepository, "start", late)
    if how == "timeout":
        monkeypatch.setattr(kids_room, "PAIRING_CHECK_TIMEOUT_SEC", 0.05)
    opening = asyncio.create_task(a._begin_dropin(b))
    if how == "cancel":
        await asyncio.wait_for(gate.reached.wait(), 5)
        await _cancel(opening)
    else:
        assert await asyncio.wait_for(opening, 5) == dropin_common.LOG_UNAVAILABLE
    gate.go.set()
    await _until(lambda: list(rows.values()) == ["failed"])
    _nothing_opened(app, a, b)


# ─── Once paired, a call opens and ends whole ────────────────────────────


async def test_a_cancel_while_the_call_opens_does_not_leave_it_half_open(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    gate = _Gate()
    send = a.ws.send_text

    async def slow(payload):
        await send(payload)
        await gate()

    a.ws.send_text = slow
    opening = asyncio.create_task(a._begin_dropin(b))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(opening)
    gate.go.set()
    await _until(lambda: b.ws.sent_bytes and "dropin_start" in _types(b))
    assert a.dropin_peer is b and a.dropin_call_id == b.dropin_call_id == 1
    await a._end_dropin(ended_by="office")


async def test_a_cancel_while_the_call_ends_still_tells_both_ends(monkeypatch):
    app = make_app()
    a, b = _room(app, "office"), _room(app, "kitchen")
    rows = _fake_log(monkeypatch)
    _kids(monkeypatch)
    restored = _restored(monkeypatch)
    await a._begin_dropin(b)
    gate = _Gate()
    send = a.ws.send_bytes

    async def slow(data):
        await send(data)
        await gate()

    a.ws.send_bytes = slow  # the end chime
    ending = asyncio.create_task(a._end_dropin(ended_by="office"))
    await asyncio.wait_for(gate.reached.wait(), 5)
    await _cancel(ending)
    gate.go.set()
    await _until(lambda: rows[1] == "ended" and len(restored) >= 2)
    assert _types(a)[-1] == _types(b)[-1] == "dropin_end"


# ─── Another satellite of a room on a call ───────────────────────────────


def _two_in_the_kitchen(monkeypatch):
    app = make_app()
    app.state.active_satellites = {}
    holder = _room(app, "kitchen")
    other = _room(app, "kitchen", "kitchen2", speaker=False)
    far = _room(app, "office")
    app.state.active_satellites = {"kitchen": holder, "kitchen2": other, "office": far}
    _fake_log(monkeypatch)
    _kids(monkeypatch)
    return app, holder, other, far


async def test_a_neighbours_reply_is_not_carried_to_the_call(monkeypatch):
    app, holder, other, far = _two_in_the_kitchen(monkeypatch)
    await holder._begin_dropin(far)
    frame = b"\x00\x40" * 320

    async def relayed() -> bool:
        before = len(far.ws.sent_bytes)
        await holder._on_audio(frame)
        return len(far.ws.sent_bytes) > before

    assert await relayed()
    await other._send_pcm(b"\x00\x00" * 16_000)
    other._note_audio_sent(32_000, 16_000)
    assert not await relayed()
    # A barge-in empties that speaker: the microphone comes back.
    other._playout_until = other._sending_audio_at = time.monotonic() - 5
    assert await relayed()
    await holder._end_dropin(ended_by="kitchen")


async def test_a_neighbours_answer_keeps_off_the_room_playout(monkeypatch):
    app, holder, other, far = _two_in_the_kitchen(monkeypatch)
    monkeypatch.setattr(streaming.room_sound, "synced_speakers", lambda *_a: ["kitchen2"])
    monkeypatch.setattr(streaming.room_devices, "registry",
                        lambda _app: SimpleNamespace(speakers=lambda _r: [holder, other],
                                                     satellites={}))
    assert other._reply_via_room()
    await holder._begin_dropin(far)
    assert not other._reply_via_room()
    await holder._end_dropin(ended_by="kitchen")


# ─── The answering phone drops while the call is checked ─────────────────


class _PhoneWS(FakeWS):
    def __init__(self, app):
        super().__init__(app)
        self.incoming: asyncio.Queue = asyncio.Queue()

    async def receive(self):
        return await self.incoming.get()

    async def close(self, *_a, **_kw):
        pass


@pytest.mark.parametrize("drops", [True, False])
async def test_a_phone_that_dropped_opens_no_microphone(monkeypatch, drops):
    app = make_app()
    room = _room(app, "kitchen")
    _fake_log(monkeypatch)
    gate = _Gate()

    async def slow_check(*_a, **_kw):
        await gate()

    monkeypatch.setattr(kids_room, "pairing_refusal", slow_check)
    loop = asyncio.get_running_loop()
    call = SimpleNamespace(room_id="kitchen", audio=loop.create_future(), log_id=1, leg=None,
                           outcome="answered")
    ws = _PhoneWS(app)
    leg = calls.CallAudioSession(ws, phone_id="phone-dads", call=call)
    running = asyncio.create_task(leg.run())
    peer = await asyncio.wait_for(asyncio.shield(call.audio), 5)
    gone = peer._gave_up

    async def bridge():
        await room._begin_dropin(peer, rooms=((room, "kitchen"),),
                                 still_wanted=lambda: not gone())
        if room.dropin_peer is peer:
            peer.bridged.set()
        else:
            peer.give_up()

    opening = asyncio.create_task(bridge())
    await asyncio.wait_for(gate.reached.wait(), 5)
    # Audio sent before the call is open is dropped, and hides nothing.
    ws.incoming.put_nowait({"type": "websocket.receive", "bytes": b"\x00" * 640})
    if drops:
        ws.incoming.put_nowait({"type": "websocket.disconnect"})
    await _until(lambda: ws.incoming.empty())
    await asyncio.sleep(0.05)
    gate.go.set()
    await asyncio.wait_for(opening, 5)
    if drops:
        _nothing_opened(app, room)
        await asyncio.wait_for(running, 5)
    else:
        assert room.dropin_peer is peer
        ws.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(running, 5)
        assert room.dropin_peer is None


async def test_a_hang_up_before_the_second_question_is_put_asks_nobody(monkeypatch):
    app = make_app()
    child, kitchen = _room(app, "nursery"), _room(app, "kitchen")
    _restored(monkeypatch)
    asked = _prompted(monkeypatch)
    mark = dropin_common.hang_up_counts(app, "kitchen", "nursery")
    dropin_common.note_hang_up(app, "kitchen")
    await kitchen._ask_the_child_again(child, "kitchen", None, mark)
    assert asked == [] and dropin_common.ask_for(app, "nursery") is None


@pytest.mark.parametrize("text", ["[]", "5", "null", "{", "[" * 100_000],
                         ids=["list", "number", "null", "broken", "deep"])
async def test_a_text_frame_that_is_not_an_object_is_ignored(monkeypatch, text):
    from domovoi import phone_dropin

    assert phone_dropin._control({"text": text}) == {}
