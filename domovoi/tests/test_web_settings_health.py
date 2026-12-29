"""Settings → System → Health, the checks it shares with Home, and the
settings search (owner design 2026-10-21, wf/settings-regroup).

* ONE set of checks (web/static/health.jsx healthChecks): Health shows
  every one, green or not, in its part (server, updates, rooms, plugins,
  internet, containers); Home's "needs attention" rows are the problems
  among the same checks, in the order Home always had, each linking to
  its part of Health (#settings/health/<part>).
* A check whose read hasn't answered is grey, never green.
* The container guard's page folds into Health: open incidents at the
  top, the rest under "behind the scenes"; the banner's "details" and the
  old #containers land there.
* The search at the top of Settings finds a section by its name, its old
  name and its words ("wake", "voice history"), a card inside one, and
  each of Advanced's settings; Printers & scanners shows (and is found)
  once its panel is registered.

Driven through domovoi/tests/jsx_interact_harness.js. No DB, never
``requires_db``; needs ``node``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC = REPO_ROOT / "web" / "static"
HARNESS = Path(__file__).with_name("jsx_interact_harness.js")
COMPONENTS = "web/static/components.jsx"
SETTINGS = "web/static/settings.jsx"
CONTAINERS = "web/static/containers.jsx"
HEALTH = "web/static/health.jsx"
HOME = "web/static/home.jsx"

ADMIN = {"known": True, "unclaimed": False, "paired": True, "isAdmin": True}
HOUSEHOLD = {"known": True, "unclaimed": False, "paired": True, "isAdmin": False}
HEALTH_OK = {"status": "ok", "db_reachable": True, "domovoi_reachable": True, "stt": "ready"}


KB = 1024
MB = 1024 * KB
GB = 1024 * MB
# The Windows installer's distro, cache-heavy (core /v1/admin/memory).
MEM_WSL = {
    "available": True, "host": "wsl", "checked_at": "2026-11-09T10:00:00Z",
    "total_bytes": 65842876 * KB, "programs_bytes": 11719420 * KB, "cache_bytes": 49587220 * KB,
    "shared_bytes": 1048576 * KB, "free_bytes": 2345678 * KB, "available_bytes": 54123456 * KB,
    "swap_total_bytes": 4 * GB, "swap_used_bytes": 1 * GB,
    "breakdown": [
        {"kind": "service", "name": "domovoi-core.service", "label": "Domovoi server", "bytes": 2 * GB},
        {"kind": "container", "name": "domovoi-mpd-kitchen", "label": "music player for kitchen", "bytes": 40 * MB},
        {"kind": "container", "name": "domovoi-wake-train", "label": "wake-word trainer", "bytes": 9 * GB},
        {"kind": "container", "name": "someones-own-app", "label": "other container", "bytes": 300 * MB},
        {"kind": "process", "name": "python3", "label": "python3", "bytes": 700 * MB, "count": 2},
    ],
    "missing": [{"source": "processes", "why": "only some processes were looked at in time"}],
}
MEM_LINUX_LOW = {**MEM_WSL, "host": "linux", "available_bytes": 3 * GB, "breakdown": [], "missing": []}
MEM_OFF = {"available": False, "host": "windows", "why": "not available on this system"}


def room(rid: str, status: str = "online", **kw) -> dict:
    return {"room_id": rid, "status": status, "sat_type": "voice", "last_connected_at": "2026-10-21T08:00:00Z", **kw}


GREEN = {
    "viewer": ADMIN, "health": HEALTH_OK, "rooms": [room("kitchen"), room("office")],
    "plugins": {"plugins": [{"slug": "radio", "name": "Radio", "status": "loaded", "enabled": True}]},
    "pluginErrors": {}, "acq": {"core_reachable": True, "acquisitions": []},
    "approvals": [], "pending": [],
    "version": {"sha": "abc1234def", "version": "1.0.0", "channel": "stable",
                "last_update": {"status": "ok", "finished_at": "2026-10-20T03:00:00Z"}},
    "hardware": {"disk": {"percent": 41}}, "config": {"internet_access": "sometimes"},
    "internet": {"answer": "sometimes", "connectivity": {"online": True, "reason": "connected"}},
    "guard": {"loaded": True, "tier": "household", "data": {"incidents": [], "banner": {"show": False}}},
    "memory": MEM_WSL,
    "phoneApp": {"release": {"version_name": "1.2.0"}, "ready": True, "fetch": {"running": False}},
}
BAD = {
    **GREEN,
    "rooms": [room("kitchen", "offline"), room("office"), room("den", "waiting")],
    "health": {**HEALTH_OK, "stt": "fallback"},
    "hardware": {"disk": {"percent": 96}},
    "approvals": [{"room_id": "garage"}],
    "config": {"internet_access": ""},
    "plugins": {"plugins": [{"slug": "radio", "name": "Radio", "status": "load_error", "enabled": True}]},
    "version": {"sha": "abc1234def", "last_update": {"status": "failed", "finished_at": "2026-10-20T03:00:00Z"},
                "restart_required": True},
    # The phone app isn't on the server (the install couldn't download it).
    "phoneApp": {"release": {"version_name": "1.2.0"}, "ready": False, "fetch": {"running": False},
                 "auto": {"state": "skipped", "tries": 0}},
}
VMGUARD_DOWN = {**GREEN, "hardware": {"disk": {"percent": 41}, "vm_guard": {"loaded": False, "unit": "domovoi-vm-guard.service"}}}
VMGUARD_UP = {**GREEN, "hardware": {"disk": {"percent": 41}, "vm_guard": {"loaded": True, "unit": "domovoi-vm-guard.service"}}}
CORE_DOWN = {**GREEN, "health": {"status": "degraded", "db_reachable": True, "domovoi_reachable": False}}
UNREAD = {"viewer": {**ADMIN, "known": False}, "health": None, "rooms": None, "plugins": None, "pluginErrors": {}, "acq": None,
          "approvals": None, "pending": None, "version": None, "hardware": None, "config": None,
          "internet": None, "guard": {"loaded": False}, "memory": None, "phoneApp": None}
MEM_LOW = {**GREEN, "memory": MEM_LINUX_LOW}
MEM_NA = {**GREEN, "memory": MEM_OFF}
# The phone app not on the server: the install couldn't download it, or a
# server set up by hand (owner decision 2026-11-15).
APP_MISSING = {"release": {"version_name": "1.2.0"}, "ready": False, "fetch": {"running": False}, "auto": {}}
APP_DOWNLOADING = {**GREEN, "phoneApp": {**APP_MISSING, "fetch": {"running": True}}}
APP_NO_RELEASE = {**GREEN, "phoneApp": {"release": None, "ready": False}}
APP_OLD_SERVER = {**GREEN, "phoneApp": APP_MISSING}
# The rooms' display names (GET /api/rooms): HOME-01 read "ft-kitchen is
# offline". The den has no name, so its id stands in.
NAMED = {**BAD, "roomNames": [{"room_id": "kitchen", "name": "Kitchen", "satellites": []},
                              {"room_id": "den", "name": None, "satellites": []},
                              {"room_id": "garage", "name": "Garage", "satellites": []}]}

_CHECKS = r"""
  const w = h.global('window');
  const cases = w.__CASES;
  const out = {};
  for (const [k, c] of Object.entries(cases)) {
    const checks = w.healthChecks(c);
    out[k] = {
      checks: checks.map((x) => ({ key: x.key, part: x.part, tone: x.tone, text: x.text, scope: x.scope,
                                   fix: x.fix || null, items: (x.items || []).map((i) => i.name) })),
      problems: w.healthProblems(checks).map((x) => ({ key: x.key, tone: x.tone, href: x.href || null })),
      home: w.HomeAttentionRows(c).map((x) => ({ key: x.key, tone: x.tone, text: x.text, href: x.href || null })),
    };
  }
  return out;
"""

_SEARCH = r"""
  const w = h.global('window');
  const fields = [{ name: 'acoustid_api_key', label: 'AcoustID key', group: 'Library' },
                  { name: 'bot_name', label: 'Assistant name', group: 'General' },
                  { name: 'voice_history_keep', label: 'Keep voice history', group: 'Privacy' }];
  const find = (q) => w.settingsSearch(w.settingsSearchIndex(w.settingsLayout().groups, fields), q)
    .map((x) => [x.label, x.where, x.route]);
  const before = { wake: find('wake'), history: find('voice history'), recordings: find('recordings'),
                   keep: find('keep voice history'), commands: find('command recordings'),
                   howLong: find('how long'),
                   printer: find('printer'), token: find('token'), acoustid: find('acoustid'),
                   satellite: find('satellite'), nothing: find('zzzz'), blank: find('  ') };
  // wf/printing's seam: a page script registers the panel, the slot shows.
  w.DomovoiSettingsSections.printers = { Panel: () => null };
  const after = { printer: find('printer'),
                  rooms: w.settingsLayout().groups[0].sections.map((s) => s.label) };
  return { before, after };
"""

_SEARCH_FIELDS = r"""
  const w = h.global('window');
  const fields = [
    { name: 'news_auto_fetch', label: 'Auto-fetch topic news', group: 'News', section: 'common', help: 'Fetch topic feeds on a schedule.' },
    { name: 'news_items_per_ask', label: 'Stories per ask', group: 'News', section: 'common', help: 'How many stories one ask reads.' },
    { name: 'news_location', label: 'Local news location', group: 'News', section: 'common',
      help: 'City or region used to build the local scope.', keywords: ['news', 'location', 'town', 'city', 'weather', 'home', 'place'] },
    { name: 'news_retention_days', label: 'News retention', group: 'News', section: 'common', help: 'How long items are kept.' },
    { name: 'news_fetch_hour', label: 'News fetch hour', group: 'News', section: 'common', help: 'When the daily fetch runs.' },
    { name: 'news_enabled', label: 'News worker', group: 'Workers', section: 'common', help: 'Run the news worker.' },
    { name: 'tts_news_voice', label: 'News reader voice', group: 'Voice', section: 'common', help: 'Voice for news.' },
    { name: 'db_pool_size', label: 'Connection pool', group: 'Database', section: 'advanced',
      help: 'Connections kept open to the database.' },
  ];
  const index = w.settingsSearchIndex(w.settingsLayout().groups, fields);
  const find = (q) => w.settingsSearch(index, q).map((x) => x.key);
  return { news: find('news'), town: find('town'), weather: find('weather'), advanced: find('connection pool'),
           helpword: find('kept'), group: find('database'), other: find('zebra') };
"""

_PANEL = r"""
  const w = h.global('window');
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const cls = (e) => String((e && e.props && e.props.className) || '').split(' ');
  const parts = h.findAll((e) => e.props && e.props['data-health-part']).map((e) => e.props['data-health-part']);
  const rows = h.findAll((e) => cls(e).includes('health-row')).map((e) => [e.props['data-check'], e.props['data-tone']]);
  const behind = h.findAll((e) => e.type === 'button' && cls(e).includes('health-disclose')).length;
  const summary = h.find((e) => cls(e).includes('health-summary-line'));
  return { parts, rows, behind, summary: summary ? summary.props['data-problems'] : null,
           text: h.text().join(' '), fetched: h.hookCalls };
"""

_MEMORY = r"""
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const cls = (e) => String((e && e.props && e.props.className) || '').split(' ');
  const row = h.find((e) => cls(e).includes('health-row') && e.props['data-check'] === 'memory');
  const folded = h.findAll((e) => cls(e).includes('health-mem')).length;
  const toggle = () => h.find((e) => e.type === 'button' && cls(e).includes('health-mem-toggle'));
  const before = toggle() ? [toggle().props['aria-expanded'], toggle().text] : null;
  h.click((e) => e.type === 'button' && cls(e).includes('health-mem-toggle')); await h.settle(); h.rerender();
  const items = h.findAll((e) => cls(e).includes('health-mem-item'))
    .map((e) => [e.props['data-kind'], h.findAll((x) => h.ancestors(x).includes(e) && cls(x).includes('health-mem-name'))
      .map((x) => x.text).join('')]);
  const text = h.text().join(' ');
  const notes = h.findAll((e) => e.props && e.props['data-mem-note']).map((e) => e.props['data-mem-note']);
  const missing = h.findAll((e) => e.props && e.props['data-mem-missing']).map((e) => e.props['data-mem-missing']);
  const after = toggle() ? toggle().props['aria-expanded'] : null;
  h.click((e) => e.type === 'button' && cls(e).includes('health-mem-toggle')); await h.settle(); h.rerender();
  const refolded = h.findAll((e) => cls(e).includes('health-mem')).length;
  return { tone: row ? row.props['data-tone'] : null, folded, before, after, items, notes, missing, text,
           refolded, fetched: h.hookCalls };
"""

# The file-cache trim's last run (core /v1/admin/memory `cache_trim`,
# scripts/linux/cache-trim.py), and the Windows install's "this PC" card
# (core /v1/admin/host-limits), 2026-11-10.
TRIM_ON = {"enabled": True, "why_enabled": "wsl", "limit_bytes": int(6.3 * GB), "action": "under",
           "checked_at": "2026-11-10T05:02:00Z",
           "last_trim": {"at": "2026-11-10T04:59:00Z", "freed_bytes": 22 * GB}}
MEM_WSL_TRIMMED = {**MEM_WSL, "cache_trim": TRIM_ON}
LIMITS = {
    "available": True, "ram_gb": 128, "logical_processors": 32,
    "memory_gb": {"min": 8, "max": 124, "default": 32, "chosen": None, "in_file": 32},
    "processors": {"min": 2, "max": 32, "default": 32, "chosen": None, "in_file": None},
    "running": {"memory_gb": 62.6, "processors": 32}, "pending": True, "waiting_for_host": False,
    "request": "none", "request_problem": None, "restart": "none", "reported_at": "2026-11-10T05:00:00Z",
    "warn_below_gb": 16, "training_gb": 24,
}

_TRIM_WORDS = r"""
  const w = h.global('window');
  const at = new Date(Date.now() - 3 * 60 * 1000).toISOString();
  const GB = 1024 ** 3;
  return {
    none: w.healthTrimWords(null),
    on: w.healthTrimWords({ enabled: true, why_enabled: 'wsl', limit_bytes: 8 * GB, checked_at: at,
                            last_trim: { at, freed_bytes: 22 * GB } }),
    nothing: w.healthTrimWords({ enabled: true, why_enabled: 'wsl', limit_bytes: 8 * GB, checked_at: at, last_trim: null }),
    linux: w.healthTrimWords({ enabled: false, why_enabled: 'not-wsl', checked_at: at }),
    operator: w.healthTrimWords({ enabled: false, why_enabled: 'operator', checked_at: at }),
    low: w.healthLimitsWords({ warn_below_gb: 16, training_gb: 24, memory_gb: { default: 32 } }, { memory_gb: 12 })
      .map((n) => [n.key, n.tone]),
    auto: w.healthLimitsWords({ warn_below_gb: 16, training_gb: 24, memory_gb: { default: 32 } }, { memory_gb: null })
      .map((n) => n.key),
  };
"""

_MEMORY_SUB = r"""
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const sub = h.find((e) => e.props && e.props['data-health-sub'] === 'memory');
  h.click((e) => e.type === 'button' && String(e.props.className || '').includes('health-mem-toggle'));
  await h.settle(); h.rerender();
  return { sub: sub ? sub.text : null,
           text: h.text().join(' ') };
"""

_LIMITS = r"""
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const card = h.find((e) => e.props && e.props['data-health-limits'] === 'card');
  if (!card) return { card: false, fetched: h.hookCalls };
  const text0 = h.text().join(' ');
  const sliders0 = h.findAll((e) => e.type === 'input' && e.props.type === 'range').length;
  // Memory off automatic: a slider inside the PC's bounds.
  await h.change((e) => e.type === 'input' && e.props.type === 'checkbox'
    && h.ancestors(e).some((a) => a.props && a.props['data-limit'] === 'memory'), false);
  const rangeSel = (e) => e.type === 'input' && e.props.type === 'range';
  const range = () => h.find(rangeSel);
  const bounds = range() ? [range().props.min, range().props.max, range().props.value] : null;
  await h.change(rangeSel, '12');
  const low = h.findAll((e) => e.props && e.props['data-limit-note']).map((e) => e.props['data-limit-note']);
  h.click((e) => e.props && e.props['data-limit-action'] === 'save'); await h.settle(); h.rerender();
  h.click((e) => e.props && e.props['data-limit-action'] === 'restart'); await h.settle(); h.rerender();
  const confirming = !!h.find((e) => e.props && e.props['data-limit-action'] === 'confirm');
  h.click((e) => e.props && e.props['data-limit-action'] === 'confirm'); await h.settle(); h.rerender();
  return { card: true, text0, sliders0, bounds, low, confirming,
           posts: h.calls.filter((c) => c.method === 'POST').map((c) => [c.path, c.body]),
           text: h.text().join(' '), fetched: h.hookCalls };
"""

# Recent problems (GET /api/health/recent-problems, 2026-11-28): the web's
# and the core's last warnings and errors, newest first.
PROBLEMS = {"max": 200, "core": "unreachable", "lines": [
    {"at": "2026-11-28T12:30:00.000+00:00", "process": "web", "level": "ERROR",
     "logger": "web.backend.domovoi_client", "message": "admin GET /v1/admin/snapshot failed: refused"},
    {"at": "2026-11-28T12:00:00.000+00:00", "process": "core", "level": "WARNING",
     "logger": "domovoi.mpd", "message": "kitchen player restarted"},
]}

# A line said again is one line (2026-11-29): its count and when last.
PROBLEMS_REPEAT = {"max": 200, "core": "ok", "lines": [
    {"at": "2026-11-29T12:37:00.000+00:00", "process": "web", "level": "WARNING",
     "logger": "plugins.noisy", "message": "feed slow", "count": 37,
     "first_at": "2026-11-29T12:00:00.000+00:00", "last_at": "2026-11-29T12:37:00.000+00:00"},
    {"at": "2026-11-29T12:30:00.000+00:00", "process": "core", "level": "ERROR",
     "logger": "domovoi.mpd", "message": "kitchen player died", "count": 1,
     "first_at": "2026-11-29T12:30:00.000+00:00", "last_at": "2026-11-29T12:30:00.000+00:00"},
]}

_PROBLEMS = r"""
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const card = h.find((e) => e.props && e.props['data-health-recent'] === 'card');
  if (!card) return { card: false, fetched: h.hookCalls };
  const rows = h.findAll((e) => e.props && e.props['data-process'])
    .map((e) => [e.props['data-process'], e.props['data-level']]);
  const buttons = h.findAll((e) => e.props && e.props['data-problems-action']).map((e) => e.props['data-problems-action']);
  const core = h.find((e) => e.props && e.props['data-problems-core']);
  const empty = !!h.find((e) => e.props && e.props['data-problems-empty']);
  if (buttons.includes('copy')) {
    h.click((e) => e.props && e.props['data-problems-action'] === 'copy'); await h.settle(); h.rerender();
  }
  return { card: true, rows, buttons, empty, core: core ? core.props['data-problems-core'] : null,
           copied: h.global('__copied') || null, text: h.text().join(' '), fetched: h.hookCalls };
"""

# "This is the house now" (GET /api/docker-names/copy): drawn only for an
# admin and only while the house is marked as a copy.
_HOUSE_NOW = r"""
  h.render(); await h.settle(); h.rerender(); await h.settle(); h.rerender();
  const card = h.find((e) => e.props && e.props['data-health-house-now'] === 'card');
  if (!card) return { card: false, fetched: h.hookCalls };
  const button = !!h.find((e) => e.props && e.props['data-house-now-action'] === 'clear');
  const state = h.find((e) => e.props && e.props['data-house-now']);
  return { card: true, button, state: state ? state.props['data-house-now'] : null,
           text: h.text().join(' '), fetched: h.hookCalls };
"""
HOUSE_MARKED = {"marked": True, "folder": "/home/pi/.domovoi", "original_here": False,
                "open_question": False, "can_clear": True}

API_GREEN = {
    "GET /api/config": {"internet_access": "always", "home_problems_visibility": "everyone"},
    "GET /api/health": HEALTH_OK,
    "GET /api/satellites": [room("kitchen"), room("office", "offline")],
    "GET /api/rooms": {"rooms": [{"room_id": "office", "name": "Home Office", "satellites": []}]},
    "GET /api/plugins": {"plugins": []},
    "GET /api/acquisitions?status=pending&limit=100": {"core_reachable": True, "acquisitions": []},
    "GET /api/satellites/approvals": [], "GET /api/satellites/pending": [],
    "GET /api/config/version": GREEN["version"], "GET /api/models/hardware": {"disk": {"percent": 30}},
    "GET /api/config/internet": GREEN["internet"],
    "GET /api/containers/incidents": {"incidents": [], "banner": {"show": False}},
    "GET /api/models/memory": MEM_WSL,
    "GET /api/satellites/android-app": GREEN["phoneApp"],
}

# A freeze this week (GET /api/house-check, GET /api/health/freezes).
HOUSE_FROZE = {"ok": False, "attention": 1, "summary": "One thing needs attention: Domovoi froze.",
               "checks": [{"key": "server", "label": "freezes", "tone": "warn", "text": "froze in the last day",
                           "fix": "#settings/health/freezes", "fix_label": "details"}]}
FREEZES = {"week_count": 2, "total": 1, "freezes": [
    {"at": "2026-12-20T01:53:00+00:00", "kind": "frozen", "seconds": 35, "reason": "the event loop has not run",
     "title": "Domovoi stopped responding for 35 seconds and restarted itself.",
     "stack": [{"where": "web/backend/api/phone_backup.py:365 in disk", "code": "u = _disk_usage(root)"}],
     "stack_of": "the part of Domovoi that froze", "machine": ["io pressure: some avg10=80.00"]}]}
API_FROZE = {**API_GREEN, "GET /api/satellites": [room("kitchen")], "GET /api/house-check": HOUSE_FROZE,
             "GET /api/health/freezes": FREEZES}
_HOUSEHOLD_AUTH = ("globalThis.Auth = { status: { setup_complete: true }, subscribe: () => () => {},"
                   " isLoggedIn: () => false, isPaired: () => true, headers: () => ({}) };")

_GUEST_AUTH = ("globalThis.Auth = { status: { setup_complete: true }, subscribe: () => () => {},"
               " isLoggedIn: () => false, isPaired: () => false, headers: () => ({}) };")

# Two things only the server's sentence counts for a household member: no
# row of the page says them (the disk row is the admin's).
HOUSE_UNLISTED = {"ok": False, "attention": 2, "audience": "open",
                  "summary": "Two things need attention: the server's disk is almost full and some answers start slowly.",
                  "checks": [
                      {"key": "disk", "label": "disk space", "tone": "warn", "text": "the server's disk is almost full",
                       "fix": "#settings/models", "fix_label": "models"},
                      {"key": "voice_models", "label": "voice models", "tone": "warn",
                       "text": "some answers start slowly; an admin can fix it"},
                      {"key": "rooms", "label": "rooms", "tone": "ok", "text": "the room is online"}]}

SCENARIOS: dict[str, dict] = {
    "panel_guest": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": _GUEST_AUTH, "script": _PANEL,
        "api": {**API_GREEN, "GET /api/acquisitions?status=pending&limit=100":
                {"__error": {"status": 401, "message": "401"}}},
    },
    "listed_household": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": _HOUSEHOLD_AUTH,
        "api": {**API_GREEN, "GET /api/house-check": {
            "ok": False, "attention": 1, "audience": "open",
            "summary": "One thing needs attention: Home Office is offline.",
            "checks": [{"key": "rooms", "label": "rooms", "tone": "warn", "text": "Home Office is offline"}]}},
        "script": _PANEL,
    },
    "unlisted_household": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": _HOUSEHOLD_AUTH,
        "api": {**API_GREEN, "GET /api/satellites": [room("kitchen")], "GET /api/house-check": HOUSE_UNLISTED},
        "script": _PANEL,
    },
    "froze_admin": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": API_FROZE, "script": _PANEL,
    },
    "froze_cookie_only": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_FROZE, "GET /api/health/freezes": {"__error": {"status": 403, "message": "403"}}},
        "script": _PANEL,
    },
    "froze_household": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": _HOUSEHOLD_AUTH, "api": API_FROZE, "script": _PANEL,
    },
    "checks": {
        "files": [COMPONENTS, HEALTH, HOME], "component": "(window.HomeAttentionRows = HomeAttentionRows, HomePage)",
        "setup": "window.__CASES = " + json.dumps({"green": GREEN, "bad": BAD, "core_down": CORE_DOWN,
                                                   "unread": UNREAD, "vmguard_down": VMGUARD_DOWN,
                                                   "vmguard_up": VMGUARD_UP, "mem_low": MEM_LOW,
                                                   "mem_na": MEM_NA,
                                                   "app_downloading": APP_DOWNLOADING,
                                                   "app_no_release": APP_NO_RELEASE,
                                                   "app_old_server": APP_OLD_SERVER,
                                                   "named": NAMED}) + ";",
        "script": _CHECKS,
    },
    "search": {
        "files": [COMPONENTS, SETTINGS, CONTAINERS, HEALTH], "component": "SettingsPage",
        "script": _SEARCH,
    },
    "search_fields": {
        "files": [COMPONENTS, SETTINGS, CONTAINERS, HEALTH], "component": "SettingsPage",
        "script": _SEARCH_FIELDS,
    },
    "panel_admin": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": API_GREEN, "script": _PANEL,
    },
    "memory_wsl": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": API_GREEN, "script": _MEMORY,
    },
    "memory_linux_low": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/models/memory": {**MEM_LINUX_LOW, "breakdown": MEM_WSL["breakdown"][:1],
                                                        "cache_bytes": 2 * GB}},
        "script": _MEMORY,
    },
    "trim_words": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "script": _TRIM_WORDS,
    },
    "memory_trimmed": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/models/memory": MEM_WSL_TRIMMED}, "script": _MEMORY_SUB,
    },
    "limits_card": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/models/host-limits": LIMITS,
                "POST /api/models/host-limits": LIMITS}, "script": _LIMITS,
    },
    "limits_off_windows": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/models/host-limits": {"available": False, "why": "x"}},
        "script": _LIMITS,
    },
    "problems_admin": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "navigator.clipboard = { writeText: async (t) => { globalThis.__copied = t; } };",
        "api": {**API_GREEN, "GET /api/health/recent-problems": PROBLEMS}, "script": _PROBLEMS,
    },
    "problems_repeat": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "navigator.clipboard = { writeText: async (t) => { globalThis.__copied = t; } };",
        "api": {**API_GREEN, "GET /api/health/recent-problems": PROBLEMS_REPEAT}, "script": _PROBLEMS,
    },
    "problems_empty": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/health/recent-problems": {"lines": [], "max": 200, "core": "ok"}},
        "script": _PROBLEMS,
    },
    "problems_unclaimed": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "globalThis.Auth = { status: { setup_complete: false }, subscribe: () => () => {},"
                 " isLoggedIn: () => false, isPaired: () => false, headers: () => ({}) };",
        "api": {**API_GREEN, "GET /api/health/recent-problems": PROBLEMS}, "script": _PROBLEMS,
    },
    "problems_cookie_only": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "globalThis.Auth = { status: { setup_complete: true, authenticated: true },"
                 " subscribe: () => () => {}, isLoggedIn: () => false, isPaired: () => true,"
                 " headers: () => ({}) };",
        "api": {**API_GREEN, "GET /api/health/recent-problems": {"__error": {"status": 403, "message": "403"}}},
        "script": _PROBLEMS,
    },
    "problems_household": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "globalThis.Auth = { status: { setup_complete: true }, subscribe: () => () => {},"
                 " isLoggedIn: () => false, isPaired: () => true, headers: () => ({}) };",
        "api": {**API_GREEN, "GET /api/health/recent-problems": PROBLEMS}, "script": _PROBLEMS,
    },
    "house_now_marked": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/docker-names/copy": HOUSE_MARKED}, "script": _HOUSE_NOW,
    },
    "house_now_original_still_there": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/docker-names/copy": {**HOUSE_MARKED, "original_here": True,
                                                            "can_clear": False}},
        "script": _HOUSE_NOW,
    },
    "house_now_not_marked": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "api": {**API_GREEN, "GET /api/docker-names/copy": {"marked": False, "folder": None,
                                                            "original_here": None,
                                                            "open_question": False, "can_clear": False}},
        "script": _HOUSE_NOW,
    },
    "house_now_household": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "globalThis.Auth = { status: { setup_complete: true }, subscribe: () => () => {},"
                 " isLoggedIn: () => false, isPaired: () => true, headers: () => ({}) };",
        "api": {**API_GREEN, "GET /api/docker-names/copy": HOUSE_MARKED}, "script": _HOUSE_NOW,
    },
    "panel_household_admins_only": {
        "files": [COMPONENTS, CONTAINERS, HEALTH], "component": "HealthPanel",
        "setup": "globalThis.Auth = { status: { setup_complete: true }, subscribe: () => () => {},"
                 " isLoggedIn: () => false, isPaired: () => true, headers: () => ({}) };",
        "api": {**API_GREEN, "GET /api/config": {"home_problems_visibility": "admins"}},
        "script": _PANEL,
    },
}


@pytest.fixture(scope="module")
def driven(tmp_path_factory) -> dict:
    node = shutil.which("node")
    assert node, "node is required to drive web/static JSX (see jsxcheck)"
    spec = tmp_path_factory.mktemp("settings-health") / "scenarios.json"
    spec.write_text(json.dumps(SCENARIOS), encoding="utf-8")
    proc = subprocess.run([node, str(HARNESS), str(REPO_ROOT), f"@{spec}"],
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    broken = {k: v["__harness_error"] for k, v in out.items() if isinstance(v, dict) and "__harness_error" in v}
    assert not broken, broken
    return out


def _src(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


# ─── one set of checks ───────────────────────────────────────────────────


def test_health_shows_every_check_green_or_not(driven) -> None:
    green = driven["checks"]["green"]
    keys = [c["key"] for c in green["checks"]]
    assert keys == ["claim", "core", "db", "stt", "disk", "memory", "version", "update", "restart", "rooms", "offline",
                    "waiting", "kiosk", "approvals", "phoneapp", "adopt", "plugins", "acq", "internet", "connection",
                    "containers"]
    parts = {c["part"] for c in green["checks"]}
    assert parts == {"server", "updates", "rooms", "plugins", "internet", "containers"}
    assert all(c["tone"] in ("ok", "idle") for c in green["checks"]), green["checks"]
    by = {c["key"]: c for c in green["checks"]}
    assert by["version"]["text"] == "running 1.0.0 · stable channel"
    assert by["rooms"]["text"] == "2 of 2 online"
    assert by["disk"]["text"] == "home disk is 41% full"
    assert by["internet"]["text"] == "has internet: sometimes"
    assert by["connection"]["text"] == "working"
    # Nothing to show, nothing on Home.
    assert green["problems"] == [] and green["home"] == []


def test_the_vm_fence_row_exists_only_on_a_box_that_has_one(driven) -> None:
    """provision.sh --vm-guard: a fence that isn't loaded is a warning in
    Health and on Home; a loaded one is a quiet ok row; a house without the
    option never sees the row (GREEN has none)."""
    assert "vmguard" not in [c["key"] for c in driven["checks"]["green"]["checks"]]
    assert "vmguard" not in [c["key"] for c in driven["checks"]["bad"]["checks"]]
    down = driven["checks"]["vmguard_down"]
    row = next(c for c in down["checks"] if c["key"] == "vmguard")
    assert row["tone"] == "warn" and "VM fence isn't loaded" in row["text"] and row["scope"] == "admin"
    assert [r["key"] for r in down["home"]] == ["vmguard"]
    up = driven["checks"]["vmguard_up"]
    assert next(c for c in up["checks"] if c["key"] == "vmguard")["tone"] == "ok"
    assert up["home"] == []


def test_a_check_that_has_not_answered_is_grey_never_green(driven) -> None:
    unread = driven["checks"]["unread"]["checks"]
    assert all(c["tone"] == "idle" for c in unread), unread
    assert driven["checks"]["unread"]["home"] == []


def test_home_lists_the_problems_among_the_same_checks_linking_into_health(driven) -> None:
    bad = driven["checks"]["bad"]
    problems = [(c["key"], c["tone"]) for c in bad["checks"] if c["tone"] in ("err", "warn")]
    # The same set, err before warn, in the order Home always had.
    assert [(r["key"], r["tone"]) for r in bad["home"]] == [
        ("plugins", "err"), ("update", "err"), ("disk", "err"),
        ("stt", "warn"), ("offline", "warn"), ("waiting", "warn"), ("approvals", "warn"),
        ("phoneapp", "warn"), ("restart", "warn"), ("internet", "warn")]
    assert sorted(bad["home"], key=lambda r: r["key"]) and set(k for k, _ in problems) == {r["key"] for r in bad["home"]}
    hrefs = {r["key"]: r["href"] for r in bad["home"]}
    assert hrefs == {"plugins": "#settings/health/plugins", "update": "#settings/health/updates",
                     "disk": "#settings/health/server", "stt": "#settings/health/server",
                     "offline": "#settings/health/rooms", "waiting": "#settings/health/rooms",
                     "approvals": "#settings/health/rooms", "phoneapp": "#settings/health/rooms",
                     "restart": "#settings/health/updates",
                     "internet": "#settings/health/internet"}
    # Health's own rows link on to the page that fixes them, and name the rooms.
    by = {c["key"]: c for c in bad["checks"]}
    assert by["offline"]["fix"] == "#settings/rooms" and by["offline"]["items"] == ["kitchen"]
    assert by["approvals"]["items"] == ["garage"]
    assert by["plugins"]["fix"] == "#plugins" and by["plugins"]["items"] == ["Radio"]
    assert by["update"]["fix"] == "#settings/about"


def test_home_reminds_until_the_phone_app_is_on_the_server(driven) -> None:
    """Owner decision 2026-11-15: the install puts the app on the server;
    when it couldn't (or on a server set up by hand), Home and Health keep
    an admin's reminder row until it is there. Never while a download
    runs, never on a server with no app release, gone once the app is
    here, and no "setup" talk."""
    checks = driven["checks"]
    want = "the phone app isn't on this server yet · it needs the internet once to download it"
    for case in ("bad", "app_old_server"):
        by = {c["key"]: c for c in checks[case]["checks"]}
        assert by["phoneapp"]["tone"] == "warn" and by["phoneapp"]["text"] == want, case
        assert by["phoneapp"]["scope"] == "admin" and by["phoneapp"]["fix"] == "#settings/phones-and-browsers/get-the-app"
        assert ("phoneapp", "warn") in [(r["key"], r["tone"]) for r in checks[case]["home"]], case
    for case, text in (("app_downloading", "downloading the phone app to this server…"),
                       ("app_no_release", "no app release yet")):
        by = {c["key"]: c for c in checks[case]["checks"]}
        assert by["phoneapp"]["tone"] == "idle" and by["phoneapp"]["text"] == text, case
        assert checks[case]["home"] == [], case
    green = {c["key"]: c for c in checks["green"]["checks"]}
    assert green["phoneapp"]["tone"] == "ok" and "phones can install Domovoi 1.2.0 from here" in green["phoneapp"]["text"]
    for case in checks.values():
        for c in case["checks"]:
            if c["key"] == "phoneapp":
                assert "setup" not in c["text"].lower(), c["text"]
    health = _src("health.jsx")
    assert "waiting_for_answer" not in health and "auto.setup" not in health
    home = _src("home.jsx")
    assert "useCachedObject(admin ? '/api/satellites/android-app' : null" in home, "an admin read only"
    assert "phoneApp: phoneApp.data" in home and "phoneApp: phoneApp.data" in health


def test_a_down_core_is_the_only_story_and_the_rest_wait(driven) -> None:
    down = driven["checks"]["core_down"]
    assert [r["key"] for r in down["home"]] == ["core"]
    waiting = [c["key"] for c in down["checks"] if c["text"] == "waiting for the Domovoi server"]
    assert {"stt", "disk", "memory", "rooms", "offline", "plugins", "acq", "internet", "connection"} <= set(waiting)


# ─── memory ──────────────────────────────────────────────────────────────


def test_the_memory_row_says_programs_and_cache_in_plain_words(driven) -> None:
    by = {c["key"]: c for c in driven["checks"]["green"]["checks"]}
    assert by["memory"]["part"] == "server" and by["memory"]["scope"] == "admin"
    assert by["memory"]["tone"] == "ok"
    assert by["memory"]["text"] == "using 11 GB for programs · 47 GB file cache (handed back when needed)"
    # Short of memory for programs: amber, on Home too.
    low = {c["key"]: c for c in driven["checks"]["mem_low"]["checks"]}["memory"]
    assert low["tone"] == "warn" and low["text"] == "running low · 3.0 GB of 63 GB left for programs"
    assert ("memory", "warn", "#settings/health/server") in [
        (r["key"], r["tone"], r["href"]) for r in driven["checks"]["mem_low"]["home"]]
    na = {c["key"]: c for c in driven["checks"]["mem_na"]["checks"]}["memory"]
    assert na["tone"] == "idle" and na["text"] == "not available on this system"
    assert {c["key"]: c for c in driven["checks"]["unread"]["checks"]}["memory"]["text"] == "not checked yet"


def test_the_memory_row_unfolds_into_what_uses_it_largest_first(driven) -> None:
    o = driven["memory_wsl"]
    assert o["tone"] == "ok" and o["folded"] == 0
    assert o["before"] == [False, "what uses it"] and o["after"] is True
    assert o["items"] == [
        ["container", "wake-word trainer"], ["service", "Domovoi server"], ["process", "python3"],
        ["container", "other container"], ["container", "music player for kitchen"]]
    # The honest guidance: the cache is normal; on Windows, given back when idle.
    assert o["notes"] == ["limit", "cache"]
    assert "Domovoi may use up to about 63 GB of this PC’s memory" in o["text"]
    assert "programs get it back the moment they need it" in o["text"]
    assert "Windows gets it back once Domovoi has been idle" in o["text"]
    assert "63 GB in all · 2.2 GB unused · 1.0 GB shared · 1.0 GB moved to swap" in o["text"]
    assert "someones-own-app" in o["text"]                  # an unknown container is named
    assert "2 running" in o["text"]
    assert o["missing"] == ["processes"] and "couldn’t check other programs" in o["text"]
    assert o["refolded"] == 0
    assert "/api/models/memory" in o["fetched"]


def test_no_cache_note_when_programs_use_the_memory(driven) -> None:
    o = driven["memory_linux_low"]
    assert o["tone"] == "warn"
    assert o["notes"] == []                                  # not WSL, not cache-heavy
    assert o["missing"] == []


def test_the_memory_row_says_whether_the_cache_is_trimmed(driven) -> None:
    o = driven["trim_words"]
    assert o["none"] is None                                 # not reached by an update yet: nothing said
    assert o["on"] == "file cache is trimmed automatically above 8.0 GB · last trimmed 3m ago (freed 22 GB)"
    assert o["nothing"] == "file cache is trimmed automatically above 8.0 GB · nothing to trim so far"
    assert o["linux"] == "file cache isn’t trimmed here: this server hands it to programs as they need it"
    assert o["operator"] == "automatic file-cache trimming is turned off on this server"
    m = driven["memory_trimmed"]
    assert m["sub"] and m["sub"].startswith("file cache is trimmed automatically above 6.3 GB · last trimmed")
    assert "(freed 22 GB)" in m["sub"]
    # Unfolded, the cache note says Domovoi hands it back itself now.
    assert "Domovoi hands what is over 6.3 GB back to Windows every few minutes" in m["text"]
    assert "once Domovoi has been idle" not in m["text"]


def test_this_pc_card_sets_the_ceiling_inside_the_pcs_bounds(driven) -> None:
    o = driven["limits_card"]
    assert o["card"] is True and "/api/models/host-limits" in o["fetched"]
    assert "This PC has 128 GB of memory and 32 processor cores" in o["text0"]
    assert "automatic (32 GB)" in o["text0"] and "automatic (all 32)" in o["text0"]
    assert o["sliders0"] == 0                                 # both automatic: no slider yet
    assert o["bounds"] == [8, 124, 32]                        # min, max: the PC's; starts at the default
    assert "low" in o["low"] and "training" in o["low"]       # 12 GB: warned, and too little to train
    assert "Domovoi still runs on 62.6 GB" in o["text0"]
    assert "The new limits apply when Domovoi next restarts" in o["text0"]
    assert o["confirming"] is True
    assert o["posts"] == [
        ["/api/models/host-limits", {"memory_gb": 12, "processors": None, "restart_now": False}],
        # The restart right after the save sends what was saved, not the
        # report's old `chosen` (DomovoiHost hasn't read the request yet).
        ["/api/models/host-limits", {"memory_gb": 12, "processors": None, "restart_now": True}],
    ]


def test_no_this_pc_card_off_the_windows_install(driven) -> None:
    assert driven["limits_off_windows"]["card"] is False
    assert driven["panel_admin"]["text"].count("This PC has") == 0


def test_recent_problems_lists_both_processes_and_copies_them_as_text(driven) -> None:
    o = driven["problems_admin"]
    assert o["card"] is True and "/api/health/recent-problems" in o["fetched"]
    assert o["rows"] == [["web", "ERROR"], ["core", "WARNING"]]
    assert o["buttons"] == ["refresh", "copy"]
    assert o["core"] == "unreachable" and "the core isn’t answering" in o["text"]
    assert "domovoi.mpd: kitchen player restarted" in o["text"]
    assert o["copied"] == (
        "2026-11-28T12:30:00.000+00:00 web ERROR web.backend.domovoi_client: admin GET /v1/admin/snapshot failed: refused\n"
        "2026-11-28T12:00:00.000+00:00 core WARNING domovoi.mpd: kitchen player restarted")
    assert "copied" in o["text"]


def test_a_repeated_problem_shows_its_count_and_copies_it(driven) -> None:
    o = driven["problems_repeat"]
    assert o["rows"] == [["web", "WARNING"], ["core", "ERROR"]]
    assert "×37, last " in o["text"] and "×1" not in o["text"]
    assert o["copied"] == (
        "2026-11-29T12:37:00.000+00:00 web WARNING plugins.noisy: feed slow"
        " (×37 since 2026-11-29T12:00:00.000+00:00)\n"
        "2026-11-29T12:30:00.000+00:00 core ERROR domovoi.mpd: kitchen player died")


def test_recent_problems_says_nothing_to_show_and_offers_no_copy(driven) -> None:
    o = driven["problems_empty"]
    assert o["card"] is True and o["empty"] is True and o["rows"] == []
    assert o["buttons"] == ["refresh"] and "nothing to show" in o["text"]
    assert o["core"] is None


def test_recent_problems_is_never_read_or_shown_for_a_household_member(driven) -> None:
    o = driven["problems_household"]
    assert o["card"] is False
    assert "/api/health/recent-problems" not in o["fetched"]


def test_recent_problems_is_never_read_or_shown_before_setup(driven) -> None:
    """A security-tier read (501 before setup): an unclaimed box, where
    every other admin read is open, doesn't draw the panel at all."""
    o = driven["problems_unclaimed"]
    assert o["card"] is False
    assert "/api/health/recent-problems" not in o["fetched"]


def test_recent_problems_on_the_cookie_alone_says_sign_in_again(driven) -> None:
    o = driven["problems_cookie_only"]
    assert o["card"] is True and o["rows"] == [] and o["buttons"] == ["refresh"]
    assert "sign in again in this tab to read them" in o["text"]
    assert "nothing to show" not in o["text"]


def test_the_health_header_counts_the_house_check(driven) -> None:
    """No "everything checked looks fine" above an orange freeze line."""
    o = driven["froze_admin"]
    assert o["summary"] >= 1 and "everything checked looks fine" not in o["text"]
    assert ["house-server", "warn"] in o["rows"]
    assert driven["froze_household"]["summary"] == o["summary"]


def test_the_freeze_details_say_when_how_long_and_what_ran(driven) -> None:
    o = driven["froze_admin"]
    assert "freezes" in o["parts"] and "/api/health/freezes" in o["fetched"]
    for words in ("2 times", "stopped responding for 35 seconds", "phone_backup.py:365 in disk",
                  "io pressure", "use Report a problem"):
        assert words in o["text"], words


def test_the_freeze_details_are_an_admins_sign_in(driven) -> None:
    cookie = driven["froze_cookie_only"]
    assert "Sign in again as the admin" in cookie["text"] and "stopped responding" not in cookie["text"]
    household = driven["froze_household"]
    assert "freezes" not in household["parts"] and "/api/health/freezes" not in household["fetched"]


def test_home_holds_no_rules_of_its_own() -> None:
    home = _src("home.jsx")
    assert "const HomeAttentionRows = (inputs) => healthProblems(healthChecks(inputs));" in home
    assert "healthAudience(" in home
    for rule_text in ("is offline · it can't hear anyone", "plugins have problems", "home disk is"):
        assert rule_text not in home, rule_text
        assert rule_text in _src("health.jsx"), rule_text


# ─── the page ────────────────────────────────────────────────────────────


def test_the_health_page_has_every_part_and_folds_the_containers_details(driven) -> None:
    o = driven["panel_admin"]
    assert o["parts"] == ["server", "updates", "rooms", "plugins", "internet", "containers", "freezes"]
    rows = dict(o["rows"])
    assert rows["offline"] == "warn" and rows["core"] == "ok" and rows["containers"] == "ok"
    assert o["summary"] == 1
    assert o["behind"] == 1                         # "behind the scenes", folded
    assert "Home Office is offline" in o["text"] and "open rooms" in o["text"]
    assert "/api/config/version" in o["fetched"] and "/api/config/internet" in o["fetched"]


def test_a_household_member_in_an_admins_only_house_sees_no_details(driven) -> None:
    o = driven["panel_household_admins_only"]
    assert o["parts"] == [] and o["rows"] == []
    assert "the admin sees" in o["text"]
    # The admin reads are never made for anyone else.
    for admin_read in ("/api/config/version", "/api/models/hardware", "/api/config/internet",
                       "/api/satellites/approvals", "/api/models/memory"):
        assert admin_read not in o["fetched"], admin_read


def test_signed_out_the_hint_reads_as_what_an_admin_checks(driven) -> None:
    """"... and rooms waiting for approval" read as if some were waiting."""
    o = driven["unlisted_household"]
    text = " ".join(o["text"].split())
    hint = ("sign in as the admin for every check, including updates, disk space, memory, and whether"
            " any rooms are waiting for approval")
    assert hint in text
    assert hint in " ".join(driven["panel_guest"]["text"].split())
    assert "sign in as the admin" not in driven["panel_admin"]["text"]


def test_a_browser_that_cant_read_the_rooms_says_sign_in_to_check(driven) -> None:
    o = driven["panel_guest"]
    rows = dict(o["rows"])
    for key in ("rooms", "offline", "waiting", "kiosk", "acq"):
        assert rows[key] == "idle", key
    assert "sign in to check" in o["text"] and "not checked yet" not in o["text"]
    assert "couldn’t check" not in o["text"]
    assert "/api/satellites" not in o["fetched"] and "/api/house-check" not in o["fetched"]
    assert "approvals" not in rows and "disk" not in rows


def test_every_thing_the_header_counts_has_a_row(driven) -> None:
    o = driven["unlisted_household"]
    rows = dict(o["rows"])
    assert o["summary"] == 2
    assert rows["house-disk"] == "warn" and rows["house-voice_models"] == "warn"
    assert "house-rooms" not in rows and "disk" not in rows
    # Nothing an admin's: no numbers, and no link to a page to free space on.
    assert "% full" not in o["text"] and "open models" not in o["text"]


def test_a_problem_the_page_lists_gets_no_second_row(driven) -> None:
    o = driven["listed_household"]
    rows = dict(o["rows"])
    assert rows["offline"] == "warn" and "house-rooms" not in rows
    assert o["summary"] == 1


def test_the_banner_and_the_old_containers_address_open_health() -> None:
    comp = _src("components.jsx")
    assert '<a className="guard-banner-link mono" href="#settings/health/containers">details</a>' in comp
    assert "containers: ['health', 'containers']" in comp
    html = _src("index.html")
    assert "containers: () => window.SettingsPage," in html
    assert html.index('src="containers.jsx"') < html.index('src="health.jsx"') < html.index('src="home.jsx"')
    assert "'/health.jsx'," in _src("sw.js")
    ctr = _src("containers.jsx")
    assert "rebuild the music player image" in ctr and "CtrBehindPart" in ctr
    assert "const ContainersPage" not in ctr


# ─── search ──────────────────────────────────────────────────────────────


def test_search_jumps_straight_to_a_setting(driven) -> None:
    b = driven["search"]["before"]
    assert b["wake"][0] == ["Wake words", "Voice", "settings/wake-words"]
    # 1.5.0: "Keep voice history" is its own Privacy section, and the page
    # once called "Voice history" is Command recordings.
    assert b["history"][0] == ["Keep voice history", "Privacy", "settings/keep-voice-history"]
    assert b["keep"][0] == ["Keep voice history", "Privacy", "settings/keep-voice-history"]
    assert b["howLong"][0] == ["Keep voice history", "Privacy", "settings/keep-voice-history"]
    assert b["commands"][0] == ["Command recordings", "Privacy", "settings/command-recordings"]
    assert b["recordings"][0][0] == "Command recordings"
    # The schema's field is found once, as the section: no second entry
    # sending the search to Advanced.
    assert not any(r[2] == "settings/advanced/voice_history_keep" for r in b["keep"] + b["history"])
    assert sum(r[0] == "Keep voice history" for r in b["keep"]) == 1
    assert b["satellite"][0][0] == "Rooms"
    assert ["Household token", "Household › Phones & browsers",
            "settings/phones-and-browsers/household-token"] in b["token"]
    assert b["acoustid"][0] == ["AcoustID key", "System › Advanced", "settings/advanced/acoustid_api_key"]
    assert b["nothing"] == [] and b["blank"] == []
    # Printers & scanners: a slot, not a promise, until wf/printing registers it.
    assert b["printer"] == []
    a = driven["search"]["after"]
    assert a["printer"][0] == ["Printers & scanners", "Household", "settings/printers"]
    assert a["rooms"] == ["Rooms", "People", "Phones & browsers", "Printers & scanners"]


def test_search_finds_a_setting_by_its_group_its_keywords_and_its_help(driven) -> None:
    r = driven["search_fields"]
    # "news" matches a lot of settings; the cap must not push one off the list.
    assert "advanced/news_location" in r["news"]
    assert "advanced/news_location" in r["town"] and "advanced/news_location" in r["weather"]
    assert r["advanced"] == ["advanced/db_pool_size"]        # an Advanced-section field
    assert {"advanced/news_retention_days", "advanced/db_pool_size"} <= set(r["helpword"])   # help words
    assert "advanced/db_pool_size" in r["group"]             # its group title finds it
    assert r["other"] == []


def test_advanced_opens_folded_and_a_named_setting_unfolds_it() -> None:
    s = _src("settings.jsx")
    assert "case 'advanced': return <ConfigPanel setupAsked={mark === 'setup'} mark={mark} startFolded/>;" in s
    assert "React.useEffect(() => { if (markField) setFolded(false); }, [markField]);" in s
    # The update status moved out of it, into About & updates.
    config = s[s.index("const ConfigPanel = "):s.index("/* Internet tab")]
    assert "<VersionSection/>" not in config
    about = s[s.index("const AboutPanel = () => {"):]
    assert "<VersionSection/>" in about[:about.index("\n};")]


def test_the_home_location_carries_the_old_news_location_keywords() -> None:
    """1.4.1: "Local news location" moved to Settings → Household → Home
    location; its search words went with it."""
    from domovoi.config_schema import EDITABLE_FIELDS, widget_payload
    assert not any(f.name == "news_location" for f in EDITABLE_FIELDS)
    assert widget_payload(next(f for f in EDITABLE_FIELDS if f.name == "bot_name"))["keywords"] == []
    s = _src("settings.jsx")
    entry = s[s.index("{ id: 'home-location'"):]
    entry = entry[:entry.index("},")]
    assert set("news location town city weather home place".split()) <= set(entry.split("words: '")[1].split("'")[0].split())


def test_a_problem_names_the_room_as_the_dashboard_does(driven) -> None:
    """HOME-01: "ft-kitchen is offline". The rows that name a room use its
    display name (GET /api/rooms), on Home and on Health; a room with no
    name keeps its id."""
    named = driven["checks"]["named"]
    by_key = {c["key"]: c for c in named["checks"]}
    assert by_key["offline"]["text"] == "Kitchen is offline · it can't hear anyone right now"
    assert by_key["offline"]["items"] == ["Kitchen"]
    assert by_key["waiting"]["text"] == "den was set up but hasn't connected yet"
    assert by_key["approvals"]["text"] == "Garage is waiting for approval"
    assert "Kitchen is offline · it can't hear anyone right now" in [r["text"] for r in named["home"]]
    # Without the names (a guest, or before the read answers): the ids.
    bad = {c["key"]: c for c in driven["checks"]["bad"]["checks"]}
    assert bad["offline"]["text"] == "kitchen is offline · it can't hear anyone right now"


def test_this_is_the_house_now_card_shows_only_for_an_admin_of_a_marked_house(driven) -> None:
    o = driven["house_now_marked"]
    assert o["card"] is True and o["button"] is True and o["state"] is None
    assert "This is the house now" in o["text"]
    assert "a copy of another house on this machine (in /home/pi/.domovoi)" in o["text"]
    assert "plugins may then take their existing servers back" in o["text"]
    assert driven["house_now_not_marked"]["card"] is False
    assert driven["house_now_household"]["card"] is False
    assert "/api/docker-names/copy" not in driven["house_now_household"]["fetched"]


def test_this_is_the_house_now_hides_the_button_while_the_other_house_is_there(driven) -> None:
    o = driven["house_now_original_still_there"]
    assert o["card"] is True and o["button"] is False and o["state"] == "still-there"
    assert "The other house is still in /home/pi/.domovoi. Remove or rename that folder first" in o["text"]
    assert "uninstalling a plugin in one could delete the other’s data" in o["text"]
