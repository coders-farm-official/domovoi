"""Casting: the dashboard's player describes the song the ROOM is playing
(2026-12-24).

It used to take the title, cover and highlighted queue row from this
browser's copy of the queue, which nothing moved, and the times from the
room: after Next the old title sat over the new song's times.

web/static/player.jsx PlaybackProvider, driven through
domovoi/tests/jsx_interact_harness.js with the audio and data stubs of
test_web_player_cast. No DB; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from domovoi.tests.test_web_player_cast import HARNESS, HELPERS, PRELUDE, REPO_ROOT

FILES = ["web/static/components.jsx", "web/static/player.jsx"]

# The room is whatever window.__np says; the 2 s poll is run by hand, and the
# state socket's events are sent by hand.
ROOM = r"""
window.__np = null;
window.__bus = [];
globalThis.setInterval = (fn) => { window.__poll = fn; return 1; };
globalThis.clearInterval = () => {};
stateBus = { subscribe: (fn) => { window.__bus.push(fn); return () => {}; } };
(() => {
  const get = apiGet;
  apiGet = (p) => {
    if (p === '/api/music/now-playing' && window.__np && !window.__holdNext) {
      __note('GET ' + p);
      return Promise.resolve(JSON.parse(JSON.stringify([window.__np])));
    }
    return get(p);
  };
})();
"""

ROOM_HELPERS = r"""
// The room plays library track `n` (null: a song that is not in the queue).
const room = (n, extra) => Object.assign({
  room_id: 'office', state: 'play', elapsed_sec: 10 * n, track_id: n, song_id: 100 + n,
  song: { file: 'x/' + n + '.mp3', title: 'Track ' + n, artist: 'A', duration_sec: 300 + n },
}, extra || {});
const set = (np) => { W().__np = np; };
const poll = async () => { await W().__poll(); await step(); };
// Everything the bar and the full player describe, at once.
const shown = () => {
  const p = P();
  const at = p.playingIndex === undefined ? p.index : p.playingIndex;
  return { title: p.current.title, track: p.current.trackId, dur: p.durationSec, pos: p.positionSec,
           row: at >= 0 ? p.queue[at].title : null, cover: (p.current.coverUrl || '').split('?')[0] };
};
const casting = async (at) => {
  await playing(W().__q().map((it) => Object.assign(it, { coverUrl: '/c/' + it.trackId })), at, 0);
  set(room(at + 1));
  await castTo({ kind: 'room', roomId: 'office' });
  await poll();
};
"""


def _scenario(script: str) -> dict:
    return {"files": FILES, "component": "PlaybackProvider", "api": {}, "props": {}, "fnProps": [],
            "setup": PRELUDE + ROOM, "script": HELPERS + ROOM_HELPERS + script}


SCENARIOS = {
    # The room has moved by the time it answers the button.
    "next": _scenario(
        "await casting(0); const before = shown(); set(room(2)); P().next(); await step(); await step();"
        "return { before, after: shown() };"
    ),
    "previous": _scenario(
        "await casting(2); set(room(2)); P().prev(); await step(); await step(); return shown();"
    ),
    "natural_end": _scenario("await casting(0); set(room(2)); await poll(); return shown();"),
    "changed_elsewhere": _scenario(
        "await casting(0); set(room(3));"
        "W().__bus.forEach((fn) => fn({ type: 'music.now_playing.changed' })); await step(); await step();"
        "return shown();"
    ),
    "song_not_in_the_queue": _scenario(
        "await casting(0); set(room(9)); await poll(); const other = shown(); const stored = P().index;"
        "set(room(2)); await poll(); return { other, stored, back: shown() };"
    ),
    "row_picked": _scenario(
        # The room takes the jump; the next reading has not come yet.
        "await casting(0); W().__fail.push('/api/music/now-playing'); set(null);"
        "P().jumpTo(2); await step(); await step(); return shown();"
    ),
    "late_reading": _scenario(
        "await casting(0); W().__holdNext = true; const old = W().__poll();"
        "set(room(2)); await poll(); W().__release([room(1)]); await old; await step(); return shown();"
    ),
    "same_song_twice": _scenario(
        "const q = [1, 1, 3].map(W().__lib); q[1].uid = 'again';"
        "await playing(q, 0, 0); set(room(1)); await castTo({ kind: 'room', roomId: 'office' }); await poll();"
        "set(room(1, { song_id: 555 })); await poll(); return P().playingIndex;"
    ),
    # Pause: the room is read at once, and a reading asked before the press
    # that lands afterwards is not shown.
    "pause": _scenario(
        "await casting(0); W().__holdNext = true; const old = W().__poll();"
        "set(room(1, { state: 'pause' })); P().pause(); await step(); await step(); const atOnce = P().status;"
        "W().__release([room(1)]); await old; await step(); return { atOnce, later: P().status };"
    ),
    "resume": _scenario(
        "await casting(0); set(room(1, { state: 'pause' })); await poll(); set(room(1));"
        "P().play(); await step(); await step(); return P().status;"
    ),
    "edited_in_the_room_queue": _scenario(
        "await casting(0); set(room(3)); P().rereadRoom('den'); await step(); const other = shown().title;"
        "P().rereadRoom('office'); await step(); await step(); return [other, shown().title];"
    ),
    "close_while_casting": _scenario(
        "await casting(0); await P().closePlayer(); await poll(); return { current: P().current };"
    ),
    "back_after_previous": _scenario(
        "await casting(2); set(room(1)); await poll(); W().__np = room(1, { state: 'pause' });"
        "await castTo({ kind: 'browser' }); return { index: P().index, title: P().current.title };"
    ),
}

# A station sent to a room, read by the pure rule.
SCENARIOS["station"] = {
    "files": FILES, "component": "(window.__heard = _roomHeard, () => null)", "api": {}, "props": {},
    "fnProps": [], "setup": PRELUDE,
    "script": "const f = h.global('window').__heard;"
              "const q = [{ uid: 'r', kind: 'radio', title: 'Night FM', artist: '' }];"
              "const say = (np) => { const x = f(q, 0, np); return x && [x.at, x.item.title]; };"
              "return { named: say({ file: 'http://s', title: null }), words: say({ file: 'http://s', title: 'A Tune' }),"
              " another: say({ file: 'http://t', title: 'Other', other_stream: true }),"
              " library: say({ file: 'x.mp3', title: 'Song', track_id: 4 }), silent: say({}) };",
}
# The queue's rows: none is marked playing when the room's song is not one.
SCENARIOS["rows"] = {
    "files": FILES, "component": "PlayerQueueRows", "api": {}, "fnProps": [], "setup": PRELUDE,
    "props": {"queue": [{"uid": "a", "title": "One"}, {"uid": "b", "title": "Two"}], "index": 0, "playingAt": -1},
    "script": "h.render(); return h.findAll((e) => String(e.props.className || '').split(' ').includes('cur')).length;",
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("room-follow") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), "@" + str(spec)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _ok(driven: dict, name: str):
    d = driven[name]
    assert not (isinstance(d, dict) and "__harness_error" in d), d
    return d


def _song(n: int, **over) -> dict:
    return {"title": f"Track {n}", "track": n, "dur": 300 + n, "pos": 10 * n,
            "row": f"Track {n}", "cover": f"/c/{n}", **over}


def test_after_next_everything_describes_the_rooms_new_song(driven) -> None:
    d = _ok(driven, "next")
    assert d["before"] == _song(1) and d["after"] == _song(2)


def test_previous_a_songs_end_and_a_change_made_elsewhere_follow_too(driven) -> None:
    assert _ok(driven, "previous") == _song(2)
    assert _ok(driven, "natural_end") == _song(2)
    assert _ok(driven, "changed_elsewhere") == _song(3)


def test_a_song_this_browser_never_queued_is_shown_as_itself(driven) -> None:
    d = _ok(driven, "song_not_in_the_queue")
    assert d["other"] == _song(9, row=None, cover="/api/music/library/9/cover")
    assert d["stored"] == 0 and d["back"] == _song(2)


def test_a_picked_row_shows_the_picked_song_at_once(driven) -> None:
    assert _ok(driven, "row_picked") == _song(3, pos=0, dur=200)


def test_a_reading_that_lands_late_does_not_bring_the_old_song_back(driven) -> None:
    assert _ok(driven, "late_reading") == _song(2)


def test_the_same_song_twice_moves_to_the_second_row(driven) -> None:
    assert _ok(driven, "same_song_twice") == 1


def test_stop_and_close_takes_the_bar_away(driven) -> None:
    assert _ok(driven, "close_while_casting") == {"current": None}


def test_coming_back_picks_up_on_an_earlier_song(driven) -> None:
    assert _ok(driven, "back_after_previous") == {"index": 0, "title": "Track 1"}


def test_a_station_sent_to_a_room_stays_named_until_the_room_leaves_it(driven) -> None:
    assert _ok(driven, "station") == {
        "named": [0, "Night FM"], "words": [0, "A Tune"], "another": [-1, "Other"],
        "library": [-1, "Song"], "silent": None,
    }


def test_no_row_is_marked_playing_for_a_song_the_queue_does_not_hold(driven) -> None:
    assert _ok(driven, "rows") == 0


def test_pause_and_resume_show_at_once_without_flicking_back(driven) -> None:
    assert _ok(driven, "pause") == {"atOnce": "paused", "later": "paused"}
    assert _ok(driven, "resume") == "playing"


def test_the_player_rereads_only_the_room_it_is_casting_to(driven) -> None:
    assert _ok(driven, "edited_in_the_room_queue") == ["Track 1", "Track 3"]
