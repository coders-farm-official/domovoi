"""The admin's "This is the house now" (1.6.0): a house MOVED by copying its
data folder (the old one left in place) is taken for a copy, so its plugins
start empty servers. Once the old folder is gone an admin clears the mark.

* V122 records where the original is and the identity this house had: the
  three automatic paths fill them, the first sighting winning.
* ``clear_copy_mark`` refuses while the original is still there (the recorded
  folder exists and its identity file holds the recorded identity), while a
  copy question is open, and on a house that isn't marked; otherwise it
  clears the mark and ONLY the plugins' declined rows, keeps the identity,
  and makes the running core follow in the same call.
* The routes are security tier at both hops (never the household token).
"""

from __future__ import annotations

import logging
import shutil
import time

import pytest
from sqlalchemy import text

from domovoi import docker_names as dn
from domovoi.tests.auth_testkit import HEADER, bearer, install_fake_db
from domovoi.tests.conftest import requires_db
from domovoi.tests.test_docker_names_ownership import _fh, _house_c

HOUSE_A = "1a2b3c4d-0000-4000-8000-000000000001"
OTHER = "9f9f9f9f-0000-4000-8000-000000000002"


@pytest.fixture(autouse=True)
def _clean_identity():
    dn.reset_for_tests()
    yield
    dn.reset_for_tests()


async def _reset_row() -> None:
    async with dn._session() as s:
        await s.execute(text("DELETE FROM docker_adoptions"))
        await s.execute(text("DELETE FROM house_identity"))


def _original(tmp_path, iid=HOUSE_A):
    """The original's data folder, with its identity file."""
    a = tmp_path / "orig" / ".domovoi"
    a.mkdir(parents=True)
    (a / dn.IDENTITY_FILE_NAME).write_text(f"instance_id {iid}\n", encoding="utf-8")
    return a


async def _marked_house(tmp_path, *, folder=None, iid=HOUSE_A):
    """A house marked as a copy, the way the automatic paths leave it."""
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "docker-names.txt", copy=True,
                        copy_from=str(folder) if folder else None, former_iid=iid)


async def _row():
    async with dn._session() as s:
        r = (await s.execute(text(
            "SELECT found_copy_at, found_copy_from, found_copy_iid, instance_id "
            "FROM house_identity WHERE id = 1"))).first()
        return r[0], r[1], r[2], str(r[3])


# ─── V122: where the original is, from each of the three paths ───────────

@requires_db
async def test_reidentify_records_where_and_who_and_the_first_sighting_wins(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    first = dn._STATE.instance_id
    await dn.reidentify(file=tmp_path / "f.txt", copy=True, copy_from="/one", former_iid=first)
    at, frm, iid, now = await _row()
    assert at is not None and frm == "/one" and iid == first and now != first
    assert (dn._STATE.found_copy_from, dn._STATE.found_copy_iid) == ("/one", first)
    await dn.reidentify(file=tmp_path / "f.txt", copy=True, copy_from="/two", former_iid=now)
    _, frm2, iid2, _ = await _row()
    assert (frm2, iid2) == ("/one", first)                    # coalesce
    assert (dn._STATE.found_copy_from, dn._STATE.found_copy_iid) == ("/one", first)


@requires_db
async def test_by_hand_new_identity_records_nothing(db_session, tmp_path) -> None:
    await _reset_row()
    await dn.load()
    await dn.reidentify(file=tmp_path / "f.txt", former=dn.suffix(), copy_from="/x", former_iid="y")
    at, frm, iid, _ = await _row()
    assert at is None and frm is None and iid is None


@requires_db
async def test_load_records_the_folder_the_identity_file_came_from(db_session, tmp_path) -> None:
    await _reset_row()
    a = tmp_path / "home" / ".domovoi"
    a.mkdir(parents=True)
    dn.set_for_tests(HOUSE_A)
    dn._set_home(a / dn.IDENTITY_FILE_NAME)
    dn.write_identity_file((), path=a / dn.IDENTITY_FILE_NAME)
    c = tmp_path / "copy" / ".domovoi"
    c.mkdir(parents=True)
    shutil.copy(a / dn.IDENTITY_FILE_NAME, c / dn.IDENTITY_FILE_NAME)
    dn.reset_for_tests()
    await dn.load(file=c / dn.IDENTITY_FILE_NAME)
    at, frm, iid, now = await _row()
    assert at is not None and iid == HOUSE_A and now != HOUSE_A
    assert frm is not None and frm.replace("\\", "/").endswith("home/.domovoi")


async def test_check_copy_and_check_home_copy_pass_where_and_who(monkeypatch, tmp_path) -> None:
    seen = []

    async def spy(*a, **k):
        seen.append(k)
        return "newsfx"

    monkeypatch.setattr(dn, "reidentify", spy)
    _house_c(tmp_path / "one")
    src = "/home/sam/.domovoi/friend-houses/tor"
    assert await dn.check_copy(inspect=_fh({f"domovoi-tor-{dn.suffix()}": [src]}),
                               root=tmp_path / "one" / "c" / ".domovoi" / "friend-houses")
    assert seen[-1]["copy"] is True and seen[-1]["copy_from"] == src
    assert seen[-1]["former_iid"] == HOUSE_A

    dn.reset_for_tests()
    a, c = _house_c(tmp_path / "two")
    dn.write_identity_file((), path=a / dn.IDENTITY_FILE_NAME)      # the original's file
    stamp = dn.home_stamp(str(a), "ab" * 16)

    async def rows(sfx):
        return [(f"domovoi-mpd-kitchen-{sfx}", stamp, str(a), time.time() - 3600)]

    assert await dn.check_home_copy(list_stamped=rows)
    assert seen[-1]["copy"] is True and seen[-1]["copy_from"] == str(a)
    assert seen[-1]["former_iid"] == HOUSE_A


def test_the_original_data_folder_is_read_from_what_was_recorded() -> None:
    f = dn._original_data_folder
    assert f(None) is None and f("") is None
    assert f("/home/a/.domovoi") == "/home/a/.domovoi"
    assert f("/home/a/.domovoi/friend-houses/tor") == "/home/a/.domovoi"
    assert f("/home/a/.domovoi/friend-houses") == "/home/a/.domovoi"


# ─── clearing ────────────────────────────────────────────────────────────

@requires_db
async def test_refused_while_the_original_is_still_there(db_session, tmp_path) -> None:
    a = _original(tmp_path)
    await _marked_house(tmp_path, folder=a)
    assert (await dn.copy_status())["original_here"] is True
    assert (await dn.copy_status())["can_clear"] is False
    with pytest.raises(dn.CopyMarkRefused, match="still in"):
        await dn.clear_copy_mark()
    assert dn._STATE.found_copy is True and (await _row())[0] is not None


@requires_db
async def test_allowed_when_the_folder_is_gone_or_holds_another_identity(db_session, tmp_path) -> None:
    a = _original(tmp_path)
    await _marked_house(tmp_path, folder=a)
    shutil.rmtree(a)
    st = await dn.copy_status()
    assert st["marked"] and st["original_here"] is False and st["can_clear"] is True
    assert (await dn.clear_copy_mark())["folder_known"] is True

    dn.reset_for_tests()
    b = _original(tmp_path / "second", iid=OTHER)          # another house now lives there
    await _marked_house(tmp_path, folder=b)
    assert (await dn.copy_status())["original_here"] is False
    await dn.clear_copy_mark()
    assert dn._STATE.found_copy is False


@requires_db
@pytest.mark.parametrize("trouble", ["folder_denied", "file_denied", "no_id", "not_a_file", "slow"])
async def test_a_folder_it_cant_look_into_is_never_gone(db_session, tmp_path, monkeypatch, trouble) -> None:
    # Security R8F-DOCKER-1b: a copy running under another account than its
    # original must not read the original as gone.
    import os

    a = _original(tmp_path)
    await _marked_house(tmp_path, folder=a)
    ident = a / dn.IDENTITY_FILE_NAME
    real_stat, real_open = os.stat, open
    if trouble == "folder_denied":
        def stat(path, *args, **kw):
            if str(path) == str(a):
                raise PermissionError(13, "denied")
            return real_stat(path, *args, **kw)
        monkeypatch.setattr(dn.os, "stat", stat)
    elif trouble == "file_denied":
        def opener(path, *args, **kw):
            if str(path) == str(ident):
                raise PermissionError(13, "denied")
            return real_open(path, *args, **kw)
        monkeypatch.setattr("builtins.open", opener)
    elif trouble == "no_id":
        ident.write_text("# not an identity\n", encoding="utf-8")
    elif trouble == "not_a_file":
        ident.unlink()
        ident.mkdir()
    else:
        def slow(_folder):
            time.sleep(dn.OTHER_FILE_TIMEOUT_SEC + 1)
            return "gone", None
        monkeypatch.setattr(dn, "_look_at_original_sync", slow)
    st = await dn.copy_status()
    assert st["cant_look"] is True and st["cant_look_why"]
    assert st["original_here"] is True and st["can_clear"] is False
    with pytest.raises(dn.CopyMarkRefused, match="can't look into"):
        await dn.clear_copy_mark()
    assert dn._STATE.found_copy is True


@requires_db
async def test_a_readable_folder_without_an_identity_file_is_gone(db_session, tmp_path) -> None:
    a = _original(tmp_path)
    await _marked_house(tmp_path, folder=a)
    (a / dn.IDENTITY_FILE_NAME).unlink()
    st = await dn.copy_status()
    assert st["cant_look"] is False and st["original_here"] is False and st["can_clear"] is True


@requires_db
async def test_an_unknown_folder_is_allowed_and_says_so(db_session, tmp_path) -> None:
    await _marked_house(tmp_path, folder=None)
    st = await dn.copy_status()
    assert st["folder"] is None and st["original_here"] is None and st["can_clear"] is True
    done = await dn.clear_copy_mark()
    assert done["folder_known"] is False and done["folder"] is None


@requires_db
async def test_refused_while_a_copy_question_is_open_and_when_not_marked(db_session, tmp_path) -> None:
    await _marked_house(tmp_path, folder=tmp_path / "gone")
    dn._STATE.home_problem = "can't tell yet"
    assert (await dn.copy_status())["can_clear"] is False
    with pytest.raises(dn.CopyMarkRefused, match="can't yet tell"):
        await dn.clear_copy_mark()
    dn._STATE.home_problem = None
    await dn.clear_copy_mark()
    with pytest.raises(dn.CopyMarkRefused, match="isn't marked"):
        await dn.clear_copy_mark()


@requires_db
async def test_it_clears_the_mark_and_only_the_plugins_declined_rows(db_session, tmp_path, caplog) -> None:
    await _marked_house(tmp_path, folder=tmp_path / "gone")
    before = str(dn._STATE.instance_id)
    async with dn._session() as s:
        for owner, grp, adopted in (("plugin:jellyfin", "server", False), ("plugin:kiwix", "server", False),
                                    ("plugin:romm", "server", True), (dn.CORE, dn.FH_GROUP, False)):
            await s.execute(text("INSERT INTO docker_adoptions (owner, grp, adopted, bases) "
                                 "VALUES (:o, :g, :a, :b)"),
                            {"o": owner, "g": grp, "a": adopted, "b": ["domovoi-x"]})
    await dn.load()                                        # the running core's view of them
    assert dn.decision("plugin:jellyfin", "server") is False
    with caplog.at_level(logging.WARNING, logger="domovoi.docker_names"):
        done = await dn.clear_copy_mark(who="admin via 10.0.0.2")
    assert done["cleared"] == 2
    at, frm, iid, now = await _row()
    assert at is None and frm is None and iid is None and now == before   # no reidentify
    async with dn._session() as s:
        left = {tuple(r) for r in (await s.execute(text(
            "SELECT owner, grp FROM docker_adoptions"))).all()}
    assert left == {("plugin:romm", "server"), (dn.CORE, dn.FH_GROUP)}
    # The running core follows in the same call.
    assert dn._STATE.found_copy is False and dn.adoptable() is True
    assert dn.decision("plugin:jellyfin", "server") is None
    assert dn.decision("plugin:romm", "server") is True
    assert dn.decision(dn.CORE, dn.FH_GROUP) is False
    # A line to find afterwards: a log line (who, when) and a Health notice.
    assert any("admin via 10.0.0.2" in r.getMessage() and r.levelno == logging.WARNING
               for r in caplog.records)
    assert any("admin via 10.0.0.2 said this is the house now" in t for _, t in dn.problems())
    # A later decision adopts.
    assert await dn.decide("plugin:jellyfin", "server", ["domovoi-jellyfin"], True) is True


# ─── the routes ──────────────────────────────────────────────────────────

def _gates(app, method, path):
    from domovoi.tests.route_walk import iter_route_contexts

    for rc in iter_route_contexts(app.routes):
        if getattr(rc, "path", None) == path and method in (getattr(rc, "methods", None) or set()):
            found, stack = [], [getattr(rc, "dependant", None)]
            while stack:
                d = stack.pop()
                for dep in getattr(d, "dependencies", ()) if d else ():
                    found.append(dep.call)
                    stack.append(dep)
            return found
    raise AssertionError(f"{method} {path} not routed")


def test_the_security_tier_at_both_hops() -> None:
    from domovoi import admin_auth
    from domovoi.main import app as core_app
    from web.backend.main import app as web_app

    for app, base in ((core_app, "/v1/admin/docker-names/copy"), (web_app, "/api/docker-names/copy")):
        assert admin_auth.require_admin_security in _gates(app, "POST", base + "/clear")
        assert admin_auth.require_admin_security_read in _gates(app, "GET", base)


async def test_the_routes_refuse_a_household_token_and_no_credential(monkeypatch) -> None:
    from httpx import ASGITransport, AsyncClient

    from domovoi.main import app as core_app

    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"}, device_token="device-token")
    async with AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False),
                           base_url="http://test") as c:
        for method, path in (("GET", "/v1/admin/docker-names/copy"),
                             ("POST", "/v1/admin/docker-names/copy/clear")):
            assert (await c.request(method, path)).status_code == 401
            assert (await c.request(method, path, headers={HEADER: "device-token"})).status_code in (401, 403)
        # An admin on a house that isn't marked: a plain 409, never a change.
        dn.set_for_tests(HOUSE_A)
        r = await c.get("/v1/admin/docker-names/copy", headers=bearer("admin-token"))
        assert r.status_code == 200 and r.json()["marked"] is False
        r = await c.post("/v1/admin/docker-names/copy/clear", headers=bearer("admin-token"))
        assert r.status_code == 409 and "isn't marked" in r.json()["detail"]


async def test_the_clear_route_answers_409_while_the_other_house_is_there(monkeypatch, tmp_path) -> None:
    from httpx import ASGITransport, AsyncClient

    from domovoi.main import app as core_app

    a = _original(tmp_path)
    dn.set_for_tests(HOUSE_A)
    dn._STATE.found_copy, dn._STATE.found_copy_from, dn._STATE.found_copy_iid = True, str(a), HOUSE_A
    install_fake_db(monkeypatch, admin=True, sessions={"admin-token"})
    async with AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False),
                           base_url="http://test") as c:
        r = await c.get("/v1/admin/docker-names/copy", headers=bearer("admin-token"))
        assert r.json()["original_here"] is True and r.json()["can_clear"] is False
        r = await c.post("/v1/admin/docker-names/copy/clear", headers=bearer("admin-token"))
        assert r.status_code == 409 and "still in" in r.json()["detail"]
    assert dn._STATE.found_copy is True


def test_the_card_is_only_drawn_when_the_house_is_marked() -> None:
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "web" / "static" / "health.jsx").read_text(encoding="utf-8")
    assert "if (!done && !(d && d.marked)) return null;" in src
    assert "{admin && !viewer.unclaimed && <HealthHouseNowCard/>}" in src
    assert "if the other copy is still running somewhere, both would use the same plugin servers".lower() \
        in src.lower().replace("\\n", " ")
    # A folder Domovoi can't look into: its own line, and no button.
    assert 'data-house-now="cant-look"' in src and "const still = !!(d && d.original_here === true) && !cantLook;" in src
    assert src.index('data-house-now="cant-look"') < src.index('data-house-now-action="clear"')
