"""Typed chat with AI off does house commands (owner decision 2026-11-28).

Before, a typed message on a house whose AI features are off was refused
before anything ran (``chat.SEND``'s ``_require_ai``), so "announce dinner
is ready" or "set a timer for 5 minutes" typed in the chat, the phone or
away chat did nothing, while the same words by voice worked. Pinned here
(web/backend/api/chat.py ``send_message``, web/backend/away_bridge.py):

* a house command (a router fast path, the answer to the house's own
  question) is done with AI off, its user row and reply stored as with AI
  on, and no model asked;
* a message only the chat model could answer is the 409 ai-off refusal
  (``X-Domovoi-Refusal: ai-off``, detail ``chat.CHAT_AI_OFF_TEXT``) and
  nothing of it is kept: no user row, no title, no chat made for it;
* pictures (home and away) are refused before anything is stored;
* away chat answers the same, its refusal the ERR ``ai_off``;
* a new chat's first reply starts with the AI-off line as its own first
  line, stored in the row (``stats.ai_off_notice``), once a thread: home,
  phone and away read it from the row;
* the thread list and a thread's messages say ``ai_off`` (and the line);
* with AI on nothing changes.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text

from domovoi import admin_auth, ai_features
from domovoi.db.session import SessionLocal
from domovoi.main import app as core_app
from domovoi.tests.auth_testkit import _db  # noqa: F401 — fixture
from domovoi.tests.away_kit import away_db  # noqa: F401 — fixture
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_chat_actions import (  # noqa: F401 — fixtures
    _done,
    _fanned_out,
    _rows,
    _send,
    _texts,
    _thread,
    _web,
    open_gate,
    own_threads,
    rooms,
    web,
)

pytestmark = [requires_db, pytest.mark.asyncio]

OFF = "AI is off on this house, so I can only do house commands, like timers, music and announcements."


def _first(reply: str) -> str:
    """A new chat's first reply with AI off: the line, then the reply."""
    return OFF + "\n\n" + reply


@pytest.fixture
def ai_off():
    with ai_features.override(False):
        yield


@pytest.fixture
def core_up(monkeypatch):
    """The state poll has reached the core: a message no core fast path
    takes is still asked about ("maybe": a plugin's fast path)."""
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})


async def _title(tid: int) -> Any:
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT title FROM chat_threads WHERE id = :t"), {"t": tid})).scalar_one()


async def _timers() -> int:
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT count(*) FROM timers"))).scalar_one()


def _refused(r) -> None:
    assert r.status_code == 409, r.text
    assert r.headers[ai_features.REFUSAL_HEADER] == ai_features.REFUSAL_VALUE
    assert r.json()["detail"] == OFF


# ─── house commands run ───────────────────────────────────────────────────


async def test_the_line_is_the_owners() -> None:
    import web.backend.api.chat as chat_api

    assert chat_api.CHAT_AI_OFF_TEXT == OFF


READ_BACK = "Here's the announcement: dinner is ready. Should I send it to every room?"


async def test_a_typed_announcement_is_read_back_then_broadcast(db_session, web, rooms, ai_off) -> None:
    tid = await _thread()
    async with _web() as c:
        asked = await _send(c, tid, "announce dinner is ready")
        await _fanned_out()
        assert rooms["kitchen"].said == []   # typed: read back first (owner, 2026-11-29)
        done = await _send(c, tid, "yes")
    await _fanned_out()
    assert asked["content"] == _first(READ_BACK)
    assert asked["stats"]["model_role"] == "action" and asked["source"] == "typed"
    assert asked["stats"]["ai_off_notice"] is True
    assert done["content"] == "Broadcasting to the house." and "ai_off_notice" not in done["stats"]
    assert rooms["kitchen"].said == rooms["office"].said == ["dinner is ready"]
    assert web.model_calls == 0
    rows = await _rows(tid)
    assert [(r["role"], r["content"]) for r in rows] == [
        ("user", "announce dinner is ready"), ("assistant", _first(READ_BACK)),
        ("user", "yes"), ("assistant", "Broadcasting to the house.")]


async def test_a_typed_timer_is_set(db_session, web, ai_off) -> None:
    before = await _timers()
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "set a timer for 5 minutes")
    assert done["content"] == _first("Timer set for 5 minutes.") and done["stats"]["model_role"] == "action"
    assert await _timers() == before + 1
    assert web.model_calls == 0 and await _title(tid) is not None


async def test_what_should_i_announce_then_yes(db_session, web, rooms, ai_off, core_up) -> None:
    tid = await _thread()
    async with _web() as c:
        asked = await _send(c, tid, "Announce that")
        told = await _send(c, tid, "Dinner is ready")
        await _fanned_out()
        assert rooms["kitchen"].said == []
        done = await _send(c, tid, "yes")
    await _fanned_out()
    # The line once, on the thread's first reply only.
    assert asked["content"] == _first("What should I announce?")
    assert told["content"] == "Here's the announcement: Dinner is ready. Should I send it to every room?"
    assert done["content"] == "Broadcasting to the house."
    assert "ai_off_notice" not in told["stats"] and "ai_off_notice" not in done["stats"]
    assert rooms["kitchen"].said == ["Dinner is ready"]
    assert web.model_calls == 0
    assert [r["role"] for r in await _rows(tid)] == ["user", "assistant"] * 3


async def test_a_joke_for_everyone_says_ai_is_off_and_announces_nothing(db_session, web, rooms, ai_off) -> None:
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "tell everyone a joke")
    await _fanned_out()
    assert done["content"] == _first(ai_features.off_request_line("tell me a joke"))
    assert all(sat.said == [] for sat in rooms.values())
    assert web.model_calls == 0


async def test_the_houses_own_steps_run(db_session, web, ai_off) -> None:
    """Memory and house facts need no model: answered as with AI on."""
    from web.backend.api import chat_memory

    tid = await _thread()
    async with _web() as c:
        memory = await _send(c, tid, "remember that I like tea")
        facts = await _send(c, tid, "do you record me?")
    assert memory["stats"]["model_role"] == chat_memory.MODEL_ROLE
    assert facts["stats"]["model_role"] == "house_facts"
    # The house's own reply carries the line too, when it is the first.
    assert memory["content"].startswith(OFF + "\n\n") and memory["stats"]["ai_off_notice"] is True
    assert OFF not in facts["content"] and "ai_off_notice" not in facts["stats"]
    assert web.model_calls == 0 and _texts(web) == []


# ─── a model turn is refused and nothing is kept ─────────────────────────


@pytest.mark.parametrize("said", ["tell me a joke", "what is the capital of france?",
                                  "look up the weather in Paris", "how do I add a room?",
                                  "write me a cover letter for a bakery job"])
@pytest.mark.parametrize("up", [False, True], ids=["no-hop", "hop-deferred"])
async def test_a_model_turn_is_refused_and_nothing_is_kept(db_session, web, ai_off, monkeypatch, said, up) -> None:
    import web.backend.api.chat as chat_api

    if up:
        monkeypatch.setattr(chat_api, "get_cached_snapshot", lambda: {"active_rooms": []})
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": said})
    _refused(r)
    assert await _rows(tid) == [] and await _title(tid) is None
    assert web.model_calls == 0


async def test_a_refusal_after_a_command_keeps_the_command(db_session, web, ai_off, core_up) -> None:
    """Only the refused message is taken back; the thread keeps its name."""
    tid = await _thread()
    async with _web() as c:
        await _send(c, tid, "set a timer for 5 minutes")
        title = await _title(tid)
        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "tell me a joke"})
    _refused(r)
    assert [r_["role"] for r_ in await _rows(tid)] == ["user", "assistant"]
    assert title and await _title(tid) == title


@pytest.mark.parametrize("extra", [
    {"images": [{"token": uuid.uuid4().hex, "name": "receipt.jpg"}]},
    {"documents": [{"token": uuid.uuid4().hex}]},
    {"videos": [{"token": uuid.uuid4().hex}]},
    {"revise_draft": 1},
], ids=["picture", "document", "video", "revise"])
async def test_an_attachment_is_refused_before_anything_is_stored(db_session, web, ai_off, extra) -> None:
    tid = await _thread()
    async with _web() as c:
        r = await c.post(f"/api/chat/threads/{tid}/messages",
                         json={"content": "set a timer for 5 minutes", **extra})
    _refused(r)
    assert await _rows(tid) == [] and _texts(web) == []


async def test_a_picture_upload_is_still_refused(db_session, web, ai_off) -> None:
    async with _web() as c:
        r = await c.post("/api/chat/uploads", files={"file": ("a.png", b"x", "image/png")})
    assert r.status_code == 409 and r.headers[ai_features.REFUSAL_HEADER] == ai_features.REFUSAL_VALUE


# ─── the line, once a thread ─────────────────────────────────────────────


async def test_an_old_thread_gets_no_line(db_session, web, core_up) -> None:
    """A thread with replies from before AI was turned off: its next reply
    is the house's alone (the page's notice says AI is off)."""
    tid = await _thread()
    async with _web() as c:
        await _send(c, tid, "tell me a joke")
        with ai_features.override(False):
            done = await _send(c, tid, "set a timer for 5 minutes")
    assert done["content"] == "Timer set for 5 minutes." and "ai_off_notice" not in done["stats"]


async def test_a_refused_first_message_then_a_command_gets_the_line(db_session, web, ai_off, core_up) -> None:
    """The refusal is the line itself and keeps nothing, so the command
    after it is still the chat's first reply."""
    tid = await _thread()
    async with _web() as c:
        _refused(await c.post(f"/api/chat/threads/{tid}/messages", json={"content": "tell me a joke"}))
        done = await _send(c, tid, "set a timer for 5 minutes")
    assert done["content"] == _first("Timer set for 5 minutes.")
    rows = await _rows(tid)
    assert sum(OFF in (r["content"] or "") for r in rows) == 1


async def test_the_line_is_never_added_twice(db_session, web, ai_off) -> None:
    import web.backend.api.chat as chat_api

    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "set a timer for 5 minutes")
    row = await chat_api._assistant_row(tid, row_id=done["id"])
    again = await chat_api._ai_off_first_reply(tid, row)
    assert again["content"] == _first("Timer set for 5 minutes.")
    assert [r["content"] for r in await _rows(tid) if r["role"] == "assistant"] == [again["content"]]


async def test_the_list_and_messages_say_ai_is_off(db_session, web, ai_off) -> None:
    tid = await _thread()
    async with _web() as c:
        threads = (await c.get("/api/chat/threads")).json()
        messages = (await c.get(f"/api/chat/threads/{tid}/messages")).json()
        with ai_features.override(True):
            on = (await c.get("/api/chat/threads")).json()
            on_messages = (await c.get(f"/api/chat/threads/{tid}/messages")).json()
    for body in (threads, messages):
        assert body["ai_off"] is True and body["ai_off_notice"] == OFF
    for body in (on, on_messages):
        assert body["ai_off"] is False and body["ai_off_notice"] is None


# ─── with AI on nothing changes ───────────────────────────────────────────


async def test_with_ai_on_the_model_answers_and_commands_still_run(db_session, web, core_up) -> None:
    tid = await _thread()
    async with _web() as c:
        joke = await _send(c, tid, "tell me a joke")
        timer = await _send(c, tid, "set a timer for 5 minutes")
    assert joke["content"] == "From the model." and joke["stats"]["model_role"] == "chat"
    assert timer["content"] == "Timer set for 5 minutes."
    assert "ai_off_notice" not in joke["stats"] and "ai_off_notice" not in timer["stats"]
    assert web.model_calls == 1


async def test_with_ai_on_a_first_command_has_no_line(db_session, web) -> None:
    tid = await _thread()
    async with _web() as c:
        done = await _send(c, tid, "set a timer for 5 minutes")
    assert done["content"] == "Timer set for 5 minutes." and "ai_off_notice" not in done["stats"]


# ─── away chat ────────────────────────────────────────────────────────────


@pytest.fixture
def away_house(away_db, monkeypatch, rooms, web):  # noqa: F811
    """A claimed house with away chat on: ``send(text, picture=...)`` is
    the bridge's answer lines to a phone's chat.send."""
    from domovoi.away import keys as away_keys
    from domovoi.friend_houses import service as svc
    from domovoi.tests.away_kit import claimed, enroll, phone
    from web.backend.api import away as away_api

    core_app.dependency_overrides.pop(admin_auth.require_device_after_setup, None)

    async def tell(_request):
        return True

    async def state(_device):
        return "ready", None

    monkeypatch.setattr(away_api, "tell_core", tell)
    monkeypatch.setattr(away_api, "core_state", state)
    monkeypatch.setitem(away_api._CORE, "heard", True)  # a core that has answered (R8-DAC2-1 web)
    monkeypatch.setattr(svc, "sys", SimpleNamespace(platform="linux"))
    away_keys.reset_bridge_secret()
    secret = away_keys.bridge_secret()
    yield SimpleNamespace(secret=secret, claimed=claimed, enroll=enroll, phone=phone, api=away_api)
    away_keys.reset_bridge_secret()


async def _away_send(h, said: str, *, picture: bytes = b"") -> tuple[list[dict[str, Any]], str]:
    import base64
    import hashlib

    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import lines

    request: dict[str, Any] = {"op": "chat.send", "chat_id": None, "client_id": str(uuid.uuid4()), "text": said}
    if picture:
        request["picture"] = {"type": "jpeg", "size": len(picture), "sha256": hashlib.sha256(picture).hexdigest()}
    async with web_client() as c:
        base, _admin, _token = await h.claimed(c)
        p = await h.phone(c, base)
        await h.enroll(c, p)
        body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(), "request": request,
                "picture": base64.b64encode(picture).decode() if picture else ""}
        r = await c.post("/api/away/bridge", json=body, headers={**base, h.api.BRIDGE_HEADER: h.secret})
        assert r.status_code == 200, r.text
    await _fanned_out()
    return lines(r.content), p["id"]


async def _phone_threads(device_id: str) -> int:
    async with SessionLocal() as s:
        return (await s.execute(text("SELECT count(*) FROM chat_threads WHERE owner_device_id = :d"),
                                {"d": device_id})).scalar_one()


async def test_away_a_timer_is_set(away_house, web, ai_off) -> None:
    out, _device = await _away_send(away_house, "set a timer for 5 minutes")
    assert out[0]["k"] == "resp", out
    assert out[-1]["b"]["type"] == "done"
    assert out[-1]["b"]["message"]["content"] == _first("Timer set for 5 minutes.")
    # The streamed words say it too (the wire's own delta events).
    said = "".join(o["b"].get("text", "") for o in out if o.get("b", {}).get("type") == "delta")
    assert said == _first("Timer set for 5 minutes."), out
    assert web.model_calls == 0


async def test_away_an_announcement_is_read_back(away_house, web, rooms, ai_off) -> None:
    # Away is typed: read back first (owner, 2026-11-29); the yes is
    # test_a_typed_announcement_is_read_back_then_broadcast's.
    out, _device = await _away_send(away_house, "announce dinner is ready")
    assert out[-1]["b"]["type"] == "done"
    assert out[-1]["b"]["message"]["content"] == _first(READ_BACK)
    assert rooms["kitchen"].said == []


async def test_away_a_model_turn_is_ai_off_and_no_chat_is_made(away_house, web, ai_off, core_up) -> None:
    out, device = await _away_send(away_house, "tell me a joke")
    assert out == [{"k": "err", "b": {"code": "ai_off", "detail": OFF}, "end": True}]
    assert await _phone_threads(device) == 0
    assert web.model_calls == 0


async def test_away_list_and_history_say_ai_is_off(away_house, web, ai_off) -> None:
    """chat.list and chat.history carry ``ai_off`` and ``ai_off_notice``,
    the same values as the home routes; with AI on, false and null."""
    from domovoi.friend_houses.noise import public_bytes
    from domovoi.tests.auth_testkit import web_client
    from domovoi.tests.away_kit import lines

    h = away_house
    async with web_client() as c:
        base, _admin, _token = await h.claimed(c)
        p = await h.phone(c, base)
        await h.enroll(c, p)

        async def ask(request: dict[str, Any]) -> list[dict[str, Any]]:
            body = {"device_id": p["id"], "noise_pub": public_bytes(p["noise"]).hex(), "request": request,
                    "picture": ""}
            r = await c.post("/api/away/bridge", json=body, headers={**base, h.api.BRIDGE_HEADER: h.secret})
            assert r.status_code == 200, r.text
            return lines(r.content)

        async def resp(request: dict[str, Any]) -> dict[str, Any]:
            out = await ask(request)
            assert len(out) == 1 and out[0]["k"] == "resp" and out[0]["end"] is True, out
            return out[0]["b"]

        sent = await ask({"op": "chat.send", "chat_id": None, "client_id": str(uuid.uuid4()),
                          "text": "set a timer for 5 minutes"})
        assert sent[-1]["b"]["type"] == "done", sent
        await _fanned_out()
        listed = await resp({"op": "chat.list"})
        chat_id = listed["threads"][0]["id"]
        history = await resp({"op": "chat.history", "chat_id": chat_id})
        with ai_features.override(True):
            on_listed = await resp({"op": "chat.list"})
            on_history = await resp({"op": "chat.history", "chat_id": chat_id})
    for body in (listed, history):
        assert body["ai_off"] is True and body["ai_off_notice"] == OFF
    for body in (on_listed, on_history):
        assert body["ai_off"] is False and body["ai_off_notice"] is None
    # person_id (V133): whose chats the list is for.
    assert set(listed) == {"threads", "next", "ai_off", "ai_off_notice", "person_id"}
    # lookup_cards (1.6.0): this house answers a lookup card's buttons from away.
    assert set(history) == {"thread", "messages", "more", "ai_off", "ai_off_notice", "lookup_cards", "person_id"}


async def test_away_a_picture_is_refused_before_it_is_stored(away_house, web, ai_off, tmp_path, monkeypatch) -> None:
    import web.backend.api.chat as chat_api

    monkeypatch.setattr(chat_api, "UPLOADS_DIR", tmp_path / "chat_uploads")
    out, device = await _away_send(away_house, "what is this?", picture=b"\xff\xd8\xff\xe0" + b"x" * 64)
    assert out == [{"k": "err", "b": {"code": "ai_off", "detail": OFF}, "end": True}]
    assert not (tmp_path / "chat_uploads").exists() or not list((tmp_path / "chat_uploads").iterdir())
    assert await _phone_threads(device) == 0
