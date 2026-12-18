"""Plugins from any git host: the ONE wrapper every git call goes through.

1.6.0 (owner, 2026-12-09). A plugin link that isn't
``https://github.com/<owner>/<repo>`` (that one keeps the codeload path in
:mod:`domovoi.plugins_runtime.installer`) is fetched with the house's own
``git``, and its update check (**Check for updates**, on click only) asks
``git ls-remote``. Every git process starts in :func:`run_git`, with the
same egress decision, the same pinned address and the same hardening.

What happens, in order:

1. :func:`parse_source` reads the link and REBUILDS it from its parts:
   ``https://`` + the lower-case ASCII host (a non-ASCII name as punycode)
   + port + path. Only the rebuilt link reaches git. Refused: a user name
   or password, control characters, spaces, backslashes, ``%`` encodings,
   a query or fragment, anything starting with ``-``, a path or ref
   outside an allow-list of characters.
2. :func:`require_git`: git by absolute path from fixed system folders
   (never through PATH), 2.37 or newer (``http.curloptResolve``; git
   ignores config keys it doesn't know, so an older git is refused, never
   run unpinned).
3. :func:`resolve_target`, the egress decision, BEFORE git runs. Under
   ``INTERNET_ACCESS=never`` a host that isn't local as written
   (:func:`domovoi.egress.is_local_host`) is refused with no DNS lookup.
   Otherwise the name is resolved once and classed by
   :func:`domovoi.net_safety.is_public_address` (the one address rule):
   every address home-network = LOCAL, every address public = internet
   (refused under ``never``), a mix = refused. The first address is
   pinned with ``http.curloptResolve``; redirects, packfile URIs and
   bundle URIs are off, so git connects nowhere else.
4. Which ref (:func:`_resolve_ref`): ``ls-remote`` must show the link's
   ref as a branch or a tag of that repository (no pull-request heads, no
   bare commit ids); no ref = the repo's default branch.
5. Fetch (:func:`fetch_archive`): a fresh bare repo (``--template=``,
   ``--git-dir`` on every call), ``git fetch --depth 1`` of that full ref
   name, the commit checked against the one ``ls-remote`` named, object
   sizes read from their headers (``cat-file --batch-check``) and held to
   the plugin limits before anything is unpacked, then ``git archive
   --format=zip`` with our own ``info/attributes`` cancelling the tree's
   ``export-ignore``, ``export-subst``, ``ident``, ``eol``, ``text``,
   ``working-tree-encoding`` and ``filter``. No checkout, no ``.git`` in
   the result; the zip goes to the installer's ordinary ``stage_zip``,
   which refuses link entries, case collisions and bad names. What is
   trusted is that STAGED content (it is what is hashed and shown); the
   commit is shown beside it as where it came from.

Every run: an environment built from nothing (no proxy variable, no user
or system config, no prompt, no askpass, no LFS), the ``-c`` options of
:func:`hardening_config`, ``--`` before every URL and ref, the work
folder's size measured on disk while git runs, a time cap that kills the
whole process tree, a cap on what git may print, and git's error text
never shown or logged (it carries the remote's words): fixed sentences
only.

Design note: design-notes/1.6.0/PLUGIN-SOURCES.md (outside the repo);
docs/SECURITY_PRIVACY.md and docs/INTERNET.md, "Plugins from a git link".
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from domovoi import egress, net_safety

log = logging.getLogger(__name__)

MIN_GIT_VERSION = (2, 37)
FETCH_TIMEOUT_SEC = 120.0
LS_REMOTE_TIMEOUT_SEC = 30.0
ARCHIVE_TIMEOUT_SEC = 60.0
LOCAL_STEP_TIMEOUT_SEC = 30.0
LS_REMOTE_MAX_BYTES = 1024 * 1024
OBJECT_LIST_MAX_BYTES = 4 * 1024 * 1024
STDERR_KEEP_BYTES = 4096
MAX_TAGS = 5000
MAX_REF_LEN = 200
MAX_URL_LEN = 2048
POLL_SEC = 0.1
CHECK_ALL_DEADLINE_SEC = 300.0
WORKDIR_SWEEP_AGE_SEC = 3600.0

KNOWN_HOSTS: dict[str, str] = {
    "github.com": "GitHub", "gitlab.com": "GitLab", "codeberg.org": "Codeberg",
}

LOGIN_SENTENCE = "This repo needs a login; Domovoi can install only from public repos for now."
NO_GIT_SENTENCE = "git isn't installed on this house."
CREDENTIALS_SENTENCE = (
    "A link with a user name or password in it can't be used; Domovoi can "
    "install only from public repos for now."
)
UNKNOWN_HOST_LABEL = (
    "Domovoi doesn't know this host. Install only from people you trust: the "
    "plugin's code runs on your house."
)
LAN_LABEL = (
    "This repo is on your home network ({host}). Install only code you trust: "
    "it runs on your house."
)
TAG_MOVED_SENTENCE = (
    "The tag {tag} now points to a different commit than the one installed. "
    "Someone changed the repo after you installed."
)
NOT_BRANCH_OR_TAG_SENTENCE = (
    "That link names no branch or tag of the repo. Domovoi installs only a "
    "branch or a tag (not a pull request or a bare commit)."
)

#: Where git may be, by absolute path: never looked up through PATH.
GIT_CANDIDATES: tuple[str, ...] = (
    ("C:/Program Files/Git/cmd/git.exe", "C:/Program Files/Git/mingw64/bin/git.exe")
    if sys.platform == "win32"
    else ("/usr/bin/git", "/bin/git", "/usr/local/bin/git", "/opt/homebrew/bin/git")
)

_SHA = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_REF_CHARS = re.compile(r"\A[A-Za-z0-9._/+-]+\Z")
_PATH = re.compile(r"\A(?:/[A-Za-z0-9._~+-]+)+\Z")
_HOST = re.compile(r"\A[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\Z")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class GitSourceError(ValueError):
    """A refusal with a code and a plain sentence (the installer turns it
    into its usual ``InstallError`` envelope)."""

    def __init__(self, code: str, message: str, *, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


# ─── the link ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Source:
    url: str              # rebuilt: https://host[:port]/path, no ref
    host: str             # lower-case ASCII (punycode), no brackets
    port: int
    path: str
    ref: str | None

    @property
    def display(self) -> str:
        return self.url.removeprefix("https://")


def valid_ref_name(ref: Any) -> bool:
    """A branch or tag name from an allow-list of characters (letters,
    digits, ``. _ / + -``), short, and shaped the way git accepts: no
    ``..``, no leading ``-`` or ``/``, no trailing ``/``, ``.`` or
    ``.lock``, no empty segment or segment starting with ``.``."""
    if not isinstance(ref, str) or not ref or len(ref) > MAX_REF_LEN:
        return False
    if not _REF_CHARS.match(ref) or ".." in ref:
        return False
    if ref.startswith(("-", "/")) or ref.endswith(("/", ".", ".lock")):
        return False
    return all(seg and not seg.startswith(".") for seg in ref.split("/"))


def _bad(message: str = "expected https://<host>/<path>[@branch or tag]") -> GitSourceError:
    return GitSourceError("source_url_invalid", message)


def _ascii_host(raw: str) -> str:
    host = raw.lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or host.startswith("-") or "%" in host:
        raise _bad()
    if ":" in host:  # an IPv6 literal, no zone id
        try:
            ip = ipaddress.IPv6Address(host)
        except ValueError:
            raise _bad() from None
        if str(ip) != host:
            raise _bad("write the address in its usual form")
        return host
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            raise _bad() from None
    literal = net_safety.parse_ip_literal(host)
    if literal is not None and str(literal) != host:
        raise _bad("write the address in its usual form (like 192.168.1.20)")
    if literal is None and not _HOST.match(host):
        raise _bad()
    return host


def parse_source(url: Any) -> Source:
    """Read a plugin link and rebuild it from its parts. Raises
    :class:`GitSourceError`. The link is never echoed back in an error (it
    could carry a secret)."""
    if not isinstance(url, str):
        raise _bad()
    text = url.strip(" ")
    if not text or len(text) > MAX_URL_LEN:
        raise _bad()
    if _CONTROL.search(text) or " " in text or "\\" in text:
        raise _bad("the link has a space, backslash, line break or control character in it")
    if text.startswith("-"):
        raise _bad()
    if not text.lower().startswith("https://"):
        raise _bad("only https:// links can be installed")
    if "?" in text or "#" in text:
        raise _bad("the link can't have a ? or # part")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise _bad() from None
    if parts.scheme.lower() != "https":
        raise _bad("only https:// links can be installed")
    if "@" in parts.netloc:
        raise GitSourceError("source_url_credentials", CREDENTIALS_SENTENCE)
    if port == 0:
        raise _bad("port 0 can't be used")
    netloc_host = parts.netloc.rsplit(":", 1)[0] if port is not None else parts.netloc
    if "%" in netloc_host:
        raise _bad()
    host = _ascii_host(parts.hostname or "")
    path, ref = parts.path, None
    if path.count("@") > 1:
        raise _bad()
    if "@" in path:
        path, ref = path.split("@", 1)
        if not valid_ref_name(ref):
            raise _bad("that branch or tag name can't be used")
    path = path.rstrip("/")
    if not _PATH.match(path) or any(s in (".", "..") or s.startswith("-") for s in path.split("/")[1:]):
        raise _bad()
    host_text = f"[{host}]" if ":" in host else host
    netloc = host_text if port in (None, 443) else f"{host_text}:{port}"
    return Source(f"https://{netloc}{path}", host, port if port is not None else 443, path, ref)


def parse_source_ref(source_ref: Any) -> tuple[Source, str | None] | None:
    """A git install's stored ``source_ref`` (``<url>@<ref>#<commit>``):
    the link and the commit installed, or None when it doesn't parse back
    exactly."""
    if not isinstance(source_ref, str):
        return None
    commit = None
    text = source_ref
    if "#" in text:
        text, commit = text.split("#", 1)
        if not _SHA.match(commit):
            return None
    try:
        src = parse_source(text)
    except GitSourceError:
        return None
    if f"{src.url}@{src.ref}" != text and src.url != text:
        return None
    return src, commit


def format_source_ref(src: Source, ref: str, commit: str) -> str:
    return f"{src.url}@{ref}#{commit}"


# ─── where the host is (the egress decision) ────────────────────────────


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    addresses: tuple[str, ...]
    local: bool
    pin: str | None           # the http.curloptResolve value, None for an IP literal
    label_kind: str           # "known" | "lan" | "unknown"
    label: str


def host_label(host: str, local: bool) -> tuple[str, str]:
    """The trust screen's line, decided by the rebuilt host exactly."""
    if local:
        return "lan", LAN_LABEL.format(host=host)
    if host in KNOWN_HOSTS:
        return "known", f"From {KNOWN_HOSTS[host]}"
    return "unknown", UNKNOWN_HOST_LABEL


def _unusable(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    inner = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    return any(a is not None and (a.is_unspecified or a.is_multicast) for a in (ip, inner))


def internet_off_error() -> GitSourceError:
    return GitSourceError("internet_off", egress.TURNED_OFF_REASON, status=409)


def resolve_target(src: Source) -> Target:
    """The egress decision for ``src`` (blocking: it may resolve a name).
    Raises :class:`GitSourceError`; ``internet_off`` under ``never`` for a
    host that isn't on this network, before any lookup when the host as
    written isn't local."""
    never = egress.internet_turned_off()
    if never and not egress.is_local_host(src.host):
        egress.log_refusal(f"plugin git source {src.host}")
        raise internet_off_error()
    literal = net_safety.parse_ip_literal(src.host)
    addrs = [literal] if literal is not None else net_safety.resolve_host(src.host)
    if not addrs:
        raise GitSourceError("source_unreachable", f"Domovoi couldn't find {src.host} on the network.")
    if any(_unusable(a) for a in addrs):
        raise GitSourceError("source_bad_address",
                             f"{src.host} doesn't name a machine Domovoi can fetch from.")
    public = [net_safety.is_public_address(a) for a in addrs]
    if any(public) and not all(public):
        raise GitSourceError(
            "source_mixed_addresses",
            f"{src.host} answers with both home-network and internet addresses, so "
            "Domovoi can't tell where it is. Use an address that is only one or the other.")
    local = not any(public)
    if never and not local:
        egress.log_refusal(f"plugin git source {src.host}")
        raise internet_off_error()
    pin = None
    if literal is None:
        first = addrs[0]
        addr = f"[{first}]" if first.version == 6 else str(first)
        pin = f"{src.host}:{src.port}:{addr}"
    kind, label = host_label(src.host, local)
    return Target(src.host, src.port, tuple(str(a) for a in addrs), local, pin, kind, label)


# ─── git itself ─────────────────────────────────────────────────────────

_VERSION = re.compile(r"git version (\d+)\.(\d+)")
_version_cache: dict[str, tuple[int, int]] = {}


def find_git() -> str | None:
    for path in GIT_CANDIDATES:
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def require_git() -> str:
    """git's absolute path, checked once per path for 2.37 or newer."""
    git = find_git()
    if not git:
        raise GitSourceError("git_missing", NO_GIT_SENTENCE, status=503)
    ver = _version_cache.get(git)
    if ver is None:
        try:
            out = subprocess.run(
                [git, "--version"], capture_output=True, timeout=10,
                env=_base_env(git), check=False,
            ).stdout.decode("utf-8", "replace")
        except (OSError, subprocess.SubprocessError):
            raise GitSourceError("git_missing", NO_GIT_SENTENCE, status=503) from None
        m = _VERSION.search(out)
        ver = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        _version_cache[git] = ver
    if ver < MIN_GIT_VERSION:
        raise GitSourceError(
            "git_too_old",
            f"The git on this house is too old ({ver[0]}.{ver[1]}); Domovoi needs "
            f"{MIN_GIT_VERSION[0]}.{MIN_GIT_VERSION[1]} or newer to fetch plugins safely.",
            status=503,
        )
    return git


def _base_env(git: str) -> dict[str, str]:
    """PATH from fixed system folders and git's own, nothing else."""
    if sys.platform == "win32":
        root = os.environ.get("SYSTEMROOT", "C:/Windows")
        env = {"PATH": os.pathsep.join([os.path.dirname(git), f"{root}/System32"]),
               "SYSTEMROOT": root}
        for k in ("TEMP", "TMP"):
            if k in os.environ:
                env[k] = os.environ[k]
    else:
        env = {"PATH": "/usr/bin:/bin"}
        if os.path.dirname(git) not in ("/usr/bin", "/bin"):
            env["PATH"] = f"{os.path.dirname(git)}:/usr/bin:/bin"
    env.update({"LC_ALL": "C", "LANG": "C"})
    return env


def git_env(git: str, home: Path, base: Path) -> dict[str, str]:
    """The environment every git run gets: built from nothing, so no proxy
    variable, credential or config of the service user's travels in."""
    env = _base_env(git)
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CEILING_DIRECTORIES": str(base),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
    })
    return env


#: Every ``-c`` option, in order (the pin is added per run).
HARDENING: tuple[tuple[str, str], ...] = (
    ("credential.helper", ""),
    ("core.askPass", ""),
    ("http.emptyAuth", "false"),
    ("protocol.allow", "never"),
    ("protocol.https.allow", "always"),
    ("http.followRedirects", "false"),
    ("http.proxy", ""),
    ("http.sslVerify", "true"),
    ("fetch.uriProtocols", ""),
    ("transfer.bundleURI", "false"),
    ("core.hooksPath", "<hooks>"),
    ("core.fsmonitor", "false"),
    ("core.symlinks", "false"),
    ("core.protectHFS", "true"),
    ("core.protectNTFS", "true"),
    ("transfer.fsckObjects", "true"),
    ("fetch.fsckObjects", "true"),
    ("submodule.recurse", "false"),
    ("fetch.recurseSubmodules", "false"),
    ("gc.auto", "0"),
    ("maintenance.auto", "false"),
    ("fetch.writeCommitGraph", "false"),
    ("pack.threads", "1"),
    ("core.bigFileThreshold", "1m"),
    ("fetch.unpackLimit", "1"),
    ("core.packedGitLimit", "256m"),
    ("core.packedGitWindowSize", "32m"),
    ("core.deltaBaseCacheLimit", "16m"),
)

#: The address space a git process may use (Linux, set right after it
#: starts; its children inherit it).
GIT_ADDRESS_SPACE_BYTES = 2 * 1024 * 1024 * 1024


def hardening_config(hooks_dir: Path, pin: str | None) -> list[str]:
    """The ``-c`` options on every git command line."""
    argv: list[str] = []
    for k, v in HARDENING:
        argv += ["-c", f"{k}={str(hooks_dir) if v == '<hooks>' else v}"]
    if pin:
        argv += ["-c", f"http.curloptResolve={pin}"]
    return argv


@dataclass
class GitRun:
    returncode: int
    stdout: bytes
    stderr: str       # capped, control characters removed: never shown or logged


def _dir_size(root: Path) -> int:
    total = 0
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(Path(e.path))
                        else:
                            # os.stat, not the entry's cached size: on
                            # Windows the folder listing lags a file
                            # that is still being written.
                            total += os.stat(e.path, follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _kill_tree(p: subprocess.Popen) -> None:
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)],
                       capture_output=True, check=False)
    else:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        p.kill()
    except OSError:
        pass
    try:
        p.wait(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover
        pass


def _limit_memory(pid: int) -> None:
    """Hold a git process to :data:`GIT_ADDRESS_SPACE_BYTES` (Linux). Set
    with ``prlimit`` from this thread (a ``preexec_fn`` is unsafe in a
    threaded process); the moment before it lands, git is still reading
    its own arguments."""
    if not sys.platform.startswith("linux"):
        return
    try:
        import resource

        resource.prlimit(pid, resource.RLIMIT_AS,
                         (GIT_ADDRESS_SPACE_BYTES, GIT_ADDRESS_SPACE_BYTES))
    except (OSError, ValueError, AttributeError) as e:
        log.warning("plugin git: memory limit not set (%s)", type(e).__name__)


def _exec(argv: list[str], env: dict[str, str], cwd: Path, *, timeout: float,
          watch_dir: Path, max_bytes: int, max_stdout: int) -> GitRun:
    """Run one git command: stdout and stderr to files in ``cwd``, the
    size of ``watch_dir`` and of stdout measured while it runs, the whole
    process tree killed past either cap or the time cap. The one place a
    git process starts (tests wrap it)."""
    out_path, err_path = cwd / ".git-out", cwd / ".git-err"
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                             env=env, cwd=str(cwd), **kwargs)
        _limit_memory(p.pid)
        deadline = time.monotonic() + timeout
        try:
            while p.poll() is None:
                if time.monotonic() > deadline:
                    _kill_tree(p)
                    raise GitSourceError(
                        "source_timeout", "The repo took too long to answer, so Domovoi stopped.")
                if _dir_size(watch_dir) > max_bytes:
                    _kill_tree(p)
                    raise GitSourceError(
                        "source_too_large",
                        f"The repo is bigger than the plugin size limit ({max_bytes // (1024 * 1024)} MB), "
                        "so Domovoi stopped fetching it.")
                if out_path.stat().st_size > max_stdout or err_path.stat().st_size > max_stdout:
                    _kill_tree(p)
                    raise GitSourceError(
                        "source_answer_too_large", "The repo's answer was too long to read.")
                time.sleep(POLL_SEC)
        except BaseException:
            if p.poll() is None:
                _kill_tree(p)
            raise
    if out_path.stat().st_size > max_stdout:
        raise GitSourceError("source_answer_too_large", "The repo's answer was too long to read.")
    stdout = out_path.read_bytes()
    with open(err_path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - STDERR_KEEP_BYTES))
        stderr = _CONTROL.sub(" ", f.read().decode("utf-8", "replace"))
    out_path.unlink(missing_ok=True)
    err_path.unlink(missing_ok=True)
    return GitRun(p.returncode, stdout, stderr)


_LOGIN_MARKERS = (
    "terminal prompts disabled", "could not read username", "could not read password",
    "authentication failed", "returned error: 401", "returned error: 403",
    "access denied", "authentication required",
)


def _failure(stderr: str) -> GitSourceError:
    """A fixed sentence for git's failure: its own text (the remote's
    words included) is never shown or logged."""
    low = stderr.lower()
    if any(m in low for m in _LOGIN_MARKERS):
        return GitSourceError("source_needs_login", LOGIN_SENTENCE)
    if "returned error: 30" in low or "redirect" in low:
        return GitSourceError(
            "source_redirected",
            "The repo's address sends Domovoi somewhere else; use the repo's own address.")
    if "fsck" in low or "bad object" in low:
        return GitSourceError("source_bad_objects", "The repo sent data that failed git's own checks.")
    if "certificate" in low or "ssl" in low:
        return GitSourceError(
            "source_certificate",
            "The repo's https certificate couldn't be checked, so Domovoi didn't connect.")
    return GitSourceError("source_fetch_failed", "Domovoi couldn't fetch that link as a public git repo.")


def _workdir_root() -> Path:
    """Under the service user's own ``~/.domovoi/plugins`` (never a shared
    temp folder another account could prepare)."""
    from domovoi.plugins_runtime import installer

    return installer.staging_root().parent / ".git-work"


def _safe_root() -> Path:
    """The work root, made 0700 if missing, and refused when it is a link,
    not a folder, someone else's, or open to others (POSIX)."""
    root = _workdir_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    try:
        root.mkdir(mode=0o700)
    except FileExistsError:
        pass
    st = os.lstat(root)
    bad = None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        bad = "isn't a plain folder"
    elif os.name == "posix":
        if st.st_uid != os.getuid():
            bad = "belongs to another account"
        elif st.st_mode & 0o077:
            bad = "is open to other accounts"
    if bad:
        log.error("plugin git: the work folder %s %s; refusing to use it", root, bad)
        raise GitSourceError(
            "source_workdir_unsafe",
            "Domovoi's work folder for git isn't safe to use; see the server log.", status=503)
    return root


def sweep_workdirs(max_age: float = WORKDIR_SWEEP_AGE_SEC) -> int:
    """Remove work folders older than ``max_age`` (a killed core's
    leftovers). Runs before every new one; returns how many went."""
    root = _workdir_root()
    gone = 0
    try:
        if stat.S_ISLNK(os.lstat(root).st_mode):
            return 0
        entries = list(os.scandir(root))
    except OSError:
        return 0
    now = time.time()
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False) and now - e.stat().st_mtime >= max_age:
                _rmtree(Path(e.path))
                gone += 1
        except OSError:
            continue
    return gone


def sweep_at_start() -> None:
    """At core start, before routes serve: no git runs yet, so every work
    folder left is a stopped or killed core's. Never raises."""
    try:
        n = sweep_workdirs(max_age=0)
    except Exception as e:  # noqa: BLE001 - a sweep must not stop the start
        log.warning("plugin git: work folders not swept (%s)", type(e).__name__)
        return
    if n:
        log.info("plugin git: removed %d work folder(s) left from before", n)


def _rmtree(path: Path) -> None:
    def retry(func: Any, p: str, _exc: Any) -> None:
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:  # pragma: no cover
        shutil.rmtree(path, onerror=retry)


class Workdir:
    """A fresh temp folder: an empty HOME, an empty hooks folder and a bare
    repo made with ``--template=`` that every call names with
    ``--git-dir``. Removed on every way out (a kill included); anything a
    killed core left is swept before the next one."""

    def __init__(self, target: Target | None) -> None:
        self.target = target

    def __enter__(self) -> "Workdir":
        sweep_workdirs()
        root = _safe_root()
        self.base = Path(tempfile.mkdtemp(prefix="w-", dir=root))
        try:
            self.home = self.base / "home"
            self.hooks = self.base / "hooks"
            self.repo = self.base / "repo.git"
            self.home.mkdir()
            self.hooks.mkdir()
            r = self.run(["init", "--bare", "--quiet", "--template="], timeout=LOCAL_STEP_TIMEOUT_SEC)
            if r.returncode != 0 or not (self.repo / "HEAD").is_file():
                raise GitSourceError("source_fetch_failed", "git couldn't make a work folder.")
            (self.repo / "info").mkdir(exist_ok=True)
            (self.repo / "info" / "attributes").write_text(_NEUTRAL_ATTRIBUTES, encoding="utf-8")
        except BaseException:
            _rmtree(self.base)
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        _rmtree(self.base)

    def run(self, args: list[str], *, timeout: float, watch_dir: Path | None = None,
            max_bytes: int | None = None, max_stdout: int = LS_REMOTE_MAX_BYTES) -> GitRun:
        return run_git(self, args, timeout=timeout, watch_dir=watch_dir,
                       max_bytes=max_bytes, max_stdout=max_stdout)


def run_git(work: Workdir, args: list[str], *, timeout: float,
            watch_dir: Path | None = None, max_bytes: int | None = None,
            max_stdout: int = LS_REMOTE_MAX_BYTES) -> GitRun:
    """``git --git-dir=<work repo> <hardening> <args>`` (see :func:`_exec`)."""
    from domovoi.plugins_runtime import installer

    git = require_git()
    pin = work.target.pin if work.target else None
    argv = [git, f"--git-dir={work.repo}", *hardening_config(work.hooks, pin), *args]
    return _exec(
        argv, git_env(git, work.home, work.base), work.base, timeout=timeout,
        watch_dir=watch_dir or work.base,
        max_bytes=max_bytes if max_bytes is not None else installer.MAX_ZIP_BYTES,
        max_stdout=max_stdout,
    )


# ─── which ref ──────────────────────────────────────────────────────────


def _ls_lines(out: bytes) -> list[tuple[str, str]]:
    rows = []
    for line in out.decode("utf-8", "replace").splitlines():
        left, sep, name = line.partition("\t")
        if sep:
            rows.append((left, name))
    return rows


def _resolve_ref(w: Workdir, src: Source) -> tuple[str, str, str]:
    """(full ref name, short name, commit) for ``src``'s ref: a branch or
    a tag of that repository, the default branch when the link names none.
    A tag wins over a branch of the same name; an annotated tag's commit is
    its peeled ``^{}`` line."""
    if src.ref is None:
        r = w.run(["ls-remote", "--symref", "--", src.url, "HEAD"], timeout=LS_REMOTE_TIMEOUT_SEC)
        if r.returncode != 0:
            raise _failure(r.stderr)
        head, commit = None, None
        for left, name in _ls_lines(r.stdout):
            if name == "HEAD" and left.startswith("ref: refs/heads/"):
                head = left[len("ref: refs/heads/"):]
            elif name == "HEAD" and _SHA.match(left):
                commit = left
        if not head or not valid_ref_name(head) or not commit:
            raise GitSourceError("source_ref_missing", "The repo has no default branch Domovoi can use.")
        return f"refs/heads/{head}", head, commit
    ref = src.ref
    r = w.run(["ls-remote", "--", src.url, f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}",
               f"refs/heads/{ref}"], timeout=LS_REMOTE_TIMEOUT_SEC)
    if r.returncode != 0:
        raise _failure(r.stderr)
    found = {name: left for left, name in _ls_lines(r.stdout) if _SHA.match(left)}
    if f"refs/tags/{ref}" in found:
        return (f"refs/tags/{ref}", ref,
                found.get(f"refs/tags/{ref}^{{}}") or found[f"refs/tags/{ref}"])
    if f"refs/heads/{ref}" in found:
        return f"refs/heads/{ref}", ref, found[f"refs/heads/{ref}"]
    raise GitSourceError("source_ref_not_branch_or_tag", NOT_BRANCH_OR_TAG_SENTENCE)


# ─── fetching a plugin ─────────────────────────────────────────────────


@dataclass
class Fetched:
    data: bytes           # the zip for stage_zip
    commit: str
    ref: str
    ref_kind: str         # "branch" | "tag"
    source: Source
    target: Target

    @property
    def source_ref(self) -> str:
        return format_source_ref(self.source, self.ref, self.commit)

    def preview(self) -> dict[str, Any]:
        """What the trust screen shows about where the code came from (the
        staged content is what is trusted; the commit says where it came
        from)."""
        return {
            "kind": "git",
            "url": self.source.url,
            "host": self.source.host,
            "ref": self.ref,
            "ref_kind": self.ref_kind,
            "commit": self.commit,
            "commit_short": self.commit[:12],
            "label_kind": self.target.label_kind,
            "label": self.target.label,
        }


# Our own repo's attributes outrank the fetched tree's .gitattributes: the
# archive is the commit's tree as stored, nothing left out or rewritten.
_NEUTRAL_ATTRIBUTES = (
    "* -export-ignore -export-subst -ident -eol -text -working-tree-encoding -filter\n"
)


def check_object_sizes(w: Workdir) -> None:
    """Every fetched object's size from its header (``cat-file
    --batch-check``, nothing unpacked to disk), held to the plugin limits
    BEFORE the archive inflates any of them."""
    from domovoi.plugins_runtime import installer

    r = w.run(["cat-file", "--batch-check=%(objecttype) %(objectsize)", "--batch-all-objects"],
              timeout=LOCAL_STEP_TIMEOUT_SEC, max_stdout=OBJECT_LIST_MAX_BYTES)
    if r.returncode != 0:
        raise GitSourceError("source_fetch_failed", "git couldn't list what it fetched.")
    blobs, total = 0, 0
    for line in r.stdout.decode("ascii", "replace").splitlines():
        kind, _, size_text = line.partition(" ")
        if kind != "blob":
            continue
        size = int(size_text) if size_text.isdigit() else installer.MAX_EXTRACTED_BYTES + 1
        blobs += 1
        total += size
        if size > installer.MAX_ZIP_BYTES:
            raise GitSourceError(
                "source_too_large",
                f"A file in the repo is bigger than the plugin size limit "
                f"({installer.MAX_ZIP_BYTES // (1024 * 1024)} MB).")
        if total > installer.MAX_EXTRACTED_BYTES or blobs > installer.MAX_ZIP_ENTRIES:
            raise GitSourceError(
                "source_too_large",
                "The repo's files add up to more than a plugin may hold.")


def check_tree_sizes(w: Workdir, commit: str) -> None:
    """The commit's tree as the archive will write it: every path with its
    blob's size (``ls-tree -r -l``), so one blob named by many paths counts
    once per path. Held to the entry and unpacked limits before ``git
    archive`` reads anything."""
    from domovoi.plugins_runtime import installer

    r = w.run(["ls-tree", "-r", "-l", "-z", "--end-of-options", commit],
              timeout=LOCAL_STEP_TIMEOUT_SEC, max_stdout=OBJECT_LIST_MAX_BYTES)
    if r.returncode != 0:
        raise GitSourceError("source_fetch_failed", "git couldn't list the plugin's files.")
    entries, total = 0, 0
    for item in r.stdout.split(b"\0"):
        if not item:
            continue
        meta, _, _path = item.partition(b"\t")
        fields = meta.split()
        entries += 1
        if len(fields) == 4 and fields[1] == b"blob":
            total += int(fields[3]) if fields[3].isdigit() else installer.MAX_EXTRACTED_BYTES + 1
        if entries > installer.MAX_ZIP_ENTRIES or total > installer.MAX_EXTRACTED_BYTES:
            raise GitSourceError(
                "source_too_large",
                "The repo's files add up to more than a plugin may hold.")


def fetch_archive(src: Source, target: Target) -> Fetched:
    """Blocking: fetch ``src``'s one branch or tag at depth 1 and return
    the commit's tree as a zip. Raises :class:`GitSourceError`."""
    from domovoi.plugins_runtime import installer

    with Workdir(target) as w:
        full_ref, short, want = _resolve_ref(w, src)
        r = w.run(["fetch", "--quiet", "--depth", "1", "--no-tags", "--no-recurse-submodules",
                   "--no-write-fetch-head", "--", src.url, f"+{full_ref}:refs/domovoi/fetched"],
                  timeout=FETCH_TIMEOUT_SEC)
        if r.returncode != 0:
            raise _failure(r.stderr)
        r = w.run(["rev-parse", "--verify", "--quiet", "--end-of-options",
                   "refs/domovoi/fetched^{commit}"], timeout=LOCAL_STEP_TIMEOUT_SEC)
        commit = r.stdout.decode("ascii", "replace").strip()
        if r.returncode != 0 or not _SHA.match(commit):
            raise GitSourceError("source_fetch_failed", "The fetched ref isn't a commit.")
        if commit != want:
            raise GitSourceError(
                "source_changed", "The repo changed while Domovoi was fetching it; try again.")
        check_object_sizes(w)
        check_tree_sizes(w, commit)
        out_dir = w.base / "out"
        out_dir.mkdir()
        zip_path = out_dir / "plugin.zip"
        r = w.run(["archive", "--format=zip", "--prefix=plugin/", "-o", str(zip_path),
                   "--end-of-options", commit],
                  timeout=ARCHIVE_TIMEOUT_SEC, watch_dir=out_dir, max_bytes=installer.MAX_ZIP_BYTES)
        if r.returncode != 0 or not zip_path.is_file():
            raise GitSourceError("source_fetch_failed", "git couldn't pack the plugin's files.")
        if zip_path.stat().st_size > installer.MAX_ZIP_BYTES:
            raise GitSourceError("source_too_large", "The plugin is bigger than the size limit.")
        data = zip_path.read_bytes()
    kind = "tag" if full_ref.startswith("refs/tags/") else "branch"
    return Fetched(data, commit, short, kind, src, target)


async def fetch(url: str) -> Fetched:
    """Parse, decide egress, fetch: everything blocking runs in the
    plugins worker thread."""
    from domovoi import executors

    src = parse_source(url)
    if src.host in ("github.com", "www.github.com"):
        # GitHub links take the installer's GitHub path (repository pin,
        # release checksums); never git (installer._route_link).
        raise GitSourceError("github_url_invalid", "Use the GitHub link for a GitHub repo.")
    target = await executors.run("plugins", resolve_target, src)
    return await executors.run("plugins", fetch_archive, src, target)


# ─── what tags a repo has (Check for updates) ───────────────────────────


def parse_ls_remote(out: bytes) -> dict[str, str]:
    """``{tag name: commit}`` from ``git ls-remote --tags`` output, the
    peeled (``^{}``) commit winning for an annotated tag. Names outside the
    ref allow-list (too long, control characters, a leading ``-``) are
    dropped; more than :data:`MAX_TAGS` refuses the answer."""
    tags: dict[str, str] = {}
    peeled: dict[str, str] = {}
    rows = _ls_lines(out)
    if len(rows) > 2 * MAX_TAGS:
        raise GitSourceError("source_answer_too_large", "The repo has too many tags to read.")
    for sha, name in rows:
        if not _SHA.match(sha) or not name.startswith("refs/tags/"):
            continue
        name = name[len("refs/tags/"):]
        is_peeled = name.endswith("^{}")
        if is_peeled:
            name = name[:-3]
        if not valid_ref_name(name):
            continue
        (peeled if is_peeled else tags)[name] = sha
    for name, sha in peeled.items():
        if name in tags:
            tags[name] = sha
    if len(tags) > MAX_TAGS:
        raise GitSourceError("source_answer_too_large", "The repo has too many tags to read.")
    return tags


def list_tags(src: Source, target: Target, *, timeout: float = LS_REMOTE_TIMEOUT_SEC) -> dict[str, str]:
    """Blocking: the repo's tags, no code downloaded."""
    with Workdir(target) as w:
        r = w.run(["ls-remote", "--tags", "--", src.url], timeout=timeout,
                  max_stdout=LS_REMOTE_MAX_BYTES)
        if r.returncode != 0:
            raise _failure(r.stderr)
        return parse_ls_remote(r.stdout)


# ─── the check, on click only ──────────────────────────────────────────

#: slug -> the last answer. In memory: a restart forgets it, and nothing
#: here ever runs by itself (no worker, no timer, no boot check).
RESULTS: dict[str, dict[str, Any]] = {}
_lock: asyncio.Lock | None = None


class CheckRunning(Exception):
    """A check is already running for the house: one at a time."""


def is_git_record(record: Any) -> bool:
    return (getattr(record, "install_source", None) == "git"
            and getattr(record, "status", None) != "uninstalled"
            and not getattr(record, "bundled", False))


def _base(record: Any, src: Source, target: Target | None = None) -> dict[str, Any]:
    """An answer's common part. The host label comes from the same
    resolution as the install's (:func:`resolve_target`); without one (a
    refusal before any lookup) there is none."""
    out = {"slug": record.slug, "repo": src.display, "origin": "git",
           "installed": record.version, "source_ref": record.source_ref,
           "checked_at": time.time()}
    if target is not None:
        out["host_label_kind"] = target.label_kind
    return out


def judge(record: Any, src: Source, installed_commit: str | None,
          tags: dict[str, str], target: Target | None = None) -> dict[str, Any]:
    """The answer for one plugin from its repo's tags (peeled commits):
    decided by commit, newest by semver (pre-releases only for a
    pre-release install)."""
    from domovoi.plugins_runtime.update_check import compare, parse_version, pick_latest

    base = _base(record, src, target)
    installed = parse_version(record.version)
    if installed is None:
        return {**base, "state": "unreachable", "reason": "the installed version isn't x.y.z"}
    out: dict[str, Any] = {**base}
    if (src.ref and installed_commit and src.ref in tags
            and tags[src.ref] != installed_commit):
        out["tag_moved"] = TAG_MOVED_SENTENCE.format(tag=src.ref)
    best = pick_latest(({"tag_name": n} for n in tags), installed)
    if (best is not None and compare(best.version, installed) > 0
            and tags.get(best.tag) != installed_commit):
        return {**out, "state": "update_available", "latest": str(best.version),
                "tag": best.tag, "commit": tags[best.tag],
                "source_url": f"{src.url}@{best.tag}"}
    if "tag_moved" in out:
        return {**out, "state": "tag_moved"}
    return {**out, "state": "up_to_date"}


def check_one(record: Any, *, timeout: float = LS_REMOTE_TIMEOUT_SEC) -> dict[str, Any]:
    """Blocking: one plugin's answer. Never raises."""
    parsed = parse_source_ref(record.source_ref)
    if parsed is None:
        return {"slug": record.slug, "origin": "git", "installed": record.version,
                "source_ref": record.source_ref,
                "state": "unreachable", "reason": "its link can't be read",
                "checked_at": time.time()}
    src, commit = parsed
    target = None
    try:
        target = resolve_target(src)
        tags = list_tags(src, target, timeout=timeout)
    except GitSourceError as e:
        state = "internet_off" if e.code == "internet_off" else "unreachable"
        return {**_base(record, src, target), "state": state, "reason": str(e)}
    except Exception as e:  # noqa: BLE001 - one plugin's check, never the run
        log.warning("plugin %s: git update check failed: %s", record.slug, type(e).__name__)
        return {**_base(record, src, target), "state": "unreachable",
                "reason": "the repo's answer couldn't be read"}
    return judge(record, src, commit, tags, target)


def check_many(records: Iterable[Any], *, deadline_sec: float = CHECK_ALL_DEADLINE_SEC,
               ) -> dict[str, dict[str, Any]]:
    """Blocking: every git plugin in ``records``, one at a time, grouped
    by host, under one overall time limit. Never upgrades anything."""
    todo = [r for r in records if is_git_record(r)]

    def host_of(r: Any) -> str:
        parsed = parse_source_ref(r.source_ref)
        return parsed[0].host if parsed else ""

    todo.sort(key=lambda r: (host_of(r), r.slug))
    end = time.monotonic() + deadline_sec
    out: dict[str, dict[str, Any]] = {}
    for rec in todo:
        left = end - time.monotonic()
        if left <= 1:
            out[rec.slug] = {"slug": rec.slug, "origin": "git", "installed": rec.version,
                             "source_ref": rec.source_ref,
                             "state": "not_checked", "reason": "time ran out",
                             "checked_at": time.time()}
            continue
        out[rec.slug] = check_one(rec, timeout=min(LS_REMOTE_TIMEOUT_SEC, left))
    return out


async def run_checks(records: list[Any], *, only_slug: str | None = None) -> dict[str, dict[str, Any]]:
    """An admin's click: one plugin or all of them. One check runs at a
    time for the house: a second click while one runs raises
    :class:`CheckRunning`."""
    from domovoi import executors

    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    if _lock.locked():
        raise CheckRunning()
    chosen = [r for r in records if only_slug is None or r.slug == only_slug]
    async with _lock:
        found = await executors.run("plugin-checks", check_many, chosen)
    RESULTS.update(found)
    return found


def view(records: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """Each git plugin's last answer, ``not_checked`` until a click."""
    out: dict[str, dict[str, Any]] = {}
    for rec in records:
        if not is_git_record(rec):
            continue
        prior = RESULTS.get(rec.slug)
        if (prior and prior.get("installed") == rec.version
                and prior.get("source_ref") == rec.source_ref):
            out[rec.slug] = dict(prior)
            continue
        parsed = parse_source_ref(rec.source_ref)
        out[rec.slug] = {
            "slug": rec.slug, "origin": "git", "installed": rec.version,
            "repo": parsed[0].display if parsed else None,
            "state": "not_checked",
        }
    return out
