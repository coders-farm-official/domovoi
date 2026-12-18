"""Putting the program files back after a refused update (R7F-UPDATE-1).

A refused update runs nothing from the checkout, but the checkout may
already sit at a commit the update unit never installed (a `git pull` by
hand as the service user). The core runs from the checkout, so a restart
outside the update unit would run that code. The Version card says so
(``files_not_installed`` in GET /v1/admin/version) and offers an admin
the put-back: ``git reset --keep`` to the commit the update unit last
applied, confirmed every time, never automatic (owner decision
2026-12-07).

No DB: git runs for real against throwaway repos, except where a test
says it mocks it.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from domovoi import git_version, self_restart
from domovoi.config import settings

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _commit(repo: Path, name: str, text: str | None = None) -> str:
    (repo / "app.py").write_text(text if text is not None else f"# {name}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _run(coro):
    return asyncio.run(coro)


class House:
    """A checkout (settings.repo_dir) and root's update dir beside it."""

    def __init__(self, tmp_path: Path):
        self.repo = tmp_path / "opt-domovoi"
        self.unit = tmp_path / "update-unit"
        self.unit.mkdir()
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        self.installed = _commit(self.repo, "installed")
        _git(self.repo, "tag", "v1.5.0")
        self.by_hand = _commit(self.repo, "pulled by hand")

    def applied(self, sha: str | None) -> None:
        path = self.unit / "applied_sha"
        if sha is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(sha + "\n")

    def result(self, status: str, to_sha: str | None = None) -> None:
        (self.unit / "last-result.json").write_text(json.dumps({
            "status": status, "mode": None, "from_sha": self.installed,
            "to_sha": to_sha or self.by_hand, "bad_sha": None,
            "started_at": "2026-12-07T10:00:00Z", "finished_at": "2026-12-07T10:00:01Z",
            "error": "HEAD is not signed; signed updates are enforced, so nothing was changed",
            "steps": [{"name": "signature", "status": "refused", "duration_sec": 0.1, "detail": "x"}],
        }))

    def head(self) -> str:
        return _git(self.repo, "rev-parse", "HEAD")


@pytest.fixture
def house(tmp_path, monkeypatch):
    (tmp_path / "gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    h = House(tmp_path)
    monkeypatch.setattr(settings, "repo_dir", str(h.repo))
    monkeypatch.setattr(settings, "update_result_file", str(h.unit / "last-result.json"))
    # The core still runs the installed commit (the refusal restarted nothing).
    monkeypatch.setattr(git_version, "_BOOT_SHA", h.installed[:7], raising=False)
    monkeypatch.setattr(git_version, "_BOOT_LABEL", None, raising=False)
    git_version.invalidate_label_cache()
    git_version.invalidate_sha_cache()
    monkeypatch.setattr(self_restart, "underway", lambda *a, **k: False)
    h.applied(h.installed)
    h.result("refused")
    return h


# ─── detection ────────────────────────────────────────────────────────────


@needs_git
def test_a_refusal_with_the_checkout_past_the_installed_commit_is_seen(house):
    got = git_version.files_not_installed(git_version.read_last_update())
    assert got is not None
    assert got["checkout_sha"] == house.by_hand
    assert got["installed_sha"] == house.installed
    assert got["installed_version"] == "1.5.0"
    assert got["checkout_version"] == "1.5.0 + 1 (%s)" % house.by_hand[:7]
    assert got["installed_present"] is True
    assert got["running_installed"] is True


@needs_git
def test_the_checkout_at_the_installed_commit_is_no_mismatch(house):
    _git(house.repo, "reset", "-q", "--keep", house.installed)
    assert git_version.files_not_installed(git_version.read_last_update()) is None


@needs_git
@pytest.mark.parametrize("status", ["ok", "rolled_back", "failed", "running"])
def test_without_a_refusal_there_is_no_offer(house, status):
    """Pulled and waiting for its restart is the normal state between a
    pull and the update: only a refusal makes the offer."""
    house.result(status)
    assert git_version.files_not_installed(git_version.read_last_update()) is None


@needs_git
def test_no_record_of_the_installed_commit_no_offer(house):
    house.applied(None)
    assert git_version.files_not_installed(git_version.read_last_update()) is None
    assert git_version.files_not_installed(None) is None


@needs_git
def test_a_core_already_running_the_files_says_so(house, monkeypatch):
    monkeypatch.setattr(git_version, "_BOOT_SHA", house.by_hand[:7], raising=False)
    got = git_version.files_not_installed(git_version.read_last_update())
    assert got["running_installed"] is False


@needs_git
def test_the_version_read_carries_it_and_moves_nothing(house):
    """Nothing happens without the explicit request: reading the version
    (every poll of the card) only reports."""
    state = _run(git_version.version_state())
    assert state["files_not_installed"]["checkout_sha"] == house.by_hand
    assert house.head() == house.by_hand
    house.result("ok")
    state = _run(git_version.version_state())
    assert state["files_not_installed"] is None


# ─── the put-back ─────────────────────────────────────────────────────────


@needs_git
def test_the_put_back_moves_the_checkout_to_the_installed_commit(house, caplog):
    (house.repo / "notes.txt").write_text("untracked: kept")
    caplog.set_level("WARNING", logger="domovoi.git_version")
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is True, out
    assert out["changed"] is True
    assert out["message"] == "Put back to 1.5.0."
    assert out["restart_needed"] is False
    assert house.head() == house.installed
    assert (house.repo / "app.py").read_text() == "# installed\n"
    assert (house.repo / "notes.txt").read_text() == "untracked: kept"
    assert git_version.files_not_installed(git_version.read_last_update()) is None
    # The action is in the core's log (Settings → System → Health's
    # recent problems shows its warnings).
    assert any("put back" in r.getMessage() and house.installed[:12] in r.getMessage()
               for r in caplog.records)


@needs_git
def test_the_put_back_says_a_restart_is_needed_when_the_core_runs_the_files(house, monkeypatch):
    monkeypatch.setattr(git_version, "_BOOT_SHA", house.by_hand[:7], raising=False)
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is True
    assert out["restart_needed"] is True
    assert "Restart Domovoi" in out["message"]


@needs_git
def test_the_put_back_refuses_local_changes(house):
    (house.repo / "app.py").write_text("# edited on the server\n")
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is False
    assert out["changed"] is False
    assert out["error"].startswith(git_version.PUT_BACK_CHANGES_MESSAGE)
    assert "app.py" in out["error"]
    assert house.head() == house.by_hand
    assert (house.repo / "app.py").read_text() == "# edited on the server\n"


@needs_git
def test_the_put_back_refuses_files_hidden_from_git_status(house):
    _git(house.repo, "update-index", "--skip-worktree", "app.py")
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is False
    assert "app.py" in out["error"]
    assert house.head() == house.by_hand


@needs_git
def test_the_put_back_refuses_when_the_files_moved_since_the_card_read_them(house):
    later = _commit(house.repo, "pulled by hand again")
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is False
    assert "changed since this page read them" in out["error"]
    assert house.head() == later


@needs_git
def test_the_put_back_refuses_without_a_refusal(house):
    house.result("ok")
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is False
    assert "already the installed version" in out["error"]
    assert house.head() == house.by_hand


@needs_git
def test_the_put_back_refuses_while_an_update_is_under_way(house, monkeypatch):
    monkeypatch.setattr(self_restart, "underway", lambda *a, **k: True)
    out = _run(git_version.put_back_files(house.by_hand, house.installed))
    assert out["ok"] is False
    assert "under way" in out["error"]
    assert house.head() == house.by_hand


@needs_git
def test_the_put_back_refuses_an_installed_commit_the_checkout_lacks(house):
    missing = "c" * 40
    house.applied(missing)
    got = git_version.files_not_installed(git_version.read_last_update())
    assert got["installed_present"] is False
    out = _run(git_version.put_back_files(house.by_hand, missing))
    assert out["ok"] is False
    assert "doesn't hold the installed version" in out["error"]
    assert house.head() == house.by_hand


def test_the_put_back_refuses_what_is_not_a_commit():
    out = _run(git_version.put_back_files("HEAD~1", "a" * 40))
    assert out["ok"] is False
    assert out["changed"] is False


def test_the_put_back_with_git_mocked(tmp_path, monkeypatch):
    """The success path, git's answers mocked: the status and hidden-file
    checks, then exactly one `git reset --keep <installed>`."""
    installed, head = "a" * 40, "b" * 40
    unit = tmp_path / "unit"
    unit.mkdir()
    (unit / "applied_sha").write_text(installed + "\n")
    (unit / "last-result.json").write_text(json.dumps({"status": "refused", "to_sha": head}))
    monkeypatch.setattr(settings, "update_result_file", str(unit / "last-result.json"))
    monkeypatch.setattr(self_restart, "underway", lambda *a, **k: False)
    monkeypatch.setattr(git_version, "_BOOT_SHA", installed[:7], raising=False)
    monkeypatch.setattr(git_version, "_tidy_checkout", lambda *a, **k: False)
    where = {"head": head}
    calls: list[tuple[str, ...]] = []

    def fake_run(*args: str):
        calls.append(args)
        out, rc = "", 0
        if args[:3] == ("rev-parse", "--verify", "--quiet"):
            rev = args[3].removesuffix("^{commit}")
            out = where["head"] if rev == "HEAD" else rev
        elif args[0] == "describe":
            out = "v1.5.0" if args[-1] == installed else "v1.5.0-1-gbbbbbbb"
        elif args[0] == "ls-files":
            out = "H app.py\n"
        elif args[0] == "reset":
            where["head"] = args[2]
        return subprocess.CompletedProcess(["git", *args], rc, out, "")

    monkeypatch.setattr(git_version, "_run", fake_run)
    out = _run(git_version.put_back_files(head, installed))
    assert out["ok"] is True, out
    assert out["message"] == "Put back to 1.5.0."
    resets = [c for c in calls if c[0] == "reset"]
    assert resets == [("reset", "--keep", installed)]
    assert ("status", "--porcelain", "--untracked-files=no") in calls


# ─── the routes ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_dashboard_route_refuses_without_the_requested_with_header():
    """The CSRF backstop the update routes rely on (WEB-6): no
    X-Requested-With, no put-back, before any routing or auth."""
    from domovoi.tests.auth_testkit import web_app

    async with AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test") as c:
        r = await c.post("/api/config/version/put-back",
                         json={"checkout_sha": "b" * 40, "installed_sha": "a" * 40})
    assert r.status_code == 403
    assert "X-Requested-With" in r.json()["detail"]


def test_both_hops_are_on_the_security_tier():
    from domovoi import admin_auth
    from domovoi.main import app as core_app
    from domovoi.tests.route_walk import iter_route_contexts
    from web.backend.main import app as web_app

    def deps(app, path):
        found = [rc for rc in iter_route_contexts(app.routes)
                 if getattr(rc, "path", None) == path and "POST" in (getattr(rc, "methods", None) or ())]
        assert found, path
        return [d.call for d in found[0].dependant.dependencies]

    assert admin_auth.require_admin_security in deps(core_app, "/v1/admin/version/put-back")
    assert admin_auth.require_admin_security in deps(web_app, "/api/config/version/put-back")
