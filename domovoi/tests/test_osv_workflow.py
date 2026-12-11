""".github/workflows/osv.yml: OSV-Scanner over the lock files.

Pure file checks, no network, no DB. The scanner binary is pinned by version
and SHA-256 and every action by commit SHA; the token is read-only and there
is no secret; the job scans the lock files it should (every one that exists,
named in the workflow) and fails on a vulnerability; and every accepted
advisory in osv-scanner.toml (the root one, and any beside a lock file in its
own folder, which is the one OSV-Scanner reads when OpenSSF Scorecard runs it
over the repo) has a reason and an expiry date that is not too far away.
"""

from __future__ import annotations

import datetime
import os
import re
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
TEXT = (REPO / ".github" / "workflows" / "osv.yml").read_text(encoding="utf-8")
DOC = yaml.safe_load(TEXT)
CONFIG = tomllib.loads((REPO / "osv-scanner.toml").read_text(encoding="utf-8"))
#: Folders never searched for osv-scanner.toml: hidden ones (.git, and
#: .claude, which can hold other worktrees), installed packages, build output.
_SKIP_DIRS = {"node_modules", "build", "__pycache__", "venv"}


def _all_configs() -> list[Path]:
    found = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in _SKIP_DIRS]
        if "osv-scanner.toml" in files:
            found.append(Path(root) / "osv-scanner.toml")
    return sorted(found)

#: Every file the blocking step has to name.
BLOCKING = [
    "requirements.lock",
    "requirements-linux-py314.lock",
    "requirements-linux-py314-no-deps.lock",
    "satellite/locks/pc-*.txt",
    "satellite/locks/pi-bootstrap.txt",
    "scripts/g2p/requirements-train.txt",
    "scripts/wake_word/docker/requirements.txt",
    "scripts/wake_word/docker/requirements.lock",
    "scripts/wake_word/docker/torch-cpu.lock",
    "windows/installer/art/requirements.txt",
]


def _steps():
    return DOC["jobs"]["scan"]["steps"]


def test_it_runs_on_main_on_changes_daily_and_by_hand():
    on = DOC.get("on", DOC.get(True))  # YAML 1.1 reads a bare `on` as true
    assert on["push"] == {"branches": ["main"]}
    assert on["schedule"] and re.fullmatch(r"\d+ \d+ \* \* \*", on["schedule"][0]["cron"]), "daily"
    assert "workflow_dispatch" in on
    paths = on["pull_request"]["paths"]
    assert ".github/workflows/osv.yml" in paths and "osv-scanner.toml" in paths
    assert "requirements*.lock" in paths and "satellite/locks/**" in paths


def test_token_is_read_only_and_no_secret():
    assert DOC["permissions"] == {"contents": "read"}
    assert DOC["jobs"]["scan"]["permissions"] == {"contents": "read"}
    assert "secrets." not in TEXT and "GITHUB_TOKEN" not in TEXT
    checkout = next(s for s in _steps() if "checkout" in s.get("uses", ""))
    assert checkout["with"]["persist-credentials"] is False


def test_every_action_is_pinned_by_sha():
    refs = re.findall(r"uses:\s*(\S+)\s*(#.*)?", TEXT)
    assert refs
    for ref, comment in refs:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), ref
        assert re.match(r"#\s*v\d+\.\d+\.\d+", comment), ref


def test_the_scanner_binary_is_pinned_by_version_and_sha256():
    env = DOC["env"]
    assert re.fullmatch(r"v\d+\.\d+\.\d+", env["OSV_SCANNER_VERSION"])
    assert re.fullmatch(r"[0-9a-f]{64}", env["OSV_SCANNER_SHA256"].split()[0])
    install = next(s for s in _steps() if "Install" in s.get("name", ""))["run"]
    assert "sha256sum -c -" in install
    assert install.index("sha256sum -c -") < install.index("chmod +x"), "checked before it can run"
    assert "releases/download/${OSV_SCANNER_VERSION}/" in install
    assert "osv-scanner@" not in TEXT and "go install" not in TEXT


def test_the_blocking_scan_names_every_lock_and_fails_on_a_finding():
    scan = next(s for s in _steps() if s.get("name", "").startswith("Scan the lock files"))
    run = scan["run"]
    for f in BLOCKING:
        assert f in run, f
    assert "--config osv-scanner.toml" in run and "--no-resolve" in run
    assert "|| true" not in run and not scan.get("continue-on-error")
    assert scan.get("if") is None


TOR = "native/domovoi-tor"


def test_away_chat_s_tor_lock_blocks_with_the_config_beside_it():
    """native/domovoi-tor/Cargo.lock (Arti, in both phone apps) blocks
    too, in its own step, with the osv-scanner.toml beside it: the file
    OpenSSF Scorecard's run reads for that lock (the scanner's per-folder
    lookup). --config names it, as --config replaces that lookup; the root
    osv-scanner.toml never covers it."""
    on = DOC.get("on", DOC.get(True))
    paths = on["pull_request"]["paths"]
    assert f"{TOR}/Cargo.lock" in paths and f"{TOR}/osv-scanner.toml" in paths
    (step,) = [s for s in _steps() if s.get("name", "").startswith("Scan away chat's Tor")]
    run = step["run"]
    assert "dir=native/domovoi-tor" in run
    assert '--config "$dir/osv-scanner.toml" --no-resolve -L "Cargo.lock:$dir/Cargo.lock"' in run
    assert "--config osv-scanner.toml" not in run
    assert "|| true" not in run and not step.get("continue-on-error")
    assert step["if"] == "${{ !cancelled() }}", "it runs, and fails, even when the Python scan failed"
    for f in ("Cargo.lock", "osv-scanner.toml"):
        assert f'"$dir/{f}"' in run, f"a missing {f} stops the step"
    names = [s.get("name", "") for s in _steps()]
    assert names.index(step["name"]) > next(i for i, n in enumerate(names) if n.startswith("Scan the lock files"))


def test_the_tor_lock_s_config_is_in_place():
    """The Arti 0.49 change (native/domovoi-tor/Cargo.lock, and the six
    accepted advisories beside it) must be on main before the step above
    can pass: this fails until it is, so a pull request with the scan alone
    can't merge first."""
    assert (REPO / TOR / "Cargo.lock").is_file()
    assert (REPO / TOR / "osv-scanner.toml").is_file(), (
        "merge the Arti 0.49 change (native/domovoi-tor/osv-scanner.toml) first")


def test_what_the_scan_names_exists():
    for f in BLOCKING:
        assert list(REPO.glob(f)), f
    assert (REPO / "android/gradle/verification-metadata.xml").is_file()


def test_the_android_report_does_not_fail_the_job():
    info = next(s for s in _steps() if s.get("name", "").startswith("Report"))
    assert info["continue-on-error"] is True
    assert "verification-metadata.xml:android/gradle/verification-metadata.xml" in info["run"]
    assert "GITHUB_STEP_SUMMARY" in info["run"]
    # The wake trainer's locks block now (they used to be listed here).
    assert "wake_word" not in info["run"]


HELPER_LOCK = "domovoi/fh_direct/package-lock.json"


def test_the_fast_transfer_helper_s_npm_lock_blocks_when_it_is_there():
    """The fast-transfer helper's npm packages parse UDP from the internet
    (R8-SUPPLY-1). Its lock blocks in its own step with the root config. It
    reaches main with 1.6.0, so a tree without it skips the step with a
    note instead of failing; a tree with it is scanned."""
    on = DOC.get("on", DOC.get(True))
    assert HELPER_LOCK in on["pull_request"]["paths"]
    (step,) = [s for s in _steps() if s.get("name", "").startswith("Scan the fast-transfer helper")]
    run = step["run"]
    assert f"f={HELPER_LOCK}" in run
    assert '--config osv-scanner.toml --no-resolve -L "package-lock.json:$f"' in run
    assert "|| true" not in run and not step.get("continue-on-error")
    assert step["if"] == "${{ !cancelled() }}"
    # The only way out without scanning is the helper being absent; with
    # the helper there, a missing lock fails rather than skips.
    assert run.count("exit 0") == 1
    assert run.index("[ ! -f domovoi/fh_direct/package.json ]") < run.index("exit 0")
    assert '[ ! -f "$f" ]' not in run
    missing = '[ -f "$f" ] || {'
    assert run.index("exit 0") < run.index(missing) < run.index("./osv-scanner")
    assert "exit 2" in run[run.index(missing):]
    names = [s.get("name", "") for s in _steps()]
    assert names.index(step["name"]) < next(i for i, n in enumerate(names) if n.startswith("Report"))


CALLS_DIR = "native/domovoi-calls/third_party"


def test_the_calls_library_s_c_submodules_block_by_commit():
    """libsodium, opus, libuv and libudx (R8-SUPPLY-1) are scanned by their
    gitlink commits, written as the scanner's custom lockfile. The folder
    reaches main with 1.6.0; a tree without it skips with a note."""
    on = DOC.get("on", DOC.get(True))
    paths = on["pull_request"]["paths"]
    for p in (f"{CALLS_DIR}/**", ".gitmodules", "scripts/dev/osv_submodules.py"):
        assert p in paths, p
    (step,) = [s for s in _steps() if s.get("name", "").startswith("Scan the calls library's C submodules")]
    run = step["run"]
    assert f"dir={CALLS_DIR}" in run
    assert 'python3 scripts/dev/osv_submodules.py "$dir"' in run
    assert '--config osv-scanner.toml --no-resolve -L "osv-scanner:$RUNNER_TEMP/calls-submodules.json"' in run
    assert "|| true" not in run and not step.get("continue-on-error")
    assert step["if"] == "${{ !cancelled() }}"
    # Skips only without the calls library; with it, the script fails on a
    # third_party that yields nothing.
    assert run.count("exit 0") == 1
    assert run.index("git ls-tree HEAD native/domovoi-calls/") < run.index("exit 0") < run.index("osv_submodules.py")
    assert 'git ls-tree HEAD "$dir/"' not in run
    assert (REPO / "scripts/dev/osv_submodules.py").is_file()


def test_no_run_line_has_a_literal_backslash_n():
    """A ``\\n`` typed into a run block is not a line break: bash passed
    ``n`` to the scanner as a path, and the report it was in never ran."""
    for step in _steps():
        assert "\\n" not in step.get("run", ""), step.get("name")


def test_every_accepted_vulnerability_has_a_reason_and_a_near_expiry():
    configs = _all_configs()
    assert REPO / "osv-scanner.toml" in configs
    entries = []
    for path in configs:
        entries += tomllib.loads(path.read_text(encoding="utf-8")).get("IgnoredVulns", [])
    today = datetime.date.today()
    for e in entries:
        assert re.fullmatch(r"(GHSA(-[0-9a-z]{4}){3}|PYSEC-\d{4}-\d+|CVE-\d{4}-\d+|RUSTSEC-\d{4}-\d{4})\Z", e["id"]), e
        assert len(e["reason"]) >= 40, e["id"]
        until = e["ignoreUntil"]
        assert isinstance(until, datetime.date), e["id"]
        assert until <= today + datetime.timedelta(days=75), f"{e['id']}: expiry is more than about two months out"
