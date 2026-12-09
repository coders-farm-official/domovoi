"""Local git repos for the plugin git-source tests: no network, ever.

:func:`make_bare` builds a repository in a temp folder and returns a bare
clone of it. :func:`serve_locally` makes the git wrapper
(``domovoi.plugins_runtime.git_source``) read that bare repo whenever it is
handed the given https link: the link is swapped for the bare repo's
``file://`` address inside the one function that starts git, and the file
transport is allowed for that run only. Everything else (the argv, the
environment, the caps, the parsing of git's answers) is the real code.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from domovoi.plugins_runtime import git_source


def git_binary() -> str | None:
    return git_source.find_git()


def _git(cwd: Path, *args: str, stdin: bytes | None = None) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "alex", "GIT_AUTHOR_EMAIL": "alex@example.com",
        "GIT_COMMITTER_NAME": "alex", "GIT_COMMITTER_EMAIL": "alex@example.com",
    }
    out = subprocess.run(
        [git_binary(), "-c", "core.autocrlf=false", "-c", "init.defaultBranch=main", *args],
        cwd=str(cwd), env=env, input=stdin, capture_output=True, check=True,
    )
    return out.stdout.decode("utf-8").strip()


def make_work(path: Path, files: dict[str, bytes]) -> Path:
    """A work repo at ``path`` with ``files`` committed on ``main``."""
    path.mkdir(parents=True)
    _git(path, "init", "--quiet")
    for rel, data in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    _git(path, "add", "-A")
    _git(path, "commit", "--quiet", "-m", "first")
    return path


def commit_files(work: Path, files: dict[str, bytes], message: str = "more") -> str:
    for rel, data in files.items():
        f = work / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    _git(work, "add", "-A")
    _git(work, "commit", "--quiet", "-m", message)
    return _git(work, "rev-parse", "HEAD")


def add_symlink(work: Path, name: str, target: str) -> str:
    """Commit a real symlink entry (mode 120000), whatever the platform."""
    blob = _git(work, "hash-object", "-w", "--stdin", stdin=target.encode())
    _git(work, "update-index", "--add", "--cacheinfo", f"120000,{blob},{name}")
    _git(work, "commit", "--quiet", "-m", f"link {name}")
    return _git(work, "rev-parse", "HEAD")


def tag(work: Path, name: str, *, annotated: bool = False, force: bool = False) -> None:
    args = ["tag"]
    if force:
        args.append("-f")
    if annotated:
        args += ["-a", "-m", name]
    _git(work, *args, name)


def head(work: Path) -> str:
    return _git(work, "rev-parse", "HEAD")


def bare_clone(work: Path, dest: Path) -> Path:
    _git(work.parent, "clone", "--quiet", "--bare", str(work), str(dest))
    return dest


def push_all(work: Path, bare: Path) -> None:
    _git(work, "push", "--quiet", "--force", "--tags", str(bare), "main")


def serve_locally(monkeypatch, url: str, bare: Path) -> list[tuple[list[str], dict[str, str]]]:
    """Point the wrapper's git at ``bare`` whenever it is given ``url``.
    Returns the (argv, env) of every run, as the wrapper built them."""
    calls: list[tuple[list[str], dict[str, str]]] = []
    real = git_source._exec

    def local(argv, env, cwd, **kw):
        calls.append((list(argv), dict(env)))
        argv = [bare.as_uri() if a == url else a for a in argv]
        i = argv.index("-c")
        argv[i:i] = ["-c", "protocol.file.allow=always"]
        env = {**env, "GIT_ALLOW_PROTOCOL": "https:file"}
        return real(argv, env, cwd, **kw)

    monkeypatch.setattr(git_source, "_exec", local)
    return calls
