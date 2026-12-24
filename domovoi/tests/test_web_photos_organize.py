"""Photos organizing on the dashboard (1.6.0, web/static/photos_organize.jsx
on top of photos.jsx; design note PHOTOS-ORGANIZE §8).

Driven in ``jsx_interact_harness.js`` with the data layer scripted. Pinned:

* the Timeline reads /api/photos/timeline (the search box still searches),
  with "On this day" and the month jump above it;
* the tabs: Favorites never on a shared screen; Places only while photo
  locations are on and never on a shared screen; People only with faces on;
* a guest asks for nothing;
* the details sheet: the heart only where this browser is someone's
  (``can_like``), who liked it, the albums it is in (as text), More like
  this only when the server offers it;
* a new album offers "Only me (the photos stay in Pictures for everyone)"
  only on a linked browser;
* an album's select mode takes photos out; More like this loads more with
  the server's cursor;
* nothing renders as HTML, and the phone layout has no fixed widths.

DB-free; needs ``node``.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC = REPO_ROOT / "web" / "static"
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
FILES = ["web/static/components.jsx", "web/static/photos.jsx", "web/static/photos_organize.jsx"]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

EVIL = "<img src=x onerror=alert(1)>"
PRIVATE_LABEL = "Only me (the photos stay in Pictures for everyone)"


def _setup(*, guest=False, shared=False, hash_="photos") -> str:
    return f"""
globalThis.API_BASE = '';
globalThis.withDeviceToken = (u) => u;
globalThis.isGuestViewer = () => {str(guest).lower()};
globalThis.useGuestViewer = () => {str(guest).lower()};
globalThis.VideoOverlay = () => null;
globalThis.DeviceIdentity = {{ id: () => 'dev-1', name: () => 'harness',
  sharedScreen: () => {str(shared).lower()}, canRegister: () => true, owner: () => null }};
globalThis.Auth = {{ status: {{ authenticated: false }}, subscribe: () => () => {{}},
  isLoggedIn: () => false, headers: () => ({{}}), modalOpen: false }};
window.location.hash = {json.dumps(hash_)};
window.__hl = [];
window.addEventListener = (t, f) => {{ if (t === 'hashchange') window.__hl.push(f); }};
window.removeEventListener = (t, f) => {{ const i = window.__hl.indexOf(f); if (i >= 0) window.__hl.splice(i, 1); }};
window.history = {{ replaceState: (a, b, u) => {{ window.location.hash = String(u); }} }};
"""


def _run(scenarios: dict, tmp: Path) -> dict:
    arg = tmp / "scenarios.json"
    arg.write_text(json.dumps(scenarios), encoding="utf-8")
    out = subprocess.run(["node", str(HARNESS), str(REPO_ROOT), f"@{arg}"],
                         capture_output=True, text=True, timeout=120, encoding="utf-8")
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    broken = {n: str(r["__harness_error"])[:300] for n, r in res.items()
              if isinstance(r, dict) and "__harness_error" in r}
    assert not broken, broken
    return res


SNAP = r"""
const els = h.tree();
return Object.assign({
  blob: h.text().join(' \n '),
  html: els.filter((e) => e.props && e.props.dangerouslySetInnerHTML).length,
  hrefs: els.filter((e) => e.type === 'a').map((e) => e.props.href),
  buttons: els.filter((e) => e.type === 'button').map((e) => String(e.text).trim()),
  radios: els.filter((e) => e.type === 'input' && e.props.type === 'radio').length,
  selects: els.filter((e) => e.type === 'select').length,
  hooks: h.hookCalls.slice(),
  calls: h.calls.map((c) => ({ method: c.method, path: c.path, body: c.body })),
}, extra || {});
"""


def _snap(before: str = "", extra: str = "null") -> str:
    return f"h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();\n{before}\nconst extra = {extra};\n{SNAP}"


def _sc(component: str, api: dict, script: str, **setup) -> dict:
    return {"files": FILES, "component": component, "api": api, "setup": _setup(**setup), "script": script}


def _mu(places=False, faces=False):
    return {"settings": {"enabled": True, "faces": faces, "places": places}, "ai_on": True,
            "progress": {"photos": {"done": 2, "total": 2, "left": 0}, "videos": {"done": 0, "total": 0}}}


HIT = {"id": 1, "library_id": "core:pictures", "path": "2024/a.jpg", "name": "a.jpg", "kind": "image",
       "analysed": True, "state": "done", "taken_at": "2024-07-01T10:00:00+00:00", "date_from": "photo",
       "might_show": None, "tags": [], "has_text": False, "text": None, "place": None}
PAGE = {"items": [HIT], "has_more": False, "next_cursor": None}
MEMORY_HIT = {**HIT, "id": 2, "path": "2023/b.jpg", "name": "b.jpg"}
DETAILS = {"id": 1, "kind": "image", "name": "a.jpg", "folder": "2024", "library_id": "core:pictures",
           "library": "Pictures", "path": "2024/a.jpg", "size_bytes": 10, "taken_at": "2024-07-01T10:00:00+00:00",
           "date_from": "photo", "missing": False,
           "understanding": {"on": True, "faces_shown": False, "places_shown": False},
           "analysis": {"state": "done", "stages": []}, "might_show": None, "tags": [], "text": None,
           "favorite": False, "can_like": True, "can_organize": True, "liked_by": [{"id": 4, "name": "Sam"}],
           "albums": [{"id": 3, "name": EVIL, "private": False}], "similar": True}
BASE = {
    "GET /api/media-understanding": _mu(),
    "GET /api/photos/timeline": PAGE,
    "GET /api/media/search": PAGE,
    "GET /api/photos/months": {"months": [{"year": 2024, "month": 7, "count": 1},
                                          {"year": 2023, "month": 12, "count": 4}]},
    "GET /api/photos/memories": {"date": "2026-12-03", "groups": [
        {"year": 2023, "years_ago": 3, "count": 20, "title": "3 years ago · Snow day", "items": [HIT]}]},
    "GET /api/faces/status": {"enabled": False},
    "GET /api/media/items/1/details": DETAILS,
    "GET /api/photos/albums": {"albums": [{"id": 3, "name": "Snow day", "private": False, "count": 1,
                                           "can_edit": True, "can_change_items": True, "mine": True,
                                           "cover": None}],
                               "can_create": True, "can_make_private": True},
    "GET /api/photos/albums/3": {"album": {"id": 3, "name": "Snow day", "private": False, "count": 1,
                                           "can_edit": True, "can_change_items": True, "mine": True,
                                           "cover": None}, **PAGE},
    "PUT /api/photos/items/1/favorite": {"id": 1, "favorite": True, "liked_by": [{"id": 4, "name": "Sam"}]},
    "POST /api/photos/albums": {"id": 9, "name": "Beach", "private": True},
    "DELETE /api/photos/albums/3/items": {"removed": 1},
    "GET /api/photos/items/1/similar": {"id": 1, "items": [HIT], "has_more": True, "next_cursor": "AQ", "capped": False},
    "GET /api/photos/favorites/people": {"people": [{"id": 4, "name": "Sam", "count": 1}], "me": None},
}
# A working address bar for the route tabs: hash change events and
# history.replaceState, which the harness window doesn't have.
HASH_GO = (
    "const w = h.global('window');"
    " const go = async (to) => { w.location.hash = to; w.__hl.slice().forEach((f) => f());"
    " await h.settle(); h.rerender(); await h.settle(); h.rerender(); await h.settle(); };"
)
OPEN = "await h.click((el) => el.type === 'button' && String(el.props['aria-label'] || '') === 'open a.jpg'); await h.settle(); h.rerender();"


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    no_link = {**BASE, "GET /api/media/items/1/details": {**DETAILS, "can_like": False, "similar": False,
                                                           "can_organize": False, "liked_by": None}}
    look_only = {**BASE,
                 "GET /api/photos/albums": {**BASE["GET /api/photos/albums"], "can_create": False, "can_make_private": False,
                                            "albums": [{**BASE["GET /api/photos/albums"]["albums"][0],
                                                        "can_edit": False, "can_change_items": False}]},
                 "GET /api/photos/albums/3": {**BASE["GET /api/photos/albums/3"],
                                              "album": {**BASE["GET /api/photos/albums/3"]["album"],
                                                        "can_edit": False, "can_change_items": False}}}
    return _run({
        "timeline": _sc("PhotosOrgPage", BASE, _snap()),
        # Testing, 017b12a16: in select mode an "On this day" tile opened the
        # details under the select bar instead of being selected.
        "memory_select": _sc("PhotosOrgPage", {**BASE, "GET /api/photos/memories": {
            "date": "2026-12-03", "groups": [{"year": 2023, "years_ago": 3, "count": 1,
                                              "title": "3 years ago", "items": [MEMORY_HIT]}]}},
            _snap("await h.click({ type: 'button', text: 'Select' });"
                  " await h.click((el) => el.type === 'button' && String(el.props['aria-label'] || '') === 'select b.jpg');"
                  " h.rerender(); await h.settle();")),
        # PHO-22: the first click on Favorites/Albums/Places after a fresh
        # load used to be rewritten back to #photos by the Timeline's route tab.
        "first_tab_click": _sc("PhotosOrgPage", BASE, _snap(HASH_GO + " await go('photos/albums');",
                                                             "{ hash: h.global('window').location.hash }"),
                               hash_="photos"),
        # The Timeline's own route tab, still mounted when the address turns
        # to an organizing view, must not rewrite it back to #photos.
        "route_tab_keeps_albums": _sc("PhotosPage", BASE,
                                      _snap("", "{ hash: h.global('window').location.hash }"),
                                      hash_="photos/albums"),
        "timeline_places": _sc("PhotosOrgPage", {**BASE, "GET /api/media-understanding": _mu(places=True)}, _snap()),
        "timeline_shared": _sc("PhotosOrgPage", {**BASE, "GET /api/media-understanding": _mu(places=True)}, _snap(),
                               shared=True),
        "guest": _sc("PhotosOrgPage", BASE, _snap(), guest=True),
        "details": _sc("PhotosOrgPage", BASE, _snap(OPEN + " await h.click({ type: 'button', text: 'Like' });")),
        "details_unlinked": _sc("PhotosOrgPage", no_link, _snap(OPEN)),
        "new_album": _sc("PhotosOrgPage", BASE, _snap(
            "await h.click({ type: 'button', text: 'New album' });"
            " await h.type({ type: 'input', placeholder: 'Album name' }, 'Beach');"
            " const formText = h.text().join(' ');"
            " await h.change((el) => el.type === 'input' && el.props.type === 'radio' && el.props.checked === false, 'on');"
            " await h.submit({ type: 'form' });", "{ form: formText }"), hash_="photos/albums"),
        "new_album_unlinked": _sc("PhotosOrgPage", {**BASE, "GET /api/photos/albums": {
            **BASE["GET /api/photos/albums"], "can_make_private": False}},
            _snap("await h.click({ type: 'button', text: 'New album' });"), hash_="photos/albums"),
        "album_remove": _sc("PhotosOrgPage", BASE, _snap(
            "await h.click({ type: 'button', text: 'Select' });"
            " await h.click((el) => el.type === 'button' && String(el.props['aria-label'] || '') === 'select a.jpg');"
            " await h.click({ type: 'button', text: 'Remove from album' });"), hash_="photos/album/3"),
        "similar": _sc("PhotosOrgPage", BASE, _snap("await h.click({ type: 'button', text: 'Load more' });"),
                       hash_="photos/similar/1"),
        "favorites_shared": _sc("PhotosOrgPage", BASE, _snap(), shared=True, hash_="photos/favorites"),
        "favorites_unlinked": _sc("PhotosOrgPage", BASE, _snap(), hash_="photos/favorites"),
        "look_only_albums": _sc("PhotosOrgPage", look_only, _snap(), hash_="photos/albums"),
        "look_only_album": _sc("PhotosOrgPage", look_only, _snap(), hash_="photos/album/3"),
        "look_only_timeline": _sc("PhotosOrgPage", look_only, _snap()),
        "places": _sc("PhotosOrgPage", {**BASE, "GET /api/media-understanding": _mu(places=True),
                                        "GET /api/photos/places": {"places": [{"name": "Portland", "count": 1, "cover": None},
                                                                              {"name": "Paris", "count": 3, "cover": None}],
                                                                   "at_home": {"count": 1}, "no_town": 1}},
                      _snap(), hash_="photos/places"),
        "places_shared": _sc("PhotosOrgPage", BASE, _snap(), shared=True, hash_="photos/places"),
    }, tmp_path_factory.mktemp("photos_org"))


def test_the_timeline_reads_the_timeline_with_memories_and_the_month_jump(driven) -> None:
    o = driven["timeline"]
    assert any(h.startswith("/api/photos/timeline") for h in o["hooks"])
    assert not any(h.startswith("/api/media/search") for h in o["hooks"])
    assert "On this day" in o["blob"] and "3 years ago · Snow day" in o["blob"]
    # The order and the month jump.
    assert o["selects"] == 2 and "December 2023 (4)" in o["blob"]
    assert {"#photos", "#photos/favorites", "#photos/albums"} <= set(o["hrefs"])


def test_photos_only_no_kind_filter_no_video_cover(driven) -> None:
    """Owner, 2026-12-06: Photos shows photos only (videos live on the
    Videos page), so the Timeline and month jump never ask for a kind, an
    album cover is never a video poster, and the page says photos."""
    o = driven["timeline"]
    for h in o["hooks"]:
        if h.startswith(("/api/photos/timeline", "/api/photos/months")):
            assert "kind" not in h, h
    src = (STATIC / "photos_organize.jsx").read_text(encoding="utf-8")
    assert "kind=" not in src and "photosPosterUrl" not in src and "'video'" not in src
    a = driven["look_only_albums"]["blob"]
    assert "your photos, by what is in them and when" in a and "photos and videos, by" not in a


def test_places_tab_only_with_locations_on_and_never_on_a_shared_screen(driven) -> None:
    assert "#photos/places" not in driven["timeline"]["hrefs"]
    assert "#photos/places" in driven["timeline_places"]["hrefs"]
    shared = driven["timeline_shared"]
    assert "#photos/places" not in shared["hrefs"] and "#photos/favorites" not in shared["hrefs"]
    assert "#faces" not in shared["hrefs"]
    p = driven["places_shared"]
    assert "not on a shared screen" in p["blob"] and "/api/photos/places" not in p["hooks"]


def test_a_guest_asks_for_no_photos(driven) -> None:
    o = driven["guest"]
    assert "paired devices only" in o["blob"]
    assert not [h for h in o["hooks"] if h.startswith("/api/photos") or h.startswith("/api/media")]


def test_the_details_heart_likers_albums_and_more_like_this(driven) -> None:
    o = driven["details"]
    assert "Liked by Sam" in o["blob"] and EVIL in o["blob"] and o["html"] == 0
    assert "#photos/similar/1" in o["hrefs"] and "#photos/album/3" in o["hrefs"]
    assert {"method": "PUT", "path": "/api/photos/items/1/favorite", "body": {}} in o["calls"]
    assert "Liked" in o["buttons"]


def test_no_heart_or_more_like_this_where_the_server_says_no(driven) -> None:
    o = driven["details_unlinked"]
    assert "Like" not in o["buttons"] and "Liked" not in o["buttons"]
    assert "#photos/similar/1" not in o["hrefs"] and "Liked by" not in o["blob"]


def test_only_me_is_offered_only_on_a_linked_browser(driven) -> None:
    o = driven["new_album"]
    assert PRIVATE_LABEL in o["form"] and "Everyone at home" in o["form"]
    assert {"method": "POST", "path": "/api/photos/albums", "body": {"name": "Beach", "private": True}} in o["calls"]
    u = driven["new_album_unlinked"]
    assert PRIVATE_LABEL not in u["blob"] and u["radios"] == 0


def test_select_mode_takes_photos_out_of_an_album(driven) -> None:
    o = driven["album_remove"]
    assert {"method": "DELETE", "path": "/api/photos/albums/3/items", "body": None} in o["calls"] or \
        any(c["method"] == "DELETE" and c["path"] == "/api/photos/albums/3/items" for c in o["calls"])


def test_more_like_this_loads_more_with_the_servers_cursor(driven) -> None:
    o = driven["similar"]
    gets = [c["path"] for c in o["calls"] if c["method"] == "GET"]
    assert "/api/photos/items/1/similar" in gets and "/api/photos/items/1/similar?cursor=AQ" in gets


def test_favorites_never_on_a_shared_screen_and_unlinked_picks_someone(driven) -> None:
    s = driven["favorites_shared"]
    assert "not on a shared screen" in s["blob"]
    assert not [h for h in s["hooks"] if h.startswith("/api/photos/favorites")]
    u = driven["favorites_unlinked"]
    assert "Liked by Sam" in u["blob"] and "pick someone" in u["blob"] and "#photos/favorites/4" in u["hrefs"]


def test_the_source_never_renders_html_and_fits_a_phone() -> None:
    src = (STATIC / "photos_organize.jsx").read_text(encoding="utf-8")
    assert "dangerouslySetInnerHTML" not in src and "innerHTML" not in src and "window.confirm" not in src
    assert PRIVATE_LABEL in src
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    block = css[css.index("/* Photos organizing"):]
    block = block[:block.index("/* end Photos organizing */")]
    for w in re.findall(r"(?<![-\w])(?:min-)?width:\s*(\d+)px", block):
        assert int(w) <= 340, w
    assert "photos-org-tabs" in block and "flex-wrap: wrap" in block


def test_photos_organize_loads_after_photos_in_the_page() -> None:
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert html.index('src="photos.jsx"') < html.index('src="photos_organize.jsx"')


def test_look_only_devices_get_no_album_controls(driven) -> None:
    """Owner, 2026-12-03: shared screens and unlinked browsers view albums
    but change nothing; the server says so (can_create, can_change_items,
    can_edit, can_organize) and the page leaves the controls out."""
    for name in ("look_only_albums", "look_only_album", "look_only_timeline"):
        b = driven[name]["buttons"]
        for word in ("New album", "Select", "Remove from album", "Rename", "Delete album"):
            assert not [x for x in b if word in x], (name, word)
    assert "Snow day" in driven["look_only_album"]["blob"]
    assert not [x for x in driven["details_unlinked"]["buttons"] if "Add to album" in x]
    assert [x for x in driven["details"]["buttons"] if "Add to album" in x]


def test_counts_say_photo_or_photos(driven) -> None:
    """The "No town found" tile read "1 photos"."""
    b = driven["places"]["blob"]
    assert "1 photos" not in b and b.count("1 photo") >= 3 and "3 photos" in b


def test_more_like_this_footer_says_the_300_closest_not_a_total(driven) -> None:
    b = driven["similar"]["blob"]
    assert "showing 2 photos · More like this shows at most the 300 closest" in b
    assert "showing 2 of" not in b


def test_the_first_tab_click_after_a_fresh_load_sticks(driven) -> None:
    """PHO-22: #photos -> Albums stays on Albums (no rewrite back to #photos)."""
    o = driven["first_tab_click"]
    assert o["hash"].lstrip("#") == "photos/albums"
    assert "Snow day" in o["blob"]


def test_the_timelines_route_tab_never_rewrites_an_organizing_address(driven) -> None:
    """PHO-22's cause: useRouteTab('photos', ...) didn't know favorites,
    albums or places, and rewrote #photos/albums to #photos."""
    assert driven["route_tab_keeps_albums"]["hash"].lstrip("#") == "photos/albums"


def test_an_on_this_day_tile_is_selected_in_select_mode(driven) -> None:
    o = driven["memory_select"]
    assert "1 selected" in o["blob"]
    assert not any("/api/media/items/2/details" in c["path"] for c in o["calls"])
