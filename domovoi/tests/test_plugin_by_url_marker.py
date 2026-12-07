"""SDK 1.27: ``@device_endpoint(by_url=True)`` (R7F-WEB-3, part 1).

A plugin marks the device-tier GETs a dashboard page loads BY URL (an
``<img>``, ``<audio>``, ``<video>``, ``window.open`` or a download link) so
that, later, only those take the read-only media cookie
(``admin_auth.require_device_media``) and every other device-tier GET takes
the household read gate (``require_device_read``).

THIS step only adds the marker. ``webkit.enforce_route_tier`` records it
on every device-tier GET (``PLUGIN_BY_URL_SCOPE_KEY`` in the ASGI scope)
but still gates EVERY device-tier GET with the media gate, so the plugins
that load GETs by URL (imagegen's pictures, sleep's streams) keep working
until they adopt the marker. The future switch is pinned below as a
strict xfail: when it lands, that test starts passing and must be turned
into an ordinary one.

A synthetic fixture plugin (no private-plugin code in core) carries one
marked GET and one unmarked GET, mounted by the core and by the web
process. DB-free: the auth primitives are faked at the seams
``install_fake_db`` and the media-cookie material patch.
"""

from __future__ import annotations

import ast
import importlib
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

from domovoi import admin_auth, plugin_http, route_markers, sdk, webkit
from domovoi.plugins_runtime.contracts import ContractReport, check_route_tiers
from domovoi.tests.auth_testkit import HEADER, install_fake_db
from web.backend.plugin_host import PluginHost

pytestmark = pytest.mark.asyncio

SLUG = "byurldemo"
TOKEN = "household-token"
KEY = b"k" * 43

# The shape the real adopters will take (a picture or an audio stream an
# <img>/<audio> loads): one GET a page loads by URL, marked, through the
# feature-detect a plugin uses to keep loading on an older core; one
# ordinary device-tier JSON GET.
PLUGIN_WEB = '''
from fastapi import APIRouter, Request
import domovoi.webkit as webkit
from domovoi.webkit import device_endpoint

router = APIRouter()

# SDK 1.27: mark the GETs a page loads by URL; an older core lacks it.
# A plain assignment and an if, the form an older core's route walk reads.
by_url = device_endpoint
if getattr(webkit, "DEVICE_ENDPOINT_BY_URL", False):
    by_url = device_endpoint(by_url=True)


@router.get("/file/{name}")
@by_url
async def file(name: str, request: Request):
    return {"name": name, "by_url": request.scope.get(webkit.PLUGIN_BY_URL_SCOPE_KEY)}


@router.get("/history")
@device_endpoint
async def history(request: Request):
    return {"by_url": request.scope.get(webkit.PLUGIN_BY_URL_SCOPE_KEY)}


def register_web(ctx):
    ctx.add_router(router)
'''


def _row(install_dir: Path) -> dict[str, Any]:
    return {
        "slug": SLUG, "name": SLUG, "version": "1.0.0", "publisher": "Example Org",
        "license": "MIT", "enabled": True, "bundled": False,
        "install_source": "zip", "source_ref": None, "install_dir": str(install_dir),
        "manifest": {
            "plugin": {"slug": SLUG},
            "entry_points": {"core": f"domovoi_plugin_{SLUG}.core",
                             "web": f"domovoi_plugin_{SLUG}.web"},
        },
        "status": "ok", "last_error": None, "installed_at": None, "updated_at": None,
    }


def _write_plugin(root: Path, source: str) -> None:
    pkg = root / f"domovoi_plugin_{SLUG}"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "web.py").write_text(textwrap.dedent(source), encoding="utf-8")


def _forget(root: Path) -> None:
    sys.modules.pop(f"domovoi_plugin_{SLUG}.web", None)
    sys.modules.pop(f"domovoi_plugin_{SLUG}", None)
    if str(root) in sys.path:
        sys.path.remove(str(root))


@pytest.fixture
def claimed(monkeypatch):
    """A set-up install with a household token, and media-cookie material
    faked so a cookie can be minted and checked without Postgres."""
    install_fake_db(monkeypatch, admin=True, sessions={"admin"}, device_token=TOKEN)
    token_hash = admin_auth._sha256(TOKEN)

    async def material(_s, *, mint_key: bool = False):
        return KEY, token_hash

    monkeypatch.setattr(admin_auth, "_media_cookie_material", material)


@pytest.fixture(params=["core", "web"])
def mount(request, tmp_path: Path):
    _write_plugin(tmp_path, PLUGIN_WEB)
    plugin_http._plugin_enabled.pop(SLUG, None)
    plugin_http._mounted.pop(SLUG, None)
    try:
        app = FastAPI()
        if request.param == "web":
            host = PluginHost()
            host.app = app
            row = _row(tmp_path)
            host.rows = {SLUG: row}
            host._mount_one(row)
            assert SLUG not in host.load_errors, host.load_errors
            yield app, f"/api/plugins/{SLUG}"
        else:
            sys.path.insert(0, str(tmp_path))
            module = importlib.import_module(f"domovoi_plugin_{SLUG}.web")
            report = ContractReport()
            check_route_tiers([module.router], report, tmp_path / f"domovoi_plugin_{SLUG}")
            assert report.errors == []
            plugin_http.mount_plugin_router(app, SLUG, module.router)
            yield app, f"/v1/plugins/{SLUG}"
    finally:
        plugin_http._plugin_enabled.pop(SLUG, None)
        plugin_http._mounted.pop(SLUG, None)
        _forget(tmp_path)


def _client(app: FastAPI, cookie: str | None = None) -> AsyncClient:
    cookies = {admin_auth.MEDIA_COOKIE_NAME: cookie} if cookie else None
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", cookies=cookies)


async def _cookie() -> str:
    minted = await admin_auth.issue_media_cookie(None)
    assert minted is not None
    return minted[0]


# ─── the API ──────────────────────────────────────────────────────────────


async def test_the_sdk_says_1_27_and_exports_the_feature_flag() -> None:
    assert tuple(int(p) for p in sdk.API_VERSION.split(".")) >= (1, 27, 0)
    assert sdk.DEVICE_ENDPOINT_BY_URL is True
    assert webkit.DEVICE_ENDPOINT_BY_URL is True
    assert sdk.device_endpoint is webkit.device_endpoint
    assert sdk.is_loaded_by_url is webkit.is_loaded_by_url


async def test_the_marker_and_the_bare_form() -> None:
    @webkit.device_endpoint(by_url=True)
    async def stream() -> None:  # pragma: no cover — never called
        pass

    @webkit.device_endpoint
    async def listing() -> None:  # pragma: no cover
        pass

    @webkit.device_endpoint(by_url=False)
    async def explicit() -> None:  # pragma: no cover
        pass

    assert webkit.is_device_endpoint(stream) and webkit.is_loaded_by_url(stream)
    assert webkit.endpoint_tier(stream) == "device"
    assert webkit.is_device_endpoint(listing) and not webkit.is_loaded_by_url(listing)
    assert webkit.is_device_endpoint(explicit) and not webkit.is_loaded_by_url(explicit)
    assert not webkit.is_loaded_by_url(None)


async def test_the_marker_fails_loudly_where_it_means_nothing() -> None:
    with pytest.raises(TypeError):
        webkit.device_endpoint(by_url="yes")
    with pytest.raises(TypeError):
        webkit.device_endpoint(True)  # the positional slip

    @webkit.open_endpoint
    async def opened() -> None:  # pragma: no cover
        pass

    with pytest.raises(webkit.EndpointTierConflict):
        webkit.device_endpoint(by_url=True)(opened)

    # Only a device-tier GET may carry it: on a POST, a websocket, or set by
    # hand without the device marker, the load refuses the plugin.
    router = APIRouter()

    @router.post("/upload")
    @webkit.device_endpoint(by_url=True)
    async def upload() -> None:  # pragma: no cover
        pass

    @router.websocket("/live")
    @webkit.device_endpoint(by_url=True)
    async def live(ws) -> None:  # pragma: no cover
        pass

    async def hand_set() -> None:  # pragma: no cover
        pass

    setattr(hand_set, webkit._BY_URL_MARKER, True)
    router.add_api_route("/hand", hand_set, methods=["GET"])

    @router.get("/fine")
    @webkit.device_endpoint(by_url=True)
    async def fine() -> None:  # pragma: no cover
        pass

    found = webkit.by_url_conflicts([router])
    assert len(found) == 3, found
    assert any(f.startswith("POST /upload") for f in found)
    assert any(f.startswith("WEBSOCKET /live") for f in found)
    assert any(f.startswith("GET /hand") for f in found)
    assert not any("/fine" in f for f in found)

    report = ContractReport()
    check_route_tiers([router], report)
    assert sum("by_url=True" in e for e in report.errors) == 3

    plugin_http._mounted.pop(SLUG, None)
    try:
        with pytest.raises(webkit.EndpointTierConflict, match="by_url"):
            plugin_http.mount_plugin_router(FastAPI(), SLUG, router)
        assert SLUG not in plugin_http._mounted
    finally:
        plugin_http._plugin_enabled.pop(SLUG, None)
        plugin_http._mounted.pop(SLUG, None)


async def test_the_web_mount_refuses_the_marker_on_a_post(tmp_path: Path) -> None:
    _write_plugin(tmp_path, '''
        from fastapi import APIRouter
        from domovoi.webkit import device_endpoint

        router = APIRouter()

        @router.post("/upload")
        @device_endpoint(by_url=True)
        async def upload():
            return {}

        def register_web(ctx):
            ctx.add_router(router)
    ''')
    try:
        app = FastAPI()
        host = PluginHost()
        host.app = app
        row = _row(tmp_path)
        host.rows = {SLUG: row}
        host._mount_one(row)
        assert SLUG not in host.mounted
        assert "by_url=True" in host.load_errors[SLUG]
    finally:
        _forget(tmp_path)


async def test_the_install_preview_sees_both_forms(tmp_path: Path) -> None:
    """The trust screen's source walk lists a marked route on the device
    tier whether the marker is the decorator call or a name bound to it."""
    _write_plugin(tmp_path, PLUGIN_WEB)
    found = route_markers.scan_marked_endpoints(tmp_path / f"domovoi_plugin_{SLUG}")
    paths = sorted(r["path"] for r in found["device"])
    assert paths == ["/file/{name}", "/history"], found
    assert found["conflicts"] == [] and found["open"] == []
    tree = ast.parse("from domovoi.sdk import device_endpoint\n"
                     "@router.get('/x')\n@device_endpoint(by_url=True)\nasync def x(): pass\n")
    assert route_markers._marker_aliases(tree) == {}


# ─── both mounts: recorded, and (for now) every device GET takes the cookie ─


async def test_the_marker_is_recorded_and_both_gets_still_take_the_cookie(mount, claimed) -> None:
    app, prefix = mount
    cookie = await _cookie()
    async with _client(app) as c:
        # No credential: the device tier refuses both.
        assert (await c.get(f"{prefix}/file/a.png")).status_code == 401
        assert (await c.get(f"{prefix}/history")).status_code == 401
        r = await c.get(f"{prefix}/file/a.png", headers={HEADER: TOKEN})
        assert r.status_code == 200 and r.json()["by_url"] is True
        r = await c.get(f"{prefix}/history", headers={HEADER: TOKEN})
        assert r.status_code == 200 and r.json()["by_url"] is False
    async with _client(app, cookie) as c:
        # The marked GET takes the media cookie, and will keep taking it.
        r = await c.get(f"{prefix}/file/a.png")
        assert r.status_code == 200 and r.json()["by_url"] is True
        # TODAY the unmarked device GET takes it too (R7F-WEB-2's interim):
        # this pins that nothing moved in this commit.
        r = await c.get(f"{prefix}/history")
        assert r.status_code == 200 and r.json()["by_url"] is False


@pytest.mark.xfail(
    strict=True,
    reason=(
        "R7F-WEB-3 part 2, not yet: once imagegen and sleep carry "
        "@device_endpoint(by_url=True), enforce_route_tier's one-line switch "
        "(gate = require_device_media if by_url else require_device_read) puts "
        "an unmarked plugin device GET on the household read gate, and the "
        "media cookie alone stops opening it. When this XPASSes, make it an "
        "ordinary test and drop the interim assertion above."
    ),
)
async def test_future_an_unmarked_device_get_refuses_the_cookie_alone(mount, claimed) -> None:
    app, prefix = mount
    cookie = await _cookie()
    async with _client(app, cookie) as c:
        assert (await c.get(f"{prefix}/file/a.png")).status_code == 200
        assert (await c.get(f"{prefix}/history")).status_code == 401
