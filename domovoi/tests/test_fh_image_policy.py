"""When the Friend Houses images are built (domovoi/friend_houses/
image_policy.py): Testing asked whether a helper rebuild obeys the
internet setting and whether an internet blip can leave fast transfer and
calls down.

Pinned, for the fast-transfer helper (by its own build path) and for Tor,
the listener and the photo decoder: no rebuild on a restart; a cached
build (no --pull, no --no-cache) when the inputs change; the monthly
refresh with --pull --no-cache when due; a failed or forbidden refresh
keeps the current image; under "never" with no image a plain refusal,
and with the base here a build with no network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domovoi import egress
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import image_policy
from domovoi.friend_houses import listener_runtime as lrt
from domovoi.friend_houses import photo_decoder as pd
from domovoi.friend_houses import tor_runtime as rt

NOW = datetime.now(timezone.utc)
OLD = (NOW - timedelta(days=image_policy.MAX_AGE_DAYS + 1)).isoformat()
FRESH = NOW.isoformat()


@pytest.fixture(autouse=True)
def _fresh_policy():
    image_policy.reset()
    yield
    image_policy.reset()


def _docker(images: dict, tag: dict, calls: list, *, build_ok=True, base_here=True, built_id="sha256:new"):
    """images: id -> (label, created); tag: {"t": id}."""
    async def docker(*args, **kw):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            ref = args[-1]
            if ref.startswith("debian:") or "@sha256:" in ref:
                return (0, "sha256:base", "") if base_here else (1, "", "No such image")
            ref = tag.get("t") if ref in (drt.IMAGE_TAG, pd.IMAGE_TAG, rt.IMAGE_TAG, lrt.IMAGE_TAG) else ref
            if ref not in images:
                return 1, "", "No such image"
            label, created = images[ref]
            return 0, f"{ref}|{label}|{created}", ""
        if args[0] == "build":
            if not build_ok:
                return 1, "", "Temporary failure resolving 'deb.debian.org'"
            label = args[args.index("--label") + 1].split("=", 1)[1]
            if "--iidfile" in args:
                Path(args[args.index("--iidfile") + 1]).write_text(built_id)
            images[built_id] = (label, NOW.isoformat())
            tag["t"] = built_id
            return 0, "", ""
        return 0, "", ""
    return docker


def _patch(monkeypatch, fake):
    """Every module that runs docker here (the base check is tor_runtime's)."""
    for mod in (drt, rt, lrt):
        monkeypatch.setattr(mod, "_docker", fake)


def _builds(calls):
    return [c for c in calls if c[0] == "build"]


# ─── The fast-transfer helper ────────────────────────────────────────────


@pytest.fixture
def helper(monkeypatch):
    monkeypatch.setattr(drt, "context_tar", lambda: b"ctx")
    state: dict = {"rec": "sha256:mine"}

    async def recorded():
        return state["rec"]

    async def note(i):
        state["rec"] = i

    monkeypatch.setattr(drt, "_recorded", recorded)
    monkeypatch.setattr(drt, "_note", note)
    return state


async def test_a_restart_reuses_the_helper_image_no_build(monkeypatch, helper):
    calls: list = []
    images = {"sha256:mine": (drt.build_sha(b"ctx"), FRESH)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    for _ in range(3):  # three starts
        assert await drt.ensure_image() == "sha256:mine"
    assert _builds(calls) == []


async def test_changed_inputs_build_from_the_cache_no_pull_no_no_cache(monkeypatch, helper):
    calls: list = []
    images = {"sha256:mine": ("an older build", FRESH)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    assert await drt.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" not in build and "--no-cache" not in build and "--network" not in build
    assert helper["rec"] == "sha256:new"


async def test_the_monthly_refresh_pulls_and_runs_apt_again(monkeypatch, helper):
    calls: list = []
    images = {"sha256:mine": (drt.build_sha(b"ctx"), OLD)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    assert await drt.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" in build and "--no-cache" in build


async def test_a_failed_refresh_keeps_the_current_image_and_waits_before_trying_again(monkeypatch, helper):
    calls: list = []
    images = {"sha256:mine": (drt.build_sha(b"ctx"), OLD)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls, build_ok=False))
    assert await drt.ensure_image() == "sha256:mine"  # a blip never takes the helper down
    assert await drt.ensure_image() == "sha256:mine"
    assert len(_builds(calls)) == 1  # the next restart didn't start another download


async def test_under_never_the_refresh_is_skipped_and_the_image_kept(monkeypatch, helper):
    calls: list = []
    images = {"sha256:mine": (drt.build_sha(b"ctx"), OLD)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    with egress.override_policy("never"):
        assert await drt.ensure_image() == "sha256:mine"
    assert _builds(calls) == []


async def test_under_never_with_no_image_and_no_base_it_says_why(monkeypatch, helper):
    helper["rec"] = None
    calls: list = []
    _patch(monkeypatch, _docker({}, {}, calls, base_here=False))
    with egress.override_policy("never"):
        with pytest.raises(image_policy.NeedsDownload) as e:
            await drt.ensure_image()
    assert str(e.value) == ("Fast transfer needs a one-time download that this house's internet setting "
                            "doesn't allow.")
    assert _builds(calls) == []


async def test_under_never_with_the_base_here_it_builds_with_no_network(monkeypatch, helper):
    helper["rec"] = None
    calls: list = []
    _patch(monkeypatch, _docker({}, {}, calls, base_here=True))
    with egress.override_policy("never"):
        assert await drt.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert build[build.index("--network") + 1] == "none" and "--pull" not in build
    # ...and when that cache-only build can't finish, the same plain refusal.
    calls.clear()
    image_policy.reset()
    helper["rec"] = None
    _patch(monkeypatch, _docker({}, {}, calls, base_here=True, build_ok=False))
    with egress.override_policy("never"):
        with pytest.raises(image_policy.NeedsDownload):
            await drt.ensure_image()


async def test_the_helper_says_needs_download_on_its_page(monkeypatch):
    from domovoi.friend_houses import direct_service as ds

    monkeypatch.setattr(ds, "_STATE", dict(ds._STATE, helper=None, problem=None, map_users=0))

    async def start(self):
        raise image_policy.NeedsDownload(image_policy.NEEDS_DOWNLOAD)

    async def stop(self):
        return None

    retried: list = []
    monkeypatch.setattr(ds.HelperProc, "start", start)
    monkeypatch.setattr(ds.HelperProc, "stop", stop)
    monkeypatch.setattr(ds, "_retry_later", lambda why: retried.append(why))
    assert await ds._start_helper(6372) is None
    assert ds._STATE["problem"] == "needs_download" and retried == []
    jsx = (Path(ds.__file__).resolve().parents[2] / "web" / "static" / "friend_direct.jsx").read_text(
        encoding="utf-8")
    assert "needs_download" in jsx and "one-time download" in jsx


# ─── Tor, the listener, the photo decoder ────────────────────────────────


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_tor_and_the_listener_keep_their_image_when_the_refresh_cant_download(monkeypatch, which):
    """The same bug there: an image due for its monthly refresh whose build
    failed left Friend Houses with no Tor or listener at all."""
    mod = rt if which == "tor" else lrt
    label = rt.dockerfile_sha() if which == "tor" else lrt.build_sha()
    calls: list = []
    images = {"sha256:cur": (label, OLD)}
    monkeypatch.setattr(mod, "_docker", _docker(images, {"t": "sha256:cur"}, calls, build_ok=False))
    if which == "listener":
        monkeypatch.setattr(lrt, "_docker", _docker(images, {"t": "sha256:cur"}, calls, build_ok=False))

    async def recorded():
        return "sha256:cur"
    monkeypatch.setattr(mod, "_recorded", recorded)
    assert await mod.ensure_image() == "sha256:cur"
    (build,) = _builds(calls)
    assert "--pull" in build and "--no-cache" in build
    with egress.override_policy("never"):
        image_policy.reset()
        calls.clear()
        assert await mod.ensure_image() == "sha256:cur"
    assert _builds(calls) == []


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_tor_and_the_listener_build_from_the_cache_when_their_inputs_change(monkeypatch, which):
    mod = rt if which == "tor" else lrt
    calls: list = []
    images = {"sha256:cur": ("old inputs", FRESH)}
    monkeypatch.setattr(mod, "_docker", _docker(images, {"t": "sha256:cur"}, calls))
    noted: list = []

    async def note_built(i):
        noted.append(i)
    monkeypatch.setattr(mod, "_note_built", note_built)
    assert await mod.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" not in build and "--no-cache" not in build
    assert noted == ["sha256:new"]


async def test_the_photo_decoder_reuses_refreshes_and_keeps(monkeypatch):
    monkeypatch.setattr(pd, "context_tar", lambda: b"photos")
    want = __import__("hashlib").sha256(b"photos").hexdigest()
    monkeypatch.setattr(pd, "_IMAGE", {})
    state = {"rec": "sha256:cur"}

    async def recorded():
        return state["rec"]

    async def note(i):
        state["rec"] = i
    monkeypatch.setattr(pd, "_recorded", recorded)
    monkeypatch.setattr(pd, "_note", note)
    calls: list = []
    images = {"sha256:cur": (want, FRESH)}
    monkeypatch.setattr(rt, "_docker", _docker(images, {"t": "sha256:cur"}, calls))
    assert await pd.ensure_image() == "sha256:cur"
    assert await pd.ensure_image() == "sha256:cur"
    assert _builds(calls) == []
    # Due: refreshed with --pull --no-cache (it had no refresh before).
    images["sha256:cur"] = (want, OLD)
    monkeypatch.setattr(pd, "_IMAGE", {})
    assert await pd.ensure_image() == "sha256:new"
    assert "--no-cache" in _builds(calls)[-1]
    # Due again, and the refresh fails: the current image is kept.
    images["sha256:new"] = (want, OLD)
    monkeypatch.setattr(pd, "_IMAGE", {})
    image_policy.reset()
    monkeypatch.setattr(rt, "_docker", _docker(images, {"t": "sha256:new"}, calls, build_ok=False))
    assert await pd.ensure_image() == "sha256:new"


def test_build_flags_and_the_base():
    assert image_policy.build_flags(refresh=True, offline=False) == ["--pull", "--no-cache"]
    assert image_policy.build_flags(refresh=False, offline=False) == []
    assert image_policy.build_flags(refresh=False, offline=True) == ["--network", "none"]
    for f in (drt.DOCKERFILE, lrt.DOCKERFILE, rt.DOCKERFILE, pd.DOCKERFILE):
        assert "@sha256:" in image_policy.base_ref(f.read_bytes()), f.name
