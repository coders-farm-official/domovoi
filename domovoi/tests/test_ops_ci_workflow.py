"""The CI workflows build from pinned code with the least token they need
(OPS-13).

Pure file checks: no network, never skips.

* Every ``uses:`` names a full commit SHA, with the release it was as a
  comment, so a moved or compromised tag can't change what builds the APK.
* Each workflow declares ``permissions:`` and grants nothing beyond reads.
* Checkout does not leave the token in the workspace's git config.
* The Android README says the CI APK is debug-signed and how to build a
  release-signed one.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from domovoi.tests.test_apply_update_script import BASH, requires_bash

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
USES_LINE = re.compile(r"^\s*(?:-\s*)?uses:\s*(?P<ref>\S+)(?P<rest>.*)$")


def _ids(paths):
    return [p.name for p in paths]


def test_there_are_workflows_to_check() -> None:
    assert WORKFLOWS


@pytest.mark.parametrize("path", WORKFLOWS, ids=_ids(WORKFLOWS))
def test_every_action_is_pinned_by_commit_sha_with_its_release(path: Path) -> None:
    found = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        m = USES_LINE.match(line)
        if not m:
            continue
        found += 1
        ref = m.group("ref")
        # A reusable workflow of this repository (native-libs.yml), at the
        # caller's own commit: nothing to pin.
        if re.fullmatch(r"\./\.github/workflows/[\w.-]+\.ya?ml", ref):
            assert (REPO_ROOT / ref).is_file(), f"{path.name}: {ref} doesn't exist"
            continue
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), f"{path.name}: {line.strip()}"
        assert re.search(r"#\s*v\d+\.\d+\.\d+", m.group("rest")), f"{path.name}: no version comment: {line.strip()}"
    assert found, f"{path.name} uses no actions?"


@pytest.mark.parametrize("path", WORKFLOWS, ids=_ids(WORKFLOWS))
def test_permissions_are_declared_and_read_only(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    perms = doc.get("permissions")
    # release.yml starts from nothing at all (`permissions: {}`) and grants
    # per job; every other workflow declares a read-only block at the top.
    if path.name == "release.yml":
        assert perms == {}, "release.yml must grant nothing at the top level"
    elif path.name in ("scorecard.yml", "codeql.yml"):
        # Scorecard's documented minimum: read-all at the top (no write
        # there, which publishing refuses), the job's two writes below.
        assert perms == "read-all", "scorecard.yml reads at the top level and writes nowhere there"
        perms = {}
    else:
        assert isinstance(perms, dict) and perms, f"{path.name} has no top-level permissions block"
    for job_name, job in doc.get("jobs", {}).items():
        perms_job = job.get("permissions", perms)
        assert isinstance(perms_job, dict), f"{path.name}:{job_name} permissions must be a mapping"
        for scope, level in {**perms, **perms_job}.items():
            # The writes with secrets: release.yml's `sign-app` and `release`
            # jobs, each in the approval-gated `release` environment, may
            # write contents (tags, release/<tag>, release, stable).
            if (path.name, job_name, scope, level) in (("release.yml", "sign-app", "contents", "write"),
                                                       ("release.yml", "release", "contents", "write")):
                assert job.get("environment") in ("release", {"name": "release"}), \
                    "release.yml's writing job must run in the release environment"
                continue
            # And release.yml's `attest` job, the build provenance: an OIDC
            # token for Sigstore and the attestation stored. It has no
            # environment and no secret (test_release_provenance.py).
            if (path.name, job_name, scope, level) in (("release.yml", "attest", "id-token", "write"),
                                                       ("release.yml", "attest", "attestations", "write")):
                assert "environment" not in job, "the attest job must stay outside the release environment"
                continue
            # And the two jobs after the release, neither with a checkout or
            # a secret (test_release_provenance.py): publish-provenance
            # uploads the attestation bundle to the release; release-pr
            # opens the pull request of the app path's android/release.json
            # commit, starts CI on it and turns on auto-merge.
            if (path.name, job_name, scope, level) in (
                    ("release.yml", "publish-provenance", "contents", "write"),
                    ("release.yml", "release-pr", "contents", "write"),
                    ("release.yml", "release-pr", "pull-requests", "write"),
                    ("release.yml", "release-pr", "actions", "write")):
                assert "environment" not in job and "secrets." not in str(job), job_name
                continue
            # And native-libs-publish.yml's provenance job: the OIDC token
            # and the stored attestation of the eight native libraries, with
            # no environment and no secret (test_native_canonical.py).
            if (path.name, job_name, scope, level) in (
                    ("native-libs-publish.yml", "provenance", "id-token", "write"),
                    ("native-libs-publish.yml", "provenance", "attestations", "write")):
                assert "environment" not in job and "secrets." not in str(job), job_name
                continue
            # And scorecard.yml's one job: code scanning upload, and the OIDC
            # token scorecard.dev checks a published result against.
            if (path.name, job_name, scope, level) in (("scorecard.yml", "analysis", "security-events", "write"),
                                                       ("scorecard.yml", "analysis", "id-token", "write")):
                assert "environment" not in job
                continue
            # And codeql.yml's one job: the code scanning upload.
            if (path.name, job_name, scope, level) == ("codeql.yml", "analyze", "security-events", "write"):
                assert "environment" not in job
                continue
            assert level in ("read", "none"), f"{path.name}:{job_name} grants {scope}: {level}"


@pytest.mark.parametrize("path", WORKFLOWS, ids=_ids(WORKFLOWS))
def test_checkout_does_not_persist_the_token(path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    for job in doc.get("jobs", {}).values():
        for step in job.get("steps", []):
            if str(step.get("uses", "")).startswith("actions/checkout@"):
                assert (step.get("with") or {}).get("persist-credentials") is False


def test_android_readme_explains_the_debug_signed_ci_apk() -> None:
    text = (REPO_ROOT / "android" / "README.md").read_text(encoding="utf-8")
    assert "debug-signed" in text
    assert "assembleRelease" in text and "apksigner" in text


def test_the_ruff_job_lints_with_a_hash_pinned_ruff() -> None:
    """OpenSSF's static-analysis criteria: CI runs a linter that fails on any
    finding, installed from an exact, hash-checked pin, with a read-only token."""
    doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = doc["jobs"]["ruff"]
    assert job["permissions"] == {"contents": "read"}
    assert "needs" not in job and "if" not in job, "the lint runs on every push"
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "pip install --require-hashes -r .github/ci-ruff-requirements.txt" in runs
    assert re.search(r"^\s*ruff check --no-fix \.\s*$", runs, re.M)
    assert "ruff format" not in runs
    pins = (REPO_ROOT / ".github" / "ci-ruff-requirements.txt").read_text(encoding="utf-8")
    assert re.search(r"^ruff==\d+\.\d+\.\d+ \\$", pins, re.M)
    assert re.search(r"--hash=sha256:[0-9a-f]{64}", pins)


def test_pyproject_configures_ruff_without_style_rules() -> None:
    import tomllib

    cfg = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["ruff"]
    selected = cfg["lint"]["select"]
    assert "F" in selected and "E9" in selected
    assert not any(code in ("E", "W", "I", "N", "D", "UP") for code in selected)
    assert "web/static/vendor" in cfg["extend-exclude"]


def _pins(name: str) -> dict[str, str]:
    """``{package: version}`` of a hash-pinned requirements file, every pin
    with at least one sha256."""
    body = (REPO_ROOT / ".github" / name).read_text(encoding="utf-8").replace("\\\n", " ")
    pins = {}
    for line in body.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        m = re.match(r"^([\w.-]+)==(\d+(?:\.\d+)*)\s+--hash=sha256:[0-9a-f]{64}", line)
        assert m, f"{name}: {line}"
        pins[m.group(1)] = m.group(2)
    return pins


def test_the_test_tools_and_the_fuzzer_are_hash_pinned_and_installed() -> None:
    """Scorecard's Pinned-Dependencies: the coverage and property-test tools
    and Atheris come from exact, hash-checked pins."""
    assert set(_pins("ci-test-tools-requirements.txt")) == {"hypothesis", "sortedcontainers", "coverage", "pytest-cov"}
    assert set(_pins("ci-fuzz-requirements.txt")) == {"atheris"}
    jobs = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))["jobs"]

    def runs(job: str) -> str:
        return "\n".join(str(s.get("run", "")) for s in jobs[job]["steps"])

    assert "--require-hashes -r .github/ci-test-tools-requirements.txt" in runs("python")
    assert "--cov --cov-report=" in runs("python")
    assert "coverage_summary.py" in runs("coverage")
    assert "--require-hashes -r .github/ci-fuzz-requirements.txt" in runs("fuzz")
    assert "scripts/dev/fuzz.py" in runs("fuzz") and "-max_total_time=" in runs("fuzz")
    # Report-only and random: neither gates `ci passed` (docs/CONTRIBUTING.md, "CI").
    assert not {"coverage", "fuzz"} & set(jobs["ci-ok"]["needs"])
    assert "python" in jobs["ci-ok"]["needs"], "the deterministic property tests do gate it"


def test_the_nat_lab_runs_as_root_from_hash_pinned_core_imports() -> None:
    """TRANSPORT.md 13 (P1): the simulated-NAT matrix runs in CI, gates
    `ci passed`, and its one Python install (SQLAlchemy, for the core import)
    is requirements.lock's own versions, hash-checked."""
    pins = _pins("ci-natlab-requirements.txt")
    assert set(pins) == {"sqlalchemy", "greenlet", "typing-extensions"}
    lock = (REPO_ROOT / "requirements.lock").read_text(encoding="utf-8")
    for name, version in pins.items():
        assert re.search(rf"^{re.escape(name)}=={re.escape(version)} ", lock, re.M | re.I), name
    doc = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    jobs = doc["jobs"]
    job = jobs["fh-natlab"]
    assert job["if"] == "needs.changes.outputs.natlab == 'true'"
    assert "natlab" in jobs["changes"]["outputs"]
    runs = "\n".join(str(s.get("run", "")) for s in job["steps"])
    assert "--require-hashes -r .github/ci-natlab-requirements.txt" in runs
    assert "npm ci --ignore-scripts" in runs
    assert re.search(r"sudo .*python.* -I \\\n\s*scripts/dev/fh_direct_natlab/natlab\.py", runs)
    assert "fh-natlab" in jobs["ci-ok"]["needs"]


def test_the_pytest_shards_run_the_python_houses_run() -> None:
    """A bug only CPython 3.14 had went unseen while CI tested 3.12: the six
    shards run the installers' Python and the server lock, one more job runs
    3.13 (Pi satellites, the Friend Houses containers), and both gate
    `ci passed`."""
    job = _ci()["jobs"]["python"]
    matrix = job["strategy"]["matrix"]
    manifest = (REPO_ROOT / "scripts" / "linux" / "provision-manifest.conf").read_text(encoding="utf-8")
    shipped = re.search(r"^python_version=(\d+\.\d+)\.", manifest, re.M).group(1)
    assert matrix["shard"] == [1, 2, 3, 4, 5, 6] and matrix["python"] == [shipped]
    assert shipped.replace(".", "") in "requirements-linux-py314.lock"
    assert matrix["include"] == [{"shard": "satellites-friends", "python": "3.13"}]
    (setup,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/setup-python@")]
    assert setup["with"]["python-version"] == "${{ matrix.python }}"
    assert job["if"] == "needs.changes.outputs.code == 'true'"
    assert "python" in _ci()["jobs"]["ci-ok"]["needs"]


def test_the_313_job_takes_friend_houses_and_the_quick_satellite_tests() -> None:
    from scripts.dev import ci_shard

    job = _ci()["jobs"]["python"]
    assert any("ci_shard.py --satellites-friends" in str(s.get("run", "")) for s in job["steps"])
    files = [Path(p) for p in (
        "domovoi/tests/test_friend_shares.py", "domovoi/tests/test_fh_direct_wire.py",
        "domovoi/tests/test_admin.py", "satellite/tests/test_quick.py",
        "satellite/tests/test_new.py", "satellite/tests/test_slow.py")]
    times = {"satellite/tests/test_quick.py": 3.0, "satellite/tests/test_slow.py": 90.0,
             "domovoi/tests/test_friend_shares.py": 90.0}
    assert [f.name for f in ci_shard.satellites_friends(files, times)] == [
        "test_friend_shares.py", "test_fh_direct_wire.py", "test_quick.py", "test_new.py"]


def test_lock_stanzas_takes_pins_with_their_hashes() -> None:
    from scripts.dev.lock_stanzas import stanzas

    lock = "# head\na-b==1 \\\n    --hash=sha256:aa\n    # via x\nc==2 \\\n    --hash=sha256:cc\n"
    assert stanzas(lock, ["A_b"]) == "a-b==1 \\\n    --hash=sha256:aa\n"
    with pytest.raises(ValueError, match="nope"):
        stanzas(lock, ["c", "nope"])
    real = (REPO_ROOT / "requirements.lock").read_text(encoding="utf-8")
    ci = CI_YML.read_text(encoding="utf-8")
    names = re.search(r"lock_stanzas\.py requirements\.lock ([\w -]+?) >", ci).group(1).split()
    assert "--hash=sha256:" in stanzas(real, names)


def test_scorecard_sees_the_fuzzer() -> None:
    """OpenSSF Scorecard's Fuzzing check finds Python fuzzing by a *.py file
    with a line matching ``import atheris`` (checks/raw/fuzzing.go)."""
    text = (REPO_ROOT / "scripts" / "dev" / "fuzz.py").read_text(encoding="utf-8")
    assert re.search(r"^\s*import atheris\s*$", text, re.M)


# ----- which changes start the Apple jobs (macOS runners are scarce) ------

CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _ci() -> dict:
    return yaml.safe_load(CI_YML.read_text(encoding="utf-8"))


def _filter_script() -> str:
    (step,) = [s for s in _ci()["jobs"]["changes"]["steps"] if s.get("id") == "filter"]
    return step["run"]


def _apple_paths(job: str) -> re.Pattern[str]:
    m = re.search(rf"""echo "{job}=\$\(apple {job} '([^']+)'\)\"""", _filter_script())
    assert m, f"the {job} filter"
    return re.compile(m.group(1))


@pytest.mark.parametrize("job", ["ios", "mac"])
def test_each_apple_job_is_gated_and_ci_passed_takes_a_skip(job: str) -> None:
    jobs = _ci()["jobs"]
    assert jobs[job]["if"] == f"needs.changes.outputs.{job} == 'true'"
    assert jobs["changes"]["outputs"][job] == f"${{{{ steps.filter.outputs.{job} }}}}"
    assert job in jobs["ci-ok"]["needs"]
    assert jobs["ci-ok"]["if"] == "always()"
    assert 'not in ("success", "skipped")' in jobs["ci-ok"]["steps"][0]["run"]


APPLE_CASES = {
    # path: the Apple jobs it starts
    ".github/workflows/release.yml": set(),
    ".github/workflows/native-libs.yml": set(),
    ".github/workflows/linux-install.yml": set(),
    "domovoi/main.py": set(),
    "android/app/build.gradle.kts": set(),
    "windows/build.ps1": set(),
    "web/static/chat.jsx": set(),
    "scripts/release/sbom.py": set(),
    "README.md": set(),
    "docs/CONTRIBUTING.md": set(),
    "ios/Domovoi/Info.plist": {"ios"},
    "ios/Packages/DomovoiKit/Package.swift": {"ios"},
    "ios/project.yml": {"ios"},
    "native/domovoi-tor/Cargo.lock": {"ios"},
    "native/domovoi-calls/third_party/opus": {"ios"},
    "android/app/src/main/java/com/domovoi/app/ui/shell/Routes.kt": {"ios"},
    "android/app/src/main/java/com/domovoi/app/ui/screens/chat/ChatScreen.kt": {"ios"},
    "android/app/src/main/java/com/domovoi/app/alerts/FireModels.kt": {"ios"},
    "android/app/src/main/java/com/domovoi/app/MainActivity.kt": set(),
    "android/app/src/main/java/com/domovoi/app/ui/theme/Color.kt": set(),
    "android/app/src/test/resources/roommode/identity-fixture.json": {"ios"},
    "docs/uml/satellite-fixtures.json": {"ios"},
    "web/static/settings.jsx": {"ios"},
    "domovoi/tests/vectors/pq_hybrid.json": {"ios"},
    "mac/build.sh": {"mac"},
    "mac/installer/pins.conf": {"mac"},
    "mac/Package.swift": {"mac"},
    "windows/common/OfflineKit.cs": set(),
    "windows/tests/card-goldens.json": {"mac"},
    "windows/installer/release-signing.pub": {"mac"},
    "windows/tests/release-sig/package.bin": {"mac"},
    "scripts/linux/provision.sh": set(),
    "scripts/linux/provision-manifest.conf": {"mac"},
    "scripts/release/finish_release.py": set(),
    "domovoi/lan_name/service.py": {"mac"},
    "domovoi/windows_side.py": set(),
    "domovoi/host_kind.py": set(),
    "domovoi/lan_address.py": set(),
    "web/static/assets/domovoi.svg": set(),
    "web/static/components.jsx": set(),
    "web/static/music.jsx": set(),
    "domovoi/satellite_media/fetchers.py": set(),
    "docs/LINUX_HOST.md": set(),
    ".gitattributes": {"ios", "mac"},
}


@pytest.mark.parametrize("path", APPLE_CASES)
def test_a_change_starts_only_the_apple_jobs_that_read_it(path: str) -> None:
    assert {job for job in ("ios", "mac") if _apple_paths(job).search(path)} == APPLE_CASES[path]


#: A string in a Swift test (or in the Mac's sources) that names a file or a
#: folder of the repository outside the two apps.
_REPO_LITERAL = re.compile(r'"((?:android|domovoi|docs|scripts|web|windows|native)/[^"\\\n]*[^"\\\n/])"')

#: The Android app's sources. The iPhone's tests join file names onto this
#: folder, so the folder itself is not in the filter: each ``.kt`` is.
_KOTLIN_BASE = "android/app/src/main/java/com/domovoi/app"
_KOTLIN_NAME = re.compile(r'"([^"\\\n]*\.kt)"')


# `least`: how many such names the scan finds at the very least; under that it
# is reading the wrong folder. The Mac's tests open few files: their checks
# that only compare text are in test_apple_files_agree.py.
@pytest.mark.parametrize("job, roots, least", [
    ("ios", ("ios/Packages/DomovoiKit/Tests",), 8),
    ("mac", ("mac/tests/DomovoiMacKitTests", "mac/Sources"), 4),
])
def test_every_repo_file_the_swift_tests_open_starts_their_job(job: str, roots: tuple[str, ...], least: int) -> None:
    rx, missed, seen = _apple_paths(job), [], 0
    for root in roots:
        for source in sorted((REPO_ROOT / root).rglob("*.swift")):
            for line in source.read_text(encoding="utf-8").splitlines():
                if line.lstrip().startswith("//"):
                    continue
                for name in _REPO_LITERAL.findall(line):
                    target = REPO_ROOT / name
                    if name == _KOTLIN_BASE:  # its files: the test below
                        continue
                    if not target.exists():
                        continue
                    seen += 1
                    if not rx.search(f"{name}/x" if target.is_dir() else name):
                        missed.append(f"{source.relative_to(REPO_ROOT).as_posix()}: {name}")
    assert seen >= least, "the scan found too little to prove anything"
    assert not missed, f"add these to ci.yml's {job} paths:\n" + "\n".join(sorted(set(missed)))


def test_every_kotlin_file_the_iphone_tests_read_starts_the_ios_job() -> None:
    rx, problems, seen = _apple_paths("ios"), [], set()
    for source in sorted((REPO_ROOT / "ios/Packages/DomovoiKit/Tests").rglob("*.swift")):
        text = source.read_text(encoding="utf-8")
        code = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("//"))
        names = set(_KOTLIN_NAME.findall(code))
        full = {n if n.startswith("android/") else f"{_KOTLIN_BASE}/{n}" for n in names if "/" in n}
        where = source.name
        for path in sorted(full):
            if not (REPO_ROOT / path).is_file():
                # A renamed file, or a name joined from parts this can't follow.
                problems.append(f"{where}: {path} is not a file")
            elif not rx.search(path):
                problems.append(f"{where}: add {path} to ci.yml's ios paths")
            else:
                seen.add(path)
        # A bare name is only a label for a file the same test names in full.
        problems += [f"{where}: give {n} as a path under {_KOTLIN_BASE}" for n in sorted(names)
                     if "/" not in n and not any(p.endswith(f"/{n}") for p in full)]
        if _KOTLIN_BASE in code and re.search(
                r'enumerator\(|contentsOfDirectory|subpathsOfDirectory|appendingPathExtension|\\\([^\n"]*\.kt"', code):
            problems.append(f"{where}: lists or builds Kotlin file names, which the filter can't follow")
    assert len(seen) >= 30, "the scan found too little to prove anything"
    assert not problems, "\n".join(problems)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false", *args],
        cwd=repo, check=True, capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_bytes(text.encode("utf-8"))


def _commit(repo: Path, change, message: str) -> str:
    change(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


def _new_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repository holding this ci.yml, and its first commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", ".")

    def first(r: Path) -> None:
        _write(r, ".github/workflows/ci.yml", CI_YML.read_text(encoding="utf-8"))
        _write(r, "mac/a.txt", "a\n")

    return repo, _commit(repo, first, "base")


def _outputs(tmp_path: Path, change, event: str = "pull_request") -> dict[str, str]:
    """The ``changes`` job's outputs for one commit on top of that
    repository."""
    repo, before = _new_repo(tmp_path)
    _commit(repo, change, "change")
    return _run_filter(tmp_path, repo, before, event)


def _run_filter(tmp_path: Path, repo: Path, before: str, event: str) -> dict[str, str]:
    """The filter step run at ``repo``'s HEAD, the event naming ``before``."""
    # The script fetches the base from origin; here the repository is its own.
    _git(repo, "remote", "add", "origin", repo.as_posix())
    _git(repo, "config", "uploadpack.allowAnySHA1InWant", "true")
    script = tmp_path / "filter.sh"
    script.write_bytes(_filter_script().encode("utf-8"))
    output = tmp_path / "output"
    output.write_bytes(b"")
    env = {**os.environ, "EVENT": event, "BEFORE": before, "AFTER": _git(repo, "rev-parse", "HEAD"),
           "RUNNER_TEMP": tmp_path.as_posix(), "GITHUB_OUTPUT": output.as_posix()}
    p = subprocess.run([BASH, "-e", script.as_posix()], cwd=repo, env=env, capture_output=True, text=True,
                       timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert p.returncode == 0, p.stdout + p.stderr
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def _edit_ci(old: str, new: str):
    def change(repo: Path) -> None:
        text = (repo / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        assert old in text, old
        _write(repo, ".github/workflows/ci.yml", text.replace(old, new, 1))
    return change


@requires_bash
@pytest.mark.parametrize("change, ios, mac", [
    pytest.param(lambda r: _write(r, ".github/workflows/release.yml", "x\n"), "false", "false", id="release.yml"),
    pytest.param(lambda r: _write(r, "mac/b.txt", "b\n"), "false", "true", id="mac-file"),
    pytest.param(lambda r: (r / "mac/a.txt").rename(r / "moved.txt"), "false", "true", id="moved-out-of-mac"),
    pytest.param(_edit_ci("name: docs gates", "name: the docs gates"), "false", "false", id="another-job"),
    pytest.param(_edit_ci("# A newer push", "# Any newer push"), "false", "false", id="a-comment"),
    pytest.param(_edit_ci("run: swift build && swift test", "run: swift build && swift test -v"),
                 "false", "true", id="mac-section"),
    pytest.param(_edit_ci("run: brew install xcodegen", "run: brew install --quiet xcodegen"),
                 "true", "false", id="ios-section"),
    pytest.param(_edit_ci('PYTHON_VERSION: "3.12"', 'PYTHON_VERSION: "3.13"'), "true", "true", id="workflow-env"),
])
def test_the_filter_step_starts_the_apple_jobs_a_change_reaches(tmp_path, change, ios, mac) -> None:
    out = _outputs(tmp_path, change)
    assert (out["ios"], out["mac"]) == (ios, mac)


@requires_bash
def test_a_run_started_by_hand_runs_the_apple_jobs(tmp_path) -> None:
    out = _outputs(tmp_path, lambda r: _write(r, "README.md", "x\n"), event="workflow_dispatch")
    assert (out["ios"], out["mac"]) == ("true", "true")


def _stale_base(tmp_path: Path, change, base_change) -> tuple[Path, str]:
    """A pull request's merge commit (HEAD) whose base moved on after the
    event was made: the repository, and the old base the event still names."""
    repo, stale = _new_repo(tmp_path)
    base = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    _git(repo, "checkout", "-q", "-b", "pr")
    _commit(repo, change, "the pull request")
    _git(repo, "checkout", "-q", base)
    _commit(repo, base_change, "folded into the base since")
    _git(repo, "merge", "-q", "--no-ff", "-m", "the merge GitHub tests", "pr")
    return repo, stale


def _base_moves(repo: Path) -> None:
    _write(repo, "mac/from-the-base.txt", "b\n")
    _write(repo, "web/static/settings.jsx", "b\n")


@requires_bash
@pytest.mark.parametrize("change, ios, mac", [
    pytest.param(lambda r: _write(r, "README.md", "x\n"), "false", "false", id="docs-only"),
    pytest.param(lambda r: _write(r, "ios/x.swift", "x\n"), "true", "false", id="its-own-ios-file"),
    pytest.param(lambda r: _write(r, "mac/b.txt", "b\n"), "false", "true", id="its-own-mac-file"),
])
def test_a_stale_base_does_not_add_the_bases_own_changes(tmp_path, change, ios, mac) -> None:
    repo, stale = _stale_base(tmp_path, change, _base_moves)
    out = _run_filter(tmp_path, repo, stale, "pull_request")
    assert (out["ios"], out["mac"]) == (ios, mac)


@requires_bash
def test_a_push_of_a_merge_still_compares_with_what_was_there_before(tmp_path) -> None:
    repo, before = _stale_base(tmp_path, lambda r: _write(r, "README.md", "x\n"), _base_moves)
    out = _run_filter(tmp_path, repo, before, "push")
    assert (out["ios"], out["mac"]) == ("true", "true")


@requires_bash
def test_a_pull_request_run_on_a_commit_that_is_no_merge_keeps_the_events_base(tmp_path) -> None:
    repo, before = _new_repo(tmp_path)
    _commit(repo, _base_moves, "first")
    _commit(repo, lambda r: _write(r, "README.md", "x\n"), "second")
    out = _run_filter(tmp_path, repo, before, "pull_request")
    assert (out["ios"], out["mac"]) == ("true", "true")


@requires_bash
@pytest.mark.parametrize("event", ["pull_request", "push"])
def test_a_previous_commit_that_cannot_be_fetched_runs_everything(tmp_path, event) -> None:
    repo, _ = _new_repo(tmp_path)
    _commit(repo, lambda r: _write(r, "README.md", "x\n"), "change")
    out = _run_filter(tmp_path, repo, "1" * 40, event)
    assert set(out.values()) == {"true"}


@pytest.mark.parametrize("result, hint", [("cancelled", True), ("failure", False)])
def test_ci_passed_fails_and_says_what_to_do_about_a_cancelled_job(result, hint) -> None:
    (step,) = _ci()["jobs"]["ci-ok"]["steps"]
    code = step["run"].split("python3 -c '", 1)[1].rsplit("'", 1)[0]
    needs = json.dumps({"docs": {"result": "success"}, "ios": {"result": result}})
    p = subprocess.run([sys.executable, "-c", code], input=needs, capture_output=True, text=True,
                       timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert p.returncode == 1, p.stdout + p.stderr
    assert f"ios={result}" in p.stdout
    assert ("Re-run failed jobs" in p.stdout) is hint


def test_the_filter_job_checks_out_the_merge_commits_parents() -> None:
    (checkout,) = [s for s in _ci()["jobs"]["changes"]["steps"] if "checkout" in s.get("uses", "")]
    assert checkout["with"]["fetch-depth"] == 2
