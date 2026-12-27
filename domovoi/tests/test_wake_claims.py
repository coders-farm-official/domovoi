"""Rooms with several satellites, slice 3: one turn per wake word
(domovoi/wake_claims.py and its frames in domovoi/streaming.py; contract in
docs/uml/satellite-protocol.md, "One turn per wake word").

The satellite ids here never equal their rooms' (like test_rooms_registry),
so a place that mixes a device up with its room shows up.
"""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from domovoi import room_devices, satellite_abilities as sa, streaming, wake_claims
from domovoi.room_playout.service import RoomPlayout
from domovoi.satellite_abilities import Abilities
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db

REPO = Path(__file__).resolve().parents[2]
FIXTURES = json.loads((REPO / "docs" / "uml" / "satellite-fixtures.json").read_text(encoding="utf-8"))
TURNS = FIXTURES["room_turns"]
FRAME = 480  # 30 ms at 16 kHz
#: A frame loud enough for the call's noise gate.
VOICE = b"\x00\x10\x00\xf0" * (FRAME // 2)
CLAIMING = Abilities(declared=True, names=frozenset({"wake_claim", "capture_control", "speech_pause", "room_audio"}))


# ─── synthetic audio (spike 0a's harness, in small) ───────────────────────


def _level(x: np.ndarray, dbfs: float) -> np.ndarray:
    rms = float(np.sqrt(np.mean(x ** 2))) or 1.0
    return x * (10 ** (dbfs / 20) * 32768 / rms)


def _frames(x: np.ndarray) -> list[bytes]:
    pcm = np.clip(np.round(x), -32768, 32767).astype("<i2")
    return [pcm[i:i + FRAME].tobytes() for i in range(0, len(pcm) - FRAME + 1, FRAME)]


def _scene(rng: np.random.Generator, *, cmd_db: float, bg_db: float, gain_db: float,
           seconds: float = 1.6) -> tuple[float, list[bytes]]:
    """One device's view: its background (pink-ish noise) and the command
    (a voiced burst) on top, all lifted by the device's own gain (AGC, mic
    gain). Returns (its pre-wake floor, the command's frames)."""
    n = int(seconds * 16_000)
    bg = _level(np.cumsum(rng.standard_normal(n)) * 0.02 + rng.standard_normal(n), bg_db)
    t = np.arange(n) / 16_000
    voiced = np.sin(2 * np.pi * 180 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) ** 2
    cmd = _level(voiced, cmd_db)
    g = 10 ** (gain_db / 20)
    floor = wake_claims.percentile(
        [streaming.pcm_dbfs(f) for f in _frames(bg * g)], 50) or -120.0
    return floor, _frames((bg + cmd) * g)


# ─── fakes ─────────────────────────────────────────────────────────────────


class _Dev:
    """What the arbiter touches of a session."""

    def __init__(self, sid: str, room: str) -> None:
        self.satellite_id, self.room_id = sid, room
        self.sent: list[dict] = []
        self._response_task: asyncio.Task | None = None
        self.quiet_stream = None
        self.owner_claim = None
        self.cuts = 0
        self.moved = 0
        self.playing = False

    async def _safe_send_text(self, frame: dict) -> None:
        self.sent.append(frame)

    def _cut_announcement(self) -> None:
        self.cuts += 1

    def room_speech_playing(self) -> bool:
        return self.playing

    def mic_moved(self) -> None:
        self.moved += 1


def _house(*devs: tuple[str, str]) -> tuple[Any, wake_claims.Arbiter, dict[str, _Dev]]:
    app = SimpleNamespace(state=SimpleNamespace())
    reg = room_devices.registry(app)
    out = {}
    for sid, room in devs:
        d = _Dev(sid, room)
        reg.register(d)
        out[sid] = d
    cut: list[str] = []
    arb = wake_claims.Arbiter(reg, cut_room_speech=cut.append)
    arb.cut_log = cut  # type: ignore[attr-defined]
    return app, arb, out


def _claim(n: int, floor: float | None = -50.0, **kw: Any) -> dict:
    return {"type": "wake_claim", "claim": n, "word": "hey_jarvis", "score": 0.9,
            "floor_dbfs": floor, **kw}


# ─── arbitration ───────────────────────────────────────────────────────────


async def test_the_first_claim_owns_the_turn_at_once_and_later_ones_are_quiet() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"), ("k_tab", "kitchen"))
    # Answered at once, with no window and no wait: the event loop never got a
    # turn while the claim was decided (no clock, so a busy runner can't fail it).
    turned: list[bool] = []
    asyncio.get_running_loop().call_soon(turned.append, True)
    grant = await arb.on_claim(d["k_sat"], _claim(1))
    assert not turned
    assert grant == {"type": "wake_grant", "claim": 1, "turn": "t1", "role": "owner"}
    assert d["k_sat"].sent == [grant]
    assert (await arb.on_claim(d["k_phone"], _claim(4)))["stream_ms"] == wake_claims.STREAM_MS
    assert d["k_phone"].quiet_stream is not None
    # Past the join window: stand down, stream nothing.
    arb.turns[0].started -= wake_claims.JOIN_WINDOW_SEC + 0.1
    late = await arb.on_claim(d["k_tab"], _claim(9))
    assert late["role"] == "quiet" and late["stream_ms"] == 0
    assert d["k_tab"].quiet_stream is None


async def test_a_single_satellite_room_keeps_the_direct_path() -> None:
    _, arb, d = _house(("den_sat", "den"), ("k_sat", "kitchen"), ("k_phone", "kitchen"))
    assert arb.claim_flag("den") is False and arb.claim_flag("kitchen") is True
    # An unclaimed capture in a lone room: no turn, nothing to wait on.
    assert await arb.on_capture_start(d["den_sat"], {"trigger": "wake_word", "utt": 1}) is True
    assert arb.turns == []
    await arb.on_owner_audio(d["den_sat"], b"\0" * 960)
    assert await arb.on_owner_end(d["den_sat"]) is None


async def test_linked_rooms_are_one_group() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("l_sat", "living"), ("o_sat", "office"))
    assert arb.claim_flag("kitchen") is False
    arb.set_links([("kitchen", "living")])
    assert arb.claim_flag("kitchen") and arb.claim_flag("living") and not arb.claim_flag("office")
    assert (await arb.on_claim(d["l_sat"], _claim(1)))["role"] == "owner"
    assert (await arb.on_claim(d["k_sat"], _claim(1)))["role"] == "quiet"
    # An unlinked room runs its own turn at the same moment.
    assert (await arb.on_claim(d["o_sat"], _claim(1)))["role"] == "owner"
    assert len(arb.turns) == 2


async def test_the_best_mic_is_picked_by_level_over_its_own_floor() -> None:
    """Spike 0a's best-mic question: near and far satellites, background
    talk, and each device's own gain (+-10 dB). The relative score picks the
    near one where the raw level is fooled by gain."""
    rng = np.random.default_rng(7)
    right_rel = right_raw = runs = 0
    for snr in (10, 5, 0):
        for delta in (6, 10):
            for _ in range(4):
                gains = rng.uniform(-10, 10, 2)
                near = _scene(rng, cmd_db=-30, bg_db=-30 - snr, gain_db=gains[0])
                far = _scene(rng, cmd_db=-30 - delta, bg_db=-30 - snr + rng.uniform(0, 3),
                             gain_db=gains[1])
                lv = [[streaming.pcm_dbfs(f) for f in fr] for _, fr in (near, far)]
                rel = [wake_claims.mic_score(fl, lvl) for (fl, _), lvl in zip((near, far), lv)]
                raw = [wake_claims.percentile(lvl[:50], 90) for lvl in lv]
                right_rel += rel[0] > rel[1]
                right_raw += raw[0] > raw[1]
                runs += 1
    assert right_rel >= 0.9 * runs
    assert right_rel > right_raw


async def _stream(arb: wake_claims.Arbiter, dev: _Dev, frames: list[bytes], *, owner: bool) -> None:
    for f in frames:
        if owner:
            await arb.on_owner_audio(dev, f)
        else:
            await arb.on_quiet_audio(dev, f)


async def test_a_quiet_stream_that_hears_best_is_kept_and_the_others_dropped_unread() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"), ("k_tab", "kitchen"))
    rng = np.random.default_rng(3)
    far_floor, far = _scene(rng, cmd_db=-40, bg_db=-38, gain_db=0)
    near_floor, near = _scene(rng, cmd_db=-25, bg_db=-40, gain_db=0)
    mid_floor, mid = _scene(rng, cmd_db=-34, bg_db=-40, gain_db=0)
    await arb.on_claim(d["k_sat"], _claim(1, far_floor))
    d["k_sat"].owner_claim = 1
    await arb.on_claim(d["k_phone"], _claim(2, near_floor))
    await arb.on_claim(d["k_tab"], _claim(3, mid_floor))
    await _stream(arb, d["k_sat"], far[:30], owner=True)
    await _stream(arb, d["k_tab"], mid[:40], owner=False)
    tab = d["k_tab"].quiet_stream
    await _stream(arb, d["k_phone"], near[:50], owner=False)   # 1.5 s: the pick
    t = arb.turns[0]
    assert t.winner == "k_phone"
    assert d["k_phone"].sent[-1] == {"type": "capture_keep", "claim": 2, "turn": "t1"}
    assert d["k_tab"].sent[-1] == {"type": "end_capture", "claim": 3}
    assert d["k_sat"].moved == 1   # the owner's early copies are of the wrong audio
    # The dropped stream was cleared at the pick, and nothing more is kept.
    assert len(tab.pcm) == 0 and tab.levels == [] and tab.dropped
    await _stream(arb, d["k_tab"], mid[40:45], owner=False)
    assert len(tab.pcm) == 0
    # The kept one goes on to the end of the command.
    await _stream(arb, d["k_phone"], near[50:53], owner=False)
    handover = await arb.on_owner_end(d["k_sat"])
    assert handover is not None and handover.satellite_id == "k_phone"
    arb.on_quiet_end(d["k_phone"], {"claim": 2, "frames": 53, "reason": "vad_silence_after_speech"})
    assert await handover.pcm(timeout=1) == b"".join(near[:53])


async def test_the_owner_keeps_the_turn_on_a_tie_or_with_nothing_to_compare() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"))
    await arb.on_claim(d["k_sat"], _claim(1, None))  # no floor: not comparable
    assert (await arb.on_claim(d["k_phone"], _claim(2)))["stream_ms"] == 0
    assert await arb.on_owner_end(d["k_sat"]) is None


async def test_an_older_device_s_duplicate_capture_is_dropped() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_old", "kitchen"))
    await arb.on_claim(d["k_sat"], _claim(1))
    assert await arb.on_capture_start(d["k_sat"], {"trigger": "wake_word", "claim": 1}) is True
    assert await arb.on_capture_start(d["k_old"], {"trigger": "wake_word", "utt": 5}) is False
    # An older device that wakes first owns the turn; claims after it stand down.
    _, arb, d = _house(("k_sat", "kitchen"), ("k_old", "kitchen"))
    assert await arb.on_capture_start(d["k_old"], {"trigger": "wake_word", "utt": 5}) is True
    assert (await arb.on_claim(d["k_sat"], _claim(1)))["stream_ms"] == 0


async def test_a_claim_during_the_answer_is_a_barge_in_from_any_satellite() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"))
    await arb.on_claim(d["k_sat"], _claim(1))
    await arb.on_owner_end(d["k_sat"])
    reply = asyncio.create_task(asyncio.sleep(30))
    d["k_sat"]._response_task = reply
    d["k_sat"].playing = True
    grant = await arb.on_claim(d["k_phone"], _claim(7, barge_in=True))
    assert grant["role"] == "owner" and grant["turn"] == "t2"
    await asyncio.sleep(0)
    assert reply.cancelled()
    assert arb.cut_log == ["kitchen"]            # the synced answer stops on every speaker
    assert d["k_sat"].cuts == 1 and d["k_phone"].cuts == 1


async def test_an_older_device_s_barge_in_stops_the_room_s_answer() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_old", "kitchen"))
    await arb.on_claim(d["k_sat"], _claim(1))
    await arb.on_owner_end(d["k_sat"])
    reply = asyncio.create_task(asyncio.sleep(30))
    d["k_sat"]._response_task = reply
    await arb.on_barge_in(d["k_old"])
    await asyncio.sleep(0)
    assert reply.cancelled() and arb.cut_log == ["kitchen"]


# ─── the session: frames end to end ───────────────────────────────────────


class _WS:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.sent: list[dict] = []
        self.bytes: list[bytes] = []
        self.client = SimpleNamespace(host="192.168.1.41")
        self.headers: dict[str, str] = {}

    async def send_text(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.bytes.append(data)

    async def close(self, code: int = 1000) -> None:
        pass


def _app() -> Any:
    state = SimpleNamespace(satellite_config={}, active_sessions={}, satellite_voice={})
    return SimpleNamespace(state=state)


def _session(app: Any, sid: str, room: str, abilities: Abilities = CLAIMING) -> StreamSession:
    s = StreamSession(_WS(app), sid)  # type: ignore[arg-type]
    s.room_id = room
    s.abilities = abilities
    s._capture_control = abilities.allows("capture_control")
    room_devices.registry(app).register(s)
    return s


@pytest.fixture
def turns(monkeypatch):
    """Every turn the sessions start, with the audio it was given."""
    seen: list[tuple[str, bytes, dict]] = []

    async def fake_turn(self, pcm, **kw):
        seen.append((self.satellite_id, pcm, kw))

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", fake_turn)
    monkeypatch.setattr(streaming.settings, "speculative_stt_enabled", False, raising=False)
    return seen


async def _settle(sess: StreamSession) -> None:
    if sess._response_task is not None:
        await sess._response_task


async def test_session_quiet_stream_wins_and_is_the_one_transcribed(turns) -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    await phone._on_control(TURNS["claim_late"])
    assert owner.ws.sent[-1] == {**TURNS["grant_owner"]}
    assert phone.ws.sent[-1] == {**TURNS["grant_quiet"]}
    await owner._on_control(TURNS["owner_utterance_start"])
    rng = np.random.default_rng(5)
    _, far = _scene(rng, cmd_db=-42, bg_db=-40, gain_db=0)
    _, near = _scene(rng, cmd_db=-24, bg_db=-40, gain_db=0)
    # The claims carried -52 / -47.5; the scenes' floors are about -40.
    owner.owner_claim = 7
    wake_claims_turn = wake_claims.arbiter(app).turns[0]
    wake_claims_turn.streams["k_sat"].floor_dbfs = -40.0
    wake_claims_turn.streams["k_phone"].floor_dbfs = -40.0
    for f in far[:20]:
        await owner._on_audio(f)
    for f in near[:50]:
        await phone._on_audio(f)
    assert phone.ws.sent[-1] == TURNS["capture_keep"]
    assert phone.audio_buf == bytearray()          # never the session's own buffer
    for f in far[20:30]:
        await owner._on_audio(f)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await phone._on_control(TURNS["quiet_end"])
    await _settle(owner)
    [(who, pcm, kw)] = turns
    assert who == "k_sat"                          # the owner answers ...
    assert pcm == b"".join(near[:50])              # ... from the phone's stream
    assert kw["mic_satellite_id"] == "k_phone"
    assert kw["reuse"] is None


async def test_session_owner_wins_and_the_quiet_stream_is_dropped(turns) -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    rng = np.random.default_rng(6)
    _, near = _scene(rng, cmd_db=-24, bg_db=-40, gain_db=0)
    _, far = _scene(rng, cmd_db=-42, bg_db=-40, gain_db=0)
    for f in far[:30]:
        await phone._on_audio(f)
    for f in near[:50]:
        await owner._on_audio(f)
    # The only other microphone goes on as the standby (a mute may need it).
    assert phone.ws.sent[-1] == TURNS["capture_keep"]
    stream = phone.quiet_stream
    for f in far[30:40]:
        await phone._on_audio(f)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    for _ in range(3):
        await asyncio.sleep(0)
    # Never muted: the standby is stopped, its audio dropped unread.
    assert len(stream.pcm) == 0 and phone.quiet_stream is None
    assert phone.ws.sent[-1] == TURNS["end_capture_quiet"]
    [(who, pcm, kw)] = turns
    assert who == "k_sat" and pcm == b"".join(near[:50])
    assert "mic_satellite_id" not in kw


async def test_session_an_older_device_s_duplicate_is_never_heard(turns) -> None:
    app = _app()
    owner = _session(app, "k_sat", "kitchen")
    old = _session(app, "k_old", "kitchen",
                   Abilities(declared=True, names=frozenset({"capture_control", "speech_pause"})))
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await old._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 9})
    assert old.ws.sent[-1] == {"type": "end_capture", "utt": 9}
    await old._on_audio(b"\1\0" * FRAME)
    assert old.audio_buf == bytearray()
    await old._on_control({"type": "utterance_end", "utt": 9})
    assert old.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]
    assert old._response_task is None and turns == []
    # A claim from a device that never declared the ability is ignored.
    await old._on_control(TURNS["claim"])
    assert old.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]


async def test_session_a_claim_answered_quiet_after_failing_open_leaves_later_turns_heard(turns) -> None:
    """A live house, 2026-12-04: a device failed open on its claim (no grant
    in 150 ms), captured as owner, then heard `quiet`. The core had filed a
    quiet stream for it, which never got a `quiet_end` (the device never
    streamed quietly), and every later frame of that device's audio went to
    it: seven turns in a row transcribed nothing and ended in silence."""
    app = _app()
    owner, dining = _session(app, "k_sat", "kitchen"), _session(app, "k_dining", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    # The second device's claim is answered quiet, but too late: it has
    # already failed open and captures as owner of claim 3.
    await dining._on_control(TURNS["claim_late"])
    assert dining.ws.sent[-1] == TURNS["grant_quiet"]
    await dining._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 3, "utt": 4})
    assert dining.quiet_stream is None             # its capture is not a quiet stream
    await dining._on_audio(b"\1\0" * FRAME)
    await dining._on_control({"type": "utterance_end", "utt": 4})
    assert dining.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]
    await owner._on_audio(b"\2\0" * FRAME)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    assert [who for who, _, _ in turns] == ["k_sat"]
    # Normal turns after it: each is the device's own and is heard.
    for n, utt in ((4, 5), (5, 6)):
        await dining._on_control({**TURNS["claim"], "claim": n})
        assert dining.ws.sent[-1]["role"] == "owner"
        await dining._on_control({**TURNS["owner_utterance_start"], "claim": n, "utt": utt})
        speech = [bytes([utt, 9]) * FRAME for _ in range(5)]
        for f in speech:
            await dining._on_audio(f)
        await dining._on_control({"type": "utterance_end", "utt": utt})
        await _settle(dining)
        who, pcm, _ = turns[-1]
        assert who == "k_dining" and pcm == b"".join(speech)
    assert len(turns) == 3


async def test_a_finished_turn_lets_go_of_a_quiet_stream_that_never_ended() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"))
    await arb.on_claim(d["k_sat"], _claim(1))
    await arb.on_claim(d["k_phone"], _claim(2))
    stream = d["k_phone"].quiet_stream
    assert stream is not None
    await arb.on_owner_end(d["k_sat"])
    assert arb.turn_of("kitchen") is None          # done: pruned ...
    assert d["k_phone"].quiet_stream is None       # ... and its quiet stream let go
    assert stream.done.is_set()
    # Audio from a device whose stream's turn is gone is its own again.
    d["k_phone"].quiet_stream = stream
    assert await arb.on_quiet_audio(d["k_phone"], b"\0" * 960) is False
    assert d["k_phone"].quiet_stream is None


async def test_a_quiet_grant_before_the_capture_began_leaves_the_next_wake_heard(turns) -> None:
    """The late `quiet` came after the fail-open but before the device's
    capture began: it sends nothing at all for that claim (no
    utterance_start, no audio, no quiet_end). Its next wake is its own."""
    app = _app()
    owner, dining = _session(app, "k_sat", "kitchen"), _session(app, "k_dining", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await dining._on_control(TURNS["claim_late"])
    assert dining.quiet_stream is not None
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    await dining._on_control({**TURNS["claim"], "claim": 4})
    assert dining.ws.sent[-1]["role"] == "owner"
    assert dining.quiet_stream is None
    await dining._on_control({**TURNS["owner_utterance_start"], "claim": 4, "utt": 5})
    speech = [bytes([5, 9]) * FRAME for _ in range(4)]
    for f in speech:
        await dining._on_audio(f)
    await dining._on_control({"type": "utterance_end", "utt": 5})
    await _settle(dining)
    who, pcm, _ = turns[-1]
    assert who == "k_dining" and pcm == b"".join(speech)


async def test_a_device_racing_its_own_open_turn_owns_the_new_one() -> None:
    """A device that wakes again while its own turn still captures is never
    answered `quiet` (no quiet stream is filed for it): `quiet` is only for
    another device's turn. A stale session of the same device doesn't count
    either: it isn't live, so its turn is pruned."""
    app, arb, d = _house(("dining_sat", "dining"), ("k_sat", "kitchen"))
    first = await arb.on_claim(d["dining_sat"], _claim(5))
    assert first["role"] == "owner"
    again = await arb.on_claim(d["dining_sat"], _claim(6))
    assert again["role"] == "owner" and again["turn"] != first["turn"]
    assert d["dining_sat"].quiet_stream is None
    # A reconnect: the new session replaces the old one, whose turn is open.
    fresh = _Dev("dining_sat", "dining")
    room_devices.registry(app).register(fresh)
    grant = await arb.on_claim(fresh, _claim(1))
    assert grant["role"] == "owner" and fresh.quiet_stream is None


class _Sink:
    def __init__(self) -> None:
        self.controls: list[dict] = []

    def send_audio(self, frame: bytes) -> None:
        pass

    def send_control(self, msg: dict) -> None:
        self.controls.append(msg)


async def test_answers_in_a_shared_room_play_on_every_speaker() -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    reg = room_devices.registry(app)
    app.state.room_playout = pl = RoomPlayout(reg, run_tasks=False)
    sinks = {sid: _Sink() for sid in ("k_sat", "k_phone")}
    for sid, sink in sinks.items():
        pl.attach(sid, sink)
    await owner._safe_send_text({"type": "response_start", "text": "Hi.", "audio_sample_rate": 22050})
    assert owner.ws.sent[-1]["room_audio"] is True
    await owner._send_pcm(b"\1\0" * 2205)
    assert owner.ws.bytes == []                         # nothing down the socket
    assert pl.streamers["kitchen"]._speech              # it is on the room's timeline
    assert owner.room_speech_playing()
    await owner._safe_send_text({"type": "response_end", "interrupted": False})
    assert owner.ws.sent[-1]["play_end_us"] == int(owner._room_play_end_us) > 0
    # A barge-in from the other satellite stops it on every speaker.
    await phone._on_control({"type": "barge_in"})
    assert pl.streamers["kitchen"]._speech == []
    assert all(any(c.get("type") == "flush" for c in s.controls) for s in sinks.values())


async def test_a_single_satellite_room_answers_on_its_own_socket() -> None:
    app = _app()
    lone = _session(app, "den_sat", "den")
    app.state.room_playout = pl = RoomPlayout(room_devices.registry(app), run_tasks=False)
    pl.attach("den_sat", _Sink())
    await lone._safe_send_text({"type": "response_start", "text": "Hi.", "audio_sample_rate": 22050})
    assert "room_audio" not in lone.ws.sent[-1]
    await lone._send_pcm(b"\1\0" * 10)
    assert lone.ws.bytes == [b"\1\0" * 10]
    await lone._safe_send_text({"type": "response_end", "interrupted": False})
    assert "play_end_us" not in lone.ws.sent[-1]


# ─── fixtures and the ready ───────────────────────────────────────────────


def test_the_ability_is_declared_only_and_listed_in_ready() -> None:
    assert "wake_claim" in sa.DECLARED_ONLY and "wake_claim" not in sa.ASSUMED_WITHOUT_SUPPORTS
    assert FIXTURES["frame_gates"]["wake_grant"] == ["wake_claim"]
    assert FIXTURES["frame_gates"]["capture_keep"] == ["wake_claim"]
    s = StreamSession(_WS(_app()), "k_sat")  # type: ignore[arg-type]
    s.token_authenticated = True
    s.abilities = sa.from_hello({"supports": ["wake_claim"]})
    assert TURNS["ready_features_adds"] in s._ready_features()
    s.abilities = sa.from_hello({})   # a Pi from before: never told to claim
    assert "wake_claim" not in s._ready_features()


async def test_ready_room_says_when_to_claim() -> None:
    app = _app()
    a = _session(app, "k_sat", "kitchen")
    a._room_row = {"room_id": "kitchen", "name": "Kitchen", "satellites": 1}
    assert (await a._room_info())["claim"] is False
    a.knows_rooms = True
    b = _session(app, "k_phone", "kitchen")
    b._room_row = {"room_id": "kitchen", "name": "Kitchen", "satellites": 2}
    assert await b._room_info() == TURNS["ready_room"]
    await b.push_claim_flags()      # the first device is told to claim now
    assert a.ws.sent[-1] == {"type": "room", "room": {**TURNS["ready_room"]}}


def test_the_fixture_constants_are_the_core_s() -> None:
    c = TURNS["constants"]
    assert c["stream_ms"] == wake_claims.STREAM_MS
    assert c["join_window_ms"] == wake_claims.JOIN_WINDOW_SEC * 1000
    assert c["score_window_ms"] == wake_claims.SCORE_FRAMES * wake_claims.FRAME_MS
    assert c["min_scored_ms"] == wake_claims.MIN_SCORED_FRAMES * wake_claims.FRAME_MS
    assert c["level_percentile"] == wake_claims.LEVEL_PERCENTILE
    assert not math.isnan(wake_claims.mic_score(-50.0, [-30.0] * 20))


# ─── the history row names both devices ───────────────────────────────────


@requires_db
async def test_the_turn_row_names_the_owner_and_the_mic() -> None:
    from sqlalchemy import text

    from domovoi import turn_history
    from domovoi.db.session import session_scope

    from datetime import datetime, timezone

    row = await turn_history._open_row(
        room_id="kitchen", session_id=None, user_text="what time is it", trigger="wake_word",
        audio_ms=900, at=datetime.now(timezone.utc),
        satellite_id="k_sat", mic_satellite_id="k_phone",
    )
    assert row is not None
    async with session_scope() as s:
        got = (await s.execute(text(
            "SELECT satellite_id, mic_satellite_id FROM conversation_log WHERE id = :i"), {"i": row})).one()
        await s.execute(text("DELETE FROM conversation_log WHERE id = :i"), {"i": row})
    assert tuple(got) == ("k_sat", "k_phone")


async def test_session_a_quiet_stream_with_no_quiet_end_is_let_go_after_its_turn(turns) -> None:
    """A device that failed open, heard `quiet` before its capture and sent
    nothing (a released Pi): its quiet stream must not take the audio of a
    call that starts after the turn."""
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    await phone._on_control(TURNS["claim_late"])
    assert phone.quiet_stream is not None
    await owner._on_control(TURNS["owner_utterance_start"])
    await owner._on_audio(b"\2\0" * FRAME)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    peer = _session(app, "k_hall", "hall")
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    peer.ws.send_bytes = send_bytes
    phone.dropin_peer = peer
    await phone._on_audio(VOICE)
    assert phone.quiet_stream is None
    assert heard == [VOICE]


async def test_session_a_duplicate_capture_with_no_utterance_end_does_not_mute_a_call(turns) -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await phone._on_control(TURNS["claim_late"])
    await phone._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 3, "utt": 4})
    peer = _session(app, "k_hall", "hall")
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    peer.ws.send_bytes = send_bytes
    phone.dropin_peer = peer
    # Still streaming: a duplicate is never relayed.
    await phone._on_audio(VOICE)
    assert heard == [] and phone.audio_buf == bytearray()
    # It stopped without `utterance_end`; audio long after is the call's.
    phone._last_audio_at -= 3600
    await phone._on_audio(VOICE)
    assert heard == [VOICE] and phone.audio_buf == bytearray()
    assert not phone.utterance_active and not phone._dup_capture


async def test_a_picked_stream_that_never_ends_does_not_hold_its_turn() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"))
    rng = np.random.default_rng(7)
    await arb.on_claim(d["k_sat"], {"claim": 1, "floor_dbfs": -40.0})
    await arb.on_claim(d["k_phone"], {"claim": 2, "floor_dbfs": -40.0})
    _, near = _scene(rng, cmd_db=-24, bg_db=-40, gain_db=0)
    _, far = _scene(rng, cmd_db=-42, bg_db=-40, gain_db=0)
    for f in near[:30]:
        await arb.on_quiet_audio(d["k_phone"], f)
    for f in far[:50]:
        await arb.on_owner_audio(d["k_sat"], f)
    handover = await arb.on_owner_end(d["k_sat"])
    assert handover is not None
    await handover.pcm(timeout=0.01)
    # Timed out: the turn is over, and the device's next audio is its own.
    assert await arb.on_quiet_audio(d["k_phone"], near[30]) is False
    assert d["k_phone"].quiet_stream is None and arb.turn_of("kitchen") is None


# ─── every way a capture ends frees the turn ──────────────────────────────


async def _shared_turn(app: Any) -> tuple[StreamSession, StreamSession]:
    """The kitchen satellite owns a capturing turn; the phone streams quietly,
    before the pick."""
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    for _ in range(20):
        await owner._on_audio(VOICE)
        await phone._on_audio(VOICE)
    assert phone.quiet_stream is not None
    return owner, phone


async def _commit(owner: StreamSession) -> None:
    owner._commit_early(None, tier="t", hold_ms=0, silence_ms=300)


async def _noisy(owner: StreamSession) -> None:
    await owner._on_control({"type": "noisy_capture"})


async def _cancelled_by_call(owner: StreamSession) -> None:
    await owner._on_control(TURNS["capture_cancel_call"])


async def _quiet_in_a_call(owner: StreamSession) -> None:
    await owner._drop_followup_capture(1, why="test")


async def _alarm(owner: StreamSession) -> None:
    await owner.make_way_for_alarm()


async def _followup(owner: StreamSession) -> None:
    await owner._on_control({"type": "utterance_start", "trigger": "followup", "utt": 2})


async def _disconnect(owner: StreamSession) -> None:
    wake_claims.arbiter(owner.ws.app).forget(owner)


async def _claims_again(owner: StreamSession) -> None:
    await owner._on_control({**TURNS["claim"], "claim": 8})


async def _stale(owner: StreamSession) -> None:
    arb = wake_claims.arbiter(owner.ws.app)
    arb.turns[0].started -= wake_claims.STALE_CAPTURE_SEC + 1
    assert arb.turn_of("garage") is None


@pytest.mark.parametrize("end", [
    _commit, _noisy, _cancelled_by_call, _quiet_in_a_call, _alarm, _followup, _disconnect,
    _claims_again, _stale,
])
async def test_session_however_the_owner_s_capture_ends_the_quiet_mic_is_stopped(turns, end, monkeypatch) -> None:
    async def nothing(*a: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(StreamSession, "_respond_noisy_capture", nothing)
    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", nothing)
    app = _app()
    owner, phone = await _shared_turn(app)
    owner.abilities = Abilities(declared=True, names=CLAIMING.names | {"announce_after_session_end"})
    await end(owner)
    await _settle(owner)
    for _ in range(3):
        await asyncio.sleep(0)
    assert phone.quiet_stream is None
    assert TURNS["end_capture_quiet"] in phone.ws.sent
    for _ in range(80):
        await phone._on_audio(VOICE)
    assert not [f for f in phone.ws.sent if f["type"] == "capture_keep"]
    assert phone.audio_buf == bytearray()
    assert not [t for t in wake_claims.arbiter(app).turns
                if t.capturing and t.started and t.id == "t1"]


@pytest.mark.parametrize("end", [_commit, _cancelled_by_call])
async def test_session_another_device_can_wake_once_the_capture_is_over(turns, end, monkeypatch) -> None:
    async def nothing(*a: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", nothing)
    app = _app()
    owner, phone = await _shared_turn(app)
    await end(owner)
    await _settle(owner)
    await phone._on_control({**TURNS["claim_late"], "claim": 4})
    assert phone.ws.sent[-1]["role"] == "owner"


async def test_session_a_cancel_before_the_capture_frees_the_turn_and_no_one_else_s(turns, monkeypatch) -> None:
    async def nothing(*a: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", nothing)
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    arb = wake_claims.arbiter(app)
    # Another device, or another claim, cancels nothing.
    await phone._on_control({"type": "capture_cancel", "claim": 7})
    await owner._on_control({"type": "capture_cancel", "claim": 6})
    assert arb.turns[0].capturing
    await owner._on_control({"type": "capture_cancel", "claim": 7, "reason": "muted"})
    assert arb.turn_of("kitchen") is None and turns == []


async def test_session_a_revoked_claim_is_no_capture_even_after_the_owner_is_done(turns) -> None:
    app = _app()
    owner, dining = _session(app, "k_sat", "kitchen"), _session(app, "k_dining", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await dining._on_control(TURNS["claim_late"])
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    await dining._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 3, "utt": 4})
    assert dining.ws.sent[-1] == {"type": "end_capture", "utt": 4}
    await dining._on_audio(VOICE)
    await dining._on_control({"type": "utterance_end", "utt": 4})
    assert dining.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]
    assert [who for who, _, _ in turns] == ["k_sat"]


@pytest.mark.parametrize("started", [False, True])
async def test_session_a_cancelled_handover_lets_its_stream_go(started) -> None:
    app = _app()
    owner, phone = await _shared_turn(app)
    arb = wake_claims.arbiter(app)
    t = arb.turns[0]
    t.winner = "k_phone"
    handover = await arb.on_owner_end(owner)
    owner._response_task = asyncio.create_task(owner._process_utterance(b"", handover=handover))
    owner._response_task.add_done_callback(lambda _t: handover.close())
    if started:
        await asyncio.sleep(0.01)
    owner._response_task.cancel()
    await asyncio.gather(owner._response_task, return_exceptions=True)
    for _ in range(3):
        await asyncio.sleep(0)
    assert phone.quiet_stream is None and TURNS["end_capture_quiet"] in phone.ws.sent
    assert arb.turn_of("kitchen") is None


async def test_session_a_linked_room_s_audio_is_not_kept_under_the_owner_s_opt_in(monkeypatch) -> None:
    from domovoi import command_captures

    seen: dict[str, Any] = {}

    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        seen.update(kw)

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", turn)
    app = _app()
    wake_claims.arbiter(app).set_links([("kitchen", "hall")])
    owner, hall = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await hall._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    arb = wake_claims.arbiter(app)
    arb.turns[0].winner = "k_hall"
    await hall._on_audio(VOICE)
    await hall._on_control(TURNS["quiet_end"])
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    assert seen["audio_room_id"] == "hall" and seen["mic_satellite_id"] == "k_hall"

    kept: list[str] = []

    async def keep(room_id: str, pcm: bytes, sidecar: dict) -> None:
        kept.append(room_id)

    monkeypatch.setattr(command_captures, "keep", keep)
    monkeypatch.setattr(command_captures, "eligible", lambda *a, **kw: True)
    monkeypatch.setattr(command_captures, "build_sidecar", lambda **kw: {})
    timings = SimpleNamespace(row_document=dict)
    args: dict[str, Any] = dict(trigger="wake_word", meta={"in_call": False}, transcript="hi",
                                response=SimpleNamespace(), timings=timings, interrupted=False)
    assert owner._keep_capture(VOICE, audio_room_id="hall", **args) is None
    await owner._keep_capture(VOICE, audio_room_id="kitchen", **args)
    assert kept == ["kitchen"]


async def test_session_a_duplicate_capture_can_be_cancelled(turns) -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await phone._on_control(TURNS["claim_late"])
    await phone._on_control({"type": "utterance_start", "trigger": "wake_word", "claim": 3, "utt": 4})
    await phone._on_control({"type": "capture_cancel", "claim": 3, "utt": 4})
    assert not phone._dup_capture and not phone.utterance_active
    assert wake_claims.arbiter(app).turns[0].capturing   # the owner's is untouched


async def test_a_stream_that_ended_before_the_pick_is_cleared_at_it() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"))
    await arb.on_claim(d["k_sat"], {"claim": 1, "floor_dbfs": -40.0})
    await arb.on_claim(d["k_phone"], {"claim": 2, "floor_dbfs": -40.0})
    for _ in range(5):
        await arb.on_quiet_audio(d["k_phone"], VOICE)
    stream = d["k_phone"].quiet_stream
    arb.on_quiet_end(d["k_phone"], {"claim": 2})
    await arb.on_owner_end(d["k_sat"])
    assert len(stream.pcm) == 0 and stream.levels == []
    assert not [f for f in d["k_phone"].sent if f["type"] in ("capture_keep", "end_capture")]


async def test_session_a_picked_stream_that_was_muted_is_not_used(monkeypatch) -> None:
    seen: list[tuple[bytes, dict]] = []

    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        seen.append((pcm, kw))

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", turn)
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    wake_claims.arbiter(app).turns[0].winner = "k_phone"
    await owner._on_audio(VOICE)
    await phone._on_audio(VOICE)
    await phone._on_control({**TURNS["quiet_end"], "reason": "muted"})
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(pcm, kw)] = seen
    assert pcm == VOICE and "mic_satellite_id" not in kw
    assert kw["audio_room_id"] == "kitchen"


async def test_session_a_call_that_opens_mid_capture_can_cancel_it(turns, monkeypatch) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    await owner._on_control(TURNS["claim"])
    await owner._on_control(TURNS["owner_utterance_start"])
    await owner._on_audio(VOICE)
    # What `_begin_dropin` does to a capture already open.
    owner.dropin_peer = peer
    owner._utterance_in_call = True
    await owner._on_control(TURNS["capture_cancel_call"])
    assert not owner.utterance_active and owner.audio_buf == bytearray()
    assert not any(t.capturing for t in wake_claims.arbiter(app).turns)
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    peer.ws.send_bytes = send_bytes
    # What it had queued behind the cancel is not the call's.
    for _ in range(streaming.CANCELLED_TAIL_BYTES // len(VOICE)):
        await owner._on_audio(VOICE)
    assert heard == []
    await owner._on_audio(VOICE)
    await _settle(owner)
    assert heard == [VOICE] and turns == []


# ─── mute means mute, for every device of the turn ────────────────────────


async def _picked_phone(monkeypatch) -> tuple[Any, StreamSession, StreamSession, list, list]:
    seen: list[tuple[bytes, dict]] = []
    false_wakes: list[str | None] = []

    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        seen.append((pcm, kw))

    async def false_wake(self: StreamSession, trigger: str | None, *, audio_bytes: int) -> None:
        false_wakes.append(trigger)

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", turn)
    monkeypatch.setattr(StreamSession, "_end_false_wake", false_wake)
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    wake_claims.arbiter(app).turns[0].winner = "k_phone"
    await owner._on_audio(VOICE)
    await phone._on_audio(VOICE)
    return app, owner, phone, seen, false_wakes


async def test_session_muted_pick_and_a_silent_owner_is_a_false_wake(monkeypatch) -> None:
    _, owner, phone, seen, false_wakes = await _picked_phone(monkeypatch)
    await phone._on_control({**TURNS["quiet_end"], "reason": "muted"})
    await owner._on_control({"type": "utterance_end", "utt": 1,
                             "exit_reason": "no_speech_after_wake"})
    await _settle(owner)
    assert seen == [] and false_wakes == ["wake_word"]


async def test_session_a_mute_after_the_stream_ended_still_discards_it(monkeypatch) -> None:
    _, owner, phone, seen, _ = await _picked_phone(monkeypatch)
    await phone._on_control(TURNS["quiet_end"])
    await phone._on_control({"type": "capture_cancel", "claim": 3, "reason": "muted"})
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(pcm, kw)] = seen
    assert pcm == VOICE and "mic_satellite_id" not in kw


async def test_session_a_mute_reaches_only_its_own_stream(monkeypatch) -> None:
    app, owner, phone, seen, _ = await _picked_phone(monkeypatch)
    other = _session(app, "k_tab", "kitchen")
    await other._on_control({"type": "capture_cancel", "claim": 3, "reason": "muted"})
    await phone._on_control({"type": "capture_cancel", "claim": 99, "reason": "muted"})
    await phone._on_control(TURNS["quiet_end"])
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(_, kw)] = seen
    assert kw["mic_satellite_id"] == "k_phone"


async def test_session_a_stream_cut_off_by_a_disconnect_is_not_used(monkeypatch) -> None:
    app, owner, phone, seen, _ = await _picked_phone(monkeypatch)
    wake_claims.arbiter(app).forget(phone)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(pcm, kw)] = seen
    assert pcm == VOICE and "mic_satellite_id" not in kw


async def test_session_a_finished_stream_survives_a_reconnect(monkeypatch) -> None:
    app, owner, phone, seen, _ = await _picked_phone(monkeypatch)
    await phone._on_control(TURNS["quiet_end"])
    wake_claims.arbiter(app).forget(phone)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(_, kw)] = seen
    assert kw["mic_satellite_id"] == "k_phone"


async def test_session_a_wake_given_up_brings_back_what_it_paused(turns, monkeypatch) -> None:
    resumed: list[str] = []

    async def resume(self: StreamSession, trigger: str | None) -> None:
        resumed.append(self.satellite_id)

    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", resume)
    app = _app()
    sat = _session(app, "k_sat", "kitchen")
    await sat._on_control({"type": "capture_cancel", "reason": "muted"})
    assert resumed == ["k_sat"]
    await sat._on_control(TURNS["owner_utterance_start"])
    await sat._on_control({"type": "capture_cancel", "reason": "muted"})
    assert resumed == ["k_sat"] and sat.utterance_active


@pytest.mark.parametrize("how", ["call", "muted_after_a_reconnect"])
async def test_session_a_quiet_device_s_call_or_late_mute_discards_its_stream(monkeypatch, how) -> None:
    app, owner, phone, seen, _ = await _picked_phone(monkeypatch)
    if how == "call":
        await phone._on_control({**TURNS["quiet_end"], "reason": "call"})
    else:
        await phone._on_control(TURNS["quiet_end"])
        again = _session(app, "k_phone", "kitchen")
        await again._on_control({"type": "capture_cancel", "claim": 3, "reason": "muted"})
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    [(pcm, kw)] = seen
    assert pcm == VOICE and "mic_satellite_id" not in kw


# ─── a call pairs a room: nothing said before it goes into it ─────────────


def _call(owner: StreamSession, peer: StreamSession) -> list[dict]:
    """What `_begin_dropin` does to the two legs as it pairs them."""
    owner.dropin_peer, peer.dropin_peer = peer, owner
    stops = owner._drop_for_call()
    owner._call_opening = False          # its `dropin_start` went out
    return stops


@pytest.mark.parametrize("abilities", [
    CLAIMING,
    Abilities(declared=True, names=frozenset({"capture_control"})),   # claims nothing
    Abilities(declared=True, names=frozenset()),                       # takes no end_capture
])
async def test_session_a_call_drops_the_command_being_said(turns, abilities) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen", abilities), _session(app, "k_hall", "hall")
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await owner._on_audio(VOICE)
    stops = _call(owner, peer)
    assert stops == ([{"type": "end_capture", "utt": 1}] if "capture_control" in abilities.names else [])
    await owner._on_audio(VOICE)                    # the rest of the sentence
    assert peer.ws.bytes == [] and owner.audio_buf == bytearray()
    await owner._on_control({"type": "utterance_end", "utt": 1})
    assert owner.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]
    await _settle(owner)
    assert turns == []
    # A command said in the call is a turn like any other.
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 2})
    await owner._on_audio(VOICE)
    await owner._on_control({"type": "utterance_end", "utt": 2})
    await _settle(owner)
    assert [who for who, _, _ in turns] == ["k_sat"]


@pytest.mark.parametrize("why", ["claimed_before", "still_opening"])
async def test_session_a_wake_from_before_the_call_is_no_command_in_it(turns, why) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    if why == "claimed_before":
        await owner._on_control(TURNS["claim"])          # the chime is playing
        _call(owner, peer)
        start = TURNS["owner_utterance_start"]
    else:
        _call(owner, peer)
        owner._dropin_awaiting_ready = True              # finishing its reply
        start = {"type": "utterance_start", "trigger": "wake_word", "utt": 1}
    await owner._on_control(start)
    await owner._on_audio(VOICE)
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    assert peer.ws.bytes == []
    if why == "claimed_before":
        assert turns == []
    else:
        # No claim to tell it by: heard, but only "hang up" would be acted on.
        assert owner._hang_up_only


async def test_session_a_call_stops_a_leg_s_quiet_stream(turns) -> None:
    app = _app()
    owner, phone = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    peer = _session(app, "k_hall", "hall")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -40.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    await phone._on_audio(VOICE)
    stream = phone.quiet_stream
    _call(phone, peer)
    for _ in range(3):
        await asyncio.sleep(0)
    assert stream.muted and len(stream.pcm) == 0
    assert TURNS["end_capture_quiet"] in phone.ws.sent
    await phone._on_audio(VOICE)                    # in flight: not relayed
    assert peer.ws.bytes == []
    await phone._on_control({**TURNS["quiet_end"], "reason": "stopped"})
    await phone._on_audio(VOICE)                    # the call's from here
    assert peer.ws.bytes == [VOICE]


async def test_session_paused_music_waits_for_the_room_s_other_capture(turns, monkeypatch) -> None:
    resumed: list[str] = []

    async def resume(self: StreamSession, trigger: str | None) -> None:
        resumed.append(self.satellite_id)

    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", resume)
    app = _app()
    a, b = _session(app, "k_sat", "kitchen"), _session(app, "k_phone", "kitchen")
    app.state.active_satellites = {s.satellite_id: s for s in (a, b)}
    await b._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await b._on_audio(VOICE)
    await a._on_control({"type": "capture_cancel", "reason": "muted"})
    assert resumed == []
    await b._on_control({"type": "capture_cancel", "utt": 1, "reason": "muted"})
    assert resumed == ["k_phone"]


async def test_session_a_call_after_a_capture_gone_quiet_keeps_its_audio(turns) -> None:
    """An older app muted mid-command sends no end: the call that pairs the
    room later must not be swallowed as "the rest of the sentence"."""
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await owner._on_audio(VOICE)
    owner._last_audio_at -= 60
    _call(owner, peer)
    assert not owner.utterance_active and not owner._dup_capture
    await owner._on_audio(VOICE)          # at most a short tail is lost
    assert peer.ws.bytes == []
    owner._tail_until -= streaming.CALL_STALL_TAIL_SEC + 1
    await owner._on_audio(VOICE)
    assert peer.ws.bytes == [VOICE]


async def test_session_a_dropped_capture_is_not_swallowed_for_ever(turns) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await owner._on_audio(VOICE)
    _call(owner, peer)
    await owner._on_audio(VOICE)
    assert peer.ws.bytes == []
    owner._dup_until -= streaming.CALL_DROPPED_CAPTURE_SEC + 1
    await owner._on_audio(VOICE)          # released; the rest of it still goes
    assert peer.ws.bytes == []
    owner._tail_until -= streaming.CALL_STALL_TAIL_SEC + 1
    await owner._on_audio(VOICE)
    assert peer.ws.bytes == [VOICE]


@pytest.mark.parametrize("abilities", [
    CLAIMING,
    Abilities(declared=True, names=frozenset({"capture_control"})),
])
async def test_session_a_stall_at_pairing_still_gets_its_end_answered(turns, abilities) -> None:
    """The phone is told to stop and sends `utterance_end`: without a reply it
    drops its mic for a minute, and the call hears nothing from the room."""
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen", abilities), _session(app, "k_hall", "hall")
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await owner._on_audio(VOICE)
    owner._last_audio_at -= 60                      # a stall
    assert _call(owner, peer) == [{"type": "end_capture", "utt": 1}]
    await owner._on_audio(VOICE)                    # the rest of the sentence
    assert peer.ws.bytes == []
    await owner._on_control({"type": "utterance_end", "utt": 1})
    assert owner.ws.sent[-1] == {"type": "response_end", "interrupted": False,
                                 "expect_followup": False}
    await owner._on_audio(VOICE)                    # the call's from here
    await _settle(owner)
    assert peer.ws.bytes == [VOICE] and turns == []


async def test_session_only_the_dropped_leg_s_own_side_is_silent(turns) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    await owner._on_audio(VOICE)
    _call(owner, peer)
    await owner._on_audio(VOICE)
    assert owner.holds_call_audio() is False
    await peer._on_audio(VOICE)
    assert owner.ws.bytes == [VOICE] and peer.ws.bytes == []


@pytest.mark.parametrize("said,acted", [
    ("Hang up.", True), ("okay, end the call", True),
    ("turn off the lights", False), ("hang up the washing", False),
])
async def test_a_wake_while_the_call_opens_can_only_hang_it_up(said, acted) -> None:
    from domovoi.handlers import dropin

    assert dropin.is_hang_up(said) is acted


@pytest.mark.parametrize("why", ["pairing", "awaiting_ready"])
async def test_session_a_wake_while_the_call_opens_is_heard(turns, why) -> None:
    app = _app()
    owner, peer = _session(app, "k_sat", "kitchen"), _session(app, "k_hall", "hall")
    _call(owner, peer)
    owner._call_opening = why == "pairing"
    owner._dropin_awaiting_ready = why == "awaiting_ready"
    await owner._on_control({"type": "utterance_start", "trigger": "barge_in", "utt": 1})
    assert owner.utterance_active and not owner._dup_capture and owner._hang_up_only
    await owner._on_audio(VOICE)
    assert peer.ws.bytes == []
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    assert [who for who, _, _ in turns] == ["k_sat"]
    # The next one, in the open call, is a normal command again.
    owner._call_opening = owner._dropin_awaiting_ready = False
    await owner._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 2})
    assert not owner._hang_up_only


@pytest.mark.parametrize("ends", ["linked_room", "disconnect", "never"])
async def test_session_paused_music_comes_back_however_the_other_turn_ends(monkeypatch, ends) -> None:
    resumed: list[str] = []

    async def bring(self: StreamSession) -> None:
        resumed.append(self.satellite_id)

    monkeypatch.setattr(StreamSession, "_bring_music_back", bring)
    monkeypatch.setattr(streaming, "MUSIC_WAIT_POLL_SEC", 0.01)
    monkeypatch.setattr(streaming, "MUSIC_WAIT_MAX_SEC", 0.2 if ends == "never" else 30.0)
    app = _app()
    other_room = "hall" if ends == "linked_room" else "kitchen"
    wake_claims.arbiter(app).set_links([("kitchen", "hall")])
    a, b = _session(app, "k_sat", "kitchen"), _session(app, "k_other", other_room)
    app.state.active_satellites = {s.satellite_id: s for s in (a, b)}
    await b._on_control(TURNS["claim"])
    await b._on_control(TURNS["owner_utterance_start"])
    await b._on_audio(VOICE)
    await a._on_control({"type": "capture_cancel", "reason": "muted"})
    await asyncio.sleep(0.05)
    assert resumed == []
    if ends == "linked_room":
        await b._on_control({"type": "capture_cancel", "utt": 1, "reason": "muted"})
    elif ends == "disconnect":
        wake_claims.arbiter(app).forget(b)
        app.state.active_satellites.pop("k_other")
    for _ in range(100):
        if "k_sat" in resumed:
            break
        await asyncio.sleep(0.01)
    assert "k_sat" in resumed


def test_hang_up_is_heard_with_the_fillers_the_router_drops() -> None:
    from domovoi.handlers import dropin

    for said in ("Can you hang up?", "Hey, hang up.", "Yeah, hang up", "Could you end the call?"):
        assert dropin.is_hang_up(said), said
    assert not dropin.is_hang_up("could you turn off the lights")


async def test_session_waiting_music_does_not_return_over_this_device_s_next_command(monkeypatch) -> None:
    resumed: list[str] = []

    async def bring(self: StreamSession) -> None:
        resumed.append(self.satellite_id)

    monkeypatch.setattr(StreamSession, "_bring_music_back", bring)
    monkeypatch.setattr(streaming, "MUSIC_WAIT_POLL_SEC", 0.01)
    app = _app()
    a, b = _session(app, "k_sat", "kitchen"), _session(app, "k_other", "kitchen")
    app.state.active_satellites = {s.satellite_id: s for s in (a, b)}
    await b._on_control(TURNS["claim"])
    await b._on_control(TURNS["owner_utterance_start"])
    await b._on_audio(VOICE)
    await a._on_control({"type": "capture_cancel", "reason": "muted"})
    await a._on_control({"type": "utterance_start", "trigger": "push_to_talk", "utt": 2})
    await a._on_audio(VOICE)
    await b._on_control({"type": "capture_cancel", "utt": 1, "reason": "muted"})
    for _ in range(10):
        await a._on_audio(VOICE)
        await asyncio.sleep(0.01)
    assert "k_sat" not in resumed


# ─── a late start from a device that doesn't claim ────────────────────────


async def _answering(dev: _Dev) -> asyncio.Task:
    dev._response_task = asyncio.create_task(asyncio.sleep(60))
    return dev._response_task


def _start(wake_ms: int | None, **more: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {"type": "utterance_start", "trigger": "wake_word", "utt": 1, **more}
    if wake_ms is not None:
        frame["wake_ms"] = wake_ms
    return frame


async def _short_command(arb: wake_claims.Arbiter, clock: list[float], pi: _Dev) -> asyncio.Task:
    """An old Pi hears the wake at 0 s and its command is committed at 1.5 s."""
    clock[0] = 100.3
    assert await arb.on_capture_start(pi, _start(300))
    clock[0] = 101.5
    assert arb.capture_over(pi, answered=True)
    return await _answering(pi)


def _clocked() -> tuple[list[float], wake_claims.Arbiter, dict[str, _Dev]]:
    clock = [100.0]
    reg = SimpleNamespace(satellites={}, devices_in=lambda room: ["k_pi", "k_tab"])
    arb = wake_claims.Arbiter(reg, clock=lambda: clock[0])
    devs = {sid: _Dev(sid, "kitchen") for sid in ("k_pi", "k_tab")}
    reg.satellites.update(devs)
    return clock, arb, devs


@pytest.mark.parametrize("answer_over", [False, True])
async def test_a_tablet_s_start_after_its_greeting_does_not_cut_the_pi_s_answer(answer_over) -> None:
    clock, arb, d = _clocked()
    answer = await _short_command(arb, clock, d["k_pi"])
    if answer_over:                      # a short answer, finished already
        answer.cancel()
        await asyncio.gather(answer, return_exceptions=True)
    clock[0] = 104.3                     # the same wake, 4 s of greeting later
    assert await arb.on_capture_start(d["k_tab"], _start(4300)) is False
    if not answer_over:
        await asyncio.sleep(0)
        assert not answer.cancelled() and not answer.done()
        answer.cancel()


async def test_a_wake_heard_six_seconds_into_the_answer_still_interrupts() -> None:
    clock, arb, d = _clocked()
    answer = await _short_command(arb, clock, d["k_pi"])
    clock[0] = 111.5                     # heard at 107.5, then 4 s of greeting
    assert await arb.on_capture_start(d["k_tab"], _start(4000)) is True
    await asyncio.gather(answer, return_exceptions=True)
    assert answer.cancelled()


async def test_a_claiming_device_and_an_owner_that_heard_nothing_are_as_before() -> None:
    clock, arb, d = _clocked()
    answer = await _short_command(arb, clock, d["k_pi"])
    clock[0] = 101.6                     # a claim carries no wake time
    grant = await arb.on_claim(d["k_tab"], {"claim": 1, "floor_dbfs": -40.0})
    assert grant["role"] == "owner"
    await asyncio.gather(answer, return_exceptions=True)
    # A false wake ends unanswered: the other device's start is its own.
    clock, arb, d = _clocked()
    assert await arb.on_capture_start(d["k_pi"], _start(300))
    await arb.on_owner_end(d["k_pi"], answered=False)
    clock[0] = 104.0
    assert await arb.on_capture_start(d["k_tab"], _start(4200)) is True


async def test_session_a_late_start_after_an_early_commit_is_dropped(turns) -> None:
    app = _app()
    old = Abilities(declared=True, names=frozenset({"capture_control", "speech_pause"}))
    pi, tab = _session(app, "k_sat", "kitchen", old), _session(app, "k_tab", "kitchen", old)
    await pi._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1, "wake_ms": 0})
    await pi._on_audio(VOICE)
    pi._commit_early(None, tier="t", hold_ms=0, silence_ms=300)
    await tab._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 7,
                           "wake_ms": 4000})
    assert tab.ws.sent[-1] == {"type": "end_capture", "utt": 7}
    await tab._on_control({"type": "utterance_end", "utt": 7})
    assert tab.ws.sent[-1] == TURNS["duplicate_dropped_response_end"]
    await _settle(pi)
    assert [who for who, _, _ in turns] == ["k_sat"]


async def test_taking_back_one_turn_leaves_another_s_answer_counted() -> None:
    clock, arb, d = _clocked()
    await _short_command(arb, clock, d["k_pi"])          # answered
    first = d["k_pi"].ended_mark
    d["k_pi"]._response_task.cancel()
    clock[0] = 103.0
    assert await arb.on_capture_start(d["k_pi"], _start(100))
    assert arb.capture_over(d["k_pi"], answered=True)
    second = d["k_pi"].ended_mark
    assert second != first
    arb.unanswered(second)                               # the TV
    assert [e[3] for e in arb.ended] == [first] and arb.turns == []
    clock[0] = 104.5                                     # the first wake, said late
    assert await arb.on_capture_start(d["k_tab"], _start(4200)) is False


async def test_session_an_early_commit_hands_its_turn_on_to_be_taken_back(monkeypatch) -> None:
    seen: list[dict] = []

    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        seen.append(kw)

    monkeypatch.setattr(StreamSession, "_process_utterance", turn)
    app = _app()
    old = Abilities(declared=True, names=frozenset({"capture_control"}))
    pi, _tab = _session(app, "k_sat", "kitchen", old), _session(app, "k_tab", "kitchen", old)
    await pi._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 1})
    pi._commit_early(None, tier="t", hold_ms=0, silence_ms=300)
    await _settle(pi)
    [kw] = seen
    assert kw["arbiter_turn"] is not None
    pi._turn_discarded(kw["arbiter_turn"])
    assert wake_claims.arbiter(app).ended == []


async def test_session_an_answer_from_another_device_s_audio_counts_as_answered(monkeypatch) -> None:
    """The owner heard nothing, the picked stream is answered: a late old
    device must not do it a second time."""
    _, owner, phone, seen, false_wakes = await _picked_phone(monkeypatch)
    arb = wake_claims.arbiter(owner.ws.app)
    await phone._on_control(TURNS["quiet_end"])
    await owner._on_control({"type": "utterance_end", "utt": 1,
                             "exit_reason": "no_speech_after_wake"})
    await _settle(owner)
    assert len(seen) == 1 and false_wakes == []
    assert [e[3] for e in arb.ended] == [seen[0][1]["arbiter_turn"]]
    old = _session(owner.ws.app, "k_old", "kitchen",
                   Abilities(declared=True, names=frozenset({"capture_control"})))
    await old._on_control({"type": "utterance_start", "trigger": "wake_word", "utt": 9,
                           "wake_ms": 4000})
    assert old._dup_capture


# ─── muted or cancelled audio stays out of the other room of a call ───────
# A command said during a drop-in is buffered for a turn, not relayed. Once
# the device cancels or mutes it, frames it had already queued can still
# arrive, and must not fall through to the relay.

LATE = b"\x00\x20\x00\xe0" * 240  # the command's last frame, 30 ms
WINDOW = streaming.CANCELLED_TAIL_BYTES // len(VOICE)  # frames dropped


@pytest.fixture
def stays_up(monkeypatch):
    """These are about a call a mute does not end (a person's, to a phone):
    what of the muted command may still be on the way. A drop-in ends on
    mute (domovoi/tests/test_mic_state.py)."""
    from domovoi import mic_state

    async def goes_on(session: Any, muted: bool) -> None:
        return None

    monkeypatch.setattr(mic_state, "_in_call", goes_on)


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


@pytest.mark.usefixtures("stays_up")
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


@pytest.mark.usefixtures("stays_up")
@pytest.mark.parametrize("cancel", [
    {"type": "capture_cancel", "reason": "muted"},
    {"type": "capture_cancel", "claim": 1, "reason": "muted"},
], ids=["reason_only", "claim_only"])
async def test_a_mute_before_any_capture_drops_what_was_still_on_the_way(turns, cancel) -> None:
    _, mine, peer = _paired()
    await mine._on_control(cancel)
    await mine._on_audio(LATE)
    assert peer.ws.bytes == []


@pytest.mark.usefixtures("stays_up")
async def test_a_mute_after_the_server_ended_the_command(turns) -> None:
    _, mine, peer = _paired()
    await _command(mine)
    mine._commit_early(None, tier="t", hold_ms=0, silence_ms=300)
    await mine._on_control(TURNS["capture_cancel"])
    await mine._on_audio(LATE)
    await _settle(mine)
    assert peer.ws.bytes == []


@pytest.mark.usefixtures("stays_up")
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


@pytest.mark.usefixtures("stays_up")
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


@pytest.mark.usefixtures("stays_up")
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


# ─── the owner is muted: the turn passes to another microphone ────────────

NEAR = b"\x00\x20\x00\xe0" * (FRAME // 2)


async def _ticks() -> None:
    for _ in range(3):
        await asyncio.sleep(0)


async def _three(monkeypatch, *, links: bool = False) -> tuple[Any, Any, Any, Any, list, list]:
    """The kitchen satellite owns a turn; a phone hears it better than a
    tablet does (the phone may be in a linked room)."""
    seen: list[tuple[str, bytes, dict]] = []
    resumed: list[str] = []

    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        seen.append((self.satellite_id, pcm, kw))

    async def resume(self: StreamSession, trigger: str | None) -> None:
        resumed.append(self.satellite_id)

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", turn)
    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", resume)
    monkeypatch.setattr(streaming.settings, "speculative_stt_enabled", False, raising=False)
    app = _app()
    room = "hall" if links else "kitchen"
    if links:
        wake_claims.arbiter(app).set_links([("kitchen", "hall")])
    owner = _session(app, "k_sat", "kitchen")
    phone = _session(app, "k_phone", room)
    tab = _session(app, "k_tab", "kitchen")
    await owner._on_control({**TURNS["claim"], "floor_dbfs": -40.0})
    await phone._on_control({**TURNS["claim_late"], "floor_dbfs": -50.0})
    await tab._on_control({**TURNS["claim_late"], "claim": 5, "floor_dbfs": -30.0})
    await owner._on_control(TURNS["owner_utterance_start"])
    return app, owner, phone, tab, seen, resumed


async def _hear(sess: StreamSession, frames: int, pcm: bytes = VOICE) -> None:
    for _ in range(frames):
        await sess._on_audio(pcm)


def _pick_owner(app: Any) -> None:
    """The owner's microphone scores best."""
    wake_claims.arbiter(app).turns[0].owner_stream.floor_dbfs = -90.0


def _end(reason: str = "vad_silence_after_speech", claim: int = 3) -> dict:
    return {"type": "quiet_end", "claim": claim, "frames": 60, "reason": reason}


@pytest.mark.parametrize("cancel", [
    TURNS["capture_cancel"],
    {"type": "capture_cancel", "utt": 1, "reason": "muted"},
], ids=["claim_and_utt", "utt_only"])
@pytest.mark.parametrize("links", [False, True], ids=["same_room", "linked_room"])
async def test_a_muted_owner_s_turn_passes_to_the_standby(monkeypatch, cancel, links) -> None:
    app, owner, phone, tab, seen, _ = await _three(monkeypatch, links=links)
    _pick_owner(app)
    await _hear(phone, 20, NEAR)
    await _hear(tab, 20)
    await _hear(owner, 50)                          # the pick
    await _ticks()
    # One standby, the next best; the other is dropped as ever.
    assert phone.ws.sent[-1]["type"] == "capture_keep"
    assert tab.ws.sent[-1] == {"type": "end_capture", "claim": 5}
    await owner._on_control(cancel)
    assert not owner.utterance_active and owner.audio_buf == bytearray()
    await _hear(phone, 10, NEAR)
    await owner._on_audio(VOICE)                    # after the tap: never used
    # Still one turn: another wake while the phone finishes is quiet.
    late = _session(app, "k_late", "kitchen")
    await late._on_control({**TURNS["claim"], "claim": 9})
    assert late.ws.sent[-1]["role"] == "quiet" and late.ws.sent[-1]["stream_ms"] == 0
    await phone._on_control(_end())
    await _settle(owner)
    [(who, pcm, kw)] = seen
    assert who == "k_sat" and pcm == NEAR * 30      # the phone's audio alone
    assert kw["mic_satellite_id"] == "k_phone" and kw["passed_on"] is True
    assert kw["audio_room_id"] == ("hall" if links else "kitchen")
    await owner._on_control({"type": "utterance_end", "utt": 1})
    await _settle(owner)
    assert len(seen) == 1


@pytest.mark.parametrize("cancel", [
    {"type": "capture_cancel", "claim": 7, "reason": "muted"},
    TURNS["capture_cancel"],
], ids=["before_its_capture", "mid_capture"])
async def test_a_mute_before_the_pick_passes_to_the_best_live_stream(monkeypatch, cancel) -> None:
    app, owner, phone, tab, seen, _ = await _three(monkeypatch)
    if "utt" not in cancel:
        owner.utterance_active = False              # muted over the greeting
    await _hear(phone, 20, NEAR)
    await _hear(tab, 20)
    await owner._on_control(cancel)
    await _ticks()
    assert phone.ws.sent[-1]["type"] == "capture_keep"
    assert tab.ws.sent[-1] == {"type": "end_capture", "claim": 5}
    await phone._on_control(_end())
    await _settle(owner)
    [(_, pcm, kw)] = seen
    assert pcm == NEAR * 20 and kw["mic_satellite_id"] == "k_phone"


async def test_a_muted_owner_beside_a_picked_stream_passes_to_it(monkeypatch) -> None:
    app, owner, phone, tab, seen, _ = await _three(monkeypatch)
    wake_claims.arbiter(app).turns[0].owner_stream.floor_dbfs = 0.0
    await _hear(owner, 20)
    await _hear(phone, 50, NEAR)                    # picked
    await owner._on_control(TURNS["capture_cancel"])
    await phone._on_control(_end())
    await _settle(owner)
    [(_, pcm, kw)] = seen
    assert pcm == NEAR * 50 and kw["mic_satellite_id"] == "k_phone"


@pytest.mark.parametrize("how", [
    "muted_first", "muted_after", "only_the_first_two_seconds", "disconnected", "in_a_call",
    "cancelled_by_a_call",
])
async def test_with_no_other_usable_microphone_the_turn_ends_quietly(monkeypatch, how) -> None:
    app, owner, phone, tab, seen, resumed = await _three(monkeypatch)
    _pick_owner(app)
    await _hear(phone, 20, NEAR)
    await _hear(tab, 20)
    await _hear(owner, 50)
    mute = {"type": "capture_cancel", "claim": 3, "reason": "muted"}
    cancel = TURNS["capture_cancel"]
    if how == "muted_first":
        await phone._on_control(_end("muted"))
    elif how == "disconnected":
        wake_claims.arbiter(app).forget(phone)
    elif how == "in_a_call":
        phone.dropin_peer = tab
    elif how == "cancelled_by_a_call":
        cancel = TURNS["capture_cancel_call"]
    await owner._on_control(cancel)
    if how == "muted_after":
        await phone._on_control(mute)
    elif how == "only_the_first_two_seconds":
        await phone._on_control(_end("limit"))
    await _settle(owner)
    await _ticks()
    assert seen == [] and resumed == ["k_sat"]
    assert not any(t.capturing for t in wake_claims.arbiter(app).turns)


async def test_a_call_that_pairs_the_muted_owner_drops_its_passed_on_command(monkeypatch) -> None:
    app, owner, phone, tab, seen, _ = await _three(monkeypatch)
    _pick_owner(app)
    await _hear(phone, 20, NEAR)
    await _hear(owner, 50)
    await owner._on_control(TURNS["capture_cancel"])
    await _ticks()
    task = owner._response_task
    peer = _session(app, "k_hall", "hall")
    owner.dropin_peer, peer.dropin_peer = peer, owner
    owner._drop_for_call()
    await asyncio.gather(task, return_exceptions=True)
    await _ticks()
    assert task.cancelled() and seen == [] and phone.quiet_stream is None


async def test_a_mute_while_the_pick_is_being_sent_keeps_the_new_stream() -> None:
    _, arb, d = _house(("k_sat", "kitchen"), ("k_phone", "kitchen"), ("k_tab", "kitchen"))
    rng = np.random.default_rng(11)
    await arb.on_claim(d["k_sat"], _claim(1, -40.0))
    await arb.on_claim(d["k_tab"], _claim(3, -40.0))
    await arb.on_claim(d["k_phone"], _claim(2, -40.0))
    _, near = _scene(rng, cmd_db=-24, bg_db=-40, gain_db=0)
    _, far = _scene(rng, cmd_db=-42, bg_db=-40, gain_db=0)
    for f in far[:20]:
        await arb.on_quiet_audio(d["k_tab"], f)
    for f in near[:20]:
        await arb.on_quiet_audio(d["k_phone"], f)
    taken: list[Any] = []
    send = arb.send

    async def muted_during_the_first_send(session: Any, frame: dict) -> None:
        if not taken:
            taken.append(None)
            taken[0] = arb.hand_off(d["k_sat"])
        await send(session, frame)

    arb.send = muted_during_the_first_send
    arb.turns[0].owner_stream.floor_dbfs = -90.0
    for f in far[:wake_claims.SCORE_FRAMES]:
        await arb.on_owner_audio(d["k_sat"], f)
    await _ticks()
    assert taken[0] is not None and taken[0].satellite_id == "k_phone"
    assert not taken[0].stream.dropped and d["k_phone"].quiet_stream is taken[0].stream


@pytest.mark.parametrize("heard_it_whole", [True, False])
async def test_a_passed_on_turn_that_is_discarded_no_longer_counts_as_answered(
    monkeypatch, heard_it_whole,
) -> None:
    """A late start for the same wake is a duplicate only while an answer is
    on its way, also for a turn passed on from a muted owner."""
    app, owner, phone, tab, seen, _ = await _three(monkeypatch)
    _pick_owner(app)
    await _hear(phone, 20, NEAR)
    await _hear(owner, 50)
    await owner._on_control(TURNS["capture_cancel"])
    arb = wake_claims.arbiter(app)
    assert len(arb.ended) == 1
    await phone._on_control(_end() if heard_it_whole else _end("limit"))
    await _settle(owner)
    assert len(arb.ended) == (1 if heard_it_whole else 0)


# ─── a passed-on turn that comes to nothing, and dropped streams ──────────


class _Passed:
    """A Handover as `_pass_turn` gets it, its audio ready or never coming."""

    handed, usable, satellite_id, room_id = True, True, "k_phone", "kitchen"

    def __init__(self, *, arrives: bool) -> None:
        self.turn = SimpleNamespace(id="t9")
        self.stream = SimpleNamespace(reason="vad_silence_after_speech")
        self.arrives, self.closed = arrives, False

    async def pcm(self, timeout: float = 0.0) -> bytes:
        if not self.arrives:
            await asyncio.Event().wait()
        return VOICE * 10

    def close(self) -> None:
        self.closed = True


def _answered(app: Any) -> list[str]:
    return [e[3] for e in wake_claims.arbiter(app).ended]


def _noted(app: Any) -> None:
    arb = wake_claims.arbiter(app)
    arb.ended.append((frozenset({"kitchen"}), arb.clock(), "k_sat", "t9"))


async def test_a_cancelled_passed_on_turn_stops_counting_as_answered() -> None:
    app = _app()
    owner = _session(app, "k_sat", "kitchen")
    _noted(app)
    passed = _Passed(arrives=False)
    owner._pass_turn(passed, "wake_word")  # type: ignore[arg-type]
    await _ticks()
    assert _answered(app) == ["t9"]
    owner._drop_for_call()                          # a call takes the device
    await asyncio.gather(owner._response_task, return_exceptions=True)
    await _ticks()
    assert passed.closed and _answered(app) == []


@pytest.mark.parametrize("did", ["nothing", "said", "routed"])
async def test_a_passed_on_turn_cancelled_in_the_turn_itself(monkeypatch, did) -> None:
    """The turn catches its own cancel; only one that did and said nothing is
    taken back."""
    async def turn(self: StreamSession, pcm: bytes, **kw: Any) -> None:
        if did == "said":
            self._note_audio_sent(32_000, 16_000)
        elif did == "routed":
            self._turn_acted = True
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return

    monkeypatch.setattr(StreamSession, "_process_utterance_turn", turn)
    app = _app()
    owner = _session(app, "k_sat", "kitchen")
    _noted(app)
    owner._pass_turn(_Passed(arrives=True), "wake_word")  # type: ignore[arg-type]
    for _ in range(10):
        await asyncio.sleep(0)
    owner._response_task.cancel()
    await asyncio.gather(owner._response_task, return_exceptions=True)
    await _ticks()
    assert _answered(app) == ([] if did == "nothing" else ["t9"])


@pytest.mark.parametrize("how", ["blank", "background_talk"])
async def test_a_passed_on_turn_discarded_as_nothing_stops_counting(monkeypatch, how) -> None:
    from domovoi import overheard

    class _Whisper:
        async def transcribe(self, pcm: bytes) -> str:
            return "" if how == "blank" else "and then he said to her"

        async def transcribe_wav_bytes(self, wav: bytes) -> str:
            return await self.transcribe(wav)

    async def ignored(self: StreamSession, transcript: str, **kw: Any) -> Any:
        return SimpleNamespace(action=overheard.IGNORE, long=True, capped=True,
                               text=transcript, why="test")

    async def nothing(self: StreamSession, *a: Any, **kw: Any) -> None:
        return None

    monkeypatch.setattr(streaming, "get_whisper_client", lambda: _Whisper())
    monkeypatch.setattr(StreamSession, "_resume_music_after_failed_turn", nothing)
    if how == "background_talk":
        monkeypatch.setattr(StreamSession, "_screen_overheard", ignored)
        monkeypatch.setattr(StreamSession, "_ignore_overheard", nothing)
    app = _app()
    owner = _session(app, "k_sat", "kitchen")
    _noted(app)
    # A barge-in's blank is dropped silently (a wake word's says so aloud).
    owner._pass_turn(_Passed(arrives=True), "barge_in")  # type: ignore[arg-type]
    await asyncio.wait_for(owner._response_task, 10)
    assert _answered(app) == []


async def test_a_discarded_turn_s_dropped_stream_never_reaches_a_call(turns) -> None:
    app = _app()
    owner, phone = await _shared_turn(app)
    arb = wake_claims.arbiter(app)
    t = arb.turns[0]
    t.winner = "k_sat"
    stream = phone.quiet_stream
    stream.dropped = True                           # not picked; no quiet_end yet
    arb.unanswered(t.id)
    assert phone.quiet_stream is None
    peer = _session(app, "k_hall", "hall")
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    peer.ws.send_bytes = send_bytes
    phone.dropin_peer = peer                        # joined a call just after
    await phone._on_audio(VOICE)
    assert heard == []
    await phone._on_control({**TURNS["quiet_end"], "reason": "stopped"})
    await phone._on_audio(VOICE)
    assert heard == [VOICE]                         # the call's own audio again


async def test_the_frame_that_finds_its_turn_gone_is_not_relayed(turns) -> None:
    app = _app()
    owner, phone = await _shared_turn(app)
    arb = wake_claims.arbiter(app)
    arb.turns[0].capturing = False                  # over: the next frame prunes it
    peer = _session(app, "k_hall", "hall")
    heard: list[bytes] = []

    async def send_bytes(data: bytes) -> None:
        heard.append(data)

    peer.ws.send_bytes = send_bytes
    phone.dropin_peer = peer
    await phone._on_audio(VOICE)
    await phone._on_audio(VOICE)
    assert heard == [] and phone.quiet_stream is None


@pytest.mark.parametrize("frame", [
    {**TURNS["claim_late"], "claim": 9},
    {"type": "utterance_start", "trigger": "followup", "utt": 5},
], ids=["wake_claim", "utterance_start"])
async def test_a_new_wake_or_capture_ends_the_wait_for_an_old_stream(turns, frame) -> None:
    app = _app()
    phone = _session(app, "k_phone", "kitchen")
    phone.swallow_stream_tail()
    assert phone._call_swallow_until > 0
    await phone._on_control(frame)
    assert phone._call_swallow_until == 0.0
