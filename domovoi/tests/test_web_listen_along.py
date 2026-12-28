"""Listen along on the dashboard: this browser plays a room's live stream
while the room plays on (web/static/player.jsx ``_laController``, the same
``/api/music/listen/…`` routes the phones use).

Run in domovoi/tests/jsx_interact_harness.js with the cast tests' sandbox
(test_web_player_cast.py), plus audio elements that take events, a clock the
scenario moves, and timers the scenario fires. No browser hears anything
here: what is pinned is what the page asks of the house and of the element.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domovoi.tests.test_web_player_cast import HARNESS, HELPERS, MEDIA_SESSION, PRELUDE

REPO_ROOT = Path(__file__).resolve().parents[2]
FILES = ["web/static/components.jsx", "web/static/player.jsx"]
STREAM = "http://test:8001"

SETUP = PRELUDE + MEDIA_SESSION + r"""
window.__now = 100000;
Date.now = () => window.__now;
window.__ticks = [];
globalThis.setInterval = (fn, ms) => { window.__ticks.push({ fn, ms }); return window.__ticks.length; };
globalThis.clearInterval = (id) => { if (window.__ticks[id - 1]) window.__ticks[id - 1].fn = null; };
window.__later = [];
(() => {
  const real = setTimeout;
  globalThis.setTimeout = (fn, ms) => (ms >= 1000 ? window.__later.push(fn) : real(fn, ms));
})();
window.__on = {};
document.addEventListener = (type, fn) => { window.__on[type] = fn; };
window.addEventListener = (type, fn) => {
  const key = 'window.' + type;
  const was = window.__on[key];    // the listening history watches pagehide too
  window.__on[key] = type === 'pagehide' && was ? (ev) => { was(ev); fn(ev); } : fn;
};
const __plain = Audio;
globalThis.Audio = function () {
  const el = __plain();
  const on = {};
  const n = window.__audios.length - 1;
  el.addEventListener = (t, f) => { (on[t] = on[t] || []).push(f); };
  el.fire = (t) => (on[t] || []).forEach((f) => f());
  el.removeAttribute = () => { el._src = ''; window.__log.push('el' + n + '.quiet'); };
  el.volume = 1; el.muted = false; el.error = null; el.ended = false;
  el.span = null;       // [newest buffered second, seekable]
  Object.defineProperty(el, 'buffered', { get: () => (el.span == null ? { length: 0 }
    : { length: 1, end: () => el.span[0] }) });
  Object.defineProperty(el, 'seekable', { get: () => ({ length: el.span && el.span[1] ? 1 : 0 }) });
  return el;
};
"""

JOIN = {
    "room_id": "kitchen", "host_room": "kitchen", "stream_url": STREAM, "state": "play",
    "listeners": [], "heartbeat_sec": 15,
}


def _np(state="play", title="Song one", elapsed=3, room="kitchen", url="http://192.0.2.9:8001"):
    return [{"room_id": room, "state": state, "elapsed_sec": elapsed, "stream_url": url,
             "song": {"title": title, "artist": "A", "duration_sec": 200}, "track_id": None}]


def _api(**over):
    api = {
        "GET /api/music/now-playing": _np(),
        "POST /api/music/listen/join": JOIN,
        "POST /api/music/listen/heartbeat": dict(JOIN, listening=True),
        "POST /api/music/listen/leave": {"left": "kitchen"},
    }
    api.update(over)
    return api


LISTEN = r"""
// The element listening along is the one made last; the player's own are
// el0 and el1.
const la = () => W().__audios[W().__audios.length - 1];
const L = () => P().listening;
const join = async (room = 'kitchen') => {
  const done = P().listenTo(room, 'Kitchen'); await done; await step(); await step();
};
const start = async () => { h.render(); await join(); };
// Every tick still running, `sec` seconds later.
const tick = async (sec = 3) => {
  W().__now += sec * 1000;
  W().__ticks.filter((t) => t.fn).forEach((t) => t.fn());
  await step(); await step();
};
const later = async () => { W().__later.splice(0).forEach((fn) => fn()); await step(); };
const posts = () => log().filter((l) => l.startsWith('POST '));
const notice = () => (P().listenNotice ? P().listenNotice.text : null);
"""


def _scenario(script, *, api=None, setup="", component="PlaybackProvider", files=None, props=None):
    return {
        "files": files or FILES, "component": component, "api": api or _api(), "props": props or {},
        "fnProps": [], "setup": SETUP + setup, "script": HELPERS + LISTEN + script,
    }


SCENARIOS = {
    "starts": _scenario(
        "await playing(W().__q(), 0, 12);"
        "const done = P().listenTo('kitchen', 'Kitchen');"
        # Before anything is awaited: the element is made and played (the tap).
        "const inTap = log().filter((l) => l.startsWith('el'));"
        "await done; await step(); await step();"
        "return { inTap, posts: posts(), src: la().src, paused: la().paused, own: el0().paused,"
        "         bar: L(), status: P().status };",
    ),
    "follows_song_and_handoff": _scenario(
        "await start();"
        "h.api['GET /api/music/now-playing'] = [{ room_id: 'kitchen', state: 'play', elapsed_sec: 1,"
        "  song: { title: 'Song two', artist: 'B', duration_sec: 90 } }];"
        "await tick(); const title = L().title;"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: true, room_id: 'kitchen',"
        "  host_room: 'den', stream_url: 'http://test:8002', state: 'play', listeners: [] };"
        "clear(); await tick(15);"
        "return { title, host: L().host, src: la().src, posts: posts() };",
    ),
    "falls_behind": _scenario(
        # The room skips or seeks inside the live stream: nothing to do here
        # but not fall behind it.
        "await start(); const out = [];"
        "la().span = [3, true]; la().currentTime = 1; await tick(); out.push(la().currentTime);"
        "la().span = [20, true]; la().currentTime = 6; await tick(); out.push(la().currentTime);"
        "la().span = [40, true]; la().currentTime = 24; await tick(); out.push(la().currentTime);"
        "await tick(21); out.push(la().currentTime);"
        "return out;",
    ),
    "back_from_the_background": _scenario(
        "await start(); la().span = [30, true]; la().currentTime = 26; clear();"
        "W().__on['visibilitychange'](); await step();"
        "return { at: la().currentTime, posts: posts() };",
    ),
    "pause_and_resume": _scenario(
        "await start(); const np = (s) => [{ room_id: 'kitchen', state: s, elapsed_sec: 5,"
        "  song: { title: 'Song one', artist: 'A', duration_sec: 200 } }];"
        "h.api['GET /api/music/now-playing'] = np('pause'); await tick(); const a = L().state;"
        "h.api['GET /api/music/now-playing'] = np('play'); await tick(); const b = L().state;"
        "return { a, b, roomPosts: posts().filter((l) => !l.includes('/listen/')) };",
    ),
    "room_stops": _scenario(
        "await start(); clear();"
        "h.api['GET /api/music/now-playing'] = [{ room_id: 'kitchen', state: 'stop' }];"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'stopped',"
        "  message: 'The music in Kitchen stopped.' };"
        "await tick();"
        "return { bar: L(), notice: notice(), acts: acts() };",
    ),
    "forgotten_rejoins_once": _scenario(
        "await start(); clear();"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'not_listening' };"
        "await tick(15); const first = { on: !!L(), posts: posts() };"
        "h.api['POST /api/music/listen/join'] = { __error: { status: 409, message: 'x' } };"
        "clear(); await tick(15);"
        "return { first, second: { on: !!L(), notice: notice() } };",
    ),
    "stream_never_plays": _scenario(
        "await start();"
        "for (let i = 0; i < 4; i++) { la().fire('error'); await step(); await later(); }"
        "return { bar: L(), notice: notice(), left: posts().some((l) => l.includes('/listen/leave')) };",
    ),
    "stream_drops_and_comes_back": _scenario(
        "await start(); la().fire('playing'); await step(); clear();"
        "for (let i = 0; i < 6; i++) { la().fire('error'); await step(); await later(); }"
        "const bar = L(); la().fire('playing'); await step();"
        "return { reconnecting: bar.reconnecting, after: L().reconnecting,"
        "         opened: log().filter((l) => l.includes('.src=http')).length };",
    ),
    "refused_without_a_tap": _scenario(
        "await start(); la().pause(); la().fire('pause'); await step();"
        "const needs = L().needsTap; P().tapToHear(); await step();"
        "return { needs, after: L().needsTap, playing: !la().paused };",
    ),
    "a_tap_is_needed_to_start_again": _scenario(
        "await start(); la().pause(); la().fire('pause'); await step(); clear();"
        "W().__on['visibilitychange'](); await step();"
        "la().fire('error'); await step(); await later();"
        "return { paused: la().paused, needs: L().needsTap };",
    ),
    "no_rejoin_after_a_long_sleep": _scenario(
        "await start(); clear();"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'not_listening' };"
        "await tick(3600);"
        "return { bar: L(), joins: posts().filter((l) => l.includes('/listen/join')).length };",
    ),
    "the_house_names_another_room": _scenario(
        "await start();"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: true, room_id: 'den',"
        "  host_room: 'den', stream_url: 'http://test:8002', state: 'play' };"
        "await tick(15); return { room: L().room, name: L().name };",
    ),
    "a_late_answer_about_the_room_left": _scenario(
        "await start(); W().__holdPost = '/api/music/listen/heartbeat'; await tick(15);"
        "h.api['POST /api/music/listen/join'] = { room_id: 'den', host_room: 'den',"
        "  stream_url: 'http://test:8002', state: 'play', heartbeat_sec: 15 };"
        "await join('den');"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'stopped',"
        "  message: 'The music in Kitchen stopped.' };"
        "W().__releasePost(); await step(); await step();"
        "return { room: L() && L().room, src: la().src };",
    ),
    "lyrics_follow_what_is_heard": _scenario(
        # 2 s received and not yet heard: the room's 40 s is 38 s here.
        "await start(); la().span = [10, true]; la().currentTime = 8;"
        "h.api['GET /api/music/now-playing'] = [{ room_id: 'kitchen', state: 'play', track_id: 7,"
        "  elapsed_sec: 40, song: { title: 'Song one', duration_sec: 200 } }];"
        "await tick(); const first = { np: L().np, measured: L().measured };"
        "h.api['GET /api/music/now-playing'][0].state = 'pause'; await tick();"
        "const paused = L().np.elapsed_sec;"
        "la().span = null; h.api['GET /api/music/now-playing'][0].state = 'play'; await tick();"
        "return { first, paused, unmeasured: [L().np.elapsed_sec, L().measured] };",
    ),
    "lyrics_of_the_rooms_song": _scenario(
        "h.render(); const id = W().lyricsTrackIdFor;"
        "return [id({ listening: { np: { track_id: 7 } }, target: { kind: 'browser' },"
        "             current: { kind: 'library', trackId: 1 } }),"
        "        id({ listening: { np: null }, target: { kind: 'browser' },"
        "             current: { kind: 'library', trackId: 1 } })];",
        files=FILES + ["web/static/lyrics.jsx"],
    ),
    "a_video_ends_it": _scenario(
        "await start(); W().__on['play']({ target: { muted: true } }); await step();"
        "const muted = !!L(); W().__on['play']({ target: la() }); await step(); const own = !!L();"
        "W().__on['play']({ target: { muted: false } }); await step();"
        "return { muted, own, bar: L(), paused: la().paused };",
    ),
    "a_cast_session_stays_with_its_room": _scenario(
        "await castingToOffice(); await join(); return { upNext: P().upNext };",
    ),
    "play_here_ends_it": _scenario(
        "await playing(W().__q(), 0, 9); await join(); const a = la(); clear();"
        "P().playItems(W().__q(), 2); await step();"
        "return { bar: L(), stream: a.paused, own: el0().paused, posts: posts(), acts: acts() };",
    ),
    "cast_ends_it": _scenario(
        "await playing(W().__q(), 0, 9); await join(); const a = la();"
        "await castTo({ kind: 'room', roomId: 'office' });"
        "return { bar: L(), stream: a.paused, state: state() };",
    ),
    "a_cast_is_let_go_of": _scenario(
        "await castingToOffice(); await join();"
        "return { state: state(), roomPosts: posts().filter((l) => !l.includes('/listen/')) };",
    ),
    "a_followed_cast_is_let_go_of": _scenario(
        # The room went on to Track 4 while cast: this browser's player
        # holds that song, waiting, when the cast is let go of.
        "await castingToOffice();"
        "h.api['GET /api/music/now-playing'] = [{ room_id: 'office', state: 'play', track_id: 4,"
        "  elapsed_sec: 30, song: { title: 'Track 4', artist: 'A', duration_sec: 200 } }];"
        "W().__ticks.filter((t) => t.fn).forEach((t) => t.fn()); await step(); await step();"
        "await join(); const lock = h.global('navigator').mediaSession.metadata.title;"
        "await P().stopListening(); await step();"
        "return { lock, index: P().index, src: el0().src, paused: el0().paused, status: P().status };",
    ),
    "leave": _scenario(
        "await start(); const a = la(); clear(); await P().stopListening(); await step();"
        "return { bar: L(), stream: a.paused, posts: posts() };",
    ),
    "leave_while_joining": _scenario(
        "h.render(); const done = P().listenTo('kitchen', 'Kitchen'); P().stopListening();"
        "await done; await step(); await step();"
        "return { bar: L(), playing: !la().paused, posts: posts() };",
    ),
    "refused_join": _scenario(
        "await playing(W().__q(), 0, 9); clear(); await join();"
        "return { bar: L(), notice: notice(), own: el0().paused };",
        api=_api(**{"POST /api/music/listen/join": {"__error": {"status": 409, "detail": {
            "detail": {"code": "nothing_playing", "message": "Nothing is playing in Kitchen."}}}}}),
    ),
    "foreign_stream": _scenario(
        "h.render(); await join();"
        "return { bar: L(), notice: notice(), opened: log().filter((l) => l.includes('.src=http')) };",
        api=_api(**{"POST /api/music/listen/join": dict(JOIN, stream_url="http://example.net:8001")}),
    ),
    "keys_never_reach_the_room": _scenario(
        "await start(); clear();"
        "for (const key of [' ', 'n', 'p']) W().__on['window.keydown']({ key, target: {}, preventDefault() {} });"
        "P().toggle(); P().play(); P().next(); P().prev(); await step();"
        "const ms = Object.keys(W().__ms).sort(); const before = acts();"
        "W().__ms.pause(); await step();"
        "return { ms, before, bar: L(), roomPosts: posts().filter((l) => !l.includes('/listen/')) };",
    ),
    "bar_buttons_drive_the_room": _scenario(
        "await start(); clear(); await P().listenControl('pause'); await step();"
        "return { posts: posts(), state: L().state };",
    ),
    "a_slowed_background_tab_still_beats": _scenario(
        # No tick runs; the sound arriving keeps the heartbeat on time.
        "await start(); clear(); W().__now += 15000; la().fire('timeupdate'); await step();"
        "la().fire('timeupdate'); await step(); return { posts: posts() };",
    ),
    "back_after_the_house_dropped_it": _scenario(
        "await start(); W().__holdPost = '/api/music/listen/heartbeat'; W().__now += 90000;"
        "W().__on['visibilitychange'](); await step();"
        "const waiting = { muted: la().muted, saying: L().reconnecting };"
        "W().__releasePost(); await step(); await step();"
        "return { waiting, after: { muted: la().muted, saying: L().reconnecting } };",
    ),
    "a_sleep_with_the_page_in_front": _scenario(
        "await start(); W().__holdPost = '/api/music/listen/heartbeat'; await tick(90);"
        "const waiting = la().muted; W().__releasePost(); await step(); await step();"
        "return { waiting, after: la().muted };",
    ),
    "no_answer_after_a_sleep": _scenario(
        "await start(); const ok = h.api['POST /api/music/listen/heartbeat'];"
        "h.api['POST /api/music/listen/heartbeat'] = { __error: { status: 502, message: 'x' } };"
        "W().__now += 90000; W().__on['visibilitychange'](); await step(); await step();"
        "const silent = la().muted;"
        "h.api['POST /api/music/listen/heartbeat'] = ok; await tick(3);"
        "return { silent, after: la().muted };",
    ),
    "a_refused_move_stays_muted": _scenario(
        "await start(); P().toggleMute(); await step(); const first = la().muted;"
        "h.api['POST /api/music/listen/join'] = { __error: { status: 409, message: 'x' } };"
        "const done = P().listenTo('den', 'Den'); const moving = la().muted;"
        "await done; await step(); await step();"
        "return { first, moving, after: la().muted };",
    ),
    "a_later_gap_joins_again": _scenario(
        "await start();"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'not_listening' };"
        "await tick(15); clear(); await tick(70);"
        "return { on: !!L(), joins: posts().filter((l) => l.includes('/listen/join')).length };",
    ),
    "hidden_waiting_for_a_tap": _scenario(
        "await start(); la().pause(); la().fire('pause'); await step(); W().__doc.hidden = true;"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'not_listening' };"
        "clear(); await tick(70);"
        "return { bar: L(), joins: posts().filter((l) => l.includes('/listen/join')).length };",
        setup="window.__doc = document;",
    ),
    "in_front_waiting_for_a_tap": _scenario(
        "await start(); la().pause(); la().fire('pause'); await step();"
        "h.api['POST /api/music/listen/heartbeat'] = { listening: false, reason: 'not_listening' };"
        "clear(); await tick(15);"
        "return { on: !!L(), joins: posts().filter((l) => l.includes('/listen/join')).length };",
    ),
    "woken_by_the_sound": _scenario(
        # The sound runs before any tick does.
        "await start(); W().__holdPost = '/api/music/listen/heartbeat'; W().__now += 90000;"
        "la().fire('timeupdate'); await step(); const waiting = la().muted;"
        "W().__releasePost(); await step(); await step();"
        "return { waiting, after: la().muted };",
    ),
    "the_tab_closes": _scenario(
        "await start(); clear(); W().__on['window.pagehide']({ persisted: true }); await step();"
        "const kept = !!L(); W().__on['window.pagehide']({ persisted: false }); await step();"
        "return { kept, bar: L(), posts: posts() };",
    ),
    "listen_along_during_a_hand_back": _scenario(
        "await castingToOffice(); const back = P().castTo({ kind: 'browser' });"
        "const joined = P().listenTo('kitchen', 'Kitchen');"
        "await back; await joined; await step(); await step();"
        "return { phase: L() && L().phase, own: el0().paused };",
        # The room being left is playing, so the hand-back would play here.
        api=_api(**{"GET /api/music/now-playing": _np(room="office") + _np()}),
    ),
    "a_song_added_while_listening_waits": _scenario(
        # No queue yet, so the player's own elements are made only now.
        "await start(); clear(); P().enqueue(W().__q()[0]); await step(); await step();"
        "return { on: !!L(), played: log().filter((l) => l.includes('.play ')),"
        "         held: log().some((l) => /^el[0-9]+[.]src=/.test(l)), queued: P().queue.length };",
    ),
    "who_may": _scenario(
        "h.render(); const np = (o) => Object.assign({ room_id: 'kitchen', state: 'play',"
        " stream_url: 'http://test:8001' }, o);"
        "const can = () => P().canListenTo(np({}));"
        "const out = { paired: can(), quiet: P().canListenTo(np({ state: 'stop' })),"
        "  paused: P().canListenTo(np({ state: 'pause' })),"
        "  noStream: P().canListenTo(np({ stream_url: null })) };"
        "const auth = W().__auth; auth.isPaired = () => false; auth.isLoggedIn = () => false;"
        # A cookie alone is refused by the device tier: no button for it.
        "auth.status = { setup_complete: true, authenticated: true }; out.guest = can();"
        "auth.status = { setup_complete: false }; out.unclaimed = can();"
        "auth.isPaired = () => true; W().location.protocol = 'https:'; out.https = can();"
        "return out;",
        setup="window.__auth = Auth; Auth.isPaired = () => true;",
    ),
}


def _button(*, listening="null", can="true"):
    return (
        "const calls = [];"
        "W().PlaybackContext._value = { listening: %s, canListenTo: () => %s,"
        "  listenTo: (r, n) => calls.push(['listen', r, n]), stopListening: () => calls.push(['leave']) };"
        "h.render();"
        "const b = h.find({ type: 'button' });"
        "const label = b && b.props['aria-label'];"
        "if (b) await h.click({ type: 'button' });"
        "return { label, calls };" % (listening, can)
    )


_ROOM_PROPS = {"np": {"room_id": "kitchen", "state": "play"}, "name": "Kitchen"}
SCENARIOS.update({
    "button": _scenario(_button(), component="ListenAlongButton", props=_ROOM_PROPS),
    "button_hidden": _scenario(_button(can="false"), component="ListenAlongButton", props=_ROOM_PROPS),
    "button_listening": _scenario(
        _button(listening="{ phase: 'on', room: 'kitchen', host: 'kitchen' }"),
        component="ListenAlongButton", props=_ROOM_PROPS),
    "bar_lyrics": _scenario(
        "h.render(); const b = h.find((el) => el.props && el.props['aria-label'] === 'lyrics');"
        "return { there: !!b };",
        component="ListenAlongBar",
        props={"lyrics": True, "p": {"volume": 1, "muted": False, "listening": {
            "phase": "on", "name": "Kitchen", "host": "kitchen", "state": "play"}}},
    ),
    "bar": _scenario(
        "const calls = []; h.render();"
        "return { text: h.text(), buttons: h.findAll({ type: 'button' })"
        "  .map((b) => b.props['aria-label']), room: h.findAll({ type: 'input' }).length };",
        component="ListenAlongBar",
        props={"p": {"volume": 1, "muted": False, "listening": {
            "phase": "on", "name": "Kitchen", "host": "kitchen", "state": "play",
            "title": "Song one", "artist": "A", "volumeSettable": False}}},
    ),
})


@pytest.fixture(scope="module")
def results(tmp_path_factory):
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("listen_along") / "scenarios.json"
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


def _room_commands(posts):
    return [p for p in posts if "/listen/" not in p]


def test_it_starts_in_the_tap_and_quiets_only_this_browser(results):
    r = results["starts"]
    assert any(line.split()[0].endswith(".play") for line in r["inTap"])
    assert r["src"] == STREAM + "/" and r["paused"] is False
    assert r["own"] is True and r["status"] == "paused"
    assert r["bar"]["phase"] == "on" and r["bar"]["name"] == "Kitchen"
    assert r["posts"] == ['POST /api/music/listen/join {"room_id":"kitchen","device_id":"dev-1"}']


def test_it_follows_the_song_and_a_hand_off(results):
    r = results["follows_song_and_handoff"]
    assert r["title"] == "Song two"
    assert r["host"] == "den" and r["src"] == "http://test:8002/"
    assert not _room_commands(r["posts"])


def test_it_jumps_only_when_it_has_fallen_behind_and_not_twice_at_once(results):
    #            small buffer, 14 s behind, again too soon, after 20 s
    assert results["falls_behind"] == [1, 18.5, 24, 38.5]


def test_coming_back_to_the_page_asks_the_house_and_catches_up(results):
    r = results["back_from_the_background"]
    assert r["at"] == 28.5
    assert any("/listen/heartbeat" in p for p in r["posts"])


def test_a_room_pause_and_resume_show_here_and_nothing_is_sent_to_the_room(results):
    assert results["pause_and_resume"] == {"a": "pause", "b": "play", "roomPosts": []}


def test_the_room_stopping_ends_it_with_the_houses_sentence(results):
    r = results["room_stops"]
    assert r["bar"] is None and r["notice"] == "The music in Kitchen stopped."
    assert not _room_commands([a for a in r["acts"] if a.startswith("POST ")])


def test_a_forgotten_browser_joins_again_quietly_then_says_so(results):
    r = results["forgotten_rejoins_once"]
    assert r["first"]["on"] is True
    assert sum("/listen/join" in p for p in r["first"]["posts"]) == 1
    assert r["second"] == {"on": False, "notice": "This browser isn't listening along any more."}


def test_a_stream_this_browser_cant_play_ends_with_a_plain_line(results):
    r = results["stream_never_plays"]
    assert r == {"bar": None, "left": True,
                 "notice": "This browser couldn't play the music from Kitchen."}


def test_a_stream_that_played_is_reopened_for_as_long_as_it_takes(results):
    assert results["stream_drops_and_comes_back"] == {"reconnecting": True, "after": False, "opened": 6}


def test_paused_by_something_else_offers_a_tap(results):
    assert results["refused_without_a_tap"] == {"needs": True, "after": False, "playing": True}


def test_after_something_else_paused_it_nothing_sounds_without_a_tap(results):
    assert results["a_tap_is_needed_to_start_again"] == {"paused": True, "needs": True}


def test_hours_later_a_forgotten_browser_does_not_start_by_itself(results):
    assert results["no_rejoin_after_a_long_sleep"] == {"bar": None, "joins": 0}


def test_a_slowed_background_tab_still_beats_while_sound_arrives(results):
    posts = results["a_slowed_background_tab_still_beats"]["posts"]
    assert sum("/listen/heartbeat" in p for p in posts) == 1


def test_back_after_a_long_gap_it_sounds_nothing_until_the_house_answers(results):
    r = results["back_after_the_house_dropped_it"]
    assert r["waiting"] == {"muted": True, "saying": True}
    assert r["after"] == {"muted": False, "saying": False}


def test_a_sleep_with_the_page_in_front_is_silent_until_the_house_answers(results):
    assert results["a_sleep_with_the_page_in_front"] == {"waiting": True, "after": False}


def test_no_answer_after_a_sleep_stays_silent_and_asks_again(results):
    assert results["no_answer_after_a_sleep"] == {"silent": True, "after": False}


def test_a_muted_browser_stays_muted_through_a_refused_move(results):
    assert results["a_refused_move_stays_muted"] == {"first": True, "moving": True, "after": True}


def test_a_later_gap_joins_again(results):
    assert results["a_later_gap_joins_again"] == {"on": True, "joins": 1}


def test_a_hidden_tab_waiting_for_a_tap_does_not_join_again(results):
    assert results["hidden_waiting_for_a_tap"] == {"bar": None, "joins": 0}
    assert results["in_front_waiting_for_a_tap"] == {"on": True, "joins": 1}


def test_sound_after_a_sleep_is_silent_until_the_house_answers(results):
    assert results["woken_by_the_sound"] == {"waiting": True, "after": False}


def test_closing_the_tab_leaves(results):
    r = results["the_tab_closes"]
    assert r["kept"] is True and r["bar"] is None
    assert sum("/listen/leave" in p for p in r["posts"]) == 1


def test_a_hand_back_on_its_way_does_not_cancel_a_newer_listen_along(results):
    assert results["listen_along_during_a_hand_back"] == {"phase": "on", "own": True}


def test_a_song_added_to_an_empty_queue_waits_while_listening(results):
    assert results["a_song_added_while_listening_waits"] == {
        "on": True, "played": [], "held": True, "queued": 1}


def test_the_bar_names_the_room_its_buttons_act_on(results):
    assert results["the_house_names_another_room"] == {"room": "den", "name": "den"}


def test_an_answer_about_the_room_left_changes_nothing(results):
    assert results["a_late_answer_about_the_room_left"] == {"room": "den", "src": "http://test:8002/"}


def test_lyrics_follow_the_rooms_clock_as_heard_here(results):
    r = results["lyrics_follow_what_is_heard"]
    assert r["first"]["np"]["elapsed_sec"] == 38 and r["first"]["measured"] is True
    assert r["first"]["np"]["track_id"] == 7 and r["first"]["np"]["room_id"] == "kitchen"
    assert r["paused"] == 40 and r["unmeasured"] == [40, True]


def test_the_lyrics_are_the_rooms_song_never_this_browsers(results):
    assert results["lyrics_of_the_rooms_song"] == [7, None]


def test_a_video_starting_on_the_page_ends_it(results):
    r = results["a_video_ends_it"]
    assert r == {"muted": True, "own": True, "bar": None, "paused": True}


def test_letting_go_of_a_cast_leaves_its_up_next_with_the_room(results):
    assert results["a_cast_session_stays_with_its_room"]["upNext"] is None


def test_play_here_ends_it_without_two_things_playing(results):
    r = results["play_here_ends_it"]
    assert r["bar"] is None and r["stream"] is True and r["own"] is False
    assert r["posts"] == ['POST /api/music/listen/leave {"device_id":"dev-1"}']


def test_casting_ends_it(results):
    r = results["cast_ends_it"]
    assert r["bar"] is None and r["stream"] is True and r["state"]["room"] == "office"


def test_joining_lets_go_of_a_cast_and_leaves_that_room_playing(results):
    r = results["a_cast_is_let_go_of"]
    assert r["state"]["kind"] == "browser" and r["roomPosts"] == []


def test_after_a_cast_that_followed_the_room_this_browser_holds_that_song(results):
    assert results["a_followed_cast_is_let_go_of"] == {
        "lock": "Listening along with Kitchen", "index": 3, "src": "/a/4", "paused": True, "status": "paused"}


def test_leaving_stops_here_only(results):
    r = results["leave"]
    assert r["bar"] is None and r["stream"] is True
    assert r["posts"] == ['POST /api/music/listen/leave {"device_id":"dev-1"}']


def test_leaving_while_the_house_is_answering_plays_nothing(results):
    r = results["leave_while_joining"]
    assert r["bar"] is None and r["playing"] is False
    assert not r["posts"] or r["posts"][-1].startswith("POST /api/music/listen/leave")


def test_a_refused_join_says_why_and_leaves_this_browser_playing(results):
    assert results["refused_join"] == {
        "bar": None, "notice": "Nothing is playing in Kitchen.", "own": False}


def test_a_stream_that_isnt_the_houses_is_never_opened(results):
    r = results["foreign_stream"]
    assert r["bar"] is None and r["opened"] == []
    assert r["notice"] == "Couldn't listen along in Kitchen."


def test_keys_and_headset_buttons_never_reach_the_room(results):
    r = results["keys_never_reach_the_room"]
    assert r["ms"] == ["pause", "play", "stop"]
    assert r["before"] == [] and r["roomPosts"] == [] and r["bar"] is None


def test_the_bars_buttons_act_on_the_room_as_on_the_phones(results):
    r = results["bar_buttons_drive_the_room"]
    assert r == {"posts": ["POST /api/music/pause/kitchen"], "state": "pause"}


def test_it_is_offered_only_where_it_works(results):
    assert results["who_may"] == {
        "paired": True, "paused": True, "quiet": False, "noStream": False,
        "guest": False, "unclaimed": True, "https": False}


def test_the_button_says_listen_along_or_leave_or_is_not_there(results):
    assert results["button"] == {"label": "Listen along with Kitchen",
                                 "calls": [["listen", "kitchen", "Kitchen"]]}
    assert results["button_hidden"] == {"label": None, "calls": []}
    assert results["button_listening"] == {"label": "stop listening along with Kitchen",
                                           "calls": [["leave"]]}


def test_the_bar_names_the_room_and_hides_a_slider_that_could_not_work(results):
    r = results["bar"]
    assert "Listening along with Kitchen" in " ".join(r["text"])
    assert "stop listening along with Kitchen" in r["buttons"]
    assert r["room"] == 0


def test_the_bar_offers_lyrics_when_the_room_has_a_library_song(results):
    assert results["bar_lyrics"] == {"there": True}
    assert results["bar"]["buttons"].count("lyrics") == 0


def test_the_home_and_music_cards_carry_the_button():
    home = (REPO_ROOT / "web/static/home.jsx").read_text(encoding="utf-8")
    music = (REPO_ROOT / "web/static/music.jsx").read_text(encoding="utf-8")
    assert "<ListenAlongButton np={np} name={name}" in home
    assert "<ListenAlongButton np={np} className=\"np-listen\"/>" in music
