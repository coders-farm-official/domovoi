"""Core routes for recipes and cooking mode (1.6.0): ``/v1/recipes``.

The web's Recipes page reads and writes the ``recipes`` table itself
(``web/backend/api/recipes.py``, through :mod:`domovoi.recipes.store`).
Two things only the core does, and the web forwards the caller's
credentials to:

* ``POST /v1/recipes/import`` ``{url}``: fetch the page, find its recipe,
  save it (:mod:`domovoi.recipes.fetch`). The one outbound fetch of
  cooking mode, made only when someone asks: refused under "No internet"
  (409, ``X-Domovoi-Refusal: internet-off``), budgeted per source (at
  most :data:`IMPORTS_PER_MINUTE` a minute), and every refusal a sentence
  with a ``code`` the page can act on.
* ``GET /v1/recipes/cooking/room/{room_id}``: the step the room is cooking
  (a video satellite's kiosk shows it in large text); ``cooking: false``
  otherwise. Read from the core's memory, no database.

Tier: device (``require_device``: the household token in its header or an
admin Bearer), as the lists are household data.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from domovoi import admin_auth, egress
from domovoi.admin_auth import require_device
from domovoi.recipes import cooking, fetch, store

log = logging.getLogger(__name__)

router = APIRouter(tags=["recipes"])
DEVICE = [Depends(require_device)]

IMPORTS_PER_MINUTE = 10
IMPORT_LIMITER = admin_auth.SlidingWindowLimiter(max_per_window=IMPORTS_PER_MINUTE, window_sec=60.0)

#: HTTP status for each refusal of an import.
_STATUS = {
    "recipe_link_bad": 422, "no_recipe": 422, "recipe_link_not_public": 422, "recipe_page_too_large": 422,
    "recipe_page_unreachable": 502, "recipe_page_error": 502, "recipe_page_too_slow": 504,
}


class RecipeImportBody(BaseModel):
    url: str = Field(..., min_length=1, max_length=2000)


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "image"}


@router.post("/v1/recipes/import", dependencies=DEVICE)
async def import_recipe(request: Request, body: RecipeImportBody) -> dict[str, Any]:
    """Add the recipe on a web page. ``outcome``: ``added``, or ``already``
    when that link was saved before (nothing is fetched then)."""
    if not IMPORT_LIMITER.allow(admin_auth.request_source(request)):
        raise HTTPException(status_code=429, detail={"code": "busy", "message":
                            "Too many links at once. Try again in a minute."}, headers={"Retry-After": "60"})
    try:
        row, outcome = await fetch.import_from_link(body.url)
    except egress.InternetTurnedOff:
        raise egress.http_exception("recipe import") from None
    except fetch.RecipeImportError as e:
        log.info("recipes: import refused (%s)", e.code)
        raise HTTPException(status_code=_STATUS.get(e.code, 422),
                            detail={"code": e.code, "message": e.message}) from None
    except store.RecipeError as e:
        raise HTTPException(status_code=409 if e.code == "too_many_recipes" else 422,
                            detail={"code": e.code, "message": e.message}) from None
    return {"recipe": _public(row), "outcome": outcome}


@router.get("/v1/recipes/cooking/room/{room_id}", dependencies=DEVICE)
async def room_cooking(room_id: str) -> dict[str, Any]:
    """The room's cooking step, or ``cooking: false``."""
    sess = cooking.for_room(room_id[:100])
    if sess is None or sess.step is None:
        return {"cooking": False, "step": None}
    return {"cooking": True, "step": sess.view()}
