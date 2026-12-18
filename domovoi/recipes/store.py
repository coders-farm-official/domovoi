"""The household's recipes (V100): one module for every read and write.

The web's Recipes page (``web/backend/api/recipes.py``), the core's import
route (``domovoi/recipes/routes.py``) and voice ("let's cook banana bread",
``domovoi/handlers/cooking.py``) all go through here, so a recipe is
checked the same way however it arrives. The caller owns the transaction
(``session_scope`` commits).

Everything a recipe holds is checked by :func:`clean_fields`: plain text
only (no control characters), each field and list capped (the limits in
:mod:`domovoi.recipes.parse`), at least a title and one ingredient or
step. A source link must be ``http(s)``; the site's name is kept beside it
so the recipe always says where it came from.

Names. "Let's cook banana bread" finds a recipe by :func:`name_key` (the
title folded to lower-case letters and digits): the exact key first, then
a title that holds the words, then a close spelling (:func:`find_by_name`).
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from domovoi.recipes import parse as P

MAX_RECIPES = 2000
#: The recipe's picture: at most this many bytes, and only these kinds.
IMAGE_MAX_BYTES = 1024 * 1024
IMAGE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")


class RecipeError(ValueError):
    """A recipe the house can't take; ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


_LEADING_RE = re.compile(r"^(?:the|a|an|my|our|some|that|this)\s+")
_TRAILING_RE = re.compile(r"\s+(?:recipe|recipes)\Z")


def spoken_key(s: str) -> str:
    """A spoken or typed name as words: "the Banana Bread recipe" → "banana bread"."""
    t = re.sub(r"[^a-z0-9 ]", " ", _fold(s))
    t = " ".join(t.split())
    t = _LEADING_RE.sub("", t)
    return _TRAILING_RE.sub("", t)


def name_key(title: str) -> str:
    """The key a recipe is found by: its words with nothing between them."""
    return spoken_key(title).replace(" ", "")[:200]


def sniff_image(data: bytes) -> str | None:
    """The image type of ``data`` from its first bytes, or None (only the
    four kinds the Recipes page shows)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def _text(value: Any, limit: int, what: str, *, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise RecipeError("recipe_invalid", f"The {what} must be text.")
    t = P.clean_text(value, limit + 1)
    if len(t) > limit:
        raise RecipeError("recipe_too_long", f"The {what} is too long (at most {limit} characters).")
    if required and not t:
        raise RecipeError("recipe_invalid", f"The recipe needs a {what}.")
    return t


def _notes(value: Any) -> str:
    """Notes keep their lines (a person's own words, shown as written)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RecipeError("recipe_invalid", "The notes must be text.")
    lines = [P.clean_text(line, P.NOTES_MAX) for line in value.replace("\r\n", "\n").split("\n")]
    out = "\n".join(lines).strip()
    if len(out) > P.NOTES_MAX:
        raise RecipeError("recipe_too_long", f"The notes are too long (at most {P.NOTES_MAX} characters).")
    return out


def _seconds(value: Any, what: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RecipeError("recipe_invalid", f"The {what} must be a number of seconds.")
    v = int(value)
    if v <= 0:
        return None
    if v > 7 * 86400:
        raise RecipeError("recipe_invalid", f"The {what} is longer than a week.")
    return v


def _source(value: Any) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) > P.URL_MAX:
        raise RecipeError("recipe_invalid", "The source link isn't a web address.")
    v = value.strip()
    try:
        parts = urlsplit(v)
    except ValueError:
        parts = None
    if (parts is None or parts.scheme.lower() not in ("http", "https") or not parts.hostname
            or parts.username or parts.password or any(ord(c) < 33 for c in v)):
        raise RecipeError("recipe_invalid", "The source link must be a web address starting with http:// or https://.")
    return v


def clean_fields(d: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """The recipe fields of ``d``, checked and cleaned; :class:`RecipeError`
    for anything the house won't keep. ``partial``: only the keys present
    (an edit)."""
    out: dict[str, Any] = {}

    def has(k: str) -> bool:
        return (k in d) if partial else True

    if has("title"):
        out["title"] = _text(d.get("title"), P.TITLE_MAX, "title", required=True)
    if has("description"):
        out["description"] = _text(d.get("description"), P.DESCRIPTION_MAX, "description")
    if has("ingredients"):
        raw = d.get("ingredients") or []
        if not isinstance(raw, list):
            raise RecipeError("recipe_invalid", "The ingredients must be a list.")
        if len(raw) > P.LIST_MAX:
            raise RecipeError("recipe_too_long", f"A recipe can have at most {P.LIST_MAX} ingredients.")
        out["ingredients"] = [t for t in (_text(x, P.INGREDIENT_MAX, "ingredient") for x in raw) if t]
    if has("steps"):
        raw = d.get("steps") or []
        if not isinstance(raw, list):
            raise RecipeError("recipe_invalid", "The steps must be a list.")
        if len(raw) > P.LIST_MAX:
            raise RecipeError("recipe_too_long", f"A recipe can have at most {P.LIST_MAX} steps.")
        steps = []
        for x in raw:
            if isinstance(x, str):
                x = {"text": x, "section": None}
            if not isinstance(x, dict):
                raise RecipeError("recipe_invalid", "Each step must be text.")
            t = _text(x.get("text"), P.STEP_MAX, "step")
            if t:
                section = _text(x.get("section"), P.SECTION_MAX, "section name") or None
                steps.append({"text": t, "section": section})
        out["steps"] = steps
    if has("servings"):
        out["servings"] = _text(d.get("servings"), P.SHORT_MAX, "servings") or None
    for k, what in (("prep_s", "preparation time"), ("cook_s", "cooking time"), ("total_s", "total time")):
        if has(k):
            out[k] = _seconds(d.get(k), what)
    if has("source_url"):
        out["source_url"] = _source(d.get("source_url"))
    if has("site_name"):
        out["site_name"] = _text(d.get("site_name"), P.SHORT_MAX, "site name") or None
    if has("author"):
        out["author"] = _text(d.get("author"), P.SHORT_MAX, "author") or None
    if has("notes"):
        out["notes"] = _notes(d.get("notes"))
    if out.get("source_url") and not out.get("site_name") and not partial:
        out["site_name"] = P.site_of(out["source_url"])
    if not partial and not out.get("ingredients") and not out.get("steps"):
        raise RecipeError("recipe_empty", "A recipe needs at least one ingredient or step.")
    return out


# ─── rows ───────────────────────────────────────────────────────────────────

_SUMMARY_COLS = """id, title, site_name, servings, total_s, prep_s, cook_s,
    jsonb_array_length(ingredients) AS ingredient_count, jsonb_array_length(steps) AS step_count,
    (image IS NOT NULL) AS has_image, source_url, created_at, updated_at"""
_FULL_COLS = """id, title, description, ingredients, steps, servings, prep_s, cook_s, total_s,
    source_url, site_name, author, notes, (image IS NOT NULL) AS has_image, created_at, updated_at"""


def _json(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return []
    return v if v is not None else []


def _summary(r: Any) -> dict[str, Any]:
    m = dict(r._mapping)
    m["has_image"] = bool(m.get("has_image"))
    m["ingredient_count"] = int(m.get("ingredient_count") or 0)
    m["step_count"] = int(m.get("step_count") or 0)
    return m


def _full(r: Any) -> dict[str, Any]:
    m = dict(r._mapping)
    m["ingredients"] = [str(x) for x in _json(m.get("ingredients")) if isinstance(x, str)]
    m["steps"] = [{"text": str(x.get("text") or ""), "section": x.get("section")}
                  for x in _json(m.get("steps")) if isinstance(x, dict)]
    m["has_image"] = bool(m.get("has_image"))
    return m


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


async def list_recipes(s: AsyncSession, *, q: str | None = None, limit: int = 100,
                       offset: int = 0) -> tuple[list[dict[str, Any]], int]:
    """Recipes, newest change first, with the total; ``q`` searches the
    title, the ingredients and the site's name."""
    where, params = "", {"limit": max(1, min(int(limit), 200)), "offset": max(0, int(offset))}
    q = (q or "").strip()[:100]
    if q:
        where = ("WHERE title ILIKE :q OR ingredients::text ILIKE :q OR COALESCE(site_name, '') ILIKE :q"
                 " OR description ILIKE :q")
        params["q"] = _like(q)
    rows = (await s.execute(text(
        f"SELECT {_SUMMARY_COLS} FROM recipes {where} ORDER BY updated_at DESC, id DESC "
        "LIMIT :limit OFFSET :offset"), params)).all()
    total = (await s.execute(text(f"SELECT COUNT(*) FROM recipes {where}"),
                             {k: v for k, v in params.items() if k == "q"})).scalar_one()
    return [_summary(r) for r in rows], int(total)


async def get_recipe(s: AsyncSession, recipe_id: int) -> dict[str, Any] | None:
    r = (await s.execute(text(f"SELECT {_FULL_COLS} FROM recipes WHERE id = :id"), {"id": recipe_id})).first()
    return _full(r) if r is not None else None


async def find_by_source(s: AsyncSession, url: str) -> dict[str, Any] | None:
    r = (await s.execute(text(
        f"SELECT {_FULL_COLS} FROM recipes WHERE source_url = :u ORDER BY id LIMIT 1"), {"u": url})).first()
    return _full(r) if r is not None else None


async def count(s: AsyncSession) -> int:
    return int((await s.execute(text("SELECT COUNT(*) FROM recipes"))).scalar_one())


async def create_recipe(s: AsyncSession, fields: dict[str, Any], *, image: bytes | None = None,
                        image_type: str | None = None) -> dict[str, Any]:
    """Save a new recipe (``fields`` is checked here); its full row."""
    f = clean_fields(fields)
    if await count(s) >= MAX_RECIPES:
        raise RecipeError("too_many_recipes", f"The house keeps at most {MAX_RECIPES} recipes. Delete one first.")
    if image is not None and (len(image) > IMAGE_MAX_BYTES or sniff_image(image) != image_type):
        image, image_type = None, None
    row = (await s.execute(text(
        """
        INSERT INTO recipes (title, name_key, description, ingredients, steps, servings, prep_s, cook_s,
                             total_s, source_url, site_name, author, notes, image, image_type)
        VALUES (:title, :key, :description, CAST(:ingredients AS JSONB), CAST(:steps AS JSONB), :servings,
                :prep_s, :cook_s, :total_s, :source_url, :site_name, :author, :notes, :image, :image_type)
        RETURNING id
        """), {
            "title": f["title"], "key": name_key(f["title"]), "description": f.get("description") or "",
            "ingredients": json.dumps(f.get("ingredients") or []), "steps": json.dumps(f.get("steps") or []),
            "servings": f.get("servings"), "prep_s": f.get("prep_s"), "cook_s": f.get("cook_s"),
            "total_s": f.get("total_s"), "source_url": f.get("source_url"), "site_name": f.get("site_name"),
            "author": f.get("author"), "notes": f.get("notes") or "", "image": image, "image_type": image_type,
        })).first()
    got = await get_recipe(s, int(row[0]))
    assert got is not None
    return got


async def update_recipe(s: AsyncSession, recipe_id: int, fields: dict[str, Any]) -> dict[str, Any] | None:
    """Change the fields given; None when there is no such recipe."""
    f = clean_fields(fields, partial=True)
    current = await get_recipe(s, recipe_id)
    if current is None:
        return None
    merged = {**current, **f}
    if not merged.get("ingredients") and not merged.get("steps"):
        raise RecipeError("recipe_empty", "A recipe needs at least one ingredient or step.")
    if not f:
        return current
    sets, params = [], {"id": recipe_id}
    for k, v in f.items():
        if k in ("ingredients", "steps"):
            sets.append(f"{k} = CAST(:{k} AS JSONB)")
            params[k] = json.dumps(v)
        else:
            sets.append(f"{k} = :{k}")
            params[k] = v
    if "title" in f:
        sets.append("name_key = :key")
        params["key"] = name_key(f["title"])
    if "source_url" in f and f["source_url"] is None:
        # No link, no site name. If site_name is already being set, null its value
        # instead of adding a second assignment (Postgres refuses those: PATCH 500).
        if "site_name" in f:
            params["site_name"] = None
        else:
            sets.append("site_name = NULL")
    sets.append("updated_at = now()")
    await s.execute(text(f"UPDATE recipes SET {', '.join(sets)} WHERE id = :id"), params)
    return await get_recipe(s, recipe_id)


async def delete_recipe(s: AsyncSession, recipe_id: int) -> bool:
    res = await s.execute(text("DELETE FROM recipes WHERE id = :id"), {"id": recipe_id})
    return bool(res.rowcount)


async def remove_image(s: AsyncSession, recipe_id: int) -> bool:
    res = await s.execute(text(
        "UPDATE recipes SET image = NULL, image_type = NULL, updated_at = now() WHERE id = :id"),
        {"id": recipe_id})
    return bool(res.rowcount)


async def image_of(s: AsyncSession, recipe_id: int) -> tuple[bytes, str] | None:
    r = (await s.execute(text("SELECT image, image_type FROM recipes WHERE id = :id AND image IS NOT NULL"),
                         {"id": recipe_id})).first()
    if r is None or r[1] not in IMAGE_TYPES:
        return None
    return bytes(r[0]), str(r[1])


async def find_by_name(s: AsyncSession, spoken: str) -> list[dict[str, Any]]:
    """The recipes "let's cook ``spoken``" means, best first: an exact name;
    else titles holding every word said; else close spellings. Empty when
    nothing fits (the caller never guesses beyond that)."""
    words = spoken_key(spoken)
    key = words.replace(" ", "")
    if not key:
        return []
    rows = (await s.execute(text("SELECT id, title, name_key FROM recipes ORDER BY updated_at DESC, id DESC "
                                 "LIMIT :n"), {"n": MAX_RECIPES})).all()
    exact = [r for r in rows if r[2] == key]
    if not exact:
        parts = words.split()
        exact = [r for r in rows if all(p in spoken_key(r[1]).split() for p in parts)]
    if not exact:
        keys = {r[2]: r for r in rows}
        close = difflib.get_close_matches(key, list(keys), n=3, cutoff=0.8)
        exact = [keys[k] for k in close]
    out = []
    for r in exact[:5]:
        got = await get_recipe(s, int(r[0]))
        if got is not None:
            out.append(got)
    return out


__all__ = [
    "IMAGE_MAX_BYTES", "IMAGE_TYPES", "MAX_RECIPES", "RecipeError", "clean_fields", "count",
    "create_recipe", "delete_recipe", "find_by_name", "find_by_source", "get_recipe", "image_of",
    "list_recipes", "name_key", "remove_image", "sniff_image", "spoken_key", "update_recipe",
]
