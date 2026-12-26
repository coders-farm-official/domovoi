"""``GET /api/house``: which house is this? Open, and asked by the dashboard
with no cookie and no header before it sends anything that names the person
(domovoi/house_id.py)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response

from domovoi import chat_access, house_id

from web.backend.db import session_scope

router = APIRouter(prefix="/api/house", tags=["house"])


@router.get("")
async def which_house(request: Request, response: Response) -> dict[str, Any]:
    """``{house_id, known_browser}``. The id is random and says only "the
    same house as before". ``known_browser`` is true only when the request
    carries a device key this house holds a hash of (the dashboard asks that
    way only after the house refused its stored household token, to tell
    "our token changed" from "another house"); a caller learns nothing it
    did not already hold."""
    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope() as s:
            house = await house_id.get_or_create(s)
            known = await chat_access.device_for_key(
                s, chat_access.presented_device_key(request)) is not None
    except Exception:  # noqa: BLE001 — the dashboard asks again
        raise HTTPException(status_code=503, detail="the database did not answer") from None
    return {"house_id": house, "known_browser": known}
