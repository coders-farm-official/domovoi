"""People API — enrolled speakers, sessions, conversations, profiles.

People are resolved by the VoiceProfileHandler — each row in the
``people`` table is one identified speaker, and ``voice_profiles``
holds their embedding samples (multiple per person allowed for
re-enrollment / different rooms / etc.). The denylist is a
sibling concept and lives at ``/api/denylist`` via ``denylist.py``.

All endpoints here read or write Postgres only (a rename is the one
write that isn't a delete or a memory/favorite edit); they touch no live
state in the Domovoi server, so they work whether the Domovoi server
process is running or not.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from domovoi.admin_auth import (
    check_admin_request,
    require_admin_mutation,
    require_device,
    require_device_read,
)
from domovoi.config import settings as core_settings
from domovoi import voice_history
from domovoi.db.repositories import PeopleRepository, VoiceProfilesRepository
from web.backend import voice_match
from web.backend.db import session_scope
from web.backend.domovoi_client import auth_forward_headers, post_admin
from web.backend.schemas import (
    ConversationTurn,
    Favorite,
    FavoriteCreate,
    Memory,
    MemoryCreate,
    MemoryPatch,
    Person,
    PersonRename,
    PreferencesPatch,
    Session,
    VoiceNote,
    VoiceIdStatus,
    VoiceProfile,
    VoiceRoom,
)

router = APIRouter(prefix="/api/people", tags=["people"])
log = logging.getLogger(__name__)

# ─── Auth tiers (REV-1) ────────────────────────────────────────────────────
# A person's memories, favorites and preferences are their own household
# content: writing them is a DEVICE-tier action (household token or admin
# Bearer, pre-setup LAN grace kept), including the per-item deletes, which
# undo one thing somebody just typed.
#
# Deleting a PERSON or a voice PROFILE stays admin tier: those cascade
# across the history and cannot be undone from the same screen.
DEVICE = [Depends(require_device)]

# READING what a person said, and what the house keeps about them, needs a
# paired device too (owner decision 2026-09-26: household speech and
# personal content are for paired devices only): their conversation
# turns, the voice notes that name them, their memories (pending ones
# included), favorites and preferences. The READ half of the device tier,
# exactly as the Documents and Files reads take it — the household token
# or an admin Bearer, the dashboard cookie, or ``?device_token=`` — with
# the same pre-setup grace. Nothing, or a stale token, is 401.
#
# PRESENCE is household data too (owner decision 2026-10-08, WEB-15): the
# roster (names, ``last_seen_at``, the ``notes`` column), one person's row
# and their session list (when and in which room they spoke) take the same
# read tier. The ``/ws/state`` handshake already needed a household
# credential because it pushes ``people.last_seen``; leaving these HTTP
# reads open handed the same presence feed to any LAN host that polled.
#
# Left open on purpose, pending an owner decision: a person's voice-profile
# rows (enrolment metadata, never an embedding or a recording). What an
# open caller sees of them is trimmed (delta review N4, 2026-10-16): a
# phone sample's room is ``phone-<device id>``, so its ``room_id`` and the
# claim details (who, where) are an admin's only.
READ = [Depends(require_device_read)]


# ─── List + detail ─────────────────────────────────────────────────────────


@router.get("", response_model=list[Person], dependencies=READ)
async def list_people() -> list[Person]:
    """All known speakers, sorted by most-recently-seen.

    Each row carries the count of voice-profile samples (of the current
    speaker model only: older ones are never used) and the presence tier —
    same low/medium/high ladder VoiceProfileHandler uses to decide
    identity-prompt urgency — and ``voice_relearn``: their samples went
    with the speaker model 1.3.0 replaced (V061) and they haven't said
    "my name is …" since.
    """
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT p.id, p.name, p.created_at, p.last_seen_at, p.notes,
                       COALESCE(vc.profile_count, 0) AS profile_count,
                       0 AS namesakes,
                       (SELECT COUNT(*) FROM devices d
                         WHERE d.owner_person_id = p.id) AS device_count,
                       p.voice_relearn_since
                FROM people p
                LEFT JOIN (
                    SELECT person_id, COUNT(*) AS profile_count
                    FROM voice_profiles WHERE model = :model
                    GROUP BY person_id
                ) vc ON vc.person_id = p.id
                ORDER BY p.last_seen_at DESC NULLS LAST, p.id DESC
                """
            ),
            {"model": VoiceProfilesRepository.EMBEDDING_MODEL_TAG},
        )
        rows = rows.all()
        counts = await _namesake_counts(s)
        return [_row_to_person(r, namesakes=counts.get(int(r[0]), 0)) for r in rows]


@router.get("/voice-id", response_model=VoiceIdStatus, dependencies=READ)
async def voice_id_status() -> VoiceIdStatus:
    """Whether voice ID can recognize anyone on this server, for the
    People page's household notice: ``ready`` when the speaker model is on
    disk (domovoi/clients/speaker_encoder.py), else ``problem`` says why in
    words for the household (internet access off, a failed download, not
    fetched yet); ``relearn``: how many people lost their voice samples to
    the 1.3.0 model change (V061) and haven't said "my name is …" since.

    The core fetches the model; this process only looks at the disk (both
    read the same voice-models directory), so a failed download's own
    reason shows in the core's log, and here as "not on this server yet"."""
    from domovoi.clients import speaker_encoder

    async with session_scope() as s:
        relearn = (await s.execute(
            text(
                """
                SELECT COUNT(*) FROM people p
                 WHERE p.voice_relearn_since IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM voice_profiles v
                                    WHERE v.person_id = p.id AND v.model = :model)
                """
            ),
            {"model": VoiceProfilesRepository.EMBEDDING_MODEL_TAG},
        )).scalar_one()
    problem = speaker_encoder.model_problem()
    return VoiceIdStatus(ready=problem is None, problem=problem, relearn=int(relearn))


@router.get("/{person_id}", response_model=Person, dependencies=READ)
async def get_person(person_id: int) -> Person:
    async with session_scope() as s:
        row = await s.execute(
            text(
                """
                SELECT p.id, p.name, p.created_at, p.last_seen_at, p.notes,
                       COALESCE(vc.profile_count, 0) AS profile_count,
                       0 AS namesakes,
                       (SELECT COUNT(*) FROM devices d
                         WHERE d.owner_person_id = p.id) AS device_count,
                       p.voice_relearn_since
                FROM people p
                LEFT JOIN (
                    SELECT person_id, COUNT(*) AS profile_count
                    FROM voice_profiles WHERE person_id = :id AND model = :model
                    GROUP BY person_id
                ) vc ON vc.person_id = p.id
                WHERE p.id = :id
                """
            ),
            {"id": person_id, "model": VoiceProfilesRepository.EMBEDDING_MODEL_TAG},
        )
        result = row.first()
        counts = await _namesake_counts(s)
    if result is None:
        raise HTTPException(status_code=404, detail=f"person {person_id} not found")
    return _row_to_person(result, namesakes=counts.get(person_id, 0))


@router.patch(
    "/{person_id}", response_model=Person,
    dependencies=[Depends(require_admin_mutation)],
)
async def rename_person(person_id: int, payload: PersonRename) -> Person:
    """Give a person another name — what voice ID calls them, and the name
    "my name is …" finds them by.

    One name, one person (handlers/voice_profile.py): a name someone ELSE
    already has (case and surrounding space aside) is refused with 409:
    renaming is how a pair of namesakes is told apart, never how one is
    made.
    Changing only the case or spacing of a person's own name is fine.
    Checked and written under the same lock enrolment takes
    (``PeopleRepository.lock_names``). Admin tier, like deleting a person:
    it changes who the household's history and memories answer to.
    """
    name = " ".join(payload.name.split())
    if not name or not name.isprintable():
        raise HTTPException(status_code=422, detail="Give the person a name.")
    async with session_scope() as s:
        outcome = await PeopleRepository(s).rename(person_id, name)
    if outcome == "missing":
        raise HTTPException(status_code=404, detail=f"person {person_id} not found")
    if outcome == "taken":
        from domovoi.db.repositories import name_taken_text

        async with session_scope() as s:
            found = await PeopleRepository(s).find_by_name(name)
        other = next((n for pid, n in found if pid != person_id), name)
        raise HTTPException(status_code=409, detail=name_taken_text(other))
    return await get_person(person_id)


# ─── Sessions / conversations / notes / profiles ──────────────────────────

# F-A007: ``:pid`` must not be projected as a bare ``:pid AS person_id``.
# asyncpg prepares every occurrence of a bind as the same ``$1`` and has to
# deduce ONE type for it; the ``WHERE cl.person_id = :pid`` comparison says
# integer while a bare projection says nothing, and the prepare fails with
# AmbiguousParameterError ("inconsistent types deduced for parameter $1")
# before any row is read. The person id is a function argument, so the
# ``Session`` rows take it from there instead of round-tripping it.
PERSON_SESSIONS_SQL = text(
    """
    SELECT s.id::text, s.room_id, s.started_at, s.last_activity,
           COUNT(cl.id) AS intent_count
    FROM sessions s
    JOIN conversation_log cl ON cl.session_id = s.id
    WHERE cl.person_id = :pid
    GROUP BY s.id, s.room_id, s.started_at, s.last_activity
    ORDER BY s.last_activity DESC
    LIMIT :limit
    """
)


@router.get("/{person_id}/sessions", response_model=list[Session], dependencies=READ)
async def list_sessions(
    person_id: int, limit: int = Query(default=20, ge=1, le=200)
) -> list[Session]:
    """Sessions this person has appeared in.

    The ``sessions`` table doesn't have a ``person_id`` column —
    speaker identity is per-utterance, not per-session — so we join
    through ``conversation_log`` to find sessions that
    contain at least one turn attributed to this person.
    """
    async with session_scope() as s:
        rows = await s.execute(PERSON_SESSIONS_SQL, {"pid": person_id, "limit": limit})
        return [
            Session(
                id=r[0],
                room_id=r[1],
                started_at=r[2],
                last_activity=r[3],
                person_id=person_id,
                intent_count=int(r[4]),
            )
            for r in rows.all()
        ]


@router.get(
    "/{person_id}/conversations", response_model=list[ConversationTurn],
    dependencies=READ,
)
async def list_conversations(
    person_id: int, limit: int = Query(default=50, ge=1, le=500),
    request: Request = None,  # type: ignore[assignment]  # FastAPI injects it; None when called directly
) -> list[ConversationTurn]:
    """What this person said (the turns voice identification attributed to
    them), newest first. For an admin, each satellite turn's
    ``voice_match`` says how it was scored (V049)."""
    async with session_scope() as s:
        with_voice = (
            await voice_match.caller_sees_scores(request) and await voice_match.has_columns(s)
        )
        tail = voice_match.SELECT_TAIL if with_voice else ""
        rows = await s.execute(
            text(
                f"""
                SELECT id, session_id::text, at, room_id, user_text,
                       assistant_text, matched_handler, matched_path,
                       utterance_trigger{tail}
                FROM conversation_log
                WHERE person_id = :pid
                ORDER BY at DESC
                LIMIT :limit
                """
            ),
            {"pid": person_id, "limit": limit},
        )
        return [_row_to_turn(r, with_voice=with_voice) for r in rows.all()]


@router.get(
    "/{person_id}/voice-matches", response_model=list[ConversationTurn],
    dependencies=READ,
)
async def list_voice_matches(
    person_id: int, request: Request, limit: int = Query(default=10, ge=1, le=100)
) -> list[ConversationTurn]:
    """The latest satellite turns on which this person was the closest
    voice or the runner-up, named or not (V049), newest first, each with
    its ``voice_match``: whether their voice is being recognized, and how
    close it comes to someone else's. Admins only, like ``voice_match``
    everywhere: any other caller (on the device read tier) gets an empty
    list, so a paired screen renders without a prompt."""
    async with session_scope() as s:
        if not (
            await voice_match.caller_sees_scores(request) and await voice_match.has_columns(s)
        ):
            return []
        rows = await s.execute(
            text(
                f"""
                SELECT id, session_id::text, at, room_id, user_text,
                       assistant_text, matched_handler, matched_path,
                       utterance_trigger{voice_match.SELECT_TAIL}
                FROM conversation_log
                WHERE voice_best_person_id = :pid OR voice_runner_up_person_id = :pid
                ORDER BY at DESC
                LIMIT :limit
                """
            ),
            {"pid": person_id, "limit": limit},
        )
        return [_row_to_turn(r, with_voice=True) for r in rows.all()]


@router.get(
    "/{person_id}/notes", response_model=list[VoiceNote], dependencies=READ
)
async def list_notes_mentioning(person_id: int) -> list[VoiceNote]:
    """Voice notes that mention this person by name (heuristic ILIKE).

    The ``voice_notes`` table doesn't carry a person_id — notes are
    captured globally — so we surface notes whose body contains the
    person's name as a substring. False positives are likely with
    common names; this is a v1 best-effort search, not a guaranteed
    "notes about X" filter.
    """
    async with session_scope() as s:
        person_row = await s.execute(
            text("SELECT name FROM people WHERE id = :id"), {"id": person_id}
        )
        person = person_row.first()
        if person is None:
            raise HTTPException(status_code=404, detail=f"person {person_id} not found")
        name = person[0]

        rows = await s.execute(
            text(
                """
                SELECT id, room_id, text, created_at
                FROM voice_notes
                WHERE text ILIKE :name
                ORDER BY created_at DESC
                LIMIT 100
                """
            ),
            {"name": f"%{name}%"},
        )
        return [
            VoiceNote(id=int(r[0]), room_id=r[1], body=r[2], captured_at=r[3])
            for r in rows.all()
        ]


async def _caller_is_admin(request: Request) -> bool:
    """An admin's view: a Bearer, the dashboard cookie, or a box no one
    has claimed yet (everything is open to the LAN before setup)."""
    return await check_admin_request(request) in ("ok", "cookie-only", "pre-setup")


@router.get(
    "/{person_id}/profiles", response_model=list[VoiceProfile], dependencies=READ
)
async def list_profiles(person_id: int, request: Request) -> list[VoiceProfile]:
    """A person's voice samples (metadata only, never an embedding),
    newest first, each with its ``source``: ``satellite`` or ``phone``
    (V026), and whether it came from a name claim (V029). The dashboard's
    People page lists the two sets apart and marks the claims; an admin
    deletes one with ``DELETE …/profiles/{profile_id}`` (a claim goes with
    what rooms learned through it).

    A household device's read, like the rest of the People page, and trimmed
    for a caller who isn't an admin (N4): no ``room_id``
    on a phone sample (it is ``phone-<device id>``), and no claim details
    (where, by whom)."""
    admin = await _caller_is_admin(request)
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT v.id, v.person_id, v.model, v.enrolled_at, v.room_id,
                       v.sample_seconds, v.source,
                       COALESCE(v.claimed_at, root.claimed_at), v.claim_room,
                       v.claimed_by_person_id, claimer.name, v.claim_of
                  FROM voice_profiles v
                  LEFT JOIN voice_profiles root ON root.id = v.claim_of
                  LEFT JOIN people claimer ON claimer.id = v.claimed_by_person_id
                 WHERE v.person_id = :pid AND v.model = :model
                 ORDER BY v.enrolled_at DESC, v.id DESC
                """
            ),
            {"pid": person_id, "model": VoiceProfilesRepository.EMBEDDING_MODEL_TAG},
        )
        out = []
        for r in rows.all():
            phone = r[6] == "phone"
            claimed = r[7] is not None or r[11] is not None
            out.append(VoiceProfile(
                id=int(r[0]),
                person_id=int(r[1]),
                model=r[2],
                enrolled_at=r[3],
                room_id=r[4] if admin or not phone else None,
                sample_seconds=r[5],
                source=r[6],
                claimed=claimed,
                claimed_at=r[7],
                claim_room=r[8] if admin else None,
                claimed_by_person_id=r[9] if admin else None,
                claimed_by_name=r[10] if admin else None,
                claim_of=r[11] if admin else None,
            ))
        return out


@router.get("/{person_id}/voice-rooms", response_model=list[VoiceRoom], dependencies=READ)
async def list_voice_rooms(person_id: int) -> list[VoiceRoom]:
    """Every room of the house (its satellites) and whether it has a sample
    of this person's voice, so the household can see where Domovoi doesn't
    know them yet: a far-off room recognizes a voice it has heard there far
    better than one heard only elsewhere. The People page says how to fix a
    gap — "my name is …" said in that room adds one. Rooms that have a
    sample but no satellite any more are listed too. Satellite samples of
    the current speaker model only; a phone's are never used by a room."""
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT r.room_id, bool_or(v.id IS NOT NULL) AS current
                  FROM (SELECT room_id FROM satellites
                        UNION
                        SELECT room_id FROM voice_profiles
                         WHERE person_id = :pid AND source = 'satellite'
                           AND model = :current AND room_id IS NOT NULL) r
                  LEFT JOIN voice_profiles v
                    ON v.room_id = r.room_id AND v.person_id = :pid
                   AND v.source = 'satellite' AND v.model = :current
                 GROUP BY r.room_id
                 ORDER BY r.room_id
                """
            ),
            {"pid": person_id, "current": VoiceProfilesRepository.EMBEDDING_MODEL_TAG},
        )
        return [VoiceRoom(room_id=r[0], current=bool(r[1])) for r in rows.all()]


# ─── Destructive ───────────────────────────────────────────────────────────


@router.delete(
    "/{person_id}", status_code=204,
    dependencies=[Depends(require_admin_mutation)],
)
async def delete_person(person_id: int, request: Request) -> Response:
    """The same delete as the voice "forget me" path (which runs it only
    for a voice that matches the person's own samples; this is the
    admin's way), in one transaction:

    * what they said (owner, 2026-10-17): every ``conversation_log`` and
      ``intents_log`` row voice identification attributed to them as the
      speaker, and the short-term conversation of the sessions those turns
      were in (``voice_history.delete_person_history``). A turn in which
      someone else said their name is the other speaker's and stays;
    * then the person: their voice samples, memories, favorites,
      preferences and listening history (``music_listens``, V051) go with
      the row (FK cascades). What other tables keep of them (a chat-mic
      message's speaker mark, an alias they taught, a phone or browser
      claimed as theirs, a room's music being for them) lapses to NULL.

    Plugins are told (SDK 1.18, ``core.voice_history_deleted``) by the
    core, the process their event bus lives in: the forget is recorded in
    this transaction, and after the commit this asks the core to announce
    it (``POST /v1/admin/voice-history/announce-forgets``). If the core is
    down, the delete still succeeds and the core announces it when back.
    """
    from domovoi.media_understanding.faces import unmerge_person, unname_faces

    from domovoi import admin_auth
    from web.backend.api import devices as devices_api

    async with session_scope() as s:
        await voice_history.delete_person_history(s, person_id)
        notice = await unmerge_person(s, person_id, forgetting=False)
        await unname_faces(s, person_id)            # their faces become unnamed
        # Their phones and browsers stop being theirs (the FK sets NULL):
        # an owner change, so admin on them ends first (owner decision
        # 2026-11-30), and each is told below.
        released = await admin_auth.end_admin_on_person_devices(s, person_id)
        result = await s.execute(
            text("DELETE FROM people WHERE id = :id"), {"id": person_id}
        )
        if (result.rowcount or 0) == 0:
            # Nothing was theirs either (the FK); raising rolls it back.
            raise HTTPException(status_code=404, detail=f"person {person_id} not found")
    for device_id in released:
        await devices_api.owner_changed_event(request, device_id, None)
    # Committed: ask the core to tell plugins now (SDK 1.18,
    # core.voice_history_deleted). The forget is already recorded in the
    # transaction above (voice_history_forgets), so a core that is down
    # announces it at its next start or hourly tick instead; the delete
    # never waits on, or fails with, the core.
    status, _ = await post_admin(
        "/v1/admin/voice-history/announce-forgets", {},
        timeout=5.0, headers=auth_forward_headers(request),
    )
    if status != 200:
        log.info(
            "people: core not told of person %d's forget now (status %s); "
            "it announces it at its next start or tick", person_id, status,
        )
    # 204, unless there is something the admin should know about their faces.
    return JSONResponse({"notice": notice}) if notice else Response(status_code=204)


@router.delete(
    "/{person_id}/profiles/{profile_id}", status_code=204,
    dependencies=[Depends(require_admin_mutation)],
)
async def delete_profile(person_id: int, profile_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text(
                """
                DELETE FROM voice_profiles
                WHERE id = :pfid AND person_id = :pid
                """
            ),
            {"pfid": profile_id, "pid": person_id},
        )
    if (result.rowcount or 0) == 0:
        raise HTTPException(
            status_code=404,
            detail=f"voice profile {profile_id} not found for person {person_id}",
        )


# ─── Memories / favorites / preferences ────────────────────────────


@router.get(
    "/{person_id}/memories", response_model=list[Memory], dependencies=READ
)
async def list_memories(
    person_id: int,
    status: str | None = Query(default=None),
) -> list[Memory]:
    """List memories for this person. ``status`` filters when set
    (active / pending / rejected); default returns every row so the
    UI audit view can see implicit-pending alongside active."""
    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        if status:
            rows = await s.execute(
                text(
                    """
                    SELECT id, person_id, body, topic, source, status, created_at
                    FROM memories
                    WHERE person_id = :pid AND status = :status
                    ORDER BY created_at DESC
                    LIMIT 200
                    """
                ),
                {"pid": person_id, "status": status},
            )
        else:
            rows = await s.execute(
                text(
                    """
                    SELECT id, person_id, body, topic, source, status, created_at
                    FROM memories
                    WHERE person_id = :pid
                    ORDER BY created_at DESC
                    LIMIT 200
                    """
                ),
                {"pid": person_id},
            )
        return [
            Memory(
                id=int(r[0]),
                person_id=int(r[1]),
                body=r[2],
                topic=r[3],
                source=r[4],
                status=r[5],
                created_at=r[6],
            )
            for r in rows.all()
        ]


@router.post(
    "/{person_id}/memories", response_model=Memory, status_code=201,
    dependencies=DEVICE,
)
async def create_memory(person_id: int, payload: MemoryCreate) -> Memory:
    """Manual memory entry from the web UI — always ``source='manual',
    status='active'``. Voice-captured memories go through the
    Domovoi server's MemoryHandler instead."""
    body = (payload.body or "").strip()
    if not body:
        raise HTTPException(status_code=400, detail="body is required")
    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        row = await s.execute(
            text(
                """
                INSERT INTO memories (person_id, body, topic, source, status)
                VALUES (:pid, :body, :topic, 'manual', 'active')
                RETURNING id, person_id, body, topic, source, status, created_at
                """
            ),
            {"pid": person_id, "body": body, "topic": payload.topic},
        )
        result = row.first()
    if result is None:
        raise HTTPException(status_code=500, detail="memory insert returned no row")
    return Memory(
        id=int(result[0]),
        person_id=int(result[1]),
        body=result[2],
        topic=result[3],
        source=result[4],
        status=result[5],
        created_at=result[6],
    )


@router.patch(
    "/{person_id}/memories/{memory_id}", response_model=Memory,
    dependencies=DEVICE,
)
async def patch_memory(
    person_id: int, memory_id: int, payload: MemoryPatch
) -> Memory:
    """Update status, body, or topic.

    The status patch is how the web UI promotes implicit-pending
    memories to active (or rejects them). Body/topic edits cover
    typo fixes and re-tagging.
    """
    sets: list[str] = []
    params: dict = {"id": memory_id, "pid": person_id}
    if payload.status is not None:
        sets.append("status = :status")
        params["status"] = payload.status
    if payload.body is not None:
        body = payload.body.strip()
        if not body:
            raise HTTPException(status_code=400, detail="body cannot be empty")
        sets.append("body = :body")
        params["body"] = body
    if payload.topic is not None:
        sets.append("topic = :topic")
        params["topic"] = payload.topic or None
    if not sets:
        raise HTTPException(status_code=400, detail="no fields to patch")
    sql = (
        "UPDATE memories SET "
        + ", ".join(sets)
        + " WHERE id = :id AND person_id = :pid "
        + "RETURNING id, person_id, body, topic, source, status, created_at"
    )
    async with session_scope() as s:
        row = await s.execute(text(sql), params)
        result = row.first()
    if result is None:
        raise HTTPException(
            status_code=404,
            detail=f"memory {memory_id} not found for person {person_id}",
        )
    return Memory(
        id=int(result[0]),
        person_id=int(result[1]),
        body=result[2],
        topic=result[3],
        source=result[4],
        status=result[5],
        created_at=result[6],
    )


@router.delete(
    "/{person_id}/memories/{memory_id}", status_code=204, dependencies=DEVICE
)
async def delete_memory(person_id: int, memory_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text(
                """
                DELETE FROM memories
                WHERE id = :id AND person_id = :pid
                """
            ),
            {"id": memory_id, "pid": person_id},
        )
    if (result.rowcount or 0) == 0:
        raise HTTPException(
            status_code=404,
            detail=f"memory {memory_id} not found for person {person_id}",
        )


@router.get(
    "/{person_id}/favorites", response_model=list[Favorite], dependencies=READ
)
async def list_favorites(
    person_id: int, kind: str | None = Query(default=None)
) -> list[Favorite]:
    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        if kind:
            rows = await s.execute(
                text(
                    """
                    SELECT id, person_id, kind, value, rank
                    FROM favorites
                    WHERE person_id = :pid AND kind = :kind
                    ORDER BY rank, created_at
                    """
                ),
                {"pid": person_id, "kind": kind.strip().lower()},
            )
        else:
            rows = await s.execute(
                text(
                    """
                    SELECT id, person_id, kind, value, rank
                    FROM favorites
                    WHERE person_id = :pid
                    ORDER BY kind, rank, created_at
                    """
                ),
                {"pid": person_id},
            )
        return [
            Favorite(
                id=int(r[0]),
                person_id=int(r[1]),
                kind=r[2],
                value=r[3],
                rank=int(r[4]),
            )
            for r in rows.all()
        ]


@router.post(
    "/{person_id}/favorites", response_model=Favorite, status_code=201,
    dependencies=DEVICE,
)
async def create_favorite(person_id: int, payload: FavoriteCreate) -> Favorite:
    kind = (payload.kind or "").strip().lower()
    value = (payload.value or "").strip()
    if not kind or not value:
        raise HTTPException(status_code=400, detail="kind and value are required")
    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        row = await s.execute(
            text(
                """
                INSERT INTO favorites (person_id, kind, value, rank)
                VALUES (:pid, :kind, :value, :rank)
                ON CONFLICT (person_id, kind, value) DO UPDATE
                    SET rank = EXCLUDED.rank
                RETURNING id, person_id, kind, value, rank
                """
            ),
            {
                "pid": person_id,
                "kind": kind,
                "value": value,
                "rank": payload.rank,
            },
        )
        result = row.first()
    if result is None:
        raise HTTPException(status_code=500, detail="favorite insert returned no row")
    return Favorite(
        id=int(result[0]),
        person_id=int(result[1]),
        kind=result[2],
        value=result[3],
        rank=int(result[4]),
    )


@router.delete(
    "/{person_id}/favorites/{favorite_id}", status_code=204,
    dependencies=DEVICE,
)
async def delete_favorite(person_id: int, favorite_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text(
                """
                DELETE FROM favorites
                WHERE id = :id AND person_id = :pid
                """
            ),
            {"id": favorite_id, "pid": person_id},
        )
    if (result.rowcount or 0) == 0:
        raise HTTPException(
            status_code=404,
            detail=f"favorite {favorite_id} not found for person {person_id}",
        )


@router.get("/{person_id}/preferences", dependencies=READ)
async def get_preferences(person_id: int) -> dict:
    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        row = await s.execute(
            text("SELECT preferences FROM people WHERE id = :id"),
            {"id": person_id},
        )
        result = row.scalar()
    return dict(result) if result else {}


@router.patch("/{person_id}/preferences", dependencies=DEVICE)
async def patch_preferences(
    person_id: int, payload: PreferencesPatch
) -> dict:
    """Merge ``set`` and remove ``unset`` keys atomically.

    Read-modify-write inside a single transaction — at household scale
    the contention is zero and the alternative (chained jsonb_set +
    json_object minus) is harder to read than the equivalent dict ops.
    """
    import json

    async with session_scope() as s:
        await _ensure_person_exists(s, person_id)
        row = await s.execute(
            text("SELECT preferences FROM people WHERE id = :id"),
            {"id": person_id},
        )
        current = row.scalar()
        prefs: dict = dict(current) if current else {}
        for k, v in (payload.set or {}).items():
            prefs[k] = v
        for k in payload.unset or []:
            prefs.pop(k, None)
        await s.execute(
            text(
                """
                UPDATE people
                SET preferences = CAST(:prefs AS JSONB)
                WHERE id = :id
                """
            ),
            {"id": person_id, "prefs": json.dumps(prefs)},
        )
    return prefs


# ─── Helpers ───────────────────────────────────────────────────────────────


async def _ensure_person_exists(s, person_id: int) -> None:
    row = await s.execute(
        text("SELECT 1 FROM people WHERE id = :id"), {"id": person_id}
    )
    if row.first() is None:
        raise HTTPException(
            status_code=404, detail=f"person {person_id} not found"
        )


# ─── Helpers ───────────────────────────────────────────────────────────────


async def _namesake_counts(s: Any) -> dict[int, int]:
    """How many OTHER people have each person's full name, compared as the
    one-name rule compares (``PeopleRepository.name_key``: case, Unicode
    case folding, NFC, spacing). Only pairs from before the rule exist."""
    names = (await s.execute(text("SELECT id, name FROM people"))).all()
    by_key: dict[str, list[int]] = {}
    for pid, name in names:
        by_key.setdefault(PeopleRepository.name_key(name), []).append(int(pid))
    return {pid: len(ids) - 1 for ids in by_key.values() for pid in ids}


def _row_to_person(r: Any, *, namesakes: int | None = None) -> Person:
    return Person(
        id=int(r[0]),
        name=r[1],
        created_at=r[2],
        last_seen_at=r[3],
        notes=r[4],
        voice_profile_count=int(r[5]),
        presence_tier=_presence_tier_for(r[3]),
        namesakes=namesakes if namesakes is not None else (int(r[6]) if len(r) > 6 else 0),
        device_count=int(r[7] or 0) if len(r) > 7 else 0,
        voice_relearn=len(r) > 8 and r[8] is not None and int(r[5]) == 0,
    )


def _row_to_turn(r: Any, *, with_voice: bool = False) -> ConversationTurn:
    return ConversationTurn(
        id=int(r[0]),
        session_id=r[1],
        at=r[2],
        room_id=r[3],
        user_text=r[4],
        assistant_text=r[5],
        matched_handler=r[6],
        matched_path=r[7],
        # Optional: only the SELECTs that ask for it have an 8th column.
        utterance_trigger=r[8] if len(r) > 8 else None,
        voice_match=(
            voice_match.from_row(r[-voice_match.SELECT_TAIL_WIDTH:]) if with_voice else None
        ),
    )


def _presence_tier_for(last_seen_at: datetime | None) -> str:
    """Recompute the urgency ladder used by VoiceProfileHandler.

    Mirrors `voice_identifier._presence_tier` but isolated here so the
    web backend doesn't depend on the identifier (which pulls in the
    embedding stack). If thresholds drift between the two, it's the
    audit-side ledger that matters — fix the identifier, not this.
    """
    if last_seen_at is None:
        return "high"
    now = datetime.now(timezone.utc)
    if last_seen_at.tzinfo is None:
        last_seen_at = last_seen_at.replace(tzinfo=timezone.utc)
    elapsed = (now - last_seen_at).total_seconds()
    if elapsed < core_settings.voice_profile_soft_tier_sec:
        return "low"
    if elapsed < core_settings.voice_profile_hard_tier_sec:
        return "medium"
    return "high"
