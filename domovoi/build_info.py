"""Which build this process runs: ``GET /api/capabilities/build``.

``server_version`` is pyproject's number, which a house built from main
between releases shares with the release. This says what git knows: the
commit, the channel followed and how far past the release it is. Commit
and channel names only, never a path or a developer's branch name.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from domovoi import git_version

log = logging.getLogger(__name__)

_PAST_RE = re.compile(r" \+ (\d+) \([0-9a-f]+\)\Z")
_SHA_RE = re.compile(r"[0-9a-f]{4,40}")
_cache: dict[str, Any] | None = None


def _read() -> dict[str, Any]:
    out: dict[str, Any] = {"commit": None, "channel": None, "release": None,
                           "commits_since_release": None, "modified": None}
    try:
        head = git_version._run("rev-parse", "--short", "HEAD")
        sha = head.stdout.strip()
        if head.returncode != 0 or not _SHA_RE.fullmatch(sha):
            return out
        out["commit"] = sha
        status = git_version._run("status", "--porcelain", "--untracked-files=no")
        if status.returncode == 0:
            out["modified"] = bool(status.stdout.strip())
        track = git_version.tracking()
        if track["channel"] in git_version.CHANNELS:
            out["channel"] = track["channel"]
        elif not track["failed"]:
            out["channel"] = "other"
        # At a release tag, or "1.6.1 + 14 (abc1234)" past one. With no
        # release tag in history nothing is claimed.
        at = git_version._run("describe", "--tags", "--exact-match", "--match",
                              git_version._TAG_MATCH, "HEAD")
        past = _PAST_RE.search(git_version.version_label())
        if at.returncode == 0:
            out["commits_since_release"] = 0
            out["release"] = out["modified"] is False
        elif past:
            out["commits_since_release"] = int(past.group(1))
            out["release"] = False
    except Exception as e:  # noqa: BLE001 — no git / timeout: what's known so far
        log.debug("build info: %s", e)
    return out


def build_info() -> dict[str, Any]:
    """Blocking. Read once per process: the code running is the code that
    was checked out when it started, whatever a later pull brings."""
    global _cache
    if _cache is None:
        _cache = _read()
    return dict(_cache)
