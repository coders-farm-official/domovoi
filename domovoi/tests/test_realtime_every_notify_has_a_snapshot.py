"""Every NOTIFY channel the web listens to reaches a snapshot (2026-12-04).

Settings' "Understand photos and videos" card kept "5 waiting" two minutes
after the work was done (Testing's Settings board): the core's
``pg_notify('media_understanding_changed')`` mapped to the realtime
channel ``media_understanding``, but no snapshot helper answered for it, so
``StatePollLoop.emit_for_channel`` returned at once and no
``media_understanding.changed`` frame ever went out. Now every mapped
channel has a helper (or is listed here with why it needs none), and the
media understanding one is content-free.
"""

from __future__ import annotations

import json
import re

import pytest

from domovoi.tests.conftest import requires_db
from web.backend import realtime
from web.backend.realtime import NOTIFY_CHANNEL_TO_REALTIME, StatePollLoop

#: Mapped channels with no snapshot, and why nothing is lost.
NO_SNAPSHOT_NEEDED = {
    "chat.video": "no page or app subscribes to chat.video.changed; an open chat reads the job on "
                  "chat.changed, which the job's reply fires",
}


def test_every_notify_channel_reaches_a_snapshot() -> None:
    missing = sorted({topic for topic in NOTIFY_CHANNEL_TO_REALTIME.values()
                      if topic not in StatePollLoop._CHANNEL_HELPERS and topic not in NO_SNAPSHOT_NEEDED})
    assert not missing, f"NOTIFY channels with no snapshot (no event ever goes out): {missing}"
    assert NOTIFY_CHANNEL_TO_REALTIME["media_understanding_changed"] == "media_understanding"
    assert "media_understanding" in StatePollLoop._CHANNEL_HELPERS


@requires_db
@pytest.mark.asyncio
async def test_the_media_understanding_snapshot_is_a_digest_that_moves() -> None:
    from domovoi.db.session import session_scope
    from domovoi.media_understanding import switches

    before = await realtime._snapshot_media_understanding()
    assert set(before) == {"changed"} and re.fullmatch(r"[0-9a-f]{16}", before["changed"])
    async with session_scope() as s:
        sw = await switches.read(s)
        await switches.write(s, {"paused": not sw.get("paused")})
        await s.commit()
    try:
        after = await realtime._snapshot_media_understanding()
        assert after != before
        assert "paused" not in json.dumps(after)
    finally:
        async with session_scope() as s:
            await switches.write(s, {"paused": bool(sw.get("paused"))})
            await s.commit()
