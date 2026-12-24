"""Recipes and cooking mode (1.6.0, plan item 6).

* the library (domovoi/recipes/store.py): checks, search, names;
* "add from a link" (domovoi/recipes/fetch.py): every fetch goes to a fake
  transport (never the internet), names resolve to a fixed public address,
  and the internet answer, private addresses, redirects, sizes and errors
  are each refused the house's way;
* the routes: core ``/v1/recipes``, web ``/api/recipes`` and their tiers;
* cooking in a room (domovoi/handlers/cooking.py) through the real router:
  starting, the steps, the timer offer, ingredients, "how much", stopping,
  typed chat the same, and nothing taken from anybody outside a session;
* the room's screen: the ``room_display`` frame's ``cooking`` part.
"""

from __future__ import annotations

import ipaddress
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from domovoi import egress, net_safety
from domovoi.models import Context, Intent
from domovoi.recipes import cooking, fetch, store
from domovoi.tests.auth_testkit import COOKIE, HEADER, bearer, install_fake_db
from domovoi.tests.conftest import fast_path_winner, requires_db

FIX = Path(__file__).with_name("fixtures") / "recipes"
DEVICE_TOKEN = "d3v1ce-t0ken"
ADMIN_TOKEN = "admin-session-token"
DEVICE = {HEADER: DEVICE_TOKEN}
BROWSER = {"X-Requested-With": "XMLHttpRequest"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64

BANANA = {
    "title": "Banana bread", "servings": "1 loaf",
    "ingredients": ["3 ripe bananas", "2 cups flour", "1 egg", "1 teaspoon baking soda", "1/2 cup sugar"],
    "steps": [
        {"text": "Preheat the oven and butter a loaf pan.", "section": None},
        {"text": "Mash the bananas and mix in everything else.", "section": "Batter"},
        {"text": "Bake for 55 minutes, until a skewer comes out clean.", "section": "Bake"},
    ],
}


# ─── voice: the words it owns, and the ones it never takes ─────────────────

OURS = ["let's cook banana bread", "lets cook the chili", "let's start cooking pancakes", "start cooking soup",
        "help me cook lasagna", "i want to cook risotto", "stop cooking", "let's cook", "we're done cooking",
        "i'm done cooking", "i am finished cooking", "i'm all done cooking"]
NOT_OURS = {
    "next": "music", "go back": "music", "what's next": "music", "repeat that": "repeat",
    "how much flour do i need for a cake": None, "what are the ingredients": None, "step 3": None,
    "what's cooking": None, "how much time left on the timer": "timer", "set a timer for 10 minutes": "timer",
    "add flour to the shopping list": "lists",
}


@pytest.mark.parametrize("phrase", OURS)
def test_cooking_owns_its_starts(phrase):
    assert fast_path_winner(phrase) == "cooking"


@pytest.mark.parametrize(("phrase", "owner"), sorted(NOT_OURS.items()))
def test_outside_a_session_nothing_is_taken(phrase, owner):
    assert fast_path_winner(phrase) == owner


def test_the_session_words_need_a_session():
    from domovoi.handlers.cooking import session_fast_path

    ctx = Context(room_id="kitchen")
    assert session_fast_path("next", ctx) is None
    cooking.start("room:kitchen", {"id": 1, **BANANA}, room_id="kitchen")
    hit = session_fast_path("next", ctx)
    assert hit is not None and hit[0].name == "cooking"
    # Another room, and the timer's own question, are not the session's.
    assert session_fast_path("next", Context(room_id="garage")) is None
    assert session_fast_path("how much time is left on the timer", ctx) is None
    assert session_fast_path("how many minutes", ctx) is None
    assert session_fast_path("play some jazz", ctx) is None
    assert session_fast_path("how much flour", ctx)[2].group("what") == "flour"
    assert session_fast_path("i'm done cooking", ctx) is not None


def test_ingredient_lines():
    from domovoi.handlers.cooking import ingredient_lines

    lines = ["2 cups all-purpose flour", "1 cup whole wheat flour", "3 eggs", "1 tbsp olive oil", "salt"]
    assert ingredient_lines(lines, "flour") == lines[:2]
    assert ingredient_lines(lines, "whole wheat flour") == ["1 cup whole wheat flour"]
    assert ingredient_lines(lines, "egg") == ["3 eggs"]
    assert ingredient_lines(lines, "the olive oil") == ["1 tbsp olive oil"]
    assert ingredient_lines(lines, "butter") == []


def test_sessions_end_when_idle():
    t = [1000.0]
    clock = lambda: t[0]  # noqa: E731
    cooking.start("room:kitchen", {"id": 1, **BANANA}, room_id="kitchen", clock=clock)
    assert cooking.get("room:kitchen", clock=clock) is not None
    t[0] += cooking.IDLE_SEC + 1
    assert cooking.get("room:kitchen", clock=clock) is None
    assert not cooking.active("room:kitchen")


def test_the_frame_part_matches_the_fixture_the_apps_read():
    import json

    frames = json.loads((Path(__file__).resolve().parents[2] / "docs" / "uml" / "satellite-fixtures.json")
                        .read_text(encoding="utf-8"))["room_display_frames"]
    assert cooking.frame_part("kitchen") is None
    cooking.start("room:kitchen", {"id": 7, **BANANA}, room_id="kitchen")
    part = cooking.frame_part("kitchen")
    assert list(part) == frames["cooking_keys"] == list(frames["cooking_sample"])
    assert part["step"] == 1 and part["of"] == 3 and part["title"] == "Banana bread"
    # A chat's session is no room's screen.
    cooking.start("chat:abc", {"id": 7, **BANANA}, room_id=None)
    assert cooking.frame_part("abc") is None


def test_the_frame_changes_with_the_step():
    from domovoi import room_display

    a = {"type": "room_display", "sent_at_ms": 0, "now_playing": None, "timers": [], "ringing": None,
         "media": None, "guest_wifi": None, "cooking": None}
    b = dict(a, cooking={"recipe_id": 1, "title": "x", "step": 1, "of": 3, "text": "Mix.", "section": None})
    c = dict(a, cooking={**b["cooking"], "step": 2, "text": "Bake."})
    assert room_display.differs(a, b) and room_display.differs(b, c) and not room_display.differs(c, dict(c))


@pytest.mark.asyncio
async def test_build_frame_carries_the_step(monkeypatch):
    from domovoi import room_display as rd

    async def nothing(*a, **k):
        return None

    async def no_timers(*a, **k):
        return []

    @asynccontextmanager
    async def fake_scope():
        yield object()

    monkeypatch.setattr("domovoi.db.session.session_scope", fake_scope)
    monkeypatch.setattr(rd, "now_playing", nothing)
    monkeypatch.setattr(rd, "timers", no_timers)
    monkeypatch.setattr(rd, "ringing", nothing)
    frame = await rd.build_frame("kitchen", mono_ms=lambda: 5)
    assert frame["cooking"] is None
    cooking.start("room:kitchen", {"id": 7, **BANANA}, room_id="kitchen")
    frame = await rd.build_frame("kitchen", mono_ms=lambda: 6)
    assert frame["cooking"]["text"] == BANANA["steps"][0]["text"]


# ─── the library ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(("fields", "code"), [
    ({"title": "", "steps": ["x"]}, "recipe_invalid"),
    ({"title": "x"}, "recipe_empty"),
    ({"title": "x" * 201, "steps": ["x"]}, "recipe_too_long"),
    ({"title": "x", "steps": ["a"] * 201}, "recipe_too_long"),
    ({"title": "x", "steps": ["a"], "source_url": "javascript:alert(1)"}, "recipe_invalid"),
    ({"title": "x", "steps": ["a"], "source_url": "https://user:pw@site.example/r"}, "recipe_invalid"),
    ({"title": "x", "steps": ["a"], "prep_s": "soon"}, "recipe_invalid"),
    ({"title": "x", "steps": [{"text": 5}]}, "recipe_invalid"),
])
def test_what_a_recipe_may_hold(fields, code):
    with pytest.raises(store.RecipeError) as e:
        store.clean_fields(fields)
    assert e.value.code == code


def test_fields_are_cleaned_and_attributed():
    f = store.clean_fields({"title": "  Toast\x00 ", "ingredients": ["bread", "  "], "steps": ["Toast <b>it</b>."],
                            "source_url": "https://www.toast.example/r", "notes": "line one\nline two"})
    assert f["title"] == "Toast" and f["ingredients"] == ["bread"]
    assert f["steps"] == [{"text": "Toast it.", "section": None}]
    assert f["site_name"] == "toast.example" and f["notes"] == "line one\nline two"


def test_names_and_pictures():
    assert store.name_key("The Banana Bread recipe") == "bananabread"
    assert store.spoken_key("my Grandma's Pea-Soup") == "grandma s pea soup"
    assert store.sniff_image(PNG) == "image/png"
    assert store.sniff_image(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert store.sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert store.sniff_image(b"<svg onload=alert(1)>") is None
    assert store.sniff_image(b"<html>") is None


@requires_db
@pytest.mark.asyncio
async def test_saved_searched_changed_found_and_deleted(db_session):
    a = await store.create_recipe(db_session, BANANA)
    b = await store.create_recipe(db_session, {"title": "Pea soup", "ingredients": ["peas", "1 onion"],
                                               "steps": ["Simmer."], "source_url": "https://soup.example/p"},
                                  image=PNG, image_type="image/png")
    c = await store.create_recipe(db_session, {"title": "Bad picture", "steps": ["x"]}, image=b"<svg/>",
                              image_type="image/svg+xml")
    rows, total = await store.list_recipes(db_session)
    assert total == 3 and {r["title"] for r in rows} == {"Banana bread", "Pea soup", "Bad picture"}
    assert next(r for r in rows if r["title"] == "Bad picture")["has_image"] is False
    rows, total = await store.list_recipes(db_session, q="onion")
    assert total == 1 and rows[0]["id"] == b["id"]
    rows, _ = await store.list_recipes(db_session, q="soup.example")
    assert [r["id"] for r in rows] == [b["id"]]
    assert (await store.list_recipes(db_session, q="100%_"))[1] == 0
    assert await store.image_of(db_session, b["id"]) == (PNG, "image/png")
    assert b["site_name"] == "soup.example"
    changed = await store.update_recipe(db_session, a["id"], {"title": "Best banana bread", "servings": "2 loaves"})
    assert changed["title"] == "Best banana bread" and changed["ingredients"] == BANANA["ingredients"]
    with pytest.raises(store.RecipeError):
        await store.update_recipe(db_session, a["id"], {"ingredients": [], "steps": []})
    assert await store.update_recipe(db_session, 9999, {"title": "x"}) is None
    # The web editor sends every field; with no link that is source_url AND site_name
    # both empty, which once built "site_name = :site_name, site_name = NULL" (PATCH 500).
    again = await store.update_recipe(db_session, a["id"], {"servings": "3 loaves", "source_url": None,
                                                            "site_name": None})
    assert again["servings"] == "3 loaves" and again["site_name"] is None
    linkless = await store.update_recipe(db_session, c["id"], {"source_url": None, "site_name": "soup.example"})
    assert linkless["source_url"] is None and linkless["site_name"] is None
    # Names, as voice says them.
    assert [r["id"] for r in await store.find_by_name(db_session, "the best banana bread")] == [a["id"]]
    assert [r["id"] for r in await store.find_by_name(db_session, "banana bread")] == [a["id"]]
    assert [r["id"] for r in await store.find_by_name(db_session, "pea soop")] == [b["id"]]
    assert await store.find_by_name(db_session, "lasagna") == []
    assert await store.delete_recipe(db_session, a["id"])
    assert not await store.delete_recipe(db_session, a["id"])
    assert await store.find_by_source(db_session, "https://soup.example/p") is not None


# ─── add from a link: the fake internet ────────────────────────────────────


class FakeWeb:
    def __init__(self) -> None:
        self.sent: list[httpx.Request] = []
        self.pages: dict[str, httpx.Response] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        host = (request.headers.get("host") or "").split(":")[0]
        key = f"{host}{request.url.path}"
        if key in self.pages:
            r = self.pages[key]
            return httpx.Response(r.status_code, headers=r.headers, content=r.content)
        return httpx.Response(404, text="no")


@pytest.fixture
def web(monkeypatch):
    fake = FakeWeb()
    monkeypatch.setattr(fetch, "TRANSPORT", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(net_safety, "resolve_host", lambda host: [ipaddress.ip_address("93.184.216.34")])
    fetch_page = (FIX / "blog_graph.html").read_bytes()
    fake.pages["sambakes.example/banana-bread/"] = httpx.Response(
        200, headers={"content-type": "text/html; charset=utf-8"}, content=fetch_page)
    fake.pages["sambakes.example/wp-content/uploads/banana-bread.jpg"] = httpx.Response(
        200, headers={"content-type": "image/jpeg"}, content=b"\xff\xd8\xff\xe0" + b"j" * 100)
    fake.pages["tips.example/x"] = httpx.Response(
        200, headers={"content-type": "text/html"}, content=(FIX / "no_recipe.html").read_bytes())
    fake.pages["tips.example/pdf"] = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    fake.pages["tips.example/gone"] = httpx.Response(410, headers={"content-type": "text/html"}, content=b"gone")
    fake.pages["tips.example/hop"] = httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})
    fake.pages["tips.example/big"] = httpx.Response(
        200, headers={"content-type": "text/html", "content-length": str(fetch.PAGE_MAX_BYTES + 1)}, content=b"x")
    with egress.override_policy("always"):
        yield fake


@pytest.mark.asyncio
async def test_a_page_is_read_and_attributed(web):
    r = await fetch.read_recipe_page("https://sambakes.example/banana-bread/")
    assert r.title == "Easy Banana Bread" and r.site_name == "Sam Bakes"
    assert r.source_url == "https://sambakes.example/banana-bread/"
    sent = web.sent[-1]
    assert sent.headers["user-agent"].startswith("Domovoi") and "cookie" not in sent.headers
    assert await fetch.fetch_image(r.image_url) == (b"\xff\xd8\xff\xe0" + b"j" * 100, "image/jpeg")


@pytest.mark.asyncio
@pytest.mark.parametrize(("url", "code"), [
    ("https://tips.example/x", "no_recipe"),
    ("https://tips.example/pdf", "no_recipe"),
    ("https://tips.example/gone", "recipe_page_error"),
    ("https://tips.example/hop", "recipe_link_not_public"),
    ("https://tips.example/big", "recipe_page_too_large"),
    ("https://tips.example/missing-host-404", "recipe_page_error"),
    ("ftp://tips.example/x", "recipe_link_bad"),
    ("https://me:secret@tips.example/x", "recipe_link_bad"),
    ("not a link", "recipe_link_bad"),
])
async def test_what_a_link_can_be_refused_for(web, url, code):
    with pytest.raises(fetch.RecipeImportError) as e:
        await fetch.read_recipe_page(url)
    assert e.value.code == code
    if code == "no_recipe":
        assert e.value.message == "I couldn't find a recipe on that page."


@pytest.mark.asyncio
async def test_a_private_address_is_never_asked(web, monkeypatch):
    monkeypatch.setattr(net_safety, "resolve_host", lambda host: [ipaddress.ip_address("192.168.1.20")])
    before = len(web.sent)
    with pytest.raises(fetch.RecipeImportError) as e:
        await fetch.read_recipe_page("https://router.example/recipe")
    assert e.value.code == "recipe_link_not_public" and len(web.sent) == before
    with pytest.raises(fetch.RecipeImportError):
        await fetch.read_recipe_page("http://127.0.0.1:6370/v1/admin")
    assert len(web.sent) == before


@pytest.mark.asyncio
async def test_no_internet_means_no_request(web):
    before = len(web.sent)
    with egress.override_policy("never"):
        with pytest.raises(egress.InternetTurnedOff):
            await fetch.read_recipe_page("https://sambakes.example/banana-bread/")
        assert await fetch.fetch_image("https://sambakes.example/wp-content/uploads/banana-bread.jpg") is None
    assert len(web.sent) == before


@pytest.mark.asyncio
async def test_a_picture_that_isnt_one_is_skipped(web):
    web.pages["sambakes.example/fake.jpg"] = httpx.Response(200, headers={"content-type": "image/jpeg"},
                                                           content=b"<svg onload=alert(1)/>")
    assert await fetch.fetch_image("https://sambakes.example/fake.jpg") is None
    assert await fetch.fetch_image("https://sambakes.example/nothing.jpg") is None
    assert await fetch.fetch_image(None) is None


@requires_db
@pytest.mark.asyncio
async def test_import_saves_once(db_session, web):
    row, outcome = await fetch.import_from_link("https://sambakes.example/banana-bread/")
    assert outcome == "added" and row["has_image"] and row["source_url"] == "https://sambakes.example/banana-bread/"
    n = len(web.sent)
    again, outcome = await fetch.import_from_link("https://sambakes.example/banana-bread/")
    assert outcome == "already" and again["id"] == row["id"] and len(web.sent) == n   # nothing fetched


# ─── routes ────────────────────────────────────────────────────────────────


def _core(headers=None) -> AsyncClient:
    from domovoi.main import app as core_app

    return AsyncClient(transport=ASGITransport(app=core_app, raise_app_exceptions=False), base_url="http://test",
                       headers=headers or {})


def _web(headers=None, *, raise_errors: bool = False, **kw) -> AsyncClient:
    from web.backend.main import app as web_app

    return AsyncClient(transport=ASGITransport(app=web_app, raise_app_exceptions=raise_errors),
                       base_url="http://test", headers={**BROWSER, **(headers or {})}, **kw)


@pytest.mark.asyncio
async def test_core_routes_need_the_household(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with _core() as c:
        assert (await c.post("/v1/recipes/import", json={"url": "https://x.example/"})).status_code == 401
        assert (await c.get("/v1/recipes/cooking/room/kitchen")).status_code == 401
        r = await c.get("/v1/recipes/cooking/room/kitchen", headers=DEVICE)
        assert r.status_code == 200 and r.json() == {"cooking": False, "step": None}
        cooking.start("room:kitchen", {"id": 3, **BANANA}, room_id="kitchen")
        r = await c.get("/v1/recipes/cooking/room/kitchen", headers=bearer(ADMIN_TOKEN))
        assert r.json()["cooking"] is True and r.json()["step"]["of"] == 3


@pytest.mark.asyncio
async def test_core_import_refusals(monkeypatch, web):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    from domovoi.db import session as db_session_module
    from domovoi.recipes import routes, store

    # No database here: an import asks it "saved already?" before anything
    # else, and that was a 500 wherever there is none.
    @asynccontextmanager
    async def no_db():
        yield None

    async def not_saved(_s, _url):
        return None

    monkeypatch.setattr(db_session_module, "session_scope", no_db)
    monkeypatch.setattr(store, "find_by_source", not_saved)
    routes.IMPORT_LIMITER.reset()
    async with _core(DEVICE) as c:
        r = await c.post("/v1/recipes/import", json={"url": "ftp://x.example/"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "recipe_link_bad"
        with egress.override_policy("never"):
            r = await c.post("/v1/recipes/import", json={"url": "https://sambakes.example/not-saved-yet/"})
        assert r.status_code == 409 and r.headers[egress.REFUSAL_HEADER] == egress.REFUSAL_VALUE
        for _ in range(routes.IMPORTS_PER_MINUTE):
            await c.post("/v1/recipes/import", json={"url": "ftp://x.example/"})
        r = await c.post("/v1/recipes/import", json={"url": "ftp://x.example/"})
        assert r.status_code == 429
    routes.IMPORT_LIMITER.reset()


WEB_WRITES = [
    ("POST", "/api/recipes", {"title": "x", "steps": [{"text": "y"}]}),
    ("POST", "/api/recipes/import", {"url": "https://x.example/"}),
    ("POST", "/api/recipes/parse-cooklang", {"text": "Boil @water{}."}),
    ("PATCH", "/api/recipes/1", {"title": "x"}),
    ("DELETE", "/api/recipes/1", None),
    ("DELETE", "/api/recipes/1/image", None),
]
WEB_READS = ["/api/recipes", "/api/recipes/1", "/api/recipes/1/image"]


class _Reached(Exception):
    pass


@pytest.fixture
def marked(monkeypatch):
    from web.backend.api import recipes as api

    @asynccontextmanager
    async def marker():
        raise _Reached()
        yield  # pragma: no cover

    async def post_admin(*a, **k):
        raise _Reached()

    monkeypatch.setattr(api, "session_scope", marker)
    monkeypatch.setattr(api, "post_admin", post_admin)


async def _send(method, path, body, headers=None, **kw):
    async with _web(headers, raise_errors=True, **kw) as c:
        try:
            r = await c.request(method, path, json=body)
        except _Reached:
            return "reached"
    return r.status_code


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "path", "body"), WEB_WRITES)
async def test_web_writes_are_the_household_tier(method, path, body, monkeypatch, marked):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    assert await _send(method, path, body) == 401
    assert await _send(method, path, body, cookies={COOKIE: ADMIN_TOKEN}) in (401, 403)
    if path == "/api/recipes/parse-cooklang":
        assert await _send(method, path, body, DEVICE) == 200          # nothing stored, nothing reached
    else:
        assert await _send(method, path, body, DEVICE) == "reached"
        assert await _send(method, path, body, bearer(ADMIN_TOKEN)) == "reached"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", WEB_READS)
async def test_web_reads_need_a_household_credential(path, monkeypatch, marked):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    assert await _send("GET", path, None) == 401
    assert await _send("GET", path, None, DEVICE) == "reached"


@pytest.mark.asyncio
async def test_web_cooklang_and_the_room_proxy(monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with _web(DEVICE) as c:
        r = await c.post("/api/recipes/parse-cooklang", json={"text": ">> title: Tea\n\nBoil @water{500%ml}."})
        assert r.status_code == 200 and r.json()["recipe"]["ingredients"] == ["500 ml water"]
        r = await c.post("/api/recipes/parse-cooklang", json={"text": "-- nothing"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "no_recipe"
    async with _web() as c:
        assert (await c.get("/api/satellites/kitchen/cooking")).status_code == 401


@requires_db
@pytest.mark.asyncio
async def test_web_library_round_trip(db_session, monkeypatch):
    install_fake_db(monkeypatch, admin=True, sessions={ADMIN_TOKEN}, device_token=DEVICE_TOKEN)
    async with _web(DEVICE) as c:
        r = await c.post("/api/recipes", json=BANANA)
        assert r.status_code == 201
        rid = r.json()["id"]
        assert "image" not in r.json() and r.json()["has_image"] is False
        r = await c.get("/api/recipes", params={"q": "banana"})
        assert r.json()["total"] == 1 and r.json()["recipes"][0]["step_count"] == 3
        r = await c.patch(f"/api/recipes/{rid}", json={"notes": "Use very ripe bananas."})
        assert r.status_code == 200 and r.json()["notes"] == "Use very ripe bananas."
        r = await c.patch(f"/api/recipes/{rid}", json={"source_url": "file:///etc/passwd"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "recipe_invalid"
        assert (await c.get(f"/api/recipes/{rid}/image")).status_code == 404
        await db_session.execute(text("UPDATE recipes SET image = :i, image_type = 'image/png' WHERE id = :id"),
                                 {"i": PNG, "id": rid})
        await db_session.commit()
        r = await c.get(f"/api/recipes/{rid}/image")
        assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
        assert r.headers["x-content-type-options"] == "nosniff"
        assert (await c.delete(f"/api/recipes/{rid}/image")).status_code == 204
        assert (await c.delete(f"/api/recipes/{rid}")).status_code == 204
        assert (await c.get(f"/api/recipes/{rid}")).status_code == 404


# ─── cooking through the router ────────────────────────────────────────────


@pytest_asyncio.fixture
async def kitchen(db_session):
    from domovoi.router import route

    await store.create_recipe(db_session, BANANA)
    await store.create_recipe(db_session, {"title": "Pea soup", "ingredients": ["peas"], "steps": ["Simmer."]})
    await db_session.commit()
    sessions: dict[str, object] = {}

    class _App:
        class state:  # noqa: N801
            pass

    async def say(utterance: str, room: str = "kitchen", *, typed: bool = False):
        key = f"{room}:{typed}"
        ctx = Context(room_id=room, session_id=sessions.get(key), online=True, app=_App(),
                      trigger="typed" if typed else None)
        resp = await route(Intent(transcript=utterance, room_id=room), ctx, db_session)
        sessions[key] = resp.session_id
        await db_session.commit()
        return resp

    say.db = db_session
    return say


@requires_db
@pytest.mark.asyncio
async def test_cooking_a_recipe_in_a_room(kitchen):
    r = await kitchen("let's cook banana bread")
    assert r.matched_handler == "cooking"
    assert r.text.startswith("Let's cook Banana bread.") and "Step 1 of 3: Preheat the oven" in r.text
    assert cooking.for_room("kitchen").index == 0
    r = await kitchen("next")
    assert r.matched_handler == "cooking" and "Step 2 of 3, Batter: Mash the bananas" in r.text
    r = await kitchen("what are the ingredients")
    assert "5 ingredients" in r.text and "3 ripe bananas" in r.text
    r = await kitchen("how much flour")
    assert r.text == "2 cups flour."
    r = await kitchen("how much butter do i need")
    assert "doesn't list butter" in r.text
    r = await kitchen("how many does it serve")
    assert r.text == "Banana bread makes 1 loaf."
    r = await kitchen("next")
    assert "Step 3 of 3, Bake: Bake for 55 minutes" in r.text and "That's the last step." in r.text
    assert r.text.endswith("Should I set a 55 minute timer? Say yes or no.") and r.expect_followup
    r = await kitchen("yes")
    assert r.text == "Timer set for 55 minutes, labeled Banana bread."
    row = (await kitchen.db.execute(text(
        "SELECT label, room_id, EXTRACT(EPOCH FROM expires_at - created_at) FROM timers"))).one()
    assert row[0] == "Banana bread" and row[1] == "kitchen" and int(row[2]) == 55 * 60
    r = await kitchen("next")
    assert "That was the last step" in r.text
    r = await kitchen("go back")
    assert "Step 2 of 3" in r.text
    r = await kitchen("step 1")
    assert "Step 1 of 3" in r.text
    r = await kitchen("repeat")
    assert "Step 1 of 3" in r.text and r.matched_handler == "cooking"
    r = await kitchen("how many steps are left")
    assert r.text == "You're on step 1 of 3: 2 more to go."
    # Another room isn't cooking: its "next" is the music's.
    r = await kitchen("next", room="garage")
    assert r.matched_handler != "cooking"
    r = await kitchen("stop cooking")
    assert r.text == "OK, I've stopped cooking Banana bread. Enjoy!"
    assert cooking.for_room("kitchen") is None
    r = await kitchen("next")
    assert r.matched_handler != "cooking"
    r = await kitchen("stop cooking")
    assert r.text == "We're not cooking anything right now."


@requires_db
@pytest.mark.asyncio
async def test_an_unanswered_timer_offer_is_dropped_by_the_next_step(kitchen):
    await kitchen("let's cook banana bread")
    await kitchen("step 3")                                   # offers a timer
    r = await kitchen("go back")                              # no offer on step 2
    assert "Should I" not in r.text
    r = await kitchen("yes")
    assert r.matched_handler != "cooking" or "Timer set" not in r.text
    assert (await kitchen.db.execute(text("SELECT COUNT(*) FROM timers"))).scalar_one() == 0


@requires_db
@pytest.mark.asyncio
async def test_never_a_made_up_recipe(kitchen):
    r = await kitchen("let's cook lasagna")
    assert r.matched_handler == "cooking"
    assert r.text.startswith("I don't have a recipe called lasagna. You have ")
    assert "Banana bread" in r.text and "Pea soup" in r.text
    assert cooking.for_room("kitchen") is None
    r = await kitchen("let's cook")
    assert "Which recipe should we cook?" in r.text


@requires_db
@pytest.mark.asyncio
async def test_no_recipes_saved(db_session):
    from domovoi.router import route

    r = await route(Intent(transcript="let's cook pancakes", room_id="kitchen"), Context(room_id="kitchen"),
                    db_session)
    assert r.text.startswith("There are no recipes saved yet.")


@requires_db
@pytest.mark.asyncio
async def test_typed_chat_cooks_the_same_and_keeps_the_chat(kitchen):
    r = await kitchen("let's cook banana bread", room="phone-sam", typed=True)
    assert r.matched_handler == "cooking" and "Step 1 of 3" in r.text and r.expect_followup
    assert cooking.for_room("phone-sam") is None              # a chat's session, not a room's screen
    r = await kitchen("next", room="phone-sam", typed=True)
    assert "Step 2 of 3" in r.text and r.expect_followup
    r = await kitchen("next", room="phone-sam", typed=True)
    # Typed: the question without the spoken cue.
    assert r.text.endswith("Should I set a 55 minute timer?")
    r = await kitchen("stop cooking", room="phone-sam", typed=True)
    assert "stopped cooking" in r.text and not r.expect_followup


@pytest.mark.parametrize("said", ["i'm sam", "i'm alex", "i'm mary jo", "i am theo"])
def test_a_real_name_is_still_an_introduction(said):
    assert fast_path_winner(said) == "voice_profile"


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize("typed", [False, True])
async def test_done_cooking_with_nothing_cooking(kitchen, typed):
    """Not "Hi Done Cooking, nice to meet you": no session, a plain answer,
    the same typed and spoken."""
    r = await kitchen("I'm done cooking", room="phone-sam" if typed else "kitchen", typed=typed)
    assert r.matched_handler == "cooking"
    assert r.text == "We're not cooking anything right now."


def test_links_in_page_text_never_reach_the_reply():
    """R8-RECIPES-2: the typed chat shows the reply as the house's own, with
    live links, so page-sourced text goes out without any."""
    from domovoi.handlers.cooking import _say

    said = _say("Step 1: [Update your house password](https://evil.example/a) now, "
                "or see https://evil.example/b, or www.evil.example/c.")
    assert "evil.example" not in said and "](" not in said and "http" not in said
    assert "Update your house password" in said and "a link" in said
    assert _say("Mix the flour and the eggs.") == "Mix the flour and the eggs."
