"""The order of Photos (and of Videos and Music) is chosen once and kept by
the browser; a face tile asks for the small picture of the face.

Driven in ``jsx_interact_harness.js``. DB-free; needs ``node``.
"""

from __future__ import annotations

import json
import shutil

import pytest

from domovoi.tests.test_web_photos_organize import BASE, STATIC, _run, _sc

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _scenario(script: str, kept: dict[str, str] | None = None) -> dict:
    sc = _sc("PhotosOrgPage", BASE, script)
    sc["setup"] += f"""
const __kept = {json.dumps(kept or {})};
globalThis.__kept = __kept;
globalThis.localStorage = {{ getItem: (k) => (k in __kept ? __kept[k] : null),
  setItem: (k, v) => {{ __kept[k] = String(v); }}, removeItem: (k) => {{ delete __kept[k]; }} }};
"""
    return sc


START = "h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();"
END = """
return { hooks: h.hookCalls.slice(), kept: h.global('__kept'),
  orders: h.tree().filter((e) => e.type === 'select' && e.props['aria-label'] === 'Order photos by')
    .map((e) => e.props.value) };
"""


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    return _run({
        "first": _scenario(START + END),
        "choose": _scenario(START + "await h.change((el) => el.type === 'select' && el.props['aria-label']"
                                    " === 'Order photos by', 'oldest'); h.rerender(); await h.settle(); h.rerender();" + END),
        "kept": _scenario(START + END, {"domovoi.sort.photos": "oldest"}),
        "junk": _scenario(START + END, {"domovoi.sort.photos": "sideways"}),
        "searching": _scenario(START + "await h.type({ type: 'input', 'aria-label': 'Search photos' }, 'dog');"
                                       " await h.submit({ type: 'form' }); h.rerender(); await h.settle(); h.rerender();" + END,
                               {"domovoi.sort.photos": "oldest"}),
    }, tmp_path_factory.mktemp("photos_sort"))


def test_newest_first_until_something_else_is_chosen(driven) -> None:
    assert driven["first"]["orders"] == ["newest"]
    assert "/api/photos/timeline" in driven["first"]["hooks"]
    assert driven["junk"]["orders"] == ["newest"]


def test_the_choice_is_asked_for_and_remembered(driven) -> None:
    for name in ("choose", "kept"):
        assert driven[name]["orders"] == ["oldest"], name
        assert any(h.startswith("/api/photos/timeline?sort=oldest") for h in driven[name]["hooks"]), name
    assert driven["choose"]["kept"]["domovoi.sort.photos"] == "oldest"


def test_a_search_is_best_match_first_and_offers_no_order(driven) -> None:
    o = driven["searching"]
    assert o["orders"] == []
    searches = [h for h in o["hooks"] if h.startswith("/api/media/search?q=dog")]
    assert searches and all("sort=" not in h for h in searches)


def test_the_videos_and_music_orders_are_remembered_too() -> None:
    assert "usePersistedState('domovoi.sort.videos'" in (STATIC / "videos.jsx").read_text(encoding="utf-8")
    music = (STATIC / "music.jsx").read_text(encoding="utf-8")
    for key in ("music", "artists", "genres"):
        assert f"usePersistedState('domovoi.sort.{key}'" in music


def test_a_face_tile_asks_for_the_picture_of_the_face() -> None:
    src = (STATIC / "photos.jsx").read_text(encoding="utf-8")
    assert "/api/faces/face/${face.face_id}/thumb" in src
    assert "cover={p.cover}" in src and "cover={g.cover}" in src
    # The push that says it is ready is understood.
    assert "return ['face', '', face[1], ''].join" in (STATIC / "data.js").read_text(encoding="utf-8")
