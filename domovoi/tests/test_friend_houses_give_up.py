"""What counts towards giving up a friendship that was never confirmed, with
the accept sent the real way (review of PR #262, M1).

Two houses: this one (database, ``connect.open_session``, a Tor daemon's
socket) and theirs (its real listener, over loopback, with its core played
by a task). Only their ACCEPT_NO, their onion no longer opening to our key
(0xF5), or no descriptor for it (0xF0) while our Tor is shown to work,
counts. The SOCKS replies are what C tor 0.4.9 answered in the two-house
run of the review of #269 (H1).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest
from sqlalchemy import text

from domovoi.friend_houses import connect as fc
from domovoi.friend_houses import friending as fr
from domovoi.friend_houses import hybrid, store
from domovoi.friend_houses import identity as fid
from domovoi.friend_houses import listener as fl
from domovoi.friend_houses import session as fs
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_friend_houses_friending import _other, _request_event, house  # noqa: F401

pytestmark = [requires_db,
              pytest.mark.skipif(sys.platform == "win32", reason="the Tor daemon's socket is a Unix socket")]

#: core: their core's answer; lists: they know this house; socks: Tor's reply
#: for their onion; own: its reply for this house's own onion.
CASES = {
    "they-say-no": (dict(core="declined"), "refused"),
    "they-take-it": (dict(core="stored"), "taken"),
    "their-core-failed": (dict(core="refused"), None),
    "they-dont-list-us": (dict(core="declined", lists=False), None),
    "our-key-no-longer-opens": (dict(socks=0xF5), "refused"),
    "no-key-held-here": (dict(socks=0xF4), None),
    "no-descriptor-tor-proven": (dict(socks=0xF0, own=0xF4), "silent"),
    "no-descriptor-tor-unproven": (dict(socks=0xF0, own=0x06), None),
    "no-descriptor-another-friend-reached": (dict(socks=0xF0, own=0x06, reached=True), "silent"),
    "introduction-failed": (dict(socks=0xF2, own=0xF4), None),
    "host-unreachable": (dict(socks=0x04, own=0xF4), None),
    "tor-general-failure": (dict(socks=0x01, own=0xF4), None),
    "no-answer-in-time": (dict(socks="hang"), None),
    "no-tor-daemon": (dict(socks="absent"), None),
    "this-house-not-ready": (dict(core="declined", not_ready=True), None),
}
OWN_ONION = bytes([6]) * 32


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


def _fake_tor(theirs: object, port: int, own: int):
    """SOCKS5 as connect.socks_connect speaks it: the reply ``theirs``, or
    (0) a stream to their listener on ``port``; ``own`` for our own onion."""
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readexactly(3)
            writer.write(b"\x05\x02")
            head = await reader.readexactly(2)
            await reader.readexactly(head[1])
            await reader.readexactly((await reader.readexactly(1))[0])
            writer.write(b"\x01\x00")
            head = await reader.readexactly(5)
            host = (await reader.readexactly(head[4] + 2))[:-2].decode("ascii")
            answer = own if host == fid.onion_address(OWN_ONION) else theirs
            if answer == "hang":
                await reader.read()
                return
            writer.write(bytes([5, answer, 0, 1]) + bytes(6))
            await writer.drain()
            if answer:
                return
            theirs_reader, theirs_writer = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.gather(_pipe(reader, theirs_writer), _pipe(theirs_reader, writer))
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    return handle


async def _their_core(state: fl.State, capsys, verdict: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        for line in capsys.readouterr().out.splitlines():
            if line.startswith("{"):
                event = json.loads(line)
                if event["event"] == "accepted":
                    state.answer(f"{verdict} {event['id']}\n")
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("case", list(CASES))
async def test_only_their_word_or_tors_about_them_counts(house, monkeypatch, capsys, case) -> None:  # noqa: F811
    how, counted = CASES[case]
    us = fid.create(fid.keys_path())
    them = _other(house.tmp, "a")
    async with fr._db() as s:
        await store.set_epoch(s, b"\x01" * 8, "marker")
    made = await fr.make_invite()
    await fr.on_request(_request_event(made["id"], them, code="111111"))
    await fr.accept((await fr.list_requests())[0]["id"], local_name="Patels")

    folder = house.tmp / "their-listener"
    folder.mkdir()
    (folder / fl.HELLO_FILE).write_bytes(
        fs.Hello(them.address_statement(bytes([5]) * 32, int(time.time())), b"\x02" * 8).to_bytes())
    listed = {us.session_key.hex(): {"house": us.house_key.hex(), "pending": True}} if how.get("lists", True) else {}
    (folder / fl.FRIENDS_FILE).write_text(json.dumps(listed), encoding="utf-8")
    state = fl.State(folder, them, pq_ok=False)

    async def plan(_house_key):
        if not how.get("not_ready"):
            return None
        return hybrid.DialPlan(True, False, False,
                               fs.Friend(them.house_key, them.session_key, pq_pinned=True))

    async def nothing(*_a):
        return None

    fr._service().shard_onions = lambda: {0: OWN_ONION}
    monkeypatch.setattr(fc, "_REACHED", {b"\x0f" * 32: time.monotonic()} if how.get("reached") else {})
    monkeypatch.setattr(fc, "PLAN", plan)
    monkeypatch.setattr(fc, "HYBRID_HELLO", nothing)
    if how.get("socks") == "hang":
        real = fc.open_session

        async def quickly(socks, **kw):
            return await real(socks, timeout=0.5, **kw)

        monkeypatch.setattr(fc, "open_session", quickly)

    short = Path(tempfile.mkdtemp(prefix="fh"))  # a Unix socket's path is short
    fr._service().socks_path = lambda: short / "s"
    stop = asyncio.Event()
    listener = await asyncio.start_server(lambda r, w: fl.handle(r, w, state), "127.0.0.1", 0)
    tor = None
    if how.get("socks") != "absent":
        tor = await asyncio.start_unix_server(
            _fake_tor(how.get("socks", 0), listener.sockets[0].getsockname()[1], how.get("own", 0x01)),
            str(short / "s"))
    core = asyncio.create_task(_their_core(state, capsys, how.get("core", "declined"), stop))
    try:
        await fr.deliver_pending()
    finally:
        stop.set()
        await core
        listener.close()
        if tor is not None:
            tor.close()
        shutil.rmtree(short, ignore_errors=True)

    async with fr._db() as s:
        row = (await s.execute(text(
            "SELECT give_up_runs, unconfirmed_since FROM friend_houses_friends"))).one()
        left = (await s.execute(text("SELECT count(*) FROM friend_houses_requests"))).scalar()
    if counted == "taken":
        assert row[1] is None and left == 0
    else:
        runs = fr._runs(row[0])
        assert {k: v[1] for k, v in runs.items() if k in fr._RUN_KINDS} == ({} if counted is None else {counted: 1})
        # A stream to them opened (or Tor read their descriptor) and they
        # didn't say no: today is not a day they couldn't be found.
        assert ("there" in runs) is (case in ("their-core-failed", "they-dont-list-us", "introduction-failed"))
        assert row[1] is not None and left == 1
