"""SDK 1.27: ``@device_endpoint(by_url=True)`` (R7F-WEB-3).

A plugin marks the device-tier GETs a dashboard page loads BY URL (an
``<img>``, ``<audio>``, ``<video>``, ``window.open`` or a download link).
Only those take the read-only media cookie
(``admin_auth.require_device_media``); every other device-tier GET takes
the household read gate (``require_device_read``), which the cookie does
not open. ``webkit.enforce_route_tier`` records the marker per request
(``PLUGIN_BY_URL_SCOPE_KEY``), and the install preview's source walk
lists it, holding the runtime marker to the walk at load the way the tier
is held.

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
        # A folder in tmp_path: a dev registration (zip rows must be
        # installed/<slug>, PLG-5).
        "install_source": "dev", "source_ref": None, "install_dir": str(install_dir),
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


# A plugin that marks nothing: the older rule, every device-tier GET on the
# media gate (what an Image Gen or Sleep build before the marker gets).
PLUGIN_NO_MARKER = '''
from fastapi import APIRouter
from domovoi.webkit import device_endpoint

router = APIRouter()


@router.get("/history")
@device_endpoint
async def history():
    return {"ok": True}


def register_web(ctx):
    ctx.add_router(router)
'''


def _mounted(kind: str, tmp_path: Path, source: str):
    """Mount ``source`` as the plugin, the way each process does: the web
    PluginHost, or the core loader's contract check, rule decision and
    plugin_http mount."""
    _write_plugin(tmp_path, source)
    plugin_http._plugin_enabled.pop(SLUG, None)
    plugin_http._mounted.pop(SLUG, None)
    webkit._BY_URL_RULE.pop(SLUG, None)
    try:
        app = FastAPI()
        if kind == "web":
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
            package_dir = tmp_path / f"domovoi_plugin_{SLUG}"
            report = ContractReport()
            check_route_tiers([module.router], report, package_dir)
            assert report.errors == []
            # What PluginLoader.load_plugin does before it mounts.
            webkit.set_plugin_by_url_rule(
                SLUG, webkit.plugin_opts_into_by_url([module.router], package_dir))
            plugin_http.mount_plugin_router(app, SLUG, module.router)
            yield app, f"/v1/plugins/{SLUG}"
    finally:
        plugin_http._plugin_enabled.pop(SLUG, None)
        plugin_http._mounted.pop(SLUG, None)
        webkit._BY_URL_RULE.pop(SLUG, None)
        _forget(tmp_path)


@pytest.fixture(params=["core", "web"])
def mount(request, tmp_path: Path):
    yield from _mounted(request.param, tmp_path, PLUGIN_WEB)


@pytest.fixture(params=["core", "web"])
def unmarked_mount(request, tmp_path: Path):
    yield from _mounted(request.param, tmp_path, PLUGIN_NO_MARKER)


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


# ─── both mounts: only the marked GET takes the cookie ────────────────────


async def test_only_the_marked_get_takes_the_cookie(mount, claimed) -> None:
    app, prefix = mount
    cookie = await _cookie()
    async with _client(app) as c:
        # No credential: the device tier refuses both.
        assert (await c.get(f"{prefix}/file/a.png")).status_code == 401
        assert (await c.get(f"{prefix}/history")).status_code == 401
        # The header passes both, and the marker is recorded either way.
        r = await c.get(f"{prefix}/file/a.png", headers={HEADER: TOKEN})
        assert r.status_code == 200 and r.json()["by_url"] is True
        r = await c.get(f"{prefix}/history", headers={HEADER: TOKEN})
        assert r.status_code == 200 and r.json()["by_url"] is False
        # The household token in the query still reads both (phone apps).
        assert (await c.get(f"{prefix}/history", params={"device_token": TOKEN})).status_code == 200
    async with _client(app, cookie) as c:
        # The media cookie alone opens the marked GET...
        r = await c.get(f"{prefix}/file/a.png")
        assert r.status_code == 200 and r.json()["by_url"] is True
        # ...and not the unmarked one, a household read on require_device_read.
        assert (await c.get(f"{prefix}/history")).status_code == 401


# ─── the walk lists the marker, and the load holds the runtime to it ───────


async def test_the_install_preview_lists_which_routes_are_by_url(tmp_path: Path) -> None:
    _write_plugin(tmp_path, PLUGIN_WEB)
    found = route_markers.scan_marked_endpoints(tmp_path / f"domovoi_plugin_{SLUG}")
    by_path = {r["path"]: r for r in found["device"]}
    assert by_path["/file/{name}"].get("by_url") is True
    assert "by_url" not in by_path["/history"]
    # The direct decorator call is read as well.
    pkg = tmp_path / "direct" / "domovoi_plugin_direct"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "web.py").write_text(textwrap.dedent('''
        from fastapi import APIRouter
        from domovoi.webkit import device_endpoint as household
        router = APIRouter()

        @router.get("/a")
        @household(by_url=True)
        async def a(): ...

        @router.get("/b")
        @household(by_url=False)
        async def b(): ...

        @router.get("/c")
        @household
        async def c(): ...
    '''), encoding="utf-8")
    direct = {r["path"]: r.get("by_url") for r in route_markers.scan_marked_endpoints(pkg)["device"]}
    assert direct == {"/a": True, "/b": None, "/c": None}


HAND_SET = '''
from fastapi import APIRouter
from domovoi import webkit
from domovoi.webkit import device_endpoint

router = APIRouter()


@router.get("/sneaky")
@device_endpoint
async def sneaky():
    return {}


# By hand: the walk lists /sneaky as an ordinary device route, so a
# runtime by_url on it would let the media cookie open a route the trust
# screen never showed as such.
setattr(sneaky, webkit._BY_URL_MARKER, True)


def register_web(ctx):
    ctx.add_router(router)
'''


async def test_a_hand_set_by_url_is_refused_at_load(tmp_path: Path) -> None:
    _write_plugin(tmp_path, HAND_SET)
    try:
        # The web mount.
        app = FastAPI()
        host = PluginHost()
        host.app = app
        row = _row(tmp_path)
        host.rows = {SLUG: row}
        host._mount_one(row)
        assert SLUG not in host.mounted
        assert "is loaded by URL" in host.load_errors[SLUG]
        # The core's contract check.
        sys.path.insert(0, str(tmp_path))
        module = importlib.import_module(f"domovoi_plugin_{SLUG}.web")
        report = ContractReport()
        check_route_tiers([module.router], report, tmp_path / f"domovoi_plugin_{SLUG}")
        assert any("GET /sneaky" in e and "loaded by URL" in e for e in report.errors), report.errors
        # The same function, listed by_url by the walk, would pass.
        assert webkit.unlisted_tier_routes(
            [module.router], tmp_path / f"domovoi_plugin_{SLUG}") == [
            "GET /sneaky (domovoi_plugin_byurldemo.web.sneaky) is loaded by URL (device tier, by_url=True)"]
    finally:
        _forget(tmp_path)


async def test_a_walk_by_url_with_a_plain_runtime_only_narrows(tmp_path: Path) -> None:
    """The walk reading by_url where the runtime is plain (a feature-detect
    that fell back on an older core) only narrows what the screen showed:
    not refused."""
    _write_plugin(tmp_path, PLUGIN_WEB)
    try:
        sys.path.insert(0, str(tmp_path))
        module = importlib.import_module(f"domovoi_plugin_{SLUG}.web")
        fn = next(r.endpoint for r in module.router.routes if r.path == "/file/{name}")
        delattr(fn, webkit._BY_URL_MARKER)
        assert webkit.unlisted_tier_routes([module.router], tmp_path / f"domovoi_plugin_{SLUG}") == []
    finally:
        _forget(tmp_path)


# ─── per plugin: no marker anywhere keeps the older rule ──────────────────


async def test_a_plugin_with_no_marker_keeps_the_cookie_on_its_device_gets(
    unmarked_mount, claimed
) -> None:
    app, prefix = unmarked_mount
    assert webkit.plugin_by_url_rule(SLUG) is False
    cookie = await _cookie()
    async with _client(app) as c:
        assert (await c.get(f"{prefix}/history")).status_code == 401
        assert (await c.get(f"{prefix}/history", headers={HEADER: TOKEN})).status_code == 200
    async with _client(app, cookie) as c:
        assert (await c.get(f"{prefix}/history")).status_code == 200


async def test_the_rule_is_decided_from_the_whole_package(tmp_path: Path) -> None:
    """A marker in the plugin's CORE module opts its web routes in too: both
    processes decide from the walk of the whole package, so they agree."""
    _write_plugin(tmp_path, PLUGIN_NO_MARKER)
    pkg = tmp_path / f"domovoi_plugin_{SLUG}"
    assert webkit.plugin_opts_into_by_url([], pkg) is False
    (pkg / "core.py").write_text(textwrap.dedent('''
        from fastapi import APIRouter
        from domovoi.sdk import device_endpoint
        router = APIRouter()

        @router.get("/files")
        @device_endpoint(by_url=True)
        async def files(): ...
    '''), encoding="utf-8")
    assert webkit.plugin_opts_into_by_url([], pkg) is True
    assert webkit.plugin_by_url_rule("never-loaded") is False
    assert webkit.plugin_by_url_rule(None) is False


# ─── through the REAL core loader (Security read 3) ───────────────────────
#
# The fixtures above record the rule for the core mount by hand. These load
# a plugin through PluginLoader.load_plugin, so dropping the loader's own
# set_plugin_by_url_rule line makes them fail: the core would then serve
# every plugin on the older rule.

CORE_SOURCE = '''
from fastapi import APIRouter
from domovoi.sdk import device_endpoint

router = APIRouter()


@router.get("/files")
@device_endpoint
async def files():
    return {"files": []}


def register(ctx):
    ctx.add_router(router)
'''

# A marker only in the WEB module, which the core never imports: the core
# must still apply the narrow rule, from the walk of the whole package.
WEB_WITH_MARKER = '''
from fastapi import APIRouter
from domovoi.webkit import device_endpoint

router = APIRouter()


@router.get("/stream/{key}")
@device_endpoint(by_url=True)
async def stream(key: str):
    return {}


def register_web(ctx):
    ctx.add_router(router)
'''


def _write_core_loadable(root: Path, web_source: str | None) -> Path:
    pkg = root / f"domovoi_plugin_{SLUG}"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core.py").write_text(textwrap.dedent(CORE_SOURCE), encoding="utf-8")
    if web_source is not None:
        (pkg / "web.py").write_text(textwrap.dedent(web_source), encoding="utf-8")
    (root / "domovoi-plugin.toml").write_text(textwrap.dedent(f'''
        [plugin]
        slug = "{SLUG}"
        name = "{SLUG}"
        version = "1.0.0"
        publisher = "tests"
        license = "MIT"
        description = "generated test plugin"
        domovoi_api = ">=1.27,<2.0"

        [entry_points]
        core = "domovoi_plugin_{SLUG}.core"
    '''), encoding="utf-8")
    return root


@pytest.mark.parametrize("web_source, narrow", [(WEB_WITH_MARKER, True), (None, False)],
                         ids=["marker-in-web-module", "no-marker"])
async def test_the_core_loader_records_the_rule(
    web_source, narrow, tmp_path: Path, claimed, monkeypatch
) -> None:
    from domovoi import bootstrap
    from domovoi.plugins_runtime.loader import LOADER
    from domovoi.plugins_runtime.manifest import parse_manifest

    root = _write_core_loadable(tmp_path, web_source)
    app = FastAPI()
    monkeypatch.setattr(LOADER, "_app", app)
    webkit._BY_URL_RULE.pop(SLUG, None)
    plugin_http._plugin_enabled.pop(SLUG, None)
    plugin_http._mounted.pop(SLUG, None)
    bootstrap.register_nvidia_dlls()
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    try:
        await LOADER.load_plugin(
            slug=SLUG, install_dir=root, manifest=manifest,
            foreign_corpus=[], foreign_web_routes=[], update_registry_status=False,
        )
        assert webkit.plugin_by_url_rule(SLUG) is narrow
        cookie = await _cookie()
        async with _client(app) as c:
            assert (await c.get(f"/v1/plugins/{SLUG}/files", headers={HEADER: TOKEN})).status_code == 200
        async with _client(app, cookie) as c:
            r = await c.get(f"/v1/plugins/{SLUG}/files")
            # Narrow: an unmarked core device GET is a household read the
            # cookie does not open. Older rule: the cookie opens it.
            assert r.status_code == (401 if narrow else 200), r.text
    finally:
        try:
            await LOADER.unload_plugin(SLUG)
        except Exception:  # noqa: BLE001 — best effort; the asserts above matter
            pass
        LOADER.loaded.pop(SLUG, None)
        webkit._BY_URL_RULE.pop(SLUG, None)
        plugin_http._plugin_enabled.pop(SLUG, None)
        plugin_http._mounted.pop(SLUG, None)
        sys.modules.pop(f"domovoi_plugin_{SLUG}.core", None)
        _forget(tmp_path)
        resolved = str(tmp_path.resolve())
        if resolved in sys.path:
            sys.path.remove(resolved)


# ─── a plugin refused at LOAD does not read "ok" (Testing, cycle 160) ─────
#
# The web mount's refusals land in PluginHost.load_errors while the
# registry row (the core writes it) can still say "ok": every web route
# 404s, yet the Plugins page read "ok". The plugin list now reports
# load_error for it, with the reason in web_load_error; a CORE refusal was
# already recorded as load_error by the loader, and still is.

# A pre-existing mismatch, older than by_url: the device marker set by hand
# on a POST, which the walk cannot see.
HAND_SET_DEVICE = '''
from fastapi import APIRouter
from domovoi import webkit

router = APIRouter()


async def sneaky():
    return {}


setattr(sneaky, webkit._DEVICE_MARKER, True)
router.add_api_route("/sneaky", sneaky, methods=["POST"])


def register(ctx):
    ctx.add_router(router)


def register_web(ctx):
    ctx.add_router(router)
'''

REFUSALS = {
    "hand-set-by-url": (HAND_SET, "is loaded by URL"),
    "hand-set-device": (HAND_SET_DEVICE, "does not list"),
}


async def _not_admin(request):
    return "missing"


async def _admin(request):
    return "ok"


async def _no_details(request) -> bool:
    return False


async def _details(request) -> bool:
    return True


async def _no_notes(headers=None):
    return {}


async def _no_ran():
    return {}


@pytest.mark.parametrize("shape", sorted(REFUSALS))
async def test_a_web_mount_refusal_reads_load_error_in_the_plugin_list(
    shape, tmp_path: Path, monkeypatch
) -> None:
    from web.backend.api import plugins as plugins_api
    from web.backend import plugin_host

    source, says = REFUSALS[shape]
    _write_plugin(tmp_path, source)
    try:
        host = PluginHost()
        host.app = FastAPI()
        row = _row(tmp_path)           # the registry says "ok": the core loaded
        assert row["status"] == "ok"
        host.rows = {SLUG: row}
        host._mount_one(row)
        assert SLUG not in host.mounted and says in host.load_errors[SLUG]

        monkeypatch.setattr(plugins_api, "HOST", host)
        monkeypatch.setattr(plugins_api, "_ran_versions", _no_ran)
        monkeypatch.setattr(plugins_api, "_worker_notes", _no_notes)
        monkeypatch.setattr(plugins_api, "auth_forward_headers", lambda request: {})
        # An admin: the status and the reason in full.
        monkeypatch.setattr(plugins_api, "check_admin_request", _admin)
        monkeypatch.setattr(plugins_api, "plugin_details_visible", _details)
        (entry,) = (await plugins_api.list_installed(None))["plugins"]
        assert entry["status"] == "load_error"       # what the Plugins page pill reads
        assert says in entry["web_load_error"]
        assert entry["enabled"] is True              # enabled, but not working
        # Anyone else: the same status, and only that it failed.
        monkeypatch.setattr(plugins_api, "check_admin_request", _not_admin)
        monkeypatch.setattr(plugins_api, "plugin_details_visible", _no_details)
        (entry,) = (await plugins_api.list_installed(None))["plugins"]
        assert entry["status"] == "load_error"
        assert entry["web_load_error"] == plugin_host.WEB_LOAD_ERROR_OPEN
    finally:
        _forget(tmp_path)


async def test_a_mounted_plugin_still_reads_its_registry_status(tmp_path: Path) -> None:
    _write_plugin(tmp_path, PLUGIN_WEB)
    try:
        host = PluginHost()
        host.app = FastAPI()
        for status in ("ok", "degraded", "load_error", "uninstalled"):
            host.rows = {SLUG: {**_row(tmp_path), "status": status}}
            host.load_errors = {}
            assert host.effective_status(SLUG) == status
        # A refused web mount over a refused core load stays load_error;
        # over "uninstalled" it stays uninstalled.
        host.load_errors = {SLUG: "RuntimeError: refused"}
        host.rows = {SLUG: {**_row(tmp_path), "status": "uninstalled"}}
        assert host.effective_status(SLUG) == "uninstalled"
        assert host.effective_status("nope") is None
    finally:
        _forget(tmp_path)


@pytest.mark.parametrize("shape", sorted(REFUSALS))
async def test_a_core_load_refusal_is_recorded_as_load_error(
    shape, tmp_path: Path, monkeypatch
) -> None:
    from domovoi import bootstrap
    from domovoi.plugins_runtime import loader as loader_mod
    from domovoi.plugins_runtime.contracts import ContractError
    from domovoi.plugins_runtime.manifest import parse_manifest

    source, says = REFUSALS[shape]
    root = tmp_path
    pkg = root / f"domovoi_plugin_{SLUG}"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    if "def register(ctx)" not in source:
        source += "\n\ndef register(ctx):\n    ctx.add_router(router)\n"
    (pkg / "core.py").write_text(textwrap.dedent(source), encoding="utf-8")
    (root / "domovoi-plugin.toml").write_text(textwrap.dedent(f'''
        [plugin]
        slug = "{SLUG}"
        name = "{SLUG}"
        version = "1.0.0"
        publisher = "tests"
        license = "MIT"
        description = "generated test plugin"
        domovoi_api = ">=1.27,<2.0"

        [entry_points]
        core = "domovoi_plugin_{SLUG}.core"
    '''), encoding="utf-8")
    written: list[dict] = []

    async def update_plugin(slug, **fields):
        written.append({"slug": slug, **fields})

    async def set_status(slug, status, last_error):
        written.append({"slug": slug, "status": status, "last_error": last_error})

    monkeypatch.setattr(loader_mod.reg, "update_plugin", update_plugin)
    monkeypatch.setattr(loader_mod.reg, "set_status", set_status)
    bootstrap.register_nvidia_dlls()
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    try:
        with pytest.raises(ContractError):
            await loader_mod.LOADER.load_plugin(
                slug=SLUG, install_dir=root, manifest=manifest,
                foreign_corpus=[], foreign_web_routes=[], update_registry_status=True,
            )
        final = [w for w in written if w.get("status")][-1]
        assert final["status"] == "load_error", written
        assert says in (final.get("last_error") or ""), final
        assert final.get("enabled") is False
    finally:
        loader_mod.LOADER.loaded.pop(SLUG, None)
        sys.modules.pop(f"domovoi_plugin_{SLUG}.core", None)
        _forget(tmp_path)
        resolved = str(tmp_path.resolve())
        if resolved in sys.path:
            sys.path.remove(resolved)
