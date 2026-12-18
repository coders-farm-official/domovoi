"""Add a recipe from a link: the house fetches the page, only when asked.

:func:`read_recipe_page` is the one outbound fetch of cooking mode. It
runs only when someone presses "Add from a link" on the Recipes page (or
an app sends the same request), never on a schedule, and goes through the
house's outbound gates:

* the internet answer (``domovoi/egress.py``): under "No internet" the
  page is never asked for, and the caller says so;
* the outbound-URL gate (``domovoi/net_safety.py``): ``http(s)`` only, no
  name or password in the address, every address the name resolves to
  must be public (never this network or the house itself), each redirect
  checked the same way (at most five), the connection made to the address
  that was checked, and at most :data:`PAGE_MAX_BYTES` read;
* no cookies kept, no JavaScript run, nothing else on the page fetched
  except the recipe's own picture (below).

The page is parsed in a child process (:mod:`domovoi.recipes.worker`)
that is killed if it runs over. The picture the recipe names is fetched
through the same gates, at most :data:`~domovoi.recipes.store.IMAGE_MAX_BYTES`,
and kept only when its first bytes are a JPEG, PNG, WebP or GIF; any
failure just leaves the recipe without one.

A page with no recipe data is :class:`RecipeImportError` ``no_recipe``:
"I couldn't find a recipe on that page." Nothing is made up.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urlsplit

from domovoi import egress, net_safety
from domovoi.recipes import parse as P
from domovoi.recipes import store, worker

log = logging.getLogger(__name__)

PAGE_MAX_BYTES = worker.MAX_BYTES
#: Per read; a whole fetch stops at four times this (net_safety.FETCH_DEADLINE_TIMEOUTS).
FETCH_TIMEOUT_SEC = 10.0
IMAGE_TIMEOUT_SEC = 5.0
_HTML_TYPES = ("text/html", "application/xhtml+xml")
#: Tests swap in an ``httpx.MockTransport``; None is the real network.
TRANSPORT: Any = None

NO_RECIPE_TEXT = "I couldn't find a recipe on that page."


class RecipeImportError(Exception):
    """A link the house couldn't make a recipe from; ``code`` is
    machine-readable, ``message`` a sentence for the person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def check_link(url: str) -> str:
    """``url`` trimmed, or :class:`RecipeImportError` ``bad_link``."""
    u = str(url or "").strip()
    try:
        parts = urlsplit(u)
    except ValueError:
        parts = None
    if (not u or len(u) > P.URL_MAX or parts is None or parts.scheme.lower() not in ("http", "https")
            or not parts.hostname or any(ord(c) < 33 for c in u)):
        raise RecipeImportError("recipe_link_bad", "That isn't a web address. Paste a link that starts with https://.")
    if parts.username or parts.password:
        raise RecipeImportError("recipe_link_bad", "That link has a name or password in it, so Domovoi won't open it.")
    return u


def _user_agent() -> str:
    try:
        from domovoi.lookup_web import user_agent

        return user_agent()
    except Exception:  # noqa: BLE001 — a plain one
        return "Domovoi-User"


def _client(timeout: float) -> Any:
    import httpx

    kwargs: dict[str, Any] = {"timeout": timeout}
    if TRANSPORT is not None:
        kwargs["transport"] = TRANSPORT
    return httpx.AsyncClient(**kwargs)


async def _get(url: str, max_bytes: int, accept: str, timeout: float = FETCH_TIMEOUT_SEC) -> net_safety.FetchResult:
    headers = {"User-Agent": _user_agent(), "Accept": accept}
    async with _client(timeout) as client:
        return await net_safety.fetch_bytes(url, max_bytes=max_bytes, timeout=timeout,
                                            headers=headers, client=client)


async def read_recipe_page(url: str) -> P.Recipe:
    """The recipe at ``url``; :class:`RecipeImportError` otherwise (and
    :class:`egress.InternetTurnedOff` under "No internet")."""
    import httpx

    u = check_link(url)
    egress.require_destination(u)
    try:
        res = await _get(u, PAGE_MAX_BYTES, "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5")
    except egress.InternetTurnedOff:
        raise
    except net_safety.ResponseTooLarge:
        raise RecipeImportError("recipe_page_too_large", "That page is too large for Domovoi to read.") from None
    except net_safety.UnsafeOutboundURL:
        raise RecipeImportError("recipe_link_not_public", "That address isn't a public web page Domovoi may open.") from None
    except (net_safety.OutboundFetchError, httpx.HTTPError):
        raise RecipeImportError("recipe_page_unreachable", "That page couldn't be reached. Check the link and try again.") \
            from None
    if res.status_code >= 400:
        raise RecipeImportError("recipe_page_error", f"That site answered with an error ({res.status_code}).")
    ctype = (res.content_type or "").split(";")[0].strip().lower()
    if ctype and ctype not in _HTML_TYPES:
        raise RecipeImportError("no_recipe", NO_RECIPE_TEXT)
    m = re.search(r"charset=([A-Za-z0-9._-]{1,40})", res.content_type or "")
    charset = m.group(1) if m else "utf-8"
    try:
        found = await worker.parse_in_child(res.content, charset, str(res.url or u))
    except worker.ParseTooSlow:
        raise RecipeImportError("recipe_page_too_slow", "That page took too long to read, so Domovoi stopped.") from None
    if not found:
        raise RecipeImportError("no_recipe", NO_RECIPE_TEXT)
    recipe = P.Recipe.from_dict(found)
    # Attribution is the link the person gave (the page they chose), even
    # after a redirect; the site's name comes from the page.
    recipe.source_url = u
    if not recipe.site_name:
        recipe.site_name = P.site_of(u)
    return recipe


async def fetch_image(url: str | None) -> tuple[bytes, str] | None:
    """The recipe's picture as (bytes, type), or None for any failure: no
    link, the internet off, an unsafe address, too large, not an image."""
    if not url:
        return None
    try:
        u = check_link(url)
        if egress.check_destination(u) is not None:
            return None
        res = await _get(u, store.IMAGE_MAX_BYTES, "image/webp,image/png,image/jpeg,image/gif;q=0.9",
                         timeout=IMAGE_TIMEOUT_SEC)
    except Exception as e:  # noqa: BLE001 — a recipe without its picture is still a recipe
        log.info("recipes: picture not fetched (%s)", type(e).__name__)
        return None
    if res.status_code != 200 or not res.content:
        return None
    kind = store.sniff_image(res.content)
    if kind is None:
        return None
    return res.content, kind


async def import_from_link(url: str, *, with_image: bool = True) -> tuple[dict[str, Any], str]:
    """Fetch, parse and save the recipe at ``url``: (its row, "added") or,
    when that link is already saved, (that row, "already"). No database
    connection is held while the page is fetched."""
    from domovoi.db.session import session_scope

    u = check_link(url)
    async with session_scope() as s:
        existing = await store.find_by_source(s, u)
    if existing is not None:
        return existing, "already"
    recipe = await read_recipe_page(u)
    image = await fetch_image(recipe.image_url) if with_image else None
    fields = recipe.to_dict()
    fields.pop("image_url", None)
    try:
        async with session_scope() as s:
            row = await store.create_recipe(s, fields, image=image[0] if image else None,
                                            image_type=image[1] if image else None)
    except store.RecipeError as e:
        if e.code in ("recipe_empty", "recipe_invalid", "recipe_too_long"):
            raise RecipeImportError("no_recipe", NO_RECIPE_TEXT) from None
        raise
    return row, "added"


__all__ = ["NO_RECIPE_TEXT", "PAGE_MAX_BYTES", "RecipeImportError", "check_link", "fetch_image",
           "import_from_link", "read_recipe_page"]
