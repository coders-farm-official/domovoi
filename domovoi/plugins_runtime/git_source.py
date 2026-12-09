"""Plugins from any git host: the ONE wrapper every git call goes through.

1.6.0 (owner, 2026-12-09). A plugin link that isn't
``https://github.com/<owner>/<repo>`` (that one keeps the codeload path in
:mod:`domovoi.plugins_runtime.installer`) is fetched with the house's own
``git``, and its update check (**Check for updates**, on click only) asks
``git ls-remote``. Both go through :func:`run_git`, with the same egress
decision, the same pinned address and the same hardening.

What happens, in order:

1. :func:`parse_source` reads the link: ``https://`` only; no user name or
   password, control character, line break, query or fragment; nothing
   that starts with ``-``; the ref after the last ``@`` in the path is
   checked like a git ref name.
2. :func:`require_git`: git on this house, 2.37 or newer (for
   ``http.curloptResolve``; git ignores config keys it doesn't know, so an
   older git is refused, never run unpinned).
3. :func:`resolve_target`, the egress decision, BEFORE git runs. Under
   ``INTERNET_ACCESS=never`` a host that isn't local as written
   (:func:`domovoi.egress.is_local_host`) is refused with no DNS lookup.
   Otherwise the name is resolved once; it is LOCAL only when every
   address is not public by :func:`domovoi.net_safety.is_public_address`
   (the one address rule), and anything else is internet, refused under
   ``never``. The first address is pinned with ``http.curloptResolve``,
   and redirects are off, so no second lookup can move the fetch.
4. Fetch (:func:`fetch_archive`): a fresh bare repo (``--template=``), our
   own ``info/attributes`` cancelling the tree's ``export-ignore`` and
   ``export-subst``, ``git fetch --depth 1`` of the one ref, then ``git
   archive --format=zip`` of the fetched commit. No checkout, no ``.git``
   in the result; the zip goes to the installer's ordinary ``stage_zip``,
   which refuses link entries, case collisions and bad names.

Every run: an environment built from nothing (no proxy variable, no user
or system config, no prompt, no askpass, no LFS), the ``-c`` options of
:func:`hardening_config`, ``--`` before every URL and ref, the work
folder's size measured on disk while git runs (killed past
:data:`installer.MAX_ZIP_BYTES`), a time cap that kills the whole process
tree, and a cap on what ``ls-remote`` may print.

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
MAX_TAGS = 5000
MAX_REF_LEN = 200
MAX_URL_LEN = 2048
POLL_SEC = 0.1
CHECK_ALL_DEADLINE_SEC = 300.0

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

_SHA = re.compile(r"\A[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_CONTROL = re.compile(r"[\x00-\x20\x7f]")
_REF_BAD = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]")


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
    url: str              # https://host[:port]/path, no ref
    host: str             # lower case, no brackets
    port: int
    path: str
    ref: str | None

    @property
    def display(self) -> str:
        return self.url.removeprefix("https://")


def valid_ref_name(ref: Any) -> bool:
    """A branch or tag name the way git would accept it, and short: no
    control characters, spaces, ``~^:?*[\\``, ``..``, ``@{``, leading
    ``-`` or ``/``, trailing ``/``, ``.`` or ``.lock``, no empty segment
    or segment starting with ``.``."""
    if not isinstance(ref, str) or not ref or len(ref) > MAX_REF_LEN:
        return False
    if ref.startswith(("-", "/")) or ref.endswith(("/", ".", ".lock")):
        return False
    if _REF_BAD.search(ref) or ".." in ref or "@{" in ref or ref == "@":
        return False
    return all(seg and not seg.startswith(".") for seg in ref.split("/"))


def _bad(message: str = "expected https://<host>/<path>[@ref]") -> GitSourceError:
    return GitSourceError("source_url_invalid", message)


def parse_source(url: Any) -> Source:
    """Read a plugin link. Raises :class:`GitSourceError`. The URL is never
    echoed back in an error (it could carry a secret)."""
    if not isinstance(url, str):
        raise _bad()
    text = url.strip()
    if not text or len(text) > MAX_URL_LEN:
        raise _bad()
    if _CONTROL.search(text):
        raise _bad("the link has a space, line break or control character in it")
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
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise GitSourceError("source_url_credentials", CREDENTIALS_SENTENCE)
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or host.startswith("-") or "%" in host:
        raise _bad()
    literal = net_safety.parse_ip_literal(host)
    if literal is not None and str(literal) != host:
        raise _bad("write the address in its usual form (like 192.168.1.20)")
    path, ref = parts.path, None
    if "@" in path:
        path, ref = path.rsplit("@", 1)
        if not valid_ref_name(ref):
            raise _bad("that branch or tag name can't be used")
    path = path.rstrip("/")
    segs = path.split("/")[1:]
    if not segs or any(s in ("", ".", "..") or s.startswith("-") for s in segs):
        raise _bad()
    host_text = f"[{host}]" if ":" in host else host
    netloc = host_text if port in (None, 443) else f"{host_text}:{port}"
    return Source(f"https://{netloc}{path}", host, port or 443, path, ref)


def parse_source_ref(source_ref: Any) -> tuple[Source, str | None] | None:
    """A git install's stored ``source_ref`` (``<url>@<ref>#<commit>``):
    the link and the commit installed. None when it can't be read."""
    if not isinstance(source_ref, str):
        return None
    commit = None
    text = source_ref
    if "#" in text:
        text, commit = text.rsplit("#", 1)
        if not _SHA.match(commit):
            return None
    try:
        return parse_source(text), commit
    except GitSourceError:
        return None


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
    if local:
        return "lan", LAN_LABEL.format(host=host)
    if host in KNOWN_HOSTS:
        return "known", f"From {KNOWN_HOSTS[host]}"
    return "unknown", UNKNOWN_HOST_LABEL


def _unusable(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    inner = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    for a in (ip, inner):
        if a is not None and (a.is_unspecified or a.is_multicast):
            return True
    return False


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
        raise GitSourceError("source_bad_address", f"{src.host} doesn't name a machine Domovoi can fetch from.")
    local = all(not net_safety.is_public_address(a) for a in addrs)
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


def require_git() -> str:
    """The git binary's path, checked once per path for 2.37 or newer."""
    git = shutil.which("git")
    if not git:
        raise GitSourceError("git_missing", NO_GIT_SENTENCE, status=503)
    ver = _version_cache.get(git)
    if ver is None:
        try:
            out = subprocess.run(
                [git, "--version"], capture_output=True, timeout=10,
                env=_base_env(), check=False,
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


def _base_env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C", "LANG": "C"}
    if sys.platform == "win32":
        for k in ("SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP"):
            if k in os.environ:
                env[k] = os.environ[k]
    return env


def git_env(home: Path) -> dict[str, str]:
    """The environment every git run gets: built from nothing, so no proxy
    variable, credential or config of the service user's travels in."""
    env = _base_env()
    env.update({
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "",
        "SSH_ASKPASS": "",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
    })
    return env


def hardening_config(hooks_dir: Path, pin: str | None) -> list[str]:
    """The ``-c`` options on every git command line."""
    pairs = [
        ("credential.helper", ""),
        ("core.askPass", ""),
        ("protocol.allow", "never"),
        ("protocol.https.allow", "always"),
        ("http.followRedirects", "false"),
        ("http.proxy", ""),
        ("http.sslVerify", "true"),
        ("core.hooksPath", str(hooks_dir)),
        ("core.fsmonitor", "false"),
        ("core.symlinks", "false"),
        ("core.protectHFS", "true"),
        ("core.protectNTFS", "true"),
        ("transfer.fsckObjects", "true"),
        ("fetch.fsckObjects", "true"),
        ("submodule.recurse", "false"),
        ("fetch.recurseSubmodules", "false"),
    ]
    if pin:
        pairs.append(("http.curloptResolve", pin))
    argv: list[str] = []
    for k, v in pairs:
        argv += ["-c", f"{k}={v}"]
    return argv


@dataclass
class GitRun:
    returncode: int
    stdout: bytes
    stderr: str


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
                            total += e.stat(follow_symlinks=False).st_size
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


def _exec(argv: list[str], env: dict[str, str], cwd: Path, *, timeout: float,
          watch_dir: Path, max_bytes: int, max_stdout: int) -> GitRun:
    """Run one git command: stdout and stderr to files in ``cwd``, the
    size of ``watch_dir`` and of stdout measured while it runs, the whole
    process tree killed past either cap or the time cap. The one place a
    git process starts (tests replace it)."""
    out_path, err_path = cwd / ".git-out", cwd / ".git-err"
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                             env=env, cwd=str(cwd), **kwargs)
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
                if out_path.stat().st_size > max_stdout:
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
    stderr = err_path.read_bytes()[-4096:].decode("utf-8", "replace")
    out_path.unlink(missing_ok=True)
    err_path.unlink(missing_ok=True)
    return GitRun(p.returncode, stdout, stderr)


_LOGIN_MARKERS = (
    "terminal prompts disabled", "could not read username", "could not read password",
    "authentication failed", "returned error: 401", "returned error: 403",
    "access denied", "authentication required",
)


def _failure(stderr: str, ref: str | None) -> GitSourceError:
    low = stderr.lower()
    if any(m in low for m in _LOGIN_MARKERS):
        return GitSourceError("source_needs_login", LOGIN_SENTENCE)
    if "couldn't find remote ref" in low or "could not find remote ref" in low:
        return GitSourceError("source_ref_missing", f"The repo has no branch or tag named {ref}.")
    if "returned error: 30" in low or "redirect" in low:
        return GitSourceError(
            "source_redirected",
            "The repo's address sends Domovoi somewhere else; use the repo's own address.")
    if "fsck" in low or "bad object" in low:
        return GitSourceError("source_bad_objects", "The repo sent data that failed git's own checks.")
    return GitSourceError("source_fetch_failed", "Domovoi couldn't fetch that link as a public git repo.")


class _Workdir:
    """A fresh temp folder with an empty HOME and an empty hooks folder,
    removed afterwards (read-only pack files included)."""

    def __enter__(self) -> "_Workdir":
        self.base = Path(tempfile.mkdtemp(prefix="domovoi-git-"))
        self.home = self.base / "home"
        self.hooks = self.base / "hooks"
        self.home.mkdir()
        self.hooks.mkdir()
        return self

    def __exit__(self, *exc: Any) -> None:
        def onerror(func: Any, path: str, _exc: Any) -> None:
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
            except OSError:
                pass

        shutil.rmtree(self.base, onerror=onerror)


def run_git(work: _Workdir, target: Target | None, args: list[str], *, timeout: float,
            watch_dir: Path | None = None, max_bytes: int | None = None,
            max_stdout: int = LS_REMOTE_MAX_BYTES) -> GitRun:
    """``git <hardening> <args>`` in ``work`` (see :func:`_exec`)."""
    from domovoi.plugins_runtime import installer

    git = require_git()
    argv = [git, *hardening_config(work.hooks, target.pin if target else None), *args]
    return _exec(
        argv, git_env(work.home), work.base, timeout=timeout,
        watch_dir=watch_dir or work.base,
        max_bytes=max_bytes if max_bytes is not None else installer.MAX_ZIP_BYTES,
        max_stdout=max_stdout,
    )


# ─── fetching a plugin ─────────────────────────────────────────────────


@dataclass
class Fetched:
    data: bytes           # the zip for stage_zip
    commit: str
    ref: str
    source: Source
    target: Target

    @property
    def source_ref(self) -> str:
        return f"{self.source.url}@{self.ref}#{self.commit}"

    def preview(self) -> dict[str, Any]:
        """What the trust screen shows about where the code came from."""
        return {
            "kind": "git",
            "url": self.source.url,
            "host": self.source.host,
            "ref": self.ref,
            "commit": self.commit,
            "commit_short": self.commit[:12],
            "label_kind": self.target.label_kind,
            "label": self.target.label,
        }


# Our own repo's attributes outrank the fetched tree's .gitattributes: the
# archive is the commit's tree, nothing left out, nothing rewritten.
_NEUTRAL_ATTRIBUTES = "* -export-ignore -export-subst\n"


def fetch_archive(src: Source, target: Target) -> Fetched:
    """Blocking: fetch ``src``'s one ref (its default branch when none) at
    depth 1 and return the commit's tree as a zip. Raises
    :class:`GitSourceError`."""
    from domovoi.plugins_runtime import installer

    ref = src.ref or "HEAD"
    with _Workdir() as w:
        repo = w.base / "repo.git"
        r = run_git(w, target, ["init", "--bare", "--quiet", "--template=", "--", str(repo)],
                    timeout=LOCAL_STEP_TIMEOUT_SEC)
        if r.returncode != 0:
            raise GitSourceError("source_fetch_failed", "git couldn't make a work folder.")
        (repo / "info").mkdir(exist_ok=True)
        (repo / "info" / "attributes").write_text(_NEUTRAL_ATTRIBUTES, encoding="utf-8")
        r = run_git(w, target, [
            "-C", str(repo), "fetch", "--quiet", "--depth", "1", "--no-tags",
            "--no-recurse-submodules", "--", src.url, ref,
        ], timeout=FETCH_TIMEOUT_SEC)
        if r.returncode != 0:
            raise _failure(r.stderr, ref)
        r = run_git(w, target, [
            "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options",
            "FETCH_HEAD^{commit}",
        ], timeout=LOCAL_STEP_TIMEOUT_SEC)
        commit = r.stdout.decode("ascii", "replace").strip()
        if r.returncode != 0 or not _SHA.match(commit):
            raise GitSourceError("source_fetch_failed", "The fetched ref isn't a commit.")
        out_dir = w.base / "out"
        out_dir.mkdir()
        zip_path = out_dir / "plugin.zip"
        r = run_git(w, target, [
            "-C", str(repo), "archive", "--format=zip", "--prefix=plugin/",
            "-o", str(zip_path), "--end-of-options", commit,
        ], timeout=ARCHIVE_TIMEOUT_SEC, watch_dir=out_dir, max_bytes=installer.MAX_ZIP_BYTES)
        if r.returncode != 0 or not zip_path.is_file():
            raise GitSourceError("source_fetch_failed", "git couldn't pack the plugin's files.")
        data = zip_path.read_bytes()
    return Fetched(data, commit, ref, src, target)


async def fetch(url: str) -> Fetched:
    """Parse, decide egress, fetch: everything blocking runs in the
    plugins worker thread."""
    from domovoi import executors

    src = parse_source(url)
    target = await executors.run("plugins", resolve_target, src)
    return await executors.run("plugins", fetch_archive, src, target)


# ─── what tags a repo has (Check for updates) ───────────────────────────


def parse_ls_remote(out: bytes) -> dict[str, str]:
    """``{tag name: commit}`` from ``git ls-remote --tags`` output, the
    peeled (``^{}``) commit winning for an annotated tag. Names that are
    too long, carry control characters or start with ``-`` are dropped;
    more than :data:`MAX_TAGS` refuses the answer."""
    tags: dict[str, str] = {}
    peeled: dict[str, str] = {}
    lines = out.decode("utf-8", "replace").splitlines()
    if len(lines) > 2 * MAX_TAGS:
        raise GitSourceError("source_answer_too_large", "The repo has too many tags to read.")
    for line in lines:
        sha, sep, name = line.partition("\t")
        if not sep or not _SHA.match(sha) or not name.startswith("refs/tags/"):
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
    with _Workdir() as w:
        r = run_git(w, target, ["ls-remote", "--tags", "--", src.url],
                    timeout=timeout, max_stdout=LS_REMOTE_MAX_BYTES)
        if r.returncode != 0:
            raise _failure(r.stderr, None)
        return parse_ls_remote(r.stdout)


# ─── the check, on click only ──────────────────────────────────────────

#: slug -> the last answer. In memory: a restart forgets it, and nothing
#: here ever runs by itself (no worker, no timer, no boot check).
RESULTS: dict[str, dict[str, Any]] = {}
_lock: asyncio.Lock | None = None


def is_git_record(record: Any) -> bool:
    return (getattr(record, "install_source", None) == "git"
            and getattr(record, "status", None) != "uninstalled"
            and not getattr(record, "bundled", False))


def judge(record: Any, src: Source, installed_commit: str | None,
          tags: dict[str, str]) -> dict[str, Any]:
    """The answer for one plugin from its repo's tags: decided by commit,
    newest by semver (pre-releases only for a pre-release install)."""
    from domovoi.plugins_runtime.update_check import compare, parse_version, pick_latest

    base = _base(record, src)
    installed = parse_version(record.version)
    if installed is None:
        return {**base, "state": "unreachable", "reason": "the installed version isn't x.y.z"}
    out: dict[str, Any] = {**base}
    if (src.ref and installed_commit and src.ref in tags
            and tags[src.ref] != installed_commit):
        out["tag_moved"] = TAG_MOVED_SENTENCE.format(tag=src.ref)
    best = pick_latest(({"tag_name": n} for n in tags), installed)
    if best is not None and compare(best.version, installed) > 0 \
            and tags.get(best.tag) != installed_commit:
        return {**out, "state": "update_available", "latest": str(best.version),
                "tag": best.tag, "commit": tags[best.tag],
                "source_url": f"{src.url}@{best.tag}"}
    if "tag_moved" in out:
        return {**out, "state": "tag_moved"}
    return {**out, "state": "up_to_date"}


def _base(record: Any, src: Source) -> dict[str, Any]:
    kind, label = host_label(src.host, egress.is_local_host(src.host))
    return {"slug": record.slug, "repo": src.display, "origin": "git",
            "installed": record.version, "checked_at": time.time(),
            "host_label_kind": kind}


def check_one(record: Any, *, timeout: float = LS_REMOTE_TIMEOUT_SEC) -> dict[str, Any]:
    """Blocking: one plugin's answer. Never raises."""
    parsed = parse_source_ref(record.source_ref)
    if parsed is None:
        return {"slug": record.slug, "origin": "git", "installed": record.version,
                "state": "unreachable", "reason": "its link can't be read",
                "checked_at": time.time()}
    src, commit = parsed
    try:
        target = resolve_target(src)
        tags = list_tags(src, target, timeout=timeout)
    except GitSourceError as e:
        state = "internet_off" if e.code == "internet_off" else "unreachable"
        return {**_base(record, src), "state": state, "reason": str(e)}
    except Exception as e:  # noqa: BLE001 - one plugin's check, never the run
        log.warning("plugin %s: git update check failed: %s", record.slug, type(e).__name__)
        return {**_base(record, src), "state": "unreachable",
                "reason": "the repo's answer couldn't be read"}
    return judge(record, src, commit, tags)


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
                             "state": "not_checked", "reason": "time ran out",
                             "checked_at": time.time()}
            continue
        out[rec.slug] = check_one(rec, timeout=min(LS_REMOTE_TIMEOUT_SEC, left))
    return out


async def run_checks(records: list[Any], *, only_slug: str | None = None) -> dict[str, dict[str, Any]]:
    """An admin's click: one plugin or all of them, one run at a time."""
    from domovoi import executors

    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    chosen = [r for r in records if only_slug is None or r.slug == only_slug]
    async with _lock:
        found = await executors.run("plugins", check_many, chosen)
    RESULTS.update(found)
    return found


def view(records: Iterable[Any]) -> dict[str, dict[str, Any]]:
    """Each git plugin's last answer, ``not_checked`` until a click."""
    out: dict[str, dict[str, Any]] = {}
    for rec in records:
        if not is_git_record(rec):
            continue
        prior = RESULTS.get(rec.slug)
        if prior and prior.get("installed") == rec.version:
            out[rec.slug] = dict(prior)
            continue
        parsed = parse_source_ref(rec.source_ref)
        out[rec.slug] = {
            "slug": rec.slug, "origin": "git", "installed": rec.version,
            "repo": parsed[0].display if parsed else None,
            "state": "not_checked",
        }
    return out


__all__ = [
    "Fetched", "GitSourceError", "Source", "Target", "check_many", "check_one",
    "fetch", "fetch_archive", "hardening_config", "git_env", "list_tags",
    "parse_ls_remote", "parse_source", "parse_source_ref", "resolve_target",
    "run_checks", "valid_ref_name", "view",
]
