"""The plugin uninstall hook (SDK 1.22): ``ctx.on_uninstall`` and the
manifest's ``[uninstall]`` table.

Uninstalling a plugin that runs a server in Docker used to leave the
server running: the core never called the plugin. Now a plugin that
declares ``[uninstall] hook = true`` has its ``on_uninstall`` callbacks
run with "keep" or "purge" before its files and schema go, whether it is
enabled (the live callbacks) or disabled (a cleanup-only load). A failure
or a time out is reported in the answer and the uninstall still finishes;
a plugin without the hook uninstalls exactly as before.

DB-free: the registry, migration runner and roots are replaced as in
test_plugin_uninstall_ownership; the loader is the real one, against
generated plugins in tmp_path. Each test uses its own slug, since Python
never re-imports a module.
"""

from __future__ import annotations

import itertools
import logging
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from domovoi import bootstrap
from domovoi.handlers import HANDLER_BY_NAME
from domovoi.plugins_runtime import installer
from domovoi.plugins_runtime import loader as loader_mod
from domovoi.plugins_runtime import registry as reg
from domovoi.plugins_runtime.contracts import ContractError
from domovoi.plugins_runtime.loader import LOADER, code_imported
from domovoi.tests.conftest import requires_db
from domovoi.plugins_runtime.manifest import (
    UNINSTALL_LINE_MAX,
    ManifestError,
    parse_manifest,
    uninstall_notes,
)

_COUNTER = itertools.count(1)


def _slug(tag: str) -> str:
    return f"uh_{tag}_{next(_COUNTER)}"


@dataclass
class _Row:
    slug: str
    name: str
    install_dir: str
    install_source: str = "zip"
    bundled: bool = False
    version: str = "1.0.0"
    enabled: bool = True
    status: str = "ok"
    manifest: dict[str, Any] | None = None
    pip_report: dict[str, Any] | None = None
    last_error: str | None = None
    ran_version: str | None = None


@pytest.fixture(autouse=True)
def _dlls_registered():
    bootstrap.register_nvidia_dlls()
    yield


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    """The installer's world (roots in tmp_path, a one-row registry) and
    a log file the generated plugins and the schema recorder append to,
    so the test reads the order things happened in."""
    installed = tmp_path / "home" / ".domovoi" / "plugins" / "installed"
    installed.mkdir(parents=True)
    monkeypatch.setattr(installer, "installed_root", lambda: installed)
    # One installed/ for every reader, as in a house: the loader's tree
    # check (PLG-5) holds a zip row to installed/<slug> and its hash.
    from domovoi.plugins_runtime import loader as _loader_mod
    from domovoi.plugins_runtime import tree_hash as _tree_hash

    monkeypatch.setattr(_loader_mod, "installed_root", lambda: installed)
    monkeypatch.setattr(_tree_hash, "installed_root", lambda: installed)
    monkeypatch.setattr(installer, "data_root", lambda: tmp_path / "data")
    monkeypatch.setattr(installer, "previous_root", lambda: tmp_path / "previous")
    log_file = tmp_path / "events.log"
    log_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("UH_LOG", str(log_file))

    state: dict[str, Any] = {"row": None, "deleted": [], "installed": installed}

    async def get_plugin(slug):
        return state["row"]

    async def list_plugins():
        return [state["row"]] if state["row"] else []

    async def delete_plugin(slug):
        state["deleted"].append(slug)

    async def tombstone_plugin(slug):
        state["deleted"].append(slug)

    async def resync():
        return None

    class _Runner:
        def __init__(self, slug: str, path: Path) -> None:
            self.slug = slug

        async def drop_schema(self) -> None:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write("drop schema\n")

    monkeypatch.setattr(reg, "get_plugin", get_plugin)
    monkeypatch.setattr(reg, "list_plugins", list_plugins)
    monkeypatch.setattr(reg, "delete_plugin", delete_plugin)
    monkeypatch.setattr(reg, "tombstone_plugin", tombstone_plugin)
    monkeypatch.setattr(installer, "PluginMigrationRunner", _Runner)
    monkeypatch.setattr(installer, "_best_effort_resync", resync)
    state["log"] = lambda: log_file.read_text(encoding="utf-8").splitlines()
    return state


def _make_plugin(
    root: Path,
    slug: str,
    *,
    mode: str = "ok",
    declare: bool = True,
    register: bool = True,
    lines: str = "",
) -> Path:
    """A plugin at ``root/<slug>``. ``mode``: what its hook does (ok,
    raise, hang, register_raises). ``declare``: ``[uninstall] hook = true``.
    ``register``: whether register() calls ctx.on_uninstall."""
    plugin_dir = root / slug
    pkg = plugin_dir / f"domovoi_plugin_{slug}"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    uninstall_toml = f"[uninstall]\nhook = true\n{lines}" if declare else ""
    (plugin_dir / "domovoi-plugin.toml").write_text(
        textwrap.dedent(
            f"""\
            [plugin]
            slug = "{slug}"
            name = "Hook Test"
            version = "1.0.0"
            publisher = "tests"
            license = "MIT"
            description = "generated uninstall-hook test plugin"
            domovoi_api = ">=1.22,<2.0"

            [entry_points]
            core = "domovoi_plugin_{slug}.core"
            """
        ) + uninstall_toml,
        encoding="utf-8",
    )
    (pkg / "core.py").write_text(
        textwrap.dedent(
            f"""\
            import asyncio
            import os
            import pathlib

            import time

            MODE = "{mode}"
            REGISTER = {register!r}
            HERE = pathlib.Path(__file__)
            if MODE == "slow_import":
                time.sleep(0.6)               # blocks whatever thread imports it


            def _log(line):
                with open(os.environ["UH_LOG"], "a", encoding="utf-8") as f:
                    f.write(line + "\\n")


            def register(ctx):
                _log(f"register cleanup_only={{ctx.cleanup_only}}")
                if MODE == "register_raises" and ctx.cleanup_only:
                    raise RuntimeError("no settings file")
                if MODE == "register_always_raises":
                    raise RuntimeError("broken plugin")
                if not REGISTER:
                    return

                async def _on_uninstall(data):
                    _log(f"hook {{data}} files={{HERE.is_file()}}")
                    if MODE == "raise":
                        raise RuntimeError("docker said no\\nTraceback (most recent call last)")
                    if MODE == "hang":
                        try:
                            await asyncio.sleep(3600)
                        except asyncio.CancelledError:
                            _log("hook cancelled")
                            raise
                    if MODE == "slow":
                        await asyncio.sleep(0.6)

                ctx.on_uninstall(_on_uninstall)
            """
        ),
        encoding="utf-8",
    )
    return plugin_dir


def _row_for(plugin_dir: Path, *, enabled: bool, ran: bool = True) -> _Row:
    """The registry row. ``ran``: its code has run here before (V091
    ``ran_version`` equals its version), as for any plugin that was enabled."""
    manifest = parse_manifest((plugin_dir / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    return _Row(
        slug=manifest.slug, name=manifest.name, install_dir=str(plugin_dir),
        enabled=enabled, manifest=manifest.raw,
        ran_version=manifest.version if ran else None,
    )


async def _load(plugin_dir: Path):
    manifest = parse_manifest((plugin_dir / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    return await LOADER.load_plugin(
        slug=manifest.slug, install_dir=plugin_dir, manifest=manifest,
        foreign_corpus=[], foreign_web_routes=[], update_registry_status=False,
    )


# ─── the hook runs, with keep and purge, before files and schema go ──────

@pytest.mark.parametrize("data", ["keep", "purge"])
async def test_an_enabled_plugins_hook_runs_before_its_files_and_schema_go(
    runtime, data
) -> None:
    slug = _slug("en")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=True)

    out = await installer.uninstall_plugin(slug, data=data)

    expected = ["register cleanup_only=False", f"hook {data} files=True"]
    if data == "purge":
        expected.append("drop schema")          # after the hook, not before
    assert runtime["log"]() == expected
    assert out["cleanup"] == {"ok": True, "error": None, "skipped": False}
    assert "warning" not in out
    assert out["uninstalled"] is True
    assert not plugin_dir.exists()               # the files went, after
    assert slug not in LOADER.loaded
    assert runtime["deleted"] == [slug]


@pytest.mark.parametrize("data", ["keep", "purge"])
async def test_a_disabled_plugins_hook_runs_from_a_cleanup_only_load(
    runtime, data
) -> None:
    slug = _slug("dis")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    runtime["row"] = _row_for(plugin_dir, enabled=False)
    assert slug not in LOADER.loaded and not code_imported(slug)

    out = await installer.uninstall_plugin(slug, data=data)

    expected = ["register cleanup_only=True", f"hook {data} files=True"]
    if data == "purge":
        expected.append("drop schema")
    assert runtime["log"]() == expected
    assert out["cleanup"] == {"ok": True, "error": None, "skipped": False}
    assert not plugin_dir.exists()
    assert slug not in LOADER.loaded              # never loaded for real
    # The import is cached for good, so a reinstall waits for a restart.
    assert LOADER.imported_versions.get(slug) == "1.0.0"


async def test_a_cleanup_only_load_applies_nothing_it_registers(tmp_path, monkeypatch) -> None:
    """Handlers, workers, capabilities, startup hooks: recorded, never
    applied; on_disable never called."""
    from domovoi.plugins_runtime.loader import CleanupContext
    from domovoi.plugins_runtime.workers import WORKERS
    from domovoi.sdk.facade import build_sdk

    slug = _slug("ctx")
    ctx = CleanupContext(slug, build_sdk(slug))

    class _H:
        name = f"{slug}_handler"

    ctx.add_handler(_H())
    ctx.add_capability(f"{slug}-cap", object())
    ctx.add_startup_hook(lambda: None, name="boot")
    ctx.add_context_provider(f"{slug}_key", lambda: None)
    ctx.on_reapply("anything", lambda: None)      # no config: no KeyError
    assert ctx.cleanup_only is True
    assert f"{slug}_handler" not in HANDLER_BY_NAME
    assert WORKERS.hook_names(slug) == []
    from domovoi.capabilities import CAPABILITIES

    assert f"{slug}-cap" not in CAPABILITIES.names()
    assert ctx.capabilities == [f"{slug}-cap"]           # recorded only
    assert f"{slug}_key" not in loader_mod.CONTEXT_PROVIDERS


# ─── failures are reported, never block the uninstall ────────────────────

@pytest.mark.parametrize("enabled", [True, False])
async def test_a_hook_that_raises_is_reported_and_the_uninstall_completes(
    runtime, caplog, enabled
) -> None:
    slug = _slug("raise")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="raise")
    if enabled:
        await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=enabled)

    with caplog.at_level(logging.WARNING, logger="domovoi.plugins_runtime.loader"):
        out = await installer.uninstall_plugin(slug, data="purge")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "docker said no", "skipped": False}
    assert out["warning"] == (
        "Hook Test's cleanup failed: docker said no; its server may still be running"
    )
    assert "Traceback" not in out["warning"]
    assert not plugin_dir.exists()
    assert runtime["deleted"] == [slug]
    assert runtime["log"]()[-1] == "drop schema"   # the purge still ran
    assert any(
        r.levelno == logging.WARNING and "cleanup failed" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_hook_that_hangs_times_out_and_the_uninstall_completes(
    runtime, monkeypatch, enabled
) -> None:
    monkeypatch.setattr(loader_mod, "_ON_UNINSTALL_SEC", 0.2)
    slug = _slug("hang")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="hang")
    if enabled:
        await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=enabled)

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"]["ok"] is False
    assert "did not finish within" in out["cleanup"]["error"]
    assert out["warning"].startswith("Hook Test's cleanup failed: it did not finish within")
    assert out["warning"].endswith("; its server may still be running")
    assert not plugin_dir.exists()


def test_a_plugin_with_containers_gets_the_longer_budget() -> None:
    """A purge may be a compose down plus several volume removals, each a
    slow Docker call: 180 s with [[containers]], 60 s without."""
    containers = '[[containers]]\nid = "server"\nname = "uhm-server"\nimage = "example/server:1"\n'
    with_containers = parse_manifest(_BASE + containers + "[uninstall]\nhook = true\n")
    without = parse_manifest(_BASE + "[uninstall]\nhook = true\n")
    assert loader_mod.uninstall_budget(with_containers) == 180.0
    assert loader_mod.uninstall_budget(without) == 60.0


@pytest.mark.parametrize("containers", [True, False])
async def test_the_budget_follows_the_manifest(runtime, monkeypatch, containers) -> None:
    """A hook that outlasts the short budget but not the long one finishes
    only for a plugin that declares containers (both budgets scaled down)."""
    monkeypatch.setattr(loader_mod, "_ON_UNINSTALL_SEC", 0.2)
    monkeypatch.setattr(loader_mod, "_ON_UNINSTALL_CONTAINERS_SEC", 5.0)
    slug = _slug("budget")
    extra = (
        f'[[containers]]\nid = "server"\nname = "{slug.replace("_", "-")}-server"\n'
        f'image = "example/server:1"\n'
        if containers else ""
    )
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="slow", lines=extra)
    runtime["row"] = _row_for(plugin_dir, enabled=False)

    out = await installer.uninstall_plugin(slug, data="purge")

    assert out["uninstalled"] is True
    if containers:
        assert out["cleanup"] == {"ok": True, "error": None, "skipped": False}
    else:
        assert out["cleanup"]["error"] == "it did not finish within 0 seconds"


async def test_a_disabled_plugin_whose_register_fails_is_reported(runtime) -> None:
    slug = _slug("regfail")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="register_raises")
    runtime["row"] = _row_for(plugin_dir, enabled=False)

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "its register() failed: no settings file", "skipped": False}
    assert "its server may still be running" in out["warning"]
    assert not plugin_dir.exists()


async def test_a_disabled_plugin_whose_files_are_gone_is_reported(runtime, tmp_path) -> None:
    slug = _slug("gone")
    plugin_dir = _make_plugin(tmp_path / "elsewhere", slug)
    row = _row_for(plugin_dir, enabled=False)
    row.install_dir = str(runtime["installed"] / slug)    # never created
    runtime["row"] = row

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "its files could not be read", "skipped": False}


# ─── a plugin without the hook: exactly as before ────────────────────────

@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("data", ["keep", "purge"])
async def test_a_plugin_without_the_hook_uninstalls_exactly_as_before(
    runtime, enabled, data
) -> None:
    slug = _slug("plain")
    plugin_dir = _make_plugin(runtime["installed"], slug, declare=False, register=False)
    if enabled:
        await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=enabled)

    out = await installer.uninstall_plugin(slug, data=data)

    assert out == {"uninstalled": True, "slug": slug, "data": data, "bundled": False}
    # Disabled: never imported. Enabled: register() ran once, at load.
    assert runtime["log"]() == (
        (["register cleanup_only=False"] if enabled else [])
        + (["drop schema"] if data == "purge" else [])
    )
    assert code_imported(slug) is enabled
    assert not plugin_dir.exists()


# ─── the load contract: hook and manifest go together ────────────────────

async def test_registering_the_hook_without_declaring_it_fails_the_load(runtime, tmp_path) -> None:
    slug = _slug("undecl")
    plugin_dir = _make_plugin(tmp_path, slug, declare=False, register=True)
    with pytest.raises(ContractError) as err:
        await _load(plugin_dir)
    assert "[uninstall] hook = true" in str(err.value)
    assert slug not in LOADER.loaded


async def test_declaring_the_hook_without_registering_it_fails_the_load(runtime, tmp_path) -> None:
    slug = _slug("unreg")
    plugin_dir = _make_plugin(tmp_path, slug, declare=True, register=False)
    with pytest.raises(ContractError) as err:
        await _load(plugin_dir)
    assert "never called ctx.on_uninstall" in str(err.value)
    assert slug not in LOADER.loaded


async def test_on_uninstall_refuses_a_non_callable() -> None:
    from domovoi.plugins_runtime.loader import PluginContext
    from domovoi.sdk.facade import build_sdk

    ctx = PluginContext("uh_x", build_sdk("uh_x"))
    with pytest.raises(TypeError):
        ctx.on_uninstall("not a function")  # type: ignore[arg-type]
    assert ctx.cleanup_only is False


# ─── the manifest's [uninstall] table ────────────────────────────────────

_BASE = """\
[plugin]
slug = "uhm"
name = "Hook Manifest"
version = "1.0.0"
publisher = "tests"
license = "MIT"
description = "d"
domovoi_api = ">=1.22,<2.0"

[entry_points]
core = "domovoi_plugin_uhm.core"
"""


def _parse(uninstall: str):
    return parse_manifest(_BASE + uninstall)


def test_the_uninstall_table_parses() -> None:
    m = _parse(
        '[uninstall]\nhook = true\nkeep = "  Stops the server; keeps its library.  "\n'
        'purge = "Stops the server and deletes its volume."\n'
    )
    assert m.uninstall is not None
    assert m.uninstall.hook is True
    assert m.uninstall.keep == "Stops the server; keeps its library."
    assert m.uninstall.purge == "Stops the server and deletes its volume."


def test_no_table_and_hook_alone_are_fine() -> None:
    assert _parse("").uninstall is None
    m = _parse("[uninstall]\nhook = true\n")
    assert m.uninstall.hook is True and m.uninstall.keep is None and m.uninstall.purge is None


@pytest.mark.parametrize(
    "toml, needle",
    [
        ('[uninstall]\nkeep = "Stops the server."\n', "uninstall.hook is not true"),
        ('[uninstall]\nhook = false\npurge = "Deletes it."\n', "uninstall.hook is not true"),
        ("[[uninstall]]\nhook = true\n", "[uninstall] must be a table"),
        ('[uninstall]\nhook = "true"\n', "uninstall.hook must be true or false"),
        ("[uninstall]\nhook = true\nkeep = 5\n", "uninstall.keep must be a string"),
        ("[uninstall]\nhook = true\npurge = [\"a\"]\n", "uninstall.purge must be a string"),
        ('[uninstall]\nhook = true\nkeep = "   "\n', "uninstall.keep is empty"),
        (f'[uninstall]\nhook = true\nkeep = "{"x" * (UNINSTALL_LINE_MAX + 1)}"\n',
         f"exceeds {UNINSTALL_LINE_MAX} chars"),
        ('[uninstall]\nhook = true\nkeep = "line one\\nline two"\n', "one line of plain text"),
        ('[uninstall]\nhook = true\npurge = "Deletes <b>everything</b>"\n', "not HTML"),
        ('[uninstall]\nhook = true\nkeep_text = "x"\n', "unknown key(s) keep_text"),
    ],
)
def test_bad_uninstall_tables_are_refused(toml, needle) -> None:
    with pytest.raises(ManifestError) as err:
        _parse(toml)
    assert needle in str(err.value)


def test_the_line_cap_is_inclusive() -> None:
    text = "x" * UNINSTALL_LINE_MAX
    m = _parse(f'[uninstall]\nhook = true\nkeep = "{text}"\n')
    assert m.uninstall.keep == text


def test_a_comparison_sign_is_still_plain_text() -> None:
    m = _parse('[uninstall]\nhook = true\npurge = "Frees < 2 GB and > 1 GB."\n')
    assert m.uninstall.purge == "Frees < 2 GB and > 1 GB."


def test_uninstall_notes_reads_a_stored_manifest_without_raising() -> None:
    assert uninstall_notes(None) is None
    assert uninstall_notes({}) is None
    assert uninstall_notes({"uninstall": "x"}) is None
    assert uninstall_notes({"uninstall": {"hook": True, "keep": " Keeps it. ", "purge": "<b>x</b>"}}) == {
        "hook": True, "keep": "Keeps it.", "purge": None,
    }
    # Lines without the hook never reach the dialog.
    assert uninstall_notes({"uninstall": {"keep": "Stops it."}}) == {
        "hook": False, "keep": None, "purge": None,
    }


# ─── the Plugins page's list carries the lines ───────────────────────────

async def _no_details(request) -> bool:
    """A non-admin after setup: no source repo, error text or worker
    notes (R7-ROUTE-5)."""
    return False


async def test_the_plugins_list_carries_the_uninstall_lines(monkeypatch) -> None:
    from web.backend.api import plugins as plugins_api

    def _row(slug: str, manifest: dict) -> dict:
        return {
            "slug": slug, "name": slug, "version": "1.0.0", "publisher": "t",
            "license": "MIT", "enabled": False, "bundled": False,
            "install_source": "zip", "source_ref": None,
            "install_dir": f"/nowhere/{slug}", "status": "ok", "last_error": None,
            "installed_at": None, "updated_at": None, "manifest": manifest,
        }

    async def _no_notes():
        return {}

    async def _not_admin(request):
        return "missing"

    monkeypatch.setattr(plugins_api.HOST, "rows", {
        "uha": _row("uha", {"uninstall": {"hook": True, "keep": "Keeps it.", "purge": "Deletes it."}}),
        "uhb": _row("uhb", {}),
    })
    monkeypatch.setattr(plugins_api, "_worker_notes", _no_notes)

    async def _never():
        return {}

    monkeypatch.setattr(plugins_api, "_ran_versions", _never)
    monkeypatch.setattr(plugins_api, "check_admin_request", _not_admin)
    monkeypatch.setattr(plugins_api, "plugin_details_visible", _no_details)
    entries = {e["slug"]: e for e in (await plugins_api.list_installed(None))["plugins"]}
    assert entries["uha"]["uninstall"] == {
        "hook": True, "keep": "Keeps it.", "purge": "Deletes it.", "has_run": False,
    }
    assert entries["uhb"]["uninstall"] is None


# ─── review fixes: nothing unexpected aborts an uninstall half way ───────

async def test_an_unexpected_cleanup_error_never_aborts_the_uninstall(runtime, monkeypatch) -> None:
    slug = _slug("boom")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    runtime["row"] = _row_for(plugin_dir, enabled=False)

    async def explode(*a, **k):
        raise KeyError("something odd")

    monkeypatch.setattr(LOADER, "uninstall_cleanup", explode)
    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"]["ok"] is False
    assert out["cleanup"]["error"].startswith("it failed unexpectedly:")
    assert "its server may still be running" in out["warning"]
    assert not plugin_dir.exists()
    assert runtime["deleted"] == [slug]


async def test_a_manifest_in_a_bad_encoding_is_reported(runtime) -> None:
    slug = _slug("enc")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    runtime["row"] = _row_for(plugin_dir, enabled=False)
    (plugin_dir / "domovoi-plugin.toml").write_bytes(b"[plugin]\nname = \"\xff\xfe\"\n")

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "its files could not be read", "skipped": False}
    assert not plugin_dir.exists()


async def test_an_enabled_plugins_teardown_finishes_when_stopping_workers_fails(
    runtime, monkeypatch
) -> None:
    from domovoi.plugins_runtime.workers import WORKERS

    slug = _slug("stopfail")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=True)
    real_stop = WORKERS.stop_owner
    calls = {"n": 0}

    async def stop_owner(owner, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("worker runner broke")
        return await real_stop(owner, **kw)

    monkeypatch.setattr(WORKERS, "stop_owner", stop_owner)
    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["cleanup"]["error"] == "it failed unexpectedly: worker runner broke"
    assert calls["n"] == 2                        # the teardown went on
    assert slug not in LOADER.loaded
    assert not plugin_dir.exists()


async def test_a_cancelled_uninstall_cancels_the_hook(runtime) -> None:
    """Core shutdown mid-uninstall: the plugin's cleanup must not run on
    after the lifecycle lock is released."""
    import asyncio

    slug = _slug("cancel")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="hang")
    await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=True)

    task = asyncio.ensure_future(installer.uninstall_plugin(slug, data="keep"))
    for _ in range(100):
        await asyncio.sleep(0.02)
        if any(line.startswith("hook ") for line in runtime["log"]()):
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(50):
        if "hook cancelled" in runtime["log"]():
            break
        await asyncio.sleep(0.02)
    assert "hook cancelled" in runtime["log"]()


@pytest.mark.parametrize(
    ("reason", "says"),
    [("upgrade", "it was upgraded and its new code loads at the restart"),
     (None, "it was upgraded and its new code loads at the restart"),   # a marker from before ``reason``
     ("reinstall", "it was installed again and that copy loads at the restart")],
)
async def test_an_uninstall_waiting_for_a_restart_is_refused(runtime, reason, says) -> None:
    """An upgrade from a no-hook to a hook version, not yet restarted: the
    cached code is the old one, so the hook can't honestly run. Same after
    an uninstall (keep) and an install again (cycle 160 LC-04: kiwix 1.4.5
    reinstalled, then purged): the copy on disk has never run, so it waits
    for the restart too, and the refusal names the step actually taken."""
    slug = _slug("pending")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    runtime["row"] = _row_for(plugin_dir, enabled=True)
    LOADER.pending_restart[slug] = {"slug": slug, "from_version": "0.9.0", "to_version": "1.0.0"}
    if reason:
        LOADER.pending_restart[slug]["reason"] = reason
    try:
        with pytest.raises(installer.InstallError) as err:
            await installer.uninstall_plugin(slug, data="purge")
    finally:
        LOADER.pending_restart.pop(slug, None)

    assert err.value.code == "restart_required"
    assert err.value.status == 409
    assert str(err.value) == f"Restart Domovoi first to run Hook Test's cleanup: {says}"
    assert runtime["log"]() == []                 # nothing ran, nothing dropped
    assert plugin_dir.exists() and runtime["deleted"] == []


def test_stage_restart_names_the_latest_step() -> None:
    from domovoi.plugins_runtime.loader import PluginLoader

    loader = PluginLoader()
    loader.stage_restart("x", from_version="1.0.0", to_version="1.0.0", reason="reinstall")
    assert loader.pending_restart["x"]["reason"] == "reinstall"
    loader.stage_restart("x", from_version="1.0.0", to_version="1.1.0")
    marker = loader.pending_restart["x"]
    assert (marker["from_version"], marker["to_version"], marker["reason"]) == ("1.0.0", "1.1.0", "upgrade")


# ─── a plugin whose code failed to load: its cleanup is skipped ──────────

@pytest.mark.parametrize(
    "last_error",
    ["import failed: No module named 'x'", "register() raised: boom",
     "domovoi_plugin_x.core does not expose register(ctx)"],
)
async def test_a_plugin_recorded_as_failing_to_load_is_not_loaded_again(
    runtime, last_error
) -> None:
    slug = _slug("broken")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    row = _row_for(plugin_dir, enabled=False)
    row.status, row.last_error = "load_error", last_error
    runtime["row"] = row

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "it failed to load", "skipped": True}
    assert out["warning"] == (
        "Hook Test's cleanup was skipped because it failed to load; "
        "its server may still be running"
    )
    assert runtime["log"]() == []                 # its code never ran
    assert not code_imported(slug)
    assert not plugin_dir.exists()


async def test_a_contract_refusal_is_not_a_code_failure(runtime) -> None:
    """A load_error that isn't the plugin's import or register() (a
    contract check, say) still gets its cleanup-only load."""
    slug = _slug("contract")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    row = _row_for(plugin_dir, enabled=False)
    row.status, row.last_error = "load_error", "handler x collides with y"
    runtime["row"] = row

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["cleanup"] == {"ok": True, "error": None, "skipped": False}


async def test_a_failed_load_in_this_process_skips_the_cleanup(runtime) -> None:
    slug = _slug("procfail")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="register_always_raises")
    with pytest.raises(RuntimeError):
        await _load(plugin_dir)
    assert LOADER.load_failures[slug].startswith("register() raised:")
    runtime["row"] = _row_for(plugin_dir, enabled=False)   # status not written (test load)

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["cleanup"]["skipped"] is True
    assert runtime["log"]() == ["register cleanup_only=False"]   # the failed load only


async def test_a_slow_import_does_not_block_the_event_loop(runtime) -> None:
    """The cleanup-only import runs in a worker thread: the loop keeps
    turning while a plugin's module takes its time to import."""
    import asyncio

    slug = _slug("slowimp")
    plugin_dir = _make_plugin(runtime["installed"], slug, mode="slow_import")
    runtime["row"] = _row_for(plugin_dir, enabled=False)
    ticks = {"n": 0}
    stop = asyncio.Event()

    async def ticker():
        while not stop.is_set():
            ticks["n"] += 1
            await asyncio.sleep(0.02)

    t = asyncio.ensure_future(ticker())
    out = await installer.uninstall_plugin(slug, data="keep")
    stop.set()
    await t

    assert out["cleanup"]["ok"] is True
    assert ticks["n"] >= 10                       # ~0.6 s of import, loop alive


# ─── a tombstone runs no cleanup again ───────────────────────────────────

async def test_a_tombstoned_row_runs_no_cleanup(runtime) -> None:
    slug = _slug("tomb")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    row = _row_for(plugin_dir, enabled=False)
    row.status, row.bundled = "uninstalled", True
    runtime["row"] = row

    out = await installer.uninstall_plugin(slug, data="purge")

    assert out == {"uninstalled": True, "slug": slug, "data": "purge", "bundled": True}
    assert runtime["log"]() == ["drop schema"]    # the hook never ran
    assert not code_imported(slug)


# ─── the dashboard's failed-cleanup view ─────────────────────────────────

def test_the_failed_cleanup_view_is_an_alert_and_closes_on_escape() -> None:
    src = (Path(__file__).resolve().parents[2] / "web" / "static" / "plugins.jsx").read_text(
        encoding="utf-8"
    )
    start = src.index("const UninstallModal")
    body = src[start:src.index("/* ---- Install / upgrade launcher", start)]
    assert 'role="alert">{cleanupWarning}' in body
    assert "e.key === 'Escape'" in body and "onDone()" in body


# ─── security: the cleanup-only load is never a plugin's first run ───────

@pytest.mark.parametrize("ran_version", [None, "0.9.0"])
async def test_a_disabled_plugin_whose_code_never_ran_gets_no_cleanup(
    runtime, ran_version
) -> None:
    """Installed or upgraded while disabled: this version's code never
    loaded here, so the uninstall must not be the first time it runs."""
    slug = _slug("never")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    row = _row_for(plugin_dir, enabled=False, ran=False)
    row.ran_version = ran_version
    runtime["row"] = row

    out = await installer.uninstall_plugin(slug, data="purge")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {"ok": False, "error": "it never ran", "skipped": True}
    assert out["warning"] == (
        "Hook Test's cleanup was skipped because it never ran; "
        "its server may still be running"
    )
    assert runtime["log"]() == ["drop schema"]    # none of its code ran
    assert not code_imported(slug)
    assert not plugin_dir.exists()


async def test_only_the_registry_record_counts_as_having_run(runtime) -> None:
    """R7F-PLUGRUN-2: the dashboard's dialog reads the registry row only, so
    the core does too. Loaded in this process but with no record on the row
    (a failed upgrade's rollback, a record that failed to write): the
    dialog says no code runs, and none does."""
    slug = _slug("ranhere")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    await _load(plugin_dir)
    await LOADER.unload_plugin(slug)               # disabled
    runtime["row"] = _row_for(plugin_dir, enabled=False, ran=False)
    log_before = runtime["log"]()

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["cleanup"]["skipped"] is True and out["cleanup"]["error"] == "it never ran"
    assert runtime["log"]() == log_before


async def test_files_of_another_version_than_ran_are_never_loaded_for_cleanup(runtime) -> None:
    """R7F-PLUGRUN-1: the row says 1.0.0 ran, but the files on disk are
    another version (pulled before the restart that syncs the row): their
    code never ran here, so the cleanup-only load is refused."""
    slug = _slug("otherfiles")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    import dataclasses

    row = _row_for(plugin_dir, enabled=False, ran=True)
    runtime["row"] = dataclasses.replace(row, ran_version="0.9.0", version="0.9.0")

    out = await installer.uninstall_plugin(slug, data="keep")

    assert out["cleanup"]["skipped"] is True and out["cleanup"]["error"] == "it never ran"
    assert "register cleanup_only=True" not in runtime["log"]()


async def test_a_successful_load_records_the_version_that_ran(tmp_path, monkeypatch) -> None:
    writes: list[tuple[str, dict]] = []

    async def update_plugin(slug, **fields):
        writes.append((slug, fields))

    async def set_status(slug, status, last_error=None):
        return None

    monkeypatch.setattr(reg, "update_plugin", update_plugin)
    monkeypatch.setattr(reg, "set_status", set_status)
    monkeypatch.setenv("UH_LOG", str(tmp_path / "log.txt"))
    slug = _slug("record")
    plugin_dir = _make_plugin(tmp_path, slug)
    manifest = parse_manifest((plugin_dir / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    await LOADER.load_plugin(
        slug=slug, install_dir=plugin_dir, manifest=manifest,
        foreign_corpus=[], foreign_web_routes=[],
    )
    try:
        assert (slug, {"ran_version": "1.0.0"}) in writes
        assert LOADER.ran_versions[slug] == "1.0.0"
    finally:
        await LOADER.unload_plugin(slug)


@requires_db
async def test_the_registry_keeps_ran_version() -> None:
    """V091: the column exists, starts empty, and round-trips."""
    slug = _slug("db")
    await reg.insert_plugin(
        slug=slug, name="DB Row", version="2.0.0", publisher="t", license="MIT",
        domovoi_api=">=1.22,<2.0", enabled=False, bundled=False,
        install_source="zip", source_ref=None, install_dir=f"/nowhere/{slug}",
        manifest={},
    )
    try:
        assert (await reg.get_plugin(slug)).ran_version is None
        await reg.update_plugin(slug, ran_version="2.0.0")
        assert (await reg.get_plugin(slug)).ran_version == "2.0.0"
    finally:
        await reg.delete_plugin(slug)


# ─── the admin's choice: remove without running its cleanup ──────────────

@pytest.mark.parametrize("enabled", [True, False])
async def test_cleanup_skip_removes_without_running_the_hook(runtime, enabled) -> None:
    slug = _slug("skip")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    if enabled:
        await _load(plugin_dir)
    runtime["row"] = _row_for(plugin_dir, enabled=enabled)

    out = await installer.uninstall_plugin(slug, data="purge", cleanup="skip")

    assert out["uninstalled"] is True
    assert out["cleanup"] == {
        "ok": False,
        "error": "you chose to remove it without running its cleanup",
        "skipped": True,
    }
    assert out["warning"] == (
        "Hook Test's cleanup was skipped because you chose to remove it without "
        "running its cleanup; its server may still be running"
    )
    # Enabled: only the load's register(). Disabled: none of its code.
    assert runtime["log"]() == (
        (["register cleanup_only=False"] if enabled else []) + ["drop schema"]
    )
    assert code_imported(slug) is enabled
    assert slug not in LOADER.loaded
    assert not plugin_dir.exists()


async def test_cleanup_skip_on_a_plugin_without_the_hook_changes_nothing(runtime) -> None:
    slug = _slug("skipplain")
    plugin_dir = _make_plugin(runtime["installed"], slug, declare=False, register=False)
    runtime["row"] = _row_for(plugin_dir, enabled=False)

    out = await installer.uninstall_plugin(slug, data="keep", cleanup="skip")

    assert out == {"uninstalled": True, "slug": slug, "data": "keep", "bundled": False}


async def test_cleanup_skip_is_allowed_while_a_restart_is_pending(runtime) -> None:
    """No code runs, so the stale cached code doesn't matter."""
    slug = _slug("skippend")
    plugin_dir = _make_plugin(runtime["installed"], slug)
    runtime["row"] = _row_for(plugin_dir, enabled=True)
    LOADER.pending_restart[slug] = {"slug": slug, "from_version": "0.9.0", "to_version": "1.0.0"}
    try:
        out = await installer.uninstall_plugin(slug, data="keep", cleanup="skip")
    finally:
        LOADER.pending_restart.pop(slug, None)
    assert out["cleanup"]["skipped"] is True
    assert runtime["log"]() == []


async def test_an_unknown_cleanup_choice_is_refused(runtime) -> None:
    with pytest.raises(installer.InstallError) as err:
        await installer.uninstall_plugin("anything", data="keep", cleanup="maybe")
    assert err.value.code == "bad_request"


@pytest.mark.parametrize(
    "body, expected",
    [(None, ("keep", "run")), ({"data": "purge", "cleanup": "skip"}, ("purge", "skip"))],
)
async def test_the_route_passes_the_cleanup_choice(monkeypatch, body, expected) -> None:
    seen: list[tuple[str, str]] = []

    async def fake(slug, *, data, cleanup):
        seen.append((data, cleanup))
        return {"uninstalled": True}

    monkeypatch.setattr(installer, "uninstall_plugin", fake)
    await installer.api_uninstall("uh_route", body)
    assert seen == [expected]


async def test_the_plugins_list_says_whether_the_code_has_run(monkeypatch) -> None:
    from web.backend.api import plugins as plugins_api

    def _row(slug: str, version: str) -> dict:
        return {
            "slug": slug, "name": slug, "version": version, "publisher": "t",
            "license": "MIT", "enabled": False, "bundled": False,
            "install_source": "zip", "source_ref": None,
            "install_dir": f"/nowhere/{slug}", "status": "ok", "last_error": None,
            "installed_at": None, "updated_at": None,
            "manifest": {"uninstall": {"hook": True}},
        }

    async def _no_notes():
        return {}

    async def _ran():
        return {"uhr": "1.0.0", "uhs": "0.9.0"}

    async def _not_admin(request):
        return "missing"

    monkeypatch.setattr(plugins_api.HOST, "rows", {
        "uhr": _row("uhr", "1.0.0"), "uhs": _row("uhs", "1.0.0"), "uht": _row("uht", "1.0.0"),
    })
    monkeypatch.setattr(plugins_api, "_worker_notes", _no_notes)
    monkeypatch.setattr(plugins_api, "_ran_versions", _ran)
    monkeypatch.setattr(plugins_api, "check_admin_request", _not_admin)
    monkeypatch.setattr(plugins_api, "plugin_details_visible", _no_details)
    entries = {e["slug"]: e for e in (await plugins_api.list_installed(None))["plugins"]}
    assert entries["uhr"]["uninstall"]["has_run"] is True
    assert entries["uhs"]["uninstall"]["has_run"] is False      # an older version ran
    assert entries["uht"]["uninstall"]["has_run"] is False      # never


def test_the_dialog_offers_removal_without_running_the_code() -> None:
    src = (Path(__file__).resolve().parents[2] / "web" / "static" / "plugins.jsx").read_text(
        encoding="utf-8"
    )
    start = src.index("const UninstallModal")
    body = src[start:src.index("/* ---- Install / upgrade launcher", start)]
    assert "Uninstalling runs its cleanup code once" in body
    assert "Remove without running its code" in body
    assert "body.cleanup = 'skip'" in body
    assert "notes.has_run" in body
    # R7F-PLUGRUN-2: an enabled plugin that isn't loaded (its load failed)
    # is worded like a disabled one: its code would be loaded just for this.
    assert "['ok', 'degraded'].includes(plugin.status)" in body
    assert "isn't running." in body
