"""Settings → About & updates: upgrade the room satellites with the house.

The owner, 2026-12-25: "in 1.6.2 we need the regular update in about page to
prompt and offer to upgrade all satellites too". The offer is one tick in the
"Update Domovoi?" question (ticked; the server keeps the choice between the
pull and the restart), a standing "Upgrade all satellites" while any is
behind, and each room's result in words. Nothing is offered when there is
nothing to upgrade, on an older server, or to someone who can't do it.

Driven through domovoi/tests/jsx_interact_harness.js. No DB; needs node.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from domovoi.tests.test_web_update_notices import (
    CHECK, FILES, HARNESS, REPO_ROOT, _HOUSEHOLD, _SETUP, _updates, _version)

_OPTS = _SETUP + r"""
window.__checks = [];
window.confirm = (m, o) => {
  window.__confirms.push(String(m));
  if (o && o.check) {
    window.__checks.push({ label: o.check.label, note: o.check.note, checked: o.check.checked });
    if (window.__untick) o.check.onDone(false);
  }
  return true;
};
"""

_SCRIPT = r"""
const w = h.global('window'); h.render(); await w.__settle(h);
__ACT__
await w.__settle(h, 8);
const one = (cls) => { const e = h.find((x) => w.__cls(x).includes(cls)); return e ? w.__deep(e).trim() : null; };
return {
  card: one('version-satellites'), behind: one('version-satellites-behind'),
  stopped: one('version-satellites-stopped'), pending: one('version-satellites-pending'),
  items: h.findAll((x) => x.type === 'li' && x.props['data-state']).map((li) => w.__deep(li)),
  buttons: h.findAll({ type: 'button' }).map((b) => w.__deep(b).trim()).filter(Boolean),
  confirms: w.__confirms, checks: w.__checks,
  update_disabled: (() => { const b = h.find((e) => e.type === 'button' && w.__deep(e).trim() === 'Update Domovoi'); return b ? !!b.props.disabled : null; })(),
  calls: h.calls.filter((c) => c.method !== 'GET').map((c) => `${c.method} ${c.path}${c.body && Object.keys(c.body).length ? ' ' + JSON.stringify(c.body) : ''}`),
};
"""


def _sat(sid: str, room: str, **over) -> dict:
    return {"satellite_id": sid, "room_name": room, "name": None, **over}


KITCHEN, OFFICE, ATTIC = _sat("kitchen", "Kitchen"), _sat("office", "Office"), _sat("attic", "Attic")


def _plan(behind=(), offline=(), updatable=None, pending=False, run=None, ready=True) -> dict:
    return {"house_ready": ready, "behind": list(behind), "newer": [], "offline": list(offline),
            "updatable": list(updatable if updatable is not None else [*behind, *offline]),
            "pending": pending, "run": run}


def _run(state="done", stop=None, items=()) -> dict:
    return {"id": "r", "state": state, "stop_reason": stop, "items": list(items)}


PULL = "await h.click({ type: 'button', text: 'Update Domovoi' });"
CHECK_FIRST = "await h.click({ type: 'button', text: 'Check for updates' });\nawait w.__settle(h);\n"
UNTICK = "w.__untick = true;\n"


def _scenario(plan: dict | None, act: str = "", setup: str = _OPTS, **version) -> dict:
    api = {"GET /api/config": {"web_version": "1.6.2"},
           "GET /api/config/version": _version(_updates(), **version),
           "GET /api/config/core/restart": {"answering": True},
           "POST /api/config/version/check": CHECK,
           "POST /api/config/version/pull": {"pulled": True, "new_sha": "b" * 7},
           "POST /api/config/version/restart": {"ok": False, "error": "not now"},
           "POST /api/satellites/update-all": {"ok": True},
           "POST /api/satellites/update-all/after-update": {"ok": True, "pending": True}}
    if plan is not None:
        api["GET /api/satellites/update-all"] = plan
    return {"files": FILES, "component": "VersionSection", "setup": setup, "api": api,
            "script": _SCRIPT.replace("__ACT__", act)}


THREE = _plan(updatable=[KITCHEN, OFFICE, ATTIC], offline=[ATTIC])
# A host whose pull and restart are two steps, and one with the update unit.
TWO_STEP = {"restart_mode": "restart", "restart_capable": False}

SCENARIOS = {
    "behind": _scenario(_plan([KITCHEN, OFFICE], [ATTIC])),
    "behind_pressed": _scenario(_plan([KITCHEN]), "await h.click({ type: 'button', text: 'Upgrade all satellites' });"),
    "pressed_with_absent": _scenario(_plan([KITCHEN], [ATTIC]),
                                     "await h.click({ type: 'button', text: 'Upgrade all satellites' });"),
    "waiting_absent": _scenario(_plan(run=_run("running", items=[
        {**ATTIC, "state": "waiting", "reason": "offline"}]))),
    "member": _scenario(_plan([KITCHEN]), setup=_HOUSEHOLD + _OPTS.replace(_SETUP, "")),
    "nothing": _scenario(_plan(updatable=[KITCHEN])),
    "only_offline": _scenario(_plan(offline=[ATTIC])),
    "older_server": _scenario(None),
    "house_not_ready": _scenario(_plan([KITCHEN], ready=False)),
    "waiting_choice": _scenario(_plan(pending=True, ready=False)),
    "withdrawn": _scenario(_plan([KITCHEN], pending=True), "await h.click({ type: 'button', text: 'Don’t upgrade them' });"),
    "restart_refused": _scenario(THREE, CHECK_FIRST + PULL),
    "running": _scenario(_plan([OFFICE], run=_run("running", items=[
        {**KITCHEN, "state": "done", "reason": None},
        {**OFFICE, "state": "upgrading", "reason": None},
        {**ATTIC, "state": "waiting", "reason": "busy_in_call"}]))),
    "running_behind": _scenario(_plan([OFFICE], run=_run("running")), CHECK_FIRST),
    "results": _scenario(_plan(run=_run(items=[
        {**KITCHEN, "state": "failed", "reason": "rolled_back"},
        {**OFFICE, "state": "skipped", "reason": "busy_capturing"},
        {**ATTIC, "state": "skipped", "reason": "offline"}]))),
    "house_failed": _scenario(_plan([], run=_run("stopped", "house_update_failed"))),
    "update_ticked": _scenario(THREE, CHECK_FIRST + PULL, **TWO_STEP),
    "update_unticked": _scenario(THREE, CHECK_FIRST + UNTICK + PULL, **TWO_STEP),
    "update_one_press": _scenario(THREE, CHECK_FIRST + PULL),
    "update_no_satellites": _scenario(_plan(), CHECK_FIRST + PULL, **TWO_STEP),
    "update_older_server": _scenario(None, CHECK_FIRST + PULL, **TWO_STEP),
    "stop_pressed": _scenario(_plan([OFFICE], run=_run("running")),
                              "await h.click({ type: 'button', text: 'Stop' });"),
    "stopping": _scenario(_plan([OFFICE], run={**_run("running"), "stopping": True})),
    # The owner's report, 2026-12-31: after the update, before the new run
    # exists, the last run still says Kitchen was upgraded.
    "after_update_waiting": _scenario(_plan(
        [KITCHEN, OFFICE], pending=True,
        run=_run("done", items=[{**KITCHEN, "state": "done", "reason": None}]))),
    "after_update_running": _scenario(_plan([OFFICE], run={**_run("running", items=[
        {**KITCHEN, "state": "done", "reason": None},
        {**OFFICE, "state": "waiting", "reason": None}]), "source": "after_update"})),
    "behind_again": _scenario(_plan([KITCHEN], run=_run("done", items=[
        {**KITCHEN, "state": "done", "reason": None},
        {**OFFICE, "state": "done", "reason": None}]))),
    "held": _scenario({**_plan([KITCHEN]), "hold": "host_step"}),
    "update_member": _scenario(THREE, CHECK_FIRST + PULL, setup=_HOUSEHOLD + _OPTS.replace(_SETUP, ""), **TWO_STEP),
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("sat-update-all") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=240)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    for name, result in out.items():
        assert "__harness_error" not in result, (name, result)
    return out


def test_behind_satellites_are_offered_with_who_cannot_be_reached(driven) -> None:
    o = driven["behind"]
    assert "2 room satellites are on an older version than the house: Kitchen, Office." in o["behind"]
    assert "Can’t be reached now: Attic." in o["behind"]
    assert "Upgrade all satellites" in o["buttons"]
    assert o["calls"] == []


def test_the_press_asks_first_then_starts_one_run(driven) -> None:
    o = driven["behind_pressed"]
    assert o["confirms"][0].startswith("Upgrade 1 room satellite?")
    assert "goes back by itself" in o["confirms"][0]
    assert o["calls"] == ["POST /api/satellites/update-all"]


def test_the_question_says_an_absent_one_is_tried_at_the_end(driven) -> None:
    assert "Not connected just now: Attic. Tried at the end" in driven["pressed_with_absent"]["confirms"][0]
    assert "Not connected" not in driven["behind_pressed"]["confirms"][0]


def test_nothing_is_offered_when_there_is_nothing_to_do(driven) -> None:
    for name in ("nothing", "only_offline", "older_server", "house_not_ready"):
        assert driven[name]["card"] is None, name
        assert "Upgrade all satellites" not in driven[name]["buttons"], name


def test_a_member_is_told_but_gets_no_button(driven) -> None:
    assert "An admin can upgrade them here." in driven["member"]["card"]
    assert "Upgrade all satellites" not in driven["member"]["buttons"]


def test_a_waiting_choice_shows_and_can_be_withdrawn(driven) -> None:
    o = driven["withdrawn"]
    assert "upgraded next" in o["pending"]
    assert o["calls"] == ['POST /api/satellites/update-all/after-update {"enabled":false}']


def test_a_waiting_choice_offers_no_button_and_no_old_results(driven) -> None:
    o = driven["after_update_waiting"]
    assert o["behind"] is None and o["items"] == []
    assert "upgraded next" in o["pending"]
    assert "Upgrade all satellites" not in o["buttons"]
    assert "Don’t upgrade them" in o["buttons"]


def test_a_run_from_the_update_shows_progress_and_stop_only(driven) -> None:
    o = driven["after_update_running"]
    assert o["items"] == ["Kitchen: upgraded.", "Office: waiting its turn."]
    assert o["behind"] is None
    assert "Stop" in o["buttons"] and "Upgrade all satellites" not in o["buttons"]


def test_a_room_behind_again_is_not_also_called_upgraded(driven) -> None:
    o = driven["behind_again"]
    assert "Kitchen" in o["behind"]
    assert o["items"] == ["Office: upgraded."]


def test_a_restart_that_is_refused_takes_the_choice_back(driven) -> None:
    calls = driven["restart_refused"]["calls"]
    assert calls[-1] == 'POST /api/satellites/update-all/after-update {"enabled":false}', calls


def test_progress_and_results_are_plain_words_per_room(driven) -> None:
    assert "The house updates first." in driven["waiting_choice"]["pending"]
    o = driven["running"]
    assert o["items"][0] == "Kitchen: upgraded."
    assert o["items"][1] == "Office: upgrading now…"
    assert o["items"][2] == "Attic: waiting: it is in a call. It will be tried again."
    assert "Upgrade all satellites" not in o["buttons"]
    r = driven["results"]["items"]
    assert "went back to its old software by itself" in r[0]
    assert "was skipped: it was busy talking" in r[1]
    assert "wasn’t connected when the house tried" in r[2]
    assert "offered again" in r[2] and "power" not in r[2]
    assert (driven["waiting_absent"]["items"][0]
            == "Attic: waiting: it isn’t connected just now. It will be tried again.")
    assert "no satellite was upgraded" in driven["house_failed"]["stopped"]


def test_the_update_question_offers_them_ticked_and_says_the_order(driven) -> None:
    [check] = driven["update_ticked"]["checks"]
    assert check["label"] == "Also upgrade the 3 room satellites"
    assert check["checked"] is True
    assert check["note"].startswith("The house updates first, then each room, one at a time")
    assert "Not connected just now: Attic" in check["note"]


@pytest.mark.parametrize(("name", "enabled"), [("update_ticked", "true"), ("update_unticked", "false")])
def test_the_choice_is_kept_after_the_pull(driven, name, enabled) -> None:
    calls = driven[name]["calls"]
    pull = calls.index("POST /api/config/version/pull")
    kept = calls.index('POST /api/satellites/update-all/after-update {"enabled":%s}' % enabled)
    assert kept > pull
    assert "POST /api/satellites/update-all" not in calls


def test_one_press_keeps_the_choice_before_the_restart(driven) -> None:
    calls = driven["update_one_press"]["calls"]
    order = [calls.index(c) for c in (
        "POST /api/config/version/pull",
        'POST /api/satellites/update-all/after-update {"enabled":true}',
        "POST /api/config/version/restart")]
    assert order == sorted(order), calls


@pytest.mark.parametrize("name", ["update_no_satellites", "update_older_server", "update_member"])
def test_no_tick_and_the_update_still_goes(driven, name) -> None:
    o = driven[name]
    assert o["checks"] == []
    assert not [c for c in o["calls"] if "satellites" in c]
    if name != "update_member":
        assert "POST /api/config/version/pull" in o["calls"]


def test_update_domovoi_waits_while_the_rooms_are_upgraded(driven) -> None:
    o = driven["running_behind"]
    assert "Domovoi can be updated again when this finishes." in o["card"]
    assert o["update_disabled"] is True


def test_stop_is_offered_while_running_and_says_what_it_does(driven) -> None:
    assert driven["stop_pressed"]["calls"] == ["POST /api/satellites/update-all/stop"]
    o = driven["stopping"]
    assert "Stopping: the one being upgraded now finishes first" in o["card"]
    assert "Stop" not in o["buttons"]


def test_no_button_while_the_windows_part_is_still_to_do(driven) -> None:
    o = driven["held"]
    assert "Upgrade all satellites" not in o["buttons"]
    assert "The Windows or Mac part of the update is waiting" in o["card"]

