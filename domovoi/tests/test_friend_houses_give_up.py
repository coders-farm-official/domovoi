"""What counts towards giving up a friendship that was never confirmed, with
the accept sent the real way (review of PR #262, M1).

Two houses: this one (database, ``connect.open_session``, a Tor daemon's
socket) and theirs (its real listener, over loopback, with its core played
by a task). Only their explicit ACCEPT_NO, or Tor saying their address
can't be reached, counts.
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

#: their side: "answer" runs their listener; "lists" = it knows this house
CASES = {
    "they-say-no": (dict(core="declined"), "refused"),
    "they-take-it": (dict(core="stored"), "taken"),
    "their-core-failed": (dict(core="refused"), None),
    "they-dont-list-us": (dict(core="declined", lists=False), None),
    "tor-cant-reach-them": (dict(socks=0x04), "silent"),
    "tor-onion-error": (dict(socks=0xF4), "silent"),
    "tor-general-failure": (dict(socks=0x01), None),
    "no-answer-in-time": (dict(socks="hang"), None),
    "no-tor-daemon": (dict(socks="absent"), None),
    "this-house-not-ready": (dict(core="declined", not_ready=True), None),
}


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()


def _fake_tor(answer: object, port: int):
    """SOCKS5 as connect.socks_connect speaks it: the reply ``answer``, or
    (0) a stream to their listener on ``port``."""
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readexactly(3)
            writer.write(b"\x05\x02")
            head = await reader.readexactly(2)
            await reader.readexactly(head[1])
            await reader.readexactly((await reader.readexactly(1))[0])
            writer.write(b"\x01\x00")
            head = await reader.readexactly(5)
            await reader.readexactly(head[4] + 2)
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
            _fake_tor(how.get("socks", 0), listener.sockets[0].getsockname()[1]), str(short / "s"))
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
            "SELECT give_up_kind, give_up_tries, unconfirmed_since FROM friend_houses_friends"))).one()
        left = (await s.execute(text("SELECT count(*) FROM friend_houses_requests"))).scalar()
    if counted == "taken":
        assert row[2] is None and left == 0
    else:
        assert (row[0], row[1]) == (counted, 0 if counted is None else 1)
        assert row[2] is not None and left == 1
