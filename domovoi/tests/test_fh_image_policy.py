"""When the Friend Houses images are built (domovoi/friend_houses/
image_policy.py): Testing asked whether a helper rebuild obeys the
internet setting and whether an internet blip can leave fast transfer and
calls down, then found five low follow-ups (cycle 160, testvm).

Pinned, for the fast-transfer helper (by its own build path) and for Tor,
the listener and the photo decoder: no rebuild on a restart; a cached
build (no --pull, no --no-cache) when the inputs change, carrying the
image's refreshed-at label; the monthly refresh (--pull --no-cache) when
that label is 30 days old, never by the image's Created time; a failed or
forbidden refresh keeps the current image, and a failed one waits 6 hours
even across a core restart (a small file in the config folder); the hold
is logged once, "refreshing" only when one runs; under "never" no build
starts (log only: these images don't run then); every failure quotes
Docker's error.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domovoi import egress
from domovoi.friend_houses import direct_runtime as drt
from domovoi.friend_houses import image_policy
from domovoi.friend_houses import listener_runtime as lrt
from domovoi.friend_houses import photo_decoder as pd
from domovoi.friend_houses import tor_runtime as rt
from domovoi.friend_houses.tor_runtime import DockerFailed

NOW = datetime.now(timezone.utc)
OLD = (NOW - timedelta(days=image_policy.MAX_AGE_DAYS + 10)).isoformat()
FRESH = NOW.isoformat()
LABEL = image_policy.REFRESHED_LABEL


@pytest.fixture(autouse=True)
def _state(monkeypatch, tmp_path):
    """The refresh record lives in a throwaway folder; once-only log lines
    start fresh (a new core process)."""
    path = tmp_path / image_policy.STATE_NAME
    monkeypatch.setattr(image_policy, "_state_path", lambda: path)
    image_policy.reset()
    yield path
    image_policy.reset()


def _docker(images: dict, tag: dict, calls: list, *, build_ok=True, built_id="sha256:new",
            err="E: Failed to fetch http://deb.debian.org/debian/dists/trixie/InRelease"):
    """images: id -> (inputs label, created, refreshed-at or None); tag: {"t": id}."""
    async def docker(*args, **kw):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            ref = args[-1]
            ref = tag.get("t") if ref in (drt.IMAGE_TAG, pd.IMAGE_TAG, rt.IMAGE_TAG, lrt.IMAGE_TAG) else ref
            if ref not in images:
                return 1, "", "No such image"
            label, created, refreshed = (tuple(images[ref]) + (None,))[:3]
            return 0, f"{ref}|{label}|{created}|{refreshed or '<no value>'}", ""
        if args[0] == "build":
            if not build_ok:
                return 1, "", "step 3/7\n" + err
            labels = [args[i + 1] for i, a in enumerate(args) if a == "--label"]
            inputs = labels[0].split("=", 1)[1]
            refreshed = next((v.split("=", 1)[1] for v in labels if v.startswith(LABEL + "=")), None)
            if "--iidfile" in args:
                Path(args[args.index("--iidfile") + 1]).write_text(built_id)
            images[built_id] = (inputs, NOW.isoformat(), refreshed)
            tag["t"] = built_id
            return 0, "", ""
        return 0, "", ""
    return docker


def _patch(monkeypatch, fake):
    for mod in (drt, rt, lrt):
        monkeypatch.setattr(mod, "_docker", fake)


def _builds(calls):
    return [c for c in calls if c[0] == "build"]


def _label(build, name=LABEL):
    return next((build[i + 1].split("=", 1)[1] for i, a in enumerate(build)
                 if a == "--label" and build[i + 1].startswith(name + "=")), None)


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


WANT = drt.build_sha(b"ctx")


async def test_a_restart_reuses_the_helper_image_no_build(monkeypatch, helper):
    calls: list = []
    _patch(monkeypatch, _docker({"sha256:mine": (WANT, FRESH, FRESH)}, {"t": "sha256:mine"}, calls))
    for _ in range(3):  # three starts
        assert await drt.ensure_image() == "sha256:mine"
    assert _builds(calls) == []


async def test_changed_inputs_build_from_the_cache_and_carry_the_refresh_date(monkeypatch, helper):
    """Review 4: a cached build can bring back old apt layers, so the
    image's Created time says nothing about its last refresh: the label
    carries over."""
    calls: list = []
    refreshed = (NOW - timedelta(days=12)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    images = {"sha256:mine": ("an older build", OLD, refreshed)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    assert await drt.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" not in build and "--no-cache" not in build
    assert _label(build) == refreshed
    assert helper["rec"] == "sha256:new"
    # And it isn't due: 12 days since the refresh, whatever Created says.
    images["sha256:new"] = (WANT, OLD, refreshed)
    calls.clear()
    assert await drt.ensure_image() == "sha256:new"
    assert _builds(calls) == []


async def test_without_a_label_or_image_the_record_or_now_is_carried(monkeypatch, helper, _state):
    helper["rec"] = None
    _state.write_text(json.dumps({drt.WHAT: {"refreshed_at": "2026-11-20T00:00:00Z"}}))
    calls: list = []
    _patch(monkeypatch, _docker({}, {}, calls))
    assert await drt.ensure_image() == "sha256:new"
    assert _label(_builds(calls)[0]) == "2026-11-20T00:00:00Z"
    _state.unlink()
    helper["rec"] = None
    calls.clear()
    _patch(monkeypatch, _docker({}, {}, calls, built_id="sha256:second"))
    await drt.ensure_image()
    stamp = image_policy.parse_time(_label(_builds(calls)[0]))
    assert stamp is not None and abs((stamp - datetime.now(timezone.utc)).total_seconds()) < 120


async def test_the_refresh_is_due_by_its_label_not_created(monkeypatch, helper, _state, caplog):
    calls: list = []
    images = {"sha256:mine": (WANT, FRESH, (NOW - timedelta(days=40)).isoformat())}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls))
    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.image_policy")
    assert await drt.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" in build and "--no-cache" in build
    stamp = image_policy.parse_time(_label(build))
    assert abs((stamp - datetime.now(timezone.utc)).total_seconds()) < 120
    assert "refreshing the fast-transfer helper image: it is 40 days old" in caplog.text
    assert json.loads(_state.read_text())[drt.WHAT]["refreshed_at"] == _label(build)


async def test_a_failed_refresh_keeps_the_image_and_waits_six_hours_across_a_restart(monkeypatch, helper,
                                                                                    _state, caplog):
    calls: list = []
    images = {"sha256:mine": (WANT, FRESH, OLD)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:mine"}, calls, build_ok=False))
    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.image_policy")
    assert await drt.ensure_image() == "sha256:mine"  # a blip never takes the helper down
    assert len(_builds(calls)) == 1
    assert "Failed to fetch" in caplog.text  # Docker's own words, trimmed
    failed_at = json.loads(_state.read_text())[drt.WHAT]["failed_at"]
    # A core restart: the in-memory state is gone, the file isn't.
    image_policy.reset()
    caplog.clear()
    for _ in range(3):
        assert await drt.ensure_image() == "sha256:mine"
    assert len(_builds(calls)) == 1  # no download during the hold
    # Review 2: "refreshing" only when one runs; the hold said once, at info.
    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert not any("refreshing" in m for m in infos)
    held = [m for m in infos if "the last refresh failed at" in m]
    assert len(held) == 1 and failed_at in held[0] and "next try after" in held[0]
    assert "40 days old" in held[0]
    # Six hours later it's tried again.
    later = datetime.now(timezone.utc) + timedelta(hours=6, minutes=1)
    real_build = image_policy.build

    async def build_later(*a, **kw):
        return await real_build(*a, **{**kw, "now": later})
    monkeypatch.setattr(image_policy, "build", build_later)
    await drt.ensure_image()
    assert len(_builds(calls)) == 2


async def test_under_never_the_refresh_is_skipped_said_once_and_the_image_kept(monkeypatch, helper, caplog):
    calls: list = []
    _patch(monkeypatch, _docker({"sha256:mine": (WANT, FRESH, OLD)}, {"t": "sha256:mine"}, calls))
    caplog.set_level(logging.INFO, logger="domovoi.friend_houses.image_policy")
    with egress.override_policy("never"):
        assert await drt.ensure_image() == "sha256:mine"
        assert await drt.ensure_image() == "sha256:mine"
    assert _builds(calls) == []
    infos = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert len([m for m in infos if "doesn't allow" in m]) == 1


async def test_under_never_no_build_starts_and_no_page_sentence(monkeypatch, helper):
    """Review 3: the helper never starts under "never", so the old
    "needs a one-time download" sentence couldn't be reached: it's gone.
    A build asked for anyway is refused, for the log only."""
    helper["rec"] = None
    calls: list = []
    _patch(monkeypatch, _docker({}, {}, calls))
    with egress.override_policy("never"):
        with pytest.raises(DockerFailed, match="needs the internet"):
            await drt.ensure_image()
    assert _builds(calls) == []
    root = Path(drt.__file__).resolve().parents[2]
    for rel in ("web/static/friend_direct.jsx", "domovoi/friend_houses/direct_service.py",
                "domovoi/friend_houses/image_policy.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "needs_download" not in text and "one-time download" not in text, rel


# ─── Tor, the listener, the photo decoder ────────────────────────────────


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_tor_and_the_listener_keep_their_image_when_the_refresh_cant_download(monkeypatch, which, caplog):
    mod = rt if which == "tor" else lrt
    label = rt.dockerfile_sha() if which == "tor" else lrt.build_sha()
    calls: list = []
    images = {"sha256:cur": (label, FRESH, OLD)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:cur"}, calls, build_ok=False))

    async def recorded():
        return "sha256:cur"
    monkeypatch.setattr(mod, "_recorded", recorded)
    caplog.set_level(logging.WARNING, logger="domovoi.friend_houses.image_policy")
    assert await mod.ensure_image() == "sha256:cur"
    (build,) = _builds(calls)
    assert "--pull" in build and "--no-cache" in build
    assert "Failed to fetch" in caplog.text
    with egress.override_policy("never"):
        image_policy.reset()
        calls.clear()
        assert await mod.ensure_image() == "sha256:cur"
    assert _builds(calls) == []


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_tor_and_the_listener_build_from_the_cache_when_their_inputs_change(monkeypatch, which):
    mod = rt if which == "tor" else lrt
    calls: list = []
    images = {"sha256:cur": ("old inputs", OLD, "2026-11-30T00:00:00Z")}
    _patch(monkeypatch, _docker(images, {"t": "sha256:cur"}, calls))
    noted: list = []

    async def note_built(i):
        noted.append(i)
    monkeypatch.setattr(mod, "_note_built", note_built)
    assert await mod.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert "--pull" not in build and "--no-cache" not in build
    assert _label(build) == "2026-11-30T00:00:00Z"
    assert noted == ["sha256:new"]


async def test_the_photo_decoder_reuses_refreshes_keeps_and_says_why(monkeypatch, caplog):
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
    images = {"sha256:cur": (want, OLD, FRESH)}  # old Created, fresh refresh: not due
    monkeypatch.setattr(rt, "_docker", _docker(images, {"t": "sha256:cur"}, calls))
    assert await pd.ensure_image() == "sha256:cur"
    assert await pd.ensure_image() == "sha256:cur"
    assert _builds(calls) == []
    # Due by its label: refreshed with --pull --no-cache.
    images["sha256:cur"] = (want, FRESH, OLD)
    monkeypatch.setattr(pd, "_IMAGE", {})
    assert await pd.ensure_image() == "sha256:new"
    assert "--no-cache" in _builds(calls)[-1]
    # Due again, and the refresh fails: the current image is kept, and the
    # warning quotes Docker as the other three do (review 5).
    images["sha256:new"] = (want, FRESH, OLD)
    monkeypatch.setattr(pd, "_IMAGE", {})
    image_policy.reset()
    caplog.set_level(logging.WARNING, logger="domovoi.friend_houses.image_policy")
    monkeypatch.setattr(rt, "_docker", _docker(images, {"t": "sha256:new"}, calls, build_ok=False))
    monkeypatch.setattr(image_policy, "_load", lambda: {})
    assert await pd.ensure_image() == "sha256:new"
    assert "building the friend photos decoder failed: E: Failed to fetch" in caplog.text


def test_build_flags_and_the_state_file(_state):
    assert image_policy.build_flags(refresh=True) == ["--pull", "--no-cache"]
    assert image_policy.build_flags(refresh=False) == []
    _state.write_text("not json")
    assert image_policy._load() == {}
    image_policy._record("x", failed_at="2026-12-01T00:00:00Z")
    image_policy._record("x", refreshed_at="2026-12-02T00:00:00Z", failed_at=None)
    assert json.loads(_state.read_text()) == {"x": {"refreshed_at": "2026-12-02T00:00:00Z"}}


# ─── Testing r24: an image from before the label ─────────────────────────


CREATED_EARLIER = "2026-11-10T08:00:00+00:00"


@pytest.mark.parametrize("which", ["tor", "listener"])
async def test_r24_a_replaced_image_without_label_or_record_carries_its_created_time(monkeypatch, which):
    """An image built before 1.6.0 has no refreshed-at label, and no record
    in the file: a cached build carries ITS Created time, not "now" (which
    put the first monthly refresh up to 30 days late)."""
    mod = rt if which == "tor" else lrt
    calls: list = []
    images = {"sha256:cur": ("old inputs", CREATED_EARLIER, None)}
    _patch(monkeypatch, _docker(images, {"t": "sha256:cur"}, calls))

    async def note_built(i):
        pass
    monkeypatch.setattr(mod, "_note_built", note_built)
    assert await mod.ensure_image() == "sha256:new"
    (build,) = _builds(calls)
    assert _label(build) == "2026-11-10T08:00:00Z"


async def test_r24_the_helper_carries_created_and_a_record_still_wins(monkeypatch, helper, _state):
    calls: list = []
    _patch(monkeypatch, _docker({"sha256:mine": ("an older build", CREATED_EARLIER, None)},
                                {"t": "sha256:mine"}, calls))
    assert await drt.ensure_image() == "sha256:new"
    assert _label(_builds(calls)[0]) == "2026-11-10T08:00:00Z"
    # A recorded refresh is more exact than Created: it comes first.
    helper["rec"] = "sha256:mine"
    _state.write_text(json.dumps({drt.WHAT: {"refreshed_at": "2026-11-25T00:00:00Z"}}))
    calls.clear()
    _patch(monkeypatch, _docker({"sha256:mine": ("an older build", CREATED_EARLIER, None)},
                                {"t": "sha256:mine"}, calls, built_id="sha256:second"))
    assert await drt.ensure_image() == "sha256:second"
    assert _label(_builds(calls)[0]) == "2026-11-25T00:00:00Z"


def test_r24_carried_order(_state):
    created = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
    assert image_policy.carried("x", "2026-11-20T00:00:00Z", created) == "2026-11-20T00:00:00Z"
    assert image_policy.carried("x", None, created) == "2026-11-01T12:00:00Z"
    stamp = image_policy.parse_time(image_policy.carried("x", None, None))  # a first build: now
    assert abs((stamp - datetime.now(timezone.utc)).total_seconds()) < 120
