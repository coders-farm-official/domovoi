"""The dashboard's player when the song changes (2026-12-24).

* A new title never carries the last song's position or length: the times in
  the playback context belong to the queue item they were read for
  (web/static/player.jsx PlaybackProvider).
* The player's queue follows the song playing, as the Android app's does
  (components.jsx useQueueFollow): only when its row is out of view, never
  while the person holds a row or is in the search box, and not for 20 s
  after they scrolled the list.

Driven through domovoi/tests/jsx_interact_harness.js, with the audio and
data stubs of test_web_player_cast. No DB; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from domovoi.tests.test_web_player_cast import (
    HARNESS,
    HELPERS,
    PRELUDE,
    REPO_ROOT,
)

PLAYER = ["web/static/components.jsx", "web/static/player.jsx"]
MUSIC = ["web/static/components.jsx", "web/static/music.jsx"]

# The position ticker, run by hand; a new file's length is not known until
# the element says so (NaN until then, as a browser has it).
TICKER = r"""
globalThis.requestAnimationFrame = (fn) => { window.__tick = fn; return 1; };
(() => {
  const make = globalThis.Audio;
  globalThis.Audio = function () {
    const el = make();
    let length = NaN, of = null;
    Object.defineProperty(el, 'duration', {
      get() { return of === this._src ? length : NaN; },
      set(v) { length = v; of = this._src; },
    });
    return el;
  };
})();
"""

TIMES = r"""
const tick = async () => { W().__tick(); await step(); };
const times = () => ({ title: P().current.title, pos: P().positionSec, dur: P().durationSec });
"""


def _provider(script: str, *, api: dict | None = None) -> dict:
    return {"files": PLAYER, "component": "PlaybackProvider", "api": api or {}, "props": {},
            "fnProps": [], "setup": PRELUDE + TICKER, "script": HELPERS + TIMES + script}


# A list box 200px tall, at 100px, and the playing row wherever the scenario
# puts it (window.__rowTop).
BOX = r"""
window.__rowTop = 500;
window.__listeners = {};
window.__box = {
  scrollTop: 0, offsetHeight: 200,
  getBoundingClientRect: () => ({ top: 100, bottom: 300, height: 200 }),
  addEventListener: (t, fn) => { window.__listeners[t] = fn; },
  removeEventListener: (t) => { delete window.__listeners[t]; },
};
window.__now = 1000000;
Date.now = () => window.__now;
document.activeElement = null;
window.__row = {
  closest: () => window.__box,
  getBoundingClientRect: () => ({ top: window.__rowTop, bottom: window.__rowTop + 48, height: 48 }),
};
window.__refNode = (el) => (/(^| )(mp-q-row|rq-row)( |$)/.test(el.props.className || '') ? window.__row : null);
"""

# The player's queue rows, with the song playing set by the scenario.
ROWS = """(() => function Rows() {
  const [index, setIndex] = React.useState(5);
  window.__setIndex = setIndex;
  const queue = window.__queue || (window.__queue = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => (
    { uid: 'u' + n, title: 'Track ' + n, artist: 'A' })));
  return React.createElement(PlayerQueueRows, {
    queue, index, jumpTo() {}, removeAt() {}, moveItem() {} });
})()"""

ROWS_HELPERS = r"""
const W = () => h.global('window');
const box = () => W().__box;
const song = (i) => { box().scrollTop = 0; W().__setIndex(i); h.rerender(); return box().scrollTop; };
const rows = () => h.findAll((e) => String(e.props.className || '').split(' ').includes('mp-q-row'));
"""


def _rows(script: str) -> dict:
    return {"files": PLAYER, "component": ROWS, "api": {}, "props": {}, "fnProps": [], "refs": True,
            "setup": PRELUDE + BOX, "script": ROWS_HELPERS + "h.render();" + script}


def _room(embedded: bool) -> dict:
    items = [{"song_id": n, "title": f"Track {n}", "artist": "A", "playing": n == 6} for n in range(1, 10)]
    return {
        "files": MUSIC, "component": "QueueTab", "fnProps": ["fire"], "refs": True,
        "api": {"GET /api/music/queue/den": {"room_id": "den", "items": items}},
        "props": {"rooms": ["den"], "nowPlaying": [{"room_id": "den", "state": "play"}],
                  "npError": None, "room": "den", "embedded": embedded},
        "setup": PRELUDE + BOX,
        "script": "h.render(); await h.settle(); h.rerender(); return h.global('window').__box.scrollTop;",
    }


ROOM_TIMES = {"GET /api/music/now-playing": [
    {"room_id": "office", "state": "play", "elapsed_sec": 90,
     "song": {"title": "Track 2", "artist": "A", "duration_sec": 321}}]}

SCENARIOS = {
    "next": _provider(
        "await playing(W().__q(), 0, 0); el0().duration = 321; el0().currentTime = 90; await tick();"
        "const before = times(); P().next(); await step(); const atOnce = times();"
        "await tick(); const loading = times();"
        "el0().duration = 150; el0().currentTime = 2; await tick();"
        "return { before, atOnce, loading, loaded: times() };"
    ),
    "room_row": _provider(
        "await playing(W().__q(), 1, 0); await castTo({ kind: 'room', roomId: 'office' });"
        "await step(); const before = times(); W().__fail.push('/api/music/now-playing'); P().jumpTo(3); await step(); await step();"
        "return { before, after: times() };",
        api=ROOM_TIMES,
    ),
    "follows": _rows(
        "const opened = box().scrollTop; const next = song(6); const top = song(1);"
        "W().__rowTop = 150; const inView = song(7);"
        "return { opened, next, top, inView };"
    ),
    "scrolled_by_hand": _rows(
        "W().__listeners.wheel?.({}); return { next: song(6), after: song(7) };"
    ),
    "scrollbar": _rows(
        "W().__listeners.pointerdown?.({ target: {} }); const onARow = song(6);"
        "W().__listeners.pointerdown?.({ target: box() }); return { onARow, onTheBar: song(7) };"
    ),
    "left_alone": _rows(
        "W().__listeners.wheel?.({}); W().__now += 19999; const early = song(6);"
        "W().__now += 1; return { early, after: song(7) };"
    ),
    "each_scroll_counts_anew": _rows(
        "W().__listeners.wheel?.({}); W().__now += 15000; W().__listeners.touchmove?.({});"
        "W().__now += 15000; return { at30: song(6) };"
    ),
    "held_or_searching_after_the_wait": _rows(
        "W().__listeners.wheel?.({}); W().__now += 60000;"
        "rows()[0].props.onDragStart?.(); const held = song(6); rows()[0].props.onDragEnd?.();"
        "h.global('document').activeElement = { classList: { contains: (c) => c === 'mp-q-search' } };"
        "const searching = song(7); h.global('document').activeElement = null;"
        "return { held, searching, neither: song(8) };"
    ),
    "searching_without_a_scroll": _rows(
        "h.global('document').activeElement = { classList: { contains: (c) => c === 'mp-q-search' } };"
        "return { searching: song(6) };"
    ),
    "holding_a_row": _rows(
        "rows()[0].props.onDragStart?.(); const held = song(6);"
        "rows()[0].props.onDragEnd?.(); return { held, letGo: song(7) };"
    ),
    "room_in_the_player": _room(True),
    "room_on_the_music_page": _room(False),
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("player-skip") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), "@" + str(spec)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items()
              if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


def test_next_never_shows_the_last_songs_times(driven) -> None:
    d = driven["next"]
    assert d["before"] == {"title": "Track 1", "pos": 90, "dur": 321}
    none = {"title": "Track 2", "pos": 0, "dur": 0}   # the bar then shows the library's length
    assert d["atOnce"] == none and d["loading"] == none
    assert d["loaded"] == {"title": "Track 2", "pos": 2, "dur": 150}


def test_a_row_picked_while_casting_starts_without_the_last_songs_times(driven) -> None:
    d = driven["room_row"]
    assert d["before"] == {"title": "Track 2", "pos": 90, "dur": 321}
    # The picked song at its library length, until the room is read again.
    assert d["after"] == {"title": "Track 4", "pos": 0, "dur": 200}


def test_the_queue_moves_to_the_playing_row_when_it_is_out_of_view(driven) -> None:
    # The row is 400px below the box's top: scrolled to, one row kept above.
    assert driven["follows"] == {"opened": 352, "next": 352, "top": 0, "inView": 0}


def test_a_list_scrolled_by_hand_is_left_alone(driven) -> None:
    assert driven["scrolled_by_hand"] == {"next": 0, "after": 0}
    assert driven["scrollbar"] == {"onARow": 352, "onTheBar": 0}


def test_a_scrolled_list_is_followed_again_after_20_seconds_alone(driven) -> None:
    assert driven["left_alone"] == {"early": 0, "after": 352}
    assert driven["each_scroll_counts_anew"] == {"at30": 0}


def test_no_following_under_a_held_row_or_a_search(driven) -> None:
    assert driven["held_or_searching_after_the_wait"] == {"held": 0, "searching": 0, "neither": 352}
    assert driven["searching_without_a_scroll"] == {"searching": 0}


def test_the_queue_stays_while_a_row_is_held(driven) -> None:
    assert driven["holding_a_row"] == {"held": 0, "letGo": 352}


def test_a_rooms_queue_follows_only_inside_the_player(driven) -> None:
    assert driven["room_in_the_player"] == 352
    assert driven["room_on_the_music_page"] == 0
