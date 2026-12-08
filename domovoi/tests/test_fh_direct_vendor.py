"""The fast-transfer helper's vendored modules (direct_vendor.py): the pin,
the verify-then-build path, the download from the release, the Windows
side's firewall note, finish-release's check, and the two workflows making
the tar with the one shared script. No database, no network, no Docker."""

from __future__ import annotations

import asyncio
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
    monkeypatch.setattr(dv, "_release_tag", lambda: "v1.6.0")  # a release's version, whatever pyproject says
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
    # A file of the pinned size counts as there until it is hashed; one of
    # another size doesn't count at all (so the pinned one is downloaded).
    assert drt.installed() is (len(bad) == len(TAR))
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
    monkeypatch.setattr(dv, "_release_tag", lambda: android_app.release_tag())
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


def _fake_fetch(monkeypatch, *, status: int | None = None, data: bytes = TAR) -> list[str]:
    """fetchers._fetch_pinned writing ``data``, or answering HTTP ``status``."""
    from domovoi.satellite_media import fetchers

    urls: list[str] = []

    def fake(url, dest, *, sha256, size, progress=None):
        urls.append(url)
        if status is not None:
            raise fetchers.PinnedFetchError(f"HTTP {status}", reason=fetchers.PinnedFetchError.server_answered(status))
        dest.write_bytes(data)

    monkeypatch.setattr(fetchers, "_turned_off", lambda what: None)
    monkeypatch.setattr(fetchers, "_fetch_pinned", fake)
    return urls


@pytest.mark.parametrize("where", ["cache", "checkout"])
def test_a_stale_tar_of_another_size_is_passed_over_and_the_pinned_one_downloaded(tmp_path, monkeypatch,
                                                                                    where) -> None:
    _pin(tmp_path, monkeypatch)
    stale = dv.cached_path(dv.pin()) if where == "cache" else dv.IN_TREE
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"an older node_modules.tar")
    assert not drt.installed() and drt.obtainable()            # not "installed": turning it on downloads
    urls = _fake_fetch(monkeypatch)
    ok, message = dv.fetch()
    assert ok, message
    assert len(urls) == 1 and drt.installed() and drt.vendor_bytes() == TAR
    if where == "checkout":
        assert stale.read_bytes() == b"an older node_modules.tar"   # never deleted, only skipped


class _FakeProc:
    """HelperProc whose start builds the context, as drt.prepare does."""

    def __init__(self, port: int) -> None:
        self.port, self.bound, self.stopped = port, True, False
        self.ready = asyncio.get_running_loop().create_future()

    @property
    def running(self) -> bool:
        return not self.stopped

    async def start(self) -> None:
        drt.context_tar()
        self.ready.set_result(True)

    async def stop(self) -> None:
        self.stopped = True


def _service_state(monkeypatch, tmp_path) -> None:
    from domovoi import admin_auth

    monkeypatch.setattr(admin_auth, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(ds, "_STATE", dict(ds._STATE, helper=None, problem=None, vendor_next=0.0,
                                           vendor_note=None, vendor_refused=False))
    monkeypatch.setattr(ds, "HelperProc", _FakeProc)


async def test_a_same_size_tar_refused_at_build_falls_through_to_the_download(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    _service_state(monkeypatch, tmp_path)
    dv.IN_TREE.parent.mkdir()
    dv.IN_TREE.write_bytes(TAR[:-1] + b"!")                    # the pinned size, other bytes
    assert drt.installed() and await ds._ensure_vendor() is True
    urls = _fake_fetch(monkeypatch)
    h = await ds._start_helper(6372)
    assert isinstance(h, _FakeProc) and h.running            # downloaded, then started on the pinned bytes
    assert len(urls) == 1 and ds._STATE["vendor_refused"] is False and ds._STATE["problem"] is None
    assert dv.IN_TREE.read_bytes() == TAR[:-1] + b"!"          # the checkout's file is left alone


async def test_a_refused_tar_and_a_failed_download_say_not_installed_and_wait(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    _service_state(monkeypatch, tmp_path)
    dv.IN_TREE.parent.mkdir()
    dv.IN_TREE.write_bytes(TAR[:-1] + b"!")
    urls = _fake_fetch(monkeypatch, status=503)
    assert await ds._start_helper(6372) is None
    assert ds._STATE["problem"] == "not_installed"             # not helper_down forever
    assert ds._STATE["vendor_next"] > 0 and len(urls) == 1
    assert await ds._ensure_vendor() is False and len(urls) == 1   # the 15-minute wait holds
    note = json.loads((tmp_path / "config" / ds.FIREWALL_STATE_NAME).read_text(encoding="utf-8"))
    assert note == {"enabled": False, "port": None}


async def test_the_firewall_note_follows_the_vendor_check(tmp_path, monkeypatch) -> None:
    _pin(tmp_path, monkeypatch)
    _service_state(monkeypatch, tmp_path)
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    monkeypatch.setattr(ds, "_policy", lambda: "always")
    monkeypatch.setattr(ds, "wanted", lambda house: True)

    async def settings():
        return dr.Settings(enabled=True, port=7000)

    monkeypatch.setattr(ds, "load_settings", settings)
    _fake_fetch(monkeypatch, status=503)
    note = tmp_path / "config" / ds.FIREWALL_STATE_NAME
    await ds.reconcile()                                       # wanted, but the helper's files can't be had
    assert ds._STATE["problem"] == "not_installed"
    assert json.loads(note.read_text(encoding="utf-8")) == {"enabled": False, "port": None}
    monkeypatch.setitem(ds._STATE, "vendor_next", 0.0)
    _fake_fetch(monkeypatch)
    await ds.reconcile()
    assert isinstance(ds._STATE["helper"], _FakeProc) and ds._STATE["problem"] is None
    assert json.loads(note.read_text(encoding="utf-8")) == {"enabled": True, "port": 7000}


def test_a_404_for_this_versions_asset_is_remembered_and_the_page_says_so(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    _pin(tmp_path, monkeypatch)
    assert ds.availability(dr.Settings()) == (True, None)
    _fake_fetch(monkeypatch, status=500)                       # not definite: still offered
    assert dv.fetch()[0] is False and dv.obtainable()
    _fake_fetch(monkeypatch, status=404)
    assert dv.fetch()[0] is False
    assert not dv.obtainable() and not drt.obtainable()
    assert ds.availability(dr.Settings()) == (
        False, "Fast transfer needs the helper from a Domovoi release; this build doesn't have one.")
    monkeypatch.setattr(dv, "_release_tag", lambda: "v1.6.1")  # an update asks again
    assert dv.obtainable()
    monkeypatch.setattr(dv, "_release_tag", lambda: "v1.6.0")
    _fake_fetch(monkeypatch)                                   # the release got its files after all
    assert dv.fetch()[0] is True
    assert dv.obtainable() and not (dv.CACHE_DIR / dv.NO_RELEASE_NOTE).exists()


def test_a_build_whose_version_is_no_release_offers_no_download(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ds, "is_mac", lambda: False)
    monkeypatch.setattr(ds, "_native_windows", lambda: False)
    monkeypatch.setattr(ds, "_fh_enabled", lambda: True)
    _pin(tmp_path, monkeypatch)
    monkeypatch.setattr(dv, "_release_tag", lambda: None)
    assert ds.availability(dr.Settings()) == (False, dv.NO_RELEASE)
    dv.IN_TREE.parent.mkdir()
    dv.IN_TREE.write_bytes(TAR)                                # a developer's own tar: usable all the same
    assert ds.availability(dr.Settings()) == (True, None)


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
        # An exact Node (and so npm): the tar's bytes are npm's output, and
        # the pin came from this version. A floating "20" could move them.
        assert node["with"]["node-version"] == "20.20.2"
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


# ─── building the image: idempotent and race-safe (Testing, 2026-12-07) ──


def _fake_docker(images: dict[str, tuple[str, str]], tag: dict[str, str], calls: list, built_id: str = "sha256:new"):
    """``images``: id -> (build sha, created); ``tag``: what the tag points at."""
    async def docker(*args, **kw):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            ref = args[-1]
            ref = tag.get("t") if ref == drt.IMAGE_TAG else ref
            if ref not in images:
                return 1, "", "No such image"
            sha, created = images[ref]
            return 0, f"{ref}|{sha}|{created}", ""
        if args[0] == "build":
            iid = args[args.index("--iidfile") + 1]
            Path(iid).write_text(built_id)
            images[built_id] = (args[args.index("--label") + 1].split("=", 1)[1], "2099-01-01T00:00:00Z")
            tag["t"] = built_id
            return 0, "", ""
        return 0, "", ""
    return docker


async def test_this_houses_image_is_found_by_its_recorded_id_not_the_tag(monkeypatch) -> None:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    monkeypatch.setattr(drt, "context_tar", lambda: b"ctx")
    want = drt.build_sha(b"ctx")
    noted: list = []

    async def recorded():
        return "sha256:mine"

    async def note(i):
        noted.append(i)

    monkeypatch.setattr(drt, "_recorded", recorded)
    monkeypatch.setattr(drt, "_note", note)
    calls: list = []
    # Another house on this Docker built the same content a moment later:
    # the tag now names its image. Ours is still there, by its ID.
    images = {"sha256:mine": (want, now), "sha256:theirs": (want, now)}
    monkeypatch.setattr(drt, "_docker", _fake_docker(images, {"t": "sha256:theirs"}, calls))
    assert await drt.ensure_image() == "sha256:mine"
    assert not any(c[0] == "build" for c in calls) and noted == []


async def test_a_build_records_the_id_docker_built_even_if_the_tag_moved(monkeypatch) -> None:
    monkeypatch.setattr(drt, "context_tar", lambda: b"ctx")
    noted: list = []

    async def recorded():
        return None

    async def note(i):
        noted.append(i)

    monkeypatch.setattr(drt, "_recorded", recorded)
    monkeypatch.setattr(drt, "_note", note)
    calls: list = []
    images: dict = {}
    tag: dict = {}
    docker = _fake_docker(images, tag, calls, built_id="sha256:ours")

    async def racing(*args, **kw):
        out = await docker(*args, **kw)
        if args[0] == "build":
            tag["t"] = "sha256:someone-else"   # another build finished right after ours
        return out

    monkeypatch.setattr(drt, "_docker", racing)
    assert await drt.ensure_image() == "sha256:ours"
    assert noted == ["sha256:ours"]
    build = next(c for c in calls if c[0] == "build")
    assert "--iidfile" in build


async def test_one_build_at_a_time(monkeypatch) -> None:
    import asyncio

    monkeypatch.setattr(drt, "context_tar", lambda: b"ctx")
    state: dict = {"rec": None}

    async def recorded():
        return state["rec"]

    async def note(i):
        state["rec"] = i

    monkeypatch.setattr(drt, "_recorded", recorded)
    monkeypatch.setattr(drt, "_note", note)
    calls: list = []
    monkeypatch.setattr(drt, "_docker", _fake_docker({}, {}, calls))
    a, b = await asyncio.gather(drt.ensure_image(), drt.ensure_image())
    assert a == b == "sha256:new"
    assert sum(1 for c in calls if c[0] == "build") == 1
