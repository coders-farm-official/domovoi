"""Stable = signed releases only; main is the development channel
(security review round 7, R7-SUPPLY-3; owner decision 2026-11-30;
docs/LINUX_HOST.md, "Release channels").

* on stable the pull installs a commit only when a release manifest signed
  with the release key names it, and hands that manifest to root as two
  blob refs (root's own check: test-apply-update.sh's verifier_stable_*
  cases);
* a bad or missing signature, or a manifest naming another commit, is
  refused with "This update isn't signed, so Domovoi won't install it."
  and the tree never moves;
* on main (the "Development channel (unsigned)" switch) the tip is pulled
  unsigned, as before;
* a house that followed main gets the switch on and a one-time notice;
* a house on stable at code off the release line stays where it is;
* the highlights follow the same rule (R7-SUPPLY2-6).

No DB: git runs for real against throwaway repos; manifests are signed
with throwaway keys by ssh-keygen; no network (update_notice._download is
replaced).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi import git_version, self_restart, update_notice
from domovoi.config import settings
from domovoi.offline_kit import sshsig

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _ssh_signing() -> bool:
    keygen = shutil.which("ssh-keygen")
    if keygen is None:
        return False
    out = subprocess.run([keygen, "-Y"], capture_output=True, text=True)
    return "requires an argument" in (out.stderr + out.stdout)


requires_ssh_signing = pytest.mark.skipif(not _ssh_signing(), reason="no ssh-keygen -Y")


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **_GIT_ENV}
    out = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def _commit(repo: Path, name: str) -> str:
    (repo / f"{name}.txt").write_text(name)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _release(work: Path, version: str) -> str:
    _git(work, "tag", f"v{version}")
    _git(work, "branch", "-f", "stable", "HEAD")
    return _git(work, "rev-parse", "HEAD")


def _run(coro):
    return asyncio.run(coro)


def _keygen(path: Path) -> str:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", path.name, "-f", str(path)],
                   check=True, capture_output=True)
    return " ".join(path.with_suffix(".pub").read_text(encoding="ascii").split()[:2])


class _World:
    def __init__(self, tmp: Path, work: Path, server: Path, sha_a: str):
        self.tmp, self.work, self.server, self.sha_a = tmp, work, server, sha_a
        self.files: dict[str, bytes] = {}
        self.asked: list[str] = []
        keys = tmp / "keys"
        keys.mkdir()
        self.release_key = keys / "release"
        self.release_pub = _keygen(self.release_key)
        self.other_key = keys / "other"
        _keygen(self.other_key)

    def publish(self, tag: str, commit: str, *, key: Path | None = None,
                kind: str = update_notice.MANIFEST_KIND) -> bytes:
        """The release's signed manifest on "GitHub", as finish_release.py
        writes it."""
        doc = {"kind": kind, "schema": 1, "tag": tag, "version": tag[1:], "commit": commit,
               "file": "DomovoiSetup.exe", "size": 1, "sha256": "0" * 64}
        raw = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("ascii")
        d = self.tmp / f"rel-{tag}-{len(self.files)}"
        d.mkdir()
        m = d / "m.json"
        m.write_bytes(raw)
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(key or self.release_key),
                        "-n", update_notice.MANIFEST_NAMESPACE, str(m)], check=True, capture_output=True)
        base = f"{update_notice.RELEASE_DOWNLOAD}{tag}/{update_notice.MANIFEST_NAME}"
        self.files[base] = raw
        self.files[base + ".sig"] = (d / "m.json.sig").read_bytes()
        return raw

    def head(self) -> str:
        return _git(self.server, "rev-parse", "HEAD")

    def blob(self, ref: str) -> bytes | None:
        proc = subprocess.run(["git", "cat-file", "blob", ref], cwd=self.server, capture_output=True)
        return proc.stdout if proc.returncode == 0 else None


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The project (``work``: v1.0.0 released at A) and the server's clone
    of it, switched to stable. The release key is a throwaway one; the
    release files come from ``world.files``."""
    if not _ssh_signing():
        pytest.skip("no ssh-keygen -Y")
    (tmp_path / "gitconfig").touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("DOMOVOI_UPSTREAM_BRANCH", raising=False)
    monkeypatch.setenv("DOMOVOI_UPDATE_DEFAULTS_FILE", str(tmp_path / "no-update-defaults"))
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / "pyproject.toml").write_text('[project]\nname = "domovoi"\nversion = "1.0.0"\n')
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "A")
    sha_a = _release(work, "1.0.0")
    server = tmp_path / "server"
    _git(tmp_path, "clone", "-q", str(work), str(server))
    monkeypatch.setattr(settings, "repo_dir", str(server))
    monkeypatch.setattr(settings, "update_result_file", str(tmp_path / "no-result.json"))
    monkeypatch.setattr(git_version, "_BOOT_SHA", None, raising=False)
    monkeypatch.setattr(git_version, "_BOOT_LABEL", None, raising=False)
    git_version.invalidate_label_cache()
    monkeypatch.setattr(self_restart, "underway", lambda *a, **k: False)
    w = _World(tmp_path, work, server, sha_a)
    monkeypatch.setattr(update_notice, "release_key", w.release_pub)

    async def download(url: str) -> bytes:
        w.asked.append(url)
        if url in w.files:
            return w.files[url]
        raise update_notice._Unreachable("HTTP 404")

    monkeypatch.setattr(update_notice, "_download", download)
    assert _run(git_version.switch_channel("stable"))["ok"] is True
    return w


# ─── stable: signed releases only ─────────────────────────────────────────


def test_a_signed_release_is_pulled_and_its_manifest_handed_to_root(world):
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    raw = world.publish("v1.0.1", sha_b)
    res = _run(git_version.pull())
    assert res["pulled"] is True, res
    assert world.head() == sha_b
    assert world.blob(git_version.RELEASE_MANIFEST_REF) == raw
    assert world.blob(git_version.RELEASE_SIG_REF) == world.files[
        f"{update_notice.RELEASE_DOWNLOAD}v1.0.1/{update_notice.MANIFEST_NAME}.sig"]
    # Blobs, as root's verifier reads them (cat-file -t).
    assert _git(world.server, "cat-file", "-t", git_version.RELEASE_MANIFEST_REF) == "blob"


def _refused(world, res: dict, head: str) -> None:
    assert res["pulled"] is False
    assert res.get("unsigned") is True
    assert res["error"].startswith("This update isn't signed, so Domovoi won't install it.")
    assert world.head() == head                       # the tree never moved
    assert world.blob(git_version.RELEASE_MANIFEST_REF) is None


def test_a_stable_tip_no_release_names_is_refused(world):
    """Someone with write access moves stable to a commit no release signed."""
    _commit(world.work, "evil")
    _git(world.work, "branch", "-f", "stable", "HEAD")      # no tag, no manifest
    res = _run(git_version.pull())
    _refused(world, res, world.sha_a)
    assert "no Domovoi release names commit" in res["error"]
    assert world.asked == []


def test_a_release_signed_by_another_key_is_refused(world):
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    world.publish("v1.0.1", sha_b, key=world.other_key)
    _refused(world, _run(git_version.pull()), world.sha_a)


def test_a_manifest_naming_another_commit_is_refused(world):
    _commit(world.work, "b")
    _release(world.work, "1.0.1")
    world.publish("v1.0.1", world.sha_a)                    # a real signature, another commit
    res = _run(git_version.pull())
    _refused(world, res, world.sha_a)
    assert "names another release" in res["error"]


def test_a_mac_manifest_does_not_stand_in_online(world):
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    world.publish("v1.0.1", sha_b, kind="domovoi-mac-setup")
    _refused(world, _run(git_version.pull()), world.sha_a)


def test_a_manifest_that_cannot_be_downloaded_is_refused(world):
    _commit(world.work, "b")
    _release(world.work, "1.0.1")                           # nothing published
    res = _run(git_version.pull())
    _refused(world, res, world.sha_a)
    assert "couldn't be downloaded" in res["error"]


def test_a_stable_house_off_the_release_line_stays_where_it_is(world):
    """Its own commit on stable (code no release holds), then a release it
    can't fast-forward to: never moved back, and told what it can do."""
    (world.server / "local.txt").write_text("x")
    _git(world.server, "add", "-A")
    _git(world.server, "commit", "-q", "-m", "local")
    head = world.head()
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    world.publish("v1.0.1", sha_b)
    res = _run(git_version.pull())
    assert res["pulled"] is False and res.get("stays") is True
    assert res["error"] == git_version.OFF_RELEASE_MESSAGE
    assert "turn on development updates" in res["error"]
    assert world.head() == head


def test_a_stable_house_ahead_of_the_release_needs_no_signature_to_stay(world):
    """Past the latest release (switched from main): nothing to install, so
    nothing is downloaded and nothing moves."""
    _commit(world.work, "b")
    _git(world.server, "fetch", "-q")
    _git(world.server, "merge", "-q", "--ff-only", "origin/main")
    head = world.head()
    res = _run(git_version.pull())
    assert res["pulled"] is True and world.head() == head
    assert world.asked == []


# ─── fail closed (review of wf/signed-updates) ────────────────────────────


def test_only_exactly_main_skips_the_signature(world):
    """A checkout on any other branch than origin/main needs a signed
    release too: a developer's branch, here."""
    _git(world.work, "checkout", "-q", "-b", "wf/x")
    sha_x = _commit(world.work, "x")
    _git(world.server, "fetch", "-q")
    _git(world.server, "checkout", "-q", "-B", "wf/x")
    _git(world.server, "branch", "-q", "--set-upstream-to", "origin/wf/x", "wf/x")
    _git(world.server, "reset", "-q", "--hard", world.sha_a)
    res = _run(git_version.pull())
    _refused(world, res, world.sha_a)
    assert world.head() != sha_x


def test_a_channel_git_could_not_read_needs_a_signed_release():
    assert git_version.signed_only("main", {"failed": True}) is True
    assert git_version.signed_only("main", {"failed": False}) is False
    assert git_version.signed_only(None) is True
    assert git_version.signed_only("stable") is True and git_version.signed_only("wf/x") is True


def test_an_unreadable_head_is_refused(world, monkeypatch):
    real = git_version._full_sha
    monkeypatch.setattr(git_version, "_full_sha", lambda rev: None if rev == "HEAD" else real(rev))
    res = _run(git_version._signed_release_gate("b" * 40, None, {"channel": "stable", "failed": False}))
    assert res is not None and res["pulled"] is False
    assert "could not read this server's HEAD" in res["error"]


def test_a_pulled_but_unapplied_release_gets_its_manifest_left_on_a_no_op_pull(world, monkeypatch, tmp_path):
    """Pulled by a core from before the rule (no refs), not restarted yet:
    the next pull, a no-op, leaves the manifest so root's verifier takes it."""
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    raw = world.publish("v1.0.1", sha_b)
    _git(world.server, "fetch", "-q")
    _git(world.server, "merge", "-q", "--ff-only", "origin/stable")     # the old core's pull: no refs
    assert world.blob(git_version.RELEASE_MANIFEST_REF) is None
    (tmp_path / "applied_sha").write_text(world.sha_a + "\n")
    monkeypatch.setattr(settings, "update_result_file", str(tmp_path / "last-result.json"))
    res = _run(git_version.pull())
    assert res["pulled"] is True and world.head() == sha_b
    assert world.blob(git_version.RELEASE_MANIFEST_REF) == raw
    # Already applied: nothing is downloaded again.
    (tmp_path / "applied_sha").write_text(sha_b + "\n")
    world.asked.clear()
    assert _run(git_version.pull())["pulled"] is True and world.asked == []


def test_switching_to_signed_releases_waits_for_a_pending_restart(world, monkeypatch):
    """A main house that pulled but hasn't restarted would be stuck: the
    restart would need a signed release. Restart first."""
    assert _run(git_version.switch_channel("main"))["ok"] is True
    _commit(world.work, "c")
    assert _run(git_version.pull())["pulled"] is True
    monkeypatch.setattr(git_version, "_BOOT_SHA", world.sha_a)        # still runs A
    res = _run(git_version.switch_channel("stable"))
    assert res["ok"] is False and "restart first" in res["error"]
    assert git_version.tracking()["channel"] == "main"
    monkeypatch.setattr(git_version, "_BOOT_SHA", world.head())       # restarted
    assert _run(git_version.switch_channel("stable"))["ok"] is True


def test_a_failed_pull_keeps_the_slot_for_the_release_waiting_to_restart(world, monkeypatch):
    """Review of wf/signed-updates (item 3): B is pulled and waits for its
    restart (refs = B). A later pull for C fails at the fast-forward: the
    refs still name B, so root still takes B at the restart."""
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    raw_b = world.publish("v1.0.1", sha_b)
    assert _run(git_version.pull())["pulled"] is True and world.head() == sha_b
    sha_c = _commit(world.work, "c")
    _release(world.work, "1.0.2")
    world.publish("v1.0.2", sha_c)

    def failing_ff(target):
        return subprocess.CompletedProcess(["git", "merge"], 1, "", "error: disk full"), None

    monkeypatch.setattr(git_version, "_fast_forward", failing_ff)
    res = _run(git_version.pull())
    assert res["pulled"] is False
    assert world.head() == sha_b
    assert world.blob(git_version.RELEASE_MANIFEST_REF) == raw_b


def test_switching_to_signed_releases_compares_the_applied_commit(world, monkeypatch, tmp_path):
    """Review of wf/signed-updates (item 4): a main house pulled C and then
    rebooted (it runs C) without the update unit applying it. Root still
    has A as applied_sha, so the switch waits for a restart through it."""
    assert _run(git_version.switch_channel("main"))["ok"] is True
    _commit(world.work, "c")
    assert _run(git_version.pull())["pulled"] is True
    monkeypatch.setattr(git_version, "_BOOT_SHA", world.head())       # rebooted: runs C
    monkeypatch.setattr(settings, "update_result_file", str(tmp_path / "last-result.json"))
    (tmp_path / "applied_sha").write_text(world.sha_a + "\n")
    res = _run(git_version.switch_channel("stable"))
    assert res["ok"] is False and "restart first" in res["error"]
    assert "last applied" in res["error"]
    assert git_version.tracking()["channel"] == "main"
    (tmp_path / "applied_sha").write_text(world.head() + "\n")       # applied through the unit
    assert _run(git_version.switch_channel("stable"))["ok"] is True


def test_a_handoff_that_fails_after_the_move_is_said_in_the_answer(world, monkeypatch):
    """The tree moved but the refs couldn't be moved: the pull still says
    pulled (it did), and the answer carries a plain notice, not only a log
    line."""
    sha_b = _commit(world.work, "b")
    _release(world.work, "1.0.1")
    world.publish("v1.0.1", sha_b)
    monkeypatch.setattr(git_version, "publish_release_manifest", lambda shas: "git update-ref failed: disk full")
    res = _run(git_version.pull())
    assert res["pulled"] is True and world.head() == sha_b
    assert res["notice"] == git_version.HANDOFF_FAILED_NOTICE
    assert "press Pull again before restarting" in res["notice"]


def test_the_two_release_refs_move_together_or_not_at_all(world):
    """publish_release_manifest moves both refs in one transaction: with the
    signature's ref locked, the manifest's doesn't move either."""
    assert git_version.record_release_manifest(b"old manifest", b"old sig") is None
    shas, problem = git_version.stage_release_manifest(b"new manifest", b"new sig")
    assert problem is None and len(shas) == 2
    lock = world.server / ".git" / (git_version.RELEASE_SIG_REF + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_bytes(b"")
    try:
        assert git_version.publish_release_manifest(shas) is not None
        assert world.blob(git_version.RELEASE_MANIFEST_REF) == b"old manifest"
        assert world.blob(git_version.RELEASE_SIG_REF) == b"old sig"
    finally:
        lock.unlink()
    assert git_version.publish_release_manifest(shas) is None
    assert world.blob(git_version.RELEASE_MANIFEST_REF) == b"new manifest"
    assert world.blob(git_version.RELEASE_SIG_REF) == b"new sig"


def test_the_migration_is_not_marked_done_when_git_could_not_say(world):
    _git(world.server, "config", "--unset", "domovoi.signedUpdatesMigrated")
    assert git_version.dev_channel_migration({"channel": None, "failed": True}) is False
    assert subprocess.run(["git", "config", "--get", "domovoi.signedUpdatesMigrated"], cwd=world.server,
                          capture_output=True).returncode != 0


# ─── main: the development channel ────────────────────────────────────────


def test_on_the_development_channel_the_tip_is_pulled_unsigned(world):
    assert _run(git_version.switch_channel("main"))["ok"] is True
    sha_c = _commit(world.work, "c")                       # no tag, no manifest
    res = _run(git_version.pull())
    assert res["pulled"] is True and world.head() == sha_c
    assert world.asked == []


def test_a_house_on_main_keeps_updating_across_the_change(world):
    """The upgrade from before the rule: a main house is migrated (switch
    on, notice once) and its next update goes ahead as before."""
    _run(git_version.switch_channel("main"))
    _git(world.server, "config", "--unset", "domovoi.signedUpdatesMigrated")   # as before 1.5.0
    state = _run(git_version.version_state())
    assert state["channel"] == "main" and state["dev_channel_notice"] is True
    assert state["signed_updates_required"] is False
    sha_c = _commit(world.work, "c")
    assert _run(git_version.pull())["pulled"] is True and world.head() == sha_c
    assert _run(git_version.version_state())["channel"] == "main"


# ─── the migration ────────────────────────────────────────────────────────


@pytest.fixture
def fresh(world):
    """A checkout from before the rule: no migration done yet."""
    _git(world.server, "config", "--unset", "domovoi.signedUpdatesMigrated")
    return world


def _set_channel_by_hand(world, channel: str) -> None:
    _git(world.server, "checkout", "-q", "-B", channel)
    _git(world.server, "branch", "-q", "--set-upstream-to", f"origin/{channel}", channel)


def test_a_main_house_gets_the_notice_once_until_dismissed(fresh):
    _set_channel_by_hand(fresh, "main")
    assert git_version.dev_channel_migration() is True
    assert git_version.dev_channel_migration() is True       # stays until read
    assert _git(fresh.server, "config", "domovoi.signedUpdatesMigrated") == "true"
    # The channel itself was left alone: the switch reads as on.
    assert git_version.tracking()["channel"] == "main"
    _run(git_version.dev_notice_dismiss())
    assert git_version.dev_channel_migration() is False
    assert _run(git_version.version_state())["dev_channel_notice"] is False


def test_a_stable_house_gets_no_notice_and_a_later_switch_to_main_none_either(fresh):
    assert git_version.dev_channel_migration() is False
    assert _run(git_version.switch_channel("main"))["ok"] is True
    assert git_version.dev_channel_migration() is False


def test_choosing_a_channel_answers_the_notice(fresh):
    _set_channel_by_hand(fresh, "main")
    assert git_version.dev_channel_migration() is True
    assert _run(git_version.switch_channel("stable"))["ok"] is True
    assert git_version.dev_channel_migration() is False


def test_the_version_read_says_what_the_card_needs(world):
    state = _run(git_version.version_state())
    assert state["channel"] == "stable"
    assert state["signed_updates_required"] is True
    assert state["dev_channel_notice"] is False


# ─── the check's word (update_notice.signed_update) ───────────────────────


def _checked(**over):
    c = {"channel": "stable", "upstream": True, "behind": 2, "ahead": 0, "upstream_sha": "b" * 40}
    c.update(over)
    return c


def test_the_check_says_an_unsigned_update_will_not_install():
    upd = {"latest_release": None}
    out = update_notice.signed_update(_checked(), upd, True)
    assert out == {"required": True, "ok": False, "message": git_version.UNSIGNED_UPDATE_MESSAGE}
    upd = {"latest_release": {"commit": "b" * 40, "signed": False}}
    assert update_notice.signed_update(_checked(), upd, True)["ok"] is False


def test_the_check_offers_a_signed_release():
    upd = {"latest_release": {"commit": "b" * 40, "signed": True}}
    assert update_notice.signed_update(_checked(), upd, True)["ok"] is True
    # Signed, but not what the pull would move to.
    upd = {"latest_release": {"commit": "c" * 40, "signed": True}}
    assert update_notice.signed_update(_checked(), upd, True)["ok"] is False


def test_the_check_does_not_guess():
    assert update_notice.signed_update(_checked(), {"latest_release": None}, False)["ok"] is None
    assert update_notice.signed_update(_checked(behind=0), {}, True) == {
        "required": True, "ok": None, "message": None}
    assert update_notice.signed_update(_checked(channel="main"), {}, True)["required"] is False


# ─── highlights follow the same rule (R7-SUPPLY2-6) ──────────────────────

HL = ["Rooms can share one queue now", "Calendars show on Home", "Voice ID knows who is asking"]


def test_highlights_on_stable_come_from_the_signed_release_only(monkeypatch):
    monkeypatch.setattr(update_notice, "read_highlights", lambda rev, tag: [])
    monkeypatch.setattr(update_notice, "_main_highlights", lambda tag: list(HL))
    assert update_notice._highlights({}, "v1.0.1", "b" * 40, "stable") == ([], None)


def test_highlights_on_the_development_channel_are_labelled(monkeypatch):
    monkeypatch.setattr(update_notice, "read_highlights", lambda rev, tag: [])
    monkeypatch.setattr(update_notice, "_main_highlights", lambda tag: list(HL))
    assert update_notice._highlights({}, "v1.0.1", "b" * 40, "main") == (HL, "development")
    monkeypatch.setattr(update_notice, "read_highlights", lambda rev, tag: list(HL))
    assert update_notice._highlights({}, "v1.0.1", "b" * 40, "main") == (HL, "release")
    payload = update_notice._payload({"version": "1.0.1", "found_by": "auto", "found_at": "x"}, HL, False,
                                     "development")
    assert payload["highlights_source"] == "development"


# ─── one release key everywhere ───────────────────────────────────────────


def _key_in(path: Path) -> str:
    m = re.search(r"^(?:VX_)?RELEASE_KEY='(ssh-ed25519 [A-Za-z0-9+/=]+)'$", path.read_text(encoding="utf-8"), re.M)
    assert m, path
    return m.group(1)


def test_root_checks_with_the_release_key_install_sh_and_the_core_pin():
    verifier = _key_in(REPO_ROOT / "scripts" / "linux" / "update-verifier.sh")
    assert verifier == _key_in(REPO_ROOT / "scripts" / "linux" / "install.sh") == sshsig.RELEASE_KEY
    # provision.sh carries the same block, so the same key.
    assert _key_in(REPO_ROOT / "scripts" / "linux" / "provision.sh") == verifier
    pub = (REPO_ROOT / "windows" / "installer" / "release-signing.pub").read_text(encoding="ascii")
    assert " ".join(pub.split()[:2]) == verifier


def test_the_release_manifest_keeps_one_key_per_line_for_root(tmp_path):
    """Root reads the signed manifest with vx_manifest_field (bash, sed: one
    "key": "value" per line), so finish_release.py's manifest must stay in
    that layout; and the real function reads it."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("finish_release_for_layout",
                                                  REPO_ROOT / "scripts" / "release" / "finish_release.py")
    fr = importlib.util.module_from_spec(spec)
    # Its dataclasses look the module up by name while it loads.
    import sys

    sys.modules[spec.name] = fr
    try:
        spec.loader.exec_module(fr)
    finally:
        sys.modules.pop(spec.name, None)
    setup = tmp_path / "DomovoiSetup.exe"
    setup.write_bytes(b"MZ")
    commit = "c" * 40
    raw = fr.setup_manifest("v1.5.0", "1.5.0", commit, setup).decode("ascii")
    lines = raw.splitlines()
    assert lines[0] == "{" and lines[-1] == "}"
    line_re = re.compile(r'^  "([a-z0-9_]+)": ("[^"\n]*"|[0-9]+),?\Z')
    assert all(line_re.match(line) for line in lines[1:-1]), raw
    keys = [line_re.match(line).group(1) for line in lines[1:-1]]
    assert len(keys) == len(set(keys)) and {"kind", "tag", "commit"} <= set(keys)
    from domovoi.tests.test_apply_update_script import BASH

    if BASH is None:
        return
    verifier = (REPO_ROOT / "scripts" / "linux" / "update-verifier.sh").read_text(encoding="utf-8")
    fn = re.search(r"^vx_manifest_field\(\) \{\n.*?\n\}$", verifier, re.M | re.S).group(0)
    m = tmp_path / "m.json"
    m.write_bytes(raw.encode("ascii"))
    script = tmp_path / "read.sh"
    script.write_bytes((fn + '\nprintf "%s|%s|%s" "$(vx_manifest_field "$1" kind)" '
                        '"$(vx_manifest_field "$1" tag)" "$(vx_manifest_field "$1" commit)"\n').encode())
    out = subprocess.run([BASH, str(script), m.as_posix()], capture_output=True, text=True)
    assert out.stdout == f"domovoi-windows-setup|v1.5.0|{commit}", out.stderr


def _code(path: Path) -> str:
    return re.sub(r"^\s*#.*$", "", path.read_text(encoding="utf-8"), flags=re.M)


def test_root_never_opens_the_service_users_checkout_with_git():
    """R7-OPS-1: provision.sh and install-update-unit.sh run no root git in
    the checkout (safe.directory forced on the service user's repository,
    whose config could make git run a command); the checks run in root's
    mirror. The verifier's release gate reads the channel as the service
    user, and checks the manifest in its mirror."""
    linux = REPO_ROOT / "scripts" / "linux"
    for name in ("provision.sh", "install-update-unit.sh", "update-verifier.sh"):
        code = _code(linux / name)
        assert "safe.directory" not in code, name
    unit = _code(linux / "install-update-unit.sh")
    assert 'git -C "$MIRROR" -c core.hooksPath=/dev/null -c core.fsmonitor=false' in unit
    assert "GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null" in unit
    assert 'git -C "$REPO"' not in unit.replace('as_user git -C "$REPO"', "")
    verifier = _code(linux / "update-verifier.sh")
    gate = verifier[verifier.index("release_gate() {"):verifier.index("\nsettings() {")]
    assert 'pre=(runuser -u "$VX_USER" --)' in verifier
    for line in gate.splitlines():
        if re.search(r"(^|\s)git\s", line):
            assert "vx_git" in line or "upload-pack" in line, line


def test_root_takes_the_harness_key_only_under_the_harness():
    text = (REPO_ROOT / "scripts" / "linux" / "update-verifier.sh").read_text(encoding="utf-8")
    assert 'if [ "$HARNESS" = 1 ] && [ -n "${DOMOVOI_RELEASE_KEY:-}" ]; then VX_RELEASE_KEY=$DOMOVOI_RELEASE_KEY; fi' in text
    # The key is fixed in the block, never taken from the environment.
    assert "VX_RELEASE_KEY='ssh-ed25519 " in text and "VX_RELEASE_KEY=${" not in text
    prov = (REPO_ROOT / "scripts" / "linux" / "provision.sh").read_text(encoding="utf-8")
    assert 'if [ -n "$ROOT" ] && [ -n "${DOMOVOI_RELEASE_KEY:-}" ]; then VX_RELEASE_KEY=$DOMOVOI_RELEASE_KEY; fi' in prov
    assert "  release_gate_here \"$upd\"\n" in prov
    # The gate runs before the copy is made.
    assert 'if ! release_gate; then\n    refuse refused release refused "$(refusal ' in text
    assert text.index("if ! release_gate; then") < text.index('vx_export "$parent" ||')
