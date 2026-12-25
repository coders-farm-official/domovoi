"""The feature flags apps read (domovoi/feature_flags.py): every flag's
route, parameter and code exists, and every web route or query parameter
gained since 1.6.1 (``data/web_routes_v1_6_1.json``, that release's route
table) has a flag. No DB, no network."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi import APIRouter
from httpx import ASGITransport, AsyncClient

from domovoi import build_info, feature_flags, git_version
from domovoi.feature_flags import API, FLAGS, ROOM, api_features, room_features
from web.backend.api import capabilities as capabilities_api
from web.backend.main import app

REPO = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).parent / "data" / "web_routes_v1_6_1.json"

#: New since 1.6.1 and deliberately without a flag: route or "route ?param",
#: and why. Empty: give a new route a flag unless no app could ever care.
NO_FLAG: dict[str, str] = {}


_DUMP = "import json; from web.backend.main import app; print(json.dumps(app.openapi()['paths']))"


@lru_cache(maxsize=1)
def _paths() -> str:
    """The web app's own route table, from a fresh interpreter. The shared
    ``app`` holds whatever plugin routes an earlier test in the shard
    mounted (and may have cached a schema with them)."""
    done = subprocess.run(
        [sys.executable, "-c", _DUMP], cwd=REPO, capture_output=True, text=True, encoding="utf-8",
        timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert done.returncode == 0, done.stderr[-4000:]
    return done.stdout.strip().splitlines()[-1]


def _routes() -> dict[str, set[str]]:
    return {
        f"{method.upper()} {path}": {p["name"] for p in op.get("parameters", []) if p["in"] == "query"}
        for path, ops in json.loads(_paths()).items()
        for method, op in ops.items()
    }


def test_names_are_unique_short_and_described() -> None:
    from domovoi.streaming import CORE_FEATURES

    names = [f.name for f in FLAGS]
    assert len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-z][a-z0-9_]{2,31}", n) for n in names), names
    assert all(f.about and f.where in (API, ROOM) for f in FLAGS)
    # ready.features is one list: a registry name never shadows another.
    taken = {*CORE_FEATURES, "room_display", "mic_dsp", "wake_claim", "capture_cancel"}
    assert not taken & {f.name for f in FLAGS if f.where == ROOM and not f.in_core}
    assert {f.name for f in FLAGS if f.in_core} <= set(CORE_FEATURES)
    assert not set(room_features()) & set(CORE_FEATURES)


def test_every_flag_s_route_parameter_and_code_exist() -> None:
    routes, problems = _routes(), []
    for f in (f for f in FLAGS if feature_flags.present(f)):
        problems += [f"{f.name}: no route {r}" for r in f.routes if r not in routes]
        problems += [f"{f.name}: no parameter {p} on {r}" for r, p in f.params if p not in routes.get(r, set())]
        for path, text in f.code:
            if text not in (REPO / path).read_text(encoding="utf-8"):
                problems.append(f"{f.name}: {path} no longer holds {text!r}")
        if f.where == API and not (f.routes or f.params or f.code):
            problems.append(f"{f.name}: names nothing that can be checked")
    assert not problems, problems


def test_every_route_since_the_release_has_a_flag() -> None:
    before = {k: set(v) for k, v in json.loads(BASELINE.read_text(encoding="utf-8")).items()}
    named_routes = {r for f in FLAGS for r in f.routes}
    named_params = {p for f in FLAGS for p in f.params}
    unnamed = []
    for route, params in _routes().items():
        if route not in before:
            if route not in named_routes and route not in NO_FLAG:
                unnamed.append(route)
            continue
        unnamed += [f"{route} ?{p}" for p in params - before[route]
                    if (route, p) not in named_params and f"{route} ?{p}" not in NO_FLAG]
    assert not unnamed, f"add a flag in domovoi/feature_flags.py (or say why not in NO_FLAG): {unnamed}"


def test_a_plugin_mounted_on_the_shared_app_is_not_a_new_route() -> None:
    router = APIRouter()

    @router.get("/things")
    def things(colour: str = "") -> None: ...

    before, schema = list(app.router.routes), app.openapi_schema
    try:
        app.include_router(router, prefix="/api/plugins/flagfake", tags=["plugin:flagfake"])
        app.openapi_schema = None
        # The control: the shared app does show it.
        assert "/api/plugins/flagfake/things" in app.openapi()["paths"]
        _paths.cache_clear()
        test_every_route_since_the_release_has_a_flag()
        assert not [r for r in _routes() if "flagfake" in r]
    finally:
        app.router.routes[:] = before
        app.openapi_schema = schema


def test_a_flag_written_ahead_of_its_feature_waits_for_the_code(monkeypatch) -> None:
    from domovoi.handlers import dropin

    monkeypatch.delattr(dropin, "is_hang_up", raising=False)
    assert "hang_up_while_opening" not in room_features()
    monkeypatch.setattr(dropin, "is_hang_up", lambda said: True, raising=False)
    assert "hang_up_while_opening" in room_features()


def test_the_hang_up_flag_means_the_socket_uses_it() -> None:
    from domovoi.handlers import dropin

    streaming = (REPO / "domovoi" / "streaming.py").read_text(encoding="utf-8")
    assert hasattr(dropin, "is_hang_up") == ("is_hang_up(" in streaming)


@pytest.mark.asyncio
async def test_the_manifest_lists_them_and_reads_no_setting(monkeypatch) -> None:
    from domovoi.config import settings

    async def listed() -> list[str]:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            body = (await client.get("/api/capabilities")).json()
        # `features` stays the name → bool map released apps decode.
        assert set(body["features"]) == {"chat", "office", "ai"}
        assert "commit" not in json.dumps(body) and "channel" not in json.dumps(body)
        return body["api_features"]

    first = await listed()
    assert first == api_features() and "face_thumbs" in first and "timeline_sort" in first
    monkeypatch.setenv("AI_FEATURES", "false")
    monkeypatch.setenv("INTERNET_ACCESS", "never")
    monkeypatch.setattr(settings, "chat_mode_enabled", False)
    assert await listed() == first


def test_the_build_is_behind_the_device_gate() -> None:
    from domovoi.admin_auth import require_device_read

    route = next(r for r in capabilities_api.router.routes if r.path == "/api/capabilities/build")
    assert require_device_read in [d.call for d in route.dependant.dependencies]


# ── build_info ──────────────────────────────────────────────────────────


class _Git:
    def __init__(self, out: str = "", code: int = 0):
        self.stdout, self.returncode = out, code


def _build(monkeypatch, *, exact: bool, label: str, dirty: str = "", channel: str | None = "main",
           failed: bool = False, sha: str = "abc1234") -> dict:
    def run(*args: str):
        if args[0] == "rev-parse":
            return _Git(sha + "\n", 0 if sha else 128)
        if args[0] == "status":
            return _Git(dirty)
        return _Git("v1.6.1\n" if exact else "", 0 if exact else 128)

    monkeypatch.setattr(git_version, "_run", run)
    monkeypatch.setattr(git_version, "version_label", lambda rev="HEAD": label)
    monkeypatch.setattr(git_version, "tracking", lambda: {"channel": channel, "failed": failed})
    monkeypatch.setattr(build_info, "_cache", None)
    return build_info.build_info()


def test_a_release_build(monkeypatch) -> None:
    got = _build(monkeypatch, exact=True, label="1.6.1", channel="stable")
    assert got == {"commit": "abc1234", "channel": "stable", "release": True,
                   "commits_since_release": 0, "modified": False}


def test_a_build_past_a_release(monkeypatch) -> None:
    got = _build(monkeypatch, exact=False, label="1.6.1 + 14 (abc1234)")
    assert (got["release"], got["commits_since_release"], got["channel"]) == (False, 14, "main")


def test_a_changed_tree_is_not_the_release(monkeypatch) -> None:
    got = _build(monkeypatch, exact=True, label="1.6.1", dirty=" M domovoi/main.py\n")
    assert (got["release"], got["modified"]) == (False, True)


def test_a_developer_s_branch_name_is_not_sent(monkeypatch) -> None:
    assert _build(monkeypatch, exact=False, label="1.6.1 (abc1234)", channel="wf/secret-idea")["channel"] == "other"


def test_no_tags_and_no_git_claim_nothing(monkeypatch) -> None:
    got = _build(monkeypatch, exact=False, label="1.6.1 (abc1234)", channel=None, failed=True)
    assert (got["release"], got["commits_since_release"], got["channel"]) == (None, None, None)
    assert set(_build(monkeypatch, exact=False, label="1.6.1", sha="").values()) == {None}
