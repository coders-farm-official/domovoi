"""The dashboard's way into the core's model queue (domovoi/model_slots.py).

The house's Ollama is shared by both processes, and the core owns the one
queue that puts voice first. Before the web asks Ollama for anything that
makes it generate (a chat reply, its router hop, a picture's reading, a
draft, a title, a document part), it asks the core for a slot:
``POST /v1/model-slots/hold?priority=typed|background`` with the secret
the core writes for this process under ``~/.domovoi`` (``X-Model-Slots``;
the household's device token isn't accepted there), a response that
stays open. The core answers ``granted`` when the slot is the web's, then a
blank line every few seconds; the web keeps the response open for as long
as its own request to Ollama runs, and closing it gives the slot back (so
a web process that dies can't keep one).

Local-first: a core that can't be asked (down, restarting, an older core
without the route) lets the request through at once, and one that hasn't
granted a slot within :data:`WAIT_MAX_SEC` does too, so a chat never stops
for an outage. Untagged requests in this process are ``typed``
(:func:`install`); titles and document jobs say ``background``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, AsyncIterator

import httpx

from domovoi import model_slots
from web.backend.domovoi_client import domovoi_url

log = logging.getLogger(__name__)

HOLD_PATH = "/v1/model-slots/hold"
#: How long a request waits for the core's slot before it goes ahead anyway.
WAIT_MAX_SEC = 120.0
CONNECT_SEC = 2.0


def _secret_headers() -> dict[str, str]:
    """The secret the core wrote for this process (``~/.domovoi``, 0600),
    read on every hold so a core restart's new one is picked up at once.
    None there yet: no header, and the core's 401 lets the request go
    ahead without a slot."""
    secret = model_slots.read_secret_file()
    return {model_slots.SECRET_HEADER: secret} if secret else {}


async def _granted(resp: httpx.Response) -> bool:
    async for line in resp.aiter_lines():
        if line.strip() == "granted":
            return True
    return False


@contextlib.asynccontextmanager
async def hold(priority: str, label: str = "") -> AsyncIterator[None]:
    """Hold one of the core's model slots for the block (or go ahead
    without one when the core can't be asked)."""
    client = httpx.AsyncClient(timeout=httpx.Timeout(connect=CONNECT_SEC, read=None, write=5.0, pool=CONNECT_SEC))
    resp: httpx.Response | None = None
    resp_held = False
    try:
        try:
            req = client.build_request(
                "POST", f"{domovoi_url().rstrip('/')}{HOLD_PATH}",
                params={"priority": priority, "label": (label or "")[:60]},
                headers=_secret_headers(),
            )
            resp = await client.send(req, stream=True)
            if resp.status_code != 200:
                log.debug("model slots: the core answered %s; going ahead", resp.status_code)
            elif not await asyncio.wait_for(_granted(resp), timeout=WAIT_MAX_SEC):
                log.debug("model slots: the core closed the hold; going ahead")
            else:
                resp_held = True
        except asyncio.TimeoutError:
            log.warning("model slots: no slot from the core after %.0f s; going ahead", WAIT_MAX_SEC)
        except Exception as e:  # noqa: BLE001 — the core is down: go ahead
            log.debug("model slots: the core couldn't be asked (%s); going ahead", type(e).__name__)
        if not resp_held and resp is not None:
            # Not ours: closed now, so the core drops the waiter instead
            # of granting a slot nobody would give back.
            with contextlib.suppress(Exception):
                await resp.aclose()
            resp = None
        yield
    finally:
        if resp is not None:
            with contextlib.suppress(Exception):
                await resp.aclose()
        with contextlib.suppress(Exception):
            await client.aclose()


def _gate(priority: str, label: str) -> Any:
    return hold(priority, label)


def install() -> None:
    """The web's boot: its model requests ask the core first, as ``typed``
    unless tagged."""
    model_slots.set_default_priority(model_slots.TYPED)
    model_slots.set_remote_gate(_gate)


def uninstall() -> None:
    model_slots.set_remote_gate(None)
    model_slots.set_default_priority(model_slots.BACKGROUND)
