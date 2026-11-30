"""The ``satellites.health`` push moves when a satellite's upgrade does.

Live bug (2026-11-30): after "Upgrade satellite" the room cards on Home and
Settings -> Rooms kept "needs upgrade" until a reload. The upgrade had
worked; nothing the dashboard listens to moved. The core's admin snapshot
carried the new code version (``satellite_synced_sha``) and the upgrade
record (``satellite_upgrades``), but the web's poll loop diffed neither,
and a device of a room with several satellites coming back doesn't move
``satellites.presence`` (``active_rooms`` is per room).

Since then ``satellites.health`` (web/backend/realtime.py,
``satellites_health_digest``) carries each satellite's connection, code
version and upgrade state beside its sample times, so the request, the
satellite going away and its hello on the new code each push it.

These drive the real poll tick (``StatePollLoop._tick``) over snapshots
built the way the core builds them (the real domovoi/satellite_upgrades.py
record table). No DB, no core, no socket.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from domovoi import satellite_upgrades
from web.backend import realtime
from web.backend.realtime import StateBroadcaster, StatePollLoop, satellites_health_digest

OLD, NEW = "v1.4.9", "v1.5.0"
T0 = 1_790_000_000.0


class House:
    """The core's in-memory state for one room with two satellites."""

    def __init__(self) -> None:
        self.upgrades: dict[str, dict[str, Any]] = {}
        self.live = {"kitchen-a", "kitchen-b"}
        self.sha = {"kitchen-a": OLD, "kitchen-b": NEW}
        self.now = T0

    def snapshot(self) -> dict[str, Any]:
        return {
            # The room keeps a speaker while one of its devices restarts.
            "active_rooms": ["kitchen"] if self.live else [],
            "active_satellites": sorted(self.live),
            "satellite_health": {sid: {"received_at": "2026-11-30T10:00:00+00:00", "seq": 4}
                                 for sid in sorted(self.live)},
            "satellite_synced_sha": {sid: self.sha[sid] for sid in sorted(self.live)},
            "satellite_upgrades": satellite_upgrades.view(self.upgrades, self.now),
            "domovoi_version": NEW,
        }

    # The steps of POST /v1/admin/satellite/upgrade and the hello after it
    # (domovoi/main.py admin_satellite_upgrade, streaming.py on_hello).
    def press_upgrade(self, sid: str) -> None:
        satellite_upgrades.start(self.upgrades, sid, expected_sha=NEW, from_sha=self.sha[sid],
                                 now=self.now, window=satellite_upgrades.window_sec(90))

    def goes_away(self, sid: str) -> None:
        self.live.discard(sid)

    def hello(self, sid: str, sha: str) -> None:
        self.now += 20
        self.live.add(sid)
        self.sha[sid] = sha
        satellite_upgrades.on_hello(self.upgrades, sid, sha, self.now)


@pytest.fixture
def driven(monkeypatch: pytest.MonkeyPatch):
    """The real poll tick over the house's snapshot; returns (house, tick)
    where tick() runs one poll and gives the event types it broadcast."""
    h = House()
    monkeypatch.setattr(realtime, "fetch_admin_snapshot", AsyncMock(side_effect=lambda **_: h.snapshot()))
    monkeypatch.setattr(realtime, "service_auth_headers", AsyncMock(return_value={}))
    monkeypatch.setattr(realtime, "set_cached_snapshot", lambda _s: None)
    monkeypatch.setattr(StatePollLoop, "_CHANNEL_HELPERS", {})   # the DB channels: not this test
    b = StateBroadcaster()
    b.broadcast = AsyncMock()  # type: ignore[method-assign]
    loop = StatePollLoop(b, interval_sec=0.1)

    async def tick() -> dict[str, Any]:
        b.broadcast.reset_mock()
        await loop._tick()
        return {c.args[0]: c.args[1]["data"] for c in b.broadcast.call_args_list}

    return h, tick


@pytest.mark.asyncio
async def test_an_upgrade_pushes_health_at_each_step(driven) -> None:
    h, tick = driven
    await tick()                                   # the baseline
    assert await tick() == {}                      # nothing changed: nothing pushed

    h.press_upgrade("kitchen-a")
    sent = await tick()
    assert sent["satellites.health.changed"]["kitchen-a"]["upgrade"] == "running"

    h.goes_away("kitchen-a")
    sent = await tick()
    assert "satellites.presence.changed" not in sent   # kitchen-b still speaks for the room
    assert "connected" not in sent["satellites.health.changed"].get("kitchen-a", {})

    h.hello("kitchen-a", NEW)
    sent = await tick()
    a = sent["satellites.health.changed"]["kitchen-a"]
    assert a == {"received_at": "2026-11-30T10:00:00+00:00", "seq": 4,
                 "connected": True, "version": NEW, "upgrade": "done"}
    assert "satellites.presence.changed" not in sent
    assert await tick() == {}                      # settled: quiet again


@pytest.mark.asyncio
async def test_a_reconnect_on_the_new_code_alone_pushes_health(driven) -> None:
    """Between two polls (a restart quicker than 1.5 s, or an upgrade asked
    of an older core that keeps no record): only the version moved."""
    h, tick = driven
    await tick()
    h.sha["kitchen-a"] = NEW
    sent = await tick()
    assert list(sent) == ["satellites.health.changed"]
    assert sent["satellites.health.changed"]["kitchen-a"]["version"] == NEW


@pytest.mark.asyncio
async def test_a_rollback_pushes_health(driven) -> None:
    h, tick = driven
    await tick()
    h.press_upgrade("kitchen-a")
    h.goes_away("kitchen-a")
    await tick()
    h.hello("kitchen-a", OLD)                      # its watchdog put the old code back
    sent = await tick()
    assert sent["satellites.health.changed"]["kitchen-a"]["upgrade"] == "rolled_back"


def test_the_digest_keeps_its_old_fields_and_never_a_sample() -> None:
    snap = {
        "satellite_health": {"den": {"received_at": "t", "seq": 2, "outage_reported_at": "u"}},
        "active_satellites": ["den", "porch"],
        "satellite_synced_sha": {"den": "abc1234", "porch": None},
        "satellite_upgrades": {"porch": {"state": "running", "expected_sha": "abc1234"}},
    }
    assert satellites_health_digest(snap) == {
        "den": {"received_at": "t", "seq": 2, "outage_reported_at": "u",
                "connected": True, "version": "abc1234"},
        "porch": {"connected": True, "upgrade": "running"},
    }
    # A snapshot without any of it pushes what it always did.
    assert satellites_health_digest({"satellite_health": {"den": {"seq": 1}}}) == {"den": {"seq": 1}}
    assert satellites_health_digest(None) == {}
    assert satellites_health_digest({"satellite_upgrades": {"x": "junk"}, "active_satellites": "x"}) == {}
