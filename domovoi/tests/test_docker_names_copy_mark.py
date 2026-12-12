"""A house the core proved to be a copy never adopts bare Docker names
(R8-DOCKER-1 follow-on, Security 2026-12-12).

A house restored beside its original is found to be a copy and takes a new
identity, which empties docker_adoptions. Each plugin then judges again with
settings that came in the same backup, and they point at the ORIGINAL's
bare-named containers and volumes. The core is the only party that knows
this house is a copy, so it declines every plugin's adoption here, for good,
including for a plugin installed later; the command run by hand
(``new-identity``, which may be run on the original) neither sets nor clears it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from domovoi import docker_names as dn
from domovoi.tests.conftest import requires_db


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


async def _reset_row() -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM docker_adoptions"))
        await s.execute(text("DELETE FROM house_identity"))


@requires_db
async def test_a_proved_copy_declines_every_plugin_adoption(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    before = dn.suffix()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    assert dn.suffix() != before
    stood = await dn.decide("plugin:jellyfin", "server", ["domovoi-jellyfin"], True)
    assert stood is False
    assert dn.docker_name("domovoi-jellyfin", owner="plugin:jellyfin") != "domovoi-jellyfin"
    async with dn._session() as s:
        row = (await s.execute(text(
            "SELECT adopted FROM docker_adoptions WHERE owner = 'plugin:jellyfin'"))).scalar()
    assert row is False                               # recorded declined, for good


@requires_db
async def test_the_mark_outlives_the_boot_and_covers_a_plugin_installed_later(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    dn.reset_for_tests()
    await dn.load()                                   # the next boot
    assert dn._STATE.found_copy is True
    assert await dn.decide("plugin:kiwix", "server", ["domovoi-kiwix"], True) is False


@requires_db
async def test_a_plugin_purged_and_installed_again_is_still_declined(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    assert await dn.decide("plugin:romm", "server", ["domovoi-romm"], True) is False
    await dn.forget_owner("plugin:romm")
    assert await dn.decide("plugin:romm", "server", ["domovoi-romm"], True) is False


@requires_db
async def test_declining_stays_allowed_and_the_core_is_not_covered(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    assert await dn.decide("plugin:jellyfin", "server", ["domovoi-jellyfin"], False) is False
    # The core's Friend Houses decision has a real test of its own (which
    # folder the containers mount), so the mark doesn't touch it.
    assert await dn.decide(dn.CORE, dn.FH_GROUP, list(dn.FH_BASES), True) is True


@requires_db
async def test_an_original_and_new_identity_by_hand_still_adopt(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    assert dn._STATE.found_copy is False
    await dn.reidentify(file=tmp_path / "docker-names.txt", former=dn.suffix())   # by hand
    assert dn._STATE.found_copy is False
    assert await dn.decide("plugin:jellyfin", "server", ["domovoi-jellyfin"], True) is True
    async with dn._session() as s:
        mark = (await s.execute(text("SELECT found_copy_at FROM house_identity WHERE id = 1"))).scalar()
    assert mark is None


@requires_db
async def test_the_by_hand_command_doesnt_clear_an_earlier_mark(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    await dn.reidentify(file=tmp_path / "docker-names.txt", former=dn.suffix())
    dn.reset_for_tests()
    await dn.load()
    assert dn._STATE.found_copy is True


def test_the_three_automatic_paths_mark_the_copy() -> None:
    import inspect

    src = inspect.getsource(dn)
    # load, check_copy and check_home_copy: each proved the house a copy.
    assert src.count("await reidentify(session_factory, file=file, copy=True)") == 3
    # new-identity by hand: never marks.
    assert "await reidentify(file=p, new=new, keep_volumes=keep, former=old)" in src


@requires_db
async def test_a_plugin_can_ask_beforehand_read_only(db_session, tmp_path) -> None:
    from domovoi.plugins_runtime.loader import PluginContext

    ctx = PluginContext.__new__(PluginContext)
    ctx.slug = "jellyfin"
    dn.set_for_tests(None, required=True)                 # a running core, identity not read yet
    assert ctx.legacy_adoptable() is None
    dn.reset_for_tests()
    await _reset_row()
    await dn.load()
    assert ctx.legacy_adoptable() is True
    dn._STATE.home_problem = "can't tell yet"           # a copy question still open
    assert ctx.legacy_adoptable() is None
    dn._STATE.home_problem = None
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True)
    assert ctx.legacy_adoptable() is False
    async with dn._session() as s:                        # asking recorded nothing
        n = (await s.execute(text("SELECT count(*) FROM docker_adoptions"))).scalar()
    assert n == 0
