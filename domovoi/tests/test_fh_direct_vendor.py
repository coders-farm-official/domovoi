"""The fast-transfer helper's vendored modules (direct_vendor.py): the pin,
the verify-then-build path, the download from the release, the Windows
side's firewall note, finish-release's check, and the two workflows making
the tar with the one shared script. No database, no network, no Docker."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from domovoi.friend_houses import direct as dr
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import direct_service as ds
from domovoi.friend_houses import direct_vendor as dv

REPO = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/dev/fh_direct_vendor.sh"
TAR = b"node_modules/ pretend tar bytes" * 10


def _pin(tmp_path: Path, monkeypatch, *, data: bytes | None = TAR, lockfile: str | None = None) -> Path:
    """Point direct_vendor at a pin for ``data`` (None: not pinned yet), an
    empty cache and no tar in the checkout."""
    pin = tmp_path / "vendor.json"
    pin.write_text(json.dumps({
        "asset": dv.ASSET,
        "sha256": hashlib.sha256(data).hexdigest() if data is not None else None,
        "size": len(data) if data is not None else None,
        "lockfile_sha256": lockfile or dv.lockfile_sha256(),
    }), encoding="utf-8")
    monkeypatch.setattr(dv, "PIN_PATH", pin)
    monkeypatch.setattr(dv, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(dv, "IN_TREE", tmp_path / "checkout" / "node_modules.tar")
    return pin


# ─── the pin ──────────────────────────────────────────────────────────────


def test_the_committed_pin_is_this_lockfiles() -> None:
    raw = dv.read_pin()
    assert raw["asset"] == dv.ASSET == "domovoi-fh-direct-modules.tar"
    assert raw["lockfile_sha256"] == dv.lockfile_sha256(), \
        "package-lock.json changed: CI's fh-direct job prints the vendor.json to commit"


def test_a_pin_counts_only_for_its_own_lockfile(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    assert dv.pin() == dv.Pin(hashlib.sha256(TAR).hexdigest(), len(TAR), dv.lockfile_sha256())
    _pin(tmp_path, monkeypatch, lockfile="0" * 64)
    assert dv.pin() is None and not dv.obtainable()
    _pin(tmp_path, monkeypatch, data=None)
    assert dv.pin() is None and not dv.obtainable()


@pytest.mark.parametrize("bad", [
    {"asset": "other.tar"},
    {"sha256": "ABC"},
    {"size": 0},
    {"size": True},
    {"size": dv.MAX_BYTES + 1},
    {"sha256": None},                    # half a pin
    {"lockfile_sha256": "x"},
])
def test_a_malformed_pin_is_no_pin(tmp_path, monkeypatch, bad) -> None:
    pin = _pin(tmp_path, monkeypatch)
    pin.write_text(json.dumps({**json.loads(pin.read_text(encoding="utf-8")), **bad}), encoding="utf-8")
    with pytest.raises(ValueError):
        dv.read_pin()
    assert dv.pin() is None


# ─── verify, then build ──────────────────────────────────────────────────


def test_no_tar_gives_the_plain_message(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    assert not drt.installed() and drt.obtainable()
    with pytest.raises(drt.NotInstalled) as e:
        drt.context_tar()
    assert str(e.value) == "Fast transfer isn't available yet: this house doesn't have the helper."


def test_no_pin_gives_the_plain_message_even_with_a_tar(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch, data=None)
    dv.IN_TREE.parent.mkdir()
    dv.IN_TREE.write_bytes(TAR)
    assert not drt.installed() and not drt.obtainable()
    with pytest.raises(drt.NotInstalled, match="this house doesn't have the helper"):
        drt.context_tar()


@pytest.mark.parametrize("where", ["cache", "checkout"])
@pytest.mark.parametrize("bad", [TAR[:-1] + b"!", TAR + b"more"])
def test_a_hash_mismatch_is_refused_and_nothing_is_built(tmp_path, monkeypatch, where, bad) -> None:
    p = _pin(tmp_path, monkeypatch)
    path = dv.cached_path(dv.pin()) if where == "cache" else dv.IN_TREE
    path.parent.mkdir(parents=True)
    path.write_bytes(bad)
    assert drt.installed()                                     # a file is there...
    with pytest.raises(drt.VendorRefused, match="don't match the ones this version of Domovoi pins"):
        drt.context_tar()                                      # ...but it is never used
    assert not issubclass(drt.VendorRefused, drt.NotInstalled)
    # A bad download is deleted, so the next fetch replaces it; the
    # checkout's own file is left for a person to look at.
    assert path.exists() is (where == "checkout")
    assert p.is_file()


async def test_a_refused_tar_never_reaches_docker(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    dv.IN_TREE.parent.mkdir()
    dv.IN_TREE.write_bytes(b"not the pinned bytes")
    calls = []

    async def docker(*args, **kw):
        calls.append(args)
        return 0, "", ""

    monkeypatch.setattr(drt, "_docker", docker)
    with pytest.raises(drt.VendorRefused):
        await drt.ensure_image()
    assert calls == []


@pytest.mark.parametrize("where", ["cache", "checkout"])
def test_the_pinned_tar_goes_into_the_build_context(tmp_path, monkeypatch, where) -> None:
    _pin(tmp_path, monkeypatch)
    path = dv.cached_path(dv.pin()) if where == "cache" else dv.IN_TREE
    path.parent.mkdir(parents=True)
    path.write_bytes(TAR)
    assert drt.installed()
    ctx = drt.context_tar()
    with tarfile.open(fileobj=io.BytesIO(ctx)) as tar:
        assert tar.extractfile("node_modules.tar").read() == TAR
    assert ctx == drt.build_context(TAR)                       # CI's path makes the same bytes


# ─── the download ────────────────────────────────────────────────────────


def test_fetch_downloads_the_pinned_asset_from_this_versions_release(tmp_path, monkeypatch) -> None:
    from domovoi import android_app
    from domovoi.satellite_media import fetchers

    _pin(tmp_path, monkeypatch)
    seen = {}

    def fake_fetch(url, dest, *, sha256, size, progress=None):
        seen.update(url=url, sha256=sha256, size=size)
        dest.write_bytes(TAR)

    monkeypatch.setattr(fetchers, "_turned_off", lambda what: None)
    monkeypatch.setattr(fetchers, "_fetch_pinned", fake_fetch)
    monkeypatch.setattr(android_app, "release_tag", lambda: "v1.6.0")
    ok, message = dv.fetch()
    assert ok, message
    assert seen == {"url": "https://github.com/coders-farm-official/domovoi/releases/download/v1.6.0/"
                           "domovoi-fh-direct-modules.tar",
                    "sha256": hashlib.sha256(TAR).hexdigest(), "size": len(TAR)}
    assert drt.installed() and drt.vendor_bytes() == TAR


def test_fetch_without_a_pin_or_with_the_internet_off_downloads_nothing(tmp_path, monkeypatch) -> None:
    from domovoi.satellite_media import fetchers

    def boom(*a, **kw):
        raise AssertionError("downloaded")

    monkeypatch.setattr(fetchers, "_fetch_pinned", boom)
    _pin(tmp_path, monkeypatch, data=None)
    assert dv.fetch() == (False, dv.NOT_YET)
    _pin(tmp_path, monkeypatch)
    monkeypatch.setattr(fetchers, "_turned_off", lambda what: (False, "internet access is turned off"))
    assert dv.fetch() == (False, "internet access is turned off")


async def test_a_failed_download_waits_before_the_next(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    calls = []

    def failing():
        calls.append(1)
        return False, "the helper's files couldn't be downloaded"

    monkeypatch.setattr(dv, "fetch", failing)
    monkeypatch.setitem(ds._STATE, "vendor_next", 0.0)
    assert await ds._ensure_vendor() is False
    assert await ds._ensure_vendor() is False
    assert calls == [1]
    monkeypatch.setitem(ds._STATE, "vendor_next", 0.0)

    def works():
        dv.cached_path(dv.pin()).parent.mkdir(parents=True, exist_ok=True)
        dv.cached_path(dv.pin()).write_bytes(TAR)
        return True, "downloaded"

    monkeypatch.setattr(dv, "fetch", works)
    assert await ds._ensure_vendor() is True


# ─── the page ─────────────────────────────────────────────────────────────


def test_the_page_says_so_when_this_version_has_no_helper(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    _pin(tmp_path, monkeypatch, data=None)
    assert ds.availability(dr.Settings()) == (
        False, "Fast transfer isn't available yet: this house doesn't have the helper.")
    _pin(tmp_path, monkeypatch)                                # pinned, not downloaded: turning it on fetches it
    assert ds.availability(dr.Settings()) == (True, None)
    jsx = (REPO / "web" / "static" / "friend_direct.jsx").read_text(encoding="utf-8")
    assert "problem === 'not_installed'" in jsx and "this house doesn’t have the helper" in jsx


# ─── the Windows side's firewall note ────────────────────────────────────


def test_the_firewall_note_names_the_port_only_while_on(tmp_path, monkeypatch) -> None:
    from domovoi import admin_auth

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path)
    assert ds.firewall_state(True, 6372) == {"enabled": True, "port": 6372}
    assert ds.firewall_state(False, 6372) == {"enabled": False, "port": None}
    ds._note_firewall(True, 7000)
    path = tmp_path / "fast_transfer.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"enabled": True, "port": 7000}
    ds._note_firewall(False, 7000)
    assert json.loads(path.read_text(encoding="utf-8")) == {"enabled": False, "port": None}
    # DomovoiHost reads exactly this file, as the service user.
    cs = (REPO / "windows" / "common" / "Firewall.cs").read_text(encoding="utf-8")
    assert '"/home/" + ServiceUser + "/.domovoi/' + ds.FIREWALL_STATE_NAME + '"' in cs
    assert "FastTransferDefaultPort = " + str(dr.DEFAULT_PORT) + ";" in cs
    assert f"FastTransferPortMin = {dr.PORT_MIN}" in cs and f"FastTransferPortMax = {dr.PORT_MAX}" in cs


# ─── CI and the release: one script, one pin ─────────────────────────────


def test_check_holds_a_tar_to_the_pin(tmp_path, monkeypatch) -> None:
    tar = tmp_path / "out.tar"
    tar.write_bytes(TAR)
    pin = _pin(tmp_path, monkeypatch)
    code, lines = dv.check(tar, pin)
    assert code == 0 and lines[-1] == "it is the tar domovoi/fh_direct/vendor.json pins"
    tar.write_bytes(TAR + b"x")
    code, lines = dv.check(tar, pin)
    assert code == 1 and "::error::not the pinned tar" in "\n".join(lines)
    pin = _pin(tmp_path, monkeypatch, data=None)
    code, lines = dv.check(tar, pin)
    assert code == 0 and "::warning::" in "\n".join(lines)
    assert json.loads(lines[-1]) == dv.describe(tar)          # the pin to commit, ready to paste
    pin = _pin(tmp_path, monkeypatch, lockfile="0" * 64)
    code, lines = dv.check(tar, pin)
    assert code == 1 and "package-lock.json changed" in "\n".join(lines)


def _workflow(name: str) -> dict:
    return yaml.safe_load((REPO / ".github" / "workflows" / name).read_text(encoding="utf-8"))


def _runs(job: dict) -> str:
    return "\n".join(str(s.get("run", "")) for s in job["steps"])


def test_ci_and_the_release_both_make_the_tar_with_the_shared_script() -> None:
    ci = _workflow("ci.yml")["jobs"]["fh-direct"]
    rel = _workflow("release.yml")["jobs"]["fh-direct"]
    for job in (ci, rel):
        runs = _runs(job)
        assert f"bash {SCRIPT} " in runs
        # The steps live in the script alone, so the two can't drift.
        for inline in ("npm ci", "npm install", "tar --sort", "fh_direct_lockcheck.py", "hyperdht"):
            assert inline not in runs, inline
        (node,) = [s for s in job["steps"] if str(s.get("uses", "")).startswith("actions/setup-node@")]
        assert node["with"]["node-version"] == "20"
    assert rel["permissions"] == {"contents": "read"} and "environment" not in rel
    assert "secrets." not in yaml.safe_dump(rel, width=10**9)
    script = (REPO / SCRIPT).read_text(encoding="utf-8")
    for want in ("fh_direct_lockcheck.py", "npm ci --ignore-scripts", "--sort=name", "--mtime=", "--owner=0",
                 "--numeric-owner", "--mode=", "rm -f \"$HELPER/node_modules/.package-lock.json\"",
                 "direct_vendor.py\" check"):
        assert want in script, want
    lockcheck = importlib.util.spec_from_file_location("lc", REPO / "scripts" / "dev" / "fh_direct_lockcheck.py")
    mod = importlib.util.module_from_spec(lockcheck)
    lockcheck.loader.exec_module(mod)
    (loop,) = [line for line in script.splitlines() if line.startswith("for p in ")]
    assert set(loop.split(" in ", 1)[1].split(";")[0].split()) == set(mod.BANNED)


def test_the_release_attaches_the_tar_through_finish_release() -> None:
    jobs = _workflow("release.yml")["jobs"]
    (up,) = [s for s in jobs["fh-direct"]["steps"] if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    assert up["with"]["name"] == "release-fh-direct" and up["with"]["if-no-files-found"] == "error"
    job = jobs["release"]
    assert "fh-direct" in job["needs"] and "needs.fh-direct.result == 'success'" in job["if"]
    (down,) = [s for s in job["steps"] if (s.get("with") or {}).get("name") == "release-fh-direct"]
    assert down["with"]["path"] == "${{ runner.temp }}/fh-direct" and "env" not in down
    (finish,) = [s for s in job["steps"] if str(s.get("name", "")).startswith("Finish the release")]
    assert f'--fh-direct-tar "$RUNNER_TEMP/fh-direct/{dv.ASSET}"' in finish["run"]


def _fr():
    spec = importlib.util.spec_from_file_location("finish_release_for_fh_direct",
                                                  REPO / "scripts" / "release" / "finish_release.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_finish_release_holds_the_tar_to_the_tags_pin() -> None:
    fr = _fr()
    assert fr.FH_DIRECT_ASSET == dv.ASSET
    assert fr.FH_DIRECT_PIN == dv.PIN_PATH.relative_to(REPO).as_posix()
    sha = hashlib.sha256(TAR).hexdigest()
    pinned = json.dumps({"asset": dv.ASSET, "sha256": sha, "size": len(TAR), "lockfile_sha256": "0" * 64}).encode()
    assert fr.check_fh_direct_pin(pinned, sha, len(TAR)) is None
    assert fr.check_fh_direct_pin(None, sha, len(TAR)) is None          # a tag from before vendor.json
    with pytest.raises(ValueError, match="which every server of this version trusts"):
        fr.check_fh_direct_pin(pinned, "1" * 64, len(TAR))
    unpinned = json.dumps({"asset": dv.ASSET, "sha256": None, "size": None, "lockfile_sha256": "0" * 64}).encode()
    assert "pins no domovoi-fh-direct-modules.tar yet" in fr.check_fh_direct_pin(unpinned, sha, len(TAR))
    with pytest.raises(ValueError):
        fr.check_fh_direct_pin(b"{not json", sha, len(TAR))
    rel = fr.Release(tag="v1.6.0", version="1.6.0", prerelease=False, tag_commit="1" * 40, cert="ab" * 32,
                     apks=[], setup_sha256="2" * 64, fh_direct_sha256=sha)
    assert f"{sha}  {dv.ASSET}" in fr.sums_text(rel).splitlines()
    assert f"| {dv.ASSET} |" in fr.body(rel)
