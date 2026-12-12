"""System → Chat from away says, under each phone, whether its chat from
away is future-proof (``pq`` in ``GET /api/away/phones``; web/static/away_chat.jsx)."""

from __future__ import annotations

import base64
import re
from pathlib import Path

import pytest
from sqlalchemy import text

import web.backend.api.away as away_api
from domovoi.away import store as away_store
from domovoi.db.session import engine
from domovoi.friend_houses import pq_labels
from domovoi.friend_houses import service as svc
from domovoi.tests.auth_testkit import _db, web_client  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db, claimed, enroll, phone  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db

JSX = Path(__file__).resolve().parents[2] / "web" / "static" / "away_chat.jsx"


@pytest.mark.parametrize(("house_pq", "current", "pinned", "dac2", "want"), [
    (True, True, True, False, "protected"),
    (True, True, True, True, "protected"),
    (True, True, True, None, "protected"),
    (True, True, False, False, "needs_update"),
    (True, True, False, True, None),
    (True, True, False, None, None),
    (True, False, False, False, None),
    (False, True, True, True, None),
    (False, True, False, False, None),
])
def test_phone_pq_states(house_pq, current, pinned, dac2, want) -> None:
    assert away_store.phone_pq(house_pq=house_pq, current=current, pinned=pinned, dac2=dac2) == want


def test_the_page_words_are_the_labels() -> None:
    src = JSX.read_text(encoding="utf-8")
    m = re.search(r"AWAY_PHONE_PQ_LINES = \{\s*protected: '([^']*)',\s*needs_update: '([^']*)',\s*\}", src)
    assert m is not None
    assert m.group(1) == pq_labels.PHONE_PROTECTED_LINE
    assert m.group(2) == pq_labels.PHONE_NEEDS_UPDATE
    # Shown under the name, and only for a phone that has a line.
    assert "AWAY_PHONE_PQ_LINES[p.pq] && (" in src


@pytest.fixture
def house_says(monkeypatch):
    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "core_state", state)

    def say(pq: bool, heard: bool = True) -> None:
        monkeypatch.setitem(away_api._CORE, "pq", pq)
        monkeypatch.setitem(away_api._CORE, "heard", heard)

    return say


@requires_db
@pytest.mark.asyncio
async def test_the_phones_list_carries_pq(away_db, house_says) -> None:  # noqa: F811
    async with web_client() as c:
        base, admin, _ = await claimed(c)
        house_says(True)
        pinned, old, fresh = [await phone(c, base) for _ in range(3)]
        for p in (pinned, old, fresh):
            await enroll(c, p)
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE away_phones SET pq_since = now() WHERE device_id = :d"),
                               {"d": pinned["id"]})
        # The listener's away_link event, as the core handles it.
        for who, dac2 in ((pinned, "1"), (old, "0")):
            await svc._away_link({"event": "away_link", "device": who["id"],
                                  "noise": base64.urlsafe_b64decode(who["body"]["noise_pub"] + "=").hex(),
                                  "dac2": dac2})
        # Ages with no sends and no pruning: still said.
        async with engine.begin() as conn:
            # No time is kept for it (R8F-AWAYLINK-1): nothing to age.
            cols = {r[0] for r in await conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'away_phones'"))}
            assert "last_link_at" not in cols and "last_link_dac2" in cols
            await conn.execute(text("DELETE FROM away_sends"))

        async def listed() -> dict[str, object]:
            r = (await c.get("/api/away/phones", headers=admin)).json()
            assert all("_pinned" not in x and "_dac2" not in x for x in r["phones"])
            return {x["device_id"]: x["pq"] for x in r["phones"]}

        house_says(True)
        assert await listed() == {pinned["id"]: "protected", old["id"]: "needs_update", fresh["id"]: None}
        house_says(False)  # the house itself doesn't speak DAC2: its own line covers that
        assert set((await listed()).values()) == {None}
        house_says(True, heard=False)
        assert set((await listed()).values()) == {None}
        # A bad event, or one for other keys, records nothing.
        await svc._away_link({"event": "away_link", "device": fresh["id"], "noise": "00" * 32, "dac2": "0"})
        await svc._away_link({"event": "away_link", "device": fresh["id"], "noise": "zz", "dac2": "0"})
        house_says(True)
        assert (await listed())[fresh["id"]] is None
        # Enrolling again (new keys) starts unknown.
        await svc._away_link({"event": "away_link", "device": old["id"],
                              "noise": base64.urlsafe_b64decode(old["body"]["noise_pub"] + "=").hex(), "dac2": "0"})
        assert (await listed())[old["id"]] == "needs_update"
        old = {**old, "body": (await phone(c, base))["body"]}  # new keys
        await enroll(c, old)
        assert (await listed())[old["id"]] is None
