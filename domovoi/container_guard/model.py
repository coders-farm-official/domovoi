"""The shapes the container guard's parts hand each other.

Nothing here talks to Docker or the database: an :class:`Expected` says
what Domovoi expects of one container, an :class:`Observed` is what Docker
said about one, and a :class:`Finding` is one problem the rules found.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

# Incident classes. A failure alerts and keeps everything else working; a
# tamper finding alerts AND freezes the risky operations until an admin
# clears it (domovoi/container_guard/freeze.py).
FAILURE = "failure"
TAMPER = "tamper"
CLASSES = frozenset({FAILURE, TAMPER})

# Severity of a failure: a required container is red, an optional one
# amber. Tamper is always "error".
SEVERITY_ERROR = "error"
SEVERITY_WARN = "warn"

# What an expectation demands.
RUNNING = "running"   # must exist and run: every failure rule applies
STOPPED = "stopped"   # Domovoi's, meant to be stopped right now: no failure
                      # rules, but if it runs it must run the right image
ONESHOT = "oneshot"   # runs, exits 0 and may be removed (Flyway)
KNOWN = "known"       # Domovoi's name with nothing expected of it right now
                      # (Letta while chat mode is off): never "unknown"
STATES = frozenset({RUNNING, STOPPED, ONESHOT, KNOWN})

# Security-relevant settings no Domovoi container has unless its
# declaration allows them (tamper rule T3). The vocabulary plugins use in
# a [[containers]] entry's ``allow`` list.
ALLOWANCES = frozenset({
    "privileged", "host_network", "host_pid", "docker_socket", "root_mount",
    # Security review round 7 (MAINREV G4 / R7-RUNTIME-7): the other
    # root-equivalent settings. Added capabilities, devices, seccomp /
    # AppArmor / system paths unconfined, the host's IPC, UTS and user
    # namespaces, and a bind mount of a host system folder (/etc, /proc,
    # /sys, /var/lib/docker).
    "added_capabilities", "devices", "unconfined", "host_ipc", "host_uts", "host_userns",
    "system_mount",
})

# Bind-mount sources that hand over the Docker socket under another name:
# the folders that hold it.
_SOCKET_FOLDERS = ("/run", "/var/run")
_SOCKET_FOLDER_PREFIXES = ("/run/docker", "/var/run/docker")
# Host system folders: a bind mount of one, or of anything under it, is
# "system_mount". Two read-only conveniences many images take are not.
_SYSTEM_FOLDERS = ("/etc", "/proc", "/sys", "/var/lib/docker")
_SYSTEM_FILES_OK = frozenset({"/etc/localtime", "/etc/timezone"})
# Docker's default capability set. Adding one of these back (as a hardened
# image does after --cap-drop ALL) gives the container nothing a plain
# `docker run` doesn't: only a capability outside it is "added_capabilities".
DOCKER_DEFAULT_CAPS = frozenset({
    "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "SETGID", "SETUID", "SETPCAP",
    "NET_BIND_SERVICE", "NET_RAW", "SYS_CHROOT", "MKNOD", "AUDIT_WRITE", "SETFCAP",
})
# The settings T3 read before 1.5.0. Only these freeze in 1.5.0; the words
# added in round 7 open an amber incident for this release, so a running
# plugin can add the `allow` word without its house freezing at the upgrade.
FREEZING_ALLOWANCES = frozenset({"privileged", "host_network", "host_pid", "docker_socket", "root_mount"})


def memory_bytes(value: str) -> int:
    """``256m`` / ``640m`` / ``1g`` (docker's --memory) in bytes."""
    v = str(value).strip().lower()
    mult = {"k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}.get(v[-1:], 1)
    return int(float(v[:-1] if v[-1:] in "kmg" else v) * mult)


@dataclass(frozen=True)
class Hardening:
    """How a container the core launches itself must run: exactly what its
    ``run_args`` give it (the fast-transfer helper, the friend photos
    decoder). Anything else is tampering. ``network`` and ``mounts`` None:
    not checked."""

    network: str | None = None                       # "host", "none"
    memory: int | None = None                        # bytes
    mounts: frozenset[tuple[str, bool]] | None = None  # (destination, read-only), the exact set
    read_only: bool = True
    cap_drop_all: bool = True
    no_new_privileges: bool = True
    non_root: bool = True
    user: str | None = None                          # exactly this "uid:gid"


#: The user every container the core launches runs as, whatever user the
#: core itself is (Testing r19: a core run as root launched the helper as
#: root, and the guard froze the house). 65534 is "nobody" on Debian and
#: Alpine; the containers own nothing on the host.
CORE_LAUNCHED_UID = 65534
CORE_LAUNCHED_GID = 65534
CORE_LAUNCHED_USER = f"{CORE_LAUNCHED_UID}:{CORE_LAUNCHED_GID}"


#: The words of a hardening gap, as an incident says them.
HARDENING_WORDS = {
    "network": "a different network",
    "writable_root": "a writable root",
    "capabilities": "its capabilities kept",
    "new_privileges": "new privileges allowed",
    "memory": "a different memory cap",
    "mounts": "different folders mounted",
    "root_user": "the root user",
    "user": "a different user",
}


def _cap_name(cap: Any) -> str:
    name = str(cap).strip().upper()
    return name[4:] if name.startswith("CAP_") else name


# SecurityOpt entries that turn a confinement off ("seccomp=unconfined",
# or the older "seccomp:unconfined").
_UNCONFINED_OPTS = frozenset({"seccomp", "apparmor", "systempaths"})


def _host_path(source: str) -> str:
    """A bind source as a normalized POSIX path ("" when it isn't one)."""
    import posixpath

    raw = (source or "").strip().replace("\\", "/")
    if not raw.startswith("/"):
        return ""
    return posixpath.normpath("/" + raw.lstrip("/"))


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder + "/")

# Container names the core's own containers use: a plugin may not declare
# them (domovoi/plugins_runtime/manifest.py). The compose services'
# container_name values, and the music player prefix's default.
RESERVED_CONTAINER_NAMES = frozenset({
    "domovoi-postgres", "domovoi-flyway", "domovoi-flyway-test",
    "domovoi-searxng", "domovoi-letta",
    # Friend Houses' Tor daemon (domovoi/friend_houses/tor_runtime.py) and
    # its inbound listener (domovoi/friend_houses/listener_runtime.py), and
    # the fast-transfer helper (domovoi/friend_houses/direct_runtime.py).
    "domovoi-tor", "domovoi-fh-torclient", "domovoi-fh-listener", "domovoi-fh-direct",
})
# Friend photos' decode-only containers (domovoi/friend_houses/photo_decoder.py,
# 1.6.0): one photo per container, at most PHOTOS_DECODER_SLOTS at once,
# named ``<prefix><slot>`` (with the house's suffix).
PHOTOS_DECODER_PREFIX = "domovoi-fh-photos-"
PHOTOS_DECODER_SLOTS = 2
# A plugin's decode-only containers (domovoi/plugins_runtime/isolated.py):
# the core builds the image and runs one container per friend, at most
# DECODER_SLOTS at once, named ``<prefix><slug>-<slot>``. Any other running
# container under the prefix is tampering.
DECODER_CONTAINER_PREFIX = "domovoi-plugin-dec-"
DECODER_SLOTS = 4
# The Friend Houses containers carry the house's suffix since 1.6.0
# (domovoi/docker_names.py): every <name>-<suffix> is reserved too.
RESERVED_CONTAINER_PREFIXES = ("domovoi-mpd-", DECODER_CONTAINER_PREFIX,
                               "domovoi-tor-", "domovoi-fh-torclient-", "domovoi-fh-listener-",
                               "domovoi-fh-direct-",
                               PHOTOS_DECODER_PREFIX)
# A Docker container name.
CONTAINER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")

DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_REF_DIGEST_RE = re.compile(r"@(sha256:[0-9a-f]{64})\Z")


def is_host_root(source: str, system_drive: str | None = None) -> bool:
    r"""A bind mount of the host's whole filesystem: ``/``, or on Windows the
    SYSTEM drive's root in any of the forms Docker Desktop reports it as
    (``C:\``, ``C:/``, ``/run/desktop/mnt/host/c``). Another drive's root
    is not: a music library at ``E:\`` is a household's own choice."""
    raw = (source or "").strip()
    if raw in ("/", "\\"):
        return True
    src = raw.replace("\\", "/").lower().rstrip("/")
    if src == "":
        return False
    drive = (system_drive or os.environ.get("SystemDrive") or "C:").strip()[:1].lower() or "c"
    return src in (
        f"{drive}:",
        f"/run/desktop/mnt/host/{drive}",
        f"/mnt/host/{drive}",
        f"/host_mnt/{drive}",
    )


def ref_digest(ref: str | None) -> str | None:
    """The ``sha256:…`` an image reference pins, or None for a tag-only
    reference (``jellyfin/jellyfin:latest``)."""
    m = _REF_DIGEST_RE.search(ref or "")
    return m.group(1) if m else None


def normalize_ref(ref: str | None) -> str:
    """An image reference without its digest and without the implicit
    registry and namespace Docker adds: ``docker.io/library/postgres:16``
    and ``postgres:16@sha256:…`` both become ``postgres:16``. A reference
    with no tag gets ``:latest``, which is what Docker runs for it."""
    value = (ref or "").strip()
    value = value.split("@", 1)[0]
    for prefix in ("docker.io/library/", "index.docker.io/library/", "docker.io/", "index.docker.io/"):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    last = value.rsplit("/", 1)[-1]
    if value and ":" not in last:
        value = f"{value}:latest"
    return value


def ref_repository(ref: str | None) -> str:
    """The repository an image reference names, without tag or digest:
    ``postgres:16@sha256:…`` and ``docker.io/library/postgres`` are both
    ``postgres``; ``localhost:5000/x:1`` is ``localhost:5000/x``."""
    value = normalize_ref(ref)
    head, slash, last = value.rpartition("/")
    if ":" in last:
        last = last.split(":", 1)[0]
    return f"{head}{slash}{last}"


def capitalized(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


@dataclass(frozen=True)
class Expected:
    """What Domovoi expects of one container right now."""

    name: str
    owner: str                     # "core" or "plugin:<slug>"
    role: str                      # postgres | flyway | searxng | letta | mpd | tor | fh-listener | fh-direct | fh-photos | plugin-decoder | plugin | compose
    label: str                     # plain words: "the database", "the music player for kitchen"
    state: str                     # one of STATES
    required: bool = True
    # The image as declared (shown to an admin) and what may match it:
    # digests from a ``@sha256:`` pin (any of them), or one exact local
    # image ID (the music player image the core built). Neither: the
    # declared reference itself is compared (a tag-only pin).
    image_ref: str | None = None
    image_digests: frozenset[str] = frozenset()
    image_id: str | None = None
    # The music player image recorded before ``image_id`` (Domovoi's own
    # previous build, kept when a rebuild Domovoi vouched for moved the
    # baseline): a room still on it waits to be recreated, it isn't
    # tampering. The tag itself must be ``image_id``.
    image_id_previous: str | None = None
    allow: frozenset[str] = frozenset()
    # Why checks of this container wait right now (a room starting, a
    # plugin upgrading or recreating it). None: it is checked.
    hold: str | None = None
    # The ``mpd_rooms`` room a music player belongs to (role ``mpd``): the
    # guard starts a stopped one again by its room (engine._auto_start).
    room_id: str | None = None
    compose_service: str | None = None
    # Compare the repository only (and that it came from a registry): a
    # disabled plugin's container, whose applied tag Domovoi can't know
    # while the plugin's code isn't loaded.
    repo_only: bool = False
    # A container the core launches itself (the fast-transfer helper, the
    # friend photos decoder): it must run exactly as launched (Hardening);
    # ``allow`` names what it is given on purpose (the helper: the host's
    # network, TRANSPORT 1.3).
    hardening: Hardening | None = None
    # Only the recorded ``image_id`` (the image the core built) passes: with
    # none on record yet the image is "no data" (never passed by its tag)
    # (Friend Houses' Tor and listener: a same-named image loaded from a kit
    # stick would otherwise pass; review round 7, container guard G1).
    recorded_only: bool = False

    @property
    def pin(self) -> str:
        """``id`` (exact local image), ``digest``, ``repository`` (any tag of
        the declared repository: a disabled plugin's container, a resolver
        that keeps failing), ``tag`` or ``none``."""
        if self.image_id:
            return "id"
        if self.image_digests:
            return "digest"
        if self.repo_only and self.image_ref:
            return "repository"
        if self.image_ref:
            return "tag"
        return "none"

    @property
    def severity(self) -> str:
        return SEVERITY_ERROR if self.required else SEVERITY_WARN

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "owner": self.owner,
            "role": self.role,
            "label": self.label,
            "state": self.state,
            "required": self.required,
            "image": self.image_ref,
            "image_id": self.image_id,
            "pin": self.pin,
            "allow": sorted(self.allow),
            "hold": self.hold,
        }


@dataclass(frozen=True)
class Observed:
    """What ``docker inspect`` said about one container."""

    id: str
    name: str
    status: str                    # running | exited | restarting | paused | created | dead | removing
    running: bool = False
    restarting: bool = False
    paused: bool = False
    exit_code: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    restart_count: int = 0
    health: str | None = None      # healthy | unhealthy | starting | None
    config_image: str = ""         # the reference it was created from
    image_id: str = ""             # sha256:… of the image it runs
    privileged: bool = False
    network_mode: str = ""
    pid_mode: str = ""
    mounts: tuple[tuple[str, str], ...] = ()   # (source, destination)
    restart_policy: str = ""       # HostConfig.RestartPolicy.Name ("unless-stopped", "no", ...)
    labels: dict[str, str] = field(default_factory=dict, hash=False, compare=False)
    # HostConfig's other root-equivalent settings (security review round 7).
    cap_add: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()       # host paths of HostConfig.Devices
    security_opt: tuple[str, ...] = ()
    ipc_mode: str = ""
    uts_mode: str = ""
    userns_mode: str = ""
    binds: tuple[str, ...] = ()         # sources of the "bind" mounts only
    # What Hardening reads (HostConfig.ReadonlyRootfs, CapDrop, Memory;
    # Config.User; each mount's destination and whether it is read-only).
    read_only: bool = False
    cap_drop: tuple[str, ...] = ()
    memory: int = 0
    user: str = ""
    mount_modes: tuple[tuple[str, bool], ...] = ()

    def hardening_gaps(self, h: Hardening) -> list[str]:
        """How this container differs from what the core launched it with."""
        out: list[str] = []
        if h.network is not None and (self.network_mode or "").lower() != h.network:
            out.append("network")
        if h.read_only and not self.read_only:
            out.append("writable_root")
        if h.cap_drop_all and "ALL" not in {_cap_name(c) for c in self.cap_drop}:
            out.append("capabilities")
        if h.no_new_privileges and not any(str(o).replace("=", ":").split(":")[0].strip().lower()
                                           == "no-new-privileges" and not str(o).lower().endswith("false")
                                           for o in self.security_opt):
            out.append("new_privileges")
        if h.memory is not None and self.memory != h.memory:
            out.append("memory")
        if h.mounts is not None and frozenset(self.mount_modes) != h.mounts:
            out.append("mounts")
        user = (self.user or "").split(":")[0].strip()
        if h.non_root and user in ("", "0", "root"):
            out.append("root_user")
        elif h.user is not None and (self.user or "").strip() != h.user:
            out.append("user")
        return out

    def security(self) -> list[str]:
        """The security-relevant settings this container runs with, in the
        :data:`ALLOWANCES` vocabulary."""
        out = self.legacy_security()
        for word in self.newer_security():
            if word not in out:
                out.append(word)
        return out

    def legacy_security(self) -> list[str]:
        """What T3 read before 1.5.0 (:data:`FREEZING_ALLOWANCES`): these
        still freeze."""
        out: list[str] = []
        if self.privileged:
            out.append("privileged")
        if (self.network_mode or "").lower() == "host":
            out.append("host_network")
        if (self.pid_mode or "").lower() == "host":
            out.append("host_pid")
        socket = root = False
        for source, dest in self.mounts:
            src = (source or "").strip().replace("\\", "/").lower()
            dst = (dest or "").strip().replace("\\", "/").lower()
            if src.endswith("docker.sock") or dst.endswith("docker.sock") or "docker_engine" in src:
                socket = True
            if is_host_root(source):
                root = True
        if socket:
            out.append("docker_socket")
        if root:
            out.append("root_mount")
        return out

    def newer_security(self) -> list[str]:
        """What T3 reads since 1.5.0 (security review round 7): an amber
        incident this release, never a freeze. A bind of a folder holding
        the Docker socket is reported as ``docker_socket`` here."""
        out: list[str] = []
        socket = system = False
        for source in self.binds:
            path = _host_path(source)
            if not path:
                continue
            if path in _SOCKET_FOLDERS or any(_under(path, p) for p in _SOCKET_FOLDER_PREFIXES):
                socket = True
            if path not in _SYSTEM_FILES_OK and any(_under(path, f) for f in _SYSTEM_FOLDERS):
                system = True
        if socket:
            out.append("docker_socket")
        if system:
            out.append("system_mount")
        if any(_cap_name(c) and _cap_name(c) not in DOCKER_DEFAULT_CAPS for c in self.cap_add):
            out.append("added_capabilities")
        if any(str(d).strip() for d in self.devices):
            out.append("devices")
        for opt in self.security_opt:
            name, sep, value = str(opt).replace(":", "=", 1).partition("=")
            if sep and name.strip().lower() in _UNCONFINED_OPTS and value.strip().lower() == "unconfined":
                out.append("unconfined")
                break
        for word, mode in (("host_ipc", self.ipc_mode), ("host_uts", self.uts_mode),
                           ("host_userns", self.userns_mode)):
            if (mode or "").strip().lower() == "host":
                out.append(word)
        return out

    def brief(self) -> dict[str, Any]:
        """What an incident records as "found" for a container."""
        return {
            "id": self.id[:12],
            "status": self.status,
            "exit_code": self.exit_code,
            "health": self.health,
            "restart_count": self.restart_count,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "image": self.config_image,
            "image_id": self.image_id,
        }


@dataclass(frozen=True)
class Listed:
    """One line of ``docker ps -a``: enough to decide whether to inspect."""

    id: str
    name: str
    compose_project: str = ""
    compose_service: str = ""
    state: str = ""
    # org.domovoi.house: the house that made it ("": unlabelled, an older
    # core's or not Domovoi's at all).
    house: str = ""


@dataclass
class DockerView:
    """One look at Docker."""

    ok: bool
    error: str | None = None
    cli_missing: bool = False
    listed: dict[str, Listed] = field(default_factory=dict)
    containers: dict[str, Observed] = field(default_factory=dict)
    # image ID -> the repo digests Docker records for it
    repo_digests: dict[str, tuple[str, ...]] = field(default_factory=dict)
    # image reference -> the local image ID it resolves to (None: absent)
    tag_ids: dict[str, str | None] = field(default_factory=dict)
    # image IDs whose repo digests couldn't be read this look (no data)
    unknown_images: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class Finding:
    """One problem one check found. ``key`` names the distinct problem: one
    open incident per key."""

    key: str
    cls: str
    kind: str
    severity: str
    container: str | None
    owner: str
    label: str
    summary: str
    expected: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
    found: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
