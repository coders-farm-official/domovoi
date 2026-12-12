"""``/api/docker-names/copy``: the web's half of "This is the house now"
(Settings -> System; core: ``domovoi/house_copy_routes.py``).

Security tier at this hop too (an admin Bearer; 403 for the cookie alone,
501 before setup), the caller's credential forwarded; the core refuses
with a plain 409 line when the house isn't marked as a copy, a copy
question is open, or the other house is still there.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from domovoi.admin_auth import require_admin_security, require_admin_security_read
from web.backend.domovoi_client import auth_forward_headers, bridge_response, get_admin, post_admin

router = APIRouter(prefix="/api/docker-names", tags=["docker-names"])


@router.get("/copy", dependencies=[Depends(require_admin_security_read)])
async def copy_status(request: Request):
    """Whether this house is marked as a copy, where the other one was, and
    whether it is still there (admin)."""
    return bridge_response(
        *await get_admin("/v1/admin/docker-names/copy", headers=auth_forward_headers(request))
    )


@router.post("/copy/clear", dependencies=[Depends(require_admin_security)])
async def copy_clear(request: Request):
    """"This is the house now" (admin): clear the copy mark so plugins can
    take their existing servers back at their next start."""
    return bridge_response(
        *await post_admin(
            "/v1/admin/docker-names/copy/clear", {}, headers=auth_forward_headers(request)
        )
    )
