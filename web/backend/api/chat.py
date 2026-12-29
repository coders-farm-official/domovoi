"""Text-chat web API — the dashboard's ``/api/chat`` surface.

Claude-desktop-style threads (V007: ``chat_threads`` / ``chat_messages``)
answered directly by the local Ollama over ``clients/ollama.chat_stream``.
Deliberately independent of the voice pipeline's chat mode (Letta, per-room
sessions); ``chat_threads.letta_agent_id`` is the parked bridge for backing
a thread with a stateful agent later.

Send flow (``POST /threads/{id}/messages``): persist the user row, then
stream the assistant reply as **SSE** (``text/event-stream`` — ``delta``
events per token chunk, one final ``done`` event carrying the persisted
message). The full assistant row is written when the stream ends, so an
interrupted stream loses nothing but the tail. Vision: a message carrying
image uploads is answered by ``ollama_vision_model`` instead of the QA
model; images ride base64 in the Ollama chat payload. A message with
images whose vision model isn't installed (or isn't set) is answered at
once with a plain refusal and no Ollama call (:func:`send_message`).
Every call opens with the same system message
(``ollama.chat_system_prompt``): the model answers as Domovoi, this
household's assistant, with the thread's person's profile when the thread
has one; a call carrying pictures adds how to read them and keeps the
vision model's own Modelfile instructions, and its history is cut to the
vision context window (:func:`_fit_history`).

Failures (:func:`_failure`): whatever stopped a reply — the model missing,
Ollama unreachable or too slow, any other error it reported — reaches the
user as a plain sentence with a machine-readable code (``event: error``
``{detail, code, model}``, kept on the row as ``error`` plus
``stats.error_code``). The exception itself goes to the server log only:
its text names internal hosts, ports and library help URLs.

Uploads land in ``~/.domovoi/chat_uploads/<token><ext>`` (token = uuid hex,
server-generated — the client never names files here) and are referenced
from ``chat_messages.images`` as ``[{token, name}]``. The model gets each
picture upright and at most 1280 px on its long edge (:func:`_vision_bytes`),
from a copy kept beside the upload as ``<token>-1280.jpg|.png``; a call
that carries pictures also sends ``think: false`` and the vision context
window (``ollama_vision_num_ctx``).

Thread/message writes are DEVICE tier (REV-1): a valid ``X-Device-Token``
or an admin Bearer, with the pre-setup LAN grace kept. Thread history
contains only what the user typed here, but it is the household's
conversation all the same, and the send verb spends the box's model time.
READING it is device tier too (owner decision 2026-09-26: household
speech and personal content are for paired devices only): the thread list
(titles and the last-message snippet are message text), a thread's
messages and the images staged into them take the read half of the gate,
``require_device_read`` — the household token or an admin Bearer, the
dashboard cookie, or ``?device_token=`` for the ``<img src>`` an upload is
rendered through. The model picker stays open; it lists models, not
anything anybody said. Mutations fire
``chat_changed`` NOTIFY → the ``chat.changed`` WS event so a second open
dashboard's thread list stays fresh.

Voice turns (V025): the app's chat mic sends a recording to
``POST /threads/{id}/voice``, which this process hands to the core's
``POST /v1/phone/voice`` (domovoi/phone_voice.py) with the caller's
credentials — the core answers it like a satellite turn and writes both
rows itself, ``source = 'voice'``, the user row carrying who voice
identification heard (``speaker_person_id`` / ``speaker_confidence``).
Every row read out says its ``source``; a voice row adds the speaker's
name and whether the match was clear (``speaker_confident``).

House commands typed into a chat (1.5.0): before any model is asked, a
typed message that is a house command ("announce dinner is ready", "set a
timer", a reply to a question the house just asked) goes to the core's
``POST /v1/phone/text`` (domovoi/phone_voice.py ``run_phone_text_turn``),
the chat mic's turn without speech, with the caller's credentials. The
core routes it through the router's fast tiers only (never a model) as
this device's phone turn in this thread and writes the reply row
(``stats.model_role = 'action'``, never retryable); a core that is down,
busy or refusing gets a fixed line, never the model. The chat's
own steps that must win come first (memory, house facts, the owner joke,
drafts and print, the photo search); see "House commands typed into the
chat" above :func:`send_voice` for the rules.

History and titles (V034, assistant plan part 7): a thread is titled
with the first five words of its first message, then, once a reply has
finished, by the chat model in the background (:func:`_write_title`); a
name a person gave it (``PATCH`` with a title: ``title_by_user``) is never
written over. ``GET /threads?q=`` searches titles and messages;
``archived`` moves a thread to the archived list and back; ``POST
.../retry`` ("try again") answers the last question again in place of
its reply. A reply that didn't see the whole thread says where its view
began (``stats.window_from_id``), for the app's window divider.

Message details (V017): an assistant row keeps ``stats`` — Ollama's token
counts and durations for the reply, the server's own first-token and wall
times, how much of the thread was sent as context and which model setting
answered (:func:`_reply_stats`). A user row keeps the ``device_id`` of the
device that sent it — since 1.5.0 the one its device KEY resolved to
(domovoi/chat_access.py), never an id the caller names — and reads join
``devices`` for its current name. Reads never return the stored id (1.5.0,
L39 of the 2026-11 review): a row says ``mine`` instead — true when it was
sent from the caller's own device.

Private chats (1.5.0, V086): every route here goes through
:mod:`domovoi.chat_access` (who may see, read, write, share and delete a
thread); docs/SECURITY_PRIVACY.md "Private chats".
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import io
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Literal, NoReturn, Optional

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Path as PathParam, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import model_place
from domovoi import (ai_features, chat_access, chat_titles, egress, executors, house_facts, image_safety, live_env,
                     lookup_answer, uncertainty)
from domovoi.admin_auth import (
    request_is_guest,
    require_device,
    require_device_media,
    require_device_read,
)
from domovoi.chat_access import VIEWER, Action, Viewer
from domovoi import llm_endpoint
from domovoi.clients import ollama as ollama_client
from domovoi.help_desk import admin_tasks as help_admin_tasks
from domovoi.help_desk import answer as help_answer
from domovoi.help_desk import delivery as help_delivery
from domovoi.config import settings as core_settings
from domovoi.profile_context import build_profile_prefix
# The router's pure planning (plan_route, goes_to_the_tool_model) for the
# typed send's house-command hop. Imported here, at load: the web process's
# import guard (plugin_host) refuses a domovoi.* import made later.
from domovoi import off_switches, router as core_router
from domovoi import typed_chat
from domovoi.handlers.shared import house_names
from domovoi.away import keys as away_keys
from domovoi.signin_first import SignInBeforeBodyRoute
from domovoi.voice_identifier import speaker_is_confident
from domovoi.doc_qa import headsup as _headsup
from web.backend.api import chat_doc_jobs as _jobs
from web.backend.api import chat_documents as _docs
from web.backend.api import chat_letters as _letters
from domovoi.doc_qa import letter as _letter
from web.backend.api import chat_drafts as _drafts
from web.backend.api import chat_videos as _videos
from web.backend.api import chat_media as _media
from domovoi.media_understanding import ask as _ask
from web.backend.api import chat_memory
from web.backend.api.devices import valid_device_id
from web.backend.db import session_scope
from web.backend.domovoi_client import auth_forward_headers, domovoi_url, get_cached_snapshot

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"], route_class=SignInBeforeBodyRoute)

DEVICE = [Depends(require_device)]
READ = [Depends(require_device_read)]

#: "Stop this reply" for a reply the house itself is reading to its end
#: (away chat, web/backend/away_bridge.py): the task driving the reply sets
#: an Event here; once it is set, the model's stream ends at its next piece
#: and the reply is stored with what it had, as one cut short. Unset (the
#: home routes), nothing changes.
REPLY_STOP: contextvars.ContextVar[asyncio.Event | None] = contextvars.ContextVar(
    "chat_reply_stop", default=None)


def _require_ai() -> None:
    """A message to the model, or a picture for one, while the household's
    AI features are off (Settings → Chat & AI → Models, domovoi/ai_features.py): the 409
    ai-off refusal, before anything is stored or Ollama is asked. Reading
    the threads already there stays open."""
    if ai_features.turned_off():
        raise ai_features.http_exception("chat")


#: The typed chat's answer, while AI is off, to a message only the chat
#: model could answer (the 409 ai-off refusal's ``detail``). A house
#: command (a router fast path, or the answer to the house's own question)
#: is still done: :func:`send_message`. The same sentence is the notice
#: every chat view shows while AI is off (web/static/chat.jsx), and the
#: first line of a new chat's first reply (:func:`_ai_off_first_reply`).
CHAT_AI_OFF_TEXT = ("AI is off on this house, so I can only do house commands, "
                    "like timers, music and announcements.")


def refuse_ai_off() -> NoReturn:
    """The typed chat's AI-off refusal: 409, ``X-Domovoi-Refusal: ai-off``
    (what the apps and the away bridge's ``ai_off`` read), detail
    :data:`CHAT_AI_OFF_TEXT`."""
    raise ai_features.http_exception("chat", detail=CHAT_AI_OFF_TEXT)


def ai_off_fields() -> dict[str, Any]:
    """What the thread list and a thread's messages say about the AI
    switch, for the apps' notice: ``ai_off`` (bool) and ``ai_off_notice``
    (:data:`CHAT_AI_OFF_TEXT` while AI is off, else null)."""
    off = ai_features.turned_off() and not off_switches.unreached()
    return {"ai_off": off, "ai_off_notice": CHAT_AI_OFF_TEXT if off else None}


def is_ai_off_refusal(exc: BaseException) -> bool:
    """Whether ``exc`` is an AI-off refusal (:func:`refuse_ai_off`, or any
    ``ai_features.http_exception``)."""
    return (isinstance(exc, HTTPException) and exc.status_code == 409
            and (exc.headers or {}).get(ai_features.REFUSAL_HEADER) == ai_features.REFUSAL_VALUE)


# Sending to the model: device tier, and AI features on. A typed message
# (send_message) is DEVICE: it checks the switch itself, after the house's
# own steps and its router hop.
SEND = [Depends(require_device), Depends(_require_ai)]

UPLOADS_DIR = Path.home() / ".domovoi" / "chat_uploads"
_UPLOAD_EXTS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})
_MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_MAX_IMAGES_PER_MESSAGE = 4
# How much history rides along to the model per turn (messages, not tokens —
# local models have modest contexts; the UI shows everything from the DB).
_HISTORY_LIMIT = 30
# The longest edge a picture reaches the model with. A CPU benchmark of
# vision models (2026-10-11/12, owner-approved 2026-10-12) found a 12 MP
# phone photo sent as it is fills a 4096-token context on its own (the
# reply stopped after ~60 tokens) and can take minutes to read on a CPU. At
# 1280 px a picture is ~1.1k tokens, and the default model still read the
# screenshots, receipts and charts in the test.
_VISION_MAX_EDGE = 1280
# What one picture at that size costs in the vision model's context: ~1.1k
# tokens measured (config.ollama_vision_num_ctx); qwen3-vl reads a 32 px
# square per token, 40 x 30 for a 1280 x 960 photo.
_PICTURE_TOKENS = 1200
# Room kept in the vision window for the reply when the thread's history is
# cut to fit (_fit_history), when the reply has no cap
# (ollama_chat_num_predict 0); with one, the cap is the room kept.
_REPLY_RESERVE_TOKENS = 1024
# What a reply stopped by ollama_chat_num_predict ends with: the text it
# had, "…", and this, so it reads as stopped rather than broken off.
CUT_OFF_NOTE = "\n\n*Stopped here: this reply reached the chat's length limit.*"
_EXIF_ORIENTATION = 0x0112

_TOKEN_RE = re.compile(r"^[0-9a-f]{32}\Z")


async def _notify_chat(s: Any, what: str) -> None:
    await s.execute(text("SELECT pg_notify('chat_changed', :w)"), {"w": what})


# ─── Threads ────────────────────────────────────────────────────────────────
class ThreadCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    # Private to this device (the default for a caller with a device key)
    # or shared with the household (the default without one, and always on
    # a shared screen). chat_access.new_thread has the rule.
    shared: Optional[bool] = None


class ThreadPatch(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    archived: Optional[bool] = None
    # The header chip: "Allow in this chat" on or off (V037).
    internet_allowed: Optional[bool] = None
    # "Share with household" on or off: the owning device or an admin.
    shared: Optional[bool] = None


_THREAD_COLUMNS = (
    "t.id, t.title, t.archived, t.title_by_user, t.created_at, t.updated_at, "
    "t.internet_allowed, t.used_internet"
)


async def _select_threads(
    s: Any, viewer: Viewer, where: list[str], params: dict[str, Any], *,
    match_col: str = "NULL::text AS match_content", limit: str = "",
) -> list[dict[str, Any]]:
    """Thread rows as the list gives them, each with its access fields
    (chat_access.flags) and, for an admin, the owning device's name."""
    flags = await chat_access.thread_flags_sql(s, "t")
    rows = (
        await s.execute(
            text(
                f"""
                SELECT {_THREAD_COLUMNS},
                       COUNT(m.id) AS message_count,
                       (SELECT LEFT(content, 120) FROM chat_messages
                         WHERE thread_id = t.id ORDER BY id DESC LIMIT 1) AS last_snippet,
                       {flags},
                       {match_col}
                  FROM chat_threads t
                  LEFT JOIN chat_messages m ON m.thread_id = t.id
                 WHERE {' AND '.join(where) or 'TRUE'}
                 GROUP BY t.id
                 ORDER BY t.updated_at DESC
                 {limit}
                """
            ),
            params,
        )
    ).mappings().all()
    return [_thread_json(r, viewer) for r in rows]


def _thread_json(r: Any, viewer: Viewer) -> dict[str, Any]:
    d = {k: v for k, v in dict(r).items() if not k.startswith("ca_")}
    d |= chat_access.flags(viewer, chat_access.thread_from_row(r))
    d["owner_name"] = r.get("ca_owner_name") if viewer.admin else None
    for key in ("created_at", "updated_at"):
        if d.get(key) is not None and not isinstance(d[key], str):
            d[key] = d[key].isoformat()
    return d


async def _one_thread(s: Any, thread_id: int, viewer: Viewer) -> dict[str, Any]:
    rows = await _select_threads(s, viewer, ["t.id = :tid"], {"tid": thread_id})
    if not rows:
        raise HTTPException(status_code=404, detail=chat_access.THREAD_NOT_FOUND)
    rows[0].pop("match_content", None)
    return rows[0]


# The longest search a client may send, and the most threads it returns.
_SEARCH_MAX_CHARS = 200
_SEARCH_LIMIT = 100
# Characters of a matching message shown around the match.
_MATCH_CONTEXT = 40


def _like_pattern(q: str) -> str:
    """``q`` as an ILIKE pattern that matches it anywhere, literally: its
    own ``%``, ``_`` and backslash are escaped (with ``ESCAPE``)."""
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# The ILIKE escape character, as SQL (a backslash in a string literal).
_LIKE_ESCAPE = "ESCAPE '\\'"


def match_snippet(content: str | None, q: str) -> str | None:
    """The words around the first place ``q`` appears in ``content`` (case
    ignored), with "…" where it was cut; None when it isn't there."""
    if not content or not q:
        return None
    flat = " ".join(content.split())
    at = flat.lower().find(q.lower())
    if at < 0:
        return None
    start = max(0, at - _MATCH_CONTEXT)
    end = min(len(flat), at + len(q) + _MATCH_CONTEXT)
    return ("…" if start > 0 else "") + flat[start:end].strip() + ("…" if end < len(flat) else "")


@router.get("/threads", dependencies=READ)
async def list_threads(
    archived: Optional[bool] = Query(
        None,
        description="true: the archived threads; false: the others. Without a search the default is false; "
                    "a search (`q`) looks in both unless this says which.",
    ),
    q: Optional[str] = Query(
        None, max_length=_SEARCH_MAX_CHARS,
        description="Search: threads whose title or any message contains this (case ignored), newest first, "
                    "at most 100, each with `match_snippet` (the words around the first match in a message).",
    ),
    scope: Literal["mine", "all"] = Query(
        "mine",
        description="mine (the default, for everyone): this device's chats and the shared ones. all: every "
                    "chat in the house, for an admin only (403 `admin_required` otherwise).",
    ),
    viewer: Viewer = VIEWER,
) -> dict[str, Any]:
    """The threads this caller may see (domovoi/chat_access.py), newest
    first, each with ``shared``, ``mine``, ``can_write``, ``can_share``,
    ``can_delete``, ``admin_view`` and ``owner_name`` (the owning device's
    name, for an admin; else null). Also ``ai_off`` and ``ai_off_notice``
    (:func:`ai_off_fields`): the line the apps show at the top of a chat
    while AI is off."""
    if scope == "all" and not viewer.admin:
        raise chat_access.ADMIN_REQUIRED.http()
    query = (q or "").strip()
    where: list[str] = []
    params: dict[str, Any] = {}
    if archived is not None or not query:
        where.append("t.archived = :arch")
        params["arch"] = bool(archived)
    match_col = "NULL::text AS match_content"
    limit = ""
    if query:
        params["pat"] = _like_pattern(query)
        where.append(
            f"(t.title ILIKE :pat {_LIKE_ESCAPE} OR EXISTS (SELECT 1 FROM chat_messages mm "
            f"WHERE mm.thread_id = t.id AND mm.content ILIKE :pat {_LIKE_ESCAPE}))"
        )
        match_col = (
            "(SELECT content FROM chat_messages mm WHERE mm.thread_id = t.id "
            f"AND mm.content ILIKE :pat {_LIKE_ESCAPE} ORDER BY mm.id DESC LIMIT 1) AS match_content"
        )
        limit = f"LIMIT {_SEARCH_LIMIT}"
    async with session_scope() as s:
        # Only the threads this caller may see, and so only their
        # snippets and search matches (chat_access).
        visible, vparams = await chat_access.visible_sql(s, "t", viewer, scope=scope)
        where.append(visible)
        params |= vparams
        rows = await _select_threads(s, viewer, where, params, match_col=match_col, limit=limit)
    out = []
    for d in rows:
        match = d.pop("match_content", None)
        if query:
            d["match_snippet"] = match_snippet(match, query)
        out.append(d)
    return {"threads": out, **ai_off_fields()}


@router.post("/threads", dependencies=DEVICE)
async def create_thread(body: ThreadCreate, viewer: Viewer = VIEWER) -> dict[str, Any]:
    title = chat_titles.plain_title(body.title) or None
    owner, shared = chat_access.new_thread(viewer, body.shared)
    async with session_scope() as s:
        cols, vals, extra = await chat_access.create_columns(s, owner, shared, follow=True)
        row = (
            await s.execute(
                text(
                    f"""
                    INSERT INTO chat_threads (title, title_by_user{cols}) VALUES (:t, :by{vals})
                    RETURNING id, title, archived, title_by_user, created_at, updated_at,
                              internet_allowed, used_internet
                    """
                ),
                # A thread made with a name was named by whoever made it.
                {"t": title, "by": title is not None, **extra},
            )
        ).mappings().first()
        if (body.title or "").startswith(help_delivery.TITLE_PREFIX):
            # A help chat ("ask Domovoi"): its title is final (chat history's
            # title job leaves it; V034's column, when it is there).
            await help_delivery.mark_title_kept(s, row["id"])
        await _notify_chat(s, "thread-created")
        await s.commit()
        return await _one_thread(s, row["id"], viewer)


@router.patch("/threads/{thread_id}", dependencies=DEVICE)
async def patch_thread(thread_id: int, body: ThreadPatch, viewer: Viewer = VIEWER) -> dict[str, Any]:
    """Rename and/or archive a thread, its internet chip, or share it with
    the household (``shared``). A title set here is the person's
    (``title_by_user``): the model's title job never writes over it. A
    blank title is refused (400). Answers the thread as the list gives it.

    Sharing is the owning device's or an admin's (403 ``not_yours``);
    renaming, archiving and the chip are a write (an admin can't write in
    another device's private chat: 403 ``admin_read_only``); 404 for a
    chat the caller can't see, the body a missing one gets. A shared
    screen's chats stay shared (409 ``shared_screen``). The switch waits
    for a send that started before it (chat_access: the row lock)."""
    sets, params = [], {"id": thread_id}
    if body.title is not None:
        title = chat_titles.plain_title(body.title)
        if not title:
            raise HTTPException(status_code=400, detail="a title can't be empty")
        sets.append("title = :t")
        sets.append("title_by_user = true")
        params["t"] = title
    if body.archived is not None:
        sets.append("archived = :a")
        params["a"] = body.archived
    if body.internet_allowed is not None:
        sets.append("internet_allowed = :ia")
        params["ia"] = body.internet_allowed
    if not sets and body.shared is None:
        raise HTTPException(status_code=400, detail="nothing to change")
    what = "thread-patched"
    async with session_scope() as s:
        if body.shared is not None:
            thread = await chat_access.thread_for(s, thread_id, viewer, Action.SHARE, lock=True)
            if sets:
                await chat_access.thread_for(s, thread_id, viewer, Action.WRITE, lock=False)
            if await chat_access.set_shared(s, thread, body.shared):
                what = "thread-shared" if body.shared else "thread-unshared"
        else:
            await chat_access.thread_for(s, thread_id, viewer, Action.WRITE)
        if sets:
            r = await s.execute(
                text(f"UPDATE chat_threads SET {', '.join(sets)} WHERE id = :id"),
                params,
            )
            if r.rowcount == 0:
                raise HTTPException(status_code=404, detail="thread not found")
        await _notify_chat(s, what)
        await s.commit()
        # Whoever may patch a thread may still read it afterwards (only its
        # device or an admin can unshare it).
        out = await _one_thread(s, thread_id, viewer)
    if body.title is not None:
        # A model title still being written would only be thrown away.
        cancel_title_job(thread_id)
    return {"ok": True} | out


@router.delete("/threads/{thread_id}", dependencies=DEVICE)
async def delete_thread(thread_id: int, viewer: Viewer = VIEWER) -> dict[str, Any]:
    """Delete a thread and its messages (CASCADE). Upload files referenced by
    the thread are removed too when no other message references them."""
    async with session_scope() as s:
        await chat_access.thread_for(s, thread_id, viewer, Action.DELETE, lock=True)
        rows = (
            await s.execute(
                text("SELECT images FROM chat_messages WHERE thread_id = :id AND images IS NOT NULL"),
                {"id": thread_id},
            )
        ).scalars().all()
        doc_tokens = {d.get("token") for d in await _docs.thread_documents(thread_id, s)}
        # Its videos' files (a job still under way); their text goes by CASCADE.
        video_files = await _videos.thread_tokens(s, thread_id)
        # Its long-document jobs stop first (their rows go with the thread).
        await _jobs.cancel_thread(thread_id)
        r = await s.execute(text("DELETE FROM chat_threads WHERE id = :id"), {"id": thread_id})
        if r.rowcount == 0:
            raise HTTPException(status_code=404, detail="thread not found")
        docs_still_used = set(
            (
                await s.execute(
                    text(
                        """
                        SELECT jsonb_array_elements(documents)->>'token'
                          FROM chat_messages WHERE documents IS NOT NULL
                        """
                    )
                )
            ).scalars().all()
        )
        still_used = set(
            (
                await s.execute(
                    text(
                        """
                        SELECT jsonb_array_elements(images)->>'token'
                          FROM chat_messages WHERE images IS NOT NULL
                        """
                    )
                )
            ).scalars().all()
        )
        await _notify_chat(s, "thread-deleted")
        await s.commit()
    for images in rows:
        for img in images or []:
            token = img.get("token")
            if token and token not in still_used and _TOKEN_RE.match(token):
                # The upload, and the copy the model was sent (_vision_bytes).
                for p in [*UPLOADS_DIR.glob(f"{token}.*"), *UPLOADS_DIR.glob(f"{token}-*")]:
                    p.unlink(missing_ok=True)
    # The thread's documents, and the text read from them (chat_documents).
    _docs.remove({t for t in doc_tokens if t and t not in docs_still_used})
    # The thread's videos and any frames a job still had (chat_videos).
    _videos.remove_files(video_files)
    return {"deleted": thread_id}


# ─── Messages ───────────────────────────────────────────────────────────────
_MSG_COLUMNS = (
    "m.id, m.role, m.content, m.images, m.model, m.error, m.created_at, m.stats, m.device_id, "
    "m.source, m.speaker_person_id, m.speaker_confidence, m.documents, m.doc, m.draft"
)


def _msg_dict(r: Any, me: str | None = None) -> dict[str, Any]:
    """A message row as clients read it. The sender's device id stays in
    the database: the row says ``mine`` (sent with ``me``, the caller's own
    id) and ``device_name`` instead."""
    d = dict(r)
    stored = d.pop("device_id", None)
    d["mine"] = bool(me) and stored == me
    d["created_at"] = d["created_at"].isoformat()
    for key in ("stats", "documents", "doc", "draft"):
        if isinstance(d.get(key), str):
            d[key] = json.loads(d[key])
    if isinstance(d.get("stats"), dict) and d["stats"].get("print_attachment"):
        d["print_attachment"] = d["stats"]["print_attachment"]
    # A photo and video search's results (chat_media.py): the cards.
    if isinstance(d.get("stats"), dict) and isinstance(d["stats"].get("media"), dict):
        d["media"] = d["stats"]["media"]
    if d.get("speaker_confidence") is not None:
        d["speaker_confidence"] = round(float(d["speaker_confidence"]), 4)
    # The same judgement the core made when the turn came in
    # (domovoi/phone_voice.py), so a message reads back drawn as it arrived.
    d["speaker_confident"] = d.get("speaker_person_id") is not None and speaker_is_confident(
        d.get("speaker_confidence")
    )
    # Whether "try again" may replace this reply (the chat model's own
    # reply to a typed message); always false for a person's message.
    d["retryable"] = d.get("role") == "assistant" and reply_retryable(d.get("source"), d.get("stats"))
    stats = d.get("stats") if isinstance(d.get("stats"), dict) else {}
    if d.get("role") == "assistant" and d.get("error") and not stats.get("error_code"):
        # A row from before the plain answers kept the exception's own
        # text ("Client error '404 Not Found' for url 'http://localhost:
        # 11434/api/chat' ..."). Read it out as a plain answer too; the
        # row itself is left as it was.
        role = stats.get("model_role") or (
            "vision" if d.get("model") and d.get("model") == llm_endpoint.model("vision") else "chat"
        )
        code, d["error"] = _legacy_failure(str(d["error"]), d.get("model") or "", role)
        d["stats"] = {**stats, "error_code": code}
    return d


# ─── Plain answers for what stopped a reply ─────────────────────────────────
# The codes the clients key their own wording on (web chat_details.js,
# Android ChatErrors.kt). Kept on the assistant row as ``stats.error_code``.
ERR_VISION_MODEL_MISSING = "vision_model_missing"  # pictures, and no vision model to read them
ERR_MODEL_MISSING = "model_missing"                # the model for a text turn isn't installed
ERR_VISION_UNSUPPORTED = "vision_unsupported"      # the vision model can't take pictures
ERR_MODEL_MEMORY = "model_memory"                  # not enough memory to load the model
ERR_UNREACHABLE = "model_unreachable"              # Ollama down, or the connection dropped
ERR_TIMEOUT = "model_timeout"                      # Ollama took too long to take the request
ERR_MODEL = "model_error"                          # anything else Ollama reported
ERR_EMPTY = "empty_reply"                          # the model answered with nothing

_SETTINGS_MODELS = "Settings → Chat & AI → Models"


def vision_missing_text(model: str) -> str:
    """Why a message with pictures can't be answered here. Worded the same
    in both clients, which say it before a picture is even attached."""
    if not (model or "").strip():
        return (
            "Pictures need a vision model, and none is set on this Domovoi. "
            f"An admin can pick one in {_SETTINGS_MODELS}."
        )
    return (
        f"Pictures need the vision model {model}, which isn't installed on this "
        f"Domovoi. An admin can install it in {_SETTINGS_MODELS}, or pick another "
        "vision model there."
    )


def _missing_text(model: str, role: str) -> tuple[str, str]:
    if role == "vision":
        return ERR_VISION_MODEL_MISSING, vision_missing_text(model)
    if not (model or "").strip():
        return ERR_MODEL_MISSING, (
            f"No chat model is set on this Domovoi. An admin can pick one in {_SETTINGS_MODELS}."
        )
    return ERR_MODEL_MISSING, (
        f"The model {model} isn't installed on this Domovoi. An admin can install it "
        f"in {_SETTINGS_MODELS}, or pick another model there."
    )


def _plain(code: str, model: str, role: str) -> tuple[str, str]:
    """(code, the sentence the user reads) for a failure class."""
    if code in (ERR_MODEL_MISSING, ERR_VISION_MODEL_MISSING):
        return _missing_text(model, role)
    name = f"model {model}" if model else "model"
    return code, {
        ERR_VISION_UNSUPPORTED: (
            f"The vision {name} can't read pictures. An admin can pick one that "
            f"does in {_SETTINGS_MODELS}."
        ),
        ERR_MODEL_MEMORY: (
            f"The {name} needs more memory than this Domovoi has free right now. Try again "
            f"in a few minutes; if it keeps happening, an admin can pick a smaller model "
            f"in {_SETTINGS_MODELS}."
        ),
        ERR_UNREACHABLE: (
            "Domovoi couldn't reach its AI. It may be restarting; "
            "try again in a minute."
        ),
        ERR_TIMEOUT: (
            "The AI took too long to answer. It may still be starting up; "
            "try again in a minute."
        ),
        ERR_EMPTY: "The model returned an empty answer. Try again, or ask it another way.",
    }.get(code, (
        "The AI couldn't answer this message. Try again; if it keeps "
        "happening, an admin can find the reason in the server log."
    ))


def _failure(exc: BaseException, model: str, role: str) -> tuple[str, str]:
    """(code, plain sentence) for whatever stopped a reply. Never the
    exception's text: that is for the log."""
    if isinstance(exc, ollama_client.OllamaChatError) and exc.detail in (
        model_place.INTERNET_OFF_LINE, model_place.UNSURE_LINE,
    ):
        return "model_internet_off", exc.detail  # our own plain reason
    if isinstance(exc, ollama_client.OllamaChatError) and exc.detail == model_place.REDIRECT_LINE:
        return ERR_MODEL, exc.detail
    if isinstance(exc, model_place.ModelUnchecked) and str(exc) in (
        model_place.REDIRECT_LINE, model_place.KEY_LINE,
    ):
        return ERR_MODEL, str(exc)
    if isinstance(exc, model_place.ModelWaiting):
        return "model_waiting", str(exc)
    if isinstance(exc, ollama_client.OllamaChatError):
        said = exc.detail.lower()
        if exc.status == 404 or "not found" in said:
            code = ERR_MODEL_MISSING
        elif "image input" in said or "multimodal" in said or (
            "not support" in said and ("image" in said or "vision" in said)
        ):
            code = ERR_VISION_UNSUPPORTED
        elif "memory" in said:
            code = ERR_MODEL_MEMORY
        else:
            code = ERR_MODEL
    elif isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
        code = ERR_UNREACHABLE
    elif isinstance(exc, httpx.TimeoutException):
        code = ERR_TIMEOUT
    elif isinstance(exc, (httpx.TransportError, OSError)):
        # The connection broke mid-reply (Ollama stopped, or crashed).
        code = ERR_UNREACHABLE
    else:
        code = ERR_MODEL
    return _plain(code, model, role)


def _legacy_failure(text: str, model: str, role: str) -> tuple[str, str]:
    """(code, plain sentence) for an error kept as raw text by an older
    server, read from the words alone."""
    said = text.lower()
    if "returned nothing" in said:
        code = ERR_EMPTY
    elif "404" in said or "not found" in said:
        code = ERR_MODEL_MISSING
    elif "memory" in said:
        code = ERR_MODEL_MEMORY
    elif "timed out" in said or "timeout" in said:
        code = ERR_TIMEOUT
    elif "connect" in said:
        code = ERR_UNREACHABLE
    else:
        code = ERR_MODEL
    return _plain(code, model, role)


def _ms(ns: Any) -> float | None:
    return round(ns / 1_000_000, 1) if isinstance(ns, (int, float)) else None


def _reply_stats(
    ollama: dict[str, Any],
    *,
    first_token_ms: float | None,
    wall_ms: float,
    context_sent: int,
    context_in_thread: int,
    model_role: str,
    num_ctx: int | None = None,
) -> dict[str, Any]:
    """The ``chat_messages.stats`` object for one reply (keys: V017).
    ``ollama`` is what :func:`ollama_client.chat_stream` reported, possibly
    nothing at all if the stream failed; absent figures are left out.
    ``num_ctx`` is the context window the call asked for (default: the
    Q&A one; 0 or None: none was sent)."""
    if num_ctx is None:
        num_ctx = core_settings.ollama_num_ctx
    out: dict[str, Any] = {
        "prompt_tokens": ollama.get("prompt_eval_count"),
        "output_tokens": ollama.get("eval_count"),
        "total_ms": _ms(ollama.get("total_duration")),
        "load_ms": _ms(ollama.get("load_duration")),
        "prompt_ms": _ms(ollama.get("prompt_eval_duration")),
        "generate_ms": _ms(ollama.get("eval_duration")),
        "done_reason": ollama.get("done_reason"),
        "first_token_ms": round(first_token_ms, 1) if first_token_ms is not None else None,
        "wall_ms": round(wall_ms, 1),
        "context_sent": context_sent,
        "context_in_thread": context_in_thread,
        "context_limit": _HISTORY_LIMIT,
        "num_ctx": num_ctx or None,
        "model_role": model_role,
    }
    tokens, gen_ns = ollama.get("eval_count"), ollama.get("eval_duration")
    if isinstance(tokens, int) and isinstance(gen_ns, (int, float)) and gen_ns > 0:
        out["tokens_per_sec"] = round(tokens / (gen_ns / 1e9), 1)
    return {k: v for k, v in out.items() if v is not None}


@router.get("/threads/{thread_id}/messages", dependencies=READ)
async def list_messages(
    thread_id: int, request: Request = None, viewer: Viewer = VIEWER,  # type: ignore[assignment]
) -> dict[str, Any]:
    """The thread's messages, oldest first, and ``thread``: the thread as
    the list gives it (its access fields: ``can_write``, ``admin_view``…).
    No device ids: a user row says ``mine`` (sent from this caller's
    device, by its device key) and ``device_name``. Also ``ai_off`` and
    ``ai_off_notice`` (:func:`ai_off_fields`), as the thread list says."""
    me = viewer.device_id
    async with session_scope() as s:
        await chat_access.thread_for(s, thread_id, viewer, Action.READ)
        thread_json = await _one_thread(s, thread_id, viewer)
        rows = (
            await s.execute(
                text(
                    """
                    SELECT {cols}, d.name AS device_name, p.name AS speaker_name
                      FROM chat_messages m
                      LEFT JOIN devices d ON d.device_id = m.device_id
                      LEFT JOIN people p ON p.id = m.speaker_person_id
                     WHERE m.thread_id = :id ORDER BY m.id
                    """.format(cols=_MSG_COLUMNS)
                ),
                {"id": thread_id},
            )
        ).mappings().all()
    # Long-document jobs (chat_doc_jobs.py): one running shows its progress;
    # a stopped one can carry on. One this process lost (a restart) carries
    # on from its next part now that the chat is open again.
    try:
        jobs = await _jobs.thread_jobs(thread_id)
    except Exception as e:  # noqa: BLE001 — the messages still show
        log.warning("chat: the jobs of thread %s are unreadable: %s", thread_id, type(e).__name__)
        jobs = []
    # Videos attached here (chat_videos.py): each one's progress or result.
    try:
        videos = await _videos.thread_videos(thread_id)
    except Exception as e:  # noqa: BLE001 — the messages still show
        log.warning("chat: the videos of thread %s are unreadable: %s", thread_id, type(e).__name__)
        videos = []
    return {"messages": [_msg_dict(r, me) for r in rows], "jobs": jobs, "videos": videos, "thread": thread_json,
            **ai_off_fields()}


class SendBody(BaseModel):
    # Empty only with documents attached (an attachment with no question:
    # chat_documents.attach_reply answers it).
    content: str = Field("", max_length=32000)
    images: list[dict[str, str]] = Field(default_factory=list, max_length=_MAX_IMAGES_PER_MESSAGE)
    # Documents staged with POST /api/chat/documents: [{token}].
    documents: list[dict[str, str]] = Field(default_factory=list, max_length=4)
    # A video staged with POST /api/chat/videos: [{token}] (one per message,
    # chat_videos.py). The message queues the core's job; the reply says so.
    videos: list[dict[str, str]] = Field(default_factory=list, max_length=1)
    model: Optional[str] = Field(None, max_length=200)
    # The sending install (the device tier's usual id), for the details view.
    device_id: Optional[str] = Field(None, max_length=64)
    # This device's heads-up switch and silenced kinds (documents plan D3,
    # chat_documents.HeadsUpBody); the rules are the server's.
    heads_up: Optional[_docs.HeadsUpBody] = None
    # A draft card's Revise box (chat_drafts.py): the message is a revision
    # of this draft, whatever it says.
    revise_draft: Optional[int] = Field(None, ge=1)


def _upload_path(token: str) -> Path | None:
    if not _TOKEN_RE.match(token or ""):
        return None
    for p in UPLOADS_DIR.glob(f"{token}.*"):
        if p.is_file():
            return p
    return None


def _vision_copy_path(src: Path) -> Path:
    """Where the copy of an upload the model is sent lives: beside it, as
    ``<token>-1280.jpg`` for a JPEG and ``<token>-1280.png`` for anything
    else (lossless, so the text in a screenshot stays sharp). The ``-``
    keeps it out of :func:`_upload_path`'s ``<token>.*``."""
    ext = ".jpg" if src.suffix.lower() in (".jpg", ".jpeg") else ".png"
    return src.with_name(f"{src.stem}-{_VISION_MAX_EDGE}{ext}")


def _vision_bytes(src: Path) -> bytes:
    """The picture ``src`` as the model gets it: upright (a phone photo's
    EXIF orientation applied, which Ollama ignores) and at most
    ``_VISION_MAX_EDGE`` px on its long edge, from the copy beside the
    upload, made on first use. A picture that is already both is sent as
    it was uploaded, with no copy. Sync — run it in the ``pictures`` pool.

    Only a JPEG, PNG, GIF, WebP or BMP is decoded, and only up to
    ``image_safety.MAX_IMAGE_PIXELS`` (2026-10-16 delta review S7: every
    Pillow format was tried, so an EPS named ``cat.png`` reached
    Ghostscript, and a 164 KB PNG of 169 megapixels decoded to 350 MB). A
    bigger one raises :class:`~domovoi.image_safety.PictureRefused` and is
    not sent at all (the model would only decode it instead); one of
    another kind, or one Pillow can't read, is sent as it is, as before,
    never decoded here. Raises ``OSError`` when the upload itself can't be
    read."""
    copy = _vision_copy_path(src)
    if copy.is_file():
        try:
            return copy.read_bytes()
        except OSError:
            pass
    try:
        from PIL import Image, ImageOps

        with image_safety.open_image(src, image_safety.PICTURE_FORMATS) as im:
            upright = im.getexif().get(_EXIF_ORIENTATION, 1) in (1, None)
            if upright and max(im.size) <= _VISION_MAX_EDGE:
                return src.read_bytes()
            jpeg = copy.suffix == ".jpg"
            out = im
            if jpeg and out.mode not in ("RGB", "L"):
                out = out.convert("RGB")
            elif out.mode not in ("RGB", "RGBA", "L", "LA"):
                # Palette and other modes: resampled as RGB(A), not nearest-pixel.
                alpha = "transparency" in out.info or out.mode in ("PA", "RGBa", "La")
                out = out.convert("RGBA" if alpha else "RGB")
            # Shrunk before it is turned: a JPEG then decodes at a fraction of
            # its size, and turning moves 1280 px, not the whole photo.
            out.thumbnail((_VISION_MAX_EDGE, _VISION_MAX_EDGE), Image.Resampling.LANCZOS)
            out = ImageOps.exif_transpose(out)
        buf = io.BytesIO()
        # No EXIF in the copy: it is upright now, and the rest is not the
        # model's business.
        if jpeg:
            out.save(buf, "JPEG", quality=90)
        else:
            out.save(buf, "PNG")
        data = buf.getvalue()
    except image_safety.PictureRefused as e:
        if e.too_large:
            raise
        log.warning("chat: picture %s is not a kind the chat decodes (%s); sending it as it is",
                    src.name, e)
        return src.read_bytes()
    except Exception as e:  # noqa: BLE001 — any decode failure: send it as it is
        log.warning("chat: picture %s not shrunk for the model (%s: %s); sending it as it is",
                    src.name, type(e).__name__, e)
        return src.read_bytes()
    part = copy.with_name(f"{copy.name}.{uuid.uuid4().hex[:8]}.part")
    try:
        part.write_bytes(data)
        os.replace(part, copy)
    except OSError as e:
        log.warning("chat: could not keep the model's copy of %s (%s); it is made again next time",
                    src.name, e)
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
    return data


def _text_tokens(content: str | None) -> int:
    """A generous guess at a message's tokens: ~3 characters each (English
    runs nearer 4) plus the chat template's few per message."""
    return len(content or "") // 3 + 4


def _fit_history(
    rows: list[tuple[str, str, Any]], budget: int | None,
) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """``rows`` (newest first: role, content, images) cut to what fits in
    ``budget`` tokens, oldest first. The newest message (the one being
    answered) always goes, pictures and all. Walking back from it, a
    message goes whole while it fits; one whose pictures don't fit goes
    without them (its words, and the reply about them, still do); the walk
    stops at the first message whose words don't fit. ``budget`` None: no
    cut (the text model's calls, as before)."""
    kept: list[tuple[str, str, list[dict[str, Any]]]] = []
    used = 0
    for i, (role, content, images) in enumerate(rows):
        imgs = list(images or [])
        words = _text_tokens(content)
        pics = _PICTURE_TOKENS * len(imgs)
        if budget is not None and i > 0:
            if used + words > budget:
                break
            if used + words + pics > budget:
                imgs, pics = [], 0
        used += words + pics
        kept.append((role, content, imgs))
    kept.reverse()
    return kept


#: What the chat model is given for a reply row that read out words from
#: outside the house and has no stand-in of its own (R7-FH-1).
OUTSIDE_TEXT_PLACEHOLDER = "[a message from outside the house was read out]"

#: A row's words as the chat model sees them: a reply that quoted words
#: from outside the house (a friend house's message or shared list, a
#: friend app's text; ``stats.outside_text``, written by the core's phone
#: turns) is given as its stand-in (``stats.history_text``, the router's
#: Response.history_text) or :data:`OUTSIDE_TEXT_PLACEHOLDER`, never as
#: the words themselves. The person still sees ``content``; only what goes
#: to a model changes. Any other stand-in is honoured the same way, as the
#: router's own session history does.
_MODEL_CONTENT_SQL = (
    "CASE WHEN role = 'assistant' AND jsonb_typeof(stats->'history_text') = 'string' "
    "THEN stats->>'history_text' "
    "WHEN role = 'assistant' AND stats->>'outside_text' = 'true' THEN CAST(:outside AS TEXT) "
    "ELSE content END"
)


#: A reply from the thread's first photo or video results on may quote what
#: was in them (captions, text in pictures): a model that may not have the
#: library (``:away``) is given a stand-in for it.
def _from_library_sql() -> str:
    return (
    "CASE WHEN role = 'assistant' AND id >= COALESCE("
    "(SELECT min(m.id) FROM chat_messages m WHERE m.thread_id = :id AND CAST(:away AS BOOLEAN) "
    "AND m.stats ? 'media'), "
    "9223372036854775807) THEN CAST(:left_out AS TEXT) ELSE " + _MODEL_CONTENT_SQL + " END"
    )


_LEFT_OUT = "[an earlier answer about the household's photos, left out]"


def _house_model(name: str) -> bool:
    """Whether ``name`` is a model the house already answers chats with. The
    tool model alone isn't one: it is only given the words of commands, never
    a chat's history."""
    return model_place.model_name(name) in {
        model_place.model_name(llm_endpoint.model(r)) for r in ("qa", "vision")}


async def _away(model: str | None) -> bool:
    """Whether ``model`` (default: the thread's usual one) may not be given
    what came from the library."""
    return not await asyncio.to_thread(model_place.library_ok, "qa", model or None)


async def _history_for_model(
    thread_id: int, with_images: bool = True, budget: int | None = None,
    *, exclude_id: int | None = None, window: dict[str, Any] | None = None,
    model: str | None = None,
) -> list[dict[str, Any]]:
    """The last N persisted turns in Ollama chat shape, images inlined as
    base64 (vision context survives across turns within the window), each
    upright and shrunk to the model's size (:func:`_vision_bytes`).

    ``with_images=False`` leaves the pictures out — for a turn answered by
    the text model, which can't read them: Ollama refuses a request that
    hands a text-only model an image (400, "Multimodal data provided, but
    model does not support multimodal requests." on 0.34), so one picture
    early in a thread would otherwise break every text question after it.

    ``budget`` (tokens) cuts the turns to fit (:func:`_fit_history`): the
    vision call's window, less the system message and room for the reply.
    Ollama would otherwise drop the oldest part of an overlong prompt
    itself, mid-message, or a picture's tokens with it.

    ``exclude_id``: a message left out (the reply "try again" replaces). A
    heads-up card (``stats.model_role`` "heads_up") is never sent: it is
    the app's words, not the conversation's.
    ``window``, when given, is told ``from_id``: the oldest message sent,
    where the model's view of the thread begins (the app's "earlier
    messages are beyond what Domovoi can keep in mind" divider).
    ``model``: who it is for (:func:`_from_library_sql`)."""
    away = await _away(model)
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    f"""
                    SELECT id, role, {_from_library_sql()} AS content, images FROM chat_messages
                     WHERE thread_id = :id AND error IS NULL
                       AND id <> COALESCE(CAST(:skip AS BIGINT), -1)
                       AND COALESCE(stats->>'model_role', '') <> 'heads_up'
                       AND NOT (role = 'assistant' AND COALESCE(stats ? 'lookup_card', false))
                     ORDER BY id DESC LIMIT :lim
                    """
                ),
                {"id": thread_id, "lim": _HISTORY_LIMIT, "skip": exclude_id,
                 "outside": OUTSIDE_TEXT_PLACEHOLDER, "away": away, "left_out": _LEFT_OUT},
            )
        ).all()
    fitted = _fit_history(
        [(role, content, images if with_images else None) for _id, role, content, images in rows],
        budget,
    )
    if window is not None and fitted:
        # _fit_history keeps the newest len(fitted) rows, in order.
        window["from_id"] = rows[len(fitted) - 1][0]
    out: list[dict[str, Any]] = []
    for role, content, images in fitted:
        msg: dict[str, Any] = {"role": role, "content": content}
        b64s = []
        for img in images:
            p = _upload_path(img.get("token", ""))
            if p is not None:
                try:
                    data = await executors.run("pictures", _vision_bytes, p)
                except OSError:
                    continue
                except image_safety.PictureRefused as e:
                    log.warning("chat: picture %s left out for the model: %s", p.name, e)
                    continue
                b64s.append(base64.b64encode(data).decode())
        if b64s:
            msg["images"] = b64s
        out.append(msg)
    return out


def _reply_cap() -> int | None:
    """``ollama_chat_num_predict`` as a cap, or None for none."""
    try:
        cap = int(core_settings.ollama_chat_num_predict or 0)
    except (TypeError, ValueError):
        return None
    return cap if cap > 0 else None


def _reply_room() -> int:
    """How much of the vision window is kept for the reply."""
    return _reply_cap() or _REPLY_RESERVE_TOKENS


async def _thread_profile(person_id: int | None) -> str | None:
    """The profile blob (memories, favorites, preferences) of the person a
    thread belongs to (``chat_threads.person_id``), for the system message,
    as a voice turn gets its speaker's (router.py). A typed message doesn't
    say who typed it, so a thread with no person gets none. A failure here
    costs the personal touch, never the reply."""
    if person_id is None:
        return None
    try:
        async with session_scope() as s:
            return await build_profile_prefix(int(person_id), s) or None
    except Exception as e:  # noqa: BLE001 — answer without it
        log.warning("chat: the profile of person %s could not be read: %s", person_id, e)
        return None


# What the vision model is asked about a screenshot in a help turn, before
# the help is searched: the page and the words on it, nothing else.
SCREENSHOT_DESCRIBE_PROMPT = (
    "Describe this screenshot of the Domovoi dashboard or app in at most three short lines: "
    "which page or screen it shows (its title), and any error, warning or message text on it, "
    "copied exactly. If you can't read something, say so. Nothing else."
)


async def _describe_screenshot(history: list[dict[str, Any]], model: str) -> str:
    """The vision model's short reading of the pictures in the newest
    message ("" when there are none, or it fails: the text is searched
    alone then)."""
    last = history[-1] if history else {}
    if not last.get("images"):
        return ""
    messages = [
        {"role": "system", "content": SCREENSHOT_DESCRIBE_PROMPT},
        {"role": "user", "content": "What does this screenshot show?", "images": last["images"]},
    ]
    out: list[str] = []
    try:
        async for delta in ollama_client.chat_stream(
            messages, model=model, think=False, num_predict=160,
            num_ctx=core_settings.ollama_vision_num_ctx or None,
        ):
            out.append(delta)
    except Exception as e:  # noqa: BLE001 — the answer then reads the picture itself
        log.warning("chat help: the screenshot could not be read first: %s: %s", type(e).__name__, str(e)[:200])
        return ""
    return "".join(out)[:600]


async def _help_turn(
    content: str, *, thread_title: str | None, request: Request | None,
    history: list[dict[str, Any]], vision_call: bool, model: str,
):
    """The help turn for this message, or None. Never fails the send: a
    help that can't be read leaves the chat answering as it always has."""
    from web.backend.api import help as help_api

    help_thread = (thread_title or "").startswith(help_delivery.TITLE_PREFIX)
    try:
        if (not help_thread and not help_answer.looks_like_help(content)
                and help_admin_tasks.match(content) is None):
            return None
        extra = await _describe_screenshot(history, model) if vision_call else ""
        # Who is asking, checked by the server on THIS request, every turn,
        # never cached (N1): a live admin sign-in (the Bearer) is a proven
        # admin; the dashboard cookie alone, a box with no admin yet, or a
        # check that can't run is a member. A session that ended mid-thread
        # gets the member answer from its next turn. Words only.
        proven_admin = await help_api.request_is_proven_admin(request)
        # This chat is shared with every paired device (owner D1,
        # 2026-11-25): (a) the steps of an admin's job (add a room, update,
        # install a plugin, the admin password; the public manual's words)
        # are shown to a proven admin here; (b) what Home shows only to an
        # admin (an update's failure details, the internet question,
        # approvals) never is, even to a proven admin: help_turn_for keeps
        # the household view of the records.
        return await help_api.help_turn_for(
            content, help_thread=help_thread, admin=proven_admin, has_screenshot=vision_call,
            extra_query=extra,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("chat help: the help could not be read: %s: %s", type(e).__name__, str(e)[:200])
        return None


async def _house_fact_reply(thread_id: int, content: str, user_row_id: int,
                            request: Request | None = None, chat_state: str | None = None) -> str | None:
    """The house's own answer to ``content`` (domovoi/house_facts.py), or
    None. Settings come from the core's snapshot (this process's copy goes
    stale on a save); one it doesn't hold is "unknown", never a guess.
    "Am I signed in as admin?" is answered from THIS request's own admin
    check (help.request_is_proven_admin), never from the words; "who lives
    here?" from its guest check (admin_auth.request_is_guest).
    Never fails the send."""
    from web.backend.api import help as help_api

    async def previous_assistant() -> dict[str, Any] | None:
        async with session_scope() as s:
            row = (await s.execute(text(
                "SELECT stats FROM chat_messages WHERE thread_id = :t AND role = 'assistant' "
                "AND id < :u ORDER BY id DESC LIMIT 1"
            ), {"t": thread_id, "u": user_row_id})).first()
        return None if row is None else {"stats": row[0] or {}}

    try:
        return await house_facts.chat_reply(
            content, get_setting=house_facts.snapshot_setting(get_cached_snapshot()),
            scope=session_scope, previous_assistant=previous_assistant,
            admin_check=lambda: help_api.request_is_proven_admin(request),
            guest_check=lambda: request_is_guest(request),
            # "Is this chat private?" by this chat's own state (1.5.0).
            chat_state=chat_state,
        )
    except Exception as e:  # noqa: BLE001 — the chat answers as before
        log.warning("chat: house facts failed: %s: %s", type(e).__name__, str(e)[:200])
        return None


async def _owner_egg_reply(thread_id: int, content: str, request: Request | None = None) -> str | None:
    """The ownership easter egg for ``content``, or None; a guest's
    (``admin_auth.request_is_guest``) names no one. Never fails the send."""
    from domovoi import owner_easter_eggs

    try:
        return await owner_easter_eggs.chat_reply(
            content, scope=session_scope, key=f"chat:{thread_id}",
            guest_check=lambda: request_is_guest(request),
        )
    except Exception as e:  # noqa: BLE001 — the chat answers as before
        log.warning("chat: owner easter egg failed: %s", type(e).__name__)
        return None


#: Said when a memory command couldn't be done (the database failed): the
#: model never gets the turn, so nothing claims it was saved or forgotten.
MEMORY_FAILED_TEXT = "I couldn't reach the saved memories just now, so nothing was saved or forgotten. Try again in a moment."


async def _memory_reply(
    thread_id: int, content: str, before_id: int, request: Request, body_device_id: str | None = None,
) -> chat_memory.Reply | None:
    """The memory step (web/backend/api/chat_memory.py) for ``content``,
    whose row is ``before_id``: done and committed, or None (not a memory
    command: the model answers). It acts for the person of the device that
    PROVES itself on ``request`` (its device key, or an older app's claim
    key: chat_memory.caller_asker), never a self-asserted id. A failure on
    a memory command is said as one, never handed to the model."""
    try:
        async with session_scope() as s:
            r = await chat_memory.reply(s, thread_id=thread_id, content=content,
                                        before_id=before_id, request=request,
                                        body_device_id=body_device_id)
            if r is not None:
                await s.commit()
            return r
    except Exception as e:  # noqa: BLE001
        log.warning("chat: memory step failed: %s: %s", type(e).__name__, str(e)[:200])
        if chat_memory.command(content) is None:
            return None
        return chat_memory.Reply(MEMORY_FAILED_TEXT, {"model_role": chat_memory.MODEL_ROLE,
                                                      "memory": {"action": "failed"}})


@router.post("/threads/{thread_id}/messages", dependencies=DEVICE)
async def send_message(
    thread_id: int, body: SendBody, request: Request, viewer: Viewer = VIEWER,
) -> StreamingResponse:
    """Persist the user turn, stream the assistant reply as SSE, persist the
    assistant turn at stream end. Events:

      ``event: delta``  data: {"text": "..."}
      ``event: done``   data: {<the persisted assistant message row>}
      ``event: error``  data: {"detail": "...", "code": "...", "model": "..."}
                        (also persisted on the row: ``error``, ``stats.error_code``)

    A message with pictures whose vision model isn't installed — or none
    is set — gets its answer up front: the user turn is kept, the reply is
    the refusal (``vision_model_missing``) and Ollama is never asked. When
    Ollama can't be asked whether the model is there, the send goes ahead
    and a failure is reported as it happens.

    The thread's first message titles it with its first five words
    (``domovoi/chat_titles.py``); once a reply has finished, the chat model
    writes a better title in the background (:func:`_write_title`), unless
    a person has named the thread. A title being written when the next
    message arrives is stopped, and written after that reply instead.

    Help (``web/backend/api/help.py``, part 9): in a thread titled "Help: …",
    or for a question about Domovoi whose answer its help holds, the model
    is given the help desk's instruction and the passages found instead of
    the chat persona, and the reply ends with the sections it came from
    (written here, not by the model; ``stats.help``). A help thread whose
    question the help doesn't cover is answered "The manual doesn't cover
    that." with no model asked. A screenshot in a help turn is read by the
    vision model first (which page, what error), and that reading is
    searched too. A question about an admin's job ("how do I add a room?",
    "can you update yourself?": domovoi/help_desk/admin_tasks.py), in any
    thread, gets a fixed answer with no model asked: the steps when THIS
    request carries a live admin sign-in (``help.request_is_proven_admin``,
    checked every turn), else who can do it and where. Words only.

    House commands (1.5.0): a typed command ("announce dinner is ready",
    "set a timer for 10 minutes") is done by the house's router through the
    core's ``POST /v1/phone/text``, as the chat mic does it, and the reply
    is the house's (``stats.model_role: "action"``, not retryable). When
    the core can't be reached or refuses, the reply is a fixed line ("I
    can't do that from chat yet. …"), never the model's.

    AI off (domovoi/ai_features.py; owner decision 2026-11-28): the house
    still does what needs no model, as by voice: the memory step, house
    facts, the owner joke, "print it", the photo search and the router hop
    (a fast path, or the answer to the house's own question). A message
    only the chat model could answer (the hop left it, or none was made: a
    question, a lookup, help, a thread's documents), and any message with
    pictures, documents, a video or a draft revision, is refused with the
    409 ai-off refusal (:func:`refuse_ai_off`), and nothing of it is kept:
    an attachment is refused before anything is stored; a plain message's
    row (and the title it gave a new thread) is taken back.
    """
    if _ai_turned_off() and (body.images or body.documents or body.videos or body.revise_draft is not None):
        refuse_ai_off()
    images = [
        {"token": i.get("token", ""), "name": str(i.get("name", ""))[:200]}
        for i in body.images
        if _upload_path(i.get("token", "")) is not None
    ]
    # Documents staged for this message (chat_documents.py); a thread with
    # any is answered from them unless the message carries pictures.
    documents = _docs.resolve(body.documents)
    # A video staged for this message (chat_videos.py): watched by the core.
    videos = _videos.resolve(body.videos)
    if body.videos and not videos:
        raise HTTPException(status_code=404, detail="the attached video is no longer on this Domovoi; attach it again")
    if not body.content.strip() and not documents and not videos:
        raise HTTPException(status_code=422, detail="a message needs some words, or a document attached")
    # The device its KEY resolved to (chat_access), never the body's
    # self-asserted device_id: a keyless caller's message has no device.
    device_id = viewer.device_id

    async with session_scope() as s:
        # Checked, and the row locked until the user turn is in
        # (chat_access): a share switch waits for it.
        thread = await chat_access.thread_for(s, thread_id, viewer, Action.WRITE)
        if body.revise_draft is not None and not await _drafts.draft_in_thread(thread_id, body.revise_draft, s):
            raise HTTPException(status_code=404, detail="draft not found in this chat")
        # The model's attention is the reply's now: every title job stops
        # and waits for it (a refused request holds nothing up).
        stop_title_jobs()
        # Whether this message names the thread (an AI-off refusal takes
        # the name back with the row).
        titles_it = getattr(thread, "title", None) is None
        # A model picked for this message that isn't the house's and may run
        # on the internet: refused before anything is kept.
        refused = await _picked_model_refusal(body.model)
        if refused is not None:
            return refused
        user_row_id = (
            await s.execute(
                text(
                    """
                    INSERT INTO chat_messages (thread_id, role, content, images, device_id, documents)
                    VALUES (:t, 'user', :c, CAST(:imgs AS JSONB), :dev, CAST(:docs AS JSONB))
                    RETURNING id
                    """
                ),
                {"t": thread_id, "c": body.content,
                 "imgs": json.dumps(images) if images else None, "dev": device_id,
                 "docs": json.dumps(documents) if documents else None},
            )
        ).scalar_one()
        video_jobs = await _videos.queue_jobs(s, thread_id, user_row_id, videos, body.content) if videos else []
        # The first user message titles the thread: its first five words;
        # an attachment with no words titles it after the document.
        await s.execute(
            text(
                """
                UPDATE chat_threads
                   SET updated_at = now(),
                       title = COALESCE(title, :c)
                 WHERE id = :t
                """
            ),
            {"t": thread_id, "c": chat_titles.first_words_title(body.content)
                                  or (f"About {documents[0]['name']}" if documents else None)
                                  or (f"About {videos[0]['name']}" if videos else None)},
        )
        await _notify_chat(s, "message")
        await s.commit()
    # Which row the user turn is, for a server caller that built the
    # request itself (away chat, web/backend/away_bridge.py).
    request.state.chat_user_message_id = int(user_row_id)
    try:
        return await _reply_to_send(thread_id, body, request, thread, user_row_id, images, documents,
                                    video_jobs, device_id)
    except HTTPException as e:
        if is_ai_off_refusal(e):
            # A model turn while AI is off: nothing of it is kept.
            await _take_back(thread_id, user_row_id, titles_it)
        raise


async def _take_back(thread_id: int, user_row_id: int, titled: bool) -> None:
    """Delete user row ``user_row_id`` (refused with AI off) while it has
    no reply, and the title it gave its thread (``titled``)."""
    async with session_scope() as s:
        gone = (await s.execute(text(
            "DELETE FROM chat_messages m WHERE m.id = :u AND m.thread_id = :t AND m.role = 'user' "
            "AND NOT ({answered}) RETURNING m.id".format(answered=typed_chat.ANSWERED_SQL)
        ), {"u": user_row_id, "t": thread_id})).first()
        if gone is not None:
            if titled:
                await s.execute(text(
                    "UPDATE chat_threads SET title = NULL WHERE id = :t AND NOT EXISTS "
                    "(SELECT 1 FROM chat_messages WHERE thread_id = :t)"
                ), {"t": thread_id})
            await _notify_chat(s, "message")
        await s.commit()


async def _reply_to_send(
    thread_id: int, body: SendBody, request: Request, thread: Any, user_row_id: int,
    images: list[dict[str, Any]], documents: list[dict[str, Any]], video_jobs: list[Any],
    device_id: str | None,
) -> StreamingResponse:
    """:func:`send_message`'s answer to the user turn it stored."""
    if video_jobs:
        # A video: the core watches it in the background; the reply says
        # so at once, and the core writes what it found when it's done.
        return await _immediate_reply(
            thread_id, await _videos.attach_reply(video_jobs, body.content),
            {"model_role": "video", "video_job": video_jobs[0]["job_id"]},
        )

    if not images and not documents and body.revise_draft is None:
        # "remember that …", "forget that", "what do you remember about
        # me?": done by the memory step for the person this device belongs
        # to, and said by it; the model never claims a memory
        # (web/backend/api/chat_memory.py). The device proves itself with
        # its key (or an older app's claim key); the body's device_id only
        # names the row that claim key is checked against.
        mem = await _memory_reply(thread_id, body.content, user_row_id, request,
                                  valid_device_id(body.device_id))
        if mem is not None:
            return await _immediate_reply(thread_id, mem.text, mem.stats)
        # A privacy or "can you …?" question this house answers from its
        # own state (domovoi/house_facts.py), the same as by voice: said by
        # the app, no model asked.
        fact = await _house_fact_reply(thread_id, body.content, user_row_id, request,
                                       chat_state=getattr(thread, "state", None))
        if fact is not None:
            return await _immediate_reply(thread_id, fact, {"model_role": "house_facts"})
        # "I'm the owner" / "who's in charge?": a fixed joke, as by voice
        # (domovoi/owner_easter_eggs.py). Grants nothing.
        egg = await _owner_egg_reply(thread_id, body.content, request)
        if egg is not None:
            return await _immediate_reply(thread_id, egg, {"model_role": "owner_easter_egg"})

    return await _answer(
        thread_id, thread.person_id, has_images=bool(images), override=body.model,
        question=body.content, thread_title=thread.title, request=request,
        documents=documents, user_row_id=user_row_id, revise_draft=body.revise_draft, device_id=device_id,
        heads_up=body.heads_up.prefs() if body.heads_up else None,
    )


#: Who wrote a reply that "try again" may replace: the chat model, for a
#: typed message (``stats.model_role``). A spoken turn's reply ("voice":
#: the core answered it, maybe with an action such as a timer) and any
#: other writer's (``"help"``: voice help's sent steps, before 1.5.0;
#: ``"media"``: a voice photo search sent to a phone) are not
#: the chat model's to write again. A row with no ``model_role`` (from
#: before V017) counts as the chat model's when it was typed.
#: And the one that only said the model is waiting for an admin.
RETRYABLE_ROLES = frozenset({"chat", "vision", "override", "model_waiting"})


def reply_retryable(source: str | None, stats: Any) -> bool:
    """Whether "try again" may replace an assistant row with this
    ``source`` and ``stats`` (:data:`RETRYABLE_ROLES`)."""
    if (source or "typed") != "typed":
        return False
    if isinstance(stats, str):
        try:
            stats = json.loads(stats)
        except ValueError:
            stats = None
    role = stats.get("model_role") if isinstance(stats, dict) else None
    if stats and isinstance(stats, dict) and stats.get("matched_handler"):
        return False
    return role is None or role in RETRYABLE_ROLES


# Threads with a retry streaming in this process: a second one waits its
# turn as a 409, not a second answer.
_retrying: set[int] = set()


def _retry_refused(code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": detail, "code": code})


async def _picked_model_refusal(model: str | None) -> JSONResponse | None:
    """The 409 for a chat message's own model, or None when it may be used.
    Only an admin decides that the house's words go to a model on the
    internet, so a person can't pick one the house doesn't use."""
    name = (model or "").strip()
    if not name or _house_model(name):
        return None
    where = await asyncio.to_thread(model_place.placement, "qa", name)
    if where in (model_place.COMPUTER, model_place.HOME):
        return None
    if egress.internet_turned_off():
        return JSONResponse(status_code=409, content={
            "detail": model_place.INTERNET_OFF_LINE, "code": "model_internet_off"})
    return JSONResponse(status_code=409, content={
        "detail": (f"{name} isn't one of this house's models, and it runs on the internet or Domovoi can't "
                   "tell that it doesn't. Only an admin changes the house's models, in Settings → Chat & AI → Models."),
        "code": "model_not_added"})


def _replacing(answered: StreamingResponse, thread_id: int, held_id: int) -> StreamingResponse:
    """``answered``'s stream, taking the waiting reply ``held_id`` away once
    the new one has started. A stream that only fails leaves it."""

    async def stream() -> AsyncIterator[str]:
        failed = gone = False
        _retrying.add(thread_id)
        try:
            async for chunk in answered.body_iterator:
                said = chunk.decode() if isinstance(chunk, bytes) else str(chunk)
                failed = failed or said.startswith("event: error")
                if not gone and not failed and said.startswith(("event: delta", "event: job", "event: done")):
                    async with session_scope() as s:
                        await s.execute(text(
                            "DELETE FROM chat_messages WHERE id = :id AND thread_id = :t AND role = 'assistant'"),
                            {"id": held_id, "t": thread_id})
                        await _notify_chat(s, "message")
                        await s.commit()
                    gone = True
                yield chunk
        finally:
            _retrying.discard(thread_id)

    return StreamingResponse(stream(), media_type=answered.media_type, headers=dict(answered.headers))


@router.post(
    "/threads/{thread_id}/retry",
    dependencies=SEND,
    responses={409: {"description": '{"detail": "...", "code": "..."}: `nothing_to_retry` (the thread doesn\'t '
                                    "end with a reply to a question), `not_retryable` (a spoken turn's or another "
                                    "writer's reply, not the chat model's), `already_retried` (another try again "
                                    "on this reply is running, or has replaced it)"}},
)
async def retry_reply(thread_id: int, request: Request, viewer: Viewer = VIEWER) -> StreamingResponse:
    """"Try again": a new reply to the thread's last question, in place of
    the reply it got. Streams as ``POST .../messages`` does; the old row is
    deleted and the new one written in one transaction once the new reply
    is complete (the ``done`` event says which with ``replaces``: the old
    row's id). A retry that fails writes nothing: the thread stays as it
    was, the stream ends with the ``error`` event and a ``done`` carrying
    the reply that was kept (``kept: true``), and it can be tried again.

    Only the chat model's reply to a typed message can be tried again
    (:func:`reply_retryable`): 409 ``not_retryable`` for a spoken turn's
    reply (the core may have set a timer with it) or another writer's, 409
    ``nothing_to_retry`` when the thread doesn't end with a reply to a
    question, 409 ``already_retried`` when another try again is replacing
    it. The model doesn't see the reply being replaced.

    A memory command ("remember that …") whose reply was the model's (a
    thread from before the memory step) is done by the memory step now,
    for the person the retrying device belongs to, and its words replace
    the model's (web/backend/api/chat_memory.py)."""
    async with session_scope() as s:
        thread = await chat_access.thread_for(s, thread_id, viewer, Action.WRITE)
        last = (
            await s.execute(
                text(
                    """
                    SELECT id, role, content, images, source, stats, device_id, documents FROM chat_messages
                     WHERE thread_id = :id ORDER BY id DESC LIMIT 2
                    """
                ),
                {"id": thread_id},
            )
        ).all()
    if len(last) < 2 or last[0].role != "assistant" or last[1].role != "user":
        return _retry_refused("nothing_to_retry", "there is no reply to try again")
    if not reply_retryable(last[0].source, last[0].stats):
        return _retry_refused("not_retryable", "this reply can't be tried again")
    if thread_id in _retrying:
        return _retry_refused("already_retried", "this reply is already being tried again")
    asked_images = [
        i for i in (last[1].images or []) if _upload_path((i or {}).get("token", "")) is not None
    ]
    if not asked_images and chat_memory.command(last[1].content or "") is not None:
        return await _memory_retry(thread_id, last[0].id, last[1].id, last[1].content or "", request)
    stop_title_jobs()
    st = last[0].stats
    if isinstance(st, str):
        st = json.loads(st)
    if isinstance(st, dict) and st.get("model_role") == "model_waiting":
        # Nothing was asked the first time: ask it now as it was sent, its
        # documents with it, once an admin has agreed.
        why = await asyncio.to_thread(
            model_place.consent_refusal, "vision" if asked_images else "qa")
        if why is None and _ai_turned_off():
            refuse_ai_off()
        if why is not None:
            return _retry_refused("model_waiting", why)
        # The message's own model pick is checked again, as when it was sent.
        override = st.get("override")
        refused = await _picked_model_refusal(override)
        if refused is not None:
            return refused  # the waiting reply stays
        answered = await _answer(
            thread_id, thread.person_id, has_images=bool(asked_images), question=last[1].content or "",
            thread_title=thread.title, request=request, documents=list(last[1].documents or []),
            user_row_id=last[1].id, skip_row_id=last[0].id, no_router=True, override=override,
            revise_draft=st.get("revise_draft"), device_id=last[1].device_id,
        )
        if not isinstance(answered, StreamingResponse):
            return answered  # refused: the waiting reply stays
        return _replacing(answered, thread_id, last[0].id)
    # The thread is marked as retrying by the stream itself (_answer), so a
    # client that drops before the first byte leaves no mark behind.
    return await _answer(
        thread_id, thread.person_id, has_images=bool(asked_images), replace_id=last[0].id,
        question=last[1].content or "", thread_title=thread.title,
        # Who is asking is checked again for the new reply (N1).
        request=request,
    )


async def _memory_retry(
    thread_id: int, old_id: int, question_id: int, question: str, request: Request,
) -> StreamingResponse:
    """"Try again" on the model's reply to a memory command: the memory
    step does it, for the person of the device retrying (proven as for a
    send: chat_memory.caller_asker), and its reply replaces the model's in
    the same transaction (``done`` carries ``replaces``, as a retry's
    does)."""
    if thread_id in _retrying:
        return _retry_refused("already_retried", "this reply is already being tried again")
    _retrying.add(thread_id)
    try:
        async with session_scope() as s:
            mem = await chat_memory.reply(s, thread_id=thread_id, content=question,
                                          before_id=question_id, request=request)
            if mem is None:  # pragma: no cover - the caller checked it is a command
                mem = chat_memory.Reply(MEMORY_FAILED_TEXT, {"model_role": chat_memory.MODEL_ROLE,
                                                             "memory": {"action": "failed"}})
            gone = (await s.execute(
                text("DELETE FROM chat_messages WHERE id = :id AND thread_id = :t AND role = 'assistant' "
                     "RETURNING id"),
                {"id": old_id, "t": thread_id},
            )).first()
            if gone is None:
                await s.rollback()
                return _retry_refused("already_retried", "this reply was already tried again")
            row = (await s.execute(
                text(
                    """
                    INSERT INTO chat_messages AS m (thread_id, role, content, model, error, stats)
                    VALUES (:t, 'assistant', :c, NULL, NULL, CAST(:st AS JSONB))
                    RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
                    """.format(cols=_MSG_COLUMNS)
                ),
                {"t": thread_id, "c": mem.text, "st": json.dumps(mem.stats)},
            )).mappings().first()
            await s.execute(text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"), {"t": thread_id})
            await _notify_chat(s, "message")
            await s.commit()
    finally:
        _retrying.discard(thread_id)

    async def sse() -> AsyncIterator[str]:
        yield f"event: delta\ndata: {json.dumps({'text': mem.text})}\n\n"
        yield f"event: done\ndata: {json.dumps(_msg_dict(row) | {'replaces': old_id}, default=str)}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class HeadsUpAnswer(BaseModel):
    """The person's pick on a heads-up card (documents plan D3)."""
    message_id: int
    option: str = Field(..., min_length=1, max_length=32)
    # This device's switch and silenced kinds, as a send carries them.
    heads_up: Optional[_docs.HeadsUpBody] = None


@router.post(
    "/threads/{thread_id}/heads-up",
    dependencies=SEND,
    responses={409: {"description": '{"detail": "...", "code": "..."}: `not_a_card` (the message is no heads-up '
                                    "card), `already_answered` (an option was picked already), `stale` (a newer "
                                    "message followed the card), `bad_option` (not one of the card's options)"}},
)
async def answer_heads_up(
    thread_id: int, body: HeadsUpAnswer, request: Request, viewer: Viewer = VIEWER,
) -> Any:
    """The person's pick on a heads-up card: the card row keeps it
    (``doc.heads_up.chosen``) and the question before it is answered that
    way, streamed as ``POST .../messages`` streams ("try anyway": as it
    would have been; "calculate exactly": the model lists the numbers and
    the app adds them up; "go ahead": the long summary's job starts). A
    card is answered once, and only while it is the thread's last
    message."""
    async with session_scope() as s:
        thread = await chat_access.thread_for(s, thread_id, viewer, Action.WRITE)
        card = (await s.execute(text(
            "SELECT id, doc FROM chat_messages WHERE id = :m AND thread_id = :t AND role = 'assistant'"),
            {"m": body.message_id, "t": thread_id})).first()
        if card is None:
            raise HTTPException(status_code=404, detail="message not found")
        doc = card.doc if isinstance(card.doc, dict) else json.loads(card.doc or "null") or {}
        hu = doc.get("heads_up") if isinstance(doc, dict) else None
        if doc.get("mode") != "heads_up" or not isinstance(hu, dict):
            return _retry_refused("not_a_card", "that message is no heads-up card")
        if hu.get("chosen"):
            return _retry_refused("already_answered", "that card was answered already")
        if body.option not in [str((o or {}).get("id")) for o in hu.get("options") or []]:
            return _retry_refused("bad_option", "that isn't one of the card's options")
        last = (await s.execute(text("SELECT max(id) FROM chat_messages WHERE thread_id = :t"),
                                {"t": thread_id})).scalar_one()
        if last != card.id:
            return _retry_refused("stale", "a newer message followed that card; ask again")
        asked = (await s.execute(text(
            "SELECT id, content, images FROM chat_messages WHERE thread_id = :t AND role = 'user' AND id < :m "
            "ORDER BY id DESC LIMIT 1"), {"t": thread_id, "m": card.id})).first()
        if asked is None or not (asked.content or "").strip():
            return _retry_refused("not_a_card", "that card has no question to answer")
        # The pick is kept once: a second tap (or another device) finds it set.
        took = (await s.execute(text(
            "UPDATE chat_messages SET doc = jsonb_set(doc, '{heads_up,chosen}', to_jsonb(CAST(:o AS TEXT))) "
            "WHERE id = :m AND COALESCE(doc->'heads_up'->>'chosen', '') = '' RETURNING id"),
            {"o": body.option, "m": card.id})).first()
        if took is None:
            return _retry_refused("already_answered", "that card was answered already")
        await _notify_chat(s, "message")
        await s.commit()
    kind = str(hu.get("kind") or "")
    if body.option == "choose_another":
        # Nothing to answer: the person picks another picture.
        return {"chosen": body.option, "message_id": card.id}
    stop_title_jobs()
    prefs = (body.heads_up or _docs.HeadsUpBody()).prefs(chosen=(kind, body.option))
    return await _answer(
        thread_id, thread.person_id, has_images=kind in _headsup.PICTURE_KINDS and bool(asked.images),
        question=asked.content, thread_title=thread.title,
        request=request, documents=[], user_row_id=asked.id, heads_up=prefs,
        # The card is the app's, not the conversation: the model never sees
        # it (review round 1), as a retry leaves out the row it replaces.
        skip_row_id=card.id,
    )


async def _answer(
    thread_id: int,
    person_id: int | None,
    *,
    has_images: bool,
    override: str | None = None,
    replace_id: int | None = None,
    question: str = "",
    thread_title: str | None = None,
    request: Request | None = None,
    documents: list[dict[str, Any]] | None = None,
    user_row_id: int | None = None,
    heads_up: Any = None,
    skip_row_id: int | None = None,
    revise_draft: int | None = None,
    device_id: str | None = None,
    no_router: bool = False,
) -> StreamingResponse:
    """The SSE reply to the thread's last question (:func:`send_message`,
    and :func:`retry_reply` with ``replace_id``: the reply it replaces,
    left out of what the model sees and deleted once the new one is
    written). ``question`` is the message being answered, ``documents``
    the ones it carried and ``user_row_id`` its row (a send only).
    ``heads_up``: the device's heads-up prefs and a pick on a card
    (chat_documents.HeadsUpPrefs)."""
    override = (override or "").strip()
    if override and llm_endpoint.active():
        # A name picked before the model server changed: that server hasn't
        # got it, so the thread's usual model answers.
        rows = await ollama_client.tags_or_none()
        if rows is not None and not ollama_client.model_installed(override, rows):
            override = ""
    model = override or (
        llm_endpoint.model("vision") if has_images else llm_endpoint.model("qa")
    )
    model_role = "override" if override else ("vision" if has_images else "chat")

    # A thread with documents: find, then answer (chat_documents.plan_reply).
    # A retry never has one: a document reply is not the chat model's to
    # write again (reply_retryable).
    plan: Any = None
    # A draft turn (chat_drafts.py, documents plan D4): a request for a
    # resume, cover letter or letter, a revision of the thread's draft
    # ("shorter"), or "print it". Ahead of the documents' find-then-answer.
    dturn: Any = None
    if replace_id is None and revise_draft is None:
        # "print this" with an attachment: the print card, no model asked.
        dturn = await _drafts.attachment_print_turn(thread_id, question, current=bool(has_images or documents))
        if dturn is not None:
            model_role = "draft"
    if dturn is None and not has_images and replace_id is None and not documents:
        dturn = await _drafts.plan_turn(thread_id, question, revise_draft=revise_draft, device_id=device_id)
        if dturn is not None:
            model_role = "draft"
    if dturn is not None and dturn.immediate is None and _ai_turned_off():
        # A draft the model would write ("print it" is the card alone).
        refuse_ai_off()
    if dturn is None and not has_images and replace_id is None and not documents and revise_draft is None:
        # "show me photos of the dog" (chat_media.py, media slice 6): the
        # household's photos and videos, answered by the app with result
        # cards, no model asked. Ahead of a documents thread's find.
        mreq = _media.fast_request(question)
        if mreq is not None:
            mturn = await _media.answer(mreq.q, request, mreq)
            return await _immediate_reply(thread_id, mturn.text, {"model_role": "media", "media": mturn.media})
    if (dturn is None and not has_images and replace_id is None and not documents and revise_draft is None
            and user_row_id is not None and skip_row_id is None and not no_router):
        # A house command ("announce dinner is ready", "set a timer"): done
        # by the house's router, as the chat mic does it, and its reply is
        # the house's (the router hop, above :func:`send_voice`). After the
        # chat's own steps that win (memory, house facts, drafts and print,
        # the photo search); ahead of documents, help, lookups and the model.
        try:
            kind = await _router_hop_kind(thread_id, question, user_row_id, thread_title)
        except Exception as e:  # noqa: BLE001 — never a raw 500 in the chat
            # The planning failed here (2026-11-29: a fast path's lazy import
            # the web's import guard refused): the core, which routes it for
            # real, decides; a turn it doesn't take is the chat's.
            log.warning("chat: planning a house command failed (thread %s): %s",
                        thread_id, type(e).__name__)
            kind = "maybe"
        if kind is not None:
            async def rest() -> StreamingResponse:
                # The house left it to the chat: the rest of this answer.
                return await _answer(
                    thread_id, person_id, has_images=has_images, override=override, question=question,
                    thread_title=thread_title, request=request, documents=documents, user_row_id=user_row_id,
                    heads_up=heads_up, revise_draft=revise_draft, device_id=device_id, no_router=True,
                )

            if _ai_turned_off():
                # AI off: the house's hop runs before the reply starts, so a
                # turn the house leaves to the chat model is refused like any
                # other model turn (nothing kept), not answered in a stream.
                hop = await _router_hop(thread_id, question, user_row_id, request, device_id)
                if not await _house_has_it(kind, hop, thread_id, user_row_id):
                    refuse_ai_off()
                return _router_stream(kind, thread_id, question, user_row_id, request, device_id, rest, hop=hop)
            return _router_stream(kind, thread_id, question, user_row_id, request, device_id, rest)
    if _ai_turned_off():
        # Everything from here is the chat model's: documents, help,
        # lookups, the model (a house command was the hop's, above).
        refuse_ai_off()
    # A model on the internet nobody has agreed to is sent nothing: the reply
    # says so. A fixed card that asks no model ("print this") still works, and
    # a model that can't be checked is left to the gate at the request.
    waiting = await asyncio.to_thread(
        model_place.consent_refusal, "vision" if has_images and not override else "qa", model)
    if waiting is not None and not (dturn is not None and dturn.immediate is not None):
        if replace_id is not None:  # "try again": the reply it had stays
            return _retry_refused("model_waiting", waiting)
        # What the message asked for is kept, for "try again".
        return await _immediate_reply(thread_id, waiting, {
            "model_role": "model_waiting", "override": override, "revise_draft": revise_draft})
    if not has_images and replace_id is None and dturn is None:
        previous = await _docs.previous_question(thread_id, before_id=user_row_id)
        plan = await _docs.plan_reply(thread_id, question, documents or [], previous, heads_up)
        if plan is not None and not override:
            model_role = "documents"
    if plan is not None and plan.long:
        # A summary of documents longer than one pass: read in parts by a
        # job that carries on if the page goes, with progress, stop and the
        # reply written when it ends (chat_doc_jobs.py, documents plan D2).
        _docs._require_ai()
        docs = [{"token": d.get("token"), "name": d.get("name"), "parts": d.get("parts") or []} for d in plan.docs]
        # The heads-up first (D3): a job that will take a long while here
        # (its measured estimate), or pages it can't read, gets its card.
        running = _jobs.live_thread_job(thread_id)
        card_plan, hu_notes = (None, []) if running is not None else await _docs.long_heads_up(
            plan, thread_id, heads_up, await _jobs.summary_facts(docs, override or None))
        if card_plan is not None:
            plan = card_plan
        else:
            # One job a thread: a second "summarize" follows the one reading;
            # and at most MAX_RUNNING in the house (review round 1).
            claim = await _jobs.claim_thread(thread_id)
            if isinstance(claim, _jobs.Job):
                return _jobs.stream_thread_job(claim)
            if claim == "busy":
                plan.long, plan.immediate, plan.found = False, _jobs.BUSY_TEXT, False
            else:
                job = await _jobs.start_thread_job(thread_id, user_row_id, plan.question, docs,
                                                   model=override or None, notes=hu_notes)
                return _jobs.stream_thread_job(job)
    if plan is not None and plan.mode == "heads_up":
        # The card is the reply: said by the app, no model asked.
        model_role = "heads_up"

    refusal: tuple[str, str] | None = None
    if model_role == "vision":
        if not model.strip():
            refusal = _missing_text(model, model_role)
        else:
            tags = await ollama_client.tags_or_none()
            if tags is not None and not ollama_client.model_installed(model, tags):
                refusal = _missing_text(model, model_role)

    if refusal is None and has_images and replace_id is None and not override and plan is None:
        # A picture to read, measured too blurry: its heads-up card first.
        card_plan = await _picture_heads_up(thread_id, user_row_id, question, heads_up)
        if card_plan is not None:
            plan, model_role = card_plan, "heads_up"
        elif user_row_id is not None and _letter.letter_request(question):
            # "What does this letter say?" (documents plan D6): read, then
            # explained and checked (chat_letters.py).
            return await _letter_reply(thread_id, user_row_id, question, heads_up)

    # The text model can't read pictures, so a text turn leaves the
    # thread's earlier ones out (see _history_for_model). A turn that may
    # carry pictures is cut to the vision window, less the system message
    # (at its longest: with the pictures paragraph) and room for the reply.
    with_images = model_role not in ("chat", "documents", "draft")
    history: list[dict[str, Any]] = []
    window: dict[str, Any] = {}
    profile = model_system = None
    if dturn is not None:
        # The draft's own prompt (the one version being revised, or the
        # request and the skeleton): no thread history, no profile.
        history = [m for msgs in dturn.passes[:1] for m in msgs if m["role"] != "system"]
    elif refusal is None and plan is not None:
        # Answered from the documents: the passages and the question are the
        # whole prompt (no earlier replies: an answer comes only from what
        # the app found), the rules after who is answering.
        # No profile in a document turn (review round 1): the person's
        # memories have no business next to a stranger's file.
        if plan.immediate is None:
            history = [{"role": "user", "content": plan.user}]
    elif refusal is None:
        profile = await _thread_profile(person_id)
        if with_images:
            model_system = await ollama_client.model_system_or_none(model)
        budget = None
        ctx = (core_settings.ollama_vision_num_ctx or core_settings.ollama_num_ctx) if with_images else 0
        if ctx:
            longest = ollama_client.chat_system_prompt(profile, pictures=True, model_system=model_system)
            budget = max(0, ctx - _text_tokens(longest) - _reply_room())
        history = await _history_for_model(
            thread_id, with_images=with_images, budget=budget, exclude_id=replace_id if replace_id is not None else skip_row_id, window=window,
            model=model,
        )
    # A call that carries pictures: no reasoning before the answer (only
    # the answer is streamed, so the reader would wait in silence), and the
    # vision context window, which four pictures need.
    vision_call = any(m.get("images") for m in history)
    # Who is answering (:func:`chat_system_prompt`), first in every call.
    system = {
        "role": "system",
        "content": ollama_client.chat_system_prompt(
            profile, pictures=vision_call, model_system=model_system,
        ),
    }
    # A help turn: the help desk's instruction and its material instead.
    help_turn = None
    fixed_reply: str | None = None
    if dturn is not None and dturn.passes:
        system = dturn.passes[0][0]
    if refusal is None and not override and plan is None and dturn is None:
        help_turn = await _help_turn(
            question, thread_title=thread_title, request=request, history=history,
            vision_call=vision_call, model=model,
        )
        if help_turn is not None:
            system = {
                "role": "system",
                "content": help_answer.system_prompt(help_turn, bot=core_settings.bot_name, pictures=vision_call)
                + (("\n\n" + model_system.strip()) if model_system and model_system.strip() else ""),
            }
            if not help_turn.covered:
                fixed_reply = help_answer.not_covered_answer(help_turn)
            elif help_turn.task_answer is not None:
                # An admin's job: its fixed answer, by who is asking (the
                # steps for a proven admin, else who and where); no model.
                fixed_reply = help_turn.task_answer
    if plan is not None and plan.immediate is None:
        system["content"] += "\n\n" + plan.rules
    if (refusal is None and plan is None and dturn is None and fixed_reply is None
            and house_facts.wants_facts(question)):
        # A privacy-worded question the closed set didn't take: a fixed
        # answer from the house's facts, no model (house_facts.privacy_summary;
        # the model given the facts still made up privacy claims, 2026-11-25).
        try:
            facts = await house_facts.read(
                chat=True, get_setting=house_facts.snapshot_setting(get_cached_snapshot()),
                scope=session_scope,
            )
            fixed_reply = house_facts.privacy_summary(facts)
        except Exception as e:  # noqa: BLE001 — still an honest answer
            log.warning("chat: house facts read failed: %s: %s", type(e).__name__, str(e)[:200])
            fixed_reply = f"{house_facts.CANT_CHECK} {house_facts.PRIVACY_POINTER}"
    # A chat with videos (chat_videos.py): a plain text turn is told what
    # was heard and what the frames might show, and answers from that.
    video_rules: str | None = None
    if refusal is None and plan is None and dturn is None and help_turn is None and not vision_call:
        try:
            video_rules = await _videos.chat_rules(thread_id)
        except Exception as e:  # noqa: BLE001 — the question is still answered
            log.warning("chat: the videos of thread %s are unreadable: %s", thread_id, type(e).__name__)
            video_rules = None
        if video_rules:
            system["content"] += "\n\n" + video_rules
    # A chat that searched its photos and videos (chat_media.py): a later
    # plain text turn is given the latest results, fenced as untrusted
    # data (captions, tags and text from the pictures).
    media_rules: str | None = None
    # What is in the library's pictures and videos only goes to a model in
    # the home (model_place.library_ok), the thread's own model included.
    if (refusal is None and plan is None and dturn is None and help_turn is None and not vision_call
            and await asyncio.to_thread(model_place.library_ok, "qa", model)):
        try:
            media_rules = await _media.rules(thread_id)
        except Exception as e:  # noqa: BLE001 — the question is still answered
            log.warning("chat: the photo results of thread %s are unreadable: %s", thread_id, type(e).__name__)
            media_rules = None
        if media_rules:
            system["content"] += "\n\n" + media_rules
    # Lookups (part 5, W1): a plain text turn (not help, documents,
    # pictures, a draft or a retry) is told about LOOK_UP / READ_PAGE, and a
    # "look up …" or "what does this page say: …" needs no model to say so.
    # A draft turn's prompt is the draft's alone (its model writes the
    # document, never a lookup line).
    lookups_offered = (
        refusal is None and help_turn is None and plan is None and dturn is None and not vision_call
        and replace_id is None
    )
    # A turn that carries a video's block (security audit round 6, DOC-10)
    # takes only the person's own typed "look up …": the model is not told
    # about LOOK_UP / READ_PAGE and its reply is never read as a proposal,
    # so words from a video (its speech, a sign in a frame, its name) can't
    # send a search out, as on a document or picture turn.
    # The same for a turn carrying photo results (words in a picture).
    model_lookups = lookups_offered and not video_rules and not media_rules
    proposal: lookup_answer.Proposal | None = None
    thread_allowed = False
    if lookups_offered:
        proposal = lookup_answer.fast_path(question)
        if proposal is None and lookup_answer.is_bare_followup(question):
            # "how about now?" after a lookup: the same words again (the
            # chat's internet may have been turned on since).
            earlier = await _previous_lookup_query(thread_id)
            if earlier:
                proposal = lookup_answer.Proposal("search", earlier)
        if model_lookups:
            system["content"] += "\n\n" + lookup_answer.tool_prompt(internet=not egress.internet_turned_off())
    # A lookup taken from the person's own words ("look up …", or "how
    # about now?" repeating the earlier one) is theirs, not the model's.
    person_proposal = proposal is not None
    if lookups_offered:
        async with session_scope() as s:
            thread_allowed = bool((await s.execute(
                text("SELECT internet_allowed FROM chat_threads WHERE id = :id"), {"id": thread_id},
            )).scalar_one_or_none())
    # The photo and video search (chat_media.py): offered to the model only
    # when the message talks about photos or videos, as the voice tool gate.
    media_tool = lookups_offered and proposal is None and _ask.mentions_media(question)
    if media_tool:
        system["content"] += "\n\n" + _ask.TOOL_PROMPT
    num_ctx = (core_settings.ollama_vision_num_ctx if vision_call else 0) or core_settings.ollama_num_ctx
    stream_knobs: dict[str, Any] = (
        {"think": False, "num_ctx": core_settings.ollama_vision_num_ctx} if vision_call else {}
    )
    if media_rules and llm_endpoint.active():
        stream_knobs["home_only"] = True  # the photo results in the prompt
    async with session_scope() as s:
        in_thread = (
            await s.execute(
                text(
                    """
                    SELECT COUNT(*) FROM chat_messages
                     WHERE thread_id = :id AND error IS NULL
                       AND id <> COALESCE(CAST(:skip AS BIGINT), -1)
                    """
                ),
                {"id": thread_id, "skip": replace_id},
            )
        ).scalar_one()

    async def sse() -> AsyncIterator[str]:
        # A retry marks its thread for as long as it streams (set and
        # cleared here, never outside the stream); a second one that got
        # this far ends at once with already_retried, writing nothing.
        claimed = False
        if replace_id is not None:
            if thread_id in _retrying:
                payload = {"detail": "this reply is already being tried again", "code": "already_retried",
                           "model": model}
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                return
            _retrying.add(thread_id)
            claimed = True
        # The model is the reply's while it streams: no title job runs.
        _reply_started()
        try:
            async for event in _reply_events():
                yield event
        finally:
            if claimed:
                _retrying.discard(thread_id)
            _reply_finished()

    async def _reply_events() -> AsyncIterator[str]:
        nonlocal proposal
        chunks: list[str] = []
        error: str | None = None
        code: str | None = None
        ollama_stats: dict[str, Any] = {}
        started = time.monotonic()
        first_token_ms: float | None = None
        doc: dict[str, Any] | None = None
        draft: dict[str, Any] | None = None
        media_q: str | None = None
        media_card: dict[str, Any] | None = None
        if dturn is not None and dturn.immediate is not None:
            # "print it": the print card, with no model asked.
            first_token_ms = 0.0
            chunks.append(dturn.immediate)
            draft = dturn.immediate_card()
            yield f"event: delta\ndata: {json.dumps({'text': dturn.immediate})}\n\n"
        elif dturn is not None:
            # The draft streams as the model writes it; the done row is the
            # card (its one line, and the version it wrote).
            async for ev in _voice_first_events():
                yield ev
            yield f"event: status\ndata: {json.dumps({'state': 'drafting', 'action': dturn.action})}\n\n"
            try:
                async for delta in dturn.stream(model=model, stats=ollama_stats):
                    if first_token_ms is None:
                        first_token_ms = (time.monotonic() - started) * 1000
                    chunks.append(delta)
                    yield f"event: delta\ndata: {json.dumps({'text': delta})}\n\n"
            except Exception as e:  # noqa: BLE001 — surfaced as an SSE error event
                code, error = _failure(e, model, model_role)
                log.warning("chat draft failed (thread %s, model %s, %s): %s: %s",
                            thread_id, model, code, type(e).__name__, str(e)[:500])
            if error is None:
                try:
                    line, draft = await dturn.finish("".join(chunks))
                    chunks = [line]
                except ValueError:
                    chunks = []
            else:
                chunks = []
        elif refusal is not None:
            code, error = refusal
            log.info("chat refused up front (thread %s, model %r): %s", thread_id, model, code)
        elif fixed_reply is not None:
            # Help that found nothing, or an admin's job (admin_tasks): the
            # fixed line, no model asked.
            chunks.append(fixed_reply)
            yield f"event: delta\ndata: {json.dumps({'text': fixed_reply})}\n\n"
        elif proposal is not None:
            pass    # a lookup asked for in so many words: no model first
        elif plan is not None and plan.immediate is not None:
            # Said by the app, with no model asked: nothing found, or an
            # attachment with no question.
            first_token_ms = 0.0
            chunks.append(plan.immediate)
            doc = plan.doc_json()
            yield f"event: delta\ndata: {json.dumps({'text': plan.immediate})}\n\n"
        else:
            # A document turn shows nothing until the app has checked the
            # reply (review round 1): the client gets "checking" now and
            # the checked text, once, at the end.
            async for ev in _voice_first_events():
                yield ev
            checking = plan is not None
            if checking:
                yield f"event: status\ndata: {json.dumps({'state': 'checking'})}\n\n"
            # While a reply might still be a lookup proposal ("LOOK_UP: …"),
            # its first characters are held back, so a proposal never
            # reaches the screen as text.
            held = ""
            holding = model_lookups or media_tool
            proposing = False
            stop = REPLY_STOP.get()
            try:
                async with contextlib.aclosing(ollama_client.chat_stream(
                    [system, *history], model=model, stats=ollama_stats,
                    num_predict=_reply_cap(), **stream_knobs,
                )) as stream:
                    async for delta in stream:
                        if stop is not None and stop.is_set():
                            break   # away chat's stop: kept as far as it got
                        if first_token_ms is None:
                            first_token_ms = (time.monotonic() - started) * 1000
                        if holding:
                            held += delta
                            head = held.lstrip()
                            maybe = ((model_lookups and lookup_answer.may_be_proposal(head))
                                     or (media_tool and _ask.may_be_tool(head)))
                            if not proposing and len(head) < 12 and maybe:
                                continue
                            if (proposing or (model_lookups and _PROPOSAL_START.match(head))
                                    or (media_tool and _ask.TOOL_START.match(head))):
                                proposing = True
                                first_line = head.split("\n", 1)
                                if (len(first_line) > 1 and first_line[0].strip()) or len(head) > 400:
                                    break       # the proposal's line is complete
                                continue
                            holding = False
                            delta, held = held, ""
                        chunks.append(delta)
                        if not checking:
                            yield f"event: delta\ndata: {json.dumps({'text': delta})}\n\n"
                if held:
                    media_q = _ask.parse_tool(held) if (proposing and media_tool) else None
                    proposal = (lookup_answer.parse_proposal(held)
                                if (proposing and model_lookups and media_q is None) else None)
                    if proposal is None and media_q is None:
                        chunks.append(held)
                        yield f"event: delta\ndata: {json.dumps({'text': held})}\n\n"
                if chunks and proposal is None and media_q is None and ollama_stats.get("done_reason") == "length":
                    # The cap stopped it (a loop, or an answer that long):
                    # end it visibly, the same in the stream and the row.
                    tail = "…" + CUT_OFF_NOTE
                    chunks.append(tail)
                    if not checking:
                        yield f"event: delta\ndata: {json.dumps({'text': tail})}\n\n"
            except Exception as e:  # noqa: BLE001 — surfaced as an SSE error event
                code, error = _failure(e, model, model_role)
                # The detail is for whoever reads the log; the user gets
                # the plain sentence (it would name hosts, ports, URLs).
                log.warning(
                    "chat stream failed (thread %s, model %s, %s): %s: %s",
                    thread_id, model, code, type(e).__name__, str(e)[:500],
                )

        if media_q is not None and error is None:
            # The model asked for the photo and video search: the app
            # answers with the results (chat_media.py), never the model.
            mturn = await _media.answer(media_q, request)
            chunks, media_card = [mturn.text], mturn.media
            yield f"event: delta\ndata: {json.dumps({'text': mturn.text})}\n\n"

        if proposal is not None and error is None:
            # A lookup: local sources answer at once; anything that would
            # leave the house waits for the person's allow (the card).
            async for event in _lookup_turn(
                request, thread_id=thread_id, question=question, proposal=proposal,
                model=model, history=history, thread_allowed=thread_allowed,
                from_model=not person_proposal,
            ):
                yield event
            schedule_title_job(thread_id)
            return

        content = "".join(chunks)
        if help_turn is not None and fixed_reply is None and content and error is None:
            # Links no passage gave lose their target; the sources the
            # code knows it gave go under the reply. The done row carries
            # the result; the footer streams too.
            final = help_answer.finish(help_turn, content)
            if final.startswith(content) and len(final) > len(content):
                yield f"event: delta\ndata: {json.dumps({'text': final[len(content):]})}\n\n"
            content = final
        if not content and error is None:
            code, error = _plain(ERR_EMPTY, model, model_role)
        if plan is not None and plan.immediate is None and error is None:
            # The app's check: citations only of passages it gave, quotes
            # word for word, "I couldn't find that" said exactly. Only now
            # does the reply reach the client.
            content, doc = plan.finish(content)
            yield f"event: delta\ndata: {json.dumps({'text': content})}\n\n"
        elif plan is not None and plan.immediate is None:
            # The model failed partway through a document answer: what it
            # had written was never checked, so none of it is kept or sent
            # (review round 2); the error says what happened.
            content = ""
        claimed: str | None = None
        claim_reason: str | None = None
        if (error is None and content and refusal is None and fixed_reply is None and plan is None
                and dturn is None and media_card is None and help_turn is None):
            # With a picture, the words are about it ("add these to my list"
            # under a receipt): only a claim is replaced then.
            claim_reason = typed_chat.backstop_reason(
                content, "" if has_images else question, house_names.known_names())
        if claim_reason is not None:
            # The backstop (Core, 2026-11-28; by intent 2026-11-29): the
            # model's reply says a house action was done, or will be, or the
            # person asked for one, and none ran this turn (a house command
            # is the router hop's, above). The honest line instead,
            # replacing what streamed; the original stays in the stats. The
            # same for away chat, whose sends come through here.
            claimed, content = content, typed_chat.NO_CLAIM_TEXT
            log.info("chat reply replaced (%s, thread %s)", claim_reason, thread_id)
            yield f"event: replace\ndata: {json.dumps({'text': content})}\n\n"
        if refusal is not None:
            # No reply was attempted, so there are no reply figures.
            stats: dict[str, Any] = {"model_role": model_role}
        else:
            stats = _reply_stats(
                ollama_stats,
                first_token_ms=first_token_ms,
                wall_ms=(time.monotonic() - started) * 1000,
                context_sent=len(history),
                context_in_thread=int(in_thread),
                model_role=model_role,
                num_ctx=num_ctx,
            )
            # Where the model's view of the thread began, when it didn't
            # see all of it (the app's window divider).
            if window.get("from_id") is not None and len(history) < int(in_thread):
                stats["window_from_id"] = window["from_id"]
        if code is not None:
            stats["error_code"] = code
        if claimed is not None:
            stats["claim_replaced"] = True
            stats["claimed_text"] = claimed
            stats["claim_reason"] = claim_reason
        if media_card is not None:
            stats["model_role"] = "media"
            stats["media"] = media_card
        if help_turn is not None:
            stats["help"] = {
                "covered": help_turn.covered,
                "sources": [src.as_dict() for src in help_turn.sources],
                "model_asked": fixed_reply is None,
            }
            if help_turn.task is not None:
                # For debugging only (N1): which admin job, and whether the
                # steps (a proven admin) or the member line was given.
                stats["help"]["admin_task"] = help_turn.task.key
                stats["help"]["admin_steps"] = help_turn.admin
        if replace_id is not None:
            async for event in _finish_retry(replace_id, content, error, code, stats):
                yield event
            return
        if draft is not None and draft.get("print_attachment"):
            # An attachment's print card is its own key, never a draft's
            # (apps from before it would draw a broken draft card).
            stats["print_attachment"] = draft.pop("print_attachment")
            draft = None
        async with session_scope() as s:
            row = (
                await s.execute(
                    text(
                        """
                        INSERT INTO chat_messages AS m (thread_id, role, content, model, error, stats, doc, draft)
                        VALUES (:t, 'assistant', :c, :m, :e, CAST(:st AS JSONB), CAST(:doc AS JSONB),
                                CAST(:draft AS JSONB))
                        RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
                        """.format(cols=_MSG_COLUMNS)
                    ),
                    {"t": thread_id, "c": content,
                     "m": None if (fixed_reply is not None or (plan is not None and plan.immediate is not None)
                                   or (dturn is not None and dturn.immediate is not None)) else model,
                     "e": error, "st": json.dumps(stats), "doc": json.dumps(doc) if doc is not None else None,
                     "draft": json.dumps(draft) if draft is not None else None},
                )
            ).mappings().first()
            await s.execute(
                text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"),
                {"t": thread_id},
            )
            await _notify_chat(s, "message")
            await s.commit()
        if error is not None:
            payload = {"detail": error, "code": code, "model": model}
            yield f"event: error\ndata: {json.dumps(payload)}\n\n"
        yield f"event: done\ndata: {json.dumps(_msg_dict(row))}\n\n"
        if error is None and model_role != "heads_up":
            schedule_title_job(thread_id)

    async def _finish_retry(
        old_id: int, content: str, error: str | None, code: str | None, stats: dict[str, Any],
    ) -> AsyncIterator[str]:
        """The end of a retry. Failed: nothing is written; the error, then
        the kept reply. Done: the old reply is deleted first, in the same
        transaction as the new one is written; when it is already gone
        (another try again replaced it), nothing is written and the stream
        ends with the ``already_retried`` error."""
        if error is not None:
            async with session_scope() as s:
                kept = (
                    await s.execute(
                        text(
                            """
                            SELECT {cols}, NULL::text AS device_name, NULL::text AS speaker_name
                              FROM chat_messages m WHERE m.id = :id AND m.thread_id = :t
                            """.format(cols=_MSG_COLUMNS)
                        ),
                        {"id": old_id, "t": thread_id},
                    )
                ).mappings().first()
            yield f"event: error\ndata: {json.dumps({'detail': error, 'code': code, 'model': model})}\n\n"
            if kept is not None:
                yield f"event: done\ndata: {json.dumps(_msg_dict(kept) | {'kept': True})}\n\n"
            return
        async with session_scope() as s:
            gone = (
                await s.execute(
                    text(
                        """
                        DELETE FROM chat_messages
                         WHERE id = :id AND thread_id = :t AND role = 'assistant'
                        RETURNING id
                        """
                    ),
                    {"id": old_id, "t": thread_id},
                )
            ).first()
            if gone is None:
                await s.rollback()
                payload = {"detail": "this reply was already tried again", "code": "already_retried", "model": model}
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                return
            row = (
                await s.execute(
                    text(
                        """
                        INSERT INTO chat_messages AS m (thread_id, role, content, model, error, stats)
                        VALUES (:t, 'assistant', :c, :m, NULL, CAST(:st AS JSONB))
                        RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
                        """.format(cols=_MSG_COLUMNS)
                    ),
                    {"t": thread_id, "c": content, "m": model, "st": json.dumps(stats)},
                )
            ).mappings().first()
            await s.execute(text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"), {"t": thread_id})
            await _notify_chat(s, "message")
            await s.commit()
        yield f"event: done\ndata: {json.dumps(_msg_dict(row) | {'replaces': old_id})}\n\n"
        schedule_title_job(thread_id)

    return StreamingResponse(
        sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _immediate_reply(thread_id: int, content: str, stats: dict[str, Any]) -> StreamingResponse:
    """A reply the app says itself (no model asked), as the send's SSE:
    one ``delta`` with the whole text, then ``done`` with the row. With AI
    off, a new chat's first reply carries the AI-off line
    (:func:`_ai_off_first_reply`)."""
    row = await _insert_assistant_row(thread_id, content=content, model=None, error=None, stats=stats)
    row = await _ai_off_first_reply(thread_id, row)
    said = row["content"] if row is not None and row["content"] is not None else content

    async def sse() -> AsyncIterator[str]:
        yield f"event: delta\ndata: {json.dumps({'text': said})}\n\n"
        yield f"event: done\ndata: {json.dumps(_msg_dict(row), default=str)}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _insert_assistant_row(
    thread_id: int, *, content: str, model: str | None, error: str | None, stats: dict[str, Any],
    used_internet: bool = False, doc: dict[str, Any] | None = None,
) -> Any:
    """Write one assistant row (and touch the thread), returning it as the
    message reads (``_MSG_COLUMNS``)."""
    async with session_scope() as s:
        row = (
            await s.execute(
                text(
                    """
                    INSERT INTO chat_messages AS m (thread_id, role, content, model, error, stats, doc)
                    VALUES (:t, 'assistant', :c, :m, :e, CAST(:st AS JSONB), CAST(:doc AS JSONB))
                    RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
                    """.format(cols=_MSG_COLUMNS)
                ),
                {"t": thread_id, "c": content, "m": model, "e": error, "st": json.dumps(stats),
                 "doc": json.dumps(doc) if doc is not None else None},
            )
        ).mappings().first()
        await s.execute(
            text(
                "UPDATE chat_threads SET updated_at = now()"
                + (", used_internet = true" if used_internet else "")
                + " WHERE id = :t"
            ),
            {"t": thread_id},
        )
        await _notify_chat(s, "message")
        await s.commit()
    return row


# ─── Lookups (assistant plan part 5, W1) ────────────────────────────────────
# A reply that starts like a proposal: held back until its line is complete.
_PROPOSAL_START = re.compile(r"^\W*(?:look[_ ]?up|read[_ ]?page)\s*[:(]", re.I)
# How long the hop to the core's lookup may take (several sources, each
# capped at 8 s, and a page of up to 2 MB).
_LOOKUP_TIMEOUT_SEC = 45.0


def _lookup_client() -> httpx.AsyncClient:
    """The client for the hop to the core's ``POST /v1/phone/lookup`` (a
    seam: the tests hand the real core app, or a fake, in its place)."""
    return httpx.AsyncClient(timeout=_LOOKUP_TIMEOUT_SEC)


def always_allow() -> bool:
    """The household's "Always allow internet" (Settings → Chat & AI →
    Search), read live: a save is seen on the next message."""
    return live_env.flag("lookup_always_allow", bool(getattr(core_settings, "lookup_always_allow", False)))


class _LookupFailed(Exception):
    def __init__(self, status: int, detail: str, code: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.code = code


async def _core_lookup(request: Request | None, proposal: lookup_answer.Proposal, *, internet: bool,
                       web_only: bool = False) -> dict[str, Any]:
    """The core's lookup with the caller's own credentials: the payload of
    ``POST /v1/phone/lookup``. Raises :class:`_LookupFailed`."""
    body: dict[str, Any] = (
        {"url": proposal.query} if proposal.kind == "page" else {"query": proposal.query, "internet": internet}
    )
    if web_only and proposal.kind == "search":
        body["web_only"] = True
    url = f"{domovoi_url().rstrip('/')}/v1/phone/lookup"
    headers = auth_forward_headers(request) if request is not None else {}
    try:
        async with _lookup_client() as client:
            r = await client.post(url, json=body, headers=headers)
    except httpx.TimeoutException:
        raise _LookupFailed(504, "The lookup took too long.", "lookup_timeout")
    except Exception as e:  # noqa: BLE001 — the core is down or restarting
        log.warning("chat lookup: the core is unreachable: %s", type(e).__name__)
        raise _LookupFailed(502, "Domovoi's lookup service isn't answering.", "core_unreachable")
    try:
        payload = r.json()
    except ValueError:
        payload = {}
    if r.status_code >= 400:
        detail = payload.get("detail") if isinstance(payload, dict) else None
        code = payload.get("code") if isinstance(payload, dict) else None
        if r.headers.get(egress.REFUSAL_HEADER) == egress.REFUSAL_VALUE:
            code = "internet_off"
        raise _LookupFailed(r.status_code, str(detail or "The lookup didn't work."), code)
    return payload if isinstance(payload, dict) else {}


class _Result:
    """A result from the core's JSON, shaped as lookup_answer reads it."""

    def __init__(self, d: dict[str, Any]) -> None:
        self.title = str(d.get("title") or "")[:200]
        self.url = d.get("url") if isinstance(d.get("url"), str) else None
        self.site = str(d.get("site") or "")[:200]
        self.snippet = str(d.get("snippet") or "")[:600]
        self.extract = str(d.get("extract") or "")[:4000]
        self.source_name = str(d.get("source_name") or "")[:120]
        self.source_class = str(d.get("source_class") or "web")
        self.licence = d.get("licence") if isinstance(d.get("licence"), str) else None

    @property
    def text(self) -> str:
        return self.extract or self.snippet


def _card_text(proposal: lookup_answer.Proposal, destination: str) -> str:
    if proposal.kind == "page":
        return f"May I read this page? {proposal.query} → {destination}"
    return f"May I look this up online? “{proposal.query}” → {destination}"


def _destination(proposal: lookup_answer.Proposal, sources_payload: dict[str, Any] | None) -> str:
    if proposal.kind == "page":
        from urllib.parse import urlsplit

        try:
            return urlsplit(proposal.query).hostname or "that site"
        except ValueError:
            return "that site"
    if sources_payload and isinstance(sources_payload.get("destination"), str):
        return sources_payload["destination"]
    return "your home server's search: Wikipedia and Wikidata first, then the web"


async def _lookup_turn(
    request: Request | None, *, thread_id: int, question: str, proposal: lookup_answer.Proposal,
    model: str, history: list[dict[str, Any]], thread_allowed: bool, decided: bool = False,
    from_model: bool = False,
) -> AsyncIterator[str]:
    """What a proposal becomes: an answer from this server's own sources
    (no question asked), the permission card, or, with the person's allow
    (``decided``, the chat's own, or the household's), an answer from what
    the internet sources found. Under internet "never" nothing leaves.

    A question only the live web can answer (a business, "near me", news,
    weather, prices: :func:`uncertainty.needs_internet`) never gets an
    offline-library answer: it is looked up online (asking first, as any
    lookup), or, under "never", answered plainly that it needs the
    internet. Library results that don't cover the question don't stand
    in for the internet: the card is shown, as when nothing was found."""
    internet_on = not egress.internet_turned_off()
    allowed = decided or thread_allowed or always_allow()
    if proposal.kind == "search" and lookup_answer.is_bare_followup(proposal.query):
        earlier = await _previous_lookup_query(thread_id)
        if earlier:
            proposal = lookup_answer.Proposal("search", earlier)
            # The words sent are the earlier lookup's, already sent once
            # with the person's allow: nothing of the model's goes out.
            from_model = False
    live_only = proposal.kind == "search" and (
        uncertainty.needs_internet(question) or uncertainty.needs_internet(proposal.query))
    if live_only and not internet_on:
        async for ev in _fixed(thread_id, lookup_answer.NEEDS_INTERNET, proposal, {"internet_used": False},
                               reason="needs_internet"):
            yield ev
        return
    if allowed and not decided and from_model:
        # A lookup the MODEL proposes (R7-CHAT-4). A chat's (or the
        # house's) allow covers it only while the model's view of the
        # chat holds no words from outside the house (a friend house's
        # message, headlines: stats.outside_text), which could steer what
        # it asks for; with such words, every proposal shows its card. A
        # page the model wants to read passes only when the person typed
        # that exact address in this chat, or a card allowed it: its path
        # and query are the model's, so matching only the site would let
        # an earlier page's words carry the chat's words out to that site.
        urls, outside = await _allowed_sites(thread_id)
        if outside or (proposal.kind == "page" and _same_url(proposal.query) not in urls):
            allowed = False
    if proposal.kind == "search" and not (allowed and internet_on) and not live_only:
        try:
            local = await _core_lookup(request, proposal, internet=False)
        except _LookupFailed as e:
            local = {}
            log.info("chat lookup (local): %s %s", e.status, e.code)
        if local.get("results") and (not internet_on or _covered(proposal, question, local)):
            async for ev in _answer_from(thread_id, question, proposal, local, model, history):
                yield ev
            return
    if not internet_on:
        text_ = (lookup_answer.NEVER_REPLY if proposal.kind == "search" else
                 "This Domovoi is set to stay off the internet (Settings → Privacy → Internet), so I can't read that page.")
        async for ev in _fixed(thread_id, text_, proposal, {"internet_used": False}, reason="internet_off"):
            yield ev
        return
    if not allowed:
        sources = None
        if proposal.kind == "search":
            try:
                sources = await _core_sources(request)
            except Exception:  # noqa: BLE001 — the card says it plainly anyway
                sources = None
        dest = _destination(proposal, sources)
        card = {
            "id": uuid.uuid4().hex, "kind": proposal.kind, "query": proposal.query, "destination": dest,
            "state": "pending",
        }
        row = await _insert_assistant_row(
            thread_id, content=_card_text(proposal, dest), model=None, error=None,
            stats={"model_role": "lookup", "lookup_card": card},
        )
        yield f"event: lookup_permission\ndata: {json.dumps({'message_id': row['id'], **card})}\n\n"
        yield f"event: done\ndata: {json.dumps(_msg_dict(row))}\n\n"
        return
    try:
        # A question only the web can answer asks the web alone.
        found = await _core_lookup(request, proposal, internet=True, web_only=live_only)
    except _LookupFailed as e:
        if e.code == "internet_off":
            async for ev in _fixed(thread_id, lookup_answer.NEVER_REPLY, proposal, {"internet_used": False},
                                   reason="internet_off"):
                yield ev
            return
        text_ = (e.detail if proposal.kind == "page" and e.status == 422 else
                 "I couldn't look that up just now: " + e.detail[:1].lower() + e.detail[1:])
        async for ev in _fixed(thread_id, text_, proposal, {"internet_used": proposal.kind == "page"},
                               reason=e.code or "lookup_failed"):
            yield ev
        return
    async def web_round() -> dict[str, Any] | None:
        try:
            return await _core_lookup(request, proposal, internet=True, web_only=True)
        except _LookupFailed as e:
            log.info("chat lookup (web round): %s %s", e.status, e.code)
            return None

    second = web_round if proposal.kind == "search" and not live_only and not _all_web(found) else None
    async for ev in _answer_from(thread_id, question, proposal, found, model, history, web_round=second):
        yield ev


def _all_web(payload: dict[str, Any]) -> bool:
    results = [d for d in (payload.get("results") or []) if isinstance(d, dict)]
    return bool(results) and all(d.get("source_class") == "web" for d in results)


def _covered(proposal: lookup_answer.Proposal, question: str, payload: dict[str, Any]) -> bool:
    """Whether what was found holds enough of the question to answer it."""
    results = [_Result(d) for d in (payload.get("results") or []) if isinstance(d, dict)][:3]
    ask = proposal.query if proposal.kind == "search" else question
    return bool(results) and lookup_answer.covers(ask, lookup_answer.rank_passages(ask, results))


async def _previous_lookup_query(thread_id: int) -> str | None:
    """The words of this chat's last lookup, when the last reply was one
    (its answer or its card): what a bare follow-up looks up again."""
    async with session_scope() as s:
        stats = (await s.execute(
            text("SELECT stats FROM chat_messages WHERE thread_id = :t AND role = 'assistant' "
                 "ORDER BY id DESC LIMIT 1"),
            {"t": thread_id},
        )).scalar_one_or_none()
    if isinstance(stats, str):
        try:
            stats = json.loads(stats)
        except ValueError:
            return None
    if not isinstance(stats, dict):
        return None
    for key in ("lookup", "lookup_card"):
        got = stats.get(key)
        if isinstance(got, dict) and got.get("kind") == "search" and str(got.get("query") or "").strip():
            return str(got["query"]).strip()[:200]
    return None


_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _site_of(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _same_url(url: str, *, typed: bool = False) -> str:
    """A page address as compared for a model's proposal: exactly what
    would be fetched, with only the scheme and host lower-cased (they name
    the same page either way). ``typed``: an address found in a person's
    message, which loses the sentence punctuation after it, as the
    person's own "read this page" does. The model's address is compared
    as it will be fetched (its trailing slash and punctuation included),
    so no difference between the two can carry anything (R7-CHAT-4)."""
    u = (url or "").strip()
    if typed:
        u = u.rstrip(".,;:!?")
    # By hand, not urlsplit/urlunsplit: those drop an empty "?" or "#",
    # which the fetch would still send.
    scheme, sep, rest = u.partition("://")
    if not sep:
        return u
    cut = min((i for i in (rest.find("/"), rest.find("?"), rest.find("#")) if i >= 0),
              default=len(rest))
    return f"{scheme.lower()}://{rest[:cut].lower()}{rest[cut:]}"


async def _allowed_sites(thread_id: int) -> tuple[set[str], bool]:
    """What a model-proposed lookup is judged by (R7-CHAT-4): the page
    addresses it may read without a new card (those the people in this
    chat typed, and those a card allowed, whole, as :func:`_same_url`
    compares them), and whether the model's view of the chat holds a reply
    with words from outside the house (``stats.outside_text``)."""
    async with session_scope() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT role, content, stats FROM chat_messages WHERE thread_id = :t "
                    "AND (role = 'user' OR COALESCE(stats ? 'lookup_card', false) "
                    "OR (role = 'assistant' AND (stats->>'outside_text' = 'true' "
                    "OR COALESCE(stats ? 'lookup', false)))) "
                    "ORDER BY id DESC LIMIT 200"
                ),
                {"t": thread_id},
            )
        ).all()
    out: set[str] = set()
    outside = False
    for role, content, stats in rows:
        if role == "user":
            out |= {_same_url(u, typed=True) for u in _URL_IN_TEXT_RE.findall(content or "")}
            continue
        if isinstance(stats, str):
            try:
                stats = json.loads(stats)
            except ValueError:
                continue
        if (stats or {}).get("outside_text") is True:
            outside = True
            continue
        found = (stats or {}).get("lookup")
        if isinstance(found, dict) and found.get("sources"):
            # An answer written from a page or search results: those words
            # steered the model's reply, so its next proposals ask. The
            # answer itself stays in the model's history (it is the
            # model's own summary; the fetched text never is).
            outside = True
            continue
        card = (stats or {}).get("lookup_card") or {}
        if card.get("kind") == "page" and str(card.get("state", "")).startswith("allowed"):
            out.add(_same_url(str(card.get("query") or "")))
    out.discard("")
    return out, outside


async def _core_sources(request: Request | None) -> dict[str, Any]:
    url = f"{domovoi_url().rstrip('/')}/v1/lookup/sources"
    headers = auth_forward_headers(request) if request is not None else {}
    async with _lookup_client() as client:
        r = await client.get(url, headers=headers)
    return r.json() if r.status_code < 400 else {}


def _lookup_stats(proposal: lookup_answer.Proposal, payload: dict[str, Any], lines: list[Any], *,
                  covered: bool, model_asked: bool, reason: str | None = None) -> dict[str, Any]:
    out = {
        "kind": proposal.kind, "query": proposal.query,
        "internet_used": bool(payload.get("internet_used")),
        "sources": [ln.as_dict() for ln in lines],
        "notice": payload.get("notice") if isinstance(payload.get("notice"), str) else None,
        "covered": covered, "model_asked": model_asked,
    }
    if reason:
        out["reason"] = reason
    return out


async def _fixed(thread_id: int, text_: str, proposal: lookup_answer.Proposal, payload: dict[str, Any], *,
                 reason: str, lines: list[Any] | None = None) -> AsyncIterator[str]:
    lines = lines or []
    content = lookup_answer.fixed_reply(text_, lines, notice=payload.get("notice"))
    yield f"event: delta\ndata: {json.dumps({'text': content})}\n\n"
    stats = {"model_role": "lookup",
             "lookup": _lookup_stats(proposal, payload, lines, covered=False, model_asked=False, reason=reason)}
    row = await _insert_assistant_row(thread_id, content=content, model=None, error=None, stats=stats,
                                      used_internet=bool(payload.get("internet_used")))
    yield f"event: done\ndata: {json.dumps(_msg_dict(row))}\n\n"


async def _answer_from(
    thread_id: int, question: str, proposal: lookup_answer.Proposal, payload: dict[str, Any], model: str,
    history: list[dict[str, Any]], web_round: Any = None,
) -> AsyncIterator[str]:
    """Answer ``question`` from what the lookup found: a few ranked
    passages, fenced, no tools; the sources line written here. Results
    that don't answer it are never cited. ``web_round`` (the chat allows
    the internet): when they don't, one more lookup, the web sources only,
    and the answer is from that."""
    results = [_Result(d) for d in (payload.get("results") or []) if isinstance(d, dict)][:3]
    lines = lookup_answer.source_lines(results)
    if not results:
        text_ = lookup_answer.NOTHING_FOUND if payload.get("internet_used") else lookup_answer.NOTHING_FOUND_LOCAL
        async for ev in _fixed(thread_id, text_, proposal, payload, reason="nothing_found"):
            yield ev
        return
    ask = proposal.query if proposal.kind == "search" else question
    passages = lookup_answer.rank_passages(ask, results)
    if proposal.kind == "search" and not lookup_answer.covers(ask, passages):
        again = await web_round() if web_round is not None else None
        if again and again.get("results"):
            async for ev in _answer_from(thread_id, question, proposal, again, model, history):
                yield ev
            return
        async for ev in _fixed(thread_id, lookup_answer.COULDNT_FIND, proposal, payload, reason="not_covered"):
            yield ev
        return
    system = {"role": "system", "content": lookup_answer.system_prompt(question, passages, bot=core_settings.bot_name)}
    turns = [m for m in history if m.get("role") in ("user", "assistant")]
    if not turns or turns[-1].get("role") != "user":
        turns.append({"role": "user", "content": question})
    chunks: list[str] = []
    ollama_stats: dict[str, Any] = {}
    started = time.monotonic()
    first_token_ms: float | None = None
    error = code = None
    async for ev in _voice_first_events():
        yield ev
    try:
        async with contextlib.aclosing(ollama_client.chat_stream(
            [system, *[{"role": t["role"], "content": t["content"]} for t in turns]], model=model,
            stats=ollama_stats, num_predict=_reply_cap(),
        )) as stream:
            async for delta in stream:
                if first_token_ms is None:
                    first_token_ms = (time.monotonic() - started) * 1000
                chunks.append(delta)
                yield f"event: delta\ndata: {json.dumps({'text': delta})}\n\n"
    except Exception as e:  # noqa: BLE001
        code, error = _failure(e, model, "chat")
        log.warning("chat lookup answer failed (thread %s, %s): %s", thread_id, code, type(e).__name__)
    reply = "".join(chunks)
    if web_round is not None and error is None and lookup_answer.couldnt_find(reply):
        again = await web_round()
        if again and again.get("results"):
            # What was read didn't answer it: the web's answer replaces it.
            yield f"event: replace\ndata: {json.dumps({'text': ''})}\n\n"
            async for ev in _answer_from(thread_id, question, proposal, again, model, history):
                yield ev
            return
    content = lookup_answer.finish(reply, lines, notice=payload.get("notice")) if reply else ""
    if reply and content.startswith(reply) and len(content) > len(reply):
        yield f"event: delta\ndata: {json.dumps({'text': content[len(reply):]})}\n\n"
    elif reply and content != reply:
        # The honest line replaced a reply that wandered: say it as sent.
        yield f"event: replace\ndata: {json.dumps({'text': content})}\n\n"
    if not content and error is None:
        code, error = _plain(ERR_EMPTY, model, "chat")
    stats = _reply_stats(ollama_stats, first_token_ms=first_token_ms, wall_ms=(time.monotonic() - started) * 1000,
                         context_sent=len(turns), context_in_thread=len(turns), model_role="lookup")
    stats["lookup"] = _lookup_stats(proposal, payload, lines, covered=not lookup_answer.couldnt_find(reply),
                                    model_asked=True)
    if code is not None:
        stats["error_code"] = code
    row = await _insert_assistant_row(thread_id, content=content, model=model, error=error, stats=stats,
                                      used_internet=bool(payload.get("internet_used")))
    if error is not None:
        yield f"event: error\ndata: {json.dumps({'detail': error, 'code': code, 'model': model})}\n\n"
    yield f"event: done\ndata: {json.dumps(_msg_dict(row))}\n\n"


class LookupDecision(BaseModel):
    # once: this lookup only. chat: this lookup and every later one in this
    # chat (the chip shows it). no: not now; answered without looking.
    decision: Literal["once", "chat", "no"]
    device_id: Optional[str] = Field(None, max_length=64)


@router.get("/internet", dependencies=READ)
async def chat_internet() -> dict[str, Any]:
    """What the conversation header's chip reads: the household's internet
    answer (``never`` turns lookups off) and its "Always allow internet"."""
    policy = egress.stated_policy() or ""
    return {"internet": policy, "always_allow": always_allow() and policy != "never",
            "lookups": True}


class PhoneLookupBody(BaseModel):
    query: Optional[str] = Field(None, max_length=300)
    url: Optional[str] = Field(None, max_length=2000)
    internet: bool = True
    limit: int = Field(3, ge=1, le=3)


@router.post("/lookup", dependencies=DEVICE)
async def phone_lookup(body: PhoneLookupBody, request: Request) -> JSONResponse:
    """A phone chat's lookup at home: forwarded with the caller's own
    credentials to the core's ``POST /v1/phone/lookup`` (at most 3
    results; 409 internet-off under "never" for anything that would leave;
    the core's tier and pace apply). The phone's chats never land here as
    rows: nothing is stored. The AI switch doesn't apply."""
    url = f"{domovoi_url().rstrip('/')}/v1/phone/lookup"
    try:
        async with _lookup_client() as client:
            r = await client.post(url, json=body.model_dump(exclude_none=True), headers=auth_forward_headers(request))
    except httpx.TimeoutException:
        return JSONResponse(status_code=504, content={"detail": "The lookup took too long.", "code": "lookup_timeout"})
    except Exception as e:  # noqa: BLE001
        log.warning("phone lookup: the core is unreachable: %s", type(e).__name__)
        return JSONResponse(status_code=502, content={"detail": "Domovoi's lookup service isn't answering.",
                                                      "code": "core_unreachable"})
    try:
        payload = r.json()
    except ValueError:
        payload = {"detail": "the lookup didn't answer"}
    headers = {}
    if r.headers.get(egress.REFUSAL_HEADER):
        headers[egress.REFUSAL_HEADER] = r.headers[egress.REFUSAL_HEADER]
    return JSONResponse(status_code=r.status_code, content=payload, headers=headers)


@router.get("/lookup-sources", dependencies=READ)
async def chat_lookup_sources(request: Request) -> dict[str, Any]:
    """Settings → Chat & AI → Search: the core's lookup sources in the order
    they are asked (``GET /v1/lookup/sources``, with the caller's own
    credentials). 502 when the core doesn't answer."""
    try:
        return await _core_sources(request) or {"sources": []}
    except Exception as e:  # noqa: BLE001
        log.warning("chat: the lookup sources could not be read: %s", type(e).__name__)
        raise HTTPException(status_code=502, detail="Domovoi's lookup service isn't answering.")


@router.post("/threads/{thread_id}/lookups/{message_id}", dependencies=SEND)
async def decide_lookup(
    request: Request,
    body: LookupDecision,
    thread_id: int = PathParam(..., ge=1, le=2**63 - 1),
    message_id: int = PathParam(..., ge=1, le=2**63 - 1),
    viewer: Viewer = VIEWER,
) -> StreamingResponse:
    """The person's answer to a permission card (``stats.lookup_card`` on
    assistant row ``message_id``): ``once`` / ``chat`` look it up and
    answer from what was found (``chat`` also allows this chat's later
    lookups); ``no`` answers without looking. Streamed like a send
    (``delta`` / ``replace`` / ``done`` / ``error``). A card is answered
    once: 409 for a card already answered, 404 for no such card."""
    async with session_scope() as s:
        await chat_access.thread_for(s, thread_id, viewer, Action.WRITE, not_found="no such lookup card")
        row = (
            await s.execute(
                text(
                    """
                    SELECT m.stats, t.internet_allowed
                      FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id
                     WHERE m.id = :m AND m.thread_id = :t AND m.role = 'assistant'
                       FOR UPDATE OF m
                    """
                ),
                {"m": message_id, "t": thread_id},
            )
        ).first()
        stats = row[0] if row is not None else None
        if isinstance(stats, str):
            stats = json.loads(stats)
        card = (stats or {}).get("lookup_card") if isinstance(stats, dict) else None
        if not isinstance(card, dict):
            raise HTTPException(status_code=404, detail="no such lookup card")
        if card.get("state") != "pending":
            raise HTTPException(status_code=409, detail="that lookup card was already answered")
        state = {"once": "allowed_once", "chat": "allowed_chat", "no": "declined"}[body.decision]
        card = {**card, "state": state}
        await s.execute(
            text("UPDATE chat_messages SET stats = CAST(:st AS JSONB) WHERE id = :m"),
            {"st": json.dumps({**stats, "lookup_card": card}), "m": message_id},
        )
        if body.decision == "chat":
            await s.execute(text("UPDATE chat_threads SET internet_allowed = true WHERE id = :t"), {"t": thread_id})
        question = (
            await s.execute(
                text(
                    "SELECT content FROM chat_messages WHERE thread_id = :t AND id < :m AND role = 'user' "
                    "ORDER BY id DESC LIMIT 1"
                ),
                {"t": thread_id, "m": message_id},
            )
        ).scalar_one_or_none() or str(card.get("query") or "")
        await _notify_chat(s, "lookup-decided")
        await s.commit()
    kind = card.get("kind") if card.get("kind") in ("search", "page") else "search"
    proposal = lookup_answer.Proposal(kind, str(card.get("query") or "")[:2000])
    model = llm_endpoint.model("qa")
    history = await _history_for_model(thread_id, with_images=False)

    stop_title_jobs()

    async def sse() -> AsyncIterator[str]:
        # The model is this answer's while it streams: no title job runs.
        _reply_started()
        try:
            if body.decision == "no":
                async for ev in _declined_answer(thread_id, history, model):
                    yield ev
            else:
                async for ev in _lookup_turn(
                    request, thread_id=thread_id, question=question, proposal=proposal, model=model,
                    history=history, thread_allowed=True, decided=True,
                ):
                    yield ev
        finally:
            _reply_finished()
        schedule_title_job(thread_id)

    return StreamingResponse(
        sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _declined_answer(thread_id: int, history: list[dict[str, Any]], model: str) -> AsyncIterator[str]:
    """"Not now": the model answers from what it knows, told it didn't
    look, with no tools."""
    system = {"role": "system", "content": ollama_client.chat_system_prompt(None) + "\n\n" + lookup_answer.DECLINED_NOTE}
    chunks: list[str] = []
    ollama_stats: dict[str, Any] = {}
    started = time.monotonic()
    error = code = None
    async for ev in _voice_first_events():
        yield ev
    try:
        async with contextlib.aclosing(ollama_client.chat_stream(
            [system, *history], model=model, stats=ollama_stats, num_predict=_reply_cap(),
        )) as stream:
            async for delta in stream:
                chunks.append(delta)
                yield f"event: delta\ndata: {json.dumps({'text': delta})}\n\n"
    except Exception as e:  # noqa: BLE001
        code, error = _failure(e, model, "chat")
    content = "".join(chunks)
    if not content and error is None:
        code, error = _plain(ERR_EMPTY, model, "chat")
    stats = _reply_stats(ollama_stats, first_token_ms=None, wall_ms=(time.monotonic() - started) * 1000,
                         context_sent=len(history), context_in_thread=len(history), model_role="chat")
    stats["lookup"] = {"declined": True, "internet_used": False, "sources": []}
    if code is not None:
        stats["error_code"] = code
    row = await _insert_assistant_row(thread_id, content=content, model=model, error=error, stats=stats)
    if error is not None:
        yield f"event: error\ndata: {json.dumps({'detail': error, 'code': code, 'model': model})}\n\n"
    yield f"event: done\ndata: {json.dumps(_msg_dict(row))}\n\n"


# ─── Titles written by the model ────────────────────────────────────────────
# After a reply has finished, a thread with no generated title (and no name
# a person gave it) gets one from the chat model, in the background: the
# reply is already on its way, so nothing waits for this. One job at a
# time, from one queue (oldest first): a title never runs beside another
# title. Any message, try again or voice turn to any thread stops the job
# running (it goes back to the front of the queue) and the queue waits
# until no reply is streaming here; it starts again after that reply.
# Titles stay as the first five words when the household's AI features are
# off, in stub runs (AUTO_TITLES), or when the model has failed twice for
# the thread. Threads someone else titled on purpose are skipped:
# `title_generated` already true (the help desk sets it on the "Help: …"
# threads it makes), or a title starting HELP_TITLE_PREFIX.
#
# Limit: a satellite's voice turn goes to the core, not through this
# process, so it doesn't pause the queue; a title can then share the model
# with it. It is short (at most TITLE_MAX_TOKENS tokens, after a
# TITLE_DELAY_SEC pause), so it delays such a turn by about one title.

#: None: on, except in stub runs (USE_STUBS, every test run). Tests of the
#: job set it to True and replace :func:`_model_title`.
AUTO_TITLES: bool | None = None
#: How long after a reply the queue waits before asking the model, so a
#: quick follow-up message doesn't have to stop it.
TITLE_DELAY_SEC = 1.5
#: Threads whose title is the help desk's ("Help: …"): never retitled.
HELP_TITLE_PREFIX = "Help:"
_TITLE_FAILURES_MAX = 2
_title_failures: dict[int, int] = {}
_title_queue: list[int] = []
_title_worker: asyncio.Task[None] | None = None
_title_running: int | None = None
# Replies streaming in this process (sends, retries, voice turns).
_replies_busy = 0


def _ai_turned_off() -> bool:
    """The household's AI features switch (``domovoi.ai_features``): off
    means no model is asked for anything, titles included."""
    return ai_features.turned_off()


def _house_ai_off() -> bool:
    """AI off as the house chose it, to show or store: not the dashboard's
    own holding back before it has heard from the core."""
    return _ai_turned_off() and not off_switches.unreached()


def _auto_titles_on() -> bool:
    on = (not core_settings.use_stubs) if AUTO_TITLES is None else AUTO_TITLES
    return on and not _ai_turned_off()


def _stop_worker() -> None:
    """Cancels the queue's worker; the thread it was titling goes back to
    the front of the queue."""
    global _title_worker, _title_running
    if _title_running is not None and _title_running not in _title_queue:
        _title_queue.insert(0, _title_running)
    _title_running = None
    worker, _title_worker = _title_worker, None
    if worker is not None and not worker.done():
        worker.cancel()


def _ensure_worker() -> None:
    global _title_worker
    if not _title_queue:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    worker = _title_worker
    # (A worker of another event loop is one a finished test client left.)
    if worker is not None and not worker.done() and worker.get_loop() is loop:
        return
    _title_worker = loop.create_task(_title_loop(), name="chat-titles")


async def _title_loop() -> None:
    global _title_running
    while _title_queue:
        await asyncio.sleep(TITLE_DELAY_SEC)
        while _replies_busy > 0:
            await asyncio.sleep(0.2)
        await _jobs.wait_for_voice()
        if not _title_queue or _replies_busy > 0:
            continue
        thread_id = _title_queue.pop(0)
        _title_running = thread_id
        try:
            await _write_title(thread_id)
        finally:
            if _title_running == thread_id:
                _title_running = None


def stop_title_jobs() -> None:
    """A message, try again or voice turn is coming: the title being
    written stops (and is written later); the queue waits for the reply."""
    _stop_worker()


async def _voice_first_events() -> AsyncIterator[str]:
    """Before a reply asks the model: while the core answers a voice turn,
    a ``status`` of ``waiting_for_voice`` and a wait (at most 30 s), so the
    spoken answer isn't held up behind this reply (S3-7)."""
    if await _jobs.voice_busy():
        yield f"event: status\ndata: {json.dumps({'state': 'waiting_for_voice'})}\n\n"
        await _jobs.wait_for_voice()


def _reply_started() -> None:
    global _replies_busy
    _replies_busy += 1
    _stop_worker()


def _reply_finished() -> None:
    global _replies_busy
    _replies_busy = max(0, _replies_busy - 1)
    _ensure_worker()


def cancel_title_job(thread_id: int) -> None:
    """Drops ``thread_id`` from the title queue, and stops its title if it
    is being written (a rename: the person's name wins)."""
    if thread_id in _title_queue:
        _title_queue.remove(thread_id)
    if _title_running == thread_id:
        _stop_worker()
        if thread_id in _title_queue:
            _title_queue.remove(thread_id)
        _ensure_worker()


def schedule_title_job(thread_id: int) -> None:
    """Queues ``thread_id`` for a title (the job checks for itself whether
    the thread still needs one)."""
    if not _auto_titles_on() or _title_failures.get(thread_id, 0) >= _TITLE_FAILURES_MAX:
        return
    if thread_id not in _title_queue and thread_id != _title_running:
        _title_queue.append(thread_id)
    _ensure_worker()


async def _model_title(question: str, answer: str) -> str | None:
    """What the chat model writes as the title of a chat that began with
    ``question`` and ``answer`` (a seam: the tests answer for it)."""
    model = (llm_endpoint.model("qa") or "").strip()
    if not model:
        return None
    messages = [
        {"role": "system", "content": chat_titles.TITLE_SYSTEM},
        {"role": "user", "content": chat_titles.title_prompt(question, answer)},
    ]
    out: list[str] = []
    async for delta in ollama_client.chat_stream(
        messages, model=model, think=False, num_predict=chat_titles.TITLE_MAX_TOKENS,
        priority="background",
    ):
        out.append(delta)
    return "".join(out)


async def _write_title(thread_id: int) -> None:
    """The title job: the thread's first question and first good answer,
    to the model, and its title onto the thread, unless a person has named
    the thread in the meantime (checked again as the title is written), or
    the thread's title was given on purpose (``title_generated`` set by
    whoever made it, or a "Help: …" thread)."""
    async with session_scope() as s:
        flags = (
            await s.execute(
                text("SELECT title, title_by_user, title_generated FROM chat_threads WHERE id = :id"),
                {"id": thread_id},
            )
        ).first()
        if flags is None or flags.title_by_user or flags.title_generated:
            return
        if (flags.title or "").startswith(HELP_TITLE_PREFIX):
            return
        first = (
            await s.execute(
                text(
                    f"""
                    SELECT role, {_from_library_sql()} AS content FROM chat_messages
                     WHERE thread_id = :id AND error IS NULL
                     ORDER BY id LIMIT 12
                    """
                ),
                {"id": thread_id, "outside": OUTSIDE_TEXT_PLACEHOLDER,
                 "away": await _away(None), "left_out": _LEFT_OUT},
            )
        ).all()
    # The first question, and the first good answer after it.
    q_at = next((i for i, m in enumerate(first) if m.role == "user"), None)
    a_at = None if q_at is None else next(
        (i for i, m in enumerate(first) if i > q_at and m.role == "assistant"), None,
    )
    if a_at is None:
        return
    try:
        raw = await _model_title(first[q_at].content, first[a_at].content)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 — the first words stay
        _title_failures[thread_id] = _title_failures.get(thread_id, 0) + 1
        log.warning("chat: no title from the model for thread %s: %s: %s",
                    thread_id, type(e).__name__, str(e)[:200])
        return
    title = chat_titles.clean_model_title(raw)
    if title is None:
        _title_failures[thread_id] = _title_failures.get(thread_id, 0) + 1
        return
    async with session_scope() as s:
        r = await s.execute(
            text(
                """
                UPDATE chat_threads SET title = :t, title_generated = true
                 WHERE id = :id AND NOT title_by_user AND NOT title_generated
                   AND COALESCE(title, '') NOT LIKE 'Help:%'
                """
            ),
            {"t": title, "id": thread_id},
        )
        if r.rowcount:
            await _notify_chat(s, "thread-titled")
        await s.commit()


# ─── House commands typed into the chat (the router hop) ───────────────────
# A typed message that is a house command ("announce dinner is ready", "set
# a timer for ten minutes", "add milk to the shopping list") is done by the
# house, as the chat mic does it: handed to the core's POST /v1/phone/text
# (domovoi/phone_voice.py run_phone_text_turn) with the caller's
# credentials, which routes it as this device's phone turn in this thread
# and writes the reply row. Before this (1.5.0, owner bug) typed chat never
# reached the router, and the chat model wrote "I'll let them know…" while
# nothing was announced.
#
# Only the router's FAST tiers, never a model (the core enforces it for
# every typed turn, ``Context.fast_paths_only``; domovoi/typed_chat.py
# holds the shared rules). Decided here before any
# model is asked (:func:`_router_hop_kind`), after the chat's own steps that
# must win (send_message: memory, house facts, the owner joke; _answer:
# drafts and print, the photo search), and never in a thread whose
# attachments the chat answers from (documents, videos, photo results), a
# help thread, or for a lookup:
#
# * "followup": the last reply in the thread was the house's and asked a
#   question (stats.expect_followup): "yes", "the second one" answer it;
# * "fast": a core fast path takes the message (router.plan_route, pure),
#   unless it is one the chat answers itself, or a question to a handler
#   whose fast paths also take prose ("tell everyone ... right?");
# * "maybe": no core fast path, but a plugin's may take it, which only the
#   core knows. Asked only while the core answers (the state poll's
#   snapshot); the core takes only its fast tiers, so a turn none takes
#   costs no model call, writes nothing, and the chat model answers it.
#
# The reply row is the core's (``source = 'typed'``, ``stats.model_role =
# 'action'``, the handler in ``stats.matched_handler``; never retryable),
# written only while the typed row has none (typed_chat.ANSWERED_SQL), and
# streamed after a ``status`` event (``house_command``). When the core
# can't be reached, isn't set up, is busy or refuses a "fast" or
# "followup" turn, the reply is a fixed line written here, never the
# model's; a "maybe" turn then goes to the model. When the core is too
# slow, nothing is written here: the stream ends with ``core_timeout`` and
# the core's reply shows when it lands (``chat_changed``).

#: The typed chat's fixed replies when the house didn't do it.
CHAT_CANT_TEXT = "I can't do that from chat yet."
ROUTER_UNREACHABLE_TEXT = (
    CHAT_CANT_TEXT + " Domovoi's house service isn't answering right now, so nothing was done. "
    "Try again in a moment, or say it to a room."
)
ROUTER_SETUP_TEXT = (
    CHAT_CANT_TEXT + " House commands from chat work once Domovoi's setup is finished, when an "
    "admin has set the admin password."
)
ROUTER_BUSY_TEXT = "I'm still doing your last request, so nothing was done this time. Try again in a moment."
#: Said (never stored) when a send failed in a way nobody planned for.
CHAT_SEND_FAILED_TEXT = "Something went wrong. Try again."
#: Said (never stored) when the core is still answering at the timeout.
ROUTER_STILL_WORKING_TEXT = "Still working on that. The answer will appear here."
#: How long after a hop timeout the core's late reply is waited for.
ROUTER_LATE_GRACE_SEC = 10.0
_ROUTER_LATE_POLL_SEC = 0.5
#: The roles of a reply written by the house's router (typed or spoken).
ROUTER_ROLES = frozenset({"action", "voice"})


async def _awaits_house_answer(thread_id: int, user_row_id: int) -> bool:
    """Whether the last reply before ``user_row_id`` was the house's and
    asked something back ("did you mean …?", "should I …?")."""
    async with session_scope() as s:
        stats = (await s.execute(text(
            "SELECT stats FROM chat_messages WHERE thread_id = :t AND role = 'assistant' AND id < :u "
            "ORDER BY id DESC LIMIT 1"
        ), {"t": thread_id, "u": user_row_id})).scalar_one_or_none()
    if isinstance(stats, str):
        try:
            stats = json.loads(stats)
        except ValueError:
            return False
    return (isinstance(stats, dict) and stats.get("expect_followup") is True
            and stats.get("model_role") in ROUTER_ROLES)


async def _thread_reads_attachments(thread_id: int) -> bool:
    """Whether the thread has documents, videos or photo results the chat
    answers follow-up questions from: those stay the chat's ("read it to
    me" in a thread with a document)."""
    try:
        if await _docs.thread_documents(thread_id):
            return True
        if await _videos.thread_videos(thread_id):
            return True
        return bool(await _media.rules(thread_id))
    except Exception as e:  # noqa: BLE001 — can't tell: the chat answers
        log.warning("chat: thread %s attachments unreadable: %s", thread_id, type(e).__name__)
        return True


async def _router_hop_kind(
    thread_id: int, question: str, user_row_id: int, thread_title: str | None,
) -> str | None:
    """"followup", "fast" or "maybe" for a typed message the house's router
    may have, or None (the chat answers). See the section above."""
    q = (question or "").strip()
    if not typed_chat.eligible(q):
        return None
    if await _awaits_house_answer(thread_id, user_row_id):
        return "followup"
    if lookup_answer.fast_path(q) is not None or lookup_answer.is_bare_followup(q):
        return None
    if (thread_title or "").startswith(help_delivery.TITLE_PREFIX):
        return None
    if await _thread_reads_attachments(thread_id):
        return None
    plan = core_router.plan_route(q)
    if plan is not None:
        return "fast" if typed_chat.hands_to_router(plan, q) else None
    if get_cached_snapshot() is None:
        return None
    return "maybe"


async def _assistant_row(thread_id: int, *, row_id: int | None = None, after_id: int | None = None) -> Any:
    """An assistant row as the message reads: by id, or the reply to user
    row ``after_id`` (after it, before the thread's next user row)."""
    if row_id is not None:
        where, params = "m.id = :id", {"t": thread_id, "id": row_id}
    else:
        where = ("m.id > :u AND NOT EXISTS (SELECT 1 FROM chat_messages n WHERE n.thread_id = :t "
                 "AND n.role = 'user' AND n.id > :u AND n.id < m.id)")
        params = {"t": thread_id, "u": after_id}
    async with session_scope() as s:
        return (await s.execute(text(
            "SELECT {cols}, NULL::text AS device_name, NULL::text AS speaker_name FROM chat_messages m "
            "WHERE m.thread_id = :t AND m.role = 'assistant' AND {where} ORDER BY m.id LIMIT 1".format(
                cols=_MSG_COLUMNS, where=where)
        ), params)).mappings().first()


class _ThreadGone(Exception):
    """The chat was deleted while its message was being answered."""


async def _insert_reply_once(thread_id: int, user_row_id: int, content: str, stats: dict[str, Any]) -> Any:
    """The web's own reply to user row ``user_row_id``: written only while
    the row has none (the core may have written its reply after a hop that
    failed here), with the row locked as the core's writer locks it.
    Returns the row written, or the reply already there."""
    async with session_scope() as s:
        mine = (await s.execute(text(
            "SELECT id FROM chat_messages WHERE id = :u AND thread_id = :t AND role = 'user' FOR UPDATE"
        ), {"u": user_row_id, "t": thread_id})).first()
        if mine is None:
            raise _ThreadGone()
        row = (await s.execute(text(
            """
            INSERT INTO chat_messages AS m (thread_id, role, content, stats)
            SELECT :t, 'assistant', :c, CAST(:st AS JSONB)
             WHERE NOT ({answered})
            RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
            """.format(answered=typed_chat.ANSWERED_SQL, cols=_MSG_COLUMNS)
        ), {"t": thread_id, "u": user_row_id, "c": content, "st": json.dumps(stats)})).mappings().first()
        if row is not None:
            await s.execute(text("UPDATE chat_threads SET updated_at = now() WHERE id = :t"), {"t": thread_id})
            await _notify_chat(s, "message")
        await s.commit()
    return row if row is not None else await _assistant_row(thread_id, after_id=user_row_id)


async def _ai_off_first_reply(thread_id: int, row: Any) -> Any:
    """With AI off, a new chat's first reply (a house command's, or one the
    app says itself) starts with :data:`CHAT_AI_OFF_TEXT` as its own first
    line, stored in the row (``stats.ai_off_notice: true``) so the phone
    apps and away chat read it too. Once a thread: only the thread's first
    assistant row, and never twice. Returns the row as it reads now."""
    # Stored in the chat: only for what the house chose.
    if row is None or not _house_ai_off():
        return row
    async with session_scope() as s:
        marked = (await s.execute(text(
            """
            UPDATE chat_messages AS m
               SET content = :prefix || COALESCE(m.content, ''),
                   stats = COALESCE(m.stats, CAST('{{}}' AS JSONB)) || CAST(:flag AS JSONB)
             WHERE m.id = :id AND m.thread_id = :t AND m.role = 'assistant'
               AND COALESCE(m.stats->>'ai_off_notice', '') <> 'true'
               AND NOT EXISTS (SELECT 1 FROM chat_messages o
                                WHERE o.thread_id = :t AND o.role = 'assistant' AND o.id < m.id)
            RETURNING {cols}, NULL::text AS device_name, NULL::text AS speaker_name
            """.format(cols=_MSG_COLUMNS)
        ), {"prefix": CHAT_AI_OFF_TEXT + "\n\n", "flag": json.dumps({"ai_off_notice": True}),
            "id": row["id"], "t": thread_id})).mappings().first()
        if marked is not None:
            await _notify_chat(s, "message")
        await s.commit()
    return marked if marked is not None else row


def _row_events(row: Any) -> list[str]:
    """A reply already in the thread, as the send's SSE events."""
    msg = _msg_dict(row)
    return [f"event: delta\ndata: {json.dumps({'text': msg.get('content') or ''})}\n\n",
            f"event: done\ndata: {json.dumps(msg, default=str)}\n\n"]


def _router_hop_headers(request: Request | None) -> dict[str, str]:
    """The caller's credentials, as the voice hop forwards them; for a
    phone's away turn (a request the away bridge built), the device its
    away key proved, with the core's bridge secret (chat_access.bridge_viewer)."""
    if request is None:
        return {}
    forward = auth_forward_headers(request)
    key = chat_access.presented_device_key(request)
    if key and request.headers.get(chat_access.DEVICE_KEY_HEADER):
        forward[chat_access.DEVICE_KEY_HEADER] = key
    proven = chat_access.proven_device(request)
    if proven is not None:
        secret = away_keys.read_bridge_secret()
        if secret is not None:
            forward[chat_access.AWAY_BRIDGE_HEADER] = secret
            forward[chat_access.AWAY_DEVICE_HEADER] = proven
    return forward


async def _router_hop(
    thread_id: int, question: str, user_row_id: int, request: Request | None, device_id: str | None,
) -> tuple[str, Any]:
    """One hop to the core: ``("reply", row)``, ``("deferred", None)``,
    ``("timeout", None)`` or ``("failed", (status, code))`` (status 0: no
    answer at all)."""
    payload = {
        "text": question.strip(),
        # Names the routing session, as the mic's phone_id: the device the
        # caller's key resolved to (the mic's own session on the app), else
        # one per thread for a keyless caller.
        "phone_id": device_id or f"chat-{thread_id}",
        "thread_id": thread_id,
        "user_message_id": user_row_id,
        # The dashboard has no player of its own, and the app's typed send
        # doesn't play actions: a play for a phone's player is said plainly.
        "plays_here": False,
        # Fast paths only is not ours to ask: the core runs every typed
        # turn so (round 7 R7-CHAT-2/3).
    }
    url = f"{domovoi_url().rstrip('/')}/v1/phone/text"
    _reply_started()
    try:
        async with _core_client() as client:
            r = await client.post(url, json=payload, headers=_router_hop_headers(request))
    except httpx.TimeoutException:
        log.warning("chat: the house command hop timed out (thread %s)", thread_id)
        return "timeout", None
    except Exception as e:  # noqa: BLE001 — the core is down or restarting
        log.warning("chat: the house command hop failed (thread %s): %s", thread_id, type(e).__name__)
        return "failed", (0, "core_unreachable")
    finally:
        _reply_finished()
    try:
        parsed = r.json()
        body = parsed if isinstance(parsed, dict) else {}
    except ValueError:
        body = {}
    if r.status_code != 200:
        return "failed", (r.status_code, str(body.get("code") or ""))
    if not body.get("handled"):
        return "deferred", None
    messages = body.get("messages") or []
    reply_id = messages[-1].get("id") if messages and isinstance(messages[-1], dict) else None
    row = await _assistant_row(thread_id, row_id=reply_id) if isinstance(reply_id, int) else None
    if row is None:
        row = await _assistant_row(thread_id, after_id=user_row_id)
    return ("reply", row) if row is not None else ("failed", (500, "reply_missing"))


def _fixed_line(status: int, code: str) -> tuple[str, str]:
    """The fixed reply (and its ``error_code``) for a hop that failed."""
    if status == 409 and code == "busy":
        return ROUTER_BUSY_TEXT, "core_busy"
    if status == 501:
        return ROUTER_SETUP_TEXT, "core_not_set_up"
    if status == 0 or status >= 500:
        return ROUTER_UNREACHABLE_TEXT, "core_unreachable"
    return CHAT_CANT_TEXT, "core_refused"


async def _house_has_it(kind: str, hop: tuple[str, Any], thread_id: int, user_row_id: int) -> bool:
    """Whether a hop's outcome (:func:`_router_hop`) is the house's to say
    (:func:`_router_stream` says it), rather than the chat model's: the
    house replied, is still working on it, or refused a turn it knew was
    a command ("fast", "followup"). A "maybe" the core couldn't answer is
    the house's only when its reply landed anyway."""
    outcome, detail = hop
    if outcome in ("reply", "timeout"):
        return True
    if outcome == "deferred":
        return False
    status, code = detail
    if kind != "maybe" or status == 404 or code == "message_not_found":
        return True
    return await _assistant_row(thread_id, after_id=user_row_id) is not None


async def _rest_events(rest: Any) -> AsyncIterator[str]:
    """The chat's own answer (``rest()``) as the stream's events; refused
    with AI off (the switch turned while the hop ran), the refusal as the
    stream's error event."""
    try:
        response = await rest()
    except HTTPException as e:
        if not is_ai_off_refusal(e):
            raise
        yield f"event: error\ndata: {json.dumps({'detail': e.detail, 'code': 'ai_off'})}\n\n"
        return
    async for chunk in response.body_iterator:
        yield chunk


def _router_stream(
    kind: str, thread_id: int, question: str, user_row_id: int, request: Request | None,
    device_id: str | None, rest: Any, *, hop: tuple[str, Any] | None = None,
) -> StreamingResponse:
    """The send's SSE for a message the house may take (see the section
    above). ``rest()``: the chat's own answer, when the house leaves it.
    ``hop``: the hop already made (AI off: :func:`_answer`). Anything
    unexpected on the way ends the stream with a plain error event
    (:data:`CHAT_SEND_FAILED_TEXT`), never a cut-off stream or a raw 500."""

    async def sse() -> AsyncIterator[str]:
        try:
            async for event in _router_events():
                yield event
        except Exception as e:  # noqa: BLE001 — said plainly, the type logged
            log.warning("chat: the house command send failed (thread %s): %s", thread_id, type(e).__name__)
            payload = {"detail": CHAT_SEND_FAILED_TEXT, "code": "chat_failed"}
            yield f"event: error\ndata: {json.dumps(payload)}\n\n"

    async def _router_events() -> AsyncIterator[str]:
        if kind != "maybe":
            yield f"event: status\ndata: {json.dumps({'state': 'house_command'})}\n\n"
        outcome, detail = hop if hop is not None else await _router_hop(
            thread_id, question, user_row_id, request, device_id)
        if outcome == "reply":
            for event in _row_events(await _ai_off_first_reply(thread_id, detail)):
                yield event
            return
        if outcome == "deferred":
            async for chunk in _rest_events(rest):
                yield chunk
            return
        # The core may have written its reply before the hop failed here:
        # that reply stands, and nothing is written twice.
        late = await _assistant_row(thread_id, after_id=user_row_id)
        if outcome == "timeout":
            end = time.monotonic() + ROUTER_LATE_GRACE_SEC
            while late is None and time.monotonic() < end:
                await asyncio.sleep(_ROUTER_LATE_POLL_SEC)
                late = await _assistant_row(thread_id, after_id=user_row_id)
            if late is None:
                payload = {"detail": ROUTER_STILL_WORKING_TEXT, "code": "core_timeout"}
                yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                return
        if late is not None:
            for event in _row_events(await _ai_off_first_reply(thread_id, late)):
                yield event
            return
        status, code = detail
        if status == 404 or code == "message_not_found":
            payload = {"detail": "this chat isn't here any more", "code": "thread_not_found"}
            yield f"event: error\ndata: {json.dumps(payload)}\n\n"
            return
        if kind == "maybe":
            # Never known to be a command: the chat answers it.
            async for chunk in _rest_events(rest):
                yield chunk
            return
        text_, error_code = _fixed_line(status, code)
        try:
            row = await _insert_reply_once(thread_id, user_row_id, text_,
                                           {"model_role": "action", "error_code": error_code})
        except _ThreadGone:
            row = None
        if row is None:
            payload = {"detail": "this chat isn't here any more", "code": "thread_not_found"}
            yield f"event: error\ndata: {json.dumps(payload)}\n\n"
            return
        for event in _row_events(await _ai_off_first_reply(thread_id, row)):
            yield event

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ─── Voice turns (the app's chat mic) ───────────────────────────────────────
# How long the hop to the core may take: speech-to-text, the router (a cold
# language model is ~54 s on an all-CPU host) and text-to-speech.
_VOICE_TIMEOUT_SEC = 180.0
# The longest recording the core takes (phone_voice.MAX_CLIP_SEC at 16 kHz
# PCM16), plus room for a WAV header; read no further than this.
_VOICE_MAX_BYTES = 30 * 32000 + 4096


def _core_client() -> httpx.AsyncClient:
    """The client for the hop to the core (a seam: the tests hand the real
    core app in its place)."""
    return httpx.AsyncClient(timeout=_VOICE_TIMEOUT_SEC)


@router.post("/threads/{thread_id}/voice", dependencies=DEVICE)
async def send_voice(
    request: Request,
    # chat_threads.id is a BIGINT (422 past it, never a database overflow).
    thread_id: int = PathParam(..., ge=1, le=2**63 - 1),
    audio: UploadFile = File(..., description="16 kHz mono PCM16, raw or as a WAV file"),
    phone_id: str = Form(..., max_length=64),
    player: Optional[str] = Form(None, max_length=2048),
    # False: the phone speaks the reply itself, so the core renders none.
    speak: bool = Form(True),
    viewer: Viewer = VIEWER,
):
    """One push-to-talk turn from the app's chat mic, answered in this
    thread: forwarded with the caller's credentials to the core's
    ``POST /v1/phone/voice`` (domovoi/phone_voice.py), which transcribes
    it, identifies the speaker, routes it like a satellite turn, speaks
    the reply and writes both rows. The core's answer (transcript, reply,
    base64 WAV, speaker, device actions, the two rows) or refusal comes
    back as it was given; 502 / 504 when the core can't be reached or took
    too long.

    The body is capped before it is parsed by the process-wide transport
    guard (domovoi/transport_guard.py: 1 MiB for a route not listed there,
    on a declared Content-Length and on a streamed overrun alike), which
    leaves room for the longest recording (30 s, 960 kB) and its form."""
    # Checked here too (the core checks again, from the key forwarded
    # with the caller's credentials): a hidden thread is a 404 before
    # anything is recorded or forwarded.
    async with session_scope() as s:
        await chat_access.thread_for(s, thread_id, viewer, Action.WRITE, lock=False)
    data = await audio.read(_VOICE_MAX_BYTES + 1)
    if len(data) > _VOICE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="a voice turn is at most 30 seconds")
    form = {"phone_id": phone_id, "thread_id": str(thread_id)}
    # The core checks the thread again, from this caller's device key: the
    # one hop the key is forwarded on (an app's header; a browser's cookie
    # rides in the forwarded Cookie).
    forward = auth_forward_headers(request)
    key = chat_access.presented_device_key(request)
    if key and request.headers.get(chat_access.DEVICE_KEY_HEADER):
        forward[chat_access.DEVICE_KEY_HEADER] = key
    if player:
        form["player"] = player
    if not speak:
        form["speak"] = "false"
    files = {
        "audio": (
            audio.filename or "turn.pcm", data, audio.content_type or "application/octet-stream",
        ),
    }
    url = f"{domovoi_url().rstrip('/')}/v1/phone/voice"
    # The core's model is this turn's: no title job runs until it is done.
    _reply_started()
    try:
        async with _core_client() as client:
            r = await client.post(url, data=form, files=files, headers=forward)
    except httpx.TimeoutException:
        log.warning("chat voice: the core took longer than %.0f s (thread %s)", _VOICE_TIMEOUT_SEC, thread_id)
        return JSONResponse(
            status_code=504,
            content={"detail": "Domovoi took too long to answer. Try again.", "code": "core_timeout"},
        )
    except Exception as e:  # noqa: BLE001 — the core is down or restarting
        log.warning("chat voice: the core is unreachable: %s: %s", type(e).__name__, e)
        return JSONResponse(
            status_code=502,
            content={"detail": "Domovoi's voice service isn't answering.", "code": "core_unreachable"},
        )
    finally:
        _reply_finished()
    try:
        payload = r.json()
    except ValueError:
        payload = {"detail": r.text[:500]}
    if r.status_code == 200:
        # The core wrote the turn and titled a new thread with its first
        # words; the model's title follows here, as after a typed reply.
        schedule_title_job(thread_id)
    return JSONResponse(status_code=r.status_code, content=payload)


# ─── Uploads ────────────────────────────────────────────────────────────────
def _check_picture(data: bytes) -> None:
    """Raise PictureRefused unless ``data`` is a picture of an allowed kind
    and size (from its header). Blocking: the ``pictures`` pool."""
    with image_safety.open_image(io.BytesIO(data), image_safety.PICTURE_FORMATS):
        pass


# ISO base media file brands (the `ftyp` box) of the camera formats a phone
# saves: HEIC (HEVC inside HEIF), plain HEIF, AVIF.
_HEIC_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"hevm", b"hevs"})
_HEIF_BRANDS = frozenset({b"mif1", b"msf1"})
_AVIF_BRANDS = frozenset({b"avif", b"avis"})


def picture_format_of(head: bytes) -> str | None:
    """What kind of picture ``head`` (a file's first bytes) is, by its
    magic bytes alone (nothing is decoded and no decoder is asked), to name
    it in an upload's refusal: ``"JPEG"``, ``"PNG"``, ``"GIF"``, ``"WEBP"``,
    ``"BMP"``, or a camera format the chat doesn't take: ``"HEIC"``,
    ``"HEIF"``, ``"AVIF"``, ``"JPEG XL"``, ``"TIFF"``. None for anything
    else. The same rules as the Android app's ``sniffPicture``."""
    if head[:3] == b"\xff\xd8\xff":
        return "JPEG"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "PNG"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if head[:2] == b"BM" and len(head) >= 14:
        return "BMP"
    if head[4:8] == b"ftyp":
        size = int.from_bytes(head[:4], "big")
        end = min(len(head), size if 16 <= size <= 4096 else 16)
        # The major brand, then the compatible ones (minor version skipped).
        brands = [head[8:12]] + [head[i:i + 4] for i in range(16, end - 3, 4)]
        if any(b in _AVIF_BRANDS for b in brands):
            return "AVIF"
        if any(b in _HEIC_BRANDS for b in brands):
            return "HEIC"
        if any(b in _HEIF_BRANDS for b in brands):
            return "HEIF"
        return None
    if head[:2] == b"\xff\x0a" or head[:12] == b"\x00\x00\x00\x0cJXL \r\n\x87\n":
        return "JPEG XL"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    return None


#: The ``code`` of each refusal of a chat upload, beside its ``detail``
#: sentence (2026-10-16, chat photos from phones): the clients word the
#: refusal from it, so these never change meaning.
UPLOAD_REFUSAL_CODES = ("unsupported_format", "too_many_pixels", "file_too_large")
_FORMAT_WORDS = {"WEBP": "WebP"}


def _upload_refused(status: int, code: str, detail: str, **extra: Any) -> JSONResponse:
    """A refused upload's answer: ``{detail, code, ...}`` — the plain
    sentence a client shows, and the stable code it can word itself."""
    return JSONResponse(status_code=status, content={"detail": detail, "code": code, **extra})


def _unsupported(data: bytes) -> JSONResponse:
    """415 for an upload that isn't a picture the chat reads, naming its
    kind when the bytes show one (``format``; null when they don't)."""
    fmt = picture_format_of(data[:64])
    if fmt is not None and fmt.upper() in image_safety.PICTURE_FORMATS:
        fmt = None      # a broken one, or a good one with a wrong name: not "its kind"
    what = (
        f"That picture is in {_FORMAT_WORDS.get(fmt, fmt)} format, which the chat can't read."
        if fmt else "That file isn't a picture the chat can read."
    )
    return _upload_refused(
        415, "unsupported_format", f"{what} Send a JPEG, PNG, GIF, WebP or BMP.", format=fmt,
    )


@router.post(
    "/uploads",
    dependencies=SEND,
    responses={
        413: {"description": 'Too large: {"detail": "...", "code": "too_many_pixels", "max_megapixels": 40} '
                             'or {"detail": "...", "code": "file_too_large", "max_mb": 20}'},
        415: {"description": 'Not a picture the chat reads: {"detail": "...", "code": "unsupported_format", '
                             '"format": "HEIC" | "HEIF" | "AVIF" | "JPEG XL" | "TIFF" | null}'},
    },
)
async def upload(file: UploadFile = File(...)) -> dict[str, Any]:
    """Stage one image for a chat message. Returns the server-generated
    token the send call references; files are capped, extension-checked,
    and must really be a JPEG, PNG, GIF, WebP or BMP of at most
    ``image_safety.MAX_IMAGE_PIXELS`` (read from the header, off the loop;
    nothing is decoded and no other kind is tried: delta review S7).

    A refusal is ``{detail, code, ...}`` (:func:`_upload_refused`):
    ``415 unsupported_format`` with ``format`` (``"HEIC"``, ``"AVIF"``, …
    from the bytes, or null), ``413 too_many_pixels`` with
    ``max_megapixels``, ``413 file_too_large`` with ``max_mb``."""
    ext = Path(file.filename or "").suffix.lower()
    data = await file.read()
    if ext not in _UPLOAD_EXTS:
        return _unsupported(data)
    if len(data) > _MAX_UPLOAD_BYTES:
        return _upload_refused(
            413, "file_too_large",
            f"That picture is too large for the chat: more than {_MAX_UPLOAD_BYTES // 2**20} MB.",
            max_mb=_MAX_UPLOAD_BYTES // 2**20,
        )
    try:
        await executors.run("pictures", _check_picture, data)
    except image_safety.PictureRefused as e:
        if e.too_large:
            return _upload_refused(
                413, "too_many_pixels", f"That picture is too large for the chat: {e}.",
                max_megapixels=image_safety.MAX_IMAGE_PIXELS // 1_000_000,
            )
        return _unsupported(data)
    try:
        await sweep_unsent_pictures()
    except Exception as e:  # noqa: BLE001 — tidying never stops an upload
        log.warning("chat uploads: the unsent sweep failed: %s", type(e).__name__)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    (UPLOADS_DIR / f"{token}{ext}").write_bytes(data)
    return {"token": token, "name": file.filename or f"image{ext}"}


#: A staged picture no message took (picked in the composer, never sent) is
#: removed after this long, the same hour a staged document gets
#: (chat_documents.UNSENT_TTL_SEC). A picture a message carries goes with
#: its chat (:func:`delete_thread`).
UNSENT_PICTURE_TTL_SEC = 3600
_UNSENT_SWEEP_EVERY_SEC = 600


async def sweep_unsent_pictures(now: float | None = None) -> int:
    """Remove staged pictures older than :data:`UNSENT_PICTURE_TTL_SEC` that
    no message refers to, and the copy the model was sent, if any. Returns
    how many went. Run at each upload and every ten minutes while the web
    process does, so a picture staged and abandoned doesn't stay on the
    disk."""
    if not UPLOADS_DIR.is_dir():
        return 0
    now = time.time() if now is None else now
    old: dict[str, list[Path]] = {}
    for p in UPLOADS_DIR.iterdir():
        # The staged file itself is <token>.<ext>; <token>-1280.* is the copy.
        token = p.name[:32]
        try:
            if _TOKEN_RE.match(token) and p.is_file() and now - p.stat().st_mtime > UNSENT_PICTURE_TTL_SEC:
                old.setdefault(token, []).append(p)
        except OSError:
            continue
    if not old:
        return 0
    async with session_scope() as s:
        used = set((await s.execute(text(
            "SELECT jsonb_array_elements(images)->>'token' FROM chat_messages WHERE images IS NOT NULL"
        ))).scalars().all())
    gone = 0
    for token, files in old.items():
        if token in used:
            continue
        for p in [*UPLOADS_DIR.glob(f"{token}.*"), *UPLOADS_DIR.glob(f"{token}-*")]:
            p.unlink(missing_ok=True)
        gone += 1
    return gone


_unsent_sweeper: asyncio.Task | None = None


async def _sweep_unsent_forever() -> None:
    while True:
        await asyncio.sleep(_UNSENT_SWEEP_EVERY_SEC)
        try:
            await sweep_unsent_pictures()
        except Exception as e:  # noqa: BLE001 — the next round tries again
            log.warning("chat uploads: the unsent sweep failed: %s", type(e).__name__)
        # Videos picked and never sent (chat_videos.py): on this timer too,
        # not only when the next upload comes (DOC-13).
        try:
            await _videos.sweep_unsent()
        except Exception as e:  # noqa: BLE001 — the next round tries again
            log.warning("chat videos: the unsent sweep failed: %s", type(e).__name__)


def start_unsent_sweeper() -> None:
    """The picture and video sweep every ten minutes while the web process
    runs."""
    global _unsent_sweeper
    if _unsent_sweeper is None or _unsent_sweeper.done():
        _unsent_sweeper = asyncio.get_running_loop().create_task(
            _sweep_unsent_forever(), name="chat-unsent-pictures-sweep")


async def stop_unsent_sweeper() -> None:
    global _unsent_sweeper
    if _unsent_sweeper is not None:
        _unsent_sweeper.cancel()
        _unsent_sweeper = None


#: The picture is measured at this size (longest side, grey): the same as
#: the eval that set the threshold (chat-weak-spots.json, blur_variance).
BLUR_EDGE = 384


def _picture_blur(path: Path) -> float | None:
    """The variance of the Laplacian of a stored picture, grey, at
    :data:`BLUR_EDGE` (low is blurry). It passed the upload's header checks
    (:func:`_check_picture`) when it was stored."""
    from PIL import Image

    with image_safety.open_image(path, image_safety.PICTURE_FORMATS) as im:
        im.draft("L", (BLUR_EDGE * 2, BLUR_EDGE * 2))
        grey = im.convert("L")
        grey.thumbnail((BLUR_EDGE, BLUR_EDGE), Image.Resampling.BILINEAR)
        w, h = grey.size
        px = list(grey.get_flattened_data())
    rows = [px[y * w:(y + 1) * w] for y in range(h)]
    v = _headsup.blur_variance(rows)
    return None if v == float("inf") else v


async def _letter_reply(thread_id: int, user_row_id: int, question: str, prefs: Any) -> StreamingResponse:
    """A letter turn (chat_letters.letter_events): the photos of the
    message being answered, read, explained and checked, streamed as a
    send streams."""
    async with session_scope() as s:
        imgs = (await s.execute(text("SELECT images FROM chat_messages WHERE id = :id"),
                                {"id": user_row_id})).scalar_one_or_none()
    if isinstance(imgs, str):
        imgs = json.loads(imgs)
    pictures = [p for p in (_upload_path((i or {}).get("token", "")) for i in imgs or []) if p is not None]
    shown = await _docs.shown_kinds(thread_id)

    async def write(**kw: Any) -> Any:
        return await _insert_assistant_row(thread_id, **kw)

    async def sse() -> AsyncIterator[str]:
        _reply_started()
        try:
            async for event in _letters.letter_events(
                thread_id=thread_id, question=question, pictures=pictures, prefs=prefs or _docs.HeadsUpPrefs(),
                shown=shown, write=write, fail=_failure, msg=_msg_dict,
            ):
                yield event
        finally:
            _reply_finished()
        schedule_title_job(thread_id)

    return StreamingResponse(sse(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _picture_heads_up(thread_id: int, user_row_id: int | None, question: str, prefs: Any) -> Any:
    """A message with pictures that asks to read them ("what does this
    letter say?"): the heads-up card when one is measured too blurry
    (documents plan D3), or None. Measured here, never judged by a model."""
    if user_row_id is None or not _headsup.wants_reading(question):
        return None
    async with session_scope() as s:
        imgs = (await s.execute(text("SELECT images FROM chat_messages WHERE id = :id"),
                                {"id": user_row_id})).scalar_one_or_none()
    if isinstance(imgs, str):
        imgs = json.loads(imgs)
    blurs = []
    for img in imgs or []:
        p = _upload_path((img or {}).get("token", ""))
        if p is None:
            continue
        try:
            v = await executors.run("pictures", _picture_blur, p)
        except Exception as e:  # noqa: BLE001 — no measurement, no card
            log.info("chat: blur not measured: %s", type(e).__name__)
            continue
        if v is not None:
            blurs.append(v)
    if not blurs:
        return None
    prefs = prefs or _docs.HeadsUpPrefs()
    found = _headsup.findings(_headsup.Request(mode="picture", question=question, where="server",
                                               picture={"blur": min(blurs)}, ai_on=not _house_ai_off()))
    decision = _headsup.decide(found, shown=await _docs.shown_kinds(thread_id), skip=prefs.skip, off=prefs.off,
                               chosen=prefs.chosen)
    if decision.card is None:
        return None
    return _docs.DocPlan(mode="heads_up", immediate=decision.card.text, question=question,
                         heads_up=decision.card.to_json() | {"chosen": None})


# Loaded BY URL (an <img>/<video>/<audio>, window.open or a download
# link): the media gate, the only one that also takes the read-only media
# cookie (R7F-WEB-2, pinned in domovoi/tests/test_media_cookie.py).
@router.get("/uploads/{token}", dependencies=[Depends(require_device_media)])
async def get_upload(token: str, viewer: Viewer = VIEWER):
    """Serve a staged/persisted chat image inline (for rendering in the
    transcript). Token-addressed — the client never names paths. The token
    is unguessable, but the image is household content like the thread it
    was sent in, so it answers to the same paired-device read; an
    ``<img src>`` carries the household token as ``?device_token=``."""
    p = _upload_path(token)
    if p is None:
        raise HTTPException(status_code=404, detail="upload not found")
    # A capability (chat_access.token_readable): a caller with an identity
    # must be able to read a thread the picture was sent in.
    async with session_scope() as s:
        if not await chat_access.token_readable(s, token, "images", viewer):
            raise HTTPException(status_code=404, detail="upload not found")
    media = {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
    }.get(p.suffix.lower(), "application/octet-stream")
    # ``private``: this answer depends on the caller's credential, so only
    # the browser that was allowed to read it may keep a copy — never a
    # shared cache between the box and the next device to ask.
    return FileResponse(p, media_type=media, headers={"Cache-Control": "private, max-age=86400"})


async def _household_caller(request: Request | None) -> bool:
    if request is None:
        return False
    try:
        await require_device_read(request)
    except HTTPException:
        return False
    return True


# ─── Models for the picker ──────────────────────────────────────────────────
@router.get("/models")
async def chat_models(request: Request = None) -> dict[str, Any]:
    """Installed Ollama models + the configured defaults, for the composer's
    model picker. ``vision_installed`` says whether a picture can be
    answered: false when the vision model isn't installed (or none is
    set), null when Ollama couldn't be asked — the clients explain the
    first before a picture is attached, and leave the second to the send."""
    tags = None
    # Another model server is asked (with its key, and it names private
    # models) only for the household.
    theirs = not llm_endpoint.active() or await _household_caller(request)
    if theirs:
        tags = await ollama_client.tags_or_none()
    vision = llm_endpoint.model("vision")
    vision_installed = None if tags is None else ollama_client.model_installed(vision, tags)
    return {
        "installed": sorted(
            {m.get("name") or m.get("model") for m in tags or [] if (m.get("name") or m.get("model"))}
        ),
        "default_model": llm_endpoint.model("qa") if theirs else "",
        "vision_model": vision if theirs else "",
        "vision_installed": vision_installed,
        # Videos in chat (chat_videos.py): offered only when they can work,
        # and watching one needs the vision model.
        "video": _videos.availability(vision_installed),
    }


# Documents in chats (chat_documents.py) and drafts (chat_drafts.py): their
# routes ride on this router.
router.include_router(_docs.router)
router.include_router(_drafts.router)
# Long documents' map/reduce jobs (chat_doc_jobs.py), and a phone's private ones.
router.include_router(_jobs.router)
router.include_router(_letters.router)
# Videos in chats (chat_videos.py): the upload, each job's progress and results.
router.include_router(_videos.router)
