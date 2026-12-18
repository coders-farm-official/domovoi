"""Recipes API — the household's recipe library (V100), Tools → Recipes.

The same recipes voice cooks ("let's cook banana bread",
``domovoi/handlers/cooking.py``): every read and write goes through
``domovoi/recipes/store.py``, so a recipe is checked the same way however
it is saved.

Auth tiers, like the lists (household data): reading takes the READ half
of the device tier (``require_device_read``: the household token, an admin
Bearer, the dashboard cookie; the picture also ``?device_token=``, for an
``<img>``); every write takes the device tier (``require_device``: the
household token or an admin Bearer). Anyone in the household may add,
change or delete a recipe, as with a list; the dashboard asks before a
delete.

Routes:

* ``GET    /api/recipes?q=&limit=&offset=``   the library (newest change first), searched
* ``POST   /api/recipes``                     save one typed in (or a Cooklang import, edited)
* ``POST   /api/recipes/import``              ``{url}``: add from a link (the core fetches it)
* ``POST   /api/recipes/parse-cooklang``      ``{text, title?}``: Cooklang text as recipe
  fields, saved by nothing (the page opens them in the editor)
* ``GET    /api/recipes/{id}``                one recipe
* ``PATCH  /api/recipes/{id}``                change the fields given
* ``DELETE /api/recipes/{id}``                delete it
* ``GET    /api/recipes/{id}/image``          its picture (JPEG, PNG, WebP or GIF), 404 if none
* ``DELETE /api/recipes/{id}/image``          drop the picture
* ``GET    /api/satellites/{room}/cooking``   the step a room is cooking (a video satellite's kiosk)

Refusals: 404 for a recipe that isn't there; 422 with ``detail: {code,
message}`` for a recipe the house won't keep (``recipe_invalid``, ``recipe_too_long``,
``recipe_empty``); 409 ``too_many_recipes`` at :data:`~domovoi.recipes.store.MAX_RECIPES`.
An import's refusals are the core's (``domovoi/recipes/routes.py``):
``no_recipe`` ("I couldn't find a recipe on that page."), ``recipe_link_bad``,
``recipe_link_not_public``, ``recipe_page_unreachable`` and the rest, and 409 with
``X-Domovoi-Refusal: internet-off`` under "No internet".
"""

from __future__ import annotations

import asyncio
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from domovoi.admin_auth import require_device, require_device_media, require_device_read
from domovoi.recipes import parse as P
from domovoi.recipes import store
from web.backend.api.csrf_guard import require_requested_with
from web.backend.db import session_scope
from web.backend.domovoi_client import auth_forward_headers, bridge_response, get_admin, post_admin

router = APIRouter(tags=["recipes"])

DEVICE = [Depends(require_device)]
IMPORT = [Depends(require_requested_with), Depends(require_device)]
READ = [Depends(require_device_read)]

#: How long the web waits for the core to fetch and read a page.
IMPORT_TIMEOUT_SEC = 90.0     # the page (at most 40 s), its picture (20 s), the parse (8 s)


class RecipeStep(BaseModel):
    text: str = Field(..., max_length=P.STEP_MAX + 100)
    section: Optional[str] = Field(None, max_length=P.SECTION_MAX + 100)


class RecipeFields(BaseModel):
    title: str = Field(..., max_length=P.TITLE_MAX + 100)
    description: str = Field("", max_length=P.DESCRIPTION_MAX + 100)
    ingredients: list[str] = Field(default_factory=list, max_length=P.LIST_MAX)
    steps: list[RecipeStep] = Field(default_factory=list, max_length=P.LIST_MAX)
    servings: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    prep_s: Optional[int] = None
    cook_s: Optional[int] = None
    total_s: Optional[int] = None
    source_url: Optional[str] = Field(None, max_length=P.URL_MAX)
    site_name: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    author: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    notes: str = Field("", max_length=P.NOTES_MAX + 100)


class RecipePatch(BaseModel):
    title: Optional[str] = Field(None, max_length=P.TITLE_MAX + 100)
    description: Optional[str] = Field(None, max_length=P.DESCRIPTION_MAX + 100)
    ingredients: Optional[list[str]] = Field(None, max_length=P.LIST_MAX)
    steps: Optional[list[RecipeStep]] = Field(None, max_length=P.LIST_MAX)
    servings: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    prep_s: Optional[int] = None
    cook_s: Optional[int] = None
    total_s: Optional[int] = None
    source_url: Optional[str] = Field(None, max_length=P.URL_MAX)
    site_name: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    author: Optional[str] = Field(None, max_length=P.SHORT_MAX + 100)
    notes: Optional[str] = Field(None, max_length=P.NOTES_MAX + 100)


class RecipeImport(BaseModel):
    url: str = Field(..., min_length=1, max_length=P.URL_MAX)


class CooklangText(BaseModel):
    text: str = Field(..., min_length=1, max_length=200_000)
    title: Optional[str] = Field(None, max_length=P.TITLE_MAX)


def _refuse(e: store.RecipeError) -> HTTPException:
    status = 409 if e.code == "too_many_recipes" else 422
    return HTTPException(status_code=status, detail={"code": e.code, "message": e.message})


def _out(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "image"}


@router.get("/api/recipes", dependencies=READ)
async def all_recipes(q: Optional[str] = Query(None, max_length=100), limit: int = Query(100, ge=1, le=200),
                      offset: int = Query(0, ge=0, le=100_000)) -> dict[str, Any]:
    async with session_scope() as s:
        rows, total = await store.list_recipes(s, q=q, limit=limit, offset=offset)
    return {"recipes": rows, "total": total}


@router.post("/api/recipes", status_code=201, dependencies=DEVICE)
async def create_recipe(payload: RecipeFields) -> dict[str, Any]:
    async with session_scope() as s:
        try:
            return _out(await store.create_recipe(s, payload.model_dump()))
        except store.RecipeError as e:
            raise _refuse(e) from None


@router.post("/api/recipes/import", dependencies=IMPORT)
async def import_recipe(request: Request, payload: RecipeImport):
    """Add the recipe on a web page: the core fetches it (only now, because
    someone asked), finds its recipe data and saves it."""
    status, body = await post_admin("/v1/recipes/import", {"url": payload.url}, timeout=IMPORT_TIMEOUT_SEC,
                                    headers=auth_forward_headers(request))
    return bridge_response(status, body)


@router.post("/api/recipes/parse-cooklang", dependencies=DEVICE)
async def parse_cooklang(payload: CooklangText) -> dict[str, Any]:
    """Cooklang text as recipe fields, for the editor to show; nothing saved.
    Parsed in a worker thread, so a large paste never holds up the event loop."""
    recipe = await asyncio.to_thread(P.parse_cooklang, payload.text, title=payload.title)
    if recipe is None:
        raise HTTPException(status_code=422, detail={
            "code": "no_recipe", "message": "That text has no steps Domovoi could read as Cooklang."})
    out = recipe.to_dict()
    out.pop("image_url", None)
    return {"recipe": out}


async def _need(s: Any, recipe_id: int) -> dict[str, Any]:
    row = await store.get_recipe(s, recipe_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"recipe {recipe_id} not found")
    return row


@router.get("/api/recipes/{recipe_id}", dependencies=READ)
async def get_recipe(recipe_id: int) -> dict[str, Any]:
    async with session_scope() as s:
        return _out(await _need(s, recipe_id))


@router.patch("/api/recipes/{recipe_id}", dependencies=DEVICE)
async def patch_recipe(recipe_id: int, payload: RecipePatch) -> dict[str, Any]:
    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=400, detail="no fields provided")
    async with session_scope() as s:
        try:
            row = await store.update_recipe(s, recipe_id, fields)
        except store.RecipeError as e:
            raise _refuse(e) from None
    if row is None:
        raise HTTPException(status_code=404, detail=f"recipe {recipe_id} not found")
    return _out(row)


@router.delete("/api/recipes/{recipe_id}", status_code=204, dependencies=DEVICE)
async def delete_recipe(recipe_id: int) -> None:
    async with session_scope() as s:
        gone = await store.delete_recipe(s, recipe_id)
    if not gone:
        raise HTTPException(status_code=404, detail=f"recipe {recipe_id} not found")


# Loaded by URL (an <img>), so it wears the media gate, which also takes the
# read-only media cookie (R8-RECIPES-3); the other reads stay on READ.
@router.get("/api/recipes/{recipe_id}/image", dependencies=[Depends(require_device_media)])
async def recipe_image(recipe_id: int) -> Response:
    """The recipe's picture, as fetched when it was imported. Served as the
    image type its first bytes showed, never sniffed by the browser."""
    async with session_scope() as s:
        got = await store.image_of(s, recipe_id)
    if got is None:
        raise HTTPException(status_code=404, detail="no picture")
    data, kind = got
    return Response(content=data, media_type=kind, headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, max-age=3600",
    })


@router.delete("/api/recipes/{recipe_id}/image", status_code=204, dependencies=DEVICE)
async def remove_recipe_image(recipe_id: int) -> None:
    async with session_scope() as s:
        if not await store.remove_image(s, recipe_id):
            raise HTTPException(status_code=404, detail=f"recipe {recipe_id} not found")


@router.get("/api/satellites/{room_id}/cooking", dependencies=[Depends(require_device)])
async def room_cooking(request: Request, room_id: str):
    """The step a room is cooking (from the core's memory)."""
    status, body = await get_admin(f"/v1/recipes/cooking/room/{quote(room_id[:100], safe='')}",
                                   headers=auth_forward_headers(request))
    return bridge_response(status, body)
