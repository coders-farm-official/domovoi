"""Do the two voice models fit on the graphics card together?

A turn that needs both (the tool router, then the Q&A model) reloads one of
them every time when the card holds only one: each load pushes the other
out. Ollama says nothing about that, so this watches what ``/api/ps`` lists
(every check the voice client makes already reads it) beside which voice
model Domovoi used last, and notices the pattern:

    a voice model used moments ago, well inside the time it was asked to
    stay loaded, is gone, and the other one is there instead, on the card.

:data:`NEEDED` of those within :data:`MEMORY_SEC`, with the two never seen
loaded together in between, is :func:`thrashing`. Only a graphics card
counts (``size_vram`` above 0): a processor-only host is never judged. Kept
in memory only; nothing is stored, nothing is guessed from system memory.

What follows from it: "Answers at once" goes to 1 where it is Automatic
and Domovoi runs Ollama (domovoi/model_slots.py, safe: the same models,
smaller windows), and otherwise, or if that is not enough, the house check
tells an admin what can be tapped (:func:`advice`). Nothing here switches a
model or downloads one.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from typing import Any

from domovoi import llm_endpoint
from domovoi.config import settings

log = logging.getLogger(__name__)

#: A model gone this soon after its last use was pushed out, not timed out.
RECENT_SEC = 90.0
#: ... and never later than this before its keep-alive would have ended.
KEEP_MARGIN_SEC = 15.0
#: This many, with the two never seen together, is the pattern.
NEEDED = 3
MEMORY_SEC = 6 * 3600.0
#: If both, as last seen, plus this much fit on the card, something else is
#: keeping them apart (an Ollama told to hold one model): say nothing.
FIT_MARGIN_MIB = 4096
#: Room left on the card for the desktop and the rest beside the models.
OFFER_RESERVE_MIB = 1024
#: The smaller tool model's working memory beside its weights (one window).
SMALL_WINDOW_MIB = 1200


class _State:
    def __init__(self) -> None:
        self.models: tuple[Any, ...] = ("", "")  # tool, qa, their windows
        self.used: dict[str, tuple[float, float, int]] = {}  # key -> (when, window, nth)
        self.uses = 0
        self.on_card: dict[str, int] = {}                 # key -> MiB on the card
        self.counted: dict[str, int] = {}
        self.events: deque[float] = deque(maxlen=20)
        self.logged = False


_STATE = _State()


def reset() -> None:
    """Forget everything (the models changed, or a test)."""
    global _STATE
    _STATE = _State()


def restarted() -> None:
    """Ollama was restarted: what was loaded or used before says nothing."""
    _STATE.used.clear()
    _STATE.counted.clear()
    _STATE.events.clear()
    _STATE.logged = False


def _keys() -> tuple[str, str] | None:
    """(tool, qa) as Ollama names them, or None when there is nothing to
    watch: one model for both, or another server answers."""
    from domovoi.clients.ollama import _model_key

    if llm_endpoint.active():
        return None
    tool, qa = _model_key(settings.ollama_tool_model), _model_key(settings.ollama_model)
    if not tool or not qa or tool == qa:
        return None
    watched = (tool, qa, settings.ollama_tool_num_ctx, settings.ollama_num_ctx)
    if _STATE.models != watched:
        reset()
        _STATE.models = watched
    return tool, qa


def note_used(model: Any) -> None:
    """A call to ``model`` was just made: it is loaded now."""
    from domovoi import smart_memory
    from domovoi.clients.ollama import _model_key

    keys = _keys()
    key = _model_key(str(model or ""))
    if keys is None or key not in keys:
        return
    window = RECENT_SEC
    keep = smart_memory.duration_seconds(smart_memory.keep_alive_for_model(model))
    if keep is not None:
        window = min(window, keep - KEEP_MARGIN_SEC)
    if window <= 0:
        _STATE.used.pop(key, None)
        return
    _STATE.uses += 1
    _STATE.used[key] = (time.monotonic(), window, _STATE.uses)


def observe(ps_rows: Any) -> None:
    """One ``/api/ps`` answer (never pass "couldn't ask")."""
    from domovoi import smart_memory
    from domovoi.clients.ollama import _model_key

    keys = _keys()
    if keys is None:
        return
    present: dict[str, int] = {}
    for row in ps_rows or []:
        if not isinstance(row, dict):
            continue
        key = _model_key(str(row.get("name") or row.get("model") or ""))
        if key not in keys:
            return  # another model is loaded: it may be what pushed one out
        vram = row.get("size_vram")
        present[key] = int(vram) >> 20 if isinstance(vram, int) and vram > 0 else 0
    for key, mib in present.items():
        if mib:
            _STATE.on_card[key] = mib
    if len(present) == 2:
        _STATE.events.clear()
        _STATE.logged = False
        return
    if len(present) != 1 or smart_memory.borrowed():  # training wants the card
        return
    (there, mib), = present.items()
    gone = keys[1] if there == keys[0] else keys[0]
    used = _STATE.used.get(gone)
    if not mib or not _STATE.on_card.get(gone) or used is None:
        return
    when, window, nth = used
    now = time.monotonic()
    if now - when > window or _STATE.counted.get(gone) == nth:
        return
    _STATE.counted[gone] = nth
    _STATE.events.append(now)
    if thrashing() and not _STATE.logged:
        _STATE.logged = True
        log.info(
            "the graphics card isn't holding both voice models at once: %s and %s "
            "keep replacing each other, so answers that need both start slowly", *keys,
        )
        from domovoi import model_slots

        model_slots.HEADROOM.recheck()


def thrashing() -> bool:
    if _keys() is None:
        return False
    cutoff = time.monotonic() - MEMORY_SEC
    return sum(1 for at in _STATE.events if at >= cutoff) >= NEEDED


async def gpu_total_mib() -> int | None:
    """All the NVIDIA cards' memory, None when it can't be read, or when
    Ollama runs on another machine (its cards aren't these)."""
    from domovoi import model_slots

    if not model_slots.ollama_is_local():
        return None
    try:
        from domovoi.handlers.homelab import _query_gpus

        gpus = await _query_gpus()
        return sum(g.mem_total_mb for g in gpus) or None if gpus else None
    except Exception:  # noqa: BLE001 - no card, or no nvidia-smi
        return None


async def confirmed() -> bool:
    """:func:`thrashing`, unless the card plainly has room for both."""
    if not thrashing():
        return False
    total = await gpu_total_mib()
    sizes = [_STATE.on_card.get(k) for k in _STATE.models[:2]]
    return not (total and all(sizes) and sum(sizes) + FIT_MARGIN_MIB <= total)


async def _smaller_router() -> dict[str, Any] | None:
    """The smaller tool model, when switching to it can help: it is smaller
    than the one in use, it would fit beside the Q&A model, and it is here
    or may be downloaded."""
    from domovoi import smart_memory
    from domovoi.clients.ollama import _model_key, tags_or_none

    small = await smart_memory.smaller_model()
    gb = small.get("download_gb")
    if small["in_use"] or small["installed"] is None or not gb:
        return None
    if not small["installed"] and small["internet_off"]:
        return None
    tags = await tags_or_none(settings.ollama_url, 3.0)
    sizes = {_model_key(str(t.get("name") or t.get("model") or "")): t.get("size")
             for t in tags or [] if isinstance(t, dict)}
    current = sizes.get(_model_key(settings.ollama_tool_model))
    if not isinstance(current, int) or current <= gb * 1.2e9:
        return None
    total = await gpu_total_mib()
    qa = _STATE.on_card.get(_STATE.models[1])
    if total and qa and gb * 1e9 / 2 ** 20 + SMALL_WINDOW_MIB + qa + OFFER_RESERVE_MIB > total:
        return None
    return {"action": "small_model", "model": small["model"], "installed": bool(small["installed"]),
            "download_gb": gb}


async def advice() -> dict[str, Any] | None:
    """What to say and offer while the models don't fit; None when they do,
    or when there is nothing anyone can do about it from Domovoi.

    ``action``: ``switching`` (Domovoi is lowering "Answers at once" itself),
    ``one_at_a_time`` (it was set higher by hand) or ``small_model``."""
    from domovoi import ai_features

    if ai_features.turned_off() or not await confirmed():
        return None
    from domovoi import model_slots

    head = model_slots.HEADROOM
    mode = model_slots.mode()
    if head.managed and (head.server_slots or 1) > 1:
        if mode in ("2", "3"):
            return {"action": "one_at_a_time"}
        if mode == "auto" and not head.error:
            return {"action": "switching"}
    return await _smaller_router()
