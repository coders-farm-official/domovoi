"""Media ▸ Photos and its People tab (1.5.0, media understanding slice 5;
design MEDIA-UNDERSTANDING §6, §8, §9; web/static/photos.jsx; photos only
and Faces as Photos ▸ People: owner, 2026-12-06).

Driven in ``jsx_interact_harness.js`` (components.jsx + photos.jsx, the
data layer scripted). What is pinned:

* a caption, tag or text found in a picture stays text: an injected
  ``<img onerror>`` caption is never an element, and nothing is rendered
  as HTML; a caption always reads "Might show: …";
* the honest states: understanding off with nothing catalogued (links to
  Settings → Chat & AI → Photos and videos), nothing looked at yet (the
  grid still lists everything, with a progress line), a guest;
* Photos shows photos only: the search asks for ``kind=image``, a video
  the server sends anyway is left off, and no photos/videos filter is left;
  the counts are the photos'; a video on a person's page plays;
* Faces is on no launcher at all; People is a tab of Photos only while
  faces are on (never off, refused, for a guest or on a shared screen),
  and nothing about faces is asked for without it; the old ``#faces``
  addresses open Photos ▸ People;
* admin controls (merge, split, move, show a hidden group) only for an
  admin; nothing asks "who is this?"; strangers' small groups behind
  "show more";
* Forget my face: for the person's own claimed browser or an admin,
  behind a confirm that says what is deleted and what stays;
* the phone layout (no fixed widths; grid columns that fit 375px).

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
FILES = ["web/static/components.jsx", "web/static/photos.jsx"]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

EVIL = "<img src=x onerror=alert(1)>"


def _setup(*, guest=False, shared=False, admin=True, owner=None, hash_="") -> str:
    return f"""
globalThis.API_BASE = '';
globalThis.withDeviceToken = (u) => u;
globalThis.isGuestViewer = () => {str(guest).lower()};
globalThis.useGuestViewer = () => {str(guest).lower()};
globalThis.__overlay = null;
globalThis.VideoOverlay = (p) => {{ globalThis.__overlay = {{ rel: p.video.rel, at: p.resumeSec }}; return null; }};
globalThis.DeviceIdentity = {{ id: () => 'dev-1', name: () => 'harness',
  sharedScreen: () => {str(shared).lower()}, canRegister: () => true,
  owner: () => ({json.dumps(owner) if owner else "null"}) }};
globalThis.Auth = {{ status: {{ authenticated: {str(admin).lower()} }}, subscribe: () => () => {{}},
  isLoggedIn: () => {str(admin).lower()}, headers: () => ({{}}), modalOpen: false }};
window.location.hash = {json.dumps(hash_)};
"""


def _run(scenarios: dict, tmp: Path) -> dict:
    # The file form: the scenarios are past Windows' command-line limit.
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


def _sc(component: str, api: dict, script: str, **setup) -> dict:
    return {"files": FILES, "component": component, "api": api, "setup": _setup(**setup), "script": script}


SNAP = r"""
const blob = h.text().join(' \n ');
const els = h.tree();
return Object.assign({
  blob,
  html: els.filter((e) => e.props && e.props.dangerouslySetInnerHTML).length,
  // An onerror made from untrusted markup would be a string; a tile's own
  // React handler (useMediaThumb: a picture not made yet) is a function.
  onerror: els.filter((e) => e.props && e.type === 'img'
    && [e.props.onerror, e.props.onError].some((v) => v != null && typeof v !== 'function')).length,
  img_handlers: els.filter((e) => e.type === 'img' && typeof e.props.onError === 'function').length,
  imgs: els.filter((e) => e.type === 'img').length,
  hrefs: els.filter((e) => e.type === 'a').map((e) => e.props.href),
  inputs: els.filter((e) => e.type === 'input').map((e) => e.props['aria-label'] || e.props.type),
  checkboxes: els.filter((e) => e.type === 'input' && e.props.type === 'checkbox').length,
  selects: els.filter((e) => e.type === 'select').length,
  buttons: els.filter((e) => e.type === 'button').map((e) => String(e.text).trim()),
  labels: els.filter((e) => e.type === 'button').map((e) => String(e.props['aria-label'] || '')),
  hooks: h.hookCalls.slice(),
  calls: h.calls.map((c) => ({ method: c.method, path: c.path, body: c.body })),
  overlay: h.global('__overlay'),
}, extra || {});
"""


def _snap(before: str = "", extra: str = "null") -> str:
    return f"h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();\n{before}\nconst extra = {extra};\n{SNAP}"


MU_ON = {"settings": {"enabled": True, "faces": True}, "progress": {"photos": {"done": 3, "total": 5},
                                                                    "videos": {"done": 1, "total": 1}}}
HITS = {"items": [
    {"id": 1, "library_id": "core:pictures", "path": "2024/a.jpg", "name": "a.jpg", "kind": "image",
     "analysed": True, "taken_at": "2024-07-01T10:00:00+00:00", "date_from": "photo",
     "might_show": EVIL, "tags": ["<b>beach</b>", "dog"], "has_text": True,
     "text": "<script>alert(2)</script>", "score": 1.0},
    {"id": 2, "library_id": "core:videos", "path": "clips/b.mp4", "name": "b.mp4", "kind": "video",
     "analysed": True, "taken_at": None, "date_from": "file", "might_show": None, "tags": [],
     "has_text": False, "text": None, "score": 0.5, "at_s": 83.0},
], "has_more": False, "more": False, "next_cursor": None}

OVERVIEW = {"people": [{"id": 7, "name": "Sarah", "faces": 5, "confirmed": 3, "group_id": 11}],
            "groups": [{"group_id": 12, "hidden": False, "faces": 4}], "shown_min_faces": 3}
FACE = {"face_id": 21, "item_id": 1, "library_id": "core:pictures", "rel_path": "2024/a.jpg", "kind": "image",
        "at_s": None, "box": [0.4, 0.3, 0.1, 0.12], "quality": 0.9, "group_id": 11, "person_id": 7,
        "confirmed": False, "suggested": True}
FACE_OK = {**FACE, "face_id": 22, "confirmed": True, "suggested": False}
UNNAMED = {**FACE, "face_id": 31, "group_id": 12, "person_id": None, "suggested": False}
FACES_API = {
    "GET /api/faces/status": {"enabled": True, "models_ready": True, "fetch_error": None, "faces": 9, "people": 1},
    "GET /api/faces/people": OVERVIEW,
    "GET /api/faces/groups/11": {"group_id": 11, "person_id": 7, "hidden": False, "faces": [FACE_OK, FACE]},
    "GET /api/faces/groups/12": {"group_id": 12, "person_id": None, "hidden": False, "faces": [UNNAMED]},
    "GET /api/faces/people/7/items": {"person_id": 7, "items": [
        {"item_id": 1, "library_id": "core:pictures", "rel_path": "2024/a.jpg", "kind": "image",
         "taken_at": None, "moments": [], "confirmed": True, "faces": 1}], "has_more": False},
    "GET /api/people": [{"id": 7, "name": "Sarah"}, {"id": 8, "name": "Alex"}],
    "POST /api/faces/groups/12/name": {"group_id": 12, "person_id": 7, "faces": 4},
}

PERSON_ITEMS_VIDEO = {"person_id": 7, "has_more": False, "items": [
    {"item_id": 1, "library_id": "core:pictures", "rel_path": "2024/a.jpg", "kind": "image",
     "taken_at": None, "moments": [], "confirmed": True, "faces": 1},
    {"item_id": 2, "library_id": "core:videos", "rel_path": "clips/b.mp4", "kind": "video",
     "taken_at": None, "moments": [83.0], "confirmed": True, "faces": 1}]}

ROUTES = r"""
const W = h.global('window');
return { faces: W.resolveRoute('#faces'), person: W.resolveRoute('#faces/person/7'),
         group: W.resolveRoute('#Faces/group/12/'), hidden: W.resolveRoute('faces/hidden'),
         photos: W.resolveRoute('#photos'), people: W.resolveRoute('#photos/people'),
         proto: W.resolveRoute('#constructor'), moves: W.PAGE_ROUTE_MOVES };
"""


# Settings → Chat & AI → Photos and videos: search "cake", then play the video hit.
SEARCH_IN_SETTINGS = (
    "const box = (el) => el.type === 'input' && el.props['aria-label'] === 'Search photos and videos';"
    " await h.type(box, 'cake');"
    " await h.submit((el) => el.type === 'form' && h.findAll((x) => box(x) && h.ancestors(x).includes(el)).length > 0);"
    " await h.settle(); h.rerender();"
    " await h.click((el) => el.type === 'button' && el.props['aria-label'] === 'play b.mp4');"
    " await h.settle(); h.rerender();"
)

NAV = r"""
const W = h.global('window');
const items = (opts) => W.navItemsFor({ plugins: [] }, opts).map((it) => it.route);
const store = W.FacesPageStore;
const before = items({});
await store.ask(); await h.settle();
return { before, after: items({}), shared: items({ shared: true }),
         asked: h.calls.filter((c) => c.path === '/api/faces/status').length };
"""


SAME_API = {
    **FACES_API,
    "GET /api/faces/suggestions": {"suggestions": [{
        "into": {"group_id": 12, "person_id": None, "name": None, "faces": 4, "cover": UNNAMED},
        "other": {"group_id": 13, "person_id": None, "name": None, "faces": 3,
                  "cover": {**UNNAMED, "face_id": 41, "group_id": 13}}}]},
    "POST /api/faces/merge": {"group_id": 12, "person_id": None, "merged": 1},
    "POST /api/faces/not-same": {"faces": [31, 41]},
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    return _run({
        "photos_evil": _sc("PhotosPage", {"GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS,
                                          "GET /api/faces/status": {"enabled": False}},
                           _snap("await h.click((el) => el.type === 'button' && String(el.props['aria-label'] || '').includes('open a.jpg'));")),
        "photos_grid": _sc("PhotosPage", {"GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS},
                           _snap()),
        "photos_search": _sc("PhotosPage", {"GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS},
                             _snap("await h.type({ type: 'input' }, 'beach 2024'); await h.submit({ type: 'form' });")),
        "person_video": _sc("PhotosPage", {**FACES_API, "GET /api/faces/people/7/items": PERSON_ITEMS_VIDEO},
                            _snap("await h.click((el) => el.type === 'button' && String(el.props['aria-label'] || '').includes('play b.mp4'));"),
                            admin=False, hash_="photos/people/person/7"),
        "photos_off": _sc("PhotosPage", {"GET /api/media-understanding": {"settings": {"enabled": False}, "progress": {}}},
                          _snap()),
        "photos_off_admin_words": _sc("PhotosPage", {"GET /api/media-understanding": {"settings": {"enabled": False}, "progress": {}}},
                                      _snap(), admin=False),
        "photos_nothing_yet": _sc("PhotosPage", {"GET /api/media-understanding": {
            "settings": {"enabled": True}, "progress": {"photos": {"done": 0, "total": 10, "left": 10},
                                                        "videos": {"done": 0, "total": 2, "left": 2}}},
            "GET /api/media/search": {**HITS, "items": [{**h, "analysed": False} for h in HITS["items"]]}},
            _snap()),
        "photos_no_hits": _sc("PhotosPage", {"GET /api/media-understanding": MU_ON,
                                             "GET /api/media/search": {"items": [], "has_more": False}},
                              _snap("await h.type({ type: 'input' }, 'zebra'); await h.submit({ type: 'form' });")),
        "photos_guest": _sc("PhotosPage", {"GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS},
                            _snap(), guest=True),
        "tabs_on": _sc("PhotosPage", {**FACES_API, "GET /api/media-understanding": MU_ON,
                                      "GET /api/media/search": HITS}, _snap(), admin=False),
        "tabs_off": _sc("PhotosPage", {**FACES_API, "GET /api/faces/status": {"enabled": False},
                                       "GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS},
                        _snap(), admin=False, hash_="photos/people"),
        "tabs_refused": _sc("PhotosPage", {**FACES_API, "GET /api/faces/status": {"__error": {"status": 403, "message": "shared"}},
                                           "GET /api/media-understanding": MU_ON, "GET /api/media/search": HITS},
                            _snap(), admin=False, hash_="photos/people"),
        "people_tab_click": _sc("PhotosPage", {**FACES_API, "GET /api/media-understanding": MU_ON,
                                               "GET /api/media/search": HITS},
                                _snap("await h.click({ type: 'button', text: 'People' }); await h.settle(); h.rerender();"),
                                admin=False),
        "old_faces_link": _sc("PhotosPage", FACES_API, _snap(), admin=False, hash_="faces/person/7"),
        "routes": _sc("Empty", {}, ROUTES),
        "nav_off": _sc("Empty", {"GET /api/faces/status": {"enabled": False}}, NAV),
        "nav_on": _sc("Empty", {"GET /api/faces/status": {"enabled": True}}, NAV),
        "nav_refused": _sc("Empty", {"GET /api/faces/status": {"__error": {"status": 403, "message": "shared"}}}, NAV),
        "nav_guest": _sc("Empty", {"GET /api/faces/status": {"enabled": True}}, NAV, guest=True),
        "faces_shared": _sc("PhotosPage", {**FACES_API, "GET /api/media-understanding": MU_ON,
                                           "GET /api/media/search": HITS}, _snap(), shared=True, hash_="photos/people"),
        "faces_guest": _sc("PhotosPage", FACES_API, _snap(), guest=True, hash_="photos/people"),
        "faces_home": _sc("PhotosPage", FACES_API, _snap(), admin=False, hash_="photos/people"),
        "faces_home_more": _sc("PhotosPage", FACES_API, _snap("await h.click({ type: 'button', text: 'show more' });"),
                               admin=False, hash_="photos/people"),
        "faces_home_admin": _sc("PhotosPage", FACES_API, _snap(), hash_="photos/people"),
        "same_person": _sc("PhotosPage", SAME_API, _snap(
            "await h.click({ type: 'button', text: 'Yes, same person' });"), admin=False, hash_="photos/people"),
        "undo_merge": _sc("PhotosPage", {**SAME_API,
            "POST /api/faces/merge": {"group_id": 12, "person_id": None, "merged": 1, "undo": "u1"},
            "POST /api/faces/merge/undo": {"group_id": 12, "groups": [12, 13]}}, _snap(
            "await h.click({ type: 'button', text: 'Yes, same person' }); h.rerender(); await h.settle();"
            " await h.click({ type: 'button', text: 'Undo' });"), admin=False, hash_="photos/people"),
        "not_same": _sc("PhotosPage", SAME_API, _snap(
            "await h.click({ type: 'button', text: 'No' });"), admin=False, hash_="photos/people"),
        "person_household": _sc("PhotosPage", FACES_API, _snap(
            "await h.click({ type: 'button', text: 'not this person' });"), admin=False, hash_="photos/people/person/7"),
        "person_confirm": _sc("PhotosPage", FACES_API, _snap(
            "await h.click({ type: 'button', text: 'yes, Sarah' });"), admin=False, hash_="photos/people/person/7"),
        "person_own": _sc("PhotosPage", FACES_API, _snap(
            "await h.click({ type: 'button', text: 'Forget my face' });",
            "{ dialog: h.text().join(' \\n '), postsBefore: h.calls.filter((c) => c.method === 'POST').length }"),
            admin=False, owner={"id": 7, "name": "Sarah"}, hash_="photos/people/person/7"),
        "person_own_confirmed": _sc("PhotosPage", FACES_API, _snap(
            "await h.click({ type: 'button', text: 'Forget my face' });"
            " await h.click((el) => el.type === 'button' && String(el.text).trim() === 'Forget face');"),
            admin=False, owner={"id": 7, "name": "Sarah"}, hash_="photos/people/person/7"),
        "person_someone_else": _sc("PhotosPage", FACES_API, _snap(), admin=False, owner={"id": 8, "name": "Alex"},
                                   hash_="photos/people/person/7"),
        "person_admin": _sc("PhotosPage", FACES_API, _snap(), hash_="photos/people/person/7"),
        "group_household": _sc("PhotosPage", FACES_API, _snap(
            "await h.type({ type: 'input' }, 'sarah'); await h.submit({ type: 'form' });"),
            admin=False, hash_="photos/people/group/12"),
        "group_view": _sc("PhotosPage", FACES_API, _snap(), admin=False, hash_="photos/people/group/12"),
        "group_admin": _sc("PhotosPage", FACES_API, _snap(), hash_="photos/people/group/12"),
        "faces_off_confirm": {"files": ["web/static/components.jsx", "web/static/media_understanding.jsx"],
                              "component": "window.DomovoiSettingsSections['photos-and-videos'].Panel",
                              "api": {"GET /api/media-understanding": {**MU_ON, "face_count": 9, "ai_on": True}},
                              "setup": _setup(),
                              "script": _snap(
                                  "const sw = h.findAll((el) => el.type === 'input' && el.props.type === 'checkbox')[1];"
                                  " await h.type((el) => el === sw, false);",
                                  "{ putsBefore: h.calls.filter((c) => c.method === 'PUT').length }")},
        "settings_search_video": {
            "files": ["web/static/components.jsx", "web/static/media_understanding.jsx"],
            "component": "window.DomovoiSettingsSections['photos-and-videos'].Panel",
            "api": {"GET /api/media-understanding": {**MU_ON, "ai_on": True}, "GET /api/media/search": HITS},
            "setup": _setup(),
            "script": _snap(SEARCH_IN_SETTINGS,
                            "{ dialogs: h.findAll((el) => el.props && el.props.role === 'dialog').length }")},
        "hidden_household": _sc("PhotosPage", {**FACES_API, "GET /api/faces/hidden": {"groups": [{"group_id": 40, "faces": 2}]}},
                                _snap(), admin=False, hash_="photos/people/hidden"),
    }, tmp_path_factory.mktemp("photos"))


# ─── Photos ───────────────────────────────────────────────────────────────

def test_a_caption_with_html_in_it_stays_text(driven) -> None:
    o = driven["photos_evil"]
    assert f"Might show: {EVIL}" in o["blob"]
    assert "<b>beach</b>, dog" in o["blob"] and "Text in it: <script>alert(2)</script>" in o["blob"]
    assert o["html"] == 0 and o["onerror"] == 0
    # the photo's tile and the details' picture (the video is left off),
    # and nothing a caption made
    assert o["imgs"] == 2


def test_the_source_never_renders_html() -> None:
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8")
    assert "dangerouslySetInnerHTML" not in src and "innerHTML" not in src
    assert "Might show: {item.might_show}" in src
    assert "window.confirm" not in src
    assert "window.confirm" not in (STATIC / "media_understanding.jsx").read_text(encoding="utf-8")


def test_a_tile_is_the_picture_and_its_date_only(driven) -> None:
    """Owner, 2026-12-06: no "Might show" guess under the tiles, and no
    "a computer's guess" line under the grid; the description stays in the
    photo's details. The tile's label is the file's name, never a caption."""
    o = driven["photos_grid"]
    assert "Might show" not in o["blob"] and "guess" not in o["blob"]
    assert "a.jpg" not in o["blob"]                 # the name is the label, not text
    assert "open a.jpg" in o["labels"]
    assert not [x for x in o["labels"] if "Might show" in x or "beach" in x]
    assert "Jul 1, 2024" in o["blob"] or "2024" in o["blob"]


def test_photos_shows_no_video(driven) -> None:
    """Owner, 2026-12-06: Photos is photos only. The search asks for photos,
    and a video the server sends anyway is left off: no tile, no play
    button, no Info, no poster."""
    o = driven["photos_grid"]
    assert "open a.jpg" in o["labels"]
    assert "b.mp4" not in o["blob"] and not [x for x in o["labels"] if "b.mp4" in x]
    assert not [b for b in o["buttons"] if "b.mp4" in b or b == "Info"]
    assert not [h for h in o["hooks"] if "/api/videos/poster" in h]
    assert o["overlay"] is None
    # no photos/videos filter is left: nothing to switch
    for word in ("all", "photos", "videos"):
        assert word not in o["buttons"], word
    assert "Search photos" in o["inputs"] and "Search photos and videos" not in o["inputs"]
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8")
    assert "PHOTOS_KINDS" not in src and "photos-kinds" not in src


def test_a_video_found_by_the_search_in_settings_opens_the_player(driven) -> None:
    """Search still finds videos (Settings → Photos and videos, chat,
    voice); a video hit plays from its moment, and never opens the Photos
    details sheet."""
    o = driven["settings_search_video"]
    assert "/api/media/search?q=cake&limit=20" in [c["path"] for c in o["calls"]]
    assert "play from 1:23" in o["buttons"]
    assert o["overlay"] == {"rel": "clips/b.mp4", "at": 0}
    assert o["dialogs"] == 0 and "Vision model" not in o["blob"]


def test_the_search_asks_the_server_for_photos_only(driven) -> None:
    hooks = driven["photos_search"]["hooks"]
    assert "/api/media/search?q=&kind=image" in hooks
    assert "/api/media/search?q=beach%202024&kind=image" in hooks
    assert not [h for h in hooks if h.startswith("/api/media/search") and "kind=image" not in h]


def test_a_video_on_a_persons_page_plays_at_its_moment(driven) -> None:
    """The person's page stays as it was: their photos and videos, and a
    video opens the player (never the details sheet first)."""
    o = driven["person_video"]
    assert o["overlay"] == {"rel": "clips/b.mp4", "at": 83.0}


def test_understanding_off_says_so_and_links_to_settings(driven) -> None:
    o = driven["photos_off"]
    # 1.6.0: the catalogue walks with understanding off too, so an empty
    # page says nothing was found yet, and that searching by content is off.
    assert "no photos found yet" in o["blob"] and "Understanding photos and videos is off" in o["blob"]
    assert "turn it on" in o["blob"]
    assert "#settings/photos-and-videos" in o["hrefs"]
    assert not [h for h in o["hooks"] if h.startswith("/api/media/search")]
    assert "Search photos" not in o["inputs"]
    assert "an admin turns it on" in driven["photos_off_admin_words"]["blob"]


def test_nothing_looked_at_yet_still_lists_them(driven) -> None:
    """Owner report 2026-11-29: an empty page beside eight pictures in
    Files read as broken. Everything catalogued is listed at once; the
    line on top says how far understanding got (test_web_media_first_use.py)."""
    o = driven["photos_nothing_yet"]
    assert "nothing looked at yet" not in o["blob"]
    # the photos' count only: 10 photos (the 2 videos are on Videos)
    assert "None of 10 looked at so far." in o["blob"]
    assert "#settings/photos-and-videos" in o["hrefs"]
    assert "/api/media/search?q=&kind=image" in o["hooks"]
    assert "nothing found" in driven["photos_no_hits"]["blob"]


def test_a_guest_sees_no_photos_and_asks_for_nothing(driven) -> None:
    o = driven["photos_guest"]
    assert "paired devices only" in o["blob"]
    assert o["hooks"] == [] and "Might show" not in o["blob"]


# ─── Faces: on no launcher; People, a tab of Photos ──────────────────────

def test_faces_is_on_no_launcher_even_with_faces_on(driven) -> None:
    for name in ("nav_off", "nav_on", "nav_refused", "nav_guest"):
        assert "faces" not in driven[name]["before"], name
        assert "faces" not in driven[name]["after"], name
        assert "photos" in driven[name]["after"], name
    assert "faces" not in driven["nav_on"]["shared"]
    assert driven["nav_guest"]["asked"] == 0


def test_photos_is_the_core_route_and_faces_is_kept_for_the_old_address() -> None:
    comps = (STATIC / "components.jsx").read_text(encoding="utf-8")
    assert "routes: ['music', 'podcasts', 'audiobooks', 'videos', 'photos'] }," in comps
    assert "{ route: 'faces'" not in comps and "label: 'Faces'" not in comps
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    # faces stays a core route (no plugin can take the old address) and
    # opens Photos (the shell rewrites it to #photos/people first)
    assert "photos: () => window.PhotosPage," in html and "faces: () => window.PhotosPage," in html
    assert "window.FacesPage" not in html
    assert "window.FacesPage" not in (STATIC / "photos.jsx").read_text(encoding="utf-8")
    assert html.index('src="videos.jsx"') < html.index('src="photos.jsx"')


def test_old_faces_addresses_open_photos_people(driven) -> None:
    r = driven["routes"]
    assert r["faces"] == "photos/people"
    assert r["person"] == "photos/people/person/7"
    assert r["group"] == "photos/people/group/12"
    assert r["hidden"] == "photos/people/hidden"
    assert r["photos"] == "photos" and r["people"] == "photos/people"
    # an inherited name is no move
    assert r["proto"] == "constructor"
    assert r["moves"] == {"faces": ["photos", "people"]}
    # an old link in the address bar (no rewrite yet) still opens the person
    o = driven["old_faces_link"]
    assert "yes, Sarah" in o["buttons"] and "People" in o["buttons"]
    assert "/api/faces/people/7/items" in o["hooks"]


def test_people_is_a_tab_of_photos_while_faces_are_on(driven) -> None:
    on = driven["tabs_on"]
    assert "Photos" in on["buttons"] and "People" in on["buttons"]
    # the Photos tab by default: the grid, and none of People's reads
    assert "/api/media/search?q=&kind=image" in on["hooks"]
    assert not [h for h in on["hooks"] if h.startswith("/api/faces/people")]
    click = driven["people_tab_click"]
    assert "/api/faces/people" in click["hooks"] and "Sarah" in click["blob"]
    assert "the people in your photos and videos; only this household sees them" in click["blob"]


def test_people_is_hidden_when_faces_are_off_or_the_server_refuses(driven) -> None:
    """Off, or a refusal: no People tab, nothing about faces asked for past
    the status, and an old People address shows the photos."""
    for name in ("tabs_off", "tabs_refused"):
        o = driven[name]
        assert "People" not in o["buttons"], name
        assert not [h for h in o["hooks"] if h.startswith("/api/faces")], name
        assert "Sarah" not in o["blob"], name
        assert "/api/media/search?q=&kind=image" in o["hooks"], name


def test_a_shared_screen_and_a_guest_get_no_people(driven) -> None:
    for name in ("faces_shared", "faces_guest"):
        o = driven[name]
        assert not [h for h in o["hooks"] if h.startswith("/api/faces")], name
        assert "Sarah" not in o["blob"] and "People" not in o["buttons"], name
    # a shared screen still has the photos; a guest has neither
    assert "/api/media/search?q=&kind=image" in driven["faces_shared"]["hooks"]
    assert "paired devices only" in driven["faces_guest"]["blob"]


# ─── People: the household and the admin ─────────────────────────────────

def test_the_overview_names_people_and_folds_strangers_away(driven) -> None:
    o = driven["faces_home"]
    assert "Sarah" in o["blob"] and "2 to check" in o["blob"] and "4 faces" in o["blob"]
    assert "show more" in o["buttons"] and "hidden groups" not in o["blob"]
    assert "/api/faces/people?more=true" in driven["faces_home_more"]["hooks"]
    assert "hidden groups" in driven["faces_home_admin"]["blob"]
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8").lower()
    for name in ("faces_home", "faces_home_more", "group_view"):
        assert "who is this" not in driven[name]["blob"].lower(), name
    assert "who is this?" not in src.replace('"who is this?"', "")


def test_the_household_confirms_and_says_not_this_person(driven) -> None:
    o = driven["person_household"]
    assert "yes, Sarah" in o["buttons"] and "not this person" in o["buttons"]
    assert {"method": "POST", "path": "/api/faces/face/21/not-this-person", "body": {}} in o["calls"]
    c = driven["person_confirm"]["calls"]
    assert {"method": "POST", "path": "/api/faces/face/21/confirm", "body": {"person_id": 7}} in c
    for word in ("merge", "split selected", "move these faces to someone else"):
        assert word not in o["buttons"], word
    assert o["checkboxes"] == 0 and o["selects"] == 0
    assert "Forget" not in o["blob"]
    assert "Forget" not in driven["person_someone_else"]["blob"]


def test_admin_controls_only_for_an_admin(driven) -> None:
    o = driven["person_admin"]
    assert "merge" in o["buttons"] and "move these faces to someone else" in o["buttons"]
    assert o["checkboxes"] >= 2 and o["selects"] == 1
    assert "Forget Sarah’s face" in o["buttons"]
    g = driven["group_admin"]
    assert g["checkboxes"] == 1 and g["selects"] == 1
    gh = driven["group_view"]
    assert gh["checkboxes"] == 0 and gh["selects"] == 0
    assert "hide this group" in gh["buttons"] and "not the same person" in gh["buttons"]
    assert "only an admin sees hidden groups" in driven["hidden_household"]["blob"]
    assert not [h for h in driven["hidden_household"]["hooks"] if h == "/api/faces/hidden"]


def test_naming_a_group_picks_the_existing_person(driven) -> None:
    calls = driven["group_household"]["calls"]
    # ... and the page then opens that person
    assert "yes, Sarah" in driven["group_household"]["buttons"]
    assert {"method": "POST", "path": "/api/faces/groups/12/name", "body": {"person_id": 7}} in calls


def test_forget_my_face_asks_first_and_says_what_goes(driven) -> None:
    o = driven["person_own"]
    assert o["postsBefore"] == 0
    d = o["dialog"]
    assert "Forget my face?" in d
    assert "deletes every saved face of Sarah" in d
    assert "Their photos and videos stay" in d and "can’t be undone" in d
    # Permanent, even across faces off and on (owner, 2026-11-22).
    assert "It’s permanent: Sarah stays forgotten even if faces are later turned off and on again" in d
    assert "keeps the forget list" in d
    done = driven["person_own_confirmed"]["calls"]
    assert {"method": "POST", "path": "/api/faces/people/7/forget", "body": {}} in done


# ─── the phone ────────────────────────────────────────────────────────────

def test_the_phone_layout_has_nothing_wider_than_the_screen() -> None:
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    part = css[css.index("Media ▸ Photos and its People tab (photos.jsx"):]
    for grid in (".photos-grid", ".faces-grid", ".faces-cards"):
        rule = re.search(re.escape(grid) + r" \{[^}]*\}", part).group(0)
        assert re.search(r"minmax\(min\(\d+px, 100%\), 1fr\)", rule), grid
    assert ".photos-wrap { overflow-wrap: anywhere; min-width: 0; }" in part
    assert "min-width: 0; max-width: 100%;" in part
    phone = part[part.index("@media (max-width: 760px)"):]
    assert "min-height: 44px" in phone and "font-size: 16px" in phone
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8")
    # no fixed width anywhere a phone could overflow: the biggest is a 96px face
    widths = [int(w) for w in re.findall(r"\bwidth: (\d+)", src)]
    assert all(w <= 96 for w in widths), widths
    assert "nowrap" not in src


def test_turning_faces_off_asks_and_says_the_forget_list_is_kept(driven) -> None:
    """Owner decision 2026-11-22: faces off deletes every face, group and
    embedding but keeps the forget list, and the confirm says so."""
    o = driven["faces_off_confirm"]
    assert o["putsBefore"] == 0
    assert "Turn faces off?" in o["blob"]
    assert "This deletes every face and group: 9 saved faces" in o["blob"]
    assert "People who asked to be forgotten stay forgotten: their forget list is kept" in o["blob"]
    assert "aren’t learned again if faces are turned back on" in o["blob"]


def test_same_person_is_answered_in_one_tap(driven) -> None:
    for name, path, body in (("same_person", "/api/faces/merge", {"into": 12, "groups": [13]}),
                             ("not_same", "/api/faces/not-same", {"faces": [31, 41]})):
        o = driven[name]
        assert "same person?" in o["blob"]
        assert [c["body"] for c in o["calls"] if c["path"] == path] == [body], name
    # Nothing to ask, no card.
    assert "same person?" not in driven["faces_home"]["blob"]


def test_a_merge_can_be_undone_from_its_message(driven) -> None:
    calls = driven["undo_merge"]["calls"]
    assert [c["body"] for c in calls if c["path"] == "/api/faces/merge/undo"] == [{"undo": "u1"}]
