"""What a satellite's red ring leaves behind (domovoi/link_history.py,
V131): every `error` the house sends is kept as a code, with each close of
its voice socket, bounded per satellite, pruned by age, over a restart."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
import logging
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
        sess.token_authenticated = True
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


async def _no_names(app):
    pass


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

    monkeypatch.setattr(link_history, "load_known", _no_names)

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

    monkeypatch.setattr(link_history, "load_known", _no_names)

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


def test_a_report_takes_only_an_id_a_time_and_a_listed_code():
    now = datetime.now(timezone.utc).timestamp()
    events = [
        {"id": 1, "code": "no_reply", "at": now - 60, "text": "my shopping list"},
        {"id": 2, "code": "made_up", "at": now},
        {"id": 3, "code": ["no_reply"]},
        "no_reply",
        {"code": "no_reply", "at": now},          # no id: nothing to answer
        {"id": "x", "code": "no_reply", "at": now},
        {"id": 4, "code": "too_loud", "at": float("nan")},
        {"id": 5, "code": "too_loud", "at": 10**300},
        {"id": 6, "code": "startup_failed", "at": 0},   # no clock: 1970
        {"id": 7, "code": "no_reply", "at": now - 31 * 86400},   # honest, old
    ]
    rows, refused = link_history._check_report(_app(), "den", events, None)
    assert refused == [2, 3, 7]
    assert [(r["id"], r["reason"]) for r in rows] == [
        (1, "no_reply"), (4, "too_loud:clock"), (5, "too_loud:clock"),
        (6, "startup_failed:clock")]
    assert all(r["at"].timestamp() <= now + 5 for r in rows)
    assert "shopping" not in repr(rows)
    assert link_history._check_report(_app(), "den", "no_reply", None) == ([], [])


def test_what_is_over_the_limit_is_not_acknowledged(monkeypatch):
    stored: list[int] = []

    async def _store_many(rows):
        stored.extend(r["id"] for r in rows)
        return True

    monkeypatch.setattr(link_history, "_store_many", _store_many)

    async def scenario():
        app = _app()
        events = [{"id": n, "code": "no_reply", "at": time.time() - n} for n in range(20)]
        first = await link_history.take_report(app, "den", events)
        second = await link_history.take_report(app, "den", events)
        assert first == list(range(20))
        assert second == list(range(10)), "30 in the window: the rest stay on the card"
        assert await link_history.take_report(app, "office", events) == first

    asyncio.run(scenario())
    assert len(stored) == 50


def test_every_satellites_full_card_is_stored_after_an_outage(monkeypatch):
    stored: list[str] = []
    answered: dict[str, list[int]] = {}

    async def _store_many(rows):
        await asyncio.sleep(0.005)
        stored.extend(r["satellite_id"] for r in rows)
        return True

    monkeypatch.setattr(link_history, "_store_many", _store_many)

    async def scenario():
        app = _app()
        events = [{"id": n, "code": "no_reply", "at": time.time() - n} for n in range(20)]
        for n in range(10):
            async def ack(ids, sid=f"sat{n}"):
                answered[sid] = ids
            link_history.start_report(app, f"sat{n}", events, family=None, acknowledge=ack)
            link_history.start_report(app, f"sat{n}", events, family=None, acknowledge=ack)
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    assert len(stored) == 200, "one report per satellite at a time, none dropped"
    assert len(answered) == 10 and all(len(ids) == 20 for ids in answered.values())


def test_a_report_that_could_not_be_stored_is_not_acknowledged(monkeypatch):
    async def _store_many(rows):
        raise OSError("database gone")

    monkeypatch.setattr(link_history, "_store_many", _store_many)
    got = asyncio.run(link_history.take_report(
        _app(), "den", [{"id": 1, "code": "no_reply", "at": time.time()}]))
    assert got == []


def test_made_up_names_take_no_place_from_a_real_satellite(monkeypatch):
    written: list[str] = []

    async def _store(event):
        written.append(f"{event['satellite_id']}:{event['reason']}")
        return True

    async def _load(app):
        pass

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "load_known", _load)

    async def scenario():
        app = _app()
        app.state.link_history_known = {"kitchen", *(f"sat{n}" for n in range(7))}

        def refuse(sid, reason):
            link_history.record(app, sid, kind="error", reason=reason, after_ready=False)

        for n in range(500):
            for reason in ("pairing_rejected", "hello_required", "hello_repeated"):
                refuse(f"made-up-{n % 9}", reason)
        # Real names, used by someone else, don't take the kitchen's places.
        for n in range(7):
            for reason in ("pairing_rejected", "hello_required", "hello_repeated"):
                refuse(f"sat{n}", reason)
        refuse("kitchen", "pairing_rejected")
        await link_history.drain(app, 10)
        assert link_history.unknown_attempts(app)["count"] == 1500

    asyncio.run(scenario())
    assert "kitchen:pairing_rejected" in written
    assert not any(w.startswith("made-up") for w in written)


@pytest.mark.asyncio
async def test_a_session_without_a_key_is_unverified(kept):
    sess = _session()
    sess.token_authenticated = False
    await sess._safe_send_text({"type": "error", "message": "invalid json"})
    await sess._on_control({"type": "noisy_capture_unknown"})
    assert [e["after_ready"] for e in kept] == [False, False]


@pytest.mark.asyncio
async def test_only_a_paired_session_reports_and_only_for_itself(kept):
    sess = _session()
    sess.token_authenticated = False
    frame = {"type": "problem_report", "satellite_id": "kitchen",
             "events": [{"code": "no_reply"}]}
    await sess._on_control(dict(frame))
    assert kept == [] and sess.ws.sent == []
    assert "problem_report" not in sess._ready_features()
    sess.token_authenticated = True
    assert "problem_report" in sess._ready_features()
    taken: list[tuple] = []
    link_history.start_report, real = (
        lambda app, sid, events, **kw: taken.append((sid, events))), link_history.start_report
    try:
        await sess._on_control(dict(frame))
    finally:
        link_history.start_report = real
    assert taken == [("office", [{"code": "no_reply"}])]


@requires_db
@pytest.mark.asyncio
async def test_unverified_entries_are_the_headline_only_when_alone(db_session):
    await _house("den")
    app = _app()
    link_history.record(app, "den", kind="error", reason="pairing_rejected",
                        after_ready=False)
    await link_history.drain(app, 30)
    first = (await _history("den"))["last_problem"]
    assert first["label"].endswith("while connecting (unverified device)")
    assert await link_history.take_report(app, "den", [
        {"id": 7, "code": "no_reply", "at": time.time() - 3600}]) == [7]
    got = await _history("den")
    assert got["last_problem"]["label"] == "the house didn't answer in time"
    assert got["errors"][0]["reason"] == "pairing_rejected"


@requires_db
@pytest.mark.asyncio
async def test_a_session_without_a_key_cannot_push_out_verified_rows(db_session, monkeypatch):
    monkeypatch.setattr(link_history, "REFUSAL_GAP_S", 0.0)
    await _house("den")
    app = _app()
    link_history.note_close(app, "den", 1006)
    link_history.record(app, "den", kind="error", reason="chat_failed", after_ready=True)
    await link_history.drain(app, 30)
    for _ in range(40):
        link_history.record(app, "den", kind="error", reason="invalid_json",
                            after_ready=False, connected_since=time.monotonic())
        link_history.note_close(app, "den", 1000, verified=False)
        await link_history.drain(app, 30)
    got = await _history("den")
    assert got["last_problem"]["reason"] == "chat_failed"
    loose = [e for e in got["errors"] if e["unverified"]]
    assert len(loose) == 1 and loose[0]["label"].endswith(" (unverified device)")
    assert any(not c["unverified"] for c in got["closes"])


@requires_db
@pytest.mark.asyncio
async def test_a_report_sent_again_is_stored_once_and_a_wrong_clock_is_said(db_session):
    await _house("den")
    app = _app()
    events = [{"id": 1, "code": "no_reply", "at": time.time() - 30},
              {"id": 2, "code": "startup_failed", "at": 0}]
    for _ in range(3):
        assert await link_history.take_report(app, "den", events) == [1, 2]
    errors = (await _history("den"))["errors"]
    assert sorted(e["reason"] for e in errors) == ["no_reply", "startup_failed"]
    failed = next(e for e in errors if e["reason"] == "startup_failed")
    assert "clock was wrong" in failed["label"]
    assert await link_history.take_report(app, "made-up", events) == []


@requires_db
@pytest.mark.asyncio
async def test_the_names_the_house_has_are_read(db_session):
    await _house("den")
    app = _app()
    await link_history.load_known(app)
    assert app.state.link_history_known == {"den"}


def test_the_admin_read_does_not_wait_for_the_queue(monkeypatch):
    from domovoi import main

    async def _drain(*a, **kw):
        raise AssertionError("the read waited on the write queue")

    async def _history(s, sid):
        return {"satellite_id": sid}

    @contextlib.asynccontextmanager
    async def _scope():
        yield None

    monkeypatch.setattr(link_history, "drain", _drain)
    monkeypatch.setattr(link_history, "history", _history)
    monkeypatch.setattr(main, "session_scope", _scope)
    got = asyncio.run(main.admin_satellite_problems("den"))
    assert got["satellite_id"] == "den" and "unknown_attempts" in got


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

    monkeypatch.setattr(link_history, "load_known", _no_names)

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


def test_a_close_without_a_key_does_not_replace_the_last_disconnect():
    app = _app()
    link_history.note_close(app, "den", 1006)
    link_history.note_close(app, "den", 1000, verified=False)
    assert link_history.last_close(app, "den")["code"] == 1006


@pytest.mark.asyncio
async def test_a_loud_room_is_noted_once_a_minute(kept, monkeypatch):
    async def _nothing(self):
        pass

    monkeypatch.setattr(StreamSession, "_respond_noisy_capture", _nothing)
    sess = _session()
    for _ in range(5):
        await sess._on_control({"type": "noisy_capture"})
    assert [e["reason"] for e in kept] == ["too_loud"]


def test_older_events_do_not_push_a_newer_one_out_of_the_queue(monkeypatch):
    written: list[str] = []

    async def _store(event):
        written.append(event["reason"])
        return True

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "load_known", _no_names)

    async def scenario():
        app = _app()
        link_history.record(app, "den", kind="error", reason="speech_failed",
                            after_ready=True)
        old = datetime.now(timezone.utc) - timedelta(days=1)
        for _ in range(25):
            link_history.record(app, "den", kind="error", reason="no_reply",
                                after_ready=True, at=old)
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    assert len(written) == link_history.KEEP and written.count("speech_failed") == 1


def test_made_up_names_at_ready_never_crowd_out_a_satellite_the_house_has(monkeypatch):
    written: set[str] = set()

    async def _store(event):
        written.add(event["satellite_id"])
        return True

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "load_known", _no_names)
    monkeypatch.setattr(link_history, "MAX_QUEUES", 5)

    async def scenario():
        app = _app()
        app.state.link_history_known = {"den", "office"}

        def fail(sid):
            link_history.record(app, sid, kind="error", reason="chat_failed",
                                after_ready=True)

        fail("office")
        for n in range(50):
            fail(f"made-up-{n}")
        fail("den")
        assert len(app.state.link_history_queues) <= 5 + 2
        await link_history.drain(app, 10)

    asyncio.run(scenario())
    assert {"den", "office", "made-up-49"} <= written
    assert "made-up-0" not in written


@pytest.mark.parametrize("failures, stored", [(1, 1), (2, 0)])
def test_a_failed_write_is_tried_once_more(monkeypatch, caplog, failures, stored):
    tries: list[int] = []
    done: list[int] = []

    async def _store(event):
        tries.append(1)
        if len(tries) <= failures:
            raise OSError("database gone")
        done.append(1)
        return True

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "load_known", _no_names)
    monkeypatch.setattr(link_history, "RETRY_AFTER_S", 0.0)
    monkeypatch.setattr(link_history, "_warned_at", float("-inf"))

    async def scenario():
        app = _app()
        link_history.record(app, "den", kind="error", reason="chat_failed",
                            after_ready=True)
        await link_history.drain(app, 10)

    caplog.set_level(logging.WARNING, logger=link_history.log.name)
    asyncio.run(scenario())
    assert (len(tries), len(done)) == (2, stored)
    assert ("not kept" in caplog.text) is (stored == 0)


def test_a_failing_close_record_never_stops_the_teardown(monkeypatch):
    def _boom(*a, **kw):
        raise RuntimeError("no")

    monkeypatch.setattr(link_history, "note_close", _boom)
    _session()._note_close(1006)


def test_a_satellite_added_a_moment_ago_is_not_counted_as_unknown(monkeypatch):
    written: list[str] = []

    async def _store(event):
        written.append(event["satellite_id"])
        return True

    async def _load(app):
        app.state.link_history_known = {"den", "porch"}

    monkeypatch.setattr(link_history, "_store", _store)
    monkeypatch.setattr(link_history, "load_known", _load)

    async def scenario():
        app = _app()
        app.state.link_history_known = {"den"}  # read before the porch was added
        app.state.link_history_known_at = time.monotonic() - 5
        await link_history.refresh_for(app, "porch")
        link_history.record(app, "porch", kind="error", reason="pairing_rejected",
                            after_ready=False)
        await link_history.drain(app, 10)
        assert link_history.unknown_attempts(app) is None

    asyncio.run(scenario())
    assert written == ["porch"]


def test_drain_with_nothing_waiting_returns():
    asyncio.run(link_history.drain(_app()))
