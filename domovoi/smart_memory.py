"""Memory use: Smart (1.6.0). How long the voice models stay loaded.

Testers saw Domovoi "eat RAM": the two voice models (the tool router,
``ollama_tool_model``, and the Q&A model, ``ollama_model``) were kept loaded
for 24 hours after every call. The WSL ceiling is not a reservation and the
file cache is trimmed already (scripts/linux/cache-trim.py), so what stays
held at rest is the models. This module decides, per call, the ``keep_alive``
every request to a voice model carries; Ollama's own timer does the
unloading. Nothing here unloads a model itself.

One setting, ``memory_use`` (Settings -> System -> Health, admins only):

* ``smart`` (the default). On a host whose router runs on the processor
  (no graphics card: Ollama's ``/api/ps`` reports no ``size_vram`` for it),
  the tool router stays loaded all the time (the Always ready value): a
  cold router costs about a minute of prompt reading there, which no
  preload hides (owner, 2026-12-04). The Q&A model, and the router on a
  host with a graphics card, follow the talking hours.
  Inside the household's talking hours (below):
  until the end of the current block of talking hours plus the quiet spell
  (:data:`QUIET_SPELL_MIN`). Outside them: the quiet spell after a voice or
  typed turn in the daytime, :data:`SHORT_MIN` overnight (the house's quiet
  hours, ``quiet_hours_start``/``_end``) and for background work (a memory
  pass, a chat title, a plugin's story), so a 3 a.m. job doesn't hold the
  models. While wake-word training runs, :data:`SHORT_MIN` too, so the
  models make room for it (:func:`borrowing`).
* ``always_ready``: ``ollama_keep_alive`` (24 h by default), or the tool
  model's own ``ollama_tool_keep_alive``: the behaviour before 1.6.0.
* ``lowest``: :data:`LOWEST_MIN` after every call (the router too), no
  warm-up ahead of time. Settings offers the smaller tool model (it asks
  first, with its size, before any download) and, on the Windows install,
  a :data:`LOWEST_CEILING_GB` GB ceiling from the next start.

``ollama_keep_alive`` also caps Smart and Lowest memory: neither asks for
longer than it (a Mac's outside Ollama writes 30m there on the floor tier).
A blank ``ollama_keep_alive`` caps nothing (Always ready then sends none).

Talking hours: an hour of the week (Monday 7-8 is one of 168) is a talking
hour when people talked to Domovoi by voice in it in at least
:data:`MIN_WEEKS` of the last :data:`WEEKS` weeks (``conversation_log``
rows with ``utterance_trigger``, on the house clock, domovoi/household_time.py).
A block starts :data:`LEAD_MIN` early, so the models are warm before people
talk. Under :data:`MIN_HISTORY_DAYS` days of history the default hours are
the ones outside the house's quiet hours (07:00 to 22:00). Nothing is
stored: the hours are counted from voice history about once an hour, kept
in memory only, and forgotten with it (``core.voice_history_deleted``, the
daily trim). They say when people are home, so only an admin sees them
(``GET /v1/admin/memory-use``); never plugins, phones or other houses.

The wake-word preload (:func:`preload`): when a room's wake word fires and
the models are not loaded, they start loading at once, the router first,
in parallel with listening and speech recognition: the same warm-up as at
boot (the router's prompt and tools included, so reading the prompt is
warmed too). One per house: a second room's wake joins it.

After a big job (a library scan, photo and video understanding, a backup
or restore, an import, wake-word training) :func:`ring_cache_trim` asks the
root file-cache trim to run now instead of within two minutes: a doorbell
file the ``domovoi-cache-trim-now.path`` unit watches. The trim keeps its
own limit and skips (scripts/linux/cache-trim.py); a dedicated Linux box
ignores it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
import re
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Iterator

from domovoi import model_place
from domovoi import llm_endpoint
from domovoi.config import MEMORY_USE_CHOICES, normalize_memory_use, settings

log = logging.getLogger(__name__)

# ─── The numbers (provisional ones marked: easy to change) ──────────────────

#: After a voice or typed turn outside talking hours, in the daytime.
QUIET_SPELL_MIN = 20
#: The tool router's quiet spell outside talking hours on a host where it
#: runs on a graphics card. On a processor-only host it stays loaded
#: (owner, 2026-12-04: :func:`router_on_gpu`).
ROUTER_QUIET_SPELL_MIN = 20
#: What a processor-only host's router is kept for under Smart when the
#: Always ready value is blank: forever (until Ollama restarts or the
#: choice changes), never the Ollama server's own 5 minutes.
CPU_ROUTER_KEEP: int = -1
#: Overnight, background work outside talking hours, the wake preload, and
#: every call while wake-word training borrows the memory.
SHORT_MIN = 5
#: Lowest memory: room for a follow-up, then the models go.
LOWEST_MIN = 2
#: A block of talking hours starts this early (the models load first).
LEAD_MIN = 30
WEEKS = 4
MIN_WEEKS = 2
MIN_HISTORY_DAYS = 14
#: How often the talking hours are counted again.
REFRESH_SEC = 3600.0
#: A preload that finished this recently answers the next wake by itself.
PRELOAD_COOLDOWN_SEC = 20.0
#: The smaller tool model Lowest memory offers (scripts/linux/
#: provision-manifest.conf, the floor tier's tool model; a test keeps the
#: two the same). Downloaded only when an admin says yes to the offer that
#: names its size (owner, 2026-12-04), through the Models page's own
#: download (POST /api/models/pull); nothing here ever pulls it.
SMALL_TOOL_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
#: The Windows ceiling Lowest memory offers (owner, 2026-12-04), through
#: the This PC card's own request (domovoi/host_limits.py): DomovoiHost
#: writes it into domovoi-svc's .wslconfig, and it applies when Domovoi's
#: Linux system next starts.
LOWEST_CEILING_GB = 10

_HOURS_PER_WEEK = 168
_MIN_PER_WEEK = _HOURS_PER_WEEK * 60

# ─── The mode ────────────────────────────────────────────────────────────────

# The web process's settings copy goes stale when the core saves the
# setting, so it reads the live value from the core's snapshot instead
# (web/backend/main.py sets this reader).
_mode_reader: Callable[[], Any] | None = None


def set_mode_reader(reader: Callable[[], Any] | None) -> None:
    global _mode_reader
    _mode_reader = reader


def mode() -> str:
    """The household's choice, live: ``smart`` | ``always_ready`` | ``lowest``."""
    if _mode_reader is not None:
        try:
            live = _mode_reader()
        except Exception:  # noqa: BLE001 - fall back to this process's copy
            live = None
        if live in MEMORY_USE_CHOICES:
            return live
    return normalize_memory_use(getattr(settings, "memory_use", None))


# ─── Durations ───────────────────────────────────────────────────────────────

_GO_PART = re.compile(r"(\d+(?:\.\d+)?)(ns|us|µs|ms|s|m|h)")
_GO_UNIT = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def _normalize(value: Any) -> str | int | float | None:
    """A keep-alive setting as Ollama takes it (clients/ollama.py)."""
    from domovoi.clients.ollama import _normalize_keep_alive

    return _normalize_keep_alive(value if isinstance(value, str) or value is None else str(value))


def duration_seconds(value: Any) -> float | None:
    """Seconds for an Ollama keep-alive value; None for "forever" (any
    negative number), blank, or a value that can't be read (no cap)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if value < 0 else float(value)
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        n = float(text)
    except ValueError:
        pass
    else:
        return None if n < 0 else n
    if text.startswith("-"):
        return None
    pos, total = 0, 0.0
    for m in _GO_PART.finditer(text):
        if m.start() != pos:
            return None
        total += float(m.group(1)) * _GO_UNIT[m.group(2)]
        pos = m.end()
    return total if pos == len(text) and pos > 0 else None


def _minutes(n: float) -> str:
    return f"{max(1, int(math.ceil(n)))}m"


# ─── Talking hours ───────────────────────────────────────────────────────────


def hour_of_week(local: datetime) -> int:
    """0 = Monday 00:00-01:00 ... 167 = Sunday 23:00-24:00."""
    return local.weekday() * 24 + local.hour


def _clock(value: Any, default: str) -> int:
    from domovoi.quiet_hours import minutes, normalize_clock

    return minutes(normalize_clock(value) or default)


def overnight_window() -> tuple[int, int]:
    """The house's quiet hours as minutes of the day (start, end): the
    overnight window of the policy, whether announcements follow them or
    not."""
    return (_clock(getattr(settings, "quiet_hours_start", None), "22:00"),
            _clock(getattr(settings, "quiet_hours_end", None), "07:00"))


def _in_window(local: datetime, window: tuple[int, int]) -> bool:
    s, e = window
    t = local.hour * 60 + local.minute
    if s == e:
        return False
    return s <= t < e if s < e else (t >= s or t < e)


def default_hours(window: tuple[int, int] | None = None) -> frozenset[int]:
    """Under :data:`MIN_HISTORY_DAYS` of history: every hour of every day
    that starts outside the overnight window (07:00-22:00 by default)."""
    window = window or overnight_window()
    out = set()
    for h in range(24):
        probe = datetime(2026, 1, 5, h, 0)  # any Monday
        if not _in_window(probe, window):
            out.update(day * 24 + h for day in range(7))
    return frozenset(out)


def learn_hours(
    turns: Iterable[tuple[datetime, int]],
    *,
    now: datetime,
    first_turn: datetime | None,
) -> frozenset[int] | None:
    """The talking hours from voice turns: ``turns`` are (local wall-clock
    hour, count) pairs, ``now`` and ``first_turn`` local wall-clock times.
    None while there are fewer than :data:`MIN_HISTORY_DAYS` days of
    history (the caller then uses :func:`default_hours`)."""
    if first_turn is None or now - first_turn < timedelta(days=MIN_HISTORY_DAYS):
        return None
    weeks: dict[int, set[int]] = defaultdict(set)
    span = timedelta(weeks=WEEKS)
    for at, count in turns:
        if not count:
            continue
        age = now - at
        if age < timedelta(0) or age >= span:
            continue
        weeks[hour_of_week(at)].add(int(age.days // 7))
    return frozenset(b for b, ws in weeks.items() if len(ws) >= MIN_WEEKS)


class _Hours:
    learned: frozenset[int] | None = None
    history_days: float = 0.0
    refreshed_at: float = 0.0     # time.monotonic(); 0 = never / forgotten
    task: asyncio.Task | None = None
    # Bumped by every forget(): a count that started before it is thrown away.
    generation: int = 0
    # Only the core counts. The web process never hears the forget event,
    # so it uses the default hours (web/backend/main.py turns this off).
    counts: bool = True


_HOURS = _Hours()


def set_counts_hours(on: bool) -> None:
    """Whether this process counts the talking hours (the core) or uses the
    default ones (the web process: it never hears voice history deleted)."""
    _HOURS.counts = bool(on)
    if not on:
        _HOURS.learned, _HOURS.history_days = None, 0.0


def talking_hours() -> tuple[frozenset[int], bool]:
    """(hours, learned): the learned talking hours, or the default ones
    while still learning (``learned`` False), and always in a process that
    doesn't count them. Kicks off a recount in the background when the
    last one is over an hour old."""
    if not _HOURS.counts:
        return default_hours(), False
    _refresh_soon()
    if _HOURS.learned is None:
        return default_hours(), False
    return _HOURS.learned, True


_TURN_HOURS_SQL = (
    "SELECT date_trunc('hour', at) AS h, count(*) AS n FROM conversation_log "
    "WHERE utterance_trigger IS NOT NULL AND at >= :since GROUP BY 1"
)
_FIRST_TURN_SQL = "SELECT min(at) FROM conversation_log WHERE utterance_trigger IS NOT NULL"


async def refresh_hours() -> frozenset[int] | None:
    """Count the talking hours again from voice history (one GROUP BY on the
    indexed ``at`` column). Keeps the old answer when the database can't be
    read. Returns the learned hours (None: still learning)."""
    from sqlalchemy import text

    from domovoi import household_time
    from domovoi.db.session import session_scope

    if not _HOURS.counts:
        return None
    generation = _HOURS.generation
    utc_now = household_time.utc_now()
    try:
        async with session_scope() as s:
            rows = (await s.execute(text(_TURN_HOURS_SQL),
                                    {"since": utc_now - timedelta(weeks=WEEKS, hours=1)})).all()
            first = (await s.execute(text(_FIRST_TURN_SQL))).scalar()
    except Exception as e:  # noqa: BLE001 - the last answer (or the default) holds
        log.warning("smart memory: talking hours not counted: %s", type(e).__name__)
        _HOURS.refreshed_at = time.monotonic()
        return _HOURS.learned
    now = household_time.to_local(utc_now)
    turns = [(household_time.to_local(r[0]), int(r[1])) for r in rows if r[0] is not None]
    first_local = household_time.to_local(first) if first is not None else None
    if generation != _HOURS.generation:
        # Voice history was deleted while this count ran: its answer may
        # hold what was deleted. The next count starts afresh.
        return None
    _HOURS.learned = learn_hours(turns, now=now, first_turn=first_local)
    _HOURS.history_days = ((now - first_local).total_seconds() / 86400.0) if first_local else 0.0
    _HOURS.refreshed_at = time.monotonic()
    return _HOURS.learned


def _refresh_soon() -> None:
    if settings.use_stubs or not _HOURS.counts:
        return
    if _HOURS.refreshed_at and time.monotonic() - _HOURS.refreshed_at < REFRESH_SEC:
        return
    if _HOURS.task is not None and not _HOURS.task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _HOURS.task = loop.create_task(refresh_hours(), name="smart-memory-hours")


def forget() -> None:
    """Voice history was deleted: drop what was learned from it now (the
    default hours hold until the next count, which runs soon)."""
    _HOURS.generation += 1
    _HOURS.learned = None
    _HOURS.history_days = 0.0
    _HOURS.refreshed_at = 0.0
    task, _HOURS.task = _HOURS.task, None
    if task is not None and not task.done():
        task.cancel()
    _refresh_soon()


async def _on_history_deleted(_evt: Any) -> None:
    forget()


def subscribe_forgets() -> None:
    """Core boot: forget the hours whenever voice history is deleted."""
    from domovoi.events import EVENTS
    from domovoi.voice_history import FORGET_EVENT

    EVENTS.subscribe(FORGET_EVENT, _on_history_deleted, owner="core")


def set_hours_for_tests(learned: frozenset[int] | None, history_days: float = 0.0) -> None:
    _HOURS.learned = learned
    _HOURS.history_days = history_days
    _HOURS.refreshed_at = time.monotonic() if learned is not None else 0.0


def reset_for_tests() -> None:
    global _preload_task, _preload_done_at, _mode_reader, _last_ready
    _HOURS.learned, _HOURS.history_days, _HOURS.refreshed_at, _HOURS.task = None, 0.0, 0.0, None
    _HOURS.generation, _HOURS.counts = 0, True
    _preload_task, _preload_done_at, _mode_reader, _last_ready = None, 0.0, None, None
    _PLACEMENT.gpu = None
    _BORROW.count = 0
    RINGS.clear()
    _RING.last = 0.0


def ready_minutes_left(now: datetime, hours: frozenset[int], lead: int = LEAD_MIN) -> float | None:
    """Minutes from ``now`` to the end of the block of talking hours it is
    in, a block counting from ``lead`` minutes before its first hour. None
    when ``now`` is outside every block."""
    start = (hour_of_week(now) * 60 + now.minute + now.second / 60.0) % _MIN_PER_WEEK
    pos, limit = start, start + _MIN_PER_WEEK
    while pos < limit:
        hour = int(pos // 60)
        lead_from = hour * 60 + 60 - lead
        if pos < lead_from:
            covered, seg_end = (hour % _HOURS_PER_WEEK) in hours, lead_from
        else:
            covered = (hour % _HOURS_PER_WEEK) in hours or ((hour + 1) % _HOURS_PER_WEEK) in hours
            seg_end = hour * 60 + 60
        if not covered:
            return None if pos == start else pos - start
        pos = seg_end
    return float(_MIN_PER_WEEK)


# ─── Where the router runs (owner, 2026-12-04) ──────────────────────────────

class _Placement:
    gpu: bool | None = None       # None: not seen yet


_PLACEMENT = _Placement()


def note_placement(ps_rows: Any) -> bool | None:
    """Learn from an ``/api/ps`` answer whether the tool router runs on a
    graphics card: True when Ollama reports any of its weights in video
    memory (``size_vram`` above 0), False when it reports none. Rows without
    the router leave the last answer as it was. Returns the answer."""
    from domovoi.clients.ollama import _model_key

    want = _model_key(settings.ollama_tool_model)
    for row in ps_rows or []:
        if not isinstance(row, dict):
            continue
        if want not in (_model_key(str(row.get("name") or "")), _model_key(str(row.get("model") or ""))):
            continue
        vram = row.get("size_vram")
        if isinstance(vram, int) and not isinstance(vram, bool):
            _PLACEMENT.gpu = vram > 0
    return _PLACEMENT.gpu


def router_on_gpu() -> bool:
    """Whether the tool router runs on a graphics card: what Ollama last
    reported for it (:func:`note_placement`), else the wake-word trainer's
    hardware probe, else no (a processor-only host keeps its router
    loaded, which costs memory, never a slow answer). Never a setting."""
    if _PLACEMENT.gpu is not None:
        return _PLACEMENT.gpu
    try:
        from domovoi import wake_trainer_setup

        return bool(wake_trainer_setup.recorded_gpu())
    except Exception:  # noqa: BLE001 - no probe: processor-only
        return False


def set_placement_for_tests(gpu: bool | None) -> None:
    _PLACEMENT.gpu = gpu


# ─── The policy ──────────────────────────────────────────────────────────────

FOREGROUND = "foreground"
BACKGROUND = "background"
PRELOAD = "preload"

_kind_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("smart_memory_kind", default=None)


class _Borrow:
    count = 0


_BORROW = _Borrow()


@contextlib.contextmanager
def borrowing(what: str = "wake-word training") -> Iterator[None]:
    """While the block runs (wake-word training), the voice models get the
    short keep-alive so they make room; the preload still works."""
    _BORROW.count += 1
    try:
        yield
    finally:
        _BORROW.count = max(0, _BORROW.count - 1)


def borrowed() -> bool:
    return _BORROW.count > 0


async def borrow_begin(what: str = "wake-word training") -> None:
    """A training job was claimed: the voice models make room now (the
    loaded ones are re-armed with the short keep-alive, so Ollama frees them
    within minutes), not only at their next call."""
    _BORROW.count += 1
    log.info("smart memory: %s borrows the memory; the AI models make room", what)
    try:
        await rearm_loaded(what)
    except Exception as e:  # noqa: BLE001 - the next call sets it anyway
        log.info("smart memory: re-arm for %s failed: %s", what, type(e).__name__)


def borrow_end(what: str = "wake-word training") -> None:
    """The job ended: give the memory back (the file-cache trim) and load
    the models again when the choice wants them loaded now (a CPU host's
    router under Smart, talking hours, Always ready)."""
    _BORROW.count = max(0, _BORROW.count - 1)
    if _BORROW.count:
        return
    ring_cache_trim(what)
    from domovoi.llm_warmup import schedule_warm_up

    if warm_up_allowed():
        schedule_warm_up(f"{what} finished")


def policy(
    mode_: str,
    role: str,
    *,
    now: datetime,
    hours: frozenset[int],
    kind: str,
    always: str | int | float | None,
    overnight: tuple[int, int] = (22 * 60, 7 * 60),
    training: bool = False,
    gpu: bool = False,
) -> str | int | float | None:
    """The keep_alive for one call (pure: the tests' table). ``role`` is
    ``tool`` or ``qa``; ``kind`` is :data:`FOREGROUND` (a voice or typed
    turn), :data:`BACKGROUND` or :data:`PRELOAD`; ``always`` is the
    Always ready value (``ollama_keep_alive``, normalized), which also caps
    the others; ``gpu`` whether the router runs on a graphics card (in
    Smart a processor-only host keeps its router loaded: ``always``).
    While wake-word training borrows the memory, the short value wins over
    that too. None means send none."""
    if mode_ == "always_ready":
        return always
    if mode_ == "smart" and role == "tool" and not gpu and not training:
        return CPU_ROUTER_KEEP if always is None else always
    if mode_ == "lowest":
        value: float = LOWEST_MIN
    else:
        left = ready_minutes_left(now, hours)
        quiet = ROUTER_QUIET_SPELL_MIN if role == "tool" else QUIET_SPELL_MIN
        if training:
            value = SHORT_MIN
        elif left is not None:
            value = left + quiet
        elif kind in (BACKGROUND, PRELOAD) or _in_window(now, overnight):
            value = SHORT_MIN
        else:
            value = quiet
    cap = duration_seconds(always)
    if cap is not None and value * 60 > cap:
        return always
    return _minutes(value)


def _call_kind(priority: str | None = None) -> str:
    kind = _kind_var.get()
    if kind is not None:
        return kind
    from domovoi import model_slots

    p = model_slots.current_priority(priority)
    return BACKGROUND if p == model_slots.BACKGROUND else FOREGROUND


def _one_model_both_roles() -> bool:
    """True when the router and the Q&A model are the same Ollama model."""
    from domovoi.clients.ollama import _model_key

    qa = _model_key(settings.ollama_model or "")
    return bool(qa) and qa == _model_key(settings.ollama_tool_model or "")


def voice_role(model: Any) -> str | None:
    """``tool`` / ``qa`` when ``model`` is one of the house's voice models
    (as Ollama names them), else None. One model in both roles is ``tool``:
    Ollama keeps one timer per model and the last call sets it, so a Q&A
    call must not shorten the router's (a processor-only router stays
    loaded under Smart; Testing's MEM-7 saw a shared model drop to 5m)."""
    from domovoi.clients.ollama import _model_key

    key = _model_key(str(model or ""))
    if not key:
        return None
    if key == _model_key(settings.ollama_tool_model):
        return "tool"
    if key == _model_key(settings.ollama_model):
        return "qa"
    return None


def always_value(role: str) -> str | int | float | None:
    """The Always ready value for ``role`` from the live settings."""
    general = _normalize(settings.ollama_keep_alive)
    if role == "tool":
        tool = _normalize(settings.ollama_tool_keep_alive)
        if tool is not None:
            return tool
    return general


_LIVE: Any = object()


def keep_alive(
    role: str,
    *,
    always: Any = _LIVE,
    priority: str | None = None,
    kind: str | None = None,
    now: datetime | None = None,
) -> str | int | float | None:
    """The keep_alive a call to the ``role`` voice model sends now, in
    this process's mode. ``always`` defaults to the live settings' value.
    One model in both roles always gets the router's value (voice_role)."""
    from domovoi import household_time

    if role == "qa" and _one_model_both_roles():
        role = "tool"
    hours, _learned = talking_hours()
    return policy(
        mode(), role,
        now=now or household_time.now(),
        hours=hours,
        kind=kind or _call_kind(priority),
        always=always_value(role) if always is _LIVE else always,
        overnight=overnight_window(),
        training=borrowed(),
        gpu=router_on_gpu(),
    )


def plugin_keep_alive() -> str:
    """What ``core_config.ollama_keep_alive`` tells a plugin: a value that
    says nothing about the household's talking hours (they say when people
    are home). The Always ready value, or Lowest memory's fixed one; the
    SDK's HTTP layer then sets each call's real keep-alive as it is sent
    (sdk/http.py), out of the plugin's sight. "" means send none."""
    if mode() == "lowest":
        return _minutes(LOWEST_MIN)
    value = always_value("qa")
    return "" if value is None else str(value)


def keep_alive_for_model(model: Any, *, priority: str | None = None) -> str | int | float | None:
    """For a call outside the voice client (the text chat, a plugin): the
    policy value for a voice model, None for any other model (a vision
    model unloads on the Ollama server's own schedule)."""
    role = voice_role(model)
    if role is None:
        return None
    return keep_alive(role, priority=priority)


def warm_up_allowed(now: datetime | None = None) -> bool:
    """Whether loading the models ahead of time makes sense now: always in
    Always ready, and in Smart on a processor-only host (its router stays
    loaded; the Q&A model loaded beside it gets the short keep-alive outside
    talking hours), inside talking hours (or their lead) in Smart, never in
    Lowest memory."""
    m = mode()
    if m == "always_ready":
        return True
    if m == "lowest":
        return False
    if not router_on_gpu():
        return True
    from domovoi import household_time

    hours, _ = talking_hours()
    return ready_minutes_left(now or household_time.now(), hours) is not None


# ─── The wake-word preload ───────────────────────────────────────────────────

_preload_task: asyncio.Task | None = None
_preload_done_at = 0.0
PRELOADS: deque[str] = deque(maxlen=50)  # reasons, for the tests and the log


def preload(reason: str) -> asyncio.Task | None:
    """A room's wake word fired (or a capture started, or a phone's mic
    clip came in): start loading whichever voice model isn't loaded, in the
    background. One per house: a wake while one runs (another room, the
    capture after the claim) joins it. Never under stubs, with AI off, or
    with "Load models ahead of time" off. Returns the task (or None)."""
    global _preload_task
    if settings.use_stubs and _preload_runner is None:
        return None
    if not getattr(settings, "ollama_warmup", True):
        return None
    from domovoi import ai_features

    if ai_features.turned_off():
        return None
    if _preload_task is not None and not _preload_task.done():
        return _preload_task
    if _preload_done_at and time.monotonic() - _preload_done_at < PRELOAD_COOLDOWN_SEC:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    PRELOADS.append(reason)
    _preload_task = loop.create_task(_run_preload(reason), name="smart-memory-preload")
    return _preload_task


# Tests swap the work out (the suite has no Ollama).
_preload_runner: Callable[[str], Awaitable[Any]] | None = None


def set_preload_runner(runner: Callable[[str], Awaitable[Any]] | None) -> None:
    global _preload_runner
    _preload_runner = runner


async def _run_preload(reason: str) -> None:
    global _preload_done_at
    from domovoi import model_slots

    token = _kind_var.set(PRELOAD)
    t0 = time.monotonic()
    try:
        with model_slots.as_priority(model_slots.VOICE):
            if _preload_runner is not None:
                await _preload_runner(reason)
                return
            from domovoi.clients.ollama import get_ollama_client
            from domovoi.router import offered_tool_schemas

            client = get_ollama_client()
            warm = getattr(client, "preload", None)
            if warm is None:
                return
            loaded = await warm(offered_tool_schemas(""))
            if loaded:
                log.info("smart memory: preloaded %s at the wake word (%s) in %.1f s",
                         ", ".join(loaded), reason, time.monotonic() - t0)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - the turn loads the model itself
        log.info("smart memory: preload (%s) didn't finish: %s", reason, type(e).__name__)
    finally:
        _kind_var.reset(token)
        _preload_done_at = time.monotonic()


async def cancel_preload() -> None:
    global _preload_task
    task, _preload_task = _preload_task, None
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


# ─── Re-arming loaded models (a mode change) ────────────────────────────────


async def rearm_loaded(reason: str = "memory use changed") -> list[str]:
    """Send each loaded voice model the keep_alive the current mode asks
    for, at once: an empty ``/api/generate`` (it only sets the timer) with
    the context window Ollama reports for it, so nothing loads again.
    Returns the models re-armed."""
    if settings.use_stubs or llm_endpoint.active():
        return []
    from domovoi import ai_features

    if ai_features.turned_off():
        return []
    import httpx

    from domovoi.clients.ollama import _ollama_base, _ps_or_none

    loaded = await _ps_or_none(settings.ollama_url, 2.0)
    note_placement(loaded)
    out: list[str] = []
    for entry in loaded or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("model") or entry.get("name")
        role = voice_role(name)
        if role is None:
            continue
        value = keep_alive(role, kind=BACKGROUND)
        if value is None:
            continue
        body: dict[str, Any] = {"model": name, "keep_alive": value}
        ctx = entry.get("context_length")
        if isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0:
            body["options"] = {"num_ctx": ctx}
        try:
            async with httpx.AsyncClient(
                    timeout=10.0, trust_env=model_place.proxied(_ollama_base(settings.ollama_url))) as c:
                r = await c.post(f"{_ollama_base(settings.ollama_url)}/api/generate", json=body)
                r.raise_for_status()
            out.append(str(name))
        except Exception as e:  # noqa: BLE001 - the next call sets it anyway
            log.info("smart memory: couldn't re-arm %s: %s", name, type(e).__name__)
    if out:
        log.info("smart memory (%s): %s now kept for the new choice", reason, ", ".join(out))
    return out


def on_mode_change() -> None:
    """The ``memory_use`` reapply hook: re-arm what is loaded, and load the
    models now when the new choice wants them ready."""
    log.info("memory use: %s", mode())
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    loop.create_task(rearm_loaded(), name="smart-memory-rearm")
    if warm_up_allowed():
        from domovoi.llm_warmup import schedule_warm_up

        schedule_warm_up("memory use changed")


# ─── The minute tick (workers/smart_memory.py) ──────────────────────────────

_last_ready: bool | None = None


async def tick(now: datetime | None = None) -> dict[str, Any]:
    """Recount the talking hours when due, and warm the models up when a
    block of talking hours begins (its lead). Smart only."""
    global _last_ready
    if not _HOURS.refreshed_at or time.monotonic() - _HOURS.refreshed_at >= REFRESH_SEC:
        await refresh_hours()
    if not settings.use_stubs:
        from domovoi.clients.ollama import _ps_or_none

        note_placement(await _ps_or_none(settings.ollama_url, 2.0))
    if mode() != "smart":
        _last_ready = None
        return {"mode": mode(), "warmed": False}
    from domovoi import household_time

    hours, _ = talking_hours()
    ready = ready_minutes_left(now or household_time.now(), hours) is not None
    warmed = False
    if ready and _last_ready is False:
        from domovoi.llm_warmup import schedule_warm_up

        warmed = schedule_warm_up("talking hours begin") is not None
    _last_ready = ready
    return {"mode": "smart", "ready": ready, "warmed": warmed}


# ─── The page-cache trim after a big job ────────────────────────────────────

#: The doorbell the ``domovoi-cache-trim-now.path`` unit watches. Its
#: content is ignored; the folder is the service user's (provision.sh).
DOORBELL = Path("/var/lib/domovoi-cache-trim/request/now")
#: At most one ring this often (the trim itself skips within 100 s).
RING_EVERY_SEC = 60.0
RINGS: deque[str] = deque(maxlen=50)  # what rang, for the tests and the log


class _Ring:
    last = 0.0


_RING = _Ring()


def ring_cache_trim(reason: str) -> bool:
    """A big job ended (``reason``: "library scan", "backup", ...): ask the
    root file-cache trim to run now. Thread-safe and never raises. Writes
    the doorbell only on a Linux server that has it, never under stubs.
    Returns whether the doorbell was written."""
    now = time.monotonic()
    if _RING.last and now - _RING.last < RING_EVERY_SEC:
        return False
    _RING.last = now
    RINGS.append(reason)
    if settings.use_stubs or not sys.platform.startswith("linux"):
        return False
    try:
        if not DOORBELL.parent.is_dir():
            return False
        DOORBELL.write_text(f"{int(time.time())}\n", encoding="ascii")
    except OSError as e:
        log.debug("smart memory: cache-trim doorbell not rung: %s", e)
        return False
    log.info("smart memory: asked for a file-cache trim after %s", reason)
    return True


# ─── What an admin sees ─────────────────────────────────────────────────────

_DAY_NAMES = ("Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays", "Sundays")
_DAY_GROUPS = (
    (tuple(range(7)), "every day"),
    ((0, 1, 2, 3, 4), "on weekdays"),
    ((5, 6), "on weekends"),
)


def _ranges(day_hours: frozenset[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for h in sorted(day_hours):
        if out and out[-1][1] == h:
            out[-1] = (out[-1][0], h + 1)
        else:
            out.append((h, h + 1))
    return out


def describe_hours(hours: frozenset[int]) -> str:
    """Plain words: "7 to 9 and 17 to 23 on weekdays; 9 to 23 on weekends"."""
    per_day = [frozenset(h - d * 24 for h in hours if d * 24 <= h < d * 24 + 24) for d in range(7)]
    if not any(per_day):
        return "no regular hours yet"
    parts: list[str] = []
    done: set[int] = set()
    for days, words in _DAY_GROUPS:
        if any(d in done for d in days):
            continue
        same = {per_day[d] for d in days}
        if len(same) == 1 and per_day[days[0]]:
            parts.append(f"{_words(per_day[days[0]])} {words}")
            done.update(days)
    for d in range(7):
        if d not in done and per_day[d]:
            parts.append(f"{_words(per_day[d])} on {_DAY_NAMES[d]}")
    return "; ".join(parts)


def _words(day_hours: frozenset[int]) -> str:
    spans = [f"{a} to {b}" for a, b in _ranges(day_hours)]
    return spans[0] if len(spans) == 1 else ", ".join(spans[:-1]) + " and " + spans[-1]


def status(now: datetime | None = None) -> dict[str, Any]:
    """``GET /v1/admin/memory-use`` (admins only: the hours say when people
    are home)."""
    from domovoi import household_time

    hours, learned = talking_hours()
    now = now or household_time.now()
    left = ready_minutes_left(now, hours)
    return {
        "mode": mode(),
        "choices": list(MEMORY_USE_CHOICES),
        "learned": learned,
        "hours_text": describe_hours(hours),
        "hours": sorted(hours),
        "history_days": round(_HOURS.history_days, 1),
        "min_history_days": MIN_HISTORY_DAYS,
        "ready_now": left is not None,
        "keep_alive": {
            "tool": keep_alive("tool", kind=FOREGROUND, now=now),
            "qa": keep_alive("qa", kind=FOREGROUND, now=now),
        },
        "training_borrowing": borrowed(),
        "router_on_gpu": router_on_gpu(),
    }


# ─── Honest numbers ─────────────────────────────────────────────────────────

_GIB = 1024 ** 3


async def numbers() -> dict[str, Any]:
    """"Using X GB now, up to Y GB" for Settings -> Health -> Memory use.

    X is MemTotal - MemFree inside the server's Linux system, file cache
    included: the tray's figure (windows/host/Host.cs), which is what Task
    Manager shows for VmmemWSL. Y is the ceiling: the Windows install's
    ``.wslconfig memory=`` (DomovoiHost's report, domovoi/host_limits.py),
    else the system's own total. Under it: the AI models loaded now
    (Ollama's ``/api/ps`` sizes), the file cache and the rest. A model's
    file pages are file cache too, so the cache shown is what is left of
    it once the models are counted. ``available: false`` where the figures
    can't be read (a Windows or Mac dev core)."""
    from domovoi import host_limits, host_memory

    mem = await host_memory.cached_snapshot()
    if not mem.get("available"):
        return {"available": False}
    try:
        limits = await asyncio.to_thread(host_limits.status)
    except Exception:  # noqa: BLE001 - the system total stands
        limits = None
    rows: list[Any] = []
    if not settings.use_stubs:
        from domovoi.clients.ollama import _ps_or_none

        rows = await _ps_or_none(settings.ollama_url, 2.0) or []
        note_placement(rows)
    return numbers_from(mem, limits, rows)


def numbers_from(mem: dict[str, Any], limits: dict[str, Any] | None, ps_rows: list[Any]) -> dict[str, Any]:
    """:func:`numbers` from its three readings (pure: the tests'). Y is
    what the system runs on NOW (its MemTotal, which on Windows is the
    ``.wslconfig`` cap the VM started with); a saved Windows limit the VM
    hasn't started with yet is ``pending_gb`` ("10 GB after the next
    restart"), never shown as today's ceiling. The AI models are what
    Ollama holds in this memory: each model's ``size`` less the part in a
    graphics card's own memory (``size_vram``)."""
    total = int(mem.get("total_bytes") or 0)
    in_use = max(0, total - int(mem.get("free_bytes") or 0))
    ceiling, pending = "system", None
    if limits and limits.get("available"):
        ceiling = "windows"
        if limits.get("pending"):
            lim = limits.get("memory_gb") or {}
            req = (limits.get("requested") or {}).get("memory_gb")
            gb = req or lim.get("in_file") or lim.get("default")
            pending = gb if isinstance(gb, int) and gb > 0 else None
    models = 0
    for entry in ps_rows or []:
        if not isinstance(entry, dict):
            continue
        size, vram = entry.get("size"), entry.get("size_vram")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            continue
        vram = vram if isinstance(vram, int) and not isinstance(vram, bool) and vram > 0 else 0
        models += max(0, size - vram)
    models = min(models, in_use)
    cache = max(0, min(int(mem.get("cache_bytes") or 0), in_use - models))
    return {
        "available": True,
        "in_use_bytes": in_use,
        "up_to_bytes": total,
        "ceiling": ceiling,
        "pending_gb": pending,
        "models_bytes": models,
        "cache_bytes": cache,
        "rest_bytes": max(0, in_use - models - cache),
    }


async def smaller_model() -> dict[str, Any]:
    """Lowest memory's smaller tool model: whether it is in use, whether
    it is on this server, its download size (the offer says it before an
    admin says yes) and whether the internet answer allows a download.
    Nothing here downloads it."""
    from domovoi import ai_features, egress
    from domovoi.clients.ollama import _model_key, model_installed, tags_or_none

    in_use = _model_key(settings.ollama_tool_model) == _model_key(SMALL_TOOL_MODEL)
    installed: bool | None = True if in_use else None
    if not in_use and not settings.use_stubs:
        tags = await tags_or_none(settings.ollama_url, 3.0)
        installed = None if tags is None else model_installed(SMALL_TOOL_MODEL, tags)
    return {"model": SMALL_TOOL_MODEL, "in_use": in_use, "installed": installed,
            "download_gb": ai_features.MODEL_DOWNLOAD_GB.get(SMALL_TOOL_MODEL),
            "internet_off": egress.internet_turned_off()}


def ceiling_offer(limits: dict[str, Any] | None) -> dict[str, Any]:
    """Lowest memory's Windows ceiling (owner, 2026-12-04): offered when
    this is the Windows install (``limits`` is host_limits.status()), the
    PC's bounds allow :data:`LOWEST_CEILING_GB`, and the ceiling Domovoi has
    now (the household's saved choice, else the automatic one) is higher.
    The page sends it through the This PC card's own request."""
    off = {"available": False, "gb": LOWEST_CEILING_GB}
    if not limits or not limits.get("available"):
        return off
    mem = limits.get("memory_gb") or {}
    lo, hi = mem.get("min"), mem.get("max")
    requested = (limits.get("requested") or {}).get("memory_gb")
    current = requested or mem.get("in_file") or mem.get("chosen") or mem.get("default")
    if not isinstance(lo, int) or not isinstance(hi, int) or not lo <= LOWEST_CEILING_GB <= hi:
        return off
    if not isinstance(current, int) or current <= LOWEST_CEILING_GB:
        return off
    procs = limits.get("processors") or {}
    # The processors stay as they are: the saved request's, else what the
    # .wslconfig says (None: automatic).
    req = limits.get("requested")
    return {"available": True, "gb": LOWEST_CEILING_GB, "current_gb": current,
            "processors": req.get("processors") if req else procs.get("in_file"),
            "training_gb": limits.get("training_gb")}
