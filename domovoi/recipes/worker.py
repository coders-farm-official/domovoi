"""Reading a fetched recipe page in a process of its own, killed when it runs over.

The page is untrusted input, and Python's HTML parser (the microdata
fallback) can be made slow by it (``"<p>" + "<a" * n`` is quadratic: the
lookup's W1 review). A thread can't be stopped, so the work
(:func:`domovoi.recipes.parse.recipe_from_html`) runs the way a page lookup
does (``domovoi/page_worker.py``): a short-lived ``python -I`` child with
only the standard library and :mod:`domovoi.recipes.parse`, at most
:data:`MAX_BYTES` of the page on its stdin, killed after
:data:`TIMEOUT_SEC`, at most :data:`WORKERS` at a time, its memory capped
and its priority lowered.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

#: Bytes of a page the parser is given (the fetch reads up to this much).
MAX_BYTES = 3 * 1024 * 1024
#: The longest one page's parse may take; the child is then killed.
TIMEOUT_SEC = 8.0
WORKERS = 2
CHILD_MEMORY_BYTES = 512 * 1024 * 1024
_REPO = str(Path(__file__).resolve().parents[2])
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="recipe-parse")


class ParseTooSlow(TimeoutError):
    """The page's parse ran past :data:`TIMEOUT_SEC` (the child was killed)."""


def parse_page(content: bytes, charset: str, url: str) -> dict[str, Any] | None:
    """The recipe on a page as a dict (:meth:`Recipe.to_dict`), or None. Pure."""
    from domovoi.recipes import parse

    content = content[:MAX_BYTES]
    try:
        page = content.decode(charset or "utf-8", "replace")
    except LookupError:
        page = content.decode("utf-8", "replace")
    recipe = parse.recipe_from_html(page, url or None)
    return recipe.to_dict() if recipe is not None else None


def _limit_self() -> None:
    if sys.platform == "win32":
        return
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (CHILD_MEMORY_BYTES, CHILD_MEMORY_BYTES))
    except Exception:  # noqa: BLE001 — best effort
        pass
    try:
        os.nice(10)
    except Exception:  # noqa: BLE001
        pass


def _child() -> None:
    _limit_self()
    charset, url = sys.argv[1], sys.argv[2]
    content = sys.stdin.buffer.read(MAX_BYTES)
    sys.stdout.write(json.dumps({"recipe": parse_page(content, charset, url)}))
    sys.stdout.flush()


_CHILD_CODE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "from domovoi.recipes.worker import _child; _child()"
)

#: The last child started (the tests read it to show it was killed).
LAST_CHILD: list[subprocess.Popen | None] = [None]


def run_child(content: bytes, charset: str, url: str, timeout: float = TIMEOUT_SEC) -> dict[str, Any] | None:
    """Blocking: the child's answer, or :class:`ParseTooSlow` once it was killed."""
    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", _CHILD_CODE, _REPO, charset or "utf-8", url or ""],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=flags, close_fds=True,
    )
    LAST_CHILD[0] = proc
    try:
        out, _ = proc.communicate(content[:MAX_BYTES], timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise ParseTooSlow(f"recipe parse ran past {timeout:g} s")
    if proc.returncode != 0:
        return None
    try:
        d = json.loads(out.decode("utf-8"))
    except ValueError:
        return None
    r = d.get("recipe") if isinstance(d, dict) else None
    return r if isinstance(r, dict) else None


async def parse_in_child(content: bytes, charset: str, url: str) -> dict[str, Any] | None:
    """:func:`parse_page` in a child process; raises :class:`ParseTooSlow`."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_POOL, run_child, content, charset, url)


__all__ = ["MAX_BYTES", "ParseTooSlow", "TIMEOUT_SEC", "parse_in_child", "parse_page", "run_child"]
