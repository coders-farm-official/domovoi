"""Settings → Chat & AI → Models: the Install-by-name box shows its own
download (owner report 2026-12-30: "no indication of its progress or
anything that it was successful other than the toast message").

The job list card sits above the Installed list, far from the box at the
bottom of the page, and forgets a finished job after 30 s; a model typed by
name has no catalog card or role row, so nothing near the box changed. Now
(models.jsx BoxPullRow) the box keeps a row per download: progress and
Cancel while it runs, then how it ended, until dismissed.

Driven for real (jsx_interact_harness.js): components.jsx and models.jsx
compiled with the dashboard's vendored Babel. No DB.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
FILES = ["web/static/components.jsx", "web/static/models.jsx"]

NAME = "granite4:3b"


def _model(name: str) -> dict:
    return {"name": name, "size_bytes": 2_684_354_560, "loaded": False, "quant": "Q4_K_M"}


def _job(status: str, **extra) -> dict:
    return {"id": 9, "model": NAME, "status": status, "pct": None, "status_text": None,
            "error": None, **extra}


def _api(*, jobs=None, roles=None, catalog=None, installed=None, **extra) -> dict:
    return {
        "GET /api/config": {"bot_name": "Domovoi", "internet_access": ""},
        "GET /api/models/installed": {"installed": [_model(n) for n in installed or []],
                                      "ollama_reachable": True},
        "GET /api/models/catalog": {"ollama": [{"name": n, "role": "qa", "desc": "d",
                                                "est_vram_gb": 2} for n in catalog or []],
                                    "whisper": []},
        "GET /api/models/active": {"roles": roles or []},
        "GET /api/models/hardware": {"gpus": [], "ram": None},
        "GET /api/models/jobs": {"jobs": jobs or []},
        "POST /api/models/pull": {"job": _job("pending"), "attached": False},
        "POST /api/models/pull/9/cancel": {"cancelled": 9},
        **extra,
    }


# The harness's hooks re-read nothing and its timers never fire: these count
# the re-reads and hold the 3 s poll so a scenario can run it.
SPY = r"""
globalThis.__n = { installed: 0, polls: 0, tick: null };
const rereadInstalled = () => { __n.installed += 1; return Promise.resolve(); };
const rereadJobs = () => { __n.polls += 1; return Promise.resolve(); };
const refreshJobs = () => Promise.resolve();
const obj = useApiObject;
useApiObject = (p, o) => (p === '/api/models/installed'
  ? { ...obj(p, o), refresh: rereadInstalled } : obj(p, o));
const list = useApiList;
useApiList = (p, o) => (p === '/api/models/jobs'
  ? { ...list(p, o), refresh: refreshJobs, reread: rereadJobs } : list(p, o));
// data.js's wording for a refused action (data.js isn't loaded here).
globalThis.mutationErrorText = (e, verb) => (e && e.loginPrompted ? null : verb + ' failed: ' + e.message);
setInterval = (fn, ms) => { if (ms === 3000) __n.tick = fn; return ms; };
clearInterval = (id) => { if (id === 3000) __n.tick = null; };
"""

HELPERS = r"""
const box = (el) => el.type === 'input' && String(el.props.placeholder || '').startsWith('Install');
const inRow = (el) => h.inside(el, (a) => String(a.props.className || '').includes('models-box-pull'));
const row = () => ({
  rows: h.findAll((el) => String(el.props.className || '').includes('models-box-pull')).length,
  text: h.findAll((el) => !!el.text && inRow(el)).map((el) => el.text),
  buttons: h.findAll((el) => el.type === 'button' && inRow(el))
    .map((b) => b.text || b.props['aria-label']),
});
const button = (label) => (el) => el.type === 'button' && inRow(el)
  && (el.text === label || el.props['aria-label'] === label);
const jobsAre = async (jobs) => {
  h.api['GET /api/models/jobs'] = { jobs };
  h.rerender(); await h.settle(); h.rerender();
};
const installedAre = async (names) => {
  h.api['GET /api/models/installed'] = { ollama_reachable: true,
    installed: names.map((name) => ({ name, size_bytes: 2684354560 })) };
  h.rerender(); await h.settle(); h.rerender();
};
const posts = (path) => h.calls.filter((c) => c.method === 'POST' && c.path === path);
h.render(); await h.settle(); h.rerender();
const start = async () => {
  await h.type(box, '%(name)s');
  await h.submit((el) => el.type === 'form');
};
""" % {"name": NAME}

JOB = "const job = (status, extra) => ({ id: 9, model: '%s', status, pct: null, status_text: null, error: null, ...extra });\n" % NAME

PROGRESS_THEN_DONE = HELPERS + JOB + r"""
const before = row();
await start();
const pressed = row();
const n = h.global('__n');
if (n.tick) n.tick();
const polled = n.polls;
await jobsAre([job('running', { pct: 43, status_text: 'pulling 6a0746a1ec1a' })]);
const running = row();
await h.click(button('Cancel'));
const cancels = posts('/api/models/pull/9/cancel').length;
await jobsAre([job('running', { status_text: 'verifying sha256 digest' })]);
const checking = row();
await installedAre(['%(name)s']);
const readsBefore = n.installed;
await jobsAre([job('done', { pct: 100 })]);
const done = row();
const reread = n.installed - readsBefore;
const stillPolling = !!n.tick;
await jobsAre([]);           // the job list forgot it: the row stays
const later = row();
await h.click(button('dismiss %(name)s'));
return { before, pressed, running, cancels, checking, done, later, polled, reread, stillPolling,
  dismissed: row() };
""" % {"name": NAME}

FAILS = HELPERS + JOB + r"""
await start();
await jobsAre([job('failed', { error: 'pull model manifest: file does not exist' })]);
const missing = row();
await h.click(button('dismiss %(name)s'));
await jobsAre([]);
await start();
await jobsAre([job('failed', { error: 'dial tcp: connection refused' })]);
const other = row();
await h.click(button('Try again'));
return { missing, other, pulls: posts('/api/models/pull').map((c) => c.body.model) };
""" % {"name": NAME}

NEEDS_NEWER = ("This model needs a newer Ollama than this Domovoi uses. Please choose a "
               "different model for now.")

TOO_OLD = HELPERS + JOB + r"""
await start();
await jobsAre([job('failed', { error: '%s' })]);
return row();
""" % NEEDS_NEWER

UNSEEN_END = HELPERS + JOB + r"""
await start();
await jobsAre([job('running', { pct: 10, status_text: 'downloading' })]);
await jobsAre([]);
const gone = row();
await installedAre(['%(name)s']);
return { gone, there: row() };
""" % {"name": NAME}

ON_LOAD = HELPERS + "return row();"

# An update of a model that is already there, stopped; and a refused POST.
STOPPED = HELPERS + JOB + r"""
await start();
await jobsAre([job('cancelled')]);
return row();
"""

REFUSED = HELPERS + r"""
await start();
return row();
"""

USED_BY_ROLE = HELPERS + JOB + r"""
await start();
await installedAre(['%(name)s']);
await jobsAre([job('done')]);
return row();
""" % {"name": NAME}


@pytest.fixture(scope="module")
def results() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not available")
    running = _job("running", pct=5, status_text="pulling abc")
    role = {"role": "qa", "model": NAME, "installed": False, "model_source": "config"}
    scenarios = {
        "progress": (_api(), PROGRESS_THEN_DONE),
        "fails": (_api(), FAILS),
        "too_old": (_api(), TOO_OLD),
        "unseen": (_api(), UNSEEN_END),
        "came_back": (_api(jobs=[running]), ON_LOAD),
        "catalog_job": (_api(jobs=[running], catalog=[NAME]), ON_LOAD),
        "role": (_api(roles=[role]), USED_BY_ROLE),
        "stopped": (_api(installed=[NAME]), STOPPED),
        "refused": (_api(**{"POST /api/models/pull": {"__error": {
            "status": 400, "message": "that registry address isn't allowed"}}}), REFUSED),
        "unreachable": (_api(**{"POST /api/models/pull": {"__error": {
            "message": "Failed to fetch"}}}), REFUSED),
    }
    payload = {name: {"files": FILES, "component": "ModelsPanel", "api": api, "setup": SPY,
                      "script": script} for name, (api, script) in scenarios.items()}
    proc = subprocess.run(
        [node, str(HARNESS), str(REPO_ROOT), json.dumps(payload)],
        capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for name, result in out.items():
        assert not (isinstance(result, dict) and "__harness_error" in result), (name, result)
    return out


def _said(state: dict) -> str:
    return " ".join(state["text"])


def test_the_box_shows_progress_and_cancel(results) -> None:
    r = results["progress"]
    assert r["before"]["rows"] == 0
    assert r["pressed"]["rows"] == 1 and "Starting…" in _said(r["pressed"])
    assert "Downloading… 43%" in _said(r["running"])
    assert "Cancel" in r["running"]["buttons"] and r["cancels"] == 1
    assert "Checking the download…" in _said(r["checking"])


def test_a_finished_download_stays_until_dismissed(results) -> None:
    r = results["progress"]
    for state in (r["done"], r["later"]):
        assert "Installed (2.5 GB). Pick it under Active models to use it." in _said(state)
        assert "Show Active models" in state["buttons"]
        assert "Cancel" not in state["buttons"]
    assert r["dismissed"]["rows"] == 0


def test_the_page_polls_and_rereads_without_events(results) -> None:
    r = results["progress"]
    assert r["polled"] == 1
    assert r["reread"] >= 1 and r["stillPolling"] is False


def test_a_stopped_update_does_not_claim_the_model_is_missing(results) -> None:
    said = _said(results["stopped"])
    assert "Stopped. Not updated. The copy you had is still installed." in said
    assert "Not installed" not in said


def test_a_refused_install_is_said_at_the_box(results) -> None:
    said = _said(results["refused"])
    assert "Not installed. The server didn't start the download." in said
    assert "that registry address isn't allowed" in said


def test_no_answer_at_all_claims_neither_way(results) -> None:
    said = _said(results["unreachable"])
    assert "Couldn't reach the server, so the download may not have started." in said
    assert "Not installed" not in said


def test_a_failure_is_said_in_plain_words_with_the_rest_behind_details(results) -> None:
    r = results["fails"]
    assert "There's no model by that name. Check the spelling." in _said(r["missing"])
    assert "Try again" not in r["missing"]["buttons"]
    assert "Not installed. The download didn't finish." in _said(r["other"])
    assert "dial tcp: connection refused" in _said(r["other"])
    assert "Try again" in r["other"]["buttons"]
    assert r["pulls"] == [NAME, NAME, NAME]


def test_a_model_for_a_newer_ollama_says_the_servers_words_once(results) -> None:
    r = results["too_old"]
    assert _said(r).count(NEEDS_NEWER) == 1
    assert "Try again" not in r["buttons"]


def test_an_end_the_page_missed_is_read_from_the_installed_list(results) -> None:
    r = results["unseen"]
    assert "This page missed how that ended" in _said(r["gone"])
    assert "Installed (2.5 GB)" in _said(r["there"])


def test_coming_back_finds_a_typed_download_at_the_box(results) -> None:
    assert results["came_back"]["rows"] == 1
    # A catalog model has its own card to say it.
    assert results["catalog_job"]["rows"] == 0


def test_a_model_already_picked_for_a_job_says_so(results) -> None:
    assert "Domovoi already uses it for Q&A." in _said(results["role"])
