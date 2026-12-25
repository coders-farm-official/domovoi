"""Muted or cancelled audio stays out of the other room of a call.

A command said during a drop-in is buffered for a turn, not relayed. Once the
device cancels or mutes it, frames it had already queued can still arrive, and
must not fall through to the relay. No database: fake sockets, as in
test_wake_claims.
"""

from __future__ import annotations

from typing import Any

import pytest

from domovoi import streaming
from domovoi.tests.test_wake_claims import (  # noqa: F401  (turns: fixture)
    TURNS,
    VOICE,
    _app,
    _picked_phone,
    _session,
    _settle,
    turns,
)

LATE = b"\x00\x20\x00\xe0" * 240  # the command's last frame, 30 ms
WINDOW = streaming.CANCELLED_TAIL_BYTES // len(VOICE)  # frames dropped


def _paired() -> tuple[Any, Any, Any]:
    app = _app()
    mine, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    mine.dropin_peer, peer.dropin_peer = peer, mine
    return app, mine, peer


async def _command(mine: Any) -> None:
    """A command said in the call, two frames of it heard."""
    await mine._on_control(TURNS["claim"])
    await mine._on_control(TURNS["owner_utterance_start"])
    await mine._on_audio(VOICE)
    await mine._on_audio(VOICE)
    assert mine.utterance_active and mine.dropin_peer.ws.bytes == []


CANCELS = {
    "claim_and_utt_muted": TURNS["capture_cancel"],
    "call_reason": TURNS["capture_cancel_call"],
    "utt_only_muted": {"type": "capture_cancel", "utt": 1, "reason": "muted"},
    "noisy_capture": {"type": "noisy_capture"},
}


@pytest.mark.parametrize("cancel", CANCELS.values(), ids=list(CANCELS))
async def test_late_frames_of_a_cancelled_command_are_not_relayed(turns, monkeypatch, cancel) -> None:
    async def apology(self) -> None:
        pass

    monkeypatch.setattr(streaming.StreamSession, "_respond_noisy_capture", apology)
    _, mine, peer = _paired()
    await _command(mine)
    await mine._on_control(cancel)
    assert not mine.utterance_active
    for _ in range(WINDOW):
        await mine._on_audio(LATE)
    assert peer.ws.bytes == [] and mine.audio_buf == bytearray()
    # Past the window this is the call's audio again.
    await mine._on_audio(VOICE)
    await _settle(mine)
    assert peer.ws.bytes == [VOICE] and turns == []


@pytest.mark.parametrize("cancel", [
    {"type": "capture_cancel", "reason": "muted"},
    {"type": "capture_cancel", "claim": 1, "reason": "muted"},
], ids=["reason_only", "claim_only"])
async def test_a_mute_before_any_capture_drops_what_was_still_on_the_way(turns, cancel) -> None:
    _, mine, peer = _paired()
    await mine._on_control(cancel)
    await mine._on_audio(LATE)
    assert peer.ws.bytes == []


async def test_a_mute_after_the_server_ended_the_command(turns) -> None:
    _, mine, peer = _paired()
    await _command(mine)
    mine._commit_early(None, tier="t", hold_ms=0, silence_ms=300)
    await mine._on_control(TURNS["capture_cancel"])
    await mine._on_audio(LATE)
    await _settle(mine)
    assert peer.ws.bytes == []


async def test_a_cancelled_duplicate_capture(turns) -> None:
    app, mine, peer = _paired()
    owner = _session(app, "k_tab", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await mine._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 4})
    assert mine._dup_capture
    await mine._on_control({"type": "capture_cancel", "utt": 4, "reason": "muted"})
    await mine._on_audio(LATE)
    assert peer.ws.bytes == []


@pytest.mark.parametrize("how", ["quiet_end_muted", "quiet_end_call", "cancel_after_quiet_end"])
async def test_late_frames_of_a_muted_quiet_stream(monkeypatch, how) -> None:
    app, _, phone, _, _ = await _picked_phone(monkeypatch)
    peer = _session(app, "k_hall", "hall")
    phone.dropin_peer = peer
    if how == "cancel_after_quiet_end":
        await phone._on_control(TURNS["quiet_end"])
        await phone._on_control({"type": "capture_cancel", "claim": 3, "reason": "muted"})
    else:
        await phone._on_control({**TURNS["quiet_end"], "reason": how.rsplit("_", 1)[1]})
    assert phone.quiet_stream is None
    await phone._on_audio(LATE)
    assert peer.ws.bytes == []


async def test_a_call_and_a_command_that_is_not_cancelled_are_as_before(turns) -> None:
    _, mine, peer = _paired()
    await mine._on_audio(VOICE)
    assert peer.ws.bytes == [VOICE]
    await _command_after_audio(mine)
    await mine._on_control({"type": "utterance_end", "utt": 1})
    await mine._on_audio(VOICE)
    await _settle(mine)
    assert peer.ws.bytes == [VOICE, VOICE]
    assert [pcm for _, pcm, _ in turns] == [VOICE]


async def _command_after_audio(mine: Any) -> None:
    await mine._on_control(TURNS["claim"])
    await mine._on_control(TURNS["owner_utterance_start"])
    await mine._on_audio(VOICE)


async def test_a_new_command_ends_the_window_and_the_peer_is_never_held(turns) -> None:
    _, mine, peer = _paired()
    await mine._on_control({"type": "capture_cancel", "reason": "muted"})
    # One device's cancel holds nothing of the other's.
    await peer._on_audio(VOICE)
    assert mine.ws.bytes == [VOICE]
    await mine._on_control(TURNS["claim"])
    await mine._on_control(TURNS["owner_utterance_start"])
    await mine._on_control({"type": "utterance_end", "utt": 1})
    await mine._on_audio(VOICE)
    await _settle(mine)
    assert peer.ws.bytes == [VOICE]
