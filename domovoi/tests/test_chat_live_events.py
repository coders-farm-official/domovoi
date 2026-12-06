"""The two live events every socket gets carry no chat content
(PRIVATE-CHATS.md §2.4, the 1.5.0 leak fixes):

* ``chat.changed``: an opaque digest that moves when any chat changes,
  never the house's thread count, a time or an id;
* ``help_deliveries.changed``: never a chat's title (the kind only, for
  the apps' notification), the rest read over HTTP.
"""

from __future__ import annotations

import json
import re
import uuid

import pytest
from sqlalchemy import text

from domovoi.tests.conftest import requires_db
from web.backend import realtime


@requires_db
@pytest.mark.asyncio
async def test_the_chat_event_is_content_free_and_still_moves() -> None:
    from domovoi.db.session import session_scope

    before = await realtime._snapshot_chat()
    assert set(before) == {"changed"}
    assert re.fullmatch(r"[0-9a-f]{16}", before["changed"])
    async with session_scope() as s:
        tid = (await s.execute(text("INSERT INTO chat_threads (title) VALUES ('Secret plans') RETURNING id"))
               ).scalar_one()
        count = (await s.execute(text("SELECT COUNT(*) FROM chat_threads"))).scalar_one()
        await s.commit()
    try:
        after = await realtime._snapshot_chat()
        assert after != before, "a new chat must move the digest (clients refetch on it)"
        # Only the opaque digest: no title, no count, no id, no time.
        assert set(after) == {"changed"} and re.fullmatch(r"[0-9a-f]{16}", after["changed"])
        assert "Secret" not in json.dumps(after) and count and tid
    finally:
        async with session_scope() as s:
            await s.execute(text("DELETE FROM chat_threads WHERE id = :t"), {"t": tid})
            await s.commit()
    assert await realtime._snapshot_chat() != after


@requires_db
@pytest.mark.asyncio
async def test_a_rename_archive_or_share_moves_the_digest_without_reordering() -> None:
    """F-036: renaming a chat bumped no count, time or id, so no
    chat.changed went out and every other open rail kept the old name.
    The digest folds in each thread's title and flags; updated_at (the
    rail's order) is left alone."""
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        tid = (await s.execute(text("INSERT INTO chat_threads (title) VALUES ('Old name') RETURNING id"))
               ).scalar_one()
        await s.commit()
    try:
        seen = [await realtime._snapshot_chat()]
        for change in ("title = 'New name'", "archived = true", "shared = true", "internet_allowed = true"):
            async with session_scope() as s:
                stamp = (await s.execute(text("SELECT updated_at FROM chat_threads WHERE id = :t"),
                                         {"t": tid})).scalar_one()
                await s.execute(text(f"UPDATE chat_threads SET {change} WHERE id = :t"), {"t": tid})
                await s.commit()
            now = await realtime._snapshot_chat()
            assert now not in seen, change
            assert "New name" not in json.dumps(now)
            seen.append(now)
            async with session_scope() as s:
                assert (await s.execute(text("SELECT updated_at FROM chat_threads WHERE id = :t"),
                                        {"t": tid})).scalar_one() == stamp
    finally:
        async with session_scope() as s:
            await s.execute(text("DELETE FROM chat_threads WHERE id = :t"), {"t": tid})
            await s.commit()


def test_renaming_leaves_the_rails_order_alone() -> None:
    """The fix is in the digest, not a bumped updated_at: the rail is by
    updated_at, and a rename must not move a chat to the top."""
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "web" / "backend" / "api" / "chat.py").read_text(encoding="utf-8")
    patch = src[src.index("async def patch_thread"):]
    patch = patch[:patch.index("\nasync def ", 10) if "\nasync def " in patch[10:] else len(patch)]
    assert "updated_at" not in patch.split("_notify_chat")[0]


@requires_db
@pytest.mark.asyncio
async def test_the_deliveries_push_never_carries_a_chat_title() -> None:
    from domovoi.db.session import session_scope

    secret = "Photos: the surprise party " + uuid.uuid4().hex[:6]
    help_secret = "Help: my private question " + uuid.uuid4().hex[:6]
    async with session_scope() as s:
        pid = (await s.execute(text("INSERT INTO people (name) VALUES (:n) RETURNING id"),
                               {"n": "Test " + uuid.uuid4().hex[:6]})).scalar_one()
        ids = []
        for title in (secret, help_secret):
            tid = (await s.execute(text("INSERT INTO chat_threads (title, person_id) VALUES (:t, :p) RETURNING id"),
                                   {"t": title, "p": pid})).scalar_one()
            did = (await s.execute(text(
                "INSERT INTO help_deliveries (person_id, thread_id, title) VALUES (:p, :t, :ti) RETURNING id"),
                {"p": pid, "t": tid, "ti": title})).scalar_one()
            ids.append((tid, did))
        await s.commit()
    try:
        rows = await realtime._snapshot_help_deliveries()
        ours = {r["id"]: r for r in rows if r["id"] in {d for _, d in ids}}
        assert len(ours) == 2
        flat = json.dumps(rows)
        assert "surprise" not in flat and "private question" not in flat
        photo, helped = ours[ids[0][1]], ours[ids[1][1]]
        assert photo["title"] == realtime.HELP_DELIVERIES_PHOTOS_TITLE
        assert helped["title"] == ""
        # What the 1.4.x / 1.5.0 apps need to post from the push.
        for r in (photo, helped):
            assert set(r) == {"id", "person_id", "thread_id", "title", "created_at"}
            assert r["person_id"] == pid
    finally:
        async with session_scope() as s:
            for tid, _ in ids:
                await s.execute(text("DELETE FROM chat_threads WHERE id = :t"), {"t": tid})
            await s.execute(text("DELETE FROM people WHERE id = :p"), {"p": pid})
            await s.commit()


def test_the_module_docs_say_what_the_two_events_carry() -> None:
    doc = realtime.__doc__ or ""
    assert "Content-free" in doc and "never the chat's" in " ".join(doc.split())
