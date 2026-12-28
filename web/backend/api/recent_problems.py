"""``GET /api/health/recent-problems``: the house's recent warnings and
errors on Settings → System → Health, the web's own and the core's together
(owner-approved, 2026-11-28).

Each process keeps its own buffer (:mod:`domovoi.recent_problems`). This
route reads the web's, asks the core for its (``GET
/v1/admin/health/recent-problems``, the caller's credential forwarded), and
returns both, newest first, each line tagged ``process: "core" | "web"``,
with ``count``, ``first_at`` and ``last_at`` (a line said again is one).
When the core doesn't answer, the web's lines come back on their own with
``core: "unreachable"`` (``"unavailable"`` when it answered but refused or
doesn't have the route), so the page can say why the core's are missing.

A security-tier read at this hop too (``require_admin_security_read``: an
admin Bearer, ``403`` for the cookie alone, ``501`` before setup). The core's lines
are scrubbed and cut once more here: a core that skipped its own scrub
still can't put a credential on the page.

"Report a problem" adds the same lines when an admin ticks it
(``web/backend/api/help.py``, :func:`merged`).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from domovoi import outside_gate, recent_problems
from domovoi.admin_auth import require_admin_security_read
from domovoi.log_privacy import scrub
from web.backend.domovoi_client import auth_forward_headers, get_admin

router = APIRouter(prefix="/api/health", tags=["health"])

CORE_PATH = "/v1/admin/health/recent-problems"
#: The most either route returns: both processes' buffers, whole.
MAX_MERGED = 2 * recent_problems.MAX_LINES

_FIELDS = ("at", "level", "logger", "message")


def _clean(line: Any, process: str) -> dict[str, str] | None:
    """One line as the page gets it, or None for a line that isn't one."""
    if not isinstance(line, dict):
        return None
    out = {k: line.get(k) for k in _FIELDS}
    if not all(isinstance(v, str) for v in out.values()):
        return None
    out["message"] = recent_problems.cut(scrub(out["message"]), recent_problems.LINE_MAX)
    out["logger"] = recent_problems.cut(scrub(out["logger"]), recent_problems.NAME_MAX)
    out["level"] = out["level"][:16]
    out["at"] = out["at"][:40]
    out["process"] = process
    # A line said again (domovoi/recent_problems.py): how often, first and
    # last. A core from before the count is one line, said once.
    count = line.get("count")
    out["count"] = count if isinstance(count, int) and not isinstance(count, bool) and count >= 1 else 1
    for key in ("first_at", "last_at"):
        value = line.get(key)
        out[key] = value[:40] if isinstance(value, str) and value else out["at"]
    return out


async def merged(request: Request, limit: int | None = None) -> dict[str, Any]:
    """The web's lines and the core's, newest first (see the module
    docstring): ``{"lines": [...], "max": N, "core": "ok" | "unreachable"
    | "unavailable"}``."""
    web_lines = [c for c in (_clean(x, "web") for x in recent_problems.BUFFER.lines()) if c]
    status, doc = await get_admin(CORE_PATH, headers=auth_forward_headers(request))
    core_lines: list[dict[str, str]] = []
    if status == 200 and isinstance(doc, dict) and isinstance(doc.get("lines"), list):
        core = "ok"
        core_lines = [c for c in (_clean(x, "core") for x in doc["lines"][:recent_problems.MAX_LINES]) if c]
    elif status == 0 or status >= 500:
        core = "unreachable"
    else:
        core = "unavailable"
    lines = sorted(web_lines + core_lines, key=lambda ln: ln["at"], reverse=True)
    if limit is not None:
        lines = lines[:limit]
    answer = {"lines": lines, "max": recent_problems.MAX_LINES, "core": core}
    refused = _latest_refusal(outside_gate.last_refused_at(), doc if core == "ok" else None)
    if refused:
        answer["outside_refused_at"] = refused
    return answer


def _latest_refusal(web: str | None, core_doc: Any) -> str | None:
    """When an outside caller was last asked to sign in, by either process
    (domovoi/outside_gate.py). ``None`` when neither has turned one away."""
    core = core_doc.get("outside_refused_at") if isinstance(core_doc, dict) else None
    seen = [t for t in (web, core) if isinstance(t, str) and len(t) <= 40]
    return max(seen, default=None)


def as_text(lines: list[dict[str, str]]) -> str:
    """The lines as plain text, one per line, the way the page's Copy
    button writes them (a line said again ends " (×37 since <first>)")."""
    return "\n".join(
        f"{ln['at']} {ln.get('process', '?')} {ln['level']} {ln['logger']}: {ln['message']}"
        f"{recent_problems.repeat_words(ln)}" for ln in lines
    )


@router.get("/recent-problems", dependencies=[Depends(require_admin_security_read)])
async def recent(request: Request,
                 limit: int | None = Query(None, ge=1, le=MAX_MERGED)) -> dict[str, Any]:
    """The house's recent warnings and errors, newest first, each tagged
    with the process that logged it."""
    return await merged(request, limit)
