"""One house's Docker names (1.6.0, SDK 1.27; docs/PLUGIN_DEVELOPMENT.md,
"Docker names").

Two Domovoi houses on one machine (a second core for testing, the Windows
installer's distro next to a dev core) must not fight over Docker names.
Before 1.6.0 every container, volume, compose project and network had one
fixed, machine-wide name (``domovoi-tor``, ``domovoi-mpd-kitchen``,
``domovoi-romm``...).

**The house's identity.** A uuid4 ``instance_id`` in ``house_identity``
(V106), made once on the first boot that finds none and never changed. Its
first :data:`SUFFIX_LEN` hex digits are the house's *suffix*.

**Names.** :func:`docker_name` turns a base into ``<base>-<suffix>``, for a
container, a volume, a compose project or a network alike. Every Docker
object the core creates also carries the label ``org.domovoi.house=<suffix>``
(:func:`labels`, :func:`label_args`); plugins get the same through
``ctx.docker_name`` / ``ctx.docker_labels``.

**Adoption on upgrade.** An existing house keeps every object it has, as it
is: nothing is renamed, recreated or moved. Bare-named objects that are
demonstrably this house's are *adopted*: their bases keep the bare name for
good (until the user recreates them), and :func:`docker_name` answers the
bare name for them. One decision per group, recorded once in
``docker_adoptions`` and never changed:

* the core's own Friend Houses containers (Tor, listener, fast transfer):
  ours when one of them mounts this house's ``friend-houses`` folder
  (:func:`adopt_core_legacy`, at boot, before anything starts a container);
* a plugin's groups: the plugin decides (``ctx.adopt_legacy(bases, ours)``),
  one call per group (RomM's container + compose project + volumes
  together), before it creates anything.

The music players need no record: ``mpd_rooms.container_name`` already
names each room's container, so an existing room keeps its bare name and a
new room gets a suffixed one (domovoi/mpd_provisioner.py).

**Ownership.** The container guard, plugin uninstall and purge act only on
objects that carry this house's label or whose names this house adopted
(:func:`owns`). Docker can't relabel an existing container or volume, so
the adopted ones stay unlabelled; the record is what makes them ours.

Before :func:`load` has run (a test, a tool, a core whose database never
answered) there is no suffix: :func:`docker_name` answers the bare base,
exactly the names before 1.6.0, and :func:`labels` is empty.
"""

from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

log = logging.getLogger(__name__)

#: The label every Docker object of this house carries: ``<suffix>``.
HOUSE_LABEL = "org.domovoi.house"
#: The owner of the core's own adoption records.
CORE = "core"
#: Hex digits of the instance id that make the suffix.
SUFFIX_LEN = 8

#: The core's Friend Houses containers: one group (one decision).
FH_GROUP = "friend-houses"
FH_BASES = ("domovoi-tor", "domovoi-fh-listener", "domovoi-fh-direct")
# Where those containers mount the house's friend-houses folder.
FH_MOUNT_PREFIX = "/var/lib/fh"

# A Docker object name (containers, volumes, networks; compose projects are
# stricter, lower case, and a plugin passes those already lowered).
_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,110}\Z")
_GROUP_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}\Z")
_SLUG_OWNER_RE = re.compile(r"^plugin:[a-z0-9][a-z0-9_-]{0,63}\Z")


class DockerUnavailable(RuntimeError):
    """Docker didn't answer, so whether a legacy object exists is unknown."""


@dataclass
class _State:
    instance_id: str | None = None
    # (owner, group) -> (adopted, bases)
    decisions: dict[tuple[str, str], tuple[bool, tuple[str, ...]]] = field(default_factory=dict)


_STATE = _State()
_LOCK: asyncio.Lock | None = None


def _lock() -> asyncio.Lock:
    global _LOCK
    if _LOCK is None:
        _LOCK = asyncio.Lock()
    return _LOCK


# ─── reading (sync, cheap: the guard's resolvers call these) ──────────────

def loaded() -> bool:
    return _STATE.instance_id is not None


def instance_id() -> str | None:
    return _STATE.instance_id


def suffix() -> str | None:
    """The house's suffix (8 hex digits), or None before :func:`load`."""
    iid = _STATE.instance_id
    return iid.replace("-", "")[:SUFFIX_LEN] if iid else None


def valid_base(base: Any) -> bool:
    return isinstance(base, str) and bool(_NAME_RE.match(base))


def adopted_bases(owner: str | None = None) -> frozenset[str]:
    """The bases ``owner`` adopted (None: every owner's)."""
    return frozenset(
        b for (o, _), (adopted, bases) in _STATE.decisions.items()
        if adopted and (owner is None or o == owner) for b in bases
    )


def decision(owner: str, group: str) -> bool | None:
    """True adopted, False declined, None not decided yet."""
    d = _STATE.decisions.get((owner, group))
    return None if d is None else d[0]


def recorded_bases(owner: str) -> frozenset[str]:
    """Every base ``owner`` named in a decision, adopted or not."""
    return frozenset(b for (o, _), (_, bases) in _STATE.decisions.items() if o == owner for b in bases)


def docker_name(base: str, owner: str = CORE) -> str:
    """The name this house uses for ``base``: the bare base when ``owner``
    adopted it (or before :func:`load`), else ``<base>-<suffix>``."""
    if not valid_base(base):
        raise ValueError(f"not a Docker name: {base!r}")
    sfx = suffix()
    if sfx is None or base in adopted_bases(owner):
        return base
    if base.endswith("-" + sfx):
        return base
    return f"{base}-{sfx}"


def labels() -> dict[str, str]:
    """``{org.domovoi.house: <suffix>}`` (empty before :func:`load`)."""
    sfx = suffix()
    return {HOUSE_LABEL: sfx} if sfx else {}


def label_args() -> list[str]:
    """:func:`labels` as ``docker run`` / ``docker volume create`` flags."""
    return [a for k, v in labels().items() for a in ("--label", f"{k}={v}")]


def owns(name: str, object_labels: dict[str, str] | None = None, *, owner: str | None = None) -> bool:
    """Whether a Docker object is this house's to stop, remove or judge: it
    carries this house's label, or its name is one ``owner`` adopted (None:
    any owner). An object labelled for another house is never ours, even
    under an adopted name. Before :func:`load`: only the adopted names (none)
    and nothing labelled."""
    house = (object_labels or {}).get(HOUSE_LABEL)
    sfx = suffix()
    if house:
        return sfx is not None and house == sfx
    return name in adopted_bases(owner)


def foreign(object_labels: dict[str, str] | None) -> bool:
    """The object is labelled as ANOTHER house's (unlabelled: not foreign)."""
    house = (object_labels or {}).get(HOUSE_LABEL)
    sfx = suffix()
    return bool(house) and sfx is not None and house != sfx


def plugin_owner(slug: str) -> str:
    return f"plugin:{slug}"


def plugin_declared_name(slug: str, base: str) -> str:
    """The name the guard expects for a plugin's manifest-declared container
    ``base`` when its resolver doesn't say: a plugin that recorded a decision
    naming ``base`` uses :func:`docker_name`; one that never did is an older
    plugin whose bare names are its own, exactly as before 1.6.0."""
    owner = plugin_owner(slug)
    if not valid_base(base) or base not in recorded_bases(owner):
        return base
    return docker_name(base, owner)


# ─── the database ─────────────────────────────────────────────────────────

def _session() -> Any:
    from domovoi.db.session import session_scope

    return session_scope()


async def load(session_factory: Callable[[], Any] | None = None) -> str:
    """Read (on the first boot: make) the instance id, and every recorded
    decision. Returns the suffix. Raises when the database can't be read."""
    from sqlalchemy import text

    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(
                text("INSERT INTO house_identity (id, instance_id) VALUES (1, :iid) "
                     "ON CONFLICT (id) DO NOTHING"),
                {"iid": str(uuid.uuid4())},
            )
            iid = (await s.execute(text("SELECT instance_id FROM house_identity WHERE id = 1"))).scalar()
            rows = (await s.execute(text("SELECT owner, grp, adopted, bases FROM docker_adoptions"))).all()
        _STATE.instance_id = str(iid)
        _STATE.decisions = {(str(o), str(g)): (bool(a), tuple(b or ())) for o, g, a, b in rows}
    sfx = suffix()
    assert sfx is not None
    return sfx


async def ensure_loaded(session_factory: Callable[[], Any] | None = None) -> str:
    """:func:`load` unless it already ran. Returns the suffix."""
    sfx = suffix()
    return sfx if sfx is not None else await load(session_factory)


async def decide(owner: str, group: str, bases: Iterable[str], adopted: bool,
                 session_factory: Callable[[], Any] | None = None) -> bool:
    """Record ``owner``'s decision about ``group`` once; returns the decision
    that stands (an earlier one wins: a decision is never changed)."""
    from sqlalchemy import text

    if owner != CORE and not _SLUG_OWNER_RE.match(owner or ""):
        raise ValueError(f"bad owner {owner!r}")
    if not isinstance(group, str) or not _GROUP_RE.match(group):
        raise ValueError(f"bad group {group!r}")
    names = tuple(dict.fromkeys(bases))
    if not names or not all(valid_base(b) for b in names):
        raise ValueError("adopt_legacy needs one or more Docker names")
    known = _STATE.decisions.get((owner, group))
    if known is not None:
        return known[0]
    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(
                text("INSERT INTO docker_adoptions (owner, grp, adopted, bases) "
                     "VALUES (:o, :g, :a, :b) ON CONFLICT (owner, grp) DO NOTHING"),
                {"o": owner, "g": group, "a": bool(adopted), "b": list(names)},
            )
            row = (await s.execute(
                text("SELECT adopted, bases FROM docker_adoptions WHERE owner = :o AND grp = :g"),
                {"o": owner, "g": group},
            )).first()
        stored = (bool(row[0]), tuple(row[1] or ())) if row else (bool(adopted), names)
        _STATE.decisions[(owner, group)] = stored
    if stored[0]:
        log.info("docker names: %s adopted %s as they are (%s)", owner, group, ", ".join(stored[1]))
    return stored[0]


async def forget_owner(owner: str, session_factory: Callable[[], Any] | None = None) -> None:
    """Drop ``owner``'s decisions (a plugin uninstalled with its data
    purged: what it adopted is gone)."""
    from sqlalchemy import text

    if owner == CORE:
        raise ValueError("the core's decisions are never forgotten")
    factory = session_factory or _session
    async with _lock():
        async with factory() as s:
            await s.execute(text("DELETE FROM docker_adoptions WHERE owner = :o"), {"o": owner})
        for key in [k for k in _STATE.decisions if k[0] == owner]:
            del _STATE.decisions[key]


# ─── the core's own legacy objects ────────────────────────────────────────

def host_path(path: str | Path) -> str:
    """A bind source as one comparable form: forward slashes, lower case on
    Windows forms, Docker Desktop's ``/run/desktop/mnt/host/c/...`` and
    WSL's ``/mnt/c/...`` read as ``c:/...``."""
    raw = str(path or "").strip().replace("\\", "/")
    m = re.match(r"^(?:/run/desktop/mnt/host|/mnt|/host_mnt)/([a-zA-Z])(/.*)?\Z", raw)
    if m:
        raw = f"{m.group(1)}:{m.group(2) or '/'}"
    m = re.match(r"^([a-zA-Z]):(/.*)?\Z", raw)
    if m:
        return (m.group(1).lower() + ":" + posixpath.normpath(m.group(2) or "/")).lower()
    if not raw.startswith("/"):
        return ""
    return posixpath.normpath(raw)


def under(path: str, folder: str) -> bool:
    p, f = host_path(path), host_path(folder)
    return bool(p and f) and (p == f or p.startswith(f.rstrip("/") + "/"))


Mounts = list[tuple[str, str]]
InspectMounts = Callable[[str], Awaitable["Mounts | None"]]


async def docker_mounts(name: str) -> Mounts | None:
    """``[(source, destination)]`` of container ``name``'s mounts; None when
    there is no such container. Raises :class:`DockerUnavailable` when
    Docker doesn't answer (then nothing may be decided)."""
    kwargs: dict = {}
    if sys.platform == "win32":  # pragma: no cover
        import subprocess

        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = await asyncio.create_subprocess_exec(
            "docker", "inspect", "--type", "container", "-f", "{{json .Mounts}}", "--", name,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, **kwargs,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=20.0)
    except (OSError, asyncio.TimeoutError) as e:
        raise DockerUnavailable(f"docker inspect: {e}") from None
    if proc.returncode != 0:
        text = err.decode(errors="replace")
        if "No such" in text:
            return None
        raise DockerUnavailable(text.strip()[:200] or f"docker inspect exited {proc.returncode}")
    try:
        mounts = json.loads(out.decode(errors="replace") or "[]") or []
    except ValueError:
        raise DockerUnavailable("docker inspect gave no readable answer") from None
    return [(str(m.get("Source") or ""), str(m.get("Destination") or ""))
            for m in mounts if isinstance(m, dict)]


def fh_root() -> Path:
    from domovoi.admin_auth import CONFIG_DIR

    return CONFIG_DIR / "friend-houses"


async def adopt_core_legacy(
    *,
    inspect: InspectMounts | None = None,
    root: Path | None = None,
    session_factory: Callable[[], Any] | None = None,
) -> str:
    """Decide, once, whether the bare-named Friend Houses containers an older
    core made are this house's: one of them mounts this house's
    ``friend-houses`` folder at ``/var/lib/fh...``. Then all three keep their
    bare names (the Tor keys, in that folder, are untouched either way).
    None of them there (a fresh install, or Friend Houses never used), or
    only ones mounting another folder (another house's): declined, suffixed
    names from now on. Docker not answering: nothing is recorded, and the
    next call (the next boot, or Friend Houses' next start) tries again.

    Returns ``"adopted"``, ``"declined"``, ``"decided"`` (already) or
    ``"unknown"`` (Docker didn't answer)."""
    if decision(CORE, FH_GROUP) is not None:
        return "decided"
    look = inspect or docker_mounts
    folder = root or fh_root()
    ours = False
    try:
        for base in FH_BASES:
            mounts = await look(base)
            if not mounts:
                continue
            if any(dest.startswith(FH_MOUNT_PREFIX) and under(src, folder) for src, dest in mounts):
                ours = True
                break
    except DockerUnavailable as e:
        log.warning("docker names: Friend Houses' containers not checked yet (%s); "
                    "tried again before they start", e)
        return "unknown"
    stood = await decide(CORE, FH_GROUP, FH_BASES, ours, session_factory)
    return "adopted" if stood else "declined"


async def fh_ready() -> None:
    """Before Friend Houses creates or starts a container: the house knows
    whether its legacy containers are adopted, so it never makes a second
    Tor on the same keys under a new name. Decides now when the boot
    couldn't (Docker wasn't answering then); raises
    :class:`DockerUnavailable` while it still can't. Before :func:`load`
    (tests, tools): nothing to decide, the bare names stand."""
    if not loaded() or decision(CORE, FH_GROUP) is not None:
        return
    if await adopt_core_legacy() == "unknown":
        raise DockerUnavailable("Docker isn't answering, so the Friend Houses containers' names "
                                "aren't known yet")


async def boot(*, use_docker: bool) -> None:
    """At the core's start, before the music players warm, Friend Houses
    reconciles or any plugin loads: read the identity and the recorded
    decisions, then (with Docker) decide about the core's own legacy
    objects. Never raises; a failure is logged and retried on first use."""
    try:
        sfx = await load()
        log.info("docker names: this house's suffix is %s", sfx)
    except Exception as e:  # noqa: BLE001 — retried by ensure_loaded
        log.error("docker names: the house identity couldn't be read (%s); "
                  "Docker objects keep their bare names until it can", e)
        return
    if not use_docker:
        return
    try:
        await adopt_core_legacy()
    except Exception as e:  # noqa: BLE001
        log.warning("docker names: deciding about the core's legacy containers failed: %s", e)


# ─── tests ────────────────────────────────────────────────────────────────

def set_for_tests(instance: str | None,
                  decisions: dict[tuple[str, str], tuple[bool, tuple[str, ...]]] | None = None) -> None:
    """Set the identity (None: unloaded) and decisions without a database."""
    _STATE.instance_id = instance
    _STATE.decisions = dict(decisions or {})


def reset_for_tests() -> None:
    set_for_tests(None)
