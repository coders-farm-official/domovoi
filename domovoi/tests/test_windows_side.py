"""The Windows side of a Windows install, and the one "Update Domovoi"
across both halves (design note WINDOWS-ONE-UPDATE-2026-10-22;
domovoi/windows_side.py).

* the version DomovoiHost reports is believed only from a root-owned file;
* the Windows target is the newest release the running code includes
  (release candidates not counted on stable), and the step is needed only
  when it is newer, internet access isn't "never" and the release isn't
  known to lack a signed Setup;
* the tray's routes answer a loopback peer with no forwarding header only,
  and keep only known outcomes and plain text;
* the admin's request is the security tier, and the web says whether the
  browser is on the PC by the same loopback rule;
* the tray's own Linux part (``python -m domovoi.windows_side
  linux-update``, run by DomovoiHost) is the dashboard's update in its
  order.

DB-free: the git, the update unit and the container guard are faked.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from domovoi import admin_auth, egress, git_version, satellite_update_all, self_restart, windows_side
from domovoi.container_guard import freeze as container_freeze
from domovoi.main import app as core_app

LOOPBACK = ("127.0.0.1", 50123)
LAN = ("192.168.1.40", 50123)
C = "c0ffee0123456789abcdef0123456789abcdef01"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DOMOVOI_WINDOWS_UPDATE_DIR", str(tmp_path / "wu"))
    monkeypatch.setenv("DOMOVOI_WINDOWS_SIDE_FILE", str(tmp_path / "side" / "side.json"))
    windows_side._TRAY.clear()
    windows_side._TARGET_CACHE.clear()
    yield
    windows_side._TRAY.clear()
    windows_side._TARGET_CACHE.clear()


def _side(tmp_path: Path, doc: Any, root: bool = True, monkeypatch=None) -> None:
    p = tmp_path / "side" / "side.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    if monkeypatch is not None:
        monkeypatch.setattr(windows_side, "_root_only", lambda st: root)


GOOD_SIDE = {"schema": 1, "version": "1.0.0", "build_commit": C, "written_at": "2026-10-22T21:30:00Z"}


# ─── versions ───────────────────────────────────────────────────────────


def test_versions_order_like_the_tray_does() -> None:
    order = ["0.9.0", "1.0.0-rc1", "1.0.0-rc2", "1.0.0-rc10", "1.0.0", "1.0.1-rc1", "1.0.1", "1.1.0", "v2.0.0"]
    for a, b in zip(order, order[1:]):
        assert windows_side.compare_versions(a, b) < 0, (a, b)
        assert windows_side.compare_versions(b, a) > 0, (b, a)
    assert windows_side.compare_versions("1.0.0", "v1.0.0") == 0
    with pytest.raises(ValueError):
        windows_side.compare_versions("one", "1.0.0")


# ─── the report ─────────────────────────────────────────────────────────


def test_no_file_is_a_linux_only_install(tmp_path) -> None:
    assert windows_side.read_side() is None


def test_a_root_owned_report_is_read(tmp_path, monkeypatch) -> None:
    _side(tmp_path, GOOD_SIDE, monkeypatch=monkeypatch)
    assert windows_side.read_side() == {"version": "1.0.0", "build_commit": C, "written_at": "2026-10-22T21:30:00Z",
                                        "setup": None}


def test_a_report_anyone_but_root_could_write_is_not_believed(tmp_path, monkeypatch) -> None:
    _side(tmp_path, GOOD_SIDE, root=False, monkeypatch=monkeypatch)
    assert windows_side.read_side() is None


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX owners")
def test_the_real_owner_check(tmp_path) -> None:
    _side(tmp_path, GOOD_SIDE)
    # This test's own file belongs to the user running it, not root.
    assert (windows_side.read_side() is None) == (os.getuid() != 0)


def test_the_owner_check_trusts_nothing_without_posix_owners(monkeypatch) -> None:
    if hasattr(os, "getuid"):
        monkeypatch.delattr(os, "getuid")
    assert windows_side._root_only(os.stat(__file__)) is False


@pytest.mark.parametrize("doc", [
    "not json",
    {"schema": 2, "version": "1.0.0"},
    {"schema": 1, "version": "1.0; rm -rf /"},
    {"schema": 1},
    "[1, 2]",
])
def test_a_report_that_is_not_one_is_ignored(tmp_path, monkeypatch, doc) -> None:
    _side(tmp_path, doc, monkeypatch=monkeypatch)
    assert windows_side.read_side() is None


def test_a_bad_build_commit_is_dropped_not_shown(tmp_path, monkeypatch) -> None:
    _side(tmp_path, {**GOOD_SIDE, "build_commit": "HEAD; echo"}, monkeypatch=monkeypatch)
    assert windows_side.read_side()["build_commit"] is None


FAILED_SETUP = {"result": "failed", "version": "1.2.1", "step": "checkout",
                "error": "provision-manifest.conf line 54: unknown key docker_debian_key_url",
                "at": "2026-11-15T22:32:00Z", "generation": 13}


def test_the_last_setups_outcome_rides_along(tmp_path, monkeypatch) -> None:
    """2026-11-16: a failed Setup showed only in host.log. DomovoiHost now
    puts its outcome in side.json (windows/common/WindowsSide.cs
    SetupOutcome), for the card."""
    _side(tmp_path, {**GOOD_SIDE, "version": "1.2.1", "setup": FAILED_SETUP}, monkeypatch=monkeypatch)
    side = windows_side.read_side()
    assert side["version"] == "1.2.1"
    assert side["setup"] == FAILED_SETUP
    ok = {"result": "ok", "version": "1.3.0", "step": None, "error": None, "at": "2026-11-16T08:00:00Z", "generation": 14}
    _side(tmp_path, {**GOOD_SIDE, "setup": ok}, monkeypatch=monkeypatch)
    assert windows_side.read_side()["setup"] == ok


@pytest.mark.parametrize("setup,expect", [
    ({"result": "maybe", "at": "2026-11-15T22:32:00Z"}, None),
    ({"result": "failed", "at": "yesterday"}, None),
    ("failed", None),
    ({"result": "failed", "at": "2026-11-15T22:32:00Z", "step": "../x", "version": "1 2",
      "error": "a\x00b" + "x" * 500, "generation": True},
     {"result": "failed", "version": None, "step": None, "at": "2026-11-15T22:32:00Z", "generation": 0}),
    ({"result": "failed", "at": "2026-11-15T22:32:00Z", "error": 7, "generation": -1},
     {"result": "failed", "version": None, "step": None, "error": "no reason was given",
      "at": "2026-11-15T22:32:00Z", "generation": 0}),
])
def test_a_setup_outcome_is_checked_again(tmp_path, monkeypatch, setup, expect) -> None:
    _side(tmp_path, {**GOOD_SIDE, "setup": setup}, monkeypatch=monkeypatch)
    side = windows_side.read_side()
    assert side is not None and side["version"] == "1.0.0", "a bad outcome never costs the version"
    got = side["setup"]
    if expect is None:
        assert got is None
        return
    for k, v in expect.items():
        assert got[k] == v, k
    assert isinstance(got["error"], str) and 0 < len(got["error"]) <= 300 and got["error"].isprintable()


# ─── the target ─────────────────────────────────────────────────────────


class _Proc:
    def __init__(self, out: str, code: int = 0) -> None:
        self.stdout, self.returncode, self.stderr = out, code, ""


def _fake_git(monkeypatch, describe: dict[str, str]) -> list[tuple]:
    calls: list[tuple] = []

    def run(*args: str):
        calls.append(args)
        if args[0] == "describe":
            return _Proc(describe.get("stable" if "--exclude" in args else "any", ""), 0 if describe else 128)
        if args[0] == "rev-parse":
            return _Proc(C)
        return _Proc("", 1)

    monkeypatch.setattr(git_version, "_run", run)
    return calls


def test_the_target_is_the_newest_release_the_running_code_includes(monkeypatch) -> None:
    calls = _fake_git(monkeypatch, {"any": "v1.0.1-rc1\n", "stable": "v1.0.0\n"})
    assert windows_side.target_release("4d6b414", "main") == {"tag": "v1.0.1-rc1", "version": "1.0.1-rc1", "commit": C}
    assert windows_side.target_release("4d6b414", "stable") == {"tag": "v1.0.0", "version": "1.0.0", "commit": C}
    describe = [c for c in calls if c[0] == "describe"]
    assert describe[0][-1] == "4d6b414" and "--exclude" not in describe[0]
    assert "--exclude" in describe[1] and "v*-*" in describe[1], "stable doesn't count release candidates"
    # Cached per running commit.
    windows_side.target_release("4d6b414", "main")
    assert len([c for c in calls if c[0] == "describe"]) == 2


def test_no_release_yet_and_no_running_commit(monkeypatch) -> None:
    _fake_git(monkeypatch, {})
    assert windows_side.target_release("4d6b414", "main") is None
    assert windows_side.target_release("unknown", "main") is None
    _fake_git(monkeypatch, {"any": "not-a-tag\n"})
    windows_side._TARGET_CACHE.clear()
    assert windows_side.target_release("4d6b414", "main") is None


# ─── the state ──────────────────────────────────────────────────────────


@pytest.fixture
def server(tmp_path, monkeypatch):
    """A Windows install whose Linux side runs 4d6b414, on stable, with the
    Windows side at 1.0.0 and v1.0.1 in the code."""
    s: dict[str, Any] = {"side": dict(GOOD_SIDE), "target": {"tag": "v1.0.1", "version": "1.0.1", "commit": C},
                         "channel": "stable", "internet": "always", "busy": False, "last": None}

    def side():
        d = s["side"]
        return None if d is None else {"version": d["version"], "build_commit": d.get("build_commit"),
                                       "written_at": d.get("written_at"), "setup": d.get("setup")}

    monkeypatch.setattr(windows_side, "read_side", side)
    monkeypatch.setattr(windows_side, "target_release", lambda sha, ch: s["target"])
    monkeypatch.setattr(git_version, "boot_sha", lambda: "4d6b414")
    monkeypatch.setattr(git_version, "tracking", lambda: {"channel": s["channel"]})
    monkeypatch.setattr(git_version, "read_last_update", lambda: s["last"])
    monkeypatch.setattr(self_restart, "underway", lambda last=None, mode=None: s["busy"])
    monkeypatch.setattr(egress, "policy", lambda: s["internet"])
    return s


@pytest.mark.asyncio
async def test_the_step_is_needed_when_the_release_is_newer(server) -> None:
    st = await windows_side.tray_state()
    assert st["schema"] == 1 and st["step_needed"] is True and st["why_not"] is None
    assert st["windows"]["version"] == "1.0.0" and st["target"]["tag"] == "v1.0.1"
    card = await windows_side.card_state()
    assert card["present"] and card["step_needed"] and card["follows"] == "releases"
    assert card["tray"] == {"running": False, "seen_at": None, "version": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("change,why", [
    ({"internet": "never"}, "internet_off"),
    ({"target": None}, "no_release"),
    ({"target": {"tag": "v1.0.0", "version": "1.0.0", "commit": C}}, "up_to_date"),
    ({"target": {"tag": "v0.9.0", "version": "0.9.0", "commit": C}}, "up_to_date"),
    ({"side": None}, "no_windows_side"),
])
async def test_why_there_is_no_step(server, change, why) -> None:
    server.update(change)
    st = await windows_side.tray_state()
    assert st["step_needed"] is False and st["why_not"] == why
    card = await windows_side.card_state()
    assert card == {"present": False} if why == "no_windows_side" else card["why_not"] == why


@pytest.mark.asyncio
async def test_the_card_says_a_setup_didnt_finish(server) -> None:
    assert (await windows_side.card_state())["setup"] is None
    server["side"]["setup"] = FAILED_SETUP
    card = await windows_side.card_state()
    assert card["setup"]["result"] == "failed" and card["setup"]["step"] == "checkout"
    assert "setup" not in (await windows_side.tray_state()), "the tray reads its own copy from DomovoiHost"


@pytest.mark.asyncio
@pytest.mark.parametrize("tray", ["9.9.9", "0.0.1", "1.0.1", None])
async def test_the_trays_word_never_decides_the_step(server, tray) -> None:
    """side.json (root's) is authoritative. Any process on the PC can say
    ?tray= over loopback: believed, a higher version would hide a needed
    step, a lower one would ask for one that isn't needed. A lagging
    side.json is the tray's to see through (Updater.cs AlreadyCurrent)."""
    windows_side.note_tray(tray)
    st = await windows_side.tray_state()
    assert st["step_needed"] is True and st["windows"]["version"] == "1.0.0"
    server["target"] = {"tag": "v1.0.0", "version": "1.0.0", "commit": C}
    windows_side._TARGET_CACHE.clear()
    assert (await windows_side.tray_state())["why_not"] == "up_to_date"
    card = await windows_side.card_state()
    assert card["version"] == "1.0.0" and card["tray"]["version"] == tray


@pytest.mark.asyncio
async def test_a_release_with_no_signed_setup_stops_being_offered(server) -> None:
    req, _ = windows_side.make_request(False)
    token = windows_side.claim_request(req["id"])
    windows_side.record_result({"outcome": "no_signed_setup", "request_id": req["id"], "claim": token}, "v1.0.1")
    st = await windows_side.tray_state()
    assert st["step_needed"] is False and st["why_not"] == "unsigned_release"


@pytest.mark.asyncio
async def test_a_request_with_nothing_left_to_do_goes_away(server) -> None:
    req, _ = windows_side.make_request(True)
    assert (await windows_side.tray_state())["request"] == req
    server["busy"] = True
    server["target"] = {"tag": "v1.0.0", "version": "1.0.0", "commit": C}
    assert (await windows_side.tray_state())["request"] == req, "kept while an update runs"
    server["busy"] = False
    assert (await windows_side.tray_state())["request"] is None
    assert windows_side.read_request() is None


def test_the_tray_counts_as_running_for_two_minutes(monkeypatch) -> None:
    t = [1000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    windows_side.note_tray("1.0.0")
    assert windows_side.tray_seen()["running"] and windows_side.tray_seen()["version"] == "1.0.0"
    t[0] += windows_side.TRAY_FRESH_SEC + 1
    assert not windows_side.tray_seen()["running"]
    windows_side.note_tray("not a version")
    assert windows_side.tray_seen()["version"] is None


TRAY_LOG = "C:\\ProgramData\\Domovoi\\updates\\20261022-213000-0a1b2c3d\\setup.log"


@pytest.mark.parametrize(("sent", "shown"), [
    (TRAY_LOG, TRAY_LOG),
    (TRAY_LOG.lower(), TRAY_LOG.lower()),
    ("C:\\Users\\alex\\AppData\\Local\\Temp\\Setup Log.txt", "Setup Log.txt"),
    ("D:\\Profiles\\alex\\setup.log", "setup.log"),
    ("C:\\ProgramData\\Domovoi\\..\\..\\Users\\alex\\setup.log", "setup.log"),
    ("C:\\Users/alex/setup.log", "setup.log"),
    ("C:\\Users\\alex\\", None),
    ("C:\\Users\\alex", None),
])
def test_the_version_answers_log_path_never_names_a_home_folder(sent, shown) -> None:
    doc = windows_side.record_result({"outcome": "failed", "log": sent}, None)
    assert doc["log"] == shown
    assert windows_side.read_result()["log"] == shown


@pytest.mark.parametrize(("sent", "shown"), [
    ("Access to the path 'C:\\Users\\alex\\AppData\\x' is denied.",
     "Access to the path '(a file on the PC)' is denied."),
    ("Couldn't write C:\\Users\\John Smith\\Temp\\setup.log: full", "Couldn't write setup.log: full"),
    ("Path 'C:\\Users\\O'Brien\\a.txt' is locked", "Path 'a.txt' is locked"),
    ("no room in C:/Users/alex", "no room in (a file on the PC)"),
    ("see C:\\ProgramData\\Domovoi\\updates\\setup.log", "see C:\\ProgramData\\Domovoi\\updates\\setup.log"),
    ("\\\\nas\\alex\\thing failed", "(a file on the PC)"),
    ("\\\\?\\C:\\Users\\alex\\f", "\\\\?\\(a file on the PC)"),
    ("cp: /home/alex/x: denied", "cp: (a file on the PC): denied"),
    ("cp: /mnt/c/Users/alex/a.log: denied", "cp: a.log: denied"),
    ("cp: /c/Users/alex/thing: denied", "cp: (a file on the PC): denied"),
    ("\\\\?\\UNC\\nas\\alex\\thing failed", "(a file on the PC)"),
    ("The download from https://github.com/home/x failed", "The download from https://github.com/home/x failed"),
    ("Setup ended without saying how it went.", "Setup ended without saying how it went."),
])
def test_the_details_paths_never_name_a_home_folder(sent, shown) -> None:
    doc = windows_side.record_result({"outcome": "failed", "detail": sent}, None)
    assert doc["detail"] == shown
    assert windows_side.read_result()["detail"] == shown
    assert "alex" not in shown.replace("https://", "") and "Smith" not in doc["detail"]


_OURS = "C:\\ProgramData\\Domovoi\\a.tmp"


@pytest.mark.parametrize(("sent", "shown"), [
    # Each path in a message is judged on its own.
    (f"copy {_OURS} to \\\\wsl.localhost\\Ubuntu\\home\\sam\\x failed",
     f"copy {_OURS} to (a file on the PC)"),
    (f"copy {_OURS} to /home/sam/x failed", f"copy {_OURS} to (a file on the PC)"),
    ("open //wsl.localhost/Ubuntu/home/sam/x", "open (a file on the PC)"),
    ("error:/home/sam/x", "error:(a file on the PC)"),
    ("error:\\\\nas\\sam\\x", "error:(a file on the PC)"),
    ("/mnt/c/users/sam/x.log", "x.log"),
    ("see /home/sam/domovoi/u.log", "see u.log"),
    ("open file:///home/sam/x", "open file:(a file on the PC)"),
    ("\\\\wsl$\\Ubuntu\\home\\sam", "(a file on the PC)"),
    (f"{_OURS} and //nas/sam/x", f"{_OURS} and (a file on the PC)"),
    ("get https://example.com/users/x failed", "get https://example.com/users/x failed"),
    ("failed.\\\\nas\\sam\\x", "failed.(a file on the PC)"),
    ("(5)\\\\nas\\sam\\x", "(5)(a file on the PC)"),
])
def test_every_path_in_a_message_is_judged_on_its_own(sent, shown) -> None:
    got = windows_side._scrub_paths(sent)
    assert got == shown
    assert "sam" not in got


@pytest.mark.parametrize("path", ["/home/sam/x", "\\\\nas\\sam\\x", "C:\\Users\\sam"])
def test_a_path_on_its_own_line_is_still_cut(path) -> None:
    doc = windows_side.record_result({"outcome": "failed", "detail": f"cannot open\r\n\t{path}"}, None)
    assert doc["detail"] == "cannot open (a file on the PC)"


def test_a_result_kept_by_an_older_core_is_cut_when_read() -> None:
    windows_side.record_result({"outcome": "failed", "log": TRAY_LOG}, None)
    path = windows_side.state_dir() / "result.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["log"] = "C:\\Users\\alex\\setup.log"
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert windows_side.read_result()["log"] == "setup.log"


def test_a_result_keeps_known_outcomes_and_plain_text_only() -> None:
    req, _ = windows_side.make_request(False)
    token = windows_side.claim_request(req["id"])
    doc = windows_side.record_result({"outcome": "repair_failed", "request_id": req["id"], "claim": token,
                                      "detail": "Setup failed\x1b[31m at venv", "log": "C:\\Users\\k\\setup.log",
                                      "version": "1.0.1"}, "v1.0.1")
    assert doc["detail"] == "Setup failed[31m at venv" and doc["log"] == "setup.log"
    assert windows_side.read_request() is None, "the request it answers is done"
    assert windows_side.read_result()["outcome"] == "repair_failed"
    doc = windows_side.record_result({"outcome": "declined", "log": "\\\\evil\\share\\x", "version": "x"}, None)
    assert doc["log"] is None and doc["version"] is None
    with pytest.raises(ValueError):
        windows_side.record_result({"outcome": "run_this"}, None)


def test_the_tray_menus_linux_part_is_no_windows_result() -> None:
    """2026-11-14: the 1.1.0 tray's "Update Domovoi" ran the Linux part only
    and reported a bare "ok" (no request, no version); the core stamped the
    release the Linux side then included (v1.2.0) on it, and the card read
    it as the Windows side updating while it stayed at 1.1.0."""
    doc = windows_side.record_result({"outcome": "ok", "detail": None, "log": None, "version": None}, "v1.2.0")
    assert doc["kind"] == "linux" and doc["tag"] is None
    assert windows_side.read_result()["kind"] == "linux"
    doc = windows_side.record_result({"outcome": "nothing_new"}, "v1.2.0")
    assert doc["kind"] == "linux"
    # A Setup run's "ok" always names the release it installed.
    doc = windows_side.record_result({"outcome": "ok", "version": "1.2.0"}, "v1.2.0")
    assert doc["kind"] == "windows" and doc["tag"] == "v1.2.0"
    # Failures stay the Windows step's unless the tray says otherwise.
    assert windows_side.record_result({"outcome": "declined"}, "v1.2.0")["kind"] == "windows"
    doc = windows_side.record_result({"outcome": "linux_failed", "kind": "linux"}, "v1.2.0")
    assert doc["kind"] == "linux" and doc["tag"] is None
    assert windows_side.record_result({"outcome": "ok", "kind": "bogus"}, None)["kind"] == "linux"
    req, _ = windows_side.make_request(False)
    token = windows_side.claim_request(req["id"])
    doc = windows_side.record_result({"outcome": "nothing_new", "request_id": req["id"], "claim": token}, "v1.2.0")
    assert doc["kind"] == "windows", "an answer to the dashboard's request is the Windows step's"


def test_a_result_file_from_an_earlier_core_is_read_by_what_ran() -> None:
    """The live result.json of 2026-11-14, written before ``kind``."""
    d = windows_side.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "result.json").write_text(json.dumps({
        "outcome": "ok", "detail": None, "log": None, "version": None, "at": "2026-11-14T05:53:23Z",
        "request_id": None, "tag": "v1.2.0", "after_linux": False}), encoding="utf-8")
    r = windows_side.read_result()
    assert r["kind"] == "linux" and r["tag"] is None and r["outcome"] == "ok"


def test_after_linux_from_the_tray_only_for_its_own_run() -> None:
    doc = windows_side.record_result({"outcome": "declined", "after_linux": True}, "v1.2.0")
    assert doc["after_linux"] is True, "the menu run's Windows part after its Linux part"
    req, _ = windows_side.make_request(False, after_linux=False)
    token = windows_side.claim_request(req["id"])
    doc = windows_side.record_result({"outcome": "declined", "request_id": req["id"], "claim": token,
                                      "after_linux": True}, "v1.2.0")
    assert doc["after_linux"] is False, "a request's own flag wins"


def test_a_release_tagged_on_running_code_is_seen_without_a_restart(monkeypatch) -> None:
    """2026-11-14: v1.2.0 was tagged on a commit already on main. Cached
    until the restart, a core running that commit would never have offered
    the Windows side its release."""
    t = [1000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    _fake_git(monkeypatch, {"any": "v1.1.0\n"})
    assert windows_side.target_release("788c2a9", "main")["tag"] == "v1.1.0"
    _fake_git(monkeypatch, {"any": "v1.2.0\n"})
    assert windows_side.target_release("788c2a9", "main")["tag"] == "v1.1.0", "cached for a while"
    t[0] += windows_side.TARGET_CACHE_SEC + 1
    assert windows_side.target_release("788c2a9", "main")["tag"] == "v1.2.0"


def test_a_result_for_another_request_leaves_the_current_one() -> None:
    req, _ = windows_side.make_request(False)
    with pytest.raises(PermissionError):
        windows_side.record_result({"outcome": "declined", "request_id": "0" * 16}, None)
    assert windows_side.read_request() == req


# ─── review round 1: one run per press, one tray per run ────────────────


def test_a_second_press_joins_the_waiting_request() -> None:
    """Review probe (probe_requests.py): a second dashboard press while one
    waits used to replace it, and a declined run then left the second one
    behind for another prompt."""
    a, joined_a = windows_side.make_request(True, after_linux=True)
    b, joined_b = windows_side.make_request(False)
    assert not joined_a and joined_b and b["id"] == a["id"]
    assert windows_side.read_request()["on_this_pc"] is True, "the first press's request, unchanged"
    token = windows_side.claim_request(a["id"])
    windows_side.record_result({"outcome": "declined", "request_id": a["id"], "claim": token}, "v1.0.1")
    assert windows_side.read_request() is None, "no queued second run after the declined one"
    assert windows_side.read_result()["after_linux"] is True, "worded by what ran"
    c, joined_c = windows_side.make_request(False)
    assert not joined_c and c["id"] != a["id"] and windows_side.read_result() is None


def test_only_one_tray_claims_a_request() -> None:
    req, _ = windows_side.make_request(True)
    first = windows_side.claim_request(req["id"])
    assert first and windows_side.claim_request(req["id"]) is None, "the second account's tray gets nothing"
    assert windows_side.read_request()["claimed"] is True
    assert windows_side.claim_request("f" * 16) is None, "not the request"
    windows_side.clear_request()
    assert windows_side.claim_request(req["id"]) is None, "gone"


def test_only_the_claiming_tray_answers_and_marks_a_release() -> None:
    """Review probe: any loopback POST could end a request and hide a release
    for good (no_signed_setup)."""
    req, _ = windows_side.make_request(True)
    token = windows_side.claim_request(req["id"])
    with pytest.raises(PermissionError):
        windows_side.record_result({"outcome": "no_signed_setup", "request_id": req["id"], "claim": "nope"}, "v1.0.1")
    with pytest.raises(PermissionError):
        windows_side.record_result({"outcome": "no_signed_setup", "request_id": req["id"]}, "v1.0.1")
    # No request id (the tray menu's own run, or a stray caller): shown, and
    # nothing else.
    windows_side.record_result({"outcome": "no_signed_setup"}, "v1.0.1")
    assert windows_side._unsigned() == [] and windows_side.read_request() is not None
    windows_side.record_result({"outcome": "no_signed_setup", "request_id": req["id"], "claim": token}, "v1.0.1")
    assert windows_side._unsigned() == ["v1.0.1"] and windows_side.read_request() is None


def test_the_tray_is_remembered_across_a_core_restart(monkeypatch) -> None:
    """Review: after every one-press update the restarted core forgot the
    tray, and the card said "sign in on the PC to finish" until its next
    30 s poll."""
    t = [1000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    windows_side.note_tray("1.0.0")
    windows_side._TRAY.clear()             # the core restarts
    t[0] += 45
    seen = windows_side.tray_seen()
    assert seen["running"] and seen["version"] == "1.0.0"
    t[0] += windows_side.TRAY_FRESH_SEC
    assert not windows_side.tray_seen()["running"], "absent for two minutes is absent"


def test_the_core_records_its_commit_for_the_trays_linux_part() -> None:
    windows_side.record_core_boot("4d6b414")
    assert windows_side.core_boot_sha() == "4d6b414"
    windows_side.record_core_boot("not a sha")
    assert windows_side.core_boot_sha() == "4d6b414"


# ─── the routes ─────────────────────────────────────────────────────────


def _core(peer=LOOPBACK) -> TestClient:
    return TestClient(core_app, base_url="http://127.0.0.1:6370", client=peer,
                      headers={"X-Requested-With": "DomovoiTray"})


def test_the_tray_reads_the_state_over_loopback_only(server, monkeypatch) -> None:
    r = _core().get("/v1/windows/update", params={"tray": "1.0.0"})
    assert r.status_code == 200 and r.json()["step_needed"] is True
    assert r.headers["cache-control"] == "no-store"
    assert windows_side.tray_seen()["running"], "the poll says a tray is there"
    r = _core(LAN).get("/v1/windows/update")
    assert r.status_code == 403 and r.json()["reason"] == "not_local"
    for h in ("X-Forwarded-For", "Forwarded", "X-Real-IP", "X-Forwarded-Host"):
        r = _core().get("/v1/windows/update", headers={h: "127.0.0.1"})
        assert r.status_code == 403, h


def test_the_tray_reports_over_loopback_only(server) -> None:
    req, _ = windows_side.make_request(False)
    r = _core(LAN).post("/v1/windows/update/claim", json={"request_id": req["id"]})
    assert r.status_code == 403 and r.json()["reason"] == "not_local"
    r = _core().post("/v1/windows/update/claim", json={"request_id": req["id"]}, headers={"X-Forwarded-For": "1.2.3.4"})
    assert r.status_code == 403
    r = _core().post("/v1/windows/update/claim", json={"request_id": req["id"]})
    assert r.status_code == 200
    token = r.json()["claim"]
    r = _core().post("/v1/windows/update/claim", json={"request_id": req["id"]})
    assert r.status_code == 409 and r.json()["reason"] == "claimed", "a second tray"
    r = _core(LAN).post("/v1/windows/update/result", json={"outcome": "ok", "request_id": req["id"], "claim": token})
    assert r.status_code == 403
    r = _core().post("/v1/windows/update/result", json={"outcome": "ok", "request_id": req["id"], "claim": token},
                     headers={"X-Forwarded-For": "10.0.0.9"})
    assert r.status_code == 403
    r = _core().post("/v1/windows/update/result", json={"outcome": "ok", "request_id": req["id"], "claim": "wrong"})
    assert r.status_code == 403 and windows_side.read_request() is not None, "not the claiming tray"
    r = _core().post("/v1/windows/update/result", json={"outcome": "ok", "request_id": req["id"], "claim": token, "version": "1.0.1"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert windows_side.read_result()["outcome"] == "ok" and windows_side.read_request() is None
    assert _core().post("/v1/windows/update/result", json={"outcome": "whatever"}).status_code == 422


def _gates(method: str, path: str) -> list:
    from domovoi.tests.route_walk import iter_route_contexts

    def calls(dependant):
        for dep in getattr(dependant, "dependencies", ()) if dependant else ():
            if dep.call is not None:
                yield dep.call
            yield from calls(dep)

    for rc in iter_route_contexts(core_app.routes):
        if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or set()):
            return list(calls(getattr(rc, "dependant", None)))
    raise AssertionError(f"{method} {path} is not a core route")


def test_the_tray_says_it_has_seen_a_request(server, monkeypatch) -> None:
    """2026-11-14: a request from a phone reached the tray, whose only sign
    was a 30-second notification; the card couldn't tell "the PC has it"
    from "nothing happened". The tray's poll now says it noticed the
    request (``seen``), once, and the card shows when."""
    t = [1000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    req, _ = windows_side.make_request(False)
    assert req["seen_at"] is None and windows_side.read_request()["seen_at"] is None
    r = _core().get("/v1/windows/update", params={"tray": "1.2.1", "seen": "f" * 16})
    assert r.status_code == 200 and r.json()["request"]["seen_at"] is None, "not this request: nothing"
    t[0] = 1060.0
    r = _core().get("/v1/windows/update", params={"tray": "1.2.1", "seen": req["id"]})
    assert r.json()["request"]["seen_at"] == "1970-01-01T00:17:40Z"
    t[0] = 2000.0
    assert windows_side.note_seen(req["id"]) is False, "kept once: the first time"
    assert windows_side.read_request()["seen_at"] == "1970-01-01T00:17:40Z"
    assert _core(LAN).get("/v1/windows/update", params={"seen": req["id"]}).status_code == 403
    for bad in (None, 5, "../x", "F" * 16, "a" * 17):
        assert windows_side.note_seen(bad) is False
    # A new request starts unseen; a withdrawn one takes its mark along.
    windows_side.clear_request()
    assert not (windows_side.state_dir() / "seen.json").exists()
    req2, _ = windows_side.make_request(False)
    assert req2["seen_at"] is None
    assert windows_side.note_seen(req2["id"]) is True
    token = windows_side.claim_request(req2["id"])
    windows_side.record_result({"outcome": "declined", "request_id": req2["id"], "claim": token}, "v1.0.1")
    req3, _ = windows_side.make_request(False)
    assert windows_side.read_request()["seen_at"] is None and req3["id"] != req2["id"]


@pytest.mark.asyncio
async def test_the_card_gets_the_requests_seen_time(server) -> None:
    req, _ = windows_side.make_request(False)
    windows_side.note_seen(req["id"])
    card = await windows_side.card_state()
    assert card["request"]["seen_at"] and card["request"]["claimed"] is False


def test_the_admin_request_is_the_security_tier() -> None:
    assert admin_auth.require_admin_security in _gates("POST", "/v1/admin/windows/request")
    assert admin_auth.require_admin_security in _gates("POST", "/v1/admin/windows/request/cancel")


@pytest.fixture
def as_admin(monkeypatch):
    core_app.dependency_overrides[admin_auth.require_admin_security] = lambda: None

    async def not_frozen(*a, **k):
        return None

    monkeypatch.setattr(container_freeze, "require_unfrozen", not_frozen)
    yield
    core_app.dependency_overrides.pop(admin_auth.require_admin_security, None)


def test_an_admin_asks_for_the_step(server, as_admin) -> None:
    r = _core().post("/v1/admin/windows/request", json={"on_this_pc": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] and body["request"]["on_this_pc"] is True and body["tray"]["running"] is False
    assert body["joined"] is False
    again = _core().post("/v1/admin/windows/request", json={"on_this_pc": False}).json()
    assert again["joined"] is True and again["request"]["id"] == body["request"]["id"], "a second press joins"
    assert windows_side.read_request()["id"] == body["request"]["id"]
    assert _core().post("/v1/admin/windows/request/cancel").json() == {"ok": True}
    assert windows_side.read_request() is None


@pytest.mark.parametrize("change,words", [
    ({"internet": "never"}, "internet access is turned off"),
    ({"side": None}, "isn't a Windows install"),
    ({"target": {"tag": "v1.0.0", "version": "1.0.0", "commit": C}}, "up to date"),
])
def test_no_request_when_there_is_no_step(server, as_admin, change, words) -> None:
    server.update(change)
    r = _core().post("/v1/admin/windows/request", json={})
    assert r.status_code == 409 and words in r.json()["detail"]
    assert windows_side.read_request() is None


@pytest.mark.asyncio
async def test_the_version_card_gets_the_windows_side(server, monkeypatch) -> None:
    from domovoi import main as core_main

    async def fake_state():
        return {"restart_required": False}

    monkeypatch.setattr(git_version, "version_state", fake_state)
    from domovoi import loop_watchdog

    monkeypatch.setattr(loop_watchdog, "last_stall", lambda: None)
    state = await core_main.admin_version()
    assert state["windows_side"]["present"] and state["windows_side"]["version"] == "1.0.0"
    server["side"] = None
    state = await core_main.admin_version()
    assert state["windows_side"] == {"present": False}


def test_the_web_says_whether_the_browser_is_on_the_pc(monkeypatch) -> None:
    from web.backend.api import config as web_config
    from web.backend.main import app as web_app

    sent: list[dict] = []

    async def post_admin(path, body, headers=None, timeout=None):
        sent.append({"path": path, "body": body})
        return 200, {"ok": True, "request": {"id": "a" * 16}, "tray": {"running": True}}

    monkeypatch.setattr(web_config, "post_admin", post_admin)
    web_app.dependency_overrides[admin_auth.require_admin_security] = lambda: None
    try:
        def call(peer, **headers):
            c = TestClient(web_app, base_url="http://127.0.0.1:6369", client=peer,
                           headers={"X-Requested-With": "domovoi-tests", **headers})
            return c.post("/api/config/version/windows-request", json={})
        assert call(LOOPBACK).status_code == 200
        assert call(LAN).status_code == 200
        assert call(LOOPBACK, **{"X-Forwarded-For": "192.168.1.40"}).status_code == 200
    finally:
        web_app.dependency_overrides.pop(admin_auth.require_admin_security, None)
    assert [s["body"]["on_this_pc"] for s in sent] == [True, False, False]
    assert all(s["body"]["after_linux"] is False for s in sent)
    assert all(s["path"] == "/v1/admin/windows/request" for s in sent)


# ─── the tray's Linux part ──────────────────────────────────────────────


@pytest.fixture
def linux(monkeypatch):
    s: dict[str, Any] = {"internet_off": False, "frozen": False, "busy": False, "last": None,
                         "check": {"behind": 2, "ahead": 0, "upstream": True, "upstream_sha": "f" * 40, "error": None},
                         "pull": {"pulled": True, "new_sha": "bbbbbbb"}, "shas": ["aaaaaaa", "bbbbbbb"],
                         "applied": "a" * 40, "restart": {"ok": True}, "calls": []}

    async def is_frozen(*a, **k):
        return s["frozen"]

    async def commits_behind():
        s["calls"].append("check")
        return s["check"]

    async def pull():
        s["calls"].append("pull")
        return s["pull"]

    async def current_sha():
        return s["shas"][0] if "pull" not in s["calls"] else s["shas"][-1]

    async def restart():
        s["calls"].append("restart")
        return s["restart"]

    monkeypatch.setattr(egress, "internet_turned_off", lambda: s["internet_off"])
    monkeypatch.setattr(container_freeze, "is_frozen", is_frozen)
    monkeypatch.setattr(git_version, "read_last_update", lambda: s["last"])
    monkeypatch.setattr(self_restart, "underway", lambda last=None, mode=None: s["busy"])
    monkeypatch.setattr(git_version, "commits_behind", commits_behind)
    monkeypatch.setattr(git_version, "pull", pull)
    monkeypatch.setattr(git_version, "current_sha", current_sha)
    monkeypatch.setattr(self_restart, "restart", restart)
    monkeypatch.setattr(windows_side, "_applied_sha", lambda: s["applied"])

    async def mid_upgrade():
        return s.get("mid_upgrade", False)

    monkeypatch.setattr(satellite_update_all, "mid_upgrade_elsewhere", mid_upgrade)
    return s


@pytest.mark.asyncio
async def test_the_pull_records_the_cores_commit_as_its_rollback_baseline(linux, monkeypatch) -> None:
    """Review: in its own process boot_sha() was "unknown", so the pull
    recorded HEAD as the commit to roll back to."""
    windows_side.record_core_boot("a" * 40)
    monkeypatch.setattr(git_version, "_BOOT_SHA", None)
    seen = []

    async def pull():
        seen.append(git_version.boot_sha())
        linux["calls"].append("pull")
        return linux["pull"]

    monkeypatch.setattr(git_version, "pull", pull)
    r = await windows_side.linux_update()
    assert r["started"] and seen == ["a" * 40]


def test_a_claimed_step_counts_as_running_until_it_is_answered(monkeypatch) -> None:
    t = [1_800_000_000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    assert windows_side.step_running() is False
    req, _ = windows_side.make_request(on_this_pc=True)
    assert windows_side.step_running() is False          # asked, not started
    token = windows_side.claim_request(req["id"])
    windows_side.clear_request()                         # the new version reported early
    assert windows_side.step_running() is True
    windows_side.record_result({"outcome": "ok", "request_id": req["id"], "claim": token}, None)
    assert windows_side.step_running() is False
    windows_side.record_result({"outcome": "ok"}, None)  # the tray menu's own run
    assert windows_side.step_running() is False
    req, _ = windows_side.make_request(on_this_pc=True)
    windows_side.claim_request(req["id"])
    t[0] += windows_side.STEP_RUNNING_MAX_SEC + 1
    assert windows_side.step_running() is False          # that tray is gone


def test_a_new_windows_side_with_no_setup_outcome_yet_is_at_work(monkeypatch) -> None:
    t = 1_800_000_000.0
    monkeypatch.setattr(windows_side, "_now", lambda: t)
    side = {"version": "1.6.2", "written_at": windows_side._iso(t - 60), "setup": {"version": "1.6.1"}}
    monkeypatch.setattr(windows_side, "read_side", lambda: side)
    assert windows_side.setup_at_work() is True
    side["setup"] = {"version": "1.6.2"}
    assert windows_side.setup_at_work() is False
    side["setup"], side["written_at"] = {"version": "1.6.1"}, windows_side._iso(t + 30)
    assert windows_side.setup_at_work() is True             # Windows' clock ahead
    side["written_at"] = windows_side._iso(t - 4 * 3600)
    assert windows_side.setup_at_work() is False


@pytest.mark.asyncio
async def test_the_tray_update_is_marked_while_it_runs(linux, monkeypatch) -> None:
    """The core starts no satellite upgrade meanwhile."""
    seen = []

    async def pull():
        seen.append(windows_side.linux_update_running())
        linux["calls"].append("pull")
        return linux["pull"]

    monkeypatch.setattr(git_version, "pull", pull)
    await windows_side.linux_update()
    assert seen == [True] and windows_side.linux_update_running() is False


@pytest.mark.asyncio
async def test_the_tray_update_waits_for_a_satellite_mid_upgrade(linux) -> None:
    linux["mid_upgrade"] = True
    r = await windows_side.linux_update()
    assert not r["ok"] and "satellite" in r["error"] and linux["calls"] == []


@pytest.mark.asyncio
async def test_behind_it_checks_pulls_and_starts_the_update_unit(linux) -> None:
    r = await windows_side.linux_update()
    assert r == {"ok": True, "started": True, "nothing_new": False, "error": None, "from_sha": "aaaaaaa", "to_sha": "bbbbbbb"}
    assert linux["calls"] == ["check", "pull", "restart"]


@pytest.mark.asyncio
async def test_nothing_new_is_said_and_nothing_restarts(linux) -> None:
    linux["check"] = {**linux["check"], "behind": 0}
    linux["shas"] = ["a" * 40]
    r = await windows_side.linux_update()
    assert r["ok"] and r["nothing_new"] and not r["started"]
    assert linux["calls"] == ["check"]


@pytest.mark.asyncio
async def test_pulled_code_not_yet_applied_is_applied(linux) -> None:
    linux["check"] = {**linux["check"], "behind": 0}
    linux["shas"] = ["b" * 40]
    r = await windows_side.linux_update()
    assert r["started"] and linux["calls"] == ["check", "restart"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change,words,calls", [
    ({"internet_off": True}, "internet access is turned off", []),
    ({"frozen": True}, "container guard", []),
    ({"busy": True}, "already under way", []),
    ({"check": {"behind": 0, "upstream": False, "error": "can't reach the update server"}}, "update check failed", ["check"]),
    ({"last": {"bad_sha": "f" * 40}}, "rolled back", ["check"]),
    ({"pull": {"pulled": False, "error": "diverged"}}, "pull failed: diverged", ["check", "pull"]),
    ({"restart": {"ok": False, "error": "no sudoers grant"}}, "restart didn't start", ["check", "pull", "restart"]),
])
async def test_the_dashboards_refusals(linux, change, words, calls) -> None:
    linux.update(change)
    r = await windows_side.linux_update()
    assert not r["ok"] and not r["started"] and words in r["error"], r
    assert linux["calls"] == calls


def test_the_cli_prints_one_json_line(linux, capsys) -> None:
    assert windows_side.main(["linux-update"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert json.loads(out[-1])["started"] is True
    assert windows_side.main(["something"]) == 2


def test_a_clock_stepped_back_a_little_keeps_the_holds(monkeypatch) -> None:
    t = [1_800_000_000.0]
    monkeypatch.setattr(windows_side, "_now", lambda: t[0])
    req, _ = windows_side.make_request(on_this_pc=True)
    windows_side.claim_request(req["id"])
    windows_side._write_json(windows_side._MARK, {"at": t[0]})
    t[0] -= 120
    assert windows_side.step_running() is True
    assert windows_side.linux_update_running() is True
    t[0] -= 3600                                         # far off: stale
    assert windows_side.step_running() is False
    assert windows_side.linux_update_running() is False
