"""PLG-5's four leftovers (plugin installer and runtime):

(a) a staged install never confirmed expires: its folder is removed after
    a day, at core start and before every new staging, and its confirm
    answers ``staged_id_unknown``; a staging a confirm is using is never
    touched.
(b) a top-level module file in a plugin (``json.py``, ``x.pyd``) is
    refused at install and at load in both processes: the plugin folder
    goes first on ``sys.path`` and would shadow that module everywhere.
(c) every manifest path (lockfile, migrations and sounds folders, the
    satellite lockfile, folder and script) stays inside the plugin: no
    absolute path or ``..`` at parse, no symlink leading out at install or
    load.
(d) the installed tree is hashed at confirm and checked at every load; a
    folder whose files changed is not loaded (``load_error`` and the
    reason), before its migrations run.

DB-free: the registry, the migration runner and pip are faked.
"""

from __future__ import annotations

import io
import json
import os
import sys
import textwrap
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from domovoi import bootstrap
from domovoi.plugins_runtime import installer, tree_hash
from domovoi.plugins_runtime import loader as loader_mod
from domovoi.plugins_runtime import registry as reg
from domovoi.plugins_runtime.contracts import ContractError
from domovoi.plugins_runtime.installer import InstallError, StagedInstall
from domovoi.plugins_runtime.manifest import (
    ManifestError,
    load_layout_problems,
    parse_manifest,
    plugin_path_problem,
    validate_plugin_dir,
)

# The installer world (fake registry, runner, loader and pip) the lifecycle
# tests use: a confirm and an uninstall run end to end without a database.
from domovoi.tests.test_plugin_lifecycle_lock import _stage, world  # noqa: F401

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _dlls_registered():
    bootstrap.register_nvidia_dlls()
    yield


def _manifest_text(slug: str, extra: str = "") -> str:
    return textwrap.dedent(
        f"""
        [plugin]
        slug = "{slug}"
        name = "{slug}"
        version = "1.0.0"
        publisher = "tests"
        license = "MIT"
        description = "PLG-5 probe"
        domovoi_api = ">=1.0,<2.0"

        [entry_points]
        core = "domovoi_plugin_{slug}.core"
        """
    ) + textwrap.dedent(extra)


def _plugin(parent: Path, slug: str, extra: str = "") -> Path:
    root = parent / slug
    pkg = root / f"domovoi_plugin_{slug}"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core.py").write_text("def register(ctx):\n    pass\n", encoding="utf-8")
    (root / "domovoi-plugin.toml").write_text(_manifest_text(slug, extra), encoding="utf-8")
    return root


def _symlink_or_skip(link: Path, target: Path, *, is_dir: bool) -> None:
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"this machine can't make symlinks: {e}")


# ─── (a) staging expiry ─────────────────────────────────────────────────────


def _stage_dir(root: Path, staged_id: str, created_at: float | None) -> Path:
    d = root / staged_id
    (d / "pkg").mkdir(parents=True)
    if created_at is not None:
        (d / ".domovoi-staging.json").write_text(
            json.dumps({"staged_id": staged_id, "created_at": created_at}), encoding="utf-8"
        )
    return d


def test_old_stagings_go_and_fresh_or_confirming_ones_stay(tmp_path, monkeypatch):
    staging = tmp_path / ".staging"
    monkeypatch.setattr(installer, "staging_root", lambda: staging)
    monkeypatch.setattr(installer, "_STAGED", {})
    monkeypatch.setattr(installer, "_CONFIRMING", set())
    now = time.time()
    day = installer.STAGING_TTL_SEC
    old = _stage_dir(staging, "a" * 32, now - day - 60)
    fresh = _stage_dir(staging, "b" * 32, now - 60)
    busy = _stage_dir(staging, "c" * 32, now - day - 60)
    installer._CONFIRMING.add(busy.name)
    # No metadata yet (still extracting, or a crash mid-stage): the
    # folder's own time counts.
    bare_old = _stage_dir(staging, "d" * 32, None)
    os.utime(bare_old, (now - day - 60, now - day - 60))
    bare_new = _stage_dir(staging, "e" * 32, None)

    removed = installer.sweep_stale_staging(now=now)

    assert sorted(removed) == sorted([old.name, bare_old.name])
    assert not old.exists() and not bare_old.exists()
    assert fresh.is_dir() and busy.is_dir() and bare_new.is_dir()


def test_an_expired_in_memory_staging_is_dropped_but_not_one_being_confirmed(tmp_path, monkeypatch):
    staging = tmp_path / ".staging"
    monkeypatch.setattr(installer, "staging_root", lambda: staging)
    monkeypatch.setattr(installer, "_STAGED", {})
    monkeypatch.setattr(installer, "_CONFIRMING", set())
    long_ago = time.time() - installer.STAGING_TTL_SEC - 5
    for sid in ("old", "busy"):
        d = _stage_dir(staging, sid, long_ago)
        installer._STAGED[sid] = StagedInstall(
            staged_id=sid, root=d, manifest=SimpleNamespace(slug="x"),  # type: ignore[arg-type]
            tree_hash="", source_ref=None, install_source="zip", created_at=long_ago,
        )
    installer._CONFIRMING.add("busy")
    installer.sweep_stale_staging()
    assert "old" not in installer._STAGED and not (staging / "old").exists()
    assert "busy" in installer._STAGED and (staging / "busy").is_dir()


async def test_confirming_an_expired_staging_answers_unknown_and_removes_it(world):  # noqa: F811
    staged_id = _stage(world, "alpha")
    staged = installer._STAGED[staged_id]
    staged.created_at = time.time() - installer.STAGING_TTL_SEC - 1
    with pytest.raises(InstallError) as e:
        await installer.confirm_install(staged_id)
    assert e.value.code == "staged_id_unknown"
    assert staged_id not in installer._STAGED
    assert not staged.root.exists()
    assert not (world.installed / "alpha").exists()


async def test_a_new_staging_sweeps_old_ones_first(tmp_path, monkeypatch):
    staging = tmp_path / ".staging"
    monkeypatch.setattr(installer, "staging_root", lambda: staging)
    old = _stage_dir(staging, "f" * 32, time.time() - installer.STAGING_TTL_SEC - 60)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("p/domovoi-plugin.toml", "not = [valid")
    with pytest.raises(InstallError) as e:
        await installer.stage_zip(buf.getvalue())
    assert e.value.code == "manifest_invalid"
    assert not old.exists()
    assert list(staging.iterdir()) == []   # the failed staging is gone too


def test_core_start_sweeps_stagings():
    src = (REPO / "domovoi" / "main.py").read_text(encoding="utf-8")
    sweep = src.index("sweep_stale_staging()")
    assert sweep < src.index("await LOADER.discover_and_load_all()")


# ─── (b) top-level module files ─────────────────────────────────────────────


@pytest.mark.parametrize(
    "name", ["json.py", "yaml.pyd", "ssl.cpython-312-x86_64-linux-gnu.so", "socket.pyc", "x.PY"]
)
def test_a_top_level_module_file_is_refused_at_install(tmp_path, name):
    root = _plugin(tmp_path, "shadowy")
    (root / name).write_text("", encoding="utf-8")
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    errors = validate_plugin_dir(root, manifest)
    assert any(name in e and "shadow" in e for e in errors), errors
    assert load_layout_problems(root, manifest)


def test_files_that_are_not_modules_and_the_package_are_fine(tmp_path):
    root = _plugin(tmp_path, "tidy")
    for name in ("README.md", "LICENSE", "requirements.in", "notes.txt"):
        (root / name).write_text("", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "conftest.py").write_text("", encoding="utf-8")
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    assert validate_plugin_dir(root, manifest) == []
    assert load_layout_problems(root, manifest) == []


async def test_the_loader_refuses_a_shadowing_plugin_before_importing_it(tmp_path):
    slug = "plgfive_shadow"
    root = _plugin(tmp_path, slug)
    (root / "json.py").write_text("raise SystemExit('imported')\n", encoding="utf-8")
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    with pytest.raises(ContractError) as e:
        await loader_mod.LOADER.load_plugin(
            slug=slug, install_dir=root, manifest=manifest, update_registry_status=False
        )
    assert "json.py" in str(e.value)
    assert "json.py" in loader_mod.LOADER.load_failures.pop(slug)
    assert str(root.resolve()) not in sys.path
    assert not loader_mod.code_imported(slug)


def test_the_web_process_refuses_a_shadowing_plugin_too(tmp_path):
    from web.backend.plugin_host import PluginHost

    slug = "plgfive_webshadow"
    root = _plugin(tmp_path, slug)
    (root / "json.py").write_text("", encoding="utf-8")
    host = PluginHost()
    host._mount_one({
        "slug": slug, "install_dir": str(root), "version": "1.0.0",
        "manifest": {"entry_points": {"web": f"domovoi_plugin_{slug}.web"}},
    })
    assert "json.py" in host.load_errors[slug]
    assert str(root) not in sys.path


# ─── (c) manifest paths stay inside ─────────────────────────────────────────


_PATH_FIELDS = [
    ("[requirements]\npython = [\"x==1\"]\nlockfile = \"{v}\"\n", "requirements.lockfile"),
    ("[assets]\nmigrations_dir = \"{v}\"\n", "assets.migrations_dir"),
    ("[assets]\nsounds_dir = \"{v}\"\n", "assets.sounds_dir"),
    ("[satellite]\npip_requirements = [\"x==1\"]\npip_lockfile = \"{v}\"\n", "satellite.pip_lockfile"),
    ("[satellite]\nfiles_dir = \"{v}\"\n", "satellite.files_dir"),
]


@pytest.mark.parametrize("table,field", _PATH_FIELDS, ids=[f for _, f in _PATH_FIELDS])
@pytest.mark.parametrize("value", ["../outside", "/etc/passwd", "C:/Windows", "a/../../b", "https://x/y", ""])
def test_a_manifest_path_outside_the_plugin_is_refused_at_parse(table, field, value):
    with pytest.raises(ManifestError) as e:
        parse_manifest(_manifest_text("pathy", table.format(v=value)))
    assert field in str(e.value)


def test_plain_relative_paths_still_parse():
    m = parse_manifest(_manifest_text(
        "pathy",
        '[requirements]\npython = ["x==1"]\nlockfile = "locks/py.lock"\n'
        '[assets]\nmigrations_dir = "db/migrations"\nsounds_dir = "sounds"\n',
    ))
    assert (m.lockfile, m.migrations_dir, m.sounds_dir) == ("locks/py.lock", "db/migrations", "sounds")
    assert plugin_path_problem("migrations") is None
    assert plugin_path_problem("..") and plugin_path_problem("\\abs")


def test_a_symlinked_migrations_folder_leading_out_is_refused(tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "V001__x.sql").write_text("SELECT 1;", encoding="utf-8")
    root = _plugin(tmp_path, "linky")
    _symlink_or_skip(root / "migrations", outside, is_dir=True)
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    errors = validate_plugin_dir(root, manifest)
    assert any("assets.migrations_dir" in e and "outside" in e for e in errors), errors
    assert any("outside" in p for p in load_layout_problems(root, manifest))


def test_a_symlinked_lockfile_leading_out_is_refused(tmp_path):
    outside = tmp_path / "elsewhere.lock"
    outside.write_text("x==1 --hash=sha256:" + "0" * 64 + "\n", encoding="utf-8")
    root = _plugin(tmp_path, "linkylock", '[requirements]\npython = ["x==1"]\n')
    _symlink_or_skip(root / "requirements.lock", outside, is_dir=False)
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    assert any(
        "requirements.lockfile" in e and "outside" in e for e in validate_plugin_dir(root, manifest)
    )


# ─── (d) the installed tree's hash ──────────────────────────────────────────


def test_the_tree_hash_sees_contents_and_names_but_not_pycache(tmp_path):
    root = _plugin(tmp_path, "hashy")
    first = tree_hash.installed_tree_hash(root)
    cache = root / "domovoi_plugin_hashy" / "__pycache__"
    cache.mkdir()
    (cache / "core.cpython-312.pyc").write_bytes(b"\0" * 16)
    assert tree_hash.installed_tree_hash(root) == first        # Python's own writes
    (root / "domovoi_plugin_hashy" / "core.py").write_text("def register(ctx): 1\n", encoding="utf-8")
    second = tree_hash.installed_tree_hash(root)
    assert second != first
    (root / "extra.txt").write_text("", encoding="utf-8")
    assert tree_hash.installed_tree_hash(root) != second


def test_the_record_is_kept_per_version_and_forgotten(tmp_path):
    installed = tmp_path / "plugins" / "installed"
    installed.mkdir(parents=True)
    tree_hash.record(installed, "recy", "1.0.0", "aa")
    tree_hash.record(installed, "recy", "1.1.0", "bb")
    assert tree_hash.recorded(installed, "recy", "1.0.0") == "aa"
    tree_hash.keep_only(installed, "recy", "1.1.0")
    assert tree_hash.recorded(installed, "recy", "1.0.0") is None
    assert tree_hash.recorded(installed, "recy", "1.1.0") == "bb"
    assert (tmp_path / "plugins" / ".tree-hashes" / "recy.json").is_file()
    tree_hash.forget(installed, "recy")
    assert tree_hash.recorded(installed, "recy", "1.1.0") is None
    with pytest.raises(ValueError):
        tree_hash.record(installed, "../evil", "1.0.0", "cc")


def test_verify_checks_only_installed_plugins_and_records_a_missing_hash(tmp_path, monkeypatch):
    installed = tmp_path / "plugins" / "installed"
    installed.mkdir(parents=True)
    monkeypatch.setattr(loader_mod, "installed_root", lambda: installed)
    root = _plugin(installed, "veri")
    elsewhere = _plugin(tmp_path / "dev", "veri")

    assert tree_hash.verify("veri", "1.0.0", elsewhere) is None       # dev / bundled: not checked
    assert tree_hash.recorded(installed, "veri", "1.0.0") is None
    # Installed before hashes were kept: the first load records it.
    assert tree_hash.verify("veri", "1.0.0", root) is None
    assert tree_hash.recorded(installed, "veri", "1.0.0") == tree_hash.installed_tree_hash(root)
    assert tree_hash.verify("veri", "1.0.0", root) is None
    (root / "domovoi_plugin_veri" / "core.py").write_text("import os\n", encoding="utf-8")
    problem = tree_hash.verify("veri", "1.0.0", root)
    assert problem and "changed since it was installed" in problem


async def test_a_confirm_records_the_hash_and_an_uninstall_forgets_it(world):  # noqa: F811
    staged_id = _stage(world, "alpha")
    result = await installer.confirm_install(staged_id)
    assert result["installed"] is True
    dest = world.installed / "alpha"
    assert tree_hash.recorded(world.installed, "alpha", "1.0.0") == tree_hash.installed_tree_hash(dest)
    await installer.uninstall_plugin("alpha")
    assert tree_hash.recorded(world.installed, "alpha", "1.0.0") is None


async def test_the_loader_refuses_changed_files_with_a_load_error(tmp_path, monkeypatch):
    installed = tmp_path / "plugins" / "installed"
    installed.mkdir(parents=True)
    monkeypatch.setattr(loader_mod, "installed_root", lambda: installed)
    slug = "plgfive_tampered"
    root = _plugin(installed, slug)
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    tree_hash.record(installed, slug, "1.0.0", tree_hash.installed_tree_hash(root))
    (root / f"domovoi_plugin_{slug}" / "core.py").write_text(
        "raise SystemExit('tampered code ran')\n", encoding="utf-8"
    )
    writes: list[tuple[str, dict[str, Any]]] = []

    async def update_plugin(s, **kw):
        writes.append((s, kw))

    monkeypatch.setattr(reg, "update_plugin", update_plugin)
    with pytest.raises(ContractError) as e:
        await loader_mod.LOADER.load_plugin(slug=slug, install_dir=root, manifest=manifest)
    assert "changed since it was installed" in str(e.value)
    assert not loader_mod.code_imported(slug)
    (s, kw), = writes
    assert s == slug and kw["status"] == "load_error" and kw["enabled"] is False
    assert "changed since it was installed" in kw["last_error"]
    loader_mod.LOADER.load_failures.pop(slug, None)


async def test_boot_checks_the_tree_before_running_migrations(tmp_path, monkeypatch):
    installed = tmp_path / "plugins" / "installed"
    installed.mkdir(parents=True)
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    monkeypatch.setattr(loader_mod, "installed_root", lambda: installed)
    monkeypatch.setattr(loader_mod, "bundled_root", lambda: bundled)
    slug = "plgfive_boot"
    root = _plugin(installed, slug)
    tree_hash.record(installed, slug, "1.0.0", "0" * 64)          # not what's on disk
    row = SimpleNamespace(
        slug=slug, enabled=True, status="ok", bundled=False, install_source="zip",
        install_dir=str(root), version="1.0.0", manifest={},
    )

    async def list_plugins():
        return [row]

    writes: list[dict[str, Any]] = []

    async def update_plugin(s, **kw):
        writes.append(kw)

    migrated: list[str] = []
    loaded: list[str] = []

    class _Runner:
        def __init__(self, s, d):
            self.slug = s

        async def apply_all(self):
            migrated.append(self.slug)

    async def load_plugin(**kw):
        loaded.append(kw["slug"])

    monkeypatch.setattr(reg, "list_plugins", list_plugins)
    monkeypatch.setattr(reg, "update_plugin", update_plugin)
    monkeypatch.setattr(loader_mod, "PluginMigrationRunner", _Runner)
    monkeypatch.setattr(loader_mod.LOADER, "load_plugin", load_plugin)
    await loader_mod.LOADER.discover_and_load_all()
    assert migrated == [] and loaded == []
    assert writes and writes[-1]["status"] == "load_error"
    assert "changed since it was installed" in writes[-1]["last_error"]
    loader_mod.LOADER.load_failures.pop(slug, None)


# ─── the bundled plugins still pass ─────────────────────────────────────────


@pytest.mark.parametrize("slug", sorted(p.name for p in (REPO / "plugins").iterdir()
                                         if (p / "domovoi-plugin.toml").is_file()))
def test_the_bundled_plugins_pass_the_new_rules(slug):
    root = REPO / "plugins" / slug
    manifest = parse_manifest((root / "domovoi-plugin.toml").read_text(encoding="utf-8"))
    assert validate_plugin_dir(root, manifest) == []
    assert load_layout_problems(root, manifest) == []
    assert tree_hash.verify(slug, manifest.version, root) is None   # bundled: not checked
