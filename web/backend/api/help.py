"""Domovoi's help desk on the dashboard — ``/api/help`` (part 9).

* ``GET /api/help/search?q=`` — OPEN, like the manual it searches: the
  passages Domovoi's own help holds for a question (the manual, the FAQ,
  the troubleshooting guide, the error-code entries, installed plugins'
  help files), best first, each with its section and link. No model:
  this is the "?" panel's search, and with the household's AI features
  off it is the whole of help.
* ``GET /api/help/facts`` — household READ: live facts from this server,
  exact (version, rooms, the internet answer, AI on or off, plugins).
* ``GET /api/help/checks`` — household READ: what the system's own
  records show (Home's attention checks, the rooms' health and
  self-checks, the update record, the container guard), redacted
  (``domovoi/help_desk/troubleshoot.py``). What Home shows only to an
  admin is here only for one.
* ``POST /api/help/report`` — household tier: "Report a problem", the
  redacted summary the person reviews, then copies or saves. Nothing is
  sent anywhere and nothing is kept. A signed-in admin may tick "include
  recent problems" (``include_recent_problems``): the newest of the lines
  Settings → System → Health → Recent problems shows are added, already
  redacted. Ignored for anyone else, the cookie alone and the box before
  setup included (the tier of that route).
* ``GET /api/help/deliveries`` — household READ: results sent by voice
  to a person's phones (V035), for the app's catch-up read. Since 1.5.0
  only a voice photo search sends ("Photos: …"); voice help answers aloud
  and sends nothing. The path keeps its name for the apps that read it.

Chat answers help questions through the same pieces
(``web/backend/api/chat.py``, :func:`help_turn_for`): a thread titled
"Help: …" is a help chat; in any other thread, a question about Domovoi
whose answer the help holds is answered from it too, and so is a question
about an admin's job (``domovoi/help_desk/admin_tasks.py``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from domovoi import admin_auth, ai_features, egress
from domovoi.admin_auth import require_device, require_device_read
from domovoi.chat_access import VIEWER, Viewer
from domovoi.help_desk import admin_tasks
from domovoi.help_desk import answer as help_answer
from domovoi.help_desk import delivery, diagnostics
from domovoi.help_desk import facts as help_facts
from domovoi.help_desk import known as help_known
from domovoi.help_desk import troubleshoot
from domovoi.help_desk.redact import known_values
from domovoi.help_desk.index import HelpIndex, first_words, get_index
from domovoi.help_desk.source import plugin_help_from_rows, plugin_rows
from web.backend.db import session_scope

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/help", tags=["help"])

READ = [Depends(require_device_read)]
DEVICE = [Depends(require_device)]

_VERSION_TTL_SEC = 60.0
_version_cache: dict[str, Any] = {}


async def running_version() -> str | None:
    """The release label of the code on this box (cached a minute: it
    runs ``git describe``)."""
    from domovoi import git_version

    now = time.monotonic()
    if _version_cache.get("at") and now - _version_cache["at"] < _VERSION_TTL_SEC:
        return _version_cache.get("label")
    try:
        label = await asyncio.to_thread(git_version.version_label)
    except Exception as e:  # noqa: BLE001
        log.warning("help: version unreadable: %s", e)
        label = None
    _version_cache.update(at=now, label=label)
    return label


async def _plugins() -> list[dict[str, Any]]:
    try:
        async with session_scope() as s:
            return await plugin_rows(s)
    except Exception as e:  # noqa: BLE001
        log.warning("help: plugins unreadable: %s", e)
        return []


def index_for(rows: list[dict[str, Any]]) -> HelpIndex:
    installed = {str(r.get("slug")) for r in rows
                 if r.get("enabled") and r.get("status") in ("ok", "degraded")}
    return get_index(plugin_help_from_rows(rows), installed_plugins=installed)


async def caller_is_admin(request: Request | None) -> bool:
    """May this request READ what Home shows only to an admin (the checks
    page, the report): a live sign-in, the dashboard cookie (it renders),
    or a box with no admin yet. Not what a chat answer's wording follows:
    that is :func:`request_is_proven_admin`."""
    if request is None:
        return False
    try:
        result = await admin_auth.check_admin_request(request)
    except Exception:  # noqa: BLE001 — can't tell: not an admin
        return False
    return result in ("ok", "cookie-only", "pre-setup")


async def request_is_proven_admin(request: Request | None) -> bool:
    """Whether a chat turn's asker is a PROVEN admin, for the answer's
    words only (N1): a live admin sign-in on this request (the Bearer,
    ``check_admin_request == "ok"``). Never the cookie alone, never "no
    admin set up yet", and False when the check can't run. Asked per
    turn, never cached (``admin_auth.request_is_proven_admin``)."""
    return await admin_auth.request_is_proven_admin(request)


# ── live state ──────────────────────────────────────────────────────────


async def _rooms() -> list[dict[str, Any]]:
    from web.backend.api import satellites

    try:
        return [s.model_dump() for s in await satellites.list_satellites()]
    except Exception as e:  # noqa: BLE001
        log.warning("help: rooms unreadable: %s", e)
        return []


async def _health() -> dict[str, Any]:
    try:
        from web.backend.main import health

        return (await health()).model_dump()
    except Exception as e:  # noqa: BLE001
        log.warning("help: health unreadable: %s", e)
        return {}


async def _room_records() -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Each room's newest health sample and newest outage report (V022)."""
    samples: dict[str, dict[str, Any]] = {}
    outages: dict[str, dict[str, Any]] = {}
    try:
        async with session_scope() as s:
            for r in (await s.execute(text(
                "SELECT DISTINCT ON (satellite_id) satellite_id, received_at, sample "
                "FROM satellite_health ORDER BY satellite_id, received_at DESC"
            ))).all():
                samples[r[0]] = {"received_at": r[1], "sample": r[2] or {}}
            for r in (await s.execute(text(
                "SELECT DISTINCT ON (satellite_id) satellite_id, reported_at, report "
                "FROM satellite_outages ORDER BY satellite_id, reported_at DESC"
            ))).all():
                outages[r[0]] = {"reported_at": r[1], "report": r[2] or {}}
    except Exception as e:  # noqa: BLE001 — V022 missing: no records yet
        log.info("help: room records unreadable: %s", e)
    return samples, outages


async def _last_update() -> dict[str, Any] | None:
    from domovoi import git_version

    try:
        return (await asyncio.to_thread(git_version.load_last_update))[0]
    except Exception as e:  # noqa: BLE001
        log.info("help: update record unreadable: %s", e)
        return None


async def _guard() -> dict[str, Any] | None:
    from web.backend.api.containers import snapshot

    try:
        return await snapshot()
    except Exception as e:  # noqa: BLE001
        log.info("help: container guard unreadable: %s", e)
        return None


async def gather_facts(rooms: list[dict[str, Any]] | None = None,
                       plugins: list[dict[str, Any]] | None = None) -> help_facts.LiveFacts:
    if rooms is None:
        rooms = await _rooms()
    if plugins is None:
        plugins = await _plugins()
    return help_facts.build(
        version=await running_version(), internet=egress.stated_policy(), ai_on=ai_features.stated_enabled(),
        rooms=rooms, plugins=plugins,
    )


async def gather_state(rooms: list[dict[str, Any]] | None = None,
                       plugins: list[dict[str, Any]] | None = None) -> troubleshoot.State:
    if rooms is None:
        rooms = await _rooms()
    if plugins is None:
        plugins = await _plugins()
    samples, outages = await _room_records()
    return troubleshoot.State(
        health=await _health(), rooms=rooms, sat_health=samples, outages=outages, plugins=plugins,
        last_update=await _last_update(), guard=await _guard(), internet=egress.stated_policy(),
    )


async def known_for(rooms: list[dict[str, Any]] | None = None) -> list[str]:
    """This install's private values (help_desk/known.py), plus the Wi-Fi
    rows of the live rooms list, for the redaction of this request."""
    wifi = [r.get("wifi") for r in rooms or [] if isinstance(r.get("wifi"), dict)]
    try:
        async with session_scope() as s:
            return await help_known.gather(s, extra_samples=wifi)
    except Exception as e:  # noqa: BLE001 — the patterns still run
        log.warning("help: known values unreadable: %s", e)
        return help_known.config_values()


async def household_findings(rooms: list[dict[str, Any]], plugins: list[dict[str, Any]], *,
                             admin: bool) -> list[troubleshoot.Finding]:
    """The findings, with this install's private values scrubbed."""
    state = await gather_state(rooms, plugins)
    with known_values(await known_for(rooms)):
        return troubleshoot.findings(state, admin=admin)


# ── chat's help turn ────────────────────────────────────────────────────


async def help_turn_for(question: str, *, help_thread: bool, admin: bool = False,
                        has_screenshot: bool = False, extra_query: str = "") -> help_answer.HelpTurn | None:
    """The help turn for a chat message, or None when it isn't one (a
    message in an ordinary chat that isn't about Domovoi, or that the help
    holds nothing for: that chat goes on as before).

    ``admin``: the asker is a PROVEN admin on this turn
    (:func:`request_is_proven_admin`). It changes one thing: a question
    about an admin's job (admin_tasks: add a room, update, install a
    plugin, the admin password, deleting files) is answered with the
    steps instead of who can do it and where. Those steps are the public
    manual's, so any chat may hold them (owner D1, part a).

    Everything else stays the HOUSEHOLD view, whoever asks, a proven admin
    included (D1, part b): a chat on the home server is shared with every
    paired device, or (1.5.0) private to one device and readable by every
    admin and that device, which may not be an admin's, so what Home shows
    only to an admin (the update's details, the internet question,
    approvals) never goes into it; the finding says where an admin reads it
    instead."""
    rooms: list[dict[str, Any]] | None = None
    plugins = await _plugins()
    index = index_for(plugins)
    provided = admin_tasks.provided_by(plugins)
    task = admin_tasks.match(question, provided=provided)
    if not help_thread and task is None:
        # An ordinary chat: only a question about Domovoi itself (its rooms
        # count: "why is the kitchen offline"), never one merely worded
        # like one ("how do I train a model"); or one about an admin's job.
        rooms = await _rooms()
        names = [r.get("room_id") for r in rooms]
        if not help_answer.looks_like_help(question, index, anchors=names):
            return None
    # Live state only when the question is about it: reading it asks the
    # core, and a plain how-to shouldn't wait on that.
    want_facts = help_answer.wants_facts(question)
    want_checks = help_answer.wants_troubleshoot(question) or help_answer.wants_troubleshoot(extra_query)
    if rooms is None:
        rooms = await _rooms() if (want_facts or want_checks) else []
    facts_text = help_facts.render(await gather_facts(rooms, plugins)) if want_facts else None
    # admin=False, always (D1, part b): admin-only state never enters a chat.
    found = await household_findings(rooms, plugins, admin=False) if want_checks else None
    turn = help_answer.plan(question, index, facts_text=facts_text, findings=found,
                            has_screenshot=has_screenshot, extra_query=extra_query,
                            admin=admin, provided=provided)
    if not help_thread and not turn.covered:
        return None
    return turn


# ── routes ──────────────────────────────────────────────────────────────


@router.get("/search")
async def search(q: str = Query("", max_length=500), limit: int = Query(5, ge=1, le=10)) -> dict[str, Any]:
    """The help's passages for ``q``. OPEN (the manual is): nothing here is
    live state. ``covered`` is false when nothing answers the question."""
    index = index_for(await _plugins())
    hits = index.search(q, limit=limit)
    confident = [h for h in hits if h.confident()]
    return {
        "query": q,
        "covered": bool(confident),
        "results": [
            {"id": h.passage.id, "title": h.passage.title, "section": h.passage.section,
             "snippet": first_words(h.passage.text, 45), "link": h.passage.link, "kind": h.passage.kind,
             "confident": h.confident()}
            for h in (confident or hits[:3])
        ],
        "not_covered": None if confident else help_answer.NOT_COVERED,
    }


@router.get("/facts", dependencies=READ)
async def facts() -> dict[str, Any]:
    return (await gather_facts()).as_dict()


@router.get("/checks", dependencies=READ)
async def checks(request: Request) -> dict[str, Any]:
    rooms = await _rooms()
    found = await household_findings(rooms, await _plugins(), admin=await caller_is_admin(request))
    return {"findings": [f.as_dict() for f in found]}


class ReportBody(BaseModel):
    what_happened: str = Field("", max_length=4000)
    include_room_names: bool = False
    #: A signed-in admin's choice: add the recent warnings and errors (the
    #: web's and the core's, web/backend/api/recent_problems.py). Ignored for
    #: anyone else and before setup: they can't read those lines on Health either.
    include_recent_problems: bool = False


@router.post("/report", dependencies=DEVICE)
async def report(body: ReportBody, request: Request) -> dict[str, Any]:
    """The "Report a problem" summary, for the person to read, then copy or
    save. Built on request, returned, never stored or sent."""
    rooms = await _rooms()
    plugins = await _plugins()
    state = await gather_state(rooms, plugins)
    admin = await caller_is_admin(request)
    status = (state.last_update or {}).get("status") if admin else None
    facts_ = await gather_facts(rooms, plugins)
    problems = None
    # The tier GET /api/health/recent-problems wears (require_admin_security_read):
    # a signed-in admin's Bearer only, so never before setup nor on the cookie alone.
    if body.include_recent_problems and await request_is_proven_admin(request):
        from web.backend.api import recent_problems

        problems = (await recent_problems.merged(request, limit=diagnostics.RECENT_PROBLEMS_MAX))["lines"]
    with known_values(await known_for(rooms)):
        found = troubleshoot.findings(state, admin=admin)
        text_ = diagnostics.build(
            facts_, found, what_happened=body.what_happened,
            include_room_names=body.include_room_names, last_update_status=status,
            recent_problems=problems,
        )
    return {"text": text_, "filename": "domovoi-problem-report.md"}


@router.get("/deliveries", dependencies=READ)
async def deliveries(person_id: int | None = Query(None, ge=1), since_id: int | None = Query(None, ge=0),
                     limit: int = Query(20, ge=1, le=100),
                     viewer: Viewer = VIEWER) -> dict[str, Any]:
    """Results sent by voice to a person's phones (V035; a voice photo
    search's since 1.5.0): newest first, or after ``since_id`` oldest
    first. The app reads its owner's on start and after a
    ``help_deliveries.changed`` event. A delivery made to one phone (1.5.0,
    V086) is listed only to that phone (by its device key) and to admins."""
    try:
        async with session_scope() as s:
            rows = await delivery.recent(s, person_id=person_id, since_id=since_id, limit=limit, viewer=viewer)
    except Exception as e:  # noqa: BLE001 — V035 missing: nothing was ever sent
        log.info("help: deliveries unreadable: %s", e)
        rows = []
    return {"deliveries": rows}
