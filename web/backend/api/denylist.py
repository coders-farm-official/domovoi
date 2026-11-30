"""Voice denylist — opt-out registry.

Each row is one anonymous embedding the matcher should suppress. Rows
intentionally have no person FK; a denylisted user has explicitly
declined to be a ``people`` row. The web UI surfaces this as an admin
page where the user can review and remove entries (e.g. after a guest
asked to be re-prompted on a future visit).

The list is a household read (``require_device_read``) since security
review round 7 (R7-VOICE-4): it says when and in which room each person
opted out, and a note written from a phone used to carry that phone's
device id (``room=phone-<id>``), the input a device-key takeover needs.
The People page reads it for a count, with the household token like the
roster beside it. Old notes are answered with the id cut out.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from domovoi.admin_auth import require_admin_mutation, require_device_read
from domovoi.db.repositories import VoiceDenylistRepository
from web.backend.db import session_scope
from web.backend.schemas import DenylistEntry

router = APIRouter(prefix="/api/denylist", tags=["denylist"])

# The whole note the voice-profile handler wrote for a phone before
# R7-VOICE-4: "opted out from room=phone-<device id>", the id in the devices
# tier's shape (web/backend/api/devices.py _DEVICE_ID_RE). Matched whole, so
# a room id that merely contains "phone-" (headphone-x) is never touched.
_PHONE_NOTE = re.compile(r"opted out from room=phone-[A-Za-z0-9][A-Za-z0-9._:-]{2,63}\Z")
_PHONE_NOTE_SHOWN = "opted out from room=phone"


def _without_device_ids(notes: str | None) -> str | None:
    if notes and _PHONE_NOTE.match(notes):
        return _PHONE_NOTE_SHOWN
    return notes


@router.get("", response_model=list[DenylistEntry], dependencies=[Depends(require_device_read)])
async def list_denylist() -> list[DenylistEntry]:
    async with session_scope() as s:
        rows = await s.execute(
            text(
                """
                SELECT id, denylisted_at, notes
                FROM voice_denylist
                WHERE model = :model
                ORDER BY denylisted_at DESC
                """
            ),
            # Only the current speaker model's opt-outs are ever matched.
            {"model": VoiceDenylistRepository.EMBEDDING_MODEL_TAG},
        )
        return [
            DenylistEntry(id=int(r[0]), denylisted_at=r[1], notes=_without_device_ids(r[2]))
            for r in rows.all()
        ]


@router.delete(
    "/{entry_id}", status_code=204,
    dependencies=[Depends(require_admin_mutation)],
)
async def delete_denylist_entry(entry_id: int) -> None:
    async with session_scope() as s:
        result = await s.execute(
            text("DELETE FROM voice_denylist WHERE id = :id"), {"id": entry_id}
        )
    if (result.rowcount or 0) == 0:
        raise HTTPException(
            status_code=404, detail=f"denylist entry {entry_id} not found"
        )
