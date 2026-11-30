"""Tests for the web dashboard's plugin hosting (design §5) and the
new generic web surfaces (§4.8 readout, §8 capabilities).

Covers:

* the ``sys.meta_path`` import guard — ``domovoi.*`` refuses to load in
  the web process except ``domovoi.webkit`` (§5.1, the testable claim);
* registry-driven mounting: a fake plugin row + on-disk web module gets
  its router mounted at ``/api/plugins/<slug>``, static assets served
  with containment, and everything 404s again once disabled;
* ``GET /api/plugins/manifest`` — the §5.2 frontend payload (scripts,
  pages, player sources, realtime channels, core_nav);
* ``GET /api/capabilities`` — §8: plugin android capabilities + merged
  handler display, served without the core process;
* ``GET /api/acquisitions`` — the generic queue readout, honest about
  core availability.

Lives under ``domovoi/tests`` for the test-DB conftest safety net (the
web backend has no test dir of its own — same as test_realtime_listen).
"""

from __future__ import annotations

import importlib
import textwrap

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi.tests.conftest import requires_db
from web.backend import plugin_host
from web.backend.main import app as web_app
from web.backend.plugin_host import HOST, install_import_guard, remove_import_guard


def _web() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=web_app), base_url="http://test")


# ─── Import guard (§5.1) ───────────────────────────────────────────────────


def test_import_guard_blocks_core_modules_but_allows_webkit():
    install_import_guard()
    try:
        # webkit (and its preloaded allies) import fine.
        assert importlib.import_module("domovoi.webkit") is not None
        # A not-yet-imported core module is refused with the guard's
        # message — however the import is spelled.
        with pytest.raises(ImportError, match="web dashboard process"):
            importlib.import_module("domovoi.zz_guard_probe_never_exists")
    finally:
        remove_import_guard()
    # With the guard removed, the same import fails with a NORMAL
    # ModuleNotFoundError (proving the guard was what refused it).
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("domovoi.zz_guard_probe_never_exists")


def test_import_guard_preloads_lazily_imported_request_modules():
    """Request handlers import some core modules lazily, inside the
    function body (audiobooks reindex, podcast poll, satellites tz). With
    the guard installed those imports only resolve if the module is
    already in ``sys.modules`` — otherwise every call 500s (web F-001).
    Assert the exact spellings the handlers use import cleanly under the
    guard."""
    install_import_guard()
    try:
        for mod in (
            "domovoi.workers.audiobook_indexer",
            "domovoi.workers.library_indexer",
            "domovoi.workers.podcast_feed_poller",
            "domovoi.host_time",
            # Satellite-media prepare: the WEB process bakes this server's
            # Ed25519 fingerprint into the image (SAT-1), so it signs, so it
            # needs the identity module — and on an install without
            # ``cryptography`` the vendored signer it falls back to.
            #
            # This one is worth reading twice, because no scan below caught
            # it. The web imports ``domovoi.satellite_media.builder`` at
            # MODULE scope and the builder imports ``server_identity`` at
            # module scope, so both are in ``sys.modules`` before the guard
            # goes on and look fine. ``server_identity`` then imports the
            # signer as ``from domovoi import _ed25519`` — lazily, inside
            # its signing functions, and spelled as a submodule import of
            # the ``domovoi`` package rather than as ``domovoi._ed25519``.
            # Nothing under ``web/backend`` ever names it, so the
            # source-derived scan that follows could not see it either. The
            # refusal reached the owner as a failed Prepare job.
            "domovoi.server_identity",
            "domovoi.crypto_backend",
            "domovoi._ed25519",
        ):
            assert importlib.import_module(mod) is not None, mod
    finally:
        remove_import_guard()


def test_every_lazy_core_import_in_the_web_backend_survives_the_guard():
    """The same claim, derived from the source instead of a hand list.

    The list above is maintained by hand, which is how F-A017 got out:
    the music upload's post-write index was added as a lazy
    ``from domovoi.workers.library_indexer import …`` inside the handler,
    nobody added it to ``_WEB_BACKEND_CORE_IMPORTS``, the handler caught
    its own ImportError — and every upload quietly indexed nothing while
    answering 200. Unit tests never see it, because pytest does not
    install the guard.

    So: parse every module under ``web/backend``, collect each
    ``domovoi.*`` import written INSIDE a function body, and require it
    to resolve with the guard installed. A new lazy import that nobody
    allowlisted fails here instead of in production. (In THIS process a
    module some other test already imported resolves from sys.modules
    whatever the list says; the fresh-process test below closes that.)
    """
    lazy = _lazy_core_imports()

    assert "domovoi.workers.library_indexer" in lazy, (
        "this test has stopped seeing the upload's post-write index — "
        "if the import moved, point the scan at where it lives now"
    )

    install_import_guard()
    try:
        refused = {}
        for mod, where in sorted(lazy.items()):
            try:
                importlib.import_module(mod)
            except ImportError as e:
                refused[mod] = f"{sorted(where)}: {e}"
    finally:
        remove_import_guard()
    assert not refused, (
        "lazy core imports the web process cannot actually perform — add "
        "each to plugin_host._WEB_BACKEND_CORE_IMPORTS: " + repr(refused)
    )


def _lazy_core_imports() -> dict[str, set[str]]:
    """Every ``domovoi.*`` module imported inside a function body under
    ``web/backend``, with the files that do it."""
    import ast
    from pathlib import Path

    backend = Path(__file__).resolve().parents[2] / "web" / "backend"
    assert backend.is_dir(), backend

    lazy: dict[str, set[str]] = {}
    for path in sorted(backend.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for inner in ast.walk(node):
                names: list[str] = []
                if (isinstance(inner, ast.ImportFrom) and inner.level == 0
                        and inner.module == "domovoi"):
                    # ``from domovoi import lan_address`` imports the
                    # submodule domovoi.lan_address — same guard, same
                    # need to be preloaded. Plain attributes are skipped.
                    pkg = backend.parents[1] / "domovoi"
                    names = [f"domovoi.{a.name}" for a in inner.names
                             if (pkg / f"{a.name}.py").is_file()
                             or (pkg / a.name / "__init__.py").is_file()]
                elif isinstance(inner, ast.ImportFrom) and inner.level == 0 and inner.module:
                    names = [inner.module]
                elif isinstance(inner, ast.Import):
                    names = [a.name for a in inner.names]
                for name in names:
                    # "domovoi" itself is never refused, only its children.
                    if name.split(".")[0] == "domovoi" and name != "domovoi":
                        lazy.setdefault(name, set()).add(path.name)
    return lazy


def test_every_lazy_core_import_survives_the_guard_in_a_fresh_web_process():
    """The test above, in a process holding only what the web dashboard
    holds. In the suite's own process ``domovoi.main`` (and everything it
    pulls in) is already in sys.modules, and a cached module never meets
    the guard, so a lazy import nobody allowlisted can pass there and
    still 500 in production. That is how ``GET /api/plugins`` failed for
    every caller once the plugins list began reading each manifest's
    declared containers through ``domovoi.container_guard.expected``
    (found 2026-10-11 by loading the merged dashboard)."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    mods = sorted(_lazy_core_imports())
    script = (
        "import importlib, json, sys\n"
        "import web.backend.main\n"
        "from web.backend.plugin_host import install_import_guard\n"
        "assert 'domovoi.main' not in sys.modules, 'the web process now imports the core app'\n"
        "install_import_guard()\n"
        "refused = {}\n"
        "for m in json.loads(sys.argv[1]):\n"
        "    try:\n"
        "        importlib.import_module(m)\n"
        "    except ImportError as e:\n"
        "        refused[m] = str(e)\n"
        "print('REFUSED=' + json.dumps(refused))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script, json.dumps(mods)],
        cwd=repo, capture_output=True, text=True, timeout=300,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("REFUSED=")]
    assert proc.returncode == 0 and lines, proc.stdout[-2000:] + proc.stderr[-4000:]
    refused = json.loads(lines[-1][len("REFUSED="):])
    assert not refused, (
        "lazy core imports the web process cannot actually perform — add "
        "each to plugin_host._WEB_BACKEND_CORE_IMPORTS: " + repr(refused)
    )


# ─── Typed chat's planning under the guard (2026-11-29) ───────────────────
#
# The owner's dashboard chat showed "500 Internal Server Error" for "In the
# office, tell Alex dinner is ready": typed chat plans every message on the
# core's fast paths IN THE WEB PROCESS (router.plan_route), and music's
# bare-group pattern imports domovoi.music_groups lazily on every message
# that reaches its band, which the guard refused (Recent problems: "ImportError:
# 'domovoi.music_groups' is not importable in the web dashboard process").
# The scan above only reads web/backend; these run the core's own code the
# way the web runs it, in a fresh process with the guard on.

#: Said to the chat in the bug report, and what reaches the room bands.
_CHAT_SAYINGS = [
    "Hey! Can you announce something for me?",
    "In the office, tell Alex dinner is ready",
    "tell Alex in the office dinner is ready",
    "hello there",
    "write me a poem about cats",
    "read me the lease",
]


def _guarded_web_process(script: str, *args: str) -> dict:
    """``script`` run in a fresh process holding what the web dashboard
    holds, the guard installed; what it printed as ``OUT=<json>``."""
    import json
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    head = (
        "import json, sys\n"
        "import web.backend.main as web_main\n"
        "from web.backend.plugin_host import install_import_guard\n"
        "assert 'domovoi.main' not in sys.modules, 'the web process now imports the core app'\n"
        "install_import_guard()\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", head + textwrap.dedent(script), *args],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", timeout=300,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("OUT=")]
    assert proc.returncode == 0 and lines, proc.stdout[-2000:] + proc.stderr[-4000:]
    assert "is not importable in the web dashboard process" not in proc.stderr, proc.stderr[-4000:]
    # The chat send survives a failed planning (a plain answer, never a
    # 500), and logs it: nothing here may have needed that.
    assert "planning a house command failed" not in proc.stderr, proc.stderr[-4000:]
    return json.loads(lines[-1][len("OUT="):])


def test_typed_chat_plans_every_corpus_message_under_the_guard():
    """Every utterance of the routing and capability corpora, and the
    bug's own, planned as the web's typed send plans it (plan_route,
    hands_to_router, goes_to_the_tool_model, the chat's house-facts
    step): nothing raises, so nothing is refused."""
    import json
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    said = set(_CHAT_SAYINGS)
    for name in ("routing_corpus.json", "capability_corpus.json"):
        data = json.loads((repo / "scripts" / name).read_text(encoding="utf-8"))
        cases = data.get("cases") if isinstance(data, dict) else data
        said |= {c["utterance"] for c in cases or [] if isinstance(c, dict) and isinstance(c.get("utterance"), str)}
    assert len(said) > 300, "the corpora moved: point this at them"
    out = _guarded_web_process(
        """
        from domovoi import house_facts, router, typed_chat
        failed = {}
        for s in json.loads(sys.argv[1]):
            try:
                plan = router.plan_route(s)
                typed_chat.hands_to_router(plan, s)
                router.goes_to_the_tool_model(s)
                house_facts.chat_capability(router.normalize_transcript(s))
            except Exception as e:
                failed[s] = f"{type(e).__name__}: {e}"
        print("OUT=" + json.dumps(failed))
        """,
        json.dumps(sorted(said)),
    )
    assert out == {}, out


@requires_db
def test_the_bugs_typed_sends_under_the_guard_are_never_a_500():
    """The bug report's messages, sent through the web's real chat route in
    a fresh web process with the guard on: answered (200, a ``done`` or a
    plain error event), never "500 Internal Server Error". The core isn't
    running (the hop's fixed line) and the chat model is a stub."""
    import json

    out = _guarded_web_process(
        """
        import asyncio
        from httpx import ASGITransport, AsyncClient
        from sqlalchemy import text
        import web.backend.api.chat as chat_api
        from domovoi.db.session import session_scope

        async def _stream(messages, model, **kw):
            yield "From the model."

        async def _tags(*a, **kw):
            return []

        chat_api.get_cached_snapshot = lambda: {"active_rooms": []}
        chat_api.ollama_client.chat_stream = _stream
        chat_api.ollama_client.tags_or_none = _tags
        chat_api.schedule_title_job = lambda *a, **k: None

        async def main():
            async with session_scope() as s:
                tid = (await s.execute(text(
                    "INSERT INTO chat_threads (title, shared) VALUES (NULL, true) RETURNING id"))).scalar_one()
                await s.commit()
            got = {}
            try:
                async with AsyncClient(transport=ASGITransport(app=web_main.app), base_url="http://test",
                                       headers={"X-Requested-With": "domovoi-tests"}) as c:
                    for said in json.loads(sys.argv[1]):
                        r = await c.post(f"/api/chat/threads/{tid}/messages", json={"content": said})
                        got[said] = [r.status_code, r.text]
            finally:
                async with session_scope() as s:
                    await s.execute(text("DELETE FROM chat_threads WHERE id = :t"), {"t": tid})
                    await s.commit()
            return got

        print("OUT=" + json.dumps(asyncio.run(main())))
        """,
        json.dumps(_CHAT_SAYINGS),
    )
    assert set(out) == set(_CHAT_SAYINGS)
    for said, (status, body) in out.items():
        assert status == 200, (said, status, body[-500:])
        assert "Internal Server Error" not in body, (said, body[-500:])
        assert "event: done" in body or "event: error" in body, (said, body[-500:])


def test_the_outbound_allowlist_is_readable_under_the_guard(monkeypatch):
    """``net_safety`` reads ``OUTBOUND_ALLOW_HOSTS`` through a lazy
    ``from domovoi.config import settings`` — inside the function, which
    is the web F-001 shape. ``domovoi.config`` is preloaded, so it
    resolves from ``sys.modules``; if that ever stops being true the
    check must still ANSWER (safely), not raise, because it runs on every
    outbound URL the dashboard is handed."""
    from domovoi import net_safety
    from domovoi.config import settings

    install_import_guard()
    try:
        monkeypatch.setattr(settings, "outbound_allow_hosts", "127.0.0.1:6391")
        assert net_safety.configured_allow_hosts() == "127.0.0.1:6391"
        assert net_safety.check_outbound_url("http://127.0.0.1:6391/feed.xml") is None
        assert net_safety.check_outbound_url("http://127.0.0.1:6370/v1/admin") is not None
    finally:
        remove_import_guard()


# ─── Fake plugin fixture ───────────────────────────────────────────────────

_SLUG = "wdemo"

_MANIFEST_JSONB = {
    "plugin": {
        "slug": _SLUG, "name": "Web Demo", "version": "1.0.0",
        "publisher": "Coders Farm", "license": "MIT",
        "description": "test fixture plugin", "domovoi_api": ">=1.0,<2.0",
    },
    "entry_points": {"core": f"domovoi_plugin_{_SLUG}.core",
                     "web": f"domovoi_plugin_{_SLUG}.web"},
    "permissions": {"network": True, "warnings": ["does demo things"]},
    "handlers": [{"name": _SLUG, "band": 400, "label": "Web Demo",
                  "tone": "media"}],
    "web": {
        "scripts": ["web/static/wdemo.jsx"],
        "pages": [{"route": "wdemo", "page": "WdemoPage",
                   "nav_label": "Wdemo", "nav_order": 55}],
        "player_sources": [{"kind": "wdemo",
                            "stream_url_template": "/api/plugins/wdemo/items/{id}/stream"}],
    },
    "realtime": [{"notify_channel": f"plugin_{_SLUG}_items_changed",
                  "realtime_channel": "wdemo.items",
                  "snapshot": "snapshot_items"}],
    "android": {"capabilities": ["wdemo_items"]},
}


@pytest_asyncio.fixture
async def fake_plugin(tmp_path):
    """On-disk plugin web module + registry row; cleaned up after."""
    pkg = tmp_path / f"domovoi_plugin_{_SLUG}"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "web.py").write_text(textwrap.dedent(
        """
        from fastapi import APIRouter

        router = APIRouter()

        @router.get("/hello")
        async def hello():
            return {"hello": "from wdemo"}

        async def snapshot_items(session):
            return {"items": []}

        SNAPSHOTS = {"snapshot_items": snapshot_items}

        def register_web(ctx):
            ctx.add_router(router)
        """
    ), encoding="utf-8")
    static = tmp_path / "web" / "static"
    static.mkdir(parents=True)
    (static / "wdemo.jsx").write_text(
        "window.DomovoiPlugins = window.DomovoiPlugins || {};",
        encoding="utf-8",
    )
    (static / "secret.txt").write_text("asset", encoding="utf-8")

    import json

    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(text("DELETE FROM plugins WHERE slug = :slug"), {"slug": _SLUG})
        await s.execute(
            text(
                "INSERT INTO plugins (slug, name, version, publisher, license, "
                "domovoi_api, enabled, bundled, install_source, install_dir, "
                "manifest, status) VALUES (:slug, 'Web Demo', '1.0.0', "
                "'Coders Farm', 'MIT', '>=1.0,<2.0', TRUE, FALSE, 'zip', "
                ":install_dir, CAST(:manifest AS JSONB), 'ok')"
            ),
            {"slug": _SLUG, "install_dir": str(tmp_path),
             "manifest": json.dumps(_MANIFEST_JSONB)},
        )
    # HOST outlives the test: a row this fixture deleted after an earlier
    # test and inserts again here is a fresh install for this test, not a
    # reinstall over the web module that test imported.
    HOST._gone.discard(_SLUG)
    HOST.reinstalled.discard(_SLUG)
    try:
        await HOST.resync(web_app)
        yield tmp_path
    finally:
        async with session_scope() as s:
            await s.execute(
                text("DELETE FROM plugins WHERE slug = :slug"), {"slug": _SLUG}
            )
        await HOST.resync(web_app)


# ─── Mounting + manifest (§5.1/§5.2) ───────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_plugin_router_mounts_and_manifest_serves(fake_plugin) -> None:
    async with _web() as client:
        # Router mounted at /api/plugins/<slug>.
        r = await client.get(f"/api/plugins/{_SLUG}/hello")
        assert r.status_code == 200, r.text
        assert r.json() == {"hello": "from wdemo"}

        # Frontend manifest (§5.2) — open, data-driven.
        r = await client.get("/api/plugins/manifest")
        assert r.status_code == 200
        m = r.json()
        assert m["core_nav"]["music"] == 10
        entry = next(p for p in m["plugins"] if p["slug"] == _SLUG)
        assert entry["scripts"] == [f"/plugins/{_SLUG}/static/wdemo.jsx"]
        assert entry["pages"][0]["route"] == "wdemo"
        assert entry["pages"][0]["page"] == "WdemoPage"
        assert entry["player_sources"][0]["kind"] == "wdemo"
        assert entry["realtime_channels"] == ["wdemo.items"]

        # Static serving with containment.
        r = await client.get(f"/plugins/{_SLUG}/static/wdemo.jsx")
        assert r.status_code == 200
        assert "DomovoiPlugins" in r.text
        r = await client.get(f"/plugins/{_SLUG}/static/../../outside.txt")
        assert r.status_code in (400, 404)

        # Installed list carries permissions + declared pages.
        r = await client.get("/api/plugins")
        assert r.status_code == 200
        row = next(p for p in r.json()["plugins"] if p["slug"] == _SLUG)
        assert row["permissions"]["network"] is True
        assert row["pages"][0]["route"] == "wdemo"

    # Snapshot helper registered into the poll loop (§5.3).
    from web.backend.realtime import StatePollLoop, notify_channel_map

    assert "wdemo.items" in StatePollLoop._CHANNEL_HELPERS
    assert notify_channel_map()[f"plugin_{_SLUG}_items_changed"] == "wdemo.items"


@requires_db
@pytest.mark.asyncio
async def test_disabled_plugin_gates_router_and_drops_manifest(fake_plugin) -> None:
    from domovoi.db.session import session_scope

    async with session_scope() as s:
        await s.execute(
            text("UPDATE plugins SET enabled = FALSE WHERE slug = :slug"),
            {"slug": _SLUG},
        )
    await HOST.resync(web_app)

    async with _web() as client:
        r = await client.get(f"/api/plugins/{_SLUG}/hello")
        assert r.status_code == 404
        r = await client.get(f"/plugins/{_SLUG}/static/wdemo.jsx")
        assert r.status_code == 404
        r = await client.get("/api/plugins/manifest")
        assert all(p["slug"] != _SLUG for p in r.json()["plugins"])

    from web.backend.realtime import StatePollLoop, notify_channel_map

    assert "wdemo.items" not in StatePollLoop._CHANNEL_HELPERS
    assert f"plugin_{_SLUG}_items_changed" not in notify_channel_map()


# ─── /api/capabilities (§8) ────────────────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_capabilities_manifest_serves_without_core(fake_plugin, monkeypatch) -> None:
    # Point the core URL at a dead port — §8 requires the endpoint to
    # work with the core down (registry JSONB + static display table).
    monkeypatch.setenv("DOMOVOI_URL", "http://127.0.0.1:9")
    async with _web() as client:
        r = await client.get("/api/capabilities")
        assert r.status_code == 200
        body = r.json()
        plug = next(p for p in body["plugins"] if p["slug"] == _SLUG)
        assert plug["android_capabilities"] == ["wdemo_items"]
        display = {h["name"]: h for h in body["handler_display"]}
        assert display["music"]["tone"] == "media"       # core static table
        assert display[_SLUG]["label"] == "Web Demo"     # plugin manifest
        assert body["features"].keys() == {"chat", "office", "ai"}

        # /manual degrades to the static table when core is down and no
        # cache exists (stale flag set).
        monkeypatch.setenv(
            "DOMOVOI_HOME", str(fake_plugin / "nocache")
        )
        r = await client.get("/api/capabilities/manual")
        assert r.status_code == 200
        assert r.json()["stale"] is True
        assert any(h["name"] == "music" for h in r.json()["handlers"])


# ─── /api/acquisitions (§4.8 readout) ──────────────────────────────────────


@requires_db
@pytest.mark.asyncio
async def test_acquisitions_readout_lists_rows(monkeypatch) -> None:
    from domovoi.db.session import session_scope

    monkeypatch.setenv("DOMOVOI_URL", "http://127.0.0.1:9")
    async with session_scope() as s:
        await s.execute(
            text(
                "INSERT INTO media_acquisitions (kind, text, requested_by) "
                "VALUES ('query', 'test artist test title', 'web')"
            )
        )
    async with _web() as client:
        r = await client.get("/api/acquisitions")
        assert r.status_code == 200
        body = r.json()
        assert any(
            a["text"] == "test artist test title" for a in body["acquisitions"]
        )
        # Core down ⇒ availability is honestly unknown, not fabricated.
        assert body["core_reachable"] is False
        assert body["can_fulfill_query"] is None

        r = await client.get("/api/acquisitions?status=bogus")
        assert r.status_code == 400


# ─── Plugin realtime_channel must not clobber a CORE channel (§5.3) ─────────


@requires_db
@pytest.mark.asyncio
async def test_plugin_realtime_channel_cannot_displace_core_helper(tmp_path) -> None:
    """A plugin declaring ``realtime_channel="news"`` (a core channel) must
    be REFUSED at mount — the core ``news`` snapshot helper stays intact and
    the plugin's helper is never wired under that key. Without the guard the
    plugin would overwrite the core helper (and pop it on disable)."""
    import json

    from domovoi.db.session import session_scope
    from web.backend.realtime import (
        CORE_REALTIME_CHANNELS,
        StatePollLoop,
        _snapshot_news,
    )

    assert "news" in CORE_REALTIME_CHANNELS
    core_helper = StatePollLoop._CHANNEL_HELPERS["news"]
    assert core_helper is _snapshot_news

    slug = "newsclash"
    pkg = tmp_path / f"domovoi_plugin_{slug}"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "web.py").write_text(
        textwrap.dedent(
            """
            from fastapi import APIRouter

            router = APIRouter()

            async def plugin_news_snapshot(session):
                return {"plugin": "clobbered core"}

            SNAPSHOTS = {"plugin_news_snapshot": plugin_news_snapshot}

            def register_web(ctx):
                ctx.add_router(router)
            """
        ),
        encoding="utf-8",
    )

    manifest = {
        "plugin": {
            "slug": slug, "name": "News Clash", "version": "1.0.0",
            "publisher": "Coders Farm", "license": "MIT",
            "description": "collides with core news", "domovoi_api": ">=1.0,<2.0",
        },
        "entry_points": {"core": f"domovoi_plugin_{slug}.core",
                         "web": f"domovoi_plugin_{slug}.web"},
        "handlers": [{"name": slug, "band": 400, "label": "News Clash",
                      "tone": "info"}],
        # The offending declaration: a core channel name.
        "realtime": [{"notify_channel": f"plugin_{slug}_news_changed",
                      "realtime_channel": "news",
                      "snapshot": "plugin_news_snapshot"}],
    }

    async with session_scope() as s:
        await s.execute(text("DELETE FROM plugins WHERE slug = :slug"), {"slug": slug})
        await s.execute(
            text(
                "INSERT INTO plugins (slug, name, version, publisher, license, "
                "domovoi_api, enabled, bundled, install_source, install_dir, "
                "manifest, status) VALUES (:slug, 'News Clash', '1.0.0', "
                "'Coders Farm', 'MIT', '>=1.0,<2.0', TRUE, FALSE, 'zip', "
                ":install_dir, CAST(:manifest AS JSONB), 'ok')"
            ),
            {"slug": slug, "install_dir": str(tmp_path),
             "manifest": json.dumps(manifest)},
        )
    try:
        await HOST.resync(web_app)
        # The core helper is UNTOUCHED — not overwritten by the plugin's.
        assert StatePollLoop._CHANNEL_HELPERS["news"] is core_helper
        assert StatePollLoop._CHANNEL_HELPERS["news"] is _snapshot_news
        # The plugin never got a "news" helper wired for it.
        assert "news" not in HOST.snapshots
    finally:
        async with session_scope() as s:
            await s.execute(
                text("DELETE FROM plugins WHERE slug = :slug"), {"slug": slug}
            )
        await HOST.resync(web_app)
        # Core helper survives the plugin's teardown resync too.
        assert StatePollLoop._CHANNEL_HELPERS["news"] is _snapshot_news


# ─── An upgraded plugin's web module needs a restart (§3.4 corollary) ─────


@requires_db
@pytest.mark.asyncio
async def test_a_row_that_moves_past_the_mounted_version_asks_for_a_restart(
    fake_plugin, monkeypatch,
) -> None:
    """This process imported the plugin's web module at one version; the
    registry row moving on (an upgrade, a dev re-register) cannot re-import
    it. /api/config/version must say so next to the core's own answer, so
    the dashboard offers the restart instead of claiming the upgrade is
    live."""
    from domovoi.db.session import session_scope
    from web.backend.api import config as config_api

    mounted = HOST.mounted_versions[_SLUG]
    assert mounted == "1.0.0"
    assert all(s["slug"] != _SLUG for s in HOST.stale_mounts())

    async with session_scope() as s:
        await s.execute(
            text("UPDATE plugins SET version = '1.1.0' WHERE slug = :slug"),
            {"slug": _SLUG},
        )
    await HOST.resync(web_app)

    assert [s for s in HOST.stale_mounts() if s["slug"] == _SLUG] == [
        {"slug": _SLUG, "from_version": "1.0.0", "to_version": "1.1.0", "where": ["web"]}
    ]

    async def core_version(path, timeout=10.0, headers=None):
        assert path == "/v1/admin/version"
        return 200, {"running_sha": "abc1234", "checkout_sha": "abc1234",
                     "restart_required": False, "code_restart_required": False,
                     "plugins_pending_restart": []}

    monkeypatch.setattr(config_api, "get_admin", core_version)
    async with _web() as client:
        r = await client.get("/api/config/version")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["restart_required"] is True
    assert body["code_restart_required"] is False
    assert {"slug": _SLUG, "from_version": "1.0.0", "to_version": "1.1.0",
            "where": ["web"]} in body["plugins_pending_restart"]


@requires_db
@pytest.mark.asyncio
async def test_a_plugin_installed_again_asks_for_a_restart_at_any_version(
    fake_plugin, monkeypatch,
) -> None:
    """Uninstalled, then installed again while this process still runs the
    web module it imported the first time (it can't import it again): the
    same version number is no proof the code is the same, so the plugin
    waits for the restart here too, beside the core's own marker (rc2
    smoke, part C), and the Plugins page lists it as waiting."""
    import json

    from domovoi.db.session import session_scope
    from web.backend.api import config as config_api

    assert HOST.mounted_versions[_SLUG] == "1.0.0"
    async with session_scope() as s:
        row = (await s.execute(text("SELECT * FROM plugins WHERE slug = :slug"),
                               {"slug": _SLUG})).mappings().one()
        await s.execute(text("DELETE FROM plugins WHERE slug = :slug"), {"slug": _SLUG})
    await HOST.resync(web_app)
    assert all(e["slug"] != _SLUG for e in HOST.stale_mounts())    # nothing installed

    async with session_scope() as s:
        await s.execute(
            text(
                "INSERT INTO plugins (slug, name, version, publisher, license, "
                "domovoi_api, enabled, bundled, install_source, install_dir, "
                "manifest, status) VALUES (:slug, 'Web Demo', '1.0.0', "
                "'Coders Farm', 'MIT', '>=1.0,<2.0', TRUE, FALSE, 'zip', "
                ":install_dir, CAST(:manifest AS JSONB), 'ok')"
            ),
            {"slug": _SLUG, "install_dir": row["install_dir"],
             "manifest": json.dumps(row["manifest"]) if not isinstance(row["manifest"], str)
             else row["manifest"]},
        )
    await HOST.resync(web_app)
    assert [e for e in HOST.stale_mounts() if e["slug"] == _SLUG] == [
        {"slug": _SLUG, "from_version": "1.0.0", "to_version": "1.0.0", "where": ["web"]}
    ]

    async def core_version(path, timeout=10.0, headers=None):
        return 200, {"running_sha": "abc1234", "checkout_sha": "abc1234",
                     "restart_required": True, "code_restart_required": False,
                     "plugins_pending_restart": [
                         {"slug": _SLUG, "from_version": "1.0.0", "to_version": "1.0.0",
                          "since": "now", "where": ["core"]}]}

    monkeypatch.setattr(config_api, "get_admin", core_version)
    async with _web() as client:
        body = (await client.get("/api/config/version")).json()
        listed = next(p for p in (await client.get("/api/plugins")).json()["plugins"]
                      if p["slug"] == _SLUG)
    [entry] = [e for e in body["plugins_pending_restart"] if e["slug"] == _SLUG]
    assert entry["where"] == ["core", "web"] and body["restart_required"] is True
    assert (listed["version"], listed["status"], listed["enabled"]) == ("1.0.0", "ok", True)

    # A restart is the only thing that clears it: a later resync doesn't.
    await HOST.resync(web_app)
    assert any(e["slug"] == _SLUG for e in HOST.stale_mounts())


def test_web_pending_restarts_fold_into_the_core_answer() -> None:
    from web.backend.api.config import merge_web_pending_restarts

    core = {"restart_required": False, "plugins_pending_restart": [
        {"slug": "radio", "from_version": "1.1.0", "to_version": "1.2.0",
         "since": "2026-09-28T00:00:00+00:00", "where": ["core"]},
    ]}
    merged = merge_web_pending_restarts(core, [
        {"slug": "radio", "from_version": "1.1.0", "to_version": "1.2.0", "where": ["web"]},
        {"slug": "sleep", "from_version": "0.3.0", "to_version": "0.4.0", "where": ["web"]},
    ])
    assert merged["restart_required"] is True
    assert [(p["slug"], p["where"]) for p in merged["plugins_pending_restart"]] == [
        ("radio", ["core", "web"]), ("sleep", ["web"]),
    ]
    assert core["plugins_pending_restart"][0]["where"] == ["core"]   # not mutated

    # Nothing waiting anywhere: the core's answer passes through, and an
    # older core without the field reads as an empty list.
    quiet = merge_web_pending_restarts({"restart_required": False}, [])
    assert quiet == {"restart_required": False, "plugins_pending_restart": []}


def test_the_mounted_version_is_read_from_the_code_on_disk(tmp_path) -> None:
    """A bundled row can lag the checkout it describes until the core
    refreshes it, so the version this process runs comes from the manifest
    next to the code it imported."""
    (tmp_path / "domovoi-plugin.toml").write_text(
        '[plugin]\nslug = "x"\nversion = "1.2.0"\n', encoding="utf-8"
    )
    assert plugin_host._on_disk_version(tmp_path) == "1.2.0"
    assert plugin_host._on_disk_version(tmp_path / "missing") is None
    (tmp_path / "domovoi-plugin.toml").write_text("[plugin\n", encoding="utf-8")
    assert plugin_host._on_disk_version(tmp_path) is None


# ─── worker notes from the core (review 2026-10-15) ──────────────────────


@pytest.mark.asyncio
async def test_the_plugin_list_carries_the_cores_worker_notes(monkeypatch) -> None:
    """The radio fingerprinter's pause is "shown": the web's plugin list
    merges each plugin's worker notes from the core's GET /v1/plugins (a
    real HTTP server here). A core that doesn't answer, or answers
    rubbish, costs nothing but the notes."""
    import asyncio
    import json
    import time

    from web.backend.api import plugins as plugins_api

    body = json.dumps({"plugins": [
        {"slug": "radio", "worker_notes": [
            {"worker": "track_fingerprinter", "note": "paused for 1 h: 3 tracks in a row failed"},
            {"worker": "quiet", "note": None}, "junk"]},
        {"slug": "sleep", "worker_notes": []},
        {"no": "slug"},
    ]}).encode()

    async def handle(reader, writer):
        await reader.readline()
        while (await reader.readline()) not in (b"\r\n", b"\n", b""):
            pass
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                     + f"content-length: {len(body)}\r\nconnection: close\r\n\r\n".encode() + body)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        monkeypatch.setenv("DOMOVOI_URL", f"http://127.0.0.1:{port}")
        assert await plugins_api._worker_notes() == {"radio": [
            {"worker": "track_fingerprinter", "note": "paused for 1 h: 3 tracks in a row failed"}]}
    finally:
        server.close()

    # A frozen core: accepts, never answers. Bounded, and no notes.
    async def frozen(reader, writer):
        await asyncio.sleep(30)

    server = await asyncio.start_server(frozen, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        monkeypatch.setenv("DOMOVOI_URL", f"http://127.0.0.1:{port}")
        t0 = time.monotonic()
        assert await plugins_api._worker_notes() == {}
        assert time.monotonic() - t0 < plugins_api._NOTES_TIMEOUT_SEC + 1.0
    finally:
        server.close()
    monkeypatch.setenv("DOMOVOI_URL", "http://127.0.0.1:9")    # nothing listens
    assert await plugins_api._worker_notes() == {}


@requires_db
@pytest.mark.asyncio
async def test_the_installed_list_shows_each_plugins_worker_notes(fake_plugin, monkeypatch) -> None:
    """GET /api/plugins puts each plugin's notes on its own row, and an
    empty list on every other (the Plugins page renders them)."""
    from web.backend.api import plugins as plugins_api

    async def notes(headers=None):
        return {_SLUG: [{"worker": "poller", "note": "paused for 1 h"}]}

    monkeypatch.setattr(plugins_api, "_worker_notes", notes)
    async with _web() as client:
        r = await client.get("/api/plugins")
    assert r.status_code == 200
    rows = {p["slug"]: p for p in r.json()["plugins"]}
    assert rows[_SLUG]["worker_notes"] == [{"worker": "poller", "note": "paused for 1 h"}]
    assert all(p["worker_notes"] == [] for slug, p in rows.items() if slug != _SLUG)
