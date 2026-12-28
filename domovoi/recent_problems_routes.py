"""``GET /v1/admin/health/recent-problems``: the core's recent warnings and
errors (:mod:`domovoi.recent_problems`), for Settings → System → Health.

A SECURITY-TIER read (``require_admin_security_read``, like the library's
tag changes): an admin Bearer only, and ``501`` before setup, so nobody on
the network reads the house's warning lines before an admin exists. They
are redacted like the log file, but they still name rooms, plugins and
what failed. The web merges them with its own
(``web/backend/api/recent_problems.py``).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from domovoi import outside_gate, recent_problems
from domovoi.admin_auth import require_admin_security_read

router = APIRouter()


@router.get("/v1/admin/health/recent-problems", dependencies=[Depends(require_admin_security_read)])
async def admin_recent_problems(
    limit: int | None = Query(None, ge=1, le=recent_problems.MAX_LINES),
) -> dict[str, Any]:
    """``{"lines": [{at, level, logger, message}], "max": N}``, newest
    first; at most ``limit`` lines when given. ``outside_refused_at`` once a
    caller from outside the home has been asked to sign in."""
    answer = recent_problems.payload(limit)
    refused = outside_gate.last_refused_at()
    if refused:
        answer["outside_refused_at"] = refused
    return answer
