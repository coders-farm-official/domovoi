"""release.yml's SBOMs and build provenance stay what they are.

Pure file checks, no network, no DB:

* The ``attest`` job attests every file of the release: its subjects are
  the SHA256SUMS the signing job made (which finish-release writes for
  every kind of asset: the APKs, the Setup and its signatures, the tray,
  the satellite Setup, the SBOMs) plus SHA256SUMS itself, and only once
  the release on GitHub holds exactly those files. Its inline check is run
  here against a release that matches and ones that don't.
* attest-build-provenance is pinned by commit SHA and runs in that job
  alone, with exactly ``contents: read``, ``id-token: write`` and
  ``attestations: write``; the job has no environment, no secret, no
  checkout. The signing job never gets id-token or attestations.
* The ``sbom`` job makes the three SBOMs with a read-only token and no
  secret, and the signing job hands them to finish-release (``--sbom-dir``,
  ``--provenance``).
* The ``build-mac`` job builds DomovoiSetup-mac.pkg on macOS with a
  read-only token, no environment and no secret, from the dispatched
  commit, with the pinned Xcode (the same as ci.yml's mac job); the signing
  job waits for it and hands its package to finish-release (``--mac-pkg``),
  so the Mac files are in SHA256SUMS and so among the attested subjects.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from domovoi.tests.test_apply_update_script import BASH, requires_bash

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"
TEXT = WORKFLOW.read_text(encoding="utf-8")
DOC = yaml.safe_load(TEXT)
JOBS = DOC["jobs"]
ATTEST_USES = re.compile(r"^actions/attest-build-provenance@[0-9a-f]{40}$")


def _fr():
    spec = importlib.util.spec_from_file_location("finish_release_for_provenance",
                                                  REPO / "scripts" / "release" / "finish_release.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


fr = _fr()


def _job_text(name: str) -> str:
    # No folding: at the default width a longer step moves where a line
    # breaks, and a phrase the tests look for can land split in two.
    return yaml.safe_dump(JOBS[name], width=10**9)


def _steps_using(prefix: str) -> list[tuple[str, dict]]:
    return [(job, step) for job, spec in JOBS.items() for step in spec.get("steps", [])
            if str(step.get("uses", "")).startswith(prefix)]


# ─── the attest job ──────────────────────────────────────────────────────

def test_attest_build_provenance_is_pinned_and_runs_in_the_attest_job_alone():
    uses = _steps_using("actions/attest")
    assert [job for job, _ in uses] == ["attest"], "provenance is made in the attest job only"
    (_, step), = uses
    assert ATTEST_USES.match(step["uses"])
    line = next(line for line in TEXT.splitlines() if "actions/attest-build-provenance@" in line)
    assert re.search(r"#\s*v\d+\.\d+\.\d+\s*$", line), "the pin names its release"
    assert step["with"] == {"subject-checksums": "${{ runner.temp }}/attest/subjects.txt"}


def test_the_attest_job_has_the_least_it_needs():
    job = JOBS["attest"]
    assert job["permissions"] == {"contents": "read", "id-token": "write", "attestations": "write"}
    assert "environment" not in job
    assert "secrets." not in _job_text("attest")
    assert not _steps_using("actions/checkout@") or all(j != "attest" for j, _ in _steps_using("actions/checkout@"))
    assert set(job["needs"]) == {"plan", "release"}
    # Runs only after a release job that succeeded, even when a job further
    # up (the app's build, on a server-only release) was skipped.
    cond = job["if"]
    assert "!cancelled()" in cond and "needs.release.result == 'success'" in cond
    assert "github.ref == 'refs/heads/main'" in cond
    assert "needs.plan.result == 'success'" in cond
    (down,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")]
    assert down["with"] == {"name": "release-sums", "path": "${{ runner.temp }}/attest"}
    assert "if" not in down


def test_there_is_no_provenance_only_run():
    """OPS-21 (round 6): attest_published ran attest alone, with no
    approval (plan, build and signing skipped, so the release environment
    never asked), and attested whatever SHA256SUMS the published release
    held: upload changed bytes and a matching SHA256SUMS with --clobber,
    dispatch, and the result was a genuine attestation for them. 1.3.0's
    backfill is done; the input is gone, and attest runs only after a
    release run's own signing job, from the SHA256SUMS that job made."""
    on = DOC[True] if True in DOC else DOC["on"]
    assert set(on["workflow_dispatch"]["inputs"]) == {"tag"}
    assert "attest_published" not in TEXT.replace("# There is no provenance-only run (OPS-21, round 6): attest_published", "")
    assert "if" not in JOBS["plan"]
    assert JOBS["attest"]["env"]["TAG"] == "${{ needs.plan.outputs.tag }}"
    # Nothing in attest takes SHA256SUMS from the release itself.
    attest = _job_text("attest")
    assert "--pattern SHA256SUMS" not in attest
    for name in ("build-app", "sbom", "release"):
        needs = JOBS[name]["needs"]
        assert "plan" in (needs if isinstance(needs, list) else [needs]), name
        assert "always()" not in str(JOBS[name].get("if", "")), name
    assert "needs.plan.result == 'success'" in JOBS["release"]["if"]
    # The finishing job, behind the release environment's approval, is the
    # only source of the subjects.
    assert JOBS["release"]["environment"] == "release"


def test_no_other_job_can_mint_an_oidc_token_or_write_attestations():
    assert DOC["permissions"] == {}
    for name, job in JOBS.items():
        perms = job.get("permissions") or {}
        if name != "attest":
            assert "id-token" not in perms and "attestations" not in perms, name
    assert JOBS["release"]["permissions"] == {"contents": "write"}
    assert JOBS["release"]["environment"] == "release"


def test_the_signing_job_hands_on_the_sha256sums_it_published():
    # An artifact, never a job output: GitHub drops an output that holds a
    # secret's value (1.3.0's provenance was lost that way).
    job = JOBS["release"]
    assert "outputs" not in job
    (step,) = [s for s in job["steps"] if s.get("id") == "published"]
    assert "env" not in step, "the step that checks SHA256SUMS sees no secret"
    assert 'windows/build/release/$TAG/SHA256SUMS' in step["run"]
    (up,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert up["with"]["name"] == "release-sums" and "env" not in up
    assert up["with"]["path"] == "windows/build/release/${{ env.TAG }}/SHA256SUMS"
    names = [s.get("name") or s.get("uses") for s in job["steps"]]
    finish = next(i for i, n in enumerate(names) if str(n).startswith("Finish the release"))
    assert finish < job["steps"].index(up), "after finish-release published"


def test_the_key_alias_is_a_variable_not_a_secret():
    """A secret alias is masked in every output, and `domovoi` is in every file name."""
    assert "secrets.ANDROID_KEY_ALIAS" not in TEXT
    (step,) = [s for s in JOBS["sign-app"]["steps"] if str(s.get("name", "")).startswith("Sign and publish the app")]
    assert step["env"]["ANDROID_KEY_ALIAS"] == "${{ vars.ANDROID_KEY_ALIAS }}"
    assert '"$env:ANDROID_KEY_ALIAS".Trim()' in step["run"]


def _attest_check() -> str:
    (step,) = [s for s in JOBS["attest"]["steps"] if s.get("name") == "The subjects, held to the release on GitHub"]
    run = step["run"]
    return run.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


def _every_kind() -> dict[str, bytes]:
    """One file of each kind a release can hold."""
    return {
        "domovoi-1.3.0-arm64-v8a.apk": b"apk 64", "domovoi-1.3.0-armeabi-v7a.apk": b"apk 32",
        fr.SETUP_ASSET: b"MZ setup", **{n: n.encode() for n in fr.SIGNATURE_ASSETS},
        fr.TRAY_ASSET: b"MZ tray", fr.SATELLITE_SETUP_ASSET: b"MZ sat",
        **{n: b'{"bomFormat": "CycloneDX"}' + n.encode() for n in fr.SBOM_ASSETS},
        fr.MAC_SETUP_ASSET: b"xar! mac", **{n: n.encode() for n in fr.MAC_SIGNATURE_ASSETS},
    }


def _sums_for(files: dict[str, bytes]) -> bytes:
    """finish-release's own SHA256SUMS for these files."""
    sha = {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
    rel = fr.Release(tag="v1.3.0", version="1.3.0", prerelease=False, tag_commit="1" * 40, cert="ab" * 32,
                     apks=[{"file": n, "sha256": sha[n], "abi": "arm64-v8a"} for n in sorted(files) if n.endswith(".apk")],
                     setup_sha256=sha[fr.SETUP_ASSET], tray_sha256=sha[fr.TRAY_ASSET],
                     satellite_setup_sha256=sha[fr.SATELLITE_SETUP_ASSET],
                     signatures={n: sha[n] for n in fr.SIGNATURE_ASSETS},
                     sboms={n: sha[n] for n in fr.SBOM_ASSETS},
                     mac_setup_sha256=sha[fr.MAC_SETUP_ASSET],
                     mac_signatures={n: sha[n] for n in fr.MAC_SIGNATURE_ASSETS})
    return fr.sums_text(rel).encode("ascii")


def _run_check(tmp_path: Path, sums: bytes, assets: list[dict]) -> subprocess.CompletedProcess:
    d = tmp_path / "attest"
    d.mkdir()
    (d / "SHA256SUMS").write_bytes(sums)
    (d / "release.json").write_text(json.dumps({"assets": assets}), encoding="utf-8")
    script = tmp_path / "check.py"
    script.write_text(_attest_check(), encoding="utf-8")
    env = {**os.environ, "TAG": "v1.3.0", "GITHUB_REPOSITORY": "coders-farm-official/domovoi",
           "PATH": str(tmp_path / "no-gh-here")}  # every asset has a digest: gh is never run
    return subprocess.run([sys.executable, "-I", str(script), str(d)], capture_output=True, text=True, env=env)


def _assets(files: dict[str, bytes], sums: bytes) -> list[dict]:
    return [{"name": n, "digest": "sha256:" + hashlib.sha256(d).hexdigest()}
            for n, d in {**files, fr.SUMS_ASSET: sums}.items()]


def test_every_kind_of_asset_becomes_a_subject(tmp_path):
    files = _every_kind()
    sums = _sums_for(files)
    assert sorted(line.split("  ")[1] for line in sums.decode().splitlines()) == sorted(files), \
        "finish-release's SHA256SUMS lists every kind of asset"
    p = _run_check(tmp_path, sums, _assets(files, sums))
    assert p.returncode == 0, p.stdout + p.stderr
    subjects = (tmp_path / "attest" / "subjects.txt").read_text(encoding="ascii").splitlines()
    want = {**{n: hashlib.sha256(d).hexdigest() for n, d in files.items()}, "SHA256SUMS": hashlib.sha256(sums).hexdigest()}
    assert sorted(subjects) == sorted(f"{sha}  {n}" for n, sha in want.items())
    for kind in (".apk", fr.SETUP_ASSET, fr.SETUP_SIG_ASSET, fr.MANIFEST_ASSET, fr.TRAY_ASSET,
                 fr.SATELLITE_SETUP_ASSET, *fr.SBOM_ASSETS, fr.MAC_SETUP_ASSET, *fr.MAC_SIGNATURE_ASSETS,
                 "SHA256SUMS"):
        assert any(s.endswith(kind) for s in subjects), kind


@pytest.mark.parametrize("change, why", [
    (lambda a: a + [{"name": "extra.bin", "digest": "sha256:" + "0" * 64}], "the release holds"),
    (lambda a: [x for x in a if x["name"] != fr.TRAY_ASSET], "the release holds"),
    (lambda a: [{**x, "digest": "sha256:" + "0" * 64} if x["name"] == fr.SETUP_ASSET else x for x in a],
     "not the .* the release job made"),
    (lambda a: [{**x, "digest": "sha256:" + "0" * 64} if x["name"] == "SHA256SUMS" else x for x in a],
     "not the .* the release job made"),
])
def test_a_release_that_is_not_what_the_signing_job_made_is_not_attested(tmp_path, change, why):
    files = _every_kind()
    sums = _sums_for(files)
    p = _run_check(tmp_path, sums, change(_assets(files, sums)))
    assert p.returncode != 0 and re.search(why, p.stdout + p.stderr), p.stdout + p.stderr
    assert not (tmp_path / "attest" / "subjects.txt").exists()


def test_a_sha256sums_without_the_sboms_is_refused(tmp_path):
    files = _every_kind()
    tail = ("  " + fr.WEB_SBOM_ASSET + "\n").encode()
    sums = b"".join(line for line in _sums_for(files).splitlines(keepends=True) if not line.endswith(tail))
    del files[fr.WEB_SBOM_ASSET]
    p = _run_check(tmp_path, sums, _assets(files, sums))
    assert p.returncode != 0 and "names no domovoi-web.cdx.json" in p.stdout + p.stderr


def test_the_bundle_a_run_before_attached_is_no_subject(tmp_path):
    """A re-run of attest finds publish-provenance's bundle on the release:
    neither a subject nor a reason to refuse. Any other extra file is."""
    files = _every_kind()
    sums = _sums_for(files)
    bundle = {"name": fr.provenance_asset("v1.3.0"), "digest": "sha256:" + "0" * 64}
    p = _run_check(tmp_path, sums, _assets(files, sums) + [bundle])
    assert p.returncode == 0, p.stdout + p.stderr
    subjects = (tmp_path / "attest" / "subjects.txt").read_text(encoding="ascii")
    assert ".intoto.jsonl" not in subjects
    other = {"name": fr.provenance_asset("v1.2.0"), "digest": "sha256:" + "0" * 64}
    (tmp_path / "b").mkdir()
    p = _run_check(tmp_path / "b", sums, _assets(files, sums) + [other])
    assert p.returncode != 0 and "the release holds" in p.stdout + p.stderr


# ─── the provenance bundle, on the release ───────────────────────────────

def _bundle_check() -> str:
    (step,) = [s for s in JOBS["attest"]["steps"] if s.get("name") == "The provenance bundle, for the release"]
    return step["run"].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


def _bundle(subjects: dict[str, str], *, lines: int = 1, payload_type: str = "application/vnd.in-toto+json") -> str:
    import base64
    statement = {"_type": "https://in-toto.io/Statement/v1", "predicateType": "https://slsa.dev/provenance/v1",
                 "subject": [{"name": n, "digest": {"sha256": s}} for n, s in subjects.items()], "predicate": {}}
    one = json.dumps({"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json",
                      "verificationMaterial": {}, "dsseEnvelope": {
                          "payload": base64.b64encode(json.dumps(statement).encode()).decode(),
                          "payloadType": payload_type, "signatures": [{"sig": "MEUC"}]}})
    return "\n".join([one] * lines) + "\n"


def _run_bundle_check(tmp_path: Path, subjects: dict[str, str], bundle: str) -> tuple[subprocess.CompletedProcess, Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "attestation.json").write_text(bundle, encoding="utf-8")
    (tmp_path / "subjects.txt").write_text("".join(f"{s}  {n}\n" for n, s in sorted(subjects.items())), encoding="ascii")
    out = tmp_path / fr.provenance_asset("v1.3.0")
    script = tmp_path / "bundle.py"
    script.write_text(_bundle_check(), encoding="utf-8")
    p = subprocess.run([sys.executable, "-I", str(script), str(tmp_path / "attestation.json"),
                        str(tmp_path / "subjects.txt"), str(out)], capture_output=True, text=True)
    return p, out


def test_the_bundle_goes_on_the_release_only_when_it_names_exactly_the_subjects(tmp_path):
    subjects = {"DomovoiSetup.exe": "a" * 64, "SHA256SUMS": "b" * 64}
    p, out = _run_bundle_check(tmp_path / "ok", subjects, _bundle(subjects))
    assert p.returncode == 0, p.stdout + p.stderr
    assert out.read_text(encoding="utf-8") == _bundle(subjects)
    for name, bundle, why in (
            ("fewer", _bundle({"DomovoiSetup.exe": "a" * 64}), "the bundle names"),
            ("other", _bundle({**subjects, "SHA256SUMS": "c" * 64}), "the bundle names"),
            ("two", _bundle(subjects, lines=2), "2 lines"),
            ("type", _bundle(subjects, payload_type="text/plain"), "no signed in-toto"),
            ("media", _bundle(subjects).replace("vnd.dev.sigstore.bundle", "vnd.other"), "not a Sigstore bundle")):
        p, out = _run_bundle_check(tmp_path / name, subjects, bundle)
        assert p.returncode != 0 and why in p.stdout + p.stderr, (name, p.stdout + p.stderr)
        assert not out.exists(), name


def test_the_attest_job_hands_the_bundle_on_as_an_artifact():
    steps = JOBS["attest"]["steps"]
    (att,) = [s for s in steps if str(s.get("uses", "")).startswith("actions/attest-build-provenance@")]
    assert att["id"] == "provenance"
    (check,) = [s for s in steps if s.get("name") == "The provenance bundle, for the release"]
    assert check["env"] == {"BUNDLE": "${{ steps.provenance.outputs.bundle-path }}"}
    assert '"$RUNNER_TEMP/provenance/domovoi-$TAG.intoto.jsonl"' in check["run"]
    (up,) = [s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert up["with"]["name"] == "release-provenance" and up["with"]["if-no-files-found"] == "error"
    assert steps.index(att) < steps.index(check) < steps.index(up)
    assert fr.provenance_asset("v1.6.0") == "domovoi-v1.6.0.intoto.jsonl", \
        "Scorecard's Signed-Releases counts *.intoto.jsonl as provenance"


def test_publish_provenance_attaches_the_bundle_with_contents_write_alone():
    job = JOBS["publish-provenance"]
    assert job["permissions"] == {"contents": "write"}
    assert "environment" not in job and "secrets." not in _job_text("publish-provenance")
    assert set(job["needs"]) == {"plan", "attest"}
    cond = job["if"]
    assert "!cancelled()" in cond and "needs.attest.result == 'success'" in cond
    assert "github.ref == 'refs/heads/main'" in cond
    assert not [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    (down,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")]
    assert down["with"] == {"name": "release-provenance", "path": "${{ runner.temp }}/provenance"}
    (step,) = [s for s in job["steps"] if "run" in s]
    run = step["run"]
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert 'name="domovoi-$TAG.intoto.jsonl"' in run
    assert 'gh release upload "$rel" "$file" --repo "$GITHUB_REPOSITORY" --clobber' in run
    assert "contents/android/release.json?ref=refs/tags/$TAG" in run and 'print(f"app-{name}")' in run
    assert "gh release download" in run, "each upload is read back"


def test_finish_release_leaves_the_bundle_where_publish_provenance_put_it():
    """A second finish-release run (Re-run failed jobs) finds the bundle on
    both releases: it is neither unknown nor outside SHA256SUMS."""
    name = fr.provenance_asset("v1.6.0")
    apk = [{"file": "a.apk", "size": 1, "sha256": "1" * 64}]
    fr._check_published_apks({"assets": [{"name": "a.apk", "size": 1}, {"name": name}]}, apk, "v1.6.0")
    with pytest.raises(fr.Refused):
        fr._check_published_apks({"assets": [{"name": "a.apk", "size": 1}, {"name": name}]}, apk)
    assert fr._check_app_tag_release({"assets": [{"name": "a.apk", "size": 1}, {"name": name}]},
                                     "app-1.6.0", apk, "v1.6.0") == []
    with pytest.raises(fr.Refused):
        fr._check_app_tag_release({"assets": [{"name": "a.apk", "size": 1}, {"name": name}]}, "app-1.6.0", apk)


# ─── the app path's release branch and its pull request ──────────────────

def test_the_app_path_commits_on_release_tag_never_main():
    steps = JOBS["sign-app"]["steps"]
    names = [str(s.get("name", "")) for s in steps]
    branch = names.index("The release branch, release/<tag>, at the dispatched commit")
    sign = names.index("Sign and publish the app (release.ps1)")
    key = names.index("Check the release key secrets (nothing pushed yet)")
    assert key < branch < sign
    step = steps[branch]
    assert step["if"] == "steps.plan.outputs.sign_app == 'true'"
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}, "no secret in the branch step"
    run = step["run"]
    assert 'branch="release/$TAG"' in run
    assert 'git push --quiet origin "$DISPATCHED:refs/heads/$branch"' in run
    assert "--force" not in run and " -f " not in run and "+$DISPATCHED" not in run
    assert 'git merge-base --is-ancestor "$there" "$DISPATCHED"' in run
    assert 'git branch --quiet --set-upstream-to="origin/$branch" "$branch"' in run
    # Nothing in the jobs with secrets pushes to main.
    for s in steps + JOBS["release"]["steps"]:
        assert "refs/heads/main" not in str(s.get("run", "")).replace("+refs/heads/main:refs/remotes/origin/main", "")
    assert fr.release_branch("v1.6.0") == "release/v1.6.0"


def test_the_release_pr_job_opens_the_pull_request_and_waits_for_nobody():
    job = JOBS["release-pr"]
    assert job["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write"}
    assert "environment" not in job and "secrets." not in _job_text("release-pr")
    assert set(job["needs"]) == {"plan", "sign-app"}
    cond = job["if"]
    assert "needs.plan.outputs.path == 'app'" in cond and "needs.sign-app.result == 'success'" in cond
    assert "github.ref == 'refs/heads/main'" in cond and "!cancelled()" in cond
    assert not [s for s in job["steps"] if "uses" in s], "no action, no checkout: gh alone"
    (step,) = job["steps"]
    run = step["run"]
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert 'gh pr create --repo "$repo" --base main --head "$branch"' in run
    # The token's own pull request starts no workflow; a dispatch does.
    assert 'gh workflow run ci.yml --repo "$repo" --ref "$branch"' in run
    # A merge commit keeps the tag's commit (and stable) on main's history.
    assert "--auto --merge" in run and "--squash" not in run and "--rebase" not in run
    assert "--admin" not in run, "never past the rule"
    # The branch's tip must be the tag's commit, or the PR carries another.
    assert '[ "$head" = "$tagged" ]' in run
    for word in ("sleep", "gh pr checks", "--watch"):
        assert word not in run, "nothing waits for the review or CI"


def test_ci_can_be_started_by_hand_on_the_release_branch():
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    on = ci[True] if True in ci else ci["on"]
    assert "workflow_dispatch" in on
    assert ci["jobs"]["ci-ok"]["name"] == "ci passed"


# ─── the sbom job and its hand-over ──────────────────────────────────────

def test_the_sbom_job_is_read_only_and_secret_free():
    job = JOBS["sbom"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job and "secrets." not in _job_text("sbom")
    assert job["needs"] == "plan"
    text = _job_text("sbom")
    for kind, name in (("server", fr.SERVER_SBOM_ASSET), ("web", fr.WEB_SBOM_ASSET), ("android", fr.ANDROID_SBOM_ASSET),
                       ("ios", fr.IOS_SBOM_ASSET)):
        assert f"sbom.py {kind} " in text and f"/sboms/{name}" in text, kind
    (app,) = [s for s in job["steps"] if str(s.get("name", "")).startswith("The app's SBOM")]
    assert app["if"] == "needs.plan.outputs.path == 'app'", "the app's SBOM only with the APKs"
    (up,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert up["with"]["name"] == "release-sboms"


def test_the_signing_job_attaches_the_sboms_through_finish_release():
    job = JOBS["release"]
    assert "sbom" in job["needs"]
    (down,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")
               and (s.get("with") or {}).get("name") == "release-sboms"]
    assert down["with"] == {"name": "release-sboms", "path": "${{ runner.temp }}/sboms"}
    assert "env" not in down, "the download step is handed no secret"
    (finish,) = [s for s in job["steps"] if str(s.get("name", "")).startswith("Finish the release")]
    assert '--sbom-dir "$RUNNER_TEMP/sboms" --provenance' in finish["run"]


def test_the_app_tag_release_comes_from_finish_release_after_release_ps1_with_no_new_permission():
    """The app tag's own release (app-<versionName>, for F-Droid) is made by
    finish-release in the signing job, with the token that job already has:
    only after release.ps1 (which pushes the tag app-<versionName> at the
    commit the APKs were built from) on an app release, and on a run that
    finishes one (sign_app false: the tag was pushed by the earlier attempt).
    No step makes a release of the app tag or a tag on its own."""
    job = JOBS["release"]
    assert job["permissions"] == {"contents": "write"}
    names = [str(s.get("name", "")) for s in job["steps"]]
    assert "Sign and publish the app (release.ps1)" in [str(s.get("name", "")) for s in JOBS["sign-app"]["steps"]]
    assert "sign-app" in job["needs"]
    finish = next(i for i, n in enumerate(names) if n.startswith("Finish the release"))
    step = job["steps"][finish]
    assert "if" not in step, "finish-release runs on every release; it decides from the tag's android/release.json"
    assert set(step["env"]) == {"RELEASE_SIGNING_KEY", "RELEASE_SIGNING_KEY_PASSPHRASE", "GH_TOKEN"}
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "scripts/release/finish_release.py --tag" in step["run"]
    for s in job["steps"] + JOBS["sign-app"]["steps"]:
        run = str(s.get("run", ""))
        assert "app-" not in run or "release create" not in run
        assert "git tag" not in run
    # finish-release's own app release: never Latest, at the existing tag.
    src = (REPO / "scripts" / "release" / "finish_release.py").read_text(encoding="utf-8")
    call = src[src.index('t.gh("release", "create", app_tag'):]
    call = call[:call.index(")\n")]
    assert '"--verify-tag"' in call and '"--latest=false"' in call
    assert "--prerelease" not in call and "--clobber" not in call and "--target" not in call


# ─── the Mac package ─────────────────────────────────────────────────────

XCODE = "/Applications/Xcode_16.4.app"


def test_the_mac_build_job_is_read_only_and_secret_free():
    job = JOBS["build-mac"]
    assert job["permissions"] == {"contents": "read"}
    assert "environment" not in job and "secrets." not in _job_text("build-mac")
    assert job["needs"] == "plan" and job["runs-on"] == "macos-15"
    assert job["if"] == "github.ref == 'refs/heads/main'"
    (co,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/checkout@")]
    assert co["with"] == {"ref": "${{ github.sha }}", "fetch-depth": 0, "persist-credentials": False}
    for step in job["steps"]:
        assert "env" not in step, "no step of the Mac build is handed anything"
    text = _job_text("build-mac")
    assert XCODE in text and "xcode-select -s" in text and "sort -V" not in text, "Xcode by its path, never the newest"
    (build,) = [s for s in job["steps"] if "mac/build.sh" in str(s.get("run", ""))]
    assert '--tag "$TAG" --ref "$TAG" --cmake pinned' in build["run"]
    (up,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert up["with"]["name"] == "release-mac-pkg" and up["with"]["if-no-files-found"] == "error"
    assert "DomovoiSetup-mac.pkg" in up["with"]["path"] and fr.MAC_BUILD_RECORD in up["with"]["path"]


def test_the_mac_build_names_the_tag_only_on_the_dispatched_commit_or_under_its_app_commit():
    (step,) = [s for s in JOBS["build-mac"]["steps"] if s.get("name") == "The tag, named here on the dispatched commit"]
    run = step["run"]
    assert 'git tag -f "$TAG" "$GITHUB_SHA"' in run
    assert '[ "$(git rev-parse "$tagged^")" = "$GITHUB_SHA" ]' in run
    assert '= android/release.json' in run


def test_the_signing_job_waits_for_the_mac_build_and_hands_it_to_finish_release():
    job = JOBS["release"]
    assert "build-mac" in job["needs"] and "needs.build-mac.result == 'success'" in job["if"]
    (down,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/download-artifact@")
               and (s.get("with") or {}).get("name") == "release-mac-pkg"]
    assert down["with"] == {"name": "release-mac-pkg", "path": "${{ runner.temp }}/mac"}
    assert "env" not in down and "if" not in down, "every release carries it; the download sees no secret"
    (finish,) = [s for s in job["steps"] if str(s.get("name", "")).startswith("Finish the release")]
    assert '--mac-pkg "$RUNNER_TEMP/mac/DomovoiSetup-mac.pkg"' in finish["run"]


def test_only_the_signing_and_finishing_jobs_run_in_the_release_environment():
    assert [n for n, j in JOBS.items() if "environment" in j] == ["sign-app", "release"]
    assert all(JOBS[n]["environment"] == "release" and JOBS[n]["permissions"] == {"contents": "write"}
               for n in ("sign-app", "release"))


# ─── finishing only after the release's pull request is on main ───────────

def test_the_finishing_job_has_no_app_key_and_waits_for_the_merge():
    finish = _job_text("release")
    for secret in ("ANDROID_KEYSTORE", "ANDROID_KEY_PASSWORD", "ANDROID_KEY_ALIAS"):
        assert secret not in finish, secret
    names = [str(s.get("name", "")) for s in JOBS["release"]["steps"]]
    wait = names.index("The release's pull request is merged (the tag is on main)")
    assert names.index("Check out the tag to finish at") < wait
    assert wait < next(i for i, n in enumerate(names) if n.startswith("Finish the release"))
    step = JOBS["release"]["steps"][wait]
    assert "env" not in step, "the wait is handed no secret and no token"
    assert step["if"] == "steps.plan.outputs.finish_at != github.sha"
    assert step["run"].endswith('--tag "$TAG" --wait-for-main 60')
    # The job outlives the wait.
    assert step["timeout-minutes"] > 60 and JOBS["release"]["timeout-minutes"] > step["timeout-minutes"]
    # It starts only after the pull request is open, and not after a failure.
    cond = JOBS["release"]["if"]
    assert "release-pr" in JOBS["release"]["needs"] and "!cancelled()" in cond
    assert "needs.release-pr.result == 'success'" in cond
    assert "needs.release-pr.result == 'skipped' && needs.plan.outputs.path != 'app'" in cond
    assert "needs.sign-app.result == 'skipped' && needs.plan.outputs.sign_app != 'true'" in cond


def test_signing_the_app_runs_only_when_the_app_changed():
    cond = JOBS["sign-app"]["if"]
    assert "needs.plan.outputs.sign_app == 'true'" in cond and "!cancelled()" in cond
    for need in ("sbom", "build-mac", "fh-direct", "build-app", "native-libs"):
        assert need in JOBS["sign-app"]["needs"] and f"needs.{need}.result == 'success'" in cond, need


def test_the_files_the_second_approval_needs_are_kept_long_enough():
    """The finish job starts after the pull request merges, maybe days on."""
    for name in ("sbom", "build-mac", "fh-direct"):
        (up,) = [s for s in JOBS[name]["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
        assert up["with"]["retention-days"] >= 14, name


FAKE_GH_PR = r"""#!/bin/sh
# A fake gh: state from the environment, every call logged.
echo "$*" >>"$FAKE_LOG"
case "$*" in
  *git/ref/tags/*) echo "commit $FAKE_TAG_SHA" ;;
  *compare/*) echo "$FAKE_COMPARE" ;;
  *git/ref/heads/*) [ -n "$FAKE_HEAD" ] || exit 1; echo "$FAKE_HEAD" ;;
  "pr list"*--state\ open*) echo 7 ;;
  "pr list"*) echo "$FAKE_PR" ;;
  "pr create"*|"workflow run"*|"pr merge"*) exit 0 ;;
  *) exit 1 ;;
esac
"""


def _release_pr(tmp_path: Path, *, compare: str, head: str, pr: str = "null null") -> tuple[int, str, str]:
    (step,) = JOBS["release-pr"]["steps"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "gh").write_bytes(FAKE_GH_PR.encode("ascii"))
    (bin_dir / "gh").chmod(0o755)
    script = tmp_path / "release-pr.sh"
    script.write_bytes(('PATH="$(cd "$(dirname "$0")/bin" && pwd):$PATH"\n' + step["run"]).encode("utf-8"))
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    env = {**os.environ, "TAG": "v1.3.0", "GITHUB_REPOSITORY": "o/r", "GITHUB_SERVER_URL": "https://example.invalid",
           "GITHUB_RUN_ID": "1", "RUNNER_TEMP": tmp_path.as_posix(), "FAKE_LOG": log.as_posix(),
           "GITHUB_STEP_SUMMARY": (tmp_path / "summary.md").as_posix(),
           "FAKE_TAG_SHA": "a" * 40, "FAKE_COMPARE": compare, "FAKE_HEAD": head, "FAKE_PR": pr}
    p = subprocess.run([BASH, script.as_posix()], capture_output=True, text=True, env=env, timeout=60)
    return p.returncode, p.stdout + p.stderr, log.read_text(encoding="utf-8")


@requires_bash
@pytest.mark.parametrize("compare", ["ahead", "identical"])
def test_release_pr_succeeds_with_a_note_once_the_tag_is_on_main(tmp_path, compare):
    """Merged already, its branch deleted: nothing to open, nothing to fail."""
    code, out, calls = _release_pr(tmp_path, compare=compare, head="")
    assert code == 0, out
    assert "on main already" in out and "pr create" not in calls and "heads" not in calls


@requires_bash
def test_release_pr_opens_the_pull_request_while_the_tag_is_off_main(tmp_path):
    code, out, calls = _release_pr(tmp_path, compare="diverged", head="a" * 40)
    assert code == 0, out
    assert "pr create" in calls and "workflow run ci.yml" in calls and "pr merge 7" in calls


@requires_bash
@pytest.mark.parametrize("head, pr, why", [
    ("", "null null", "no branch"),
    ("b" * 40, "null null", "would not carry the tag's commit"),
    ("a" * 40, "7 MERGED", "squash or rebase"),
])
def test_release_pr_refuses_what_would_leave_the_tag_off_main(tmp_path, head, pr, why):
    code, out, calls = _release_pr(tmp_path, compare="diverged", head=head, pr=pr)
    assert code == 1 and why in out, out
    assert "pr create" not in calls and "pr merge" not in calls


def test_ci_builds_the_mac_package_with_the_same_xcode():
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["mac"]
    text = yaml.safe_dump(job, width=10**9)
    assert job["runs-on"] == "macos-15" and job["if"] == "needs.changes.outputs.mac == 'true'"
    assert XCODE in text and "sort -V" not in text and "secrets." not in text
    (step,) = [s for s in job["steps"] if s.get("working-directory") == "mac"]
    assert step["run"] == "swift build && swift test"
    assert "mac" in ci["jobs"]["ci-ok"]["needs"]
    assert ci["jobs"]["changes"]["outputs"]["mac"] == "${{ steps.filter.outputs.mac }}"
    (flt,) = [s for s in ci["jobs"]["changes"]["steps"] if s.get("id") == "filter"]
    # Which paths start it: test_ops_ci_workflow.py.
    assert "mac=$(apple mac '^(mac/|" in flt["run"]
    assert re.search(r"for k in [^;]*\bmac\b[^;]*; do", flt["run"]), "a run started by hand runs it too"


def test_every_artifact_action_is_pinned_by_sha():
    for job, step in _steps_using("actions/"):
        assert re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", step["uses"]), (job, step["uses"])


def test_ci_makes_the_sboms_the_same_way():
    ci = yaml.safe_load((REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["sbom"]
    text = yaml.safe_dump(job, width=10**9)  # unfolded, as _job_text
    assert "secrets." not in text and "permissions" not in job
    for kind in ("server", "web", "android"):
        assert f"sbom.py {kind} " in text
    assert "--init-script ../scripts/release/sbom-android.init.gradle" in text


def test_security_md_says_how_to_verify_a_release():
    text = (REPO / "SECURITY.md").read_text(encoding="utf-8")
    assert "## Verifying a release" in text
    # OPS-22: the command people copy is the strict one.
    assert ("gh attestation verify <file> -R coders-farm-official/domovoi "
            "--signer-workflow coders-farm-official/domovoi/.github/workflows/release.yml "
            "--source-ref refs/heads/main") in text
