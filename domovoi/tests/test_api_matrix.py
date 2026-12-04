"""tests/functional/api_matrix.py: the route x caller runner.

Files only. Every HTTP call goes to a fake house (a function), never a
real core: the verdict rules, the skip marks, the caller setup and the
outputs are checked against it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SUITE = REPO_ROOT / "tests" / "functional"


@pytest.fixture(scope="module")
def am():
    sys.path.insert(0, str(SUITE))
    try:
        spec = importlib.util.spec_from_file_location("functional_api_matrix", SUITE / "api_matrix.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        sys.modules[spec.name] = module          # dataclasses look their module up
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SUITE))
    yield module
    sys.modules.pop("functional_api_matrix", None)


def _item(method: str, path: str, auth: str, *, area: str = "widgets", dep: str | None = None,
          gate_in: str | None = None, service: str = "web dashboard", kind: str = "api") -> dict:
    core = service == "core"
    key = f"{kind}:{'core:' if core else ''}{'' if kind == 'ws' else method + ' '}{path}"
    d = {"method": method, "path": path, "auth": auth, "service": service, "area": area,
         "area_title": area.title()}
    if dep is not None:
        d["dep_auth"] = dep
    if gate_in is not None:
        d["gate_in"] = gate_in
    return {"key": key, "kind": kind, "board": "api", "title": key, "source": "x.py:1",
            "area": area, "details": d}


def _route(am, *a, **k):
    return am.route_of(_item(*a, **k))


# ---------------------------------------------------------------------------
# Verdicts


def test_a_dependency_gate_is_proven_passed_by_a_404_or_422(am) -> None:
    r = _route(am, "DELETE", "/api/widgets/{wid}", "admin")       # old inventory: dep = tier
    assert r.dep_auth == "admin" and r.gate_in == "dependency"
    assert am.judge(r, "signed out", 200)[0] == "OPEN-GAP"
    assert am.judge(r, "signed out", 401)[0] == "OK"
    assert am.judge(r, "paired device", 403)[0] == "OK"
    assert am.judge(r, "member", 422, "field required")[0] == "OPEN-GAP"
    assert am.judge(r, "wrong token", 404, "no such widget")[0] == "OPEN-GAP"
    assert am.judge(r, "wrong token", 409, "busy")[0] == "OPEN-GAP"
    assert am.judge(r, "signed out", 404, "Not Found")[0] == "OK"          # the router: no route
    assert am.judge(r, "signed out", 405)[0] == "OK"
    assert am.judge(r, "signed out", 429)[0] == "OK"
    assert am.judge(r, "admin", 401)[0] == "TOO-STRICT"
    assert am.judge(r, "admin", 403)[0] == "TOO-STRICT"
    assert am.judge(r, "admin", 404, "no such widget")[0] == "OK"
    assert am.judge(r, "admin", 500)[0] == "SERVER-ERROR"
    assert am.judge(r, "admin", 0, "refused")[0] == "NO-ANSWER"


def test_a_handler_or_core_gate_counts_only_a_2xx(am) -> None:
    r = _route(am, "DELETE", "/api/auth/phone-grants/{grant_id}", "admin", dep="public", gate_in="handler")
    assert am.judge(r, "signed out", 422)[0] == "OK"
    assert am.judge(r, "signed out", 404, "no such phone grant")[0] == "OK"
    assert am.judge(r, "signed out", 200)[0] == "OPEN-GAP"
    assert am.judge(r, "admin", 401)[0] == "TOO-STRICT"
    proxy = _route(am, "POST", "/api/plugins/{slug}/enable", "admin", dep="public", gate_in="core")
    assert am.judge(proxy, "paired device", 404, "plugin not found")[0] == "OK"
    # A read dependency under an admin check in the handler: the dependency
    # proves only what it gates.
    mixed = _route(am, "POST", "/api/files/x", "admin", dep="read", gate_in="handler")
    assert am.judge(mixed, "paired device", 422)[0] == "OK"
    assert am.judge(mixed, "signed out", 422)[0] == "OPEN-GAP"


def test_ambiguous_scoped_and_body_credential_cells(am) -> None:
    guest = _route(am, "POST", "/api/music/pause/{room_id}", "guest")
    assert am.judge(guest, "signed out", 200)[0] == "OK"
    assert am.judge(guest, "wrong token", 200)[0] == "OPEN-GAP"
    member = _route(am, "GET", "/api/chat/threads/{tid}", "member")
    assert am.judge(member, "paired device", 200)[0] == "OK"
    assert am.judge(member, "paired device", 403)[0] == "OK"
    assert am.judge(member, "member", 403)[0] == "OK"                       # whose data
    assert am.judge(member, "member", 401)[0] == "TOO-STRICT"
    login = _route(am, "POST", "/api/auth/login", "public")
    assert am.judge(login, "admin", 401)[0] == "OK"
    status = _route(am, "GET", "/api/auth/status", "public")
    assert am.judge(status, "signed out", 401)[0] == "TOO-STRICT"
    secret = _route(am, "POST", "/api/away/bridge", "secret")
    assert am.judge(secret, "admin", 200)[0] == "OPEN-GAP"
    assert am.judge(secret, "admin", 401)[0] == "OK"
    handler = _route(am, "GET", "/ws/x", "handler")
    assert am.judge(handler, "signed out", 200)[0] == "OK"
    plug = _route(am, "GET", "/plugins/{slug}/static/{path:path}", "read")
    assert am.judge(plug, "signed out", 404, "plugin not enabled")[0] == "OK"


def test_skip_marks_and_credential_routes(am) -> None:
    def marks(method, path, auth="admin", **k):
        return _route(am, method, path, auth, **k).marks

    assert marks("POST", "/api/models/pull") == ["EGRESS"]
    assert marks("GET", "/api/models/catalog") == ["EGRESS"]
    assert marks("POST", "/v1/admin/version/check", service="core") == ["EGRESS"]
    assert marks("POST", "/api/plugins/install") == ["EGRESS"]
    assert marks("POST", "/api/satellites/android-app/fetch") == ["EGRESS"]
    assert marks("GET", "/api/music/library/{track_id}/lyrics") == ["EGRESS"]
    assert marks("POST", "/api/calendar/sources") == ["EGRESS"]
    assert "EGRESS" in marks("GET", "/api/friend-houses/friends")
    assert marks("POST", "/api/friend-houses/invites") == ["FIXED-CONTAINER", "EGRESS"]
    assert marks("POST", "/api/containers/mpd-image/rebuild") == ["FIXED-CONTAINER"]
    assert marks("POST", "/api/wake-words/{wake_word_id}/train") == ["FIXED-CONTAINER"]
    assert marks("POST", "/api/config/core/restart") == ["DESTRUCTIVE"]
    assert "DESTRUCTIVE" in marks("POST", "/api/config/version/restart")
    assert marks("POST", "/v1/admin/backup/restore", service="core") == ["DESTRUCTIVE"]
    assert marks("POST", "/api/voice-history/delete-all") == ["DESTRUCTIVE"]
    assert marks("GET", "/api/config/core/restart", "read") == []          # a status read
    assert marks("GET", "/api/rooms", "read") == []
    assert marks("GET", "/ws/events", "handler", kind="ws") == ["WEBSOCKET"]
    for path in ("/api/auth/logout", "/api/auth/password", "/api/auth/device-token/rotate"):
        assert _route(am, "POST", path, "admin").credential, path
    assert not _route(am, "GET", "/api/auth/device-token", "admin").credential
    assert am.fill_path("/api/x/{room_id}/y/{slug}/{path:path}") == \
        "/api/x/987654321/y/matrix-none/matrix-none/none.txt"


def test_selection_and_first_check(am) -> None:
    items = [_item("DELETE", "/api/auth/phone-grants/{grant_id}", "public", area="auth"),
             _item("GET", "/api/auth/device-token", "admin", area="auth"),
             _item("GET", "/api/rooms", "public", area="rooms"),
             _item("GET", "/v1/admin/auth/x", "public", area="core:admin/auth", service="core"),
             {"key": "page:#x", "kind": "page", "details": {}}]
    fc = am.select(items, first_check="auth-public")
    assert [r.key for r in fc] == ["api:DELETE /api/auth/phone-grants/{grant_id}", "api:core:GET /v1/admin/auth/x"]
    assert [r.key for r in am.select(items, areas=["rooms"])] == ["api:GET /api/rooms"]
    assert [r.key for r in am.select(items, route_filter=r"^GET /api/auth")] == ["api:GET /api/auth/device-token"]
    floor = am.observed_floor
    assert floor({"signed out": {"status": 401}, "admin": {"status": 404}}) == "admin"
    assert floor({"signed out": {"status": 422}, "admin": {"status": 422}}) is None
    assert floor({"signed out": {"status": 200}}) == "signed out"


# ---------------------------------------------------------------------------
# A whole run against a fake house


class FakeHouse:
    """Just enough of a house: one admin bearer, one household token, a
    device-key registry and the people self-add switch. Each route answers
    by its own rule (see ROUTES)."""

    ADMIN = "admin-bearer"
    DEVICE = "household-token"

    def __init__(self, am) -> None:
        self.am = am
        self.calls: list[tuple[str, str, str]] = []
        self.self_add = False
        self.keys: dict[str, str] = {}
        self.owner: dict[str, int] = {}
        self.device_token = self.DEVICE

    def who(self, h: dict) -> str:
        auth = h.get("Authorization", "")
        if auth == f"Bearer {self.ADMIN}":
            return "admin"
        if h.get("X-Device-Token") == self.device_token:
            dev = h.get("X-Domovoi-Device-Id")
            if dev and self.keys.get(dev) == h.get("X-Domovoi-Device-Key") and dev in self.owner:
                return "member"
            return "device"
        return "nobody"

    def __call__(self, method: str, url: str, headers: dict, body: bytes | None):
        u = urlsplit(url)
        assert u.hostname == "127.0.0.1", url
        assert headers.get("X-Requested-With") == "XMLHttpRequest"
        who = self.who(headers)
        self.calls.append((who, method, u.path))
        payload = json.loads(body) if body else None
        A = self.answer
        p, m = u.path, method
        if p == "/api/auth/status":
            return A(200, body={"authenticated": who == "admin"})
        if p == "/api/rooms":
            return A(200) if who != "nobody" else A(401, "device token required")
        if p == "/api/devices/register":
            dev = payload["device_id"]
            self.keys[dev] = "key-" + dev
            return A(200, body={"device_id": dev, "device_key": self.keys[dev]})
        if p == "/api/people/self-add":
            if m == "GET":
                return A(200, body={"on": self.self_add})
            if who != "admin":
                return A(401, "admin")
            self.self_add = payload["on"]
            return A(200, body={"on": self.self_add})
        if p.endswith("/claim-requests") and m == "POST":
            dev = p.split("/")[3]
            if not self.self_add:
                return A(403, "needs admin")
            self.owner[dev] = 77
            return A(201, body={"person_id": 77, "device": {"owner_person_id": 77}})
        # The routes under test.
        if p == "/api/widgets":                       # admin dependency, correct
            return A(200) if who == "admin" else A(401, "admin")
        if p.startswith("/api/widgets/"):             # admin tier, but devices get in: a gap
            return A(404, "no such widget") if who != "nobody" else A(401, "no")
        if p == "/api/gizmos":                        # read tier, refuses the member: too strict
            return A(200) if who in ("device", "admin") else A(403, "no")
        if p == "/api/boom":
            return A(500, "boom")
        if p == "/api/auth/device-token/rotate":      # rotates for anyone: the gap that ends the run
            self.device_token = "rotated"
            return A(200)
        return A(404, "Not Found")

    def answer(self, status: int, detail: str = "", body: object = None):
        return self.am.Answer(status, detail, body if body is not None else {"detail": detail})


@pytest.fixture()
def house(am):
    return FakeHouse(am)


def _run(am, house):
    run = am.Run(web_url="http://127.0.0.1:7300", core_url="http://127.0.0.1:7304",
                 admin_token=FakeHouse.ADMIN, device_token=FakeHouse.DEVICE)
    return am.Matrix(run, house, log=lambda s: None)


INV = {"sha": "d" * 40, "items": [
    _item("GET", "/api/widgets", "admin"),
    _item("DELETE", "/api/widgets/{wid}", "admin"),
    _item("GET", "/api/gizmos", "read", area="gizmos"),
    _item("POST", "/api/boom", "read", area="gizmos"),
    _item("POST", "/api/models/pull", "admin", area="models"),
    _item("GET", "/ws/events", "handler", area="events", kind="ws"),
]}


def test_a_run_against_a_fake_house(am, house, tmp_path) -> None:
    m = _run(am, house)
    m.setup_callers()
    assert m.callers["member"]["available"] and m.callers["member"]["person_id"] == 77
    assert house.self_add is False                       # put back as it was
    routes = am.select(INV["items"])
    done = m.run_all(routes)
    assert done["aborted"] is None
    cells = done["cells"]
    w = cells["api:GET /api/widgets"]
    assert {c: v["verdict"] for c, v in w.items()} == {c: "OK" for c in am.CALLERS}
    gap = cells["api:DELETE /api/widgets/{wid}"]
    assert gap["paired device"]["verdict"] == "OPEN-GAP" and gap["member"]["verdict"] == "OPEN-GAP"
    assert gap["signed out"]["verdict"] == "OK" and gap["admin"]["verdict"] == "OK"
    assert cells["api:GET /api/gizmos"]["member"]["verdict"] == "TOO-STRICT"
    assert cells["api:POST /api/boom"]["admin"]["verdict"] == "SERVER-ERROR"
    assert cells["api:POST /api/models/pull"] == {} and cells["ws:/ws/events"] == {}
    sent = [p for _w, _m, p in house.calls]
    assert "/api/models/pull" not in sent and "/ws/events" not in sent
    # The wrong token goes after every other caller.
    sent_as = [w for w, _m, p in house.calls if p.startswith(("/api/widgets", "/api/gizmos", "/api/boom"))]
    assert sent_as.count("nobody") == 8                  # signed out x4, then wrong token x4

    results = am.build_results(routes, cells, m.callers, {"sha": INV["sha"], "generated": "2026-12-04T00:00:00",
                                                           "aborted": None})
    by_key = {r["key"]: r for r in results["routes"]}
    assert by_key["api:DELETE /api/widgets/{wid}"]["verdict"] == "OPEN-GAP"
    assert by_key["api:POST /api/models/pull"]["verdict"] == "SKIP"
    assert by_key["api:POST /api/models/pull"]["marks"] == ["EGRESS"]
    a = results["areas"]
    assert (a["widgets"]["routes"], a["widgets"]["tested"], a["widgets"]["gaps"]) == (2, 2, 1)
    assert (a["gizmos"]["too_strict"], a["gizmos"]["server_errors"]) == (1, 1)
    assert a["models"]["skipped_by"] == {"EGRESS": 1} and a["events"]["skipped_by"] == {"WEBSOCKET": 1}
    items = am.fail_items(results)
    assert items["widgets"]["covers"] == "area:widgets"
    assert items["widgets"]["items"] == [
        "FAIL OPEN-GAP · DELETE /api/widgets/{wid} · paired device 404, member 404 (tier admin)"
        " ⟦api:DELETE /api/widgets/{wid}⟧"]
    assert len(items["gizmos"]["items"]) == 2 and items["models"]["items"] == []
    assert "1 open gap" in items["widgets"]["summary"] and "skipped (EGRESS 1)" in items["models"]["summary"]
    text = am.summary_text(results)
    assert "widgets" in text and "OPEN-GAP 1" in text


def test_a_credential_route_runs_last_and_never_as_the_admin(am, house) -> None:
    m = _run(am, house)
    m.setup_callers()
    inv = [_item("POST", "/api/auth/device-token/rotate", "admin", area="auth"),
           _item("GET", "/api/widgets", "admin")]
    routes = am.select(inv)
    jobs = m.plan(routes)
    assert jobs[-1][0].path == "/api/auth/device-token/rotate"
    assert all(c != "admin" for r, c in jobs if r.credential)
    done = m.run_all(routes)
    # The signed-out caller rotated the household token: a gap, and the run
    # stops there instead of reading every later refusal as too strict.
    rot = done["cells"]["api:POST /api/auth/device-token/rotate"]
    assert rot["signed out"]["verdict"] == "OPEN-GAP"
    assert done["aborted"]["after"] == "api:POST /api/auth/device-token/rotate"
    assert "household token" in done["aborted"]["why"]


def test_main_plan_only_and_a_run_with_an_injected_transport(am, house, tmp_path) -> None:
    inv = tmp_path / "inventory.json"
    inv.write_text(json.dumps(INV), encoding="utf-8")
    out = tmp_path / "out"
    assert am.main(["--inventory", str(inv), "--plan-only", "-o", str(out)]) == 0
    assert house.calls == []
    plan = json.loads((out / "matrix-results.json").read_text(encoding="utf-8"))
    assert plan["verdict_counts"] == {"NOT-RUN": 4, "SKIP": 2}

    cur = tmp_path / "current.json"
    cur.write_text(json.dumps({"web_url": "http://127.0.0.1:7300", "core_url": "http://127.0.0.1:7304",
                               "admin_token": FakeHouse.ADMIN, "device_token": FakeHouse.DEVICE}),
                   encoding="utf-8")
    assert am.main(["--inventory", str(inv), "--current", str(cur), "--area", "widgets", "-o", str(out)],
                   transport=house) == 0
    res = json.loads((out / "matrix-results.json").read_text(encoding="utf-8"))
    assert {r["key"] for r in res["routes"]} == {"api:GET /api/widgets", "api:DELETE /api/widgets/{wid}"}
    assert (out / "matrix-summary.txt").exists() and (out / "fail-items.json").exists()

    cur.write_text(json.dumps({"web_url": "http://192.168.1.20:7300", "core_url": "http://127.0.0.1:7304",
                               "admin_token": "x"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="loopback"):
        am.main(["--inventory", str(inv), "--current", str(cur), "-o", str(out)], transport=house)
    cur.write_text(json.dumps({"web_url": "http://127.0.0.1:7300"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="with-core"):
        am.main(["--inventory", str(inv), "--current", str(cur), "-o", str(out)], transport=house)


def test_first_check_findings(am) -> None:
    routes = am.select([_item("DELETE", "/api/auth/phone-grants/{grant_id}", "public", area="auth"),
                        _item("GET", "/api/auth/status", "public", area="auth"),
                        _item("POST", "/api/auth/password", "public", area="auth")],
                       first_check="auth-public")
    cells = {
        "api:DELETE /api/auth/phone-grants/{grant_id}": {
            "signed out": {"status": 401, "verdict": "TOO-STRICT"}, "wrong token": {"status": 401, "verdict": "TOO-STRICT"},
            "paired device": {"status": 401, "verdict": "TOO-STRICT"}, "member": {"status": 401, "verdict": "TOO-STRICT"},
            "admin": {"status": 404, "verdict": "OK"}},
        "api:GET /api/auth/status": {c: {"status": 200, "verdict": "OK"} for c in am.CALLERS},
        "api:POST /api/auth/password": {c: {"status": 422, "verdict": "OK"} for c in am.CALLERS},
    }
    res = am.build_results(routes, cells, {}, {"sha": "e" * 40, "generated": "x", "aborted": None},
                           first_check="auth-public")
    f = {r["path"]: (r["observed"], r["finding"]) for r in res["routes"]}
    assert f["/api/auth/phone-grants/{grant_id}"][0] == "admin"
    assert f["/api/auth/phone-grants/{grant_id}"][1].startswith("TIERING")
    assert f["/api/auth/status"][1].startswith("OPEN")
    assert f["/api/auth/password"][1].startswith("UNREAD")
    assert "First check" in am.summary_text(res)


def test_the_runner_names_no_board_and_no_private_plugin() -> None:
    text = (SUITE / "api_matrix.py").read_text(encoding="utf-8")
    assert "trello" not in text.lower() and "ari:cloud" not in text
    assert not __import__("re").search(r"\b[0-9a-f]{24}\b", text)       # a board / card / list id
