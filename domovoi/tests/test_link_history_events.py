"""What a satellite's red ring leaves behind (domovoi/link_history.py,
V131): every `error` the house sends is kept as a code, with each close of
its voice socket, bounded per satellite, pruned by age, over a restart."""

from __future__ import annotations

import ast
import asyncio
import json
import re
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi import link_history, streaming, turn_watchdog
from domovoi.db.session import session_scope
from domovoi.streaming import StreamSession
from domovoi.tests.conftest import requires_db

PACKAGE = Path(streaming.__file__).resolve().parent


# ── every `error` has a code and words ────────────────────────────────


def _error_sites() -> list[tuple[str, ast.Dict, str]]:
    """Each `{"type": "error", ...}` in streaming.py with its function."""
    source = (PACKAGE / "streaming.py").read_text(encoding="utf-8")
    found = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = ast.get_source_segment(source, fn)
        for node in ast.walk(fn):
            if not isinstance(node, ast.Dict):
                continue
            pairs = {k.value: v for k, v in zip(node.keys, node.values)
                     if isinstance(k, ast.Constant)}
            kind = pairs.get("type")
            if isinstance(kind, ast.Constant) and kind.value == "error":
                found.append((fn.name, node, body))
    return found


def test_every_error_streaming_sends_has_a_code_of_its_own():
    sites = _error_sites()
    assert len(sites) >= 25, "the scan found too few: it is not reading the file"
    unnamed = []
    for name, node, body in sites:
        pairs = {k.value: v for k, v in zip(node.keys, node.values)
                 if isinstance(k, ast.Constant)}
        reason, message = pairs.get("reason"), pairs.get("message")
        if isinstance(reason, ast.Constant):
            ok = reason.value in link_history.ERROR_WORDS
        elif isinstance(message, ast.Constant):
            ok = link_history.error_code({"message": message.value}) != "other"
        elif isinstance(message, ast.JoinedStr):
            first = message.values[0].value
            ok = link_history.error_code({"message": first}) != "other"
        else:
            ok = "self._error_why = " in body
        if not ok:
            unnamed.append(f"{name}: {ast.unparse(node)}")
    assert unnamed == []


def test_every_room_audio_refusal_has_a_code():
    source = (PACKAGE / "room_playout" / "session.py").read_text(encoding="utf-8")
    reasons = set(re.findall(r'_refuse\("(\w+)"\)', source))
    assert reasons
    assert [r for r in sorted(reasons) if f"audio_{r}" not in link_history.ERROR_WORDS] == []


def test_the_turn_codes_all_have_words():
    for stage in (turn_watchdog.STAGE_STT, turn_watchdog.STAGE_STT_SLOT,
                  turn_watchdog.STAGE_SECOND_HEARING, turn_watchdog.STAGE_IDENTIFY,
                  turn_watchdog.STAGE_REPLY, None):
        code = streaming._stage_code(stage)
        assert f"turn_timeout_{code}" in link_history.ERROR_WORDS
        assert f"turn_failed_{code}" in link_history.ERROR_WORDS


def test_the_address_is_reduced_to_its_family():
    def ws(host):
        return types.SimpleNamespace(client=types.SimpleNamespace(host=host))

    assert link_history.address_family(ws("192.0.2.4")) == "ipv4"
    assert link_history.address_family(ws("::ffff:192.0.2.4")) == "ipv4"
    assert link_history.address_family(ws("fe80::1%eth0")) == "ipv6"
    assert link_history.address_family(ws("testclient")) is None
    assert link_history.address_family(object()) is None


# ── the session records what it sends ─────────────────────────────────


class _WS:
    def __init__(self) -> None:
        self.app = types.SimpleNamespace(state=types.SimpleNamespace(
            satellite_voice={}))
        self.client = types.SimpleNamespace(host="192.0.2.4")
        self.sent: list[dict] = []

    async def send_text(self, data: str) -> None:
        self.sent.append(json.loads(data))


@pytest.fixture
def kept(monkeypatch):
    events: list[dict] = []
    monkeypatch.setattr(link_history, "record",
                        lambda app, sid, **kw: events.append({"satellite_id": sid, **kw}))
    return events


def _session(*, ready: bool = True) -> StreamSession:
    sess = StreamSession(_WS(), "office")  # type: ignore[arg-type]
    if ready:
        sess._ready_sent = True
        sess._connected_at = time.monotonic() - 30
        sess._said_version = "abc1234"
    return sess


@pytest.mark.asyncio
async def test_a_refusal_is_kept_without_a_version(kept):
    sess = _session(ready=False)
    await sess._safe_send_text({"type": "error", "reason": "pairing_rejected",
                                "message": "pairing rejected"})
    assert kept == [{"satellite_id": "office", "kind": "error",
                     "reason": "pairing_rejected", "after_ready": False,
                     "connected_since": None, "version": None, "family": "ipv4"}]


@pytest.mark.asyncio
async def test_an_exception_is_kept_as_a_code_and_never_its_words(kept, monkeypatch):
    class _Broken:
        async def synthesize(self, *a, **kw):
            raise RuntimeError("could not say: my secret shopping list")

    async def _voice(_requested):
        return (None, None)

    monkeypatch.setattr(streaming, "get_tts_client", lambda: _Broken())
    monkeypatch.setattr(streaming, "resolve_voice", _voice)
    sess = _session()
    assert await sess._speak_system_line("hello", matched_handler="x") is False
    assert [e["reason"] for e in kept] == ["speech_failed"]
    assert kept[0]["version"] == "abc1234" and kept[0]["after_ready"] is True
    assert "secret" not in repr(kept)


@pytest.mark.asyncio
async def test_a_turn_that_times_out_says_which_part(kept):
    sess = _session()
    # A barge-in gets no spoken apology: the error frame is all there is.
    await sess._tell_turn_failed("no reply", trigger="barge_in",
                                 stage=turn_watchdog.STAGE_STT)
    assert [e["reason"] for e in kept] == ["turn_timeout_speech"]


@pytest.mark.asyncio
async def test_bad_messages_from_the_device_are_kept(kept):
    sess = _session()
    await sess._on_control({"type": "no_such_thing"})
    assert [e["reason"] for e in kept] == ["unknown_control"]
    assert "no_such_thing" not in repr(kept)


def test_record_never_raises_without_a_loop_or_a_state():
    link_history.record(object(), "den", kind="error", reason="other", after_ready=False)


# ── the table: bounds, age, restart ───────────────────────────────────


def _app():
    return types.SimpleNamespace(state=types.SimpleNamespace())


async def _house(*satellites: str) -> None:
    async with session_scope() as s:
        for sid in satellites:
            await s.execute(text("INSERT INTO rooms (room_id, name) VALUES (:r, :r) "
                                 "ON CONFLICT DO NOTHING"), {"r": sid})
            await s.execute(text("INSERT INTO satellites (satellite_id, room_id) "
                                 "VALUES (:r, :r)"), {"r": sid})


async def _history(sid: str) -> dict:
    async with session_scope() as s:
        return await link_history.history(s, sid)


async def _rows() -> int:
    async with session_scope() as s:
        return (await s.execute(text("SELECT count(*) FROM satellite_link_events"))).scalar_one()


@requires_db
@pytest.mark.asyncio
async def test_only_the_last_twenty_of_each_are_kept(db_session):
    await _house("den", "office")
    app = _app()
    link_history.record(app, "office", kind="close", reason="closed", after_ready=True,
                        close_code=1006)
    for n in range(25):
        link_history.note_close(app, "den", 1006, connected_since=time.monotonic() - n,
                                version="abc", family="ipv4")
        link_history.record(app, "den", kind="error", reason="speech_failed",
                            after_ready=True)
    await link_history.drain(app, 30)
    got = await _history("den")
    assert len(got["closes"]) == 20 and len(got["errors"]) == 20
    # newest first: the last close lasted 24 s
    assert got["closes"][0]["connected_sec"] == 24
    assert got["closes"][0]["version"] == "abc"
    assert got["closes"][0]["address_family"] == "ipv4"
    assert "Wi-Fi or power" in got["closes"][0]["label"]
    assert got["last_problem"] == got["errors"][0]
    assert "voice engine" in got["last_problem"]["label"]
    assert len((await _history("office"))["closes"]) == 1


@requires_db
@pytest.mark.asyncio
async def test_refusals_are_one_row_a_reason_and_push_nothing_out(db_session):
    await _house("den")
    app = _app()
    link_history.record(app, "den", kind="error", reason="chat_failed", after_ready=True)
    for _ in range(50):
        link_history.record(app, "den", kind="error", reason="pairing_rejected",
                            after_ready=False)
    await link_history.drain(app, 30)
    errors = (await _history("den"))["errors"]
    assert [(e["reason"], e["times"]) for e in errors] == [
        ("pairing_rejected", 50), ("chat_failed", 1)]


@requires_db
@pytest.mark.asyncio
async def test_a_name_the_house_does_not_have_stores_nothing(db_session):
    await _house("den")
    app = _app()
    link_history.record(app, "made-up", kind="error", reason="hello_required",
                        after_ready=False)
    await link_history.drain(app, 30)
    assert await _rows() == 0


@requires_db
@pytest.mark.asyncio
async def test_events_older_than_thirty_days_go(db_session):
    await _house("den")
    app = _app()
    link_history.record(app, "den", kind="error", reason="chat_failed", after_ready=True)
    await link_history.drain(app, 30)
    async with session_scope() as s:
        await s.execute(text("UPDATE satellite_link_events SET at = :old"),
                        {"old": datetime.now(timezone.utc) - timedelta(days=31)})
    assert (await _history("den"))["last_problem"] is None, "not shown even before pruning"
    link_history.note_close(app, "den", 1000)
    await link_history.drain(app, 30)
    assert await _rows() == 1


@requires_db
@pytest.mark.asyncio
async def test_the_history_and_the_last_disconnect_survive_a_restart(db_session):
    from domovoi import main

    await _house("den")
    before = _app()
    link_history.note_close(before, "den", 1012)
    link_history.record(before, "den", kind="error", reason="turn_failed_reply",
                        after_ready=True)
    await link_history.drain(before, 30)
    # A new process: nothing in memory.
    assert link_history.last_close(_app(), "den") is None
    closes = await link_history.stored_last_closes()
    assert closes["den"]["label"] == "the house restarted" and closes["den"]["code"] == 1012
    async with session_scope() as s:
        payload = await main._rooms_payload(s)
    sat = next(d for r in payload["rooms"] for d in r["satellites"]
               if d["satellite_id"] == "den")
    assert sat["last_close"]["label"] == "the house restarted"
    # The household's read of the rooms carries no error history.
    assert "answering" not in json.dumps(payload, default=str)
    got = await main.admin_satellite_problems("den")
    assert got["last_problem"]["reason"] == "turn_failed_reply"


@requires_db
@pytest.mark.asyncio
async def test_removing_a_satellite_removes_its_history(db_session):
    await _house("den")
    app = _app()
    link_history.note_close(app, "den", 1000)
    await link_history.drain(app, 30)
    async with session_scope() as s:
        await s.execute(text("DELETE FROM satellites WHERE satellite_id = 'den'"))
    assert await _rows() == 0


def test_a_flood_of_refusals_is_counted_not_queued(monkeypatch):
    """Anyone on the network can cause these: they take a small allowance of
    their own, and a connected satellite's events still get in."""
    written: list[dict] = []

    async def _store(event):
        written.append(dict(event))
        return True

    monkeypatch.setattr(link_history, "_store", _store)

    async def scenario():
        app = _app()
        for n in range(500):
            link_history.record(app, f"made-up-{n}", kind="error",
                                reason="hello_required", after_ready=False)
            link_history.record(app, "made-up-0", kind="error",
                                reason="hello_required", after_ready=False)
        assert len(app.state.link_history_pending) == link_history.MAX_PENDING_REFUSALS
        link_history.note_close(app, "den", 1006)
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    assert [e["times"] for e in written if e["satellite_id"] == "made-up-0"] == [501]
    assert [e["satellite_id"] for e in written if e["kind"] == "close"] == ["den"]


def test_a_repeated_refusal_waits_before_it_is_written_again(monkeypatch):
    written: list[int] = []

    async def _store(event):
        written.append(event["times"])
        return True

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "REFUSAL_GAP_S", 0.3)

    async def scenario():
        app = _app()

        def refuse():
            link_history.record(app, "den", kind="error", reason="pairing_rejected",
                                after_ready=False)

        refuse()
        await link_history.drain(app, 5)
        for _ in range(3):
            refuse()
            await asyncio.sleep(0.01)
        assert written == [1], "held until the gap has passed"
        await link_history.drain(app, 5)

    asyncio.run(scenario())
    assert written == [1, 3]


# ── the satellite's own problems ─────────────────────────────────────


def test_both_ends_hold_the_same_closed_list():
    from satellite import problem_ring

    assert set(problem_ring.CODES) == set(link_history.SATELLITE_WORDS)
    assert not set(problem_ring.CODES) & set(link_history.ERROR_WORDS)


def test_a_report_takes_only_a_time_and_a_listed_code(kept):
    app = _app()
    now = datetime.now(timezone.utc).timestamp()
    events = [
        {"code": "no_reply", "at": now - 60, "text": "my shopping list"},
        {"code": "made_up", "at": now},
        {"code": ["no_reply"]},
        "no_reply",
        {"code": "too_loud", "at": float("nan")},
        {"code": "too_loud", "at": 10**300},
        {"code": "too_loud", "at": now - 40 * 86400},
        {"code": "startup_failed"},
    ]
    assert link_history.record_report(app, "den", events) == 4
    assert [e["reason"] for e in kept] == ["no_reply", "too_loud", "too_loud",
                                          "startup_failed"]
    assert all(e["satellite_id"] == "den" and e["at"].timestamp() <= now + 5 for e in kept)
    assert "shopping" not in repr(kept)
    assert link_history.record_report(app, "den", "no_reply") == 0


def test_reports_are_limited_per_satellite(kept):
    app = _app()
    for _ in range(10):
        link_history.record_report(app, "den", [{"code": "no_reply"}] * 500)
    assert len(kept) == link_history.REPORT_MAX
    assert link_history.record_report(app, "office", [{"code": "no_reply"}]) == 1


@pytest.mark.asyncio
async def test_only_a_paired_session_reports_and_only_for_itself(kept):
    sess = _session()
    frame = {"type": "problem_report", "satellite_id": "kitchen",
             "events": [{"code": "no_reply"}]}
    await sess._on_control(dict(frame))
    assert kept == [] and sess.ws.sent == []
    assert "problem_report" not in sess._ready_features()
    sess.token_authenticated = True
    assert "problem_report" in sess._ready_features()
    await sess._on_control(dict(frame))
    assert [(e["satellite_id"], e["reason"]) for e in kept] == [("office", "no_reply")]


@requires_db
@pytest.mark.asyncio
async def test_a_refusal_is_the_headline_only_when_there_is_nothing_else(db_session):
    await _house("den")
    app = _app()
    link_history.record(app, "den", kind="error", reason="pairing_rejected",
                        after_ready=False)
    await link_history.drain(app, 30)
    first = (await _history("den"))["last_problem"]
    assert first["label"].endswith("while connecting (unverified device)")
    link_history.record_report(app, "den", [
        {"code": "no_reply", "at": datetime.now(timezone.utc).timestamp() - 3600}])
    await link_history.drain(app, 30)
    got = await _history("den")
    assert got["last_problem"]["label"] == "the house didn't answer in time"
    assert got["errors"][0]["reason"] == "pairing_rejected"


def test_refusals_are_written_one_at_a_time_and_keep_their_places(monkeypatch):
    """Made-up names arriving while a write is slow: one write at a time (one
    database connection), a bounded few waiting, and a few per name."""
    running: list[int] = [0, 0]  # now, most at once
    written: list[str] = []

    async def _store(event):
        running[0] += 1
        running[1] = max(running)
        await asyncio.sleep(0.002)
        running[0] -= 1
        written.append(event["satellite_id"])
        return False

    monkeypatch.setattr(link_history, "_store", _store)

    async def scenario():
        app = _app()
        for n in range(200):
            link_history.record(app, f"made-up-{n}", kind="error",
                                reason="hello_required", after_ready=False)
            await asyncio.sleep(0)
            assert len(app.state.link_history_refusing) <= link_history.MAX_PENDING_REFUSALS
        await link_history.drain(app, 10)
        for reason in list(link_history.ERROR_WORDS)[:10]:
            link_history.record(app, "den", kind="error", reason=reason, after_ready=False)
        assert len(app.state.link_history_refusing) == \
            link_history.MAX_PENDING_REFUSALS_PER_SATELLITE
        for _ in range(100):
            link_history.record(app, "loud", kind="error", reason="invalid_json",
                                after_ready=True)
        assert len(app.state.link_history_queues["loud", "error"]) == link_history.KEEP
        link_history.record(app, "office", kind="error", reason="chat_failed", after_ready=True)
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    assert running[1] <= 2, "one refusal and one accepted event at most"
    assert "office" in written


@pytest.mark.parametrize("sent", [20, 25])
def test_a_burst_keeps_the_newest_twenty_of_each(monkeypatch, sent):
    """A satellite that reconnects many times: every one of the last twenty is
    stored, however fast they came."""
    written: list[tuple] = []

    async def _store(event):
        await asyncio.sleep(0)
        written.append((event["satellite_id"], event["kind"], event["close_code"]))
        return True

    monkeypatch.setattr(link_history, "_store", _store)

    async def scenario():
        app = _app()
        for n in range(sent):
            link_history.note_close(app, "den", 4000 + n)
            link_history.record(app, "den", kind="error", reason="speech_failed",
                                after_ready=True)
        link_history.note_close(app, "office", 1006)
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    newest = [4000 + n for n in range(sent - 20, sent)]
    assert [c for s, k, c in written if (s, k) == ("den", "close")] == newest
    assert len([1 for s, k, _ in written if (s, k) == ("den", "error")]) == 20
    assert ("office", "close", 1006) in written


def test_drain_with_nothing_waiting_returns():
    asyncio.run(link_history.drain(_app()))
