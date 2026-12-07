"""Music → Smart matching: song recognition's status, and the library
re-match ("Check song names"), Needs review and Undo, on the dashboard.

The owner once needed curl three times to run the re-match's dry run (the
household token isn't an admin session, writes need X-Requested-With, the
host name didn't resolve). The Music page now has a "Smart matching" tab,
shown only while song recognition (``library_enricher_enabled``) is on:

* everyone sees what it is doing (``GET /api/music/library/matching``:
  counts only) and nothing they could press;
* a signed-in admin on a set-up Domovoi also gets "Check song names" (the
  dry run, ``POST /api/music/library/enrich/rematch`` with no body, a
  ``202`` followed through the status route), the list with a tick box per
  song (all ticked but the bad-encoding rows, which can't be applied),
  Apply selected (the dry run's ``batch_id`` and the ticked ``track_ids``)
  and Apply all (the ``batch_id`` alone), a ``409`` "the library changed"
  said as a sentence with "Check again", Needs review (accept a candidate,
  edit the names, or skip), recent batches of name changes each with an
  Undo behind a confirmation, and a link to the setting.

Driven through domovoi/tests/jsx_interact_harness.js (the dashboard's own
Babel, a small stateful React; the data layer scripted). DB-free; needs
``node``. The summary route itself: test_web_smart_matching_db.py.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
FILES = ["web/static/components.jsx", "web/static/library_tools.jsx"]
PAGE_FILES = ["web/static/components.jsx", "web/static/music.jsx", "web/static/library_tools.jsx"]

RUN = "POST /api/music/library/enrich/rematch"
STATUS = "GET /api/music/library/enrich/rematch/status"
BATCHES = "GET /api/music/library/tag-changes?limit=10"
UNDO = "POST /api/music/library/tag-changes/undo"
REVIEW = "GET /api/music/library-tools/review"
MATCHING = "GET /api/music/library/matching"

SUMMARY = {"enabled": True, "internet_allowed": True, "total": 6315, "matched": 5980,
           "disagreed": 120, "no_match": 201, "by_hand": 14, "waiting": 0, "needs_review": 14,
           "last_run_at": "2026-11-29T07:00:00+00:00"}

ROWS = [
    {"id": 11, "file": "Hearth Ensemble/01 Warm Stones.mp3",
     "db": {"title": "Cold Iron", "artist": "Hearth Ensemble", "album": "By The Hearth",
            "recording_id": "rec-1"},
     "file_tags": {"title": "Warm Stones", "artist": "Hearth Ensemble"},
     "reason": "title", "action": "restore_rematch",
     "action_label": "restore file names, then re-match",
     "put_back": {"title": "Warm Stones", "artist": "Hearth Ensemble", "album": "By The Hearth"},
     "shared_recording_with": [], "title_belongs_to": []},
    {"id": 12, "file": "uploads/kitchen dance (official video).mp3",
     "db": {"title": "Kitchen Waltz", "artist": "Oven Mitts", "album": None, "recording_id": "rec-2"},
     "file_tags": {"title": "kitchen dance (official video)", "artist": None},
     "reason": "no_artist", "action": "restore_review",
     "action_label": "restore only, needs review",
     "put_back": {"title": "kitchen dance", "artist": None, "album": None},
     "shared_recording_with": [], "title_belongs_to": []},
    {"id": 13, "file": "Attic/broken.flac",
     "db": {"title": "Bro�ken", "artist": "Attic Band", "album": None, "recording_id": "rec-3"},
     "file_tags": {"title": "Bro�ken", "artist": "Attic Band"},
     "reason": "bad_encoding", "action": "bad_encoding", "action_label": "bad encoding",
     "put_back": None, "shared_recording_with": [], "title_belongs_to": []},
]
PLAN = {"dry_run": True, "batch_id": "11111111-1111-4111-8111-111111111111",
        "counts": {"restore_rematch": 1, "restore_review": 1, "bad_encoding": 1, "total": 3},
        "checked": 6315, "unreadable": 0, "rows": ROWS}
DONE_DRY_RUN = {"job": {"id": "j1", "kind": "dry_run", "params": {}, "state": "done",
                        "started_at": "2026-11-29T10:00:00+00:00",
                        "finished_at": "2026-11-29T10:03:00+00:00", "error": None, "result": PLAN}}
APPLIED = {"applied": 160, "batch_id": "22222222-2222-4222-8222-222222222222",
           "dry_run_batch_id": PLAN["batch_id"], "rematch": 150, "review": 10,
           "changed_since": 0, "already_applied": False, "skipped": "", "sweep": "queued",
           "job_id": "j2"}
BATCH_LIST = {"batches": [
    {"batch_id": "22222222-2222-4222-8222-222222222222", "cause": "rematch", "changes": 160,
     "undone": 0, "first_at": "2026-11-29T10:05:00+00:00", "last_at": "2026-11-29T10:05:01+00:00"},
    {"batch_id": "33333333-3333-4333-8333-333333333333", "cause": "enrich", "changes": 4,
     "undone": 4, "first_at": "2026-11-20T10:05:00+00:00", "last_at": "2026-11-20T10:05:01+00:00"},
]}
REVIEW_ITEMS = {"items": [
    {"track_id": 21, "reason": "disagreed", "title": "Track 03", "artist": None, "album": None,
     "duration_sec": 200, "file": "Track 03.mp3",
     "candidates": [{"title": "Stone Soup", "artist": "Hearth Ensemble", "album": "By The Hearth",
                     "length_sec": 201, "score": 0.93, "sources": 12}]},
]}

NOT_ADMIN = ("Auth = { status: { authenticated: false }, subscribe: () => () => {},"
             " isLoggedIn: () => false, headers: () => ({}), modalOpen: false };")
BEFORE_SETUP = ("Auth = { status: { setup_complete: false }, subscribe: () => () => {},"
                " isLoggedIn: () => true, headers: () => ({}), modalOpen: false };")
QUIET = r"""
globalThis.__logs = [];
const __say = (lvl) => (...a) => globalThis.__logs.push([lvl, a.map(String).join(' ')]);
globalThis.console = { log: __say('log'), info: __say('info'), warn: __say('warn'),
                       error: __say('error'), debug: __say('debug') };
"""

HELPERS = r"""
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (pred) => {
  for (let i = 0; i < 100; i++) { await h.settle(); h.rerender(); if (pred()) return true; await wait(5); }
  return false;
};
const rowsShown = () => h.findAll((e) => e.type === 'div' && e.props.className === 'sn-row'
  && e.props['data-track'] != null).map((e) => e.props['data-track']);
const boxes = () => h.findAll((e) => e.type === 'input' && e.props.type === 'checkbox'
  && h.inside(e, (a) => a.props && a.props.className === 'sn-row' && a.props['data-track'] != null))
  .map((e) => ({ label: e.props['aria-label'], checked: !!e.props.checked, disabled: !!e.props.disabled }));
const buttons = () => h.findAll({ type: 'button' }).map((b) => b.text);
const inDialog = (text) => (e) => e.type === 'button' && String(e.text).includes(text)
  && h.inside(e, (a) => a.props && a.props.role === 'dialog');
const posts = (path) => h.calls.filter((c) => c.method === 'POST' && c.path === path).map((c) => c.body);
const open = async () => { h.render(); await h.settle(); h.rerender(); await until(() => true); };
"""


def scenario(script: str, api: dict | None = None, setup: str = "", props: dict | None = None,
             fns: tuple[str, ...] = ("fire",)) -> dict:
    return {"files": FILES, "component": "SmartMatchingTab",
            "props": {"summary": SUMMARY, "admin": True, "libraryTotal": 6315, "pollMs": 0,
                      **(props or {})},
            "fnProps": list(fns), "api": api or {}, "setup": setup, "script": HELPERS + script}


def page(script: str, matching: dict | None, setup: str = "") -> dict:
    api = {"GET /api/music/now-playing": [], "GET /api/playlists": [],
           "GET /api/music/library/stats": {"total_tracks": 0, "total_duration_sec": 0,
                                            "by_added_via": {}, "by_source": {}, "enriched_count": 0},
           "GET /api/acquisitions?limit=100": None,
           "GET /api/music/library?sort=added_desc": {"total": 0, "items": []},
           MATCHING: matching}
    return {"files": PAGE_FILES, "component": "MusicPage", "api": api,
            "setup": QUIET + setup, "script": HELPERS + script}


PAGE_TABS = r"""
await open();
const tabs = buttons();
let inside = null;
if (tabs.includes('Smart matching')) {
  await h.click({ type: 'button', text: 'Smart matching' });
  await until(() => true);
  inside = { text: h.text(), buttons: buttons() };
}
return { tabs, inside,
         actionCalls: h.calls.filter((c) => /rematch|tag-changes|library-tools/.test(c.path)) };
"""
VIEW = "await open(); return { text: h.text(), buttons: buttons(), calls: h.calls };"

SCENARIOS = {
    "page_on_admin": page(PAGE_TABS, SUMMARY),
    "page_on_member": page(PAGE_TABS, SUMMARY, setup=NOT_ADMIN),
    "page_off": page(PAGE_TABS, {**SUMMARY, "enabled": False}),
    "page_unknown": page(PAGE_TABS, None),
    "view_member": scenario(VIEW, props={"admin": False}),
    "view_before_setup": scenario(VIEW, setup=BEFORE_SETUP),
    "view_paused": scenario(VIEW, props={"admin": False, "summary": {**SUMMARY, "internet_allowed": False}}),
    "view_waiting": scenario(VIEW, props={"admin": False, "summary": {**SUMMARY, "waiting": 335}}),
    "view_admin": scenario(VIEW, api={STATUS: None, BATCHES: BATCH_LIST, REVIEW: REVIEW_ITEMS}),
    "check": scenario(r"""
await open();
const idle = { buttons: buttons(), text: h.text() };
h.api['GET /api/music/library/enrich/rematch/status'] = { job: { id: 'j1', kind: 'dry_run', state: 'running', params: {} } };
await h.click({ type: 'button', text: 'Check song names' });
await until(() => true);
const during = h.text();
h.api['GET /api/music/library/enrich/rematch/status'] = DONE;
const listed = await until(() => rowsShown().length === 3);
return { idle, during, listed, rows: rowsShown(), boxes: boxes(), text: h.text(), buttons: buttons(),
         runs: posts('/api/music/library/enrich/rematch') };
""".replace("DONE", json.dumps(DONE_DRY_RUN)),
        api={RUN: {"running": True, "job": {"id": "j1", "kind": "dry_run", "state": "running"},
                   "status": "/v1/admin/library/enrich/rematch/status"},
             STATUS: None, BATCHES: {"batches": []}, REVIEW: {"items": []}}),
    "apply_selected": scenario(r"""
await open();
const listed = rowsShown();
await h.change((e) => e.type === 'input' && e.props['aria-label'] === 'fix Kitchen Waltz', false);
const afterUntick = { boxes: boxes(), buttons: buttons() };
await h.click({ type: 'button', text: 'Apply selected (1)' });
const dialog = h.text();
await h.click(inDialog('Fix them'));
await until(() => h.text().some((t) => t.includes('Fixed')));
return { listed, afterUntick, dialog, text: h.text(), buttons: buttons(),
         applies: posts('/api/music/library/enrich/rematch'), fires: h.fnCalls };
""", api={STATUS: DONE_DRY_RUN, BATCHES: BATCH_LIST, RUN: APPLIED, REVIEW: {"items": []}}),
    "filter": scenario(r"""
await open();
await h.type((e) => e.type === 'input' && e.props['aria-label'] === 'filter the list', 'kitchen');
const one = rowsShown();
await h.change((e) => e.type === 'input' && e.props['aria-label'] === 'tick every song shown', false);
return { one, boxes: boxes(), buttons: buttons() };
""", api={STATUS: DONE_DRY_RUN, BATCHES: {"batches": []}, REVIEW: {"items": []}}),
    "apply_all_202": scenario(r"""
await open();
await h.click({ type: 'button', text: 'Apply all (2)' });
h.api['GET /api/music/library/enrich/rematch/status'] = { job: { id: 'j2', kind: 'apply', state: 'running', params: {} } };
await h.click(inDialog('Fix them'));
await until(() => true);
const during = h.text();
h.api['GET /api/music/library/enrich/rematch/status'] = { job: { id: 'j2', kind: 'apply', state: 'done', params: {}, result: APPLIED } };
await until(() => h.text().some((t) => t.includes('Fixed')));
return { during, text: h.text(), applies: posts('/api/music/library/enrich/rematch') };
""".replace("APPLIED", json.dumps(APPLIED)),
        api={STATUS: DONE_DRY_RUN, BATCHES: BATCH_LIST, REVIEW: {"items": []},
             RUN: {"running": True, "job": {"id": "j2", "kind": "apply", "state": "running"},
                   "status": "/v1/admin/library/enrich/rematch/status"}}),
    "apply_changed": scenario(r"""
await open();
await h.click({ type: 'button', text: 'Apply selected (2)' });
await h.click(inDialog('Fix them'));
await until(() => h.text().some((t) => t.includes('changed since')));
const text = h.text();
const again = buttons().filter((b) => b.includes('Check again')).length;
const rows = rowsShown();
h.api['POST /api/music/library/enrich/rematch'] = { running: true, job: { id: 'j3', kind: 'dry_run' } };
h.api['GET /api/music/library/enrich/rematch/status'] = { job: { id: 'j3', kind: 'dry_run', state: 'running', params: {} } };
await h.click({ type: 'button', text: 'Check again' });
await until(() => true);
const after = h.text();
// End the job, so its poll stops (a timer left running keeps node alive).
h.api['GET /api/music/library/enrich/rematch/status'] = DONE;
await until(() => rowsShown().length === 3);
return { text, again, rows, after, runs: posts('/api/music/library/enrich/rematch') };
""".replace("DONE", json.dumps(DONE_DRY_RUN)), api={STATUS: DONE_DRY_RUN, BATCHES: BATCH_LIST, REVIEW: {"items": []},
          RUN: {"__error": {"status": 409,
                            "message": '409 Conflict: {"detail":{"reason":"changed"}}',
                            "detail": {"detail": {"reason": "changed", "batch_id": "x",
                                                  "message": "the library changed since that dry run; run it again"},
                                       "job_id": "j2"}}}}),
    "check_unreachable": scenario(r"""
await open();
await h.click({ type: 'button', text: 'Check song names' });
await until(() => h.text().some((t) => t.includes("didn't answer")));
return { text: h.text() };
""", api={STATUS: None, BATCHES: {"batches": []}, REVIEW: {"items": []},
          RUN: {"__error": {"status": 502, "message": '502 Bad Gateway: {"detail":"domovoi unreachable"}',
                            "detail": {"detail": "domovoi unreachable"}}}}),
    "undo": scenario(r"""
await open();
await until(() => buttons().includes('Undo'));
const list = { text: h.text(), undoButtons: buttons().filter((b) => b === 'Undo').length };
await h.click({ type: 'button', text: 'Undo' });
const dialog = h.text();
await h.click(inDialog('Undo'));
await until(() => h.text().some((t) => t.includes('Put back')));
return { list, dialog, text: h.text(), undos: posts('/api/music/library/tag-changes/undo') };
""", api={STATUS: None, BATCHES: BATCH_LIST, REVIEW: {"items": []},
          UNDO: {"batch_id": BATCH_LIST["batches"][0]["batch_id"], "changes": 160, "restored": 160,
                 "stamped": 3, "changed_since": 0, "hand_edited": 0, "undo_batch_id": "u", "job_id": "j9"}}),
    "review_edit": scenario(r"""
await open();
const list = { text: h.text(), buttons: buttons() };
await h.click({ type: 'button', text: 'Edit names' });
const form = buttons();
await h.type((e) => e.type === 'input' && e.props['aria-label'] === 'title', 'Stone Soup (live)');
await h.type((e) => e.type === 'input' && e.props['aria-label'] === 'artist', 'Hearth Ensemble');
await h.click({ type: 'button', text: 'Save names' });
return { list, form, writes: h.calls.filter((c) => c.method !== 'GET'), fires: h.fnCalls };
""", api={STATUS: None, BATCHES: {"batches": []}, REVIEW: REVIEW_ITEMS,
          "PATCH /api/music/library/21": {"id": 21},
          "POST /api/music/library-tools/review/21/skip": {"skipped": True, "track_id": 21}}),
    # MUS-22: the tab's counts are read again after Edit names.
    "review_edit_counts": scenario(r"""
await open();
await h.click({ type: 'button', text: 'Edit names' });
await h.type((e) => e.type === 'input' && e.props['aria-label'] === 'title', 'Stone Soup (live)');
await h.click({ type: 'button', text: 'Save names' });
await until(() => true);
return { fns: h.fnCalls };
""", api={STATUS: None, BATCHES: {"batches": []}, REVIEW: REVIEW_ITEMS,
          "PATCH /api/music/library/21": {"id": 21},
          "POST /api/music/library-tools/review/21/skip": {"skipped": True, "track_id": 21}},
        fns=("fire", "onChanged")),
    "review_accept": scenario(r"""
await open();
await h.click({ type: 'button', text: 'Apply' });
await h.click(inDialog('Apply'));
return { writes: h.calls.filter((c) => c.method !== 'GET') };
""", api={STATUS: None, BATCHES: {"batches": []}, REVIEW: REVIEW_ITEMS,
          "POST /api/music/library-tools/review/21/apply": {"applied": True, "track_id": 21}}),
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("smart-matching") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), "@" + str(spec)],
        capture_output=True, text=True, encoding="utf-8", timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if "__harness_error" in v}
    assert not broken, broken
    return out


def joined(texts: list[str]) -> str:
    return " ".join(texts)


ACTIONS = ("Check song names", "Apply", "Undo", "Skip", "Edit names")


# ── the tab: shown while song recognition is on ───────────────────────────


def test_the_tab_shows_while_song_recognition_is_on(driven):
    r = driven["page_on_admin"]
    assert "Smart matching" in r["tabs"]
    assert "Check song names" in r["inside"]["buttons"]


@pytest.mark.parametrize("case", ["page_off", "page_unknown"])
def test_the_tab_is_hidden_while_song_recognition_is_off(driven, case):
    r = driven[case]
    assert "Smart matching" not in r["tabs"]
    assert r["actionCalls"] == []


def test_a_member_sees_the_status_and_no_actions(driven):
    r = driven["page_on_member"]
    assert "Smart matching" in r["tabs"] and "Tools" not in r["tabs"]
    inside = r["inside"]
    assert "Every song has been checked." in joined(inside["text"])
    assert not [b for b in inside["buttons"] if any(a in b for a in ACTIONS)]
    assert r["actionCalls"] == []                   # not even a read of the admin routes


@pytest.mark.parametrize("case", ["view_member", "view_before_setup"])
def test_actions_need_the_admin_sign_in_and_a_set_up_domovoi(driven, case):
    r = driven[case]
    assert not [b for b in r["buttons"] if any(a in b for a in ACTIONS)]
    assert not [c for c in r["calls"] if re.search(r"rematch|tag-changes|library-tools", c["path"])]
    assert "smart matching settings" not in joined(r["text"])


def test_the_status_line_says_what_it_is_doing(driven):
    text = joined(driven["view_member"]["text"])
    assert re.search(r"5.?980 of 6.?315 matched · 14 need review · 120 disagreed · 201 not recognized", text), text
    assert "Every song has been checked." in text and "Last match" in text
    assert "doesn't use the internet" in joined(driven["view_paused"]["text"])
    assert "335 songs wait to be recognized at the next run." in joined(driven["view_waiting"]["text"])


def test_an_admin_sees_every_section_and_the_settings_link(driven):
    r = driven["view_admin"]
    text = joined(r["text"])
    for section in ("check song names", "needs review", "recent name changes", "smart matching settings"):
        assert section in text, section
    assert "Track 03.mp3" in joined(r["text"]) or any("Track 03.mp3" in t for t in r["text"])


def test_the_tab_uses_the_dashboards_admin_requests_never_a_raw_fetch():
    """apiGet / apiPost carry the tab's admin Bearer and X-Requested-With."""
    src = (REPO_ROOT / "web/static/library_tools.jsx").read_text(encoding="utf-8")
    names = src[src.index("const SN_RUN"):]
    assert "fetch(" not in names.replace("apiFetch(", "")
    assert "apiPost(path, body)" in names and "apiGet(SN_STATUS" in names


# ── the check and the list ────────────────────────────────────────────────


def test_check_runs_the_dry_run_and_follows_the_202(driven):
    r = driven["check"]
    assert "Check song names" in r["idle"]["buttons"]
    assert r["runs"] == [{}]                        # no body: the dry run
    during = joined(r["during"])
    assert re.search(r"Checking 6.?315 songs…", during), during
    assert r["listed"], r["text"]
    assert r["rows"] == [11, 12, 13]


def test_every_row_is_ticked_but_bad_encoding(driven):
    assert driven["check"]["boxes"] == [
        {"label": "fix Cold Iron", "checked": True, "disabled": False},
        {"label": "fix Kitchen Waltz", "checked": True, "disabled": False},
        {"label": "Bro�ken: can't be fixed here", "checked": False, "disabled": True},
    ]


def test_the_list_says_now_file_says_and_the_action(driven):
    r = driven["check"]
    text = joined(r["text"])
    assert "Cold Iron — Hearth Ensemble · By The Hearth" in text      # now
    assert "Warm Stones — Hearth Ensemble" in text                    # file says
    assert "restore file names, then re-match" in text
    assert "restore only, needs review" in text
    assert "bad encoding" in text
    assert "Apply selected (2)" in r["buttons"] and "Apply all (2)" in r["buttons"]
    assert "2 of 2 ticked" in text
    assert "3 songs have names that don't match their files." in text


def test_the_filter_narrows_the_list_and_ticks_only_what_it_shows(driven):
    r = driven["filter"]
    assert r["one"] == [12]
    assert r["boxes"] == [{"label": "fix Kitchen Waltz", "checked": False, "disabled": False}]
    assert "Apply selected (1)" in r["buttons"]     # the row filtered away stays ticked


# ── apply ─────────────────────────────────────────────────────────────────


def test_apply_selected_sends_the_batch_id_and_only_the_ticked_ids(driven):
    r = driven["apply_selected"]
    assert r["listed"] == [11, 12, 13]              # the last check's list, on opening
    assert "Apply selected (1)" in r["afterUntick"]["buttons"]
    assert "Fix 1 song name?" in joined(r["dialog"])
    assert r["applies"] == [{"apply": True, "batch_id": PLAN["batch_id"], "track_ids": [11]}]
    assert "Fixed 160 song names. You can undo this." in joined(r["text"])
    assert r["buttons"].count("Undo") == 2          # right there, and on the batch below


def test_apply_all_sends_no_track_ids_and_waits_out_a_202(driven):
    r = driven["apply_all_202"]
    assert r["applies"] == [{"apply": True, "batch_id": PLAN["batch_id"]}]
    assert "Fixing 2 song names…" in joined(r["during"])
    assert "Fixed 160 song names. You can undo this." in joined(r["text"])


def test_a_409_changed_is_a_sentence_with_check_again(driven):
    r = driven["apply_changed"]
    text = joined(r["text"])
    assert "The library changed since the check, so nothing was changed." in text
    assert r["again"] == 1
    assert "409" not in text and "{" not in text and "detail" not in text
    assert r["rows"] == []                          # the stale list is gone
    assert r["runs"][-1] == {}                      # Check again: a new dry run
    assert re.search(r"Checking 6.?315 songs…", joined(r["after"]))


def test_an_unreachable_server_is_a_sentence(driven):
    text = joined(driven["check_unreachable"]["text"])
    assert "Domovoi's server didn't answer. Try again in a minute." in text
    assert "502" not in text and "unreachable" not in text


# ── needs review ──────────────────────────────────────────────────────────


def test_a_review_song_shows_its_file_and_the_candidate(driven):
    r = driven["review_edit"]
    text = joined(r["list"]["text"])
    assert "Track 03.mp3" in text
    assert "Stone Soup — Hearth Ensemble" in text
    for b in ("Apply", "Skip", "Edit names"):
        assert b in r["list"]["buttons"], b


def test_accepting_a_candidate_uses_the_review_route(driven):
    assert driven["review_accept"]["writes"] == [
        {"method": "POST", "path": "/api/music/library-tools/review/21/apply", "body": {"index": 0}}]


def test_edit_names_saves_by_hand_then_decides_the_review(driven):
    r = driven["review_edit"]
    assert "Save names" in r["form"]
    assert r["writes"] == [
        {"method": "PATCH", "path": "/api/music/library/21",
         "body": {"title": "Stone Soup (live)", "artist": "Hearth Ensemble", "album": None}},
        {"method": "POST", "path": "/api/music/library-tools/review/21/skip"},   # no body
    ]


def test_the_counts_are_read_again_after_edit_names(driven):
    """MUS-22: the status line kept its old counts after Edit names; the tab
    asks the page to read the summary again after every review action."""
    calls = driven["review_edit_counts"]["fns"]
    names = [c[0] if isinstance(c, (list, tuple)) else (c.get("name") if isinstance(c, dict) else c)
             for c in calls]
    assert "onChanged" in names, calls


def test_the_off_text_says_what_turns_song_recognition_on():
    """MUS-20: it read "switched off in Settings → System → Advanced", where
    there is no switch. It names the AcoustID key (or the Shazam add-on),
    and the internet setting when that is what keeps it off."""
    src = (REPO_ROOT / "web" / "static" / "music.jsx").read_text(encoding="utf-8")
    assert 'sub="song recognition is switched off' not in src   # the old words, on screen
    assert "song recognition turns on with an AcoustID key" in src and "Shazam add-on" in src
    assert "sub={smartMatchingOffText(matching)}" in src


# ── undo ──────────────────────────────────────────────────────────────────


def test_recent_batches_each_get_an_undo_behind_a_confirmation(driven):
    r = driven["undo"]
    listed = joined(r["list"]["text"])
    assert "song name check · 160 songs" in listed
    assert "song recognition · 4 songs" in listed
    assert r["list"]["undoButtons"] == 1            # the fully undone batch has none
    assert "Undo this change?" in joined(r["dialog"])
    assert r["undos"] == [{"batch_id": BATCH_LIST["batches"][0]["batch_id"]}]
    assert "Put back 160 song names." in joined(r["text"])
