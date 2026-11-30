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
    m = re.search(r"^RELEASE_KEY='(ssh-ed25519 [A-Za-z0-9+/=]+)'$", path.read_text(encoding="utf-8"), re.M)
    assert m, path
    return m.group(1)


def test_root_checks_with_the_release_key_install_sh_and_the_core_pin():
    verifier = _key_in(REPO_ROOT / "scripts" / "linux" / "update-verifier.sh")
    assert verifier == _key_in(REPO_ROOT / "scripts" / "linux" / "install.sh") == sshsig.RELEASE_KEY
    pub = (REPO_ROOT / "windows" / "installer" / "release-signing.pub").read_text(encoding="ascii")
    assert " ".join(pub.split()[:2]) == verifier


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
    assert 'if [ "$HARNESS" = 1 ] && [ -n "${DOMOVOI_RELEASE_KEY:-}" ]; then RELEASE_KEY=$DOMOVOI_RELEASE_KEY; fi' in text
    # The gate runs before the copy is made.
    assert 'release_gate || refuse refused release refused "$RG_DETAIL"\n  vx_export' in text
