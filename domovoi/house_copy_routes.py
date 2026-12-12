"""``/v1/admin/docker-names/copy``: the admin's "This is the house now"
(Settings -> System; :func:`domovoi.docker_names.clear_copy_mark`).

A house moved by copying its data folder, the old folder left in place at
the first start, is taken for a copy of the old one: it takes its own
Docker identity and its plugins start new, empty servers. Once the old
folder is gone the admin says so here, the mark is cleared, and the
plugins decide again whether to use their existing servers at their next
start (``Plugin.adopt_legacy`` runs at a plugin's start).

Security tier at both hops (an admin Bearer, 501 before setup, never the
household token): the read too, since it names the other house's folder.
The POST answers 409 on a house that isn't marked, while a copy question
is open, or while the original is still where it was recorded.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from domovoi import docker_names
from domovoi.admin_auth import (
    request_source,
    require_admin_security,
    require_admin_security_read,
)

router = APIRouter()


@router.get("/v1/admin/docker-names/copy", dependencies=[Depends(require_admin_security_read)])
async def admin_copy_status() -> dict[str, Any]:
    """``{marked, folder, original_here, open_question, can_clear}``."""
    return await docker_names.copy_status()


@router.post("/v1/admin/docker-names/copy/clear", dependencies=[Depends(require_admin_security)])
async def admin_copy_clear(request: Request) -> dict[str, Any]:
    """Clear the copy mark; see the module doc. 409 with a plain line when
    it can't be."""
    try:
        done = await docker_names.clear_copy_mark(who=f"admin via {request_source(request)}")
    except docker_names.CopyMarkRefused as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except docker_names.IdentityUnknown as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    return {**done, "restart_needed": True}
