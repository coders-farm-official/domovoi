"""Photos and videos on first use (1.5.0; the owner's report of a house
with 8 pictures and 7 videos, none looked at yet).

Driven in ``jsx_interact_harness.js`` with the data layer scripted. What
is pinned:

* Settings → Chat & AI → Photos and videos → Progress says what is true
  in each state: nothing found, waiting (with "Press Run now" for an
  admin), working, done ("Up to date" ONLY when nothing is left), paused,
  and "Starting soon" after Run now until the runner is working; and
  "Looks in:" names the folders the catalogue walks, with a link to
  Settings → Household → Media folders;
* Media ▸ Photos lists every catalogued photo and video at once, looked
  at or not, each tile not looked at saying so, with a progress line on
  top; it is never an empty page while the catalogue has files;
* Media ▸ Videos has an Info button on each tile and in the player, and
  it opens the same details sheet as Photos, by the file's path.

DB-free; needs ``node``. The by-path route: test_media_item_details.py.
"""

from __future__ import annotations

import pytest

from domovoi.tests.test_web_photos_faces import SNAP, _run, _setup, pytestmark  # noqa: F401

PANEL = "window.DomovoiSettingsSections['photos-and-videos'].Panel"
PANEL_FILES = ["web/static/components.jsx", "web/static/media_understanding.jsx"]
PHOTOS_FILES = ["web/static/components.jsx", "web/static/photos.jsx"]
VIDEOS_FILES = ["web/static/components.jsx", "web/static/videos.jsx", "web/static/photos.jsx"]

LIBS = [
    {"id": "core:pictures", "label": "Pictures", "present": True, "kinds": ["image", "video"]},
    {"id": "core:videos", "label": "Videos", "present": True, "kinds": ["video"]},
    {"id": "core:music", "label": "Music", "present": True, "kinds": ["video"]},
    {"id": "usb:stick", "label": "USB stick", "present": False, "kinds": []},
]


def _mu(*, photos=(8, 0, 8), videos=(7, 0, 7), phase="idle", enabled=True, paused=False, run_now=False,
        voice=False, nights=1, rescan=False) -> dict:
    """GET /api/media-understanding; photos/videos are (total, done, left)."""
    def kind(t):
        return {"total": t[0], "done": t[1], "left": t[2], "failed": t[0] - t[1] - t[2]}
    return {
        "settings": {"enabled": enabled, "faces": False, "places": False, "paused": paused, "run_now": run_now,
                     "frame_cap_mode": "auto", "frame_cap": None},
        "frame_cap_range": [3, 1000], "ai_on": True,
        "progress": {"photos": kind(photos), "videos": kind(videos), "phase": phase,
                     "waiting_for_voice": voice, "rescan_requested": rescan, "benchmark": None},
        "estimate": {"seconds": 3600, "nights": nights}, "face_count": 0,
        "places": {"count": 0, "ready": False, "problem": None, "fetch_error": None},
        "libraries": LIBS, "excluded": [],
    }


def _snap(before: str = "", extra: str = "null") -> str:
    return (f"h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();\n{before}\n"
            f"await h.settle(); h.rerender();\nconst extra = {extra};\n{SNAP}")


STATUS = ("{ status: h.findAll((el) => el.props && el.props.role === 'status').map((el) => String(el.text)), "
          "disabled: h.findAll((el) => el.type === 'button' && el.props.disabled).map((el) => String(el.text).trim()) }")


def _panel(mu: dict, before: str = "", admin: bool = True) -> dict:
    return {"files": PANEL_FILES, "component": PANEL, "api": {"GET /api/media-understanding": mu},
            "setup": _setup(admin=admin), "script": _snap(before, STATUS)}


def _hit(i: int, kind: str, state: str, name: str) -> dict:
    return {"id": i, "library_id": "core:pictures" if kind == "image" else "core:videos", "path": f"2026/{name}",
            "name": name, "kind": kind, "analysed": state == "done", "state": state,
            "taken_at": "2026-11-20T10:00:00+00:00", "date_from": "file", "might_show": None, "tags": [],
            "has_text": False, "text": None, "score": 0}


HITS = {"items": [_hit(1, "image", "pending", "cat.jpg"), _hit(2, "image", "running", "dog.jpg"),
                  _hit(3, "video", "pending", "party.mp4"), _hit(4, "image", "failed", "broken.jpg")],
        "has_more": False, "more": False, "next_cursor": None}


def _photos(mu: dict, search: dict | None = HITS, before: str = "", admin: bool = True) -> dict:
    api = {"GET /api/media-understanding": mu}
    if search is not None:
        api["GET /api/media/search"] = search
    return {"files": PHOTOS_FILES, "component": "PhotosPage", "api": api, "setup": _setup(admin=admin),
            "script": _snap(before)}


VIDEOS = {"videos": [
    {"library_id": "core:videos", "library_label": "Videos", "rel": "clips/a.mp4", "name": "a.mp4",
     "size": 1000, "mtime": 1760000000},
    {"library_id": "core:videos", "library_label": "Videos", "rel": "clips/b.mp4", "name": "b.mp4",
     "size": 2000, "mtime": 1760000100},
], "libraries": [{"library_id": "core:videos", "library_label": "Videos", "total": 2}], "has_more": False}
BY_PATH = "/api/media/items/details?library_id=core%3Avideos&path=clips%2Fa.mp4"
DETAILS = {
    "id": 9, "kind": "video", "name": "a.mp4", "folder": "clips", "library_id": "core:videos",
    "library": "Videos", "path": "clips/a.mp4", "size_bytes": 1000, "duration_s": 61.0,
    "taken_at": "2025-10-09T08:53:20+00:00", "date_from": "file", "missing": False,
    "understanding": {"on": True, "faces_shown": False, "places_shown": False},
    "analysis": {"state": "pending", "stage": None, "error_code": None, "attempts": 0, "analysed_at": None,
                 "vision_model": None, "frame_pass": None, "stages": []},
    "might_show": None, "tags": [], "text": None, "text_cut": False,
    "frames": [], "frames_page": {"offset": 0, "limit": 100, "total": 0, "more": False, "next": None},
    "transcript": [], "transcript_page": {"offset": 0, "limit": 200, "total": 0, "more": False, "next": None},
    "summary": None,
}
VIDEO_SETUP = r"""
globalThis.SpokenAudio = { clientId: () => 'dev-1', getPerson: () => null };
globalThis.liveRelTime = () => 'a while ago';
"""
INFO_A = "await h.click((el) => el.type === 'button' && el.props['aria-label'] === 'info about a.mp4');"
PLAYER_INFO = "await h.click((el) => el.type === 'button' && el.props.title === 'details about this video');"
PLAY_A = ("await h.click((el) => el.type === 'div' && el.props.style && el.props.style.aspectRatio === '16 / 9');"
          " await h.settle(); h.rerender();")
VID_EXTRA = ("{ details: h.findAll((el) => el.props && el.props.role === 'dialog').length,"
             " videoEls: h.findAll((el) => el.type === 'video').length,"
             " infoLabels: h.findAll((el) => (el.type === 'button' || typeof el.type === 'function')"
             " && String((el.props && el.props['aria-label']) || '').startsWith('info about'))"
             ".map((el) => el.props['aria-label']) }")


def _videos(details, before: str = "") -> dict:
    api = {"GET /api/videos/list": VIDEOS, "GET /api/videos/recent": {"recent": []},
           "GET /api/videos/position": {"position_sec": 0}, f"GET {BY_PATH}": details}
    return {"files": VIDEOS_FILES, "component": "VideosPage", "api": api,
            "setup": _setup() + VIDEO_SETUP, "script": _snap(before, VID_EXTRA)}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    return _run({
        # Settings → Progress, each state
        "none": _panel(_mu(photos=(0, 0, 0), videos=(0, 0, 0), nights=0)),
        "looking": _panel(_mu(photos=(0, 0, 0), videos=(0, 0, 0), nights=0, rescan=True)),
        "waiting": _panel(_mu()),
        "waiting_household": _panel(_mu(), admin=False),
        "waiting_window": _panel(_mu(phase="waiting_for_window")),
        "running": _panel(_mu(photos=(8, 3, 5), videos=(7, 2, 5), phase="working")),
        "done": _panel(_mu(photos=(8, 8, 0), videos=(7, 7, 0), nights=0)),
        "done_failed": _panel(_mu(photos=(8, 7, 0), videos=(7, 7, 0), nights=0)),
        "paused": _panel(_mu(paused=True)),
        "voice": _panel(_mu(phase="working", voice=True)),
        "off": _panel(_mu(enabled=False)),
        "run_now_pending": _panel(_mu(run_now=True, phase="waiting_for_window")),
        "run_now_working": _panel(_mu(run_now=True, phase="working")),
        "press_run_now": _panel(_mu(), "await h.click({ type: 'button', text: 'Run now' });"),
        # Media ▸ Photos
        "photos_first_use": _photos(_mu()),
        "photos_off_catalogued": _photos(_mu(enabled=False)),
        "photos_off_catalogued_household": _photos(_mu(enabled=False), admin=False),
        "photos_off_empty": _photos(_mu(enabled=False, photos=(0, 0, 0), videos=(0, 0, 0)), search=None),
        "photos_on_empty": _photos(_mu(photos=(0, 0, 0), videos=(0, 0, 0)), search=None),
        "photos_all_done": _photos(_mu(photos=(8, 8, 0), videos=(7, 7, 0)),
                                   {**HITS, "items": [_hit(1, "image", "done", "cat.jpg")]}),
        # Media ▸ Videos
        "videos_grid": _videos(DETAILS),
        "videos_info": _videos(DETAILS, INFO_A),
        "videos_info_not_catalogued": _videos({"__error": {"status": 404, "message": "not catalogued yet"}}, INFO_A),
        "videos_player": _videos(DETAILS, PLAY_A),
        "videos_player_info": _videos(DETAILS, PLAY_A + " " + PLAYER_INFO),
    }, tmp_path_factory.mktemp("first_use"))


def _status(o: dict) -> str:
    return " ".join(o["status"])


# ─── Settings: the progress line ─────────────────────────────────────────

def test_nothing_found_yet_says_so_and_not_up_to_date(driven) -> None:
    s = _status(driven["none"])
    assert "No photos or videos found yet" in s and "Up to date" not in s
    assert "Looking for photos and videos" in _status(driven["looking"])


def test_waiting_says_how_many_and_when_never_up_to_date(driven) -> None:
    for name in ("waiting", "waiting_window"):
        s = _status(driven[name])
        assert "15 waiting." in s, name
        assert "Domovoi looks at them at night, and at new ones when the house is quiet." in s, name
        assert "Press Run now to start now." in s, name
        assert "About one night of work (an estimate)." in s, name
        assert "Up to date" not in s and "left (an estimate" not in s, name
    assert "Run now" in driven["waiting"]["buttons"]
    # The household has no Run now button, so the line doesn't offer it.
    h = _status(driven["waiting_household"])
    assert "15 waiting." in h and "Press Run now" not in h and "Up to date" not in h
    assert "Run now" not in driven["waiting_household"]["buttons"]


def test_working_says_how_many_are_left(driven) -> None:
    s = _status(driven["running"])
    assert "Working on it: 10 left." in s and "Up to date" not in s


def test_up_to_date_only_when_nothing_is_left(driven) -> None:
    assert _status(driven["done"]).startswith("Up to date.")
    assert "Run now" not in driven["done"]["buttons"]
    assert "Up to date. 1 couldn’t be read." in _status(driven["done_failed"])


def test_paused_off_and_voice_say_so_with_the_count(driven) -> None:
    assert "Paused. 15 waiting." in _status(driven["paused"])
    assert "Paused for a voice answer. 15 waiting." in _status(driven["voice"])
    assert _status(driven["off"]).startswith("Off.")


def test_run_now_says_starting_soon_until_it_works(driven) -> None:
    o = driven["run_now_pending"]
    s = _status(o)
    assert "Starting soon: Run now begins within a few seconds" in s and "Up to date" not in s
    assert "Starting soon" in o["disabled"] and "Run now" not in o["buttons"]
    w = driven["run_now_working"]
    assert "Working on it: 15 left. Running now, day and night" in _status(w)
    assert "Starting soon" not in w["buttons"]
    calls = driven["press_run_now"]["calls"]
    assert {"method": "POST", "path": "/api/media-understanding/run-now", "body": {}} in calls


def test_settings_says_where_it_looks_and_links_to_media_folders(driven) -> None:
    o = driven["waiting"]
    assert "Looks in: Pictures (photos and videos), Videos, Music (videos only)." in o["blob"]
    assert "USB stick" not in o["blob"].split("Looks in:")[1].split(".")[0]
    assert "#settings/media-folders" in o["hrefs"]


# ─── Media ▸ Photos: everything listed at once ───────────────────────────

def test_the_photos_page_lists_items_not_looked_at_yet(driven) -> None:
    o = driven["photos_first_use"]
    assert "/api/media/search?q=&kind=image" in o["hooks"]
    for name in ("cat.jpg", "dog.jpg", "broken.jpg"):
        assert f"open {name}" in o["labels"], name
    # photos only (owner, 2026-12-06): the clip is on the Videos page
    assert "party.mp4" not in o["blob"] and not [x for x in o["labels"] if "party.mp4" in x]
    # A tile is the picture and its date only (owner, 2026-12-06): no
    # per-tile state; the line above the grid says how many are done.
    assert "not looked at yet" not in o["blob"]
    assert "being looked at now" not in o["blob"] and "couldn’t be read" not in o["blob"]
    # the photos' count, not the photos' and the videos'
    assert "None of 8 looked at so far." in o["blob"]
    assert "nothing looked at yet" not in o["blob"]
    assert o["imgs"] >= 3
    assert "Search photos" in o["inputs"]
    assert "#settings/photos-and-videos" in o["hrefs"]


def test_understanding_off_still_lists_what_is_catalogued(driven) -> None:
    o = driven["photos_off_catalogued"]
    assert "open cat.jpg" in o["labels"] and "Understanding is off" in o["blob"]
    assert "#settings/photos-and-videos" in o["hrefs"] and "An admin turns it on" not in o["blob"]
    # PHO-03: not the admin wording for the household.
    h = driven["photos_off_catalogued_household"]
    assert "Understanding is off" in h["blob"] and "An admin turns it on in Settings." in h["blob"]
    assert "Chat & AI" not in h["blob"] and "#settings/photos-and-videos" not in h["hrefs"]
    e = driven["photos_off_empty"]
    # 1.6.0: the catalogue walks with understanding off too.
    assert "no photos found yet" in e["blob"] and "Understanding photos and videos is off" in e["blob"]
    assert "#files" in e["hrefs"]
    assert not [h for h in e["hooks"] if h.startswith("/api/media/search")]
    n = driven["photos_on_empty"]
    assert "no photos found yet" in n["blob"] and "#files" in n["hrefs"]
    assert "Videos are on the Videos page" in n["blob"]
    assert "every hour (Rescan in Settings looks now)" in n["blob"]


def test_no_progress_line_once_everything_is_looked_at(driven) -> None:
    o = driven["photos_all_done"]
    assert "looked at so far" not in o["blob"] and "not looked at yet" not in o["blob"]
    assert "open cat.jpg" in o["labels"]


# ─── Media ▸ Videos: Info on the tiles and in the player ─────────────────

def test_every_video_tile_has_an_info_button(driven) -> None:
    o = driven["videos_grid"]
    assert o["infoLabels"] == ["info about a.mp4", "info about b.mp4"]
    # Nothing is fetched for Info until it is pressed.
    assert not [h for h in o["hooks"] if h.startswith("/api/media/items")]
    assert o["details"] == 0


def test_the_info_button_opens_the_details_by_path(driven) -> None:
    o = driven["videos_info"]
    assert BY_PATH in o["hooks"]
    assert o["details"] == 1
    assert "Folder" in o["blob"] and "Videos › clips" in o["blob"] and "waiting to be looked at" in o["blob"]
    n = driven["videos_info_not_catalogued"]
    assert n["details"] == 1
    assert "Not looked at yet" in n["blob"] and "Domovoi hasn’t looked at this video yet" in n["blob"]
    assert "#settings/photos-and-videos" in n["hrefs"]


def test_the_player_opened_from_videos_has_info(driven) -> None:
    o = driven["videos_player"]
    assert o["videoEls"] == 1
    # the player's own Info, beside "start over" (the tiles' are the others)
    assert o["infoLabels"].count("info about a.mp4") == 2
    p = driven["videos_player_info"]
    assert p["videoEls"] == 0 and p["details"] == 1
    assert BY_PATH in p["hooks"]
