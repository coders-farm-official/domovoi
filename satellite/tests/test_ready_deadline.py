"""A core that takes the socket and never says `ready` leaves a room deaf
while everything looks connected: the session is given up after a deadline,
said on the ring, and after several in a row the unit restarts itself, once
per restart-budget window."""

from __future__ import annotations

import asyncio
import json

import pytest

from satellite.tests._client_import import import_client
from satellite.tests.test_health_client import health_sat

client = import_client()


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(client, "_hard_exit", lambda code: None)
    said: list = []
    monkeypatch.setattr(client, "_setup_status", lambda *a: said.append(a))
    return said


def test_the_watch_ends_a_session_without_ready_and_leaves_an_accepted_one(tmp_path):
    async def scenario():
        sat = health_sat(tmp_path, loop=asyncio.get_running_loop())
        sat.cfg.health_ready_deadline_sec = 0.05
        sat._session_ready_seen = False
        await asyncio.wait_for(sat._ready_watch(), 2.0)
        assert sat._session_no_ready is True

        for deadline, seen in ((0.05, True), (0.0, False)):
            sat._session_no_ready = False
            sat.cfg.health_ready_deadline_sec = deadline
            sat._session_ready_seen = seen
            task = asyncio.ensure_future(sat._ready_watch())
            done, _ = await asyncio.wait({task}, timeout=0.2)
            assert not done and sat._session_no_ready is False
            task.cancel()

    asyncio.run(scenario())


def test_a_session_with_a_silent_server_is_closed(tmp_path, monkeypatch):
    """The whole `_run_session`: the server holds the socket open for ever."""
    monkeypatch.setattr(client, "_effective_wake_word", lambda cfg: "domovoi")
    for name in ("_read_synced_sha", "_effective_pairing_token", "_effective_approval_code"):
        monkeypatch.setattr(client, name, lambda: None)
    monkeypatch.setattr(client, "_verify_server_identity", lambda cfg, **kw: True)

    class Silent:
        async def send(self, data):
            pass

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(3600)

    class Connect:
        async def __aenter__(self):
            return Silent()

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(client.websockets, "connect", lambda url, **kw: Connect())

    async def scenario():
        sat = health_sat(tmp_path, loop=asyncio.get_running_loop())
        sat.cfg.health_ready_deadline_sec = 0.1
        sat._async_shutdown = asyncio.Event()
        sat._read_output_volume = lambda: None
        sat._emit_voice_status = lambda: None
        sat._emit_config_status = lambda: None

        async def no_sounds():
            return None

        sat._sync_sounds = no_sounds
        await asyncio.wait_for(sat._run_session(), 5.0)
        assert sat._session_no_ready is True and sat._session_ready_seen is False
        sat._note_session_ended_before_ready()

    asyncio.run(scenario())
    doc = json.loads((tmp_path / "last-health.json").read_text())
    assert doc["offline_diag"][-1]["failure"] == "no_ready"


def test_the_restart_comes_after_three_in_a_row_and_once_per_window(tmp_path, quiet):
    async def scenario():
        sat = health_sat(tmp_path, loop=asyncio.get_running_loop())
        for i in range(client.NO_READY_RESTART_AFTER):
            assert sat.fatal_error is None, i
            await sat._after_no_ready()
        assert sat.fatal_error and client.NO_READY_EXIT_PREFIX in sat.fatal_error
        assert ("no-server",) in quiet

        # The next life, same broken server: no second restart in the hour.
        again = health_sat(tmp_path, loop=asyncio.get_running_loop())
        for _ in range(client.NO_READY_RESTART_AFTER * 3):
            await again._after_no_ready()
        assert again.fatal_error is None
        assert again._health_budget.allows("exit"), "the other checks keep their restarts"

    asyncio.run(scenario())


def test_with_health_off_it_never_restarts(tmp_path):
    async def scenario():
        sat = health_sat(tmp_path, loop=asyncio.get_running_loop())
        sat._health_budget = None
        for _ in range(10):
            await sat._after_no_ready()
        assert sat.fatal_error is None

    asyncio.run(scenario())


@pytest.mark.parametrize("value,expected", [(120, 120.0), (5, 30.0), (0, 0.0), (-1, 0.0)])
def test_the_deadline_setting(value, expected):
    assert client._ready_deadline(value) == expected
