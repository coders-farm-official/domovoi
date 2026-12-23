"""``GET /v1/admin/health/freezes``: the times Domovoi froze or was
restarted (:mod:`domovoi.freeze_report`), for Settings → System → Health.

A SECURITY-TIER read, like the recent warnings beside it: an admin Bearer
only, and ``501`` before setup. The stack excerpt names the code that was
running.
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends

from domovoi import freeze_report
from domovoi.admin_auth import require_admin_security_read

router = APIRouter()


@router.get("/v1/admin/health/freezes", dependencies=[Depends(require_admin_security_read)])
async def admin_freezes() -> dict[str, Any]:
    """``{"week_count", "total", "freezes": [...]}``, newest first."""
    return await asyncio.to_thread(freeze_report.payload)
