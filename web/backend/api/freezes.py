"""``GET /api/health/freezes``: the core's record of freezes and forced
restarts, for Settings → System → Health.

A security-tier read at this hop too (an admin Bearer; ``501`` before
setup). The core reads its own files; this forwards the caller's credential.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from domovoi.admin_auth import require_admin_security_read
from web.backend.domovoi_client import auth_forward_headers, bridge_response, get_admin

router = APIRouter(prefix="/api/health", tags=["health"])

CORE_PATH = "/v1/admin/health/freezes"


@router.get("/freezes", dependencies=[Depends(require_admin_security_read)])
async def freezes(request: Request):
    """When Domovoi froze or restarted itself, how long, what was running,
    and how many times this week (the core's ``GET
    /v1/admin/health/freezes``)."""
    return bridge_response(*await get_admin(CORE_PATH, headers=auth_forward_headers(request)))
